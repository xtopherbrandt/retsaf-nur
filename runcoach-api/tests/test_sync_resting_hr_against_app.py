"""F036 AC11 end to end: ``runcoach sync`` of a day with two all-day files, against the served app.

``runcoach sync`` runs through Typer's ``CliRunner`` on the harness in
``tests/support/against_app.py``: ``runcoach_cli.api_client.client`` is a ``TestClient(app)``, so the
served-contract checks' ``/openapi.json`` read, every ``POST /sessions`` upload and the
``GET /resting-hr`` read that follows are answered by the real routes on the isolated store (the
autouse ``isolated_data_dir``). ``FakeGarmin`` stands in for Garmin Connect. Nothing reaches the
network: the autouse ``_no_network`` below refuses every socket connection off the loopback and
every ``curl_cffi`` entry point, and no token is read.

The files, by their rows in ``fixtures/README.md``: ``sample_run`` is a real run (run proof yes).
``monitoring/rhr_fr235_settled`` and ``monitoring/rhr_fr235_daytime`` are trimmed copies of two
real all-day files of one watch and one day, 2021-06-14: the first holds the day's closing reading
(settled, 51 / 51), the second a reading from before the day closed. They are evidence about
all-day files, not about a run. The day and the two figures are the only values of the fixtures
written here, as the README's table writes them; every other value stays in the files.

The day zip of the synced day holds the run, then the two all-day files as the harness's
``extras``. The sync's own day (2026-10-10) is the day Connect is asked for; the rows are dated by
the watch's clock inside the files.
"""

from __future__ import annotations

import copy
import importlib.util
import io
import re
import socket
import sys
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("runcoach_cli")

from runcoach_cli.commands import sync

FIXTURES = Path(__file__).parent / "fixtures"
SUPPORT = Path(__file__).parent / "support"


def _load_support(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


against_app = _load_support("against_app")

# The harness; cli_against_app is a fixture pytest finds here.
cli_against_app = against_app.cli_against_app
FakeGarmin = against_app.FakeGarmin
_zip = against_app._zip
_run = against_app._run
_serve = against_app._serve

SYNC_DAY = date(2026, 10, 10)
RUN_ENTRY = "1_ACTIVITY.fit"
SETTLED = "rhr_fr235_settled"
DAYTIME = "rhr_fr235_daytime"
# What GET /resting-hr serves for the day: its closing reading, whichever file came first.
SERVED = [("2021-06-14", "settled", 51, 51)]
LINE = re.compile(r"Resting HR: 2 files \(days stored (\d+), updated (\d+), unchanged (\d+)\)")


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


def _day(*all_day_files: str) -> FakeGarmin:
    """One day of Connect: a day zip with the run, then the named all-day files in the order given."""
    run = (FIXTURES / "sample_run.fit").read_bytes()
    extras = [
        (f"{n + 2}_WELLNESS.fit", (FIXTURES / "monitoring" / f"{name}.fit").read_bytes())
        for n, name in enumerate(all_day_files)
    ]
    return FakeGarmin([], {}, {SYNC_DAY: _zip([(RUN_ENTRY, run)])}, extras={SYNC_DAY: extras})


def _sync(monkeypatch: pytest.MonkeyPatch, fake: FakeGarmin) -> tuple[list[str], tuple[int, int, int]]:
    """Sync the day: the output's lines and the ``Resting HR`` line's (stored, updated, unchanged)."""
    _serve(monkeypatch, fake)
    result = _run("sync", "--since", SYNC_DAY.isoformat())
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert not any(line.startswith("Failed:") for line in lines)
    matches = [m for m in map(LINE.fullmatch, lines) if m]
    assert len(matches) == 1, lines
    assert lines.index(matches[0].group(0)) == lines.index("No night: 0") + 1
    stored, updated, unchanged = (int(n) for n in matches[0].groups())
    return lines, (stored, updated, unchanged)


def _served(client: TestClient) -> list[tuple[Any, ...]]:
    """The rows of ``GET /resting-hr`` as (day, state, the day's figure, the 7-day figure)."""
    response = client.get("/resting-hr")
    assert response.status_code == 200, response.status_code
    return [
        (row["day"], row["state"], row["garmin_day_bpm"], row["garmin_7day_avg_bpm"])
        for row in response.json()["rows"]
    ]


def _runs(client: TestClient) -> list[str]:
    response = client.get("/sessions", params={"limit": 200})
    assert response.status_code == 200, response.status_code
    return [row["sport"] for row in response.json()["items"]]


@pytest.mark.parametrize(
    ("order", "updated", "unchanged"),
    [
        # The closing reading first: the earlier reading that follows does not outrank it.
        ((SETTLED, DAYTIME), 0, 1),
        # The earlier reading first: the closing reading that follows replaces it.
        ((DAYTIME, SETTLED), 1, 0),
    ],
    ids=["closing_reading_first", "closing_reading_second"],
)
def test_a_day_zip_with_two_reading_files_and_a_run_syncs_against_the_app(
    cli_against_app: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    order: tuple[str, str],
    updated: int,
    unchanged: int,
) -> None:
    """The served ``/openapi.json`` passes the three checks; the two all-day files are counted on
    the ``Resting HR`` line (not failed, exit 0), their one day stored once; the run of the same
    zip is stored as any run is, and ``GET /resting-hr`` serves the day's closing reading."""
    client = cli_against_app
    fake = _day(*order)
    with zipfile.ZipFile(io.BytesIO(fake.snapshots[SYNC_DAY])) as archive:
        assert archive.namelist() == [RUN_ENTRY, "2_WELLNESS.fit", "3_WELLNESS.fit"]

    lines, (stored, was_updated, was_unchanged) = _sync(monkeypatch, fake)

    assert stored == 1
    # Two files of one day and one watch: the first is stored and the second is either an update
    # or no change. Their sum is the same in any upload order; how it divides is not, so the split
    # asserted below belongs to this zip's entry order (the other order is the other case).
    assert was_updated + was_unchanged == 1
    assert (was_updated, was_unchanged) == (updated, unchanged)
    assert "Stored: 1" in lines
    assert "Already stored: 0" in lines
    assert "Not an activity: 0" in lines
    assert _runs(client) == ["running"]
    served = _served(client)
    print(served)
    assert served == SERVED


def test_a_second_sync_of_the_day_is_all_unchanged(
    cli_against_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Synced again, both files are counted and neither changes a row; the run is already stored."""
    client = cli_against_app
    _sync(monkeypatch, _day(SETTLED, DAYTIME))
    before = _served(client)
    assert before == SERVED

    lines, changes = _sync(monkeypatch, _day(SETTLED, DAYTIME))

    assert "Resting HR: 2 files (days stored 0, updated 0, unchanged 2)" in lines
    assert changes == (0, 0, 2)
    assert "Stored: 0" in lines
    assert "Already stored: 1" in lines
    assert _runs(client) == ["running"]
    assert _served(client) == before


def test_the_contract_check_passes_against_the_real_app() -> None:
    """The CLI's daily-resting-HR check reads the app's own ``openapi()``: ``IngestRestingHr`` is a
    defined component. It goes false on a copy of the same document with that one component taken
    out, while the two older checks still pass on the copy, so a pass is the document's, not the
    check's default."""
    from runcoach_api.main import app

    doc = app.openapi()
    assert sync._lists_switch(doc) is True
    assert sync._lists_no_night(doc) is True
    assert sync._defines_resting_hr(doc) is True

    without = copy.deepcopy(doc)
    del without["components"]["schemas"][sync.INGEST_RESTING_HR_SCHEMA]
    assert sync._defines_resting_hr(without) is False
    assert sync._lists_switch(without) is True
    assert sync._lists_no_night(without) is True
