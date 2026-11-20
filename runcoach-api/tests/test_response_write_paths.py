"""F037 AC8 on every write path: the ``session_response`` row ``db.persist`` saves, and ruling R6's
fault rule, through each way a run reaches the store (reference section 7).

**The fixture** is ``strap_run_hrv.fit``, whose row in ``fixtures/README.md`` reads kind ``run``,
1 Hz, FR945 LTE with an HRM-Pro Plus, run proof ``yes``: the repo's one 1 Hz chest-strap run. Its
session starts 2026-09-06T14:01:49Z, a Sunday, so the week the tests read is Monday 2026-08-31 to
Sunday 2026-09-06 (``athlete_timezone`` UTC, the autouse ``isolated_data_dir``'s).

**The four paths**, each into its own store (a separate ``tmp_path`` data dir, selected by pointing
``db``'s config at it, as ``test_strava_import_job.py`` does):

1. ``post_sessions``: ``POST /sessions``;
2. ``garmin_import``: ``POST /imports`` of a Garmin export archive holding the file at the outer
   level, built with ``support/import_archive.py``'s zip builder and drained with
   ``job.wait_idle``, as ``test_import_probe_table.py`` does;
3. ``sync``: ``runcoach sync`` through ``CliRunner`` with ``api_client.client`` a ``TestClient`` on
   the app, the fake Garmin client and harness of ``support/against_app.py`` (bound by
   ``test_sync_cli_against_app.py`` too), under the socket and ``curl_cffi`` block below;
4. ``strava_import``: ``POST /imports`` of a Strava bulk-export archive (``support/strava_archive.py``)
   whose one Run row's file is the fixture, gzipped; ``imports/strava.py`` stores it with
   ``pipeline.ingest_fit_bytes``, so it reaches ``persist`` as the others do.

**The fault** patches the seam ``db._session_response_body``, never the wrapper
``db._save_session_response``: a wrapper fault is not what R6 is about. With it raising, each path
must still store the session, its records, its load and its laps (the same counts the path stores
with no fault), write no row, log the session id, and ``GET /metrics/response`` over the week must
count the run ``not_saved``. ``POST /sessions/{id}/response/recompute`` then writes the row the
clean path would have written.

**The oracle** for "equal rows" is the ``POST /sessions`` store's row: every other path's row is
compared with it, column for column and body for body. That row's own values are pinned against
the summary module in ``test_session_response_store.py``.
"""

from __future__ import annotations

import gzip
import importlib.util
import json
import logging
import socket
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api.config import AppConfig
from runcoach_api.imports import job
from runcoach_api.main import app

pytest.importorskip("runcoach_cli")

from runcoach_cli import api_client

FIXTURES = Path(__file__).parent / "fixtures"
SUPPORT = Path(__file__).parent / "support"
STRAP_RUN = "strap_run_hrv.fit"
DRAIN_TIMEOUT_S = 120.0

# The fixture's session start, and the local (UTC) week holding it.
START_GMT = "2026-09-06 14:01:49"
START_STORED = "2026-09-06T14:01:49+00:00"
WEEK = {"from": "2026-08-31", "to": "2026-09-06"}

CHILD_TABLES = ("records", "rr_intervals", "quarantine_sidecar", "session_loads", "laps", "workout_steps")
PATHS = ("post_sessions", "garmin_import", "sync", "strava_import")
STRAVA_ACTIVITY_ID = "9100000001"


def _load_support(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


import_archive = _load_support("import_archive")
strava_archive = _load_support("strava_archive")
against_app = _load_support("against_app")

# The sync harness; cli_against_app is a fixture pytest finds here.
cli_against_app = against_app.cli_against_app


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Refuse every socket connection to an address off the loopback (the event loop's own
    socketpair stays allowed) and every ``curl_cffi`` entry point the Garmin library uses."""
    seen: list[Any] = []
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    loopback = {"127.0.0.1", "::1", "localhost"}

    def _host(address: Any) -> Any:
        return address[0] if isinstance(address, tuple) else address

    def connect(self: socket.socket, address: Any) -> Any:
        if _host(address) not in loopback:
            seen.append(address)
            raise OSError(f"network blocked in tests: {address!r}")
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> Any:
        if _host(address) not in loopback:
            seen.append(address)
            raise OSError(f"network blocked in tests: {address!r}")
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    try:
        from curl_cffi import requests as cffi_requests
        from curl_cffi.requests.session import AsyncSession, Session
    except ImportError:
        return seen

    def refuse(*args: object, **kwargs: object) -> None:
        seen.append(kwargs.get("url") or args)
        raise OSError("curl_cffi blocked in tests")

    for name in ("request", "get", "post", "put", "patch", "delete", "head", "options"):
        if hasattr(cffi_requests, name):
            monkeypatch.setattr(cffi_requests, name, refuse)
    monkeypatch.setattr(Session, "request", refuse)
    monkeypatch.setattr(AsyncSession, "request", refuse)
    return seen


@pytest.fixture(autouse=True)
def _drain_workers():
    yield
    assert job.wait_idle(DRAIN_TIMEOUT_S), "an import worker outlived its test"


def _fit() -> bytes:
    return (FIXTURES / STRAP_RUN).read_bytes()


def _use_store(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> None:
    """Point the API's config at ``data_dir``, a store of its own under the test's tmp dir."""
    config = AppConfig(
        host="127.0.0.1",
        port=8000,
        data_dir=data_dir,
        resting_hrv_profile_names=[],
        threshold_workout_names=[],
        athlete_timezone="UTC",
    )
    monkeypatch.setattr(db.config_module, "load_config", lambda *a, **k: config)
    db._load_config_cached.cache_clear()
    assert db._load_config_cached().data_dir == data_dir


# --- the four paths ----------------------------------------------------------------------------------


def _by_post_sessions(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    response = client.post("/sessions", files={"file": (STRAP_RUN, _fit())})
    assert response.status_code == 201, response.text


def _import(client: TestClient, path: Path) -> dict:
    with path.open("rb") as fh:
        started = client.post("/imports", files={"file": (path.name, fh, "application/zip")})
    assert started.status_code == 202, started.text
    assert job.wait_idle(DRAIN_TIMEOUT_S), "the import worker did not finish"
    done = client.get(f"/imports/{started.json()['import_id']}")
    assert done.status_code == 200, done.text
    report = done.json()
    print("  import:", report["status"], [(f["entry"], f["outcome"]) for f in report["files"]])
    assert report["status"] == "completed", report.get("error")
    return report


def _by_garmin_import(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "garmin_export.zip"
    path.write_bytes(import_archive._zip_bytes([(STRAP_RUN, _fit())]))
    report = _import(client, path)
    assert [(f["entry"], f["outcome"]) for f in report["files"]] == [(STRAP_RUN, "stored")]


def _by_sync(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = against_app.FakeGarmin(
        [against_app._activity(801, START_GMT, "running", 1, 17, gmt=START_GMT)],
        {801: against_app._zip([("801_ACTIVITY.fit", _fit())])},
        {},
    )
    against_app._serve(monkeypatch, fake)
    monkeypatch.setattr(api_client, "client", client)
    result = against_app._run("sync", "--since", "2026-09-01")
    assert result.exit_code == 0, result.output
    assert "Stored: 1" in result.output.splitlines()
    assert ("original", 801) in fake.downloads


def _by_strava_import(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sa = strava_archive
    filename = f"activities/{STRAVA_ACTIVITY_ID}.fit.gz"
    row = sa.row(
        **{
            "Activity ID": STRAVA_ACTIVITY_ID,
            "Activity Date": sa.strava_date(sa.session_start(_fit())),
            "Activity Name": "strap run",
            "Activity Type": "Run",
            "Filename": filename,
        }
    )
    path = sa.strava_zip(tmp_path / "strava_export.zip", [row], [(filename, gzip.compress(_fit()))])
    report = _import(client, path)
    assert [(f["strava_activity_id"], f["outcome"]) for f in report["files"]] == [
        (int(STRAVA_ACTIVITY_ID), "stored")
    ]


BY_PATH: dict[str, Callable[[TestClient, Path, pytest.MonkeyPatch], None]] = {
    "post_sessions": _by_post_sessions,
    "garmin_import": _by_garmin_import,
    "sync": _by_sync,
    "strava_import": _by_strava_import,
}


def _store_by(path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, label: str = "clean") -> Path:
    """Store the fixture by ``path`` into a new store of its own; return the store's data dir."""
    data_dir = tmp_path / f"store_{path}_{label}"
    _use_store(monkeypatch, data_dir)
    work = tmp_path / f"work_{path}_{label}"
    work.mkdir()
    with TestClient(app, base_url=against_app.BASE_URL) as client:
        BY_PATH[path](client, work, monkeypatch)
    return data_dir


# --- reading a store -----------------------------------------------------------------------------------


def _connect(data_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(data_dir / db.DB_FILENAME)
    conn.row_factory = sqlite3.Row
    return conn


def _session_id(data_dir: Path) -> str:
    conn = _connect(data_dir)
    try:
        rows = conn.execute("SELECT session_id, start_time FROM sessions").fetchall()
    finally:
        conn.close()
    assert [row["start_time"] for row in rows] == [START_STORED], [dict(r) for r in rows]
    return rows[0]["session_id"]


def _rows(data_dir: Path) -> list[dict]:
    conn = _connect(data_dir)
    try:
        return [
            {
                "session_id": row["session_id"],
                "rules_version": row["rules_version"],
                "status": row["status"],
                "body": json.loads(row["body"]),
            }
            for row in conn.execute("SELECT session_id, rules_version, status, body FROM session_response")
        ]
    finally:
        conn.close()


def _only_row(data_dir: Path) -> dict:
    rows = _rows(data_dir)
    assert [row["session_id"] for row in rows] == [_session_id(data_dir)], rows
    return rows[0]


def _comparable(row: dict) -> dict:
    """A row without its session id, which is a store's own."""
    return {key: value for key, value in row.items() if key != "session_id"}


def _stored(data_dir: Path) -> dict[str, object]:
    """The store's one session: each child table's row count, and whether ``laps_read_at`` is set."""
    session_id = _session_id(data_dir)
    conn = _connect(data_dir)
    try:
        out: dict[str, object] = {
            table: conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE session_id = ?", (session_id,)
            ).fetchone()[0]
            for table in CHILD_TABLES
        }
        row = conn.execute("SELECT laps_read_at FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        out["laps_read_at_set"] = row["laps_read_at"] is not None
        return out
    finally:
        conn.close()


def _week_counts(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    _use_store(monkeypatch, data_dir)
    with TestClient(app) as client:
        response = client.get("/metrics/response", params=WEEK)
    assert response.status_code == 200, response.text
    return response.json()["counts"]


def _raise(conn, session_id):
    raise RuntimeError("summary exploded")


def _faulted(path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Store the fixture by ``path`` with the seam raising; the seam is restored on return."""
    with monkeypatch.context() as patched:
        patched.setattr(db, "_session_response_body", _raise)
        return _store_by(path, tmp_path, monkeypatch, label="faulted")


# --- AC8: the same row on every path -----------------------------------------------------------------


def test_ac8_post_sessions_the_garmin_import_and_the_sync_leave_equal_rows(
    cli_against_app: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = {path: _only_row(_store_by(path, tmp_path, monkeypatch)) for path in PATHS[:3]}
    for path, row in rows.items():
        body = row["body"]
        print(
            f"{path}: {row['status']} v{row['rules_version']} steady {body['steady_minutes']} band {body['band_minutes']}"
        )
    reference = rows["post_sessions"]
    assert reference["rules_version"] == 2 == reference["body"]["rules_version"]
    assert {"steady", "fade", "fade_unavailable", "fade_minutes"} <= set(reference["body"])
    assert reference["status"] == "computed" == reference["body"]["status"]
    assert reference["body"]["band_minutes"] > 0 and reference["body"]["steady_minutes"] > 0
    for path in ("garmin_import", "sync"):
        assert _comparable(rows[path]) == _comparable(reference), path


def test_the_strava_archive_import_leaves_the_same_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reference = _only_row(_store_by("post_sessions", tmp_path, monkeypatch))
    imported = _only_row(_store_by("strava_import", tmp_path, monkeypatch))
    print(f"strava_import: {imported['status']} v{imported['rules_version']}")
    assert imported["rules_version"] == 2
    assert _comparable(imported) == _comparable(reference)


# --- AC8 and R6: a raising summary on every path -----------------------------------------------------


@pytest.mark.parametrize("path", PATHS)
def test_ac8_a_raising_summary_stores_the_run_on_each_path(
    path: str, cli_against_app: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean = _stored(_store_by(path, tmp_path, monkeypatch))
    faulted_dir = _faulted(path, tmp_path, monkeypatch)
    faulted = _stored(faulted_dir)
    print(f"{path}: clean {clean} | faulted {faulted}")
    assert faulted == clean
    assert faulted["records"] > 0 and faulted["session_loads"] == 1
    assert faulted["laps"] > 0 and faulted["laps_read_at_set"]
    assert _rows(faulted_dir) == []


@pytest.mark.parametrize("path", PATHS)
def test_ac8_a_raising_summary_is_counted_not_saved_on_each_path(
    path: str, cli_against_app: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean_counts = _week_counts(_store_by(path, tmp_path, monkeypatch), monkeypatch)
    faulted_counts = _week_counts(_faulted(path, tmp_path, monkeypatch), monkeypatch)
    print(f"{path}: clean {clean_counts} | faulted {faulted_counts}")
    assert clean_counts["computed"] == 1 and clean_counts["not_saved"] == 0
    assert faulted_counts["not_saved"] == 1
    assert {k: v for k, v in faulted_counts.items() if k != "not_saved"} == {
        k: 0 for k in faulted_counts if k != "not_saved"
    }


@pytest.mark.parametrize("path", PATHS)
def test_ac8_the_fault_log_names_the_session_on_each_path(
    path: str, cli_against_app: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    with caplog.at_level(logging.ERROR, logger=db.logger.name):
        faulted_dir = _faulted(path, tmp_path, monkeypatch)
    session_id = _session_id(faulted_dir)
    messages = [r for r in caplog.records if r.name == db.logger.name and r.levelno == logging.ERROR]
    print(f"{path}: {[r.getMessage() for r in messages]}")
    assert [r.getMessage() for r in messages] == [f"session {session_id}: response summary not saved"]
    assert messages[0].exc_info is not None and "summary exploded" in str(messages[0].exc_info[1])


@pytest.mark.parametrize("path", PATHS)
def test_the_fill_repairs_a_not_saved_run(
    path: str, cli_against_app: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reference = _only_row(_store_by("post_sessions", tmp_path, monkeypatch, label="reference"))
    faulted_dir = _faulted(path, tmp_path, monkeypatch)
    session_id = _session_id(faulted_dir)
    assert _rows(faulted_dir) == []
    _use_store(monkeypatch, faulted_dir)
    with TestClient(app) as client:
        response = client.post(f"/sessions/{session_id}/response/recompute")
    assert response.status_code == 200, response.text
    repaired = _only_row(faulted_dir)
    print(f"{path}: repaired {repaired['status']} v{repaired['rules_version']}")
    assert _comparable(repaired) == _comparable(reference)
    counts = _week_counts(faulted_dir, monkeypatch)
    assert counts["computed"] == 1 and counts["not_saved"] == 0
