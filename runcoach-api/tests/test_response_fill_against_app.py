"""F037 AC9 end to end: ``runcoach response fill`` against the served app, not a mock.

``runcoach response fill`` runs through Typer's ``CliRunner`` with ``runcoach_cli.api_client.client``
set to a ``TestClient(app)`` (the ``cli_against_app`` harness of ``tests/support/against_app.py``), so
its walk over ``GET /sessions`` and each ``POST /sessions/{id}/response/recompute`` are answered by
the real routes on the isolated store (the autouse ``isolated_data_dir``).

**The store** holds three running sessions. Two are uploaded through ``POST /sessions``:
``strap_run_hrv`` and ``sample_run``, whose rows in ``fixtures/README.md`` both read kind ``real run``,
1 Hz, FR945 LTE with an HRM-Pro Plus, run proof ``yes``. The third is persisted by hand with
``recording_interval`` ``smart`` and a chest strap, so it is saved ``not_1hz`` (reference section 2).
Each save writes a ``session_response`` row; the test deletes every row before the fill, so the
store starts as AC9 has it: three running sessions and no rows.

**The oracle** is the ``session_response`` table read with SQL: three rows after the fill, each
status as printed, and after a second fill every row's columns and body bytes are equal.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api.models import Session

pytest.importorskip("runcoach_cli")

TESTS = Path(__file__).parent
FIXTURES = TESTS / "fixtures"
SUPPORT = TESTS / "support"
UPLOADED = ("strap_run_hrv.fit", "sample_run.fit")
SMART_ID = "smart-recorded-run"


def _load_support(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


against_app = _load_support("against_app")
# The harness's fixture, bound here so pytest finds it.
cli_against_app = against_app.cli_against_app
_run = against_app._run


def _rows() -> list[tuple]:
    conn = db.get_connection()
    try:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT session_id, rules_version, status, body FROM session_response ORDER BY session_id"
            ).fetchall()
        ]
    finally:
        conn.close()


def _three_running_sessions_and_no_rows(client: TestClient) -> dict[str, str]:
    """Store the three running sessions, delete their rows, and return each id's expected status."""
    expected: dict[str, str] = {}
    for name in UPLOADED:
        response = client.post("/sessions", files={"file": (name, (FIXTURES / name).read_bytes())})
        assert response.status_code == 201, response.text
        expected[response.json()["session_id"]] = "computed"
    smart = Session(
        session_id=SMART_ID,
        sport="running",
        source_vendor="garmin",
        start_time="2026-11-02T07:00:00+00:00",
        source_device="fr945",
        recording_interval="smart",
        hr_source="chest_strap",
    )
    conn = db.get_connection()
    try:
        db.persist(conn, smart, [], [], {})
        assert len(conn.execute("SELECT session_id FROM session_response").fetchall()) == 3
        conn.execute("DELETE FROM session_response")
        conn.commit()
    finally:
        conn.close()
    expected[SMART_ID] = "not_1hz"
    assert _rows() == []
    return expected


def test_ac9_the_fill_against_the_app_computes_three_sessions(cli_against_app: TestClient) -> None:
    expected = _three_running_sessions_and_no_rows(cli_against_app)

    result = _run("response", "fill")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines == [
        "Computed: 2",
        "Not 1 Hz: 1",
        "Not chest strap: 0",
        "No segments: 0",
        "Failed: 0",
    ]
    rows = _rows()
    assert {row[0]: row[2] for row in rows} == expected
    assert {row[1] for row in rows} == {2}


def test_ac9_a_second_fill_against_the_app_leaves_every_row_equal(cli_against_app: TestClient) -> None:
    _three_running_sessions_and_no_rows(cli_against_app)
    first = _run("response", "fill")
    assert first.exit_code == 0, first.output
    after_first = _rows()
    assert len(after_first) == 3

    second = _run("response", "fill")

    assert second.exit_code == 0, second.output
    assert second.output == first.output
    after_second = _rows()
    assert after_second == after_first
    for before, after in zip(after_first, after_second, strict=True):
        assert isinstance(before[3], str)
        assert before[3].encode("utf-8") == after[3].encode("utf-8")
