"""``runcoach response`` against the served app (F037 AC11, the against-the-app half; reference
section 8; F038 AC10's tied columns, reference section 5).

The command runs through Typer's ``CliRunner`` on the harness in ``tests/support/against_app.py``:
``runcoach_cli.api_client.client`` is a ``TestClient(app)``, so ``GET /metrics/response`` answers on
the isolated store (the autouse ``isolated_data_dir``, zone UTC). ``main._utcnow`` is frozen, so the
range a lone ``--since`` opens ends on a known week.

**The store** is AC6's, written through ``db`` as ``test_metrics_response_route.py`` writes it: two
running sessions persisted by hand (``persist`` saves each a ``not_1hz`` row), each row then written
over with ``db._write_session_response`` as ``computed`` with 6 and 5 band minutes. The week's 11
heart rates are 140-145 and 150-154 (median 145.0) and its efficiencies 1.30-1.35 and 1.40-1.44
(median 1.35), by hand. No run has 20 band minutes, so none has a decoupling value.

The line layout is the one ``runcoach-cli/tests/test_response_command.py`` pins; the lines are
spelled again here, since the two test trees cannot import each other.
"""

from __future__ import annotations

import datetime
import importlib.util
import sys
from pathlib import Path

import pytest
from runcoach_api import db, main
from runcoach_api.models import Session

SUPPORT = Path(__file__).parent / "support"


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


against_app = _load_by_path("against_app", SUPPORT / "against_app.py")
cli_against_app = against_app.cli_against_app
_run = against_app._run

MONDAY = "2026-11-02"
SUNDAY = "2026-11-08"
MONDAY_RUN = ("s-response-cli-monday", "2026-11-02T07:00:00+00:00")
SUNDAY_RUN = ("s-response-cli-sunday", "2026-11-08T18:30:00+00:00")
MONDAY_HR = [140.0, 141.0, 142.0, 143.0, 144.0, 145.0]
MONDAY_EF = [1.30, 1.31, 1.32, 1.33, 1.34, 1.35]
SUNDAY_HR = [150.0, 151.0, 152.0, 153.0, 154.0]
SUNDAY_EF = [1.40, 1.41, 1.42, 1.43, 1.44]
NOW = datetime.datetime(2026, 11, 18, 12, 0, tzinfo=datetime.UTC)

HEADER = (
    "Week of     Band min  HR at 4:45-5:15     EF  Runs"
    "  Tied band  Tied min  Tied HR  Tied EF         Threshold"
)
# No race or threshold workout is stored, so the week with runs has no threshold (F038 reference
# section 4) and the weeks with none print nothing in the tied columns; their note says no running.
AC6_WEEK = "2026-11-02        11            145.0  1.350     2  no threshold"
EMPTY_WEEKS = [
    "2026-11-09         0                -      -     0  no running",
    "2026-11-16         0                -      -     0  no running",
]
COUNTS = "Computed 2, not 1 Hz 0, not chest strap 0, no segments 0, not saved 0, older rules 0"


@pytest.fixture
def store(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An initialised store under the per-test data dir, the API's clock frozen at ``NOW``."""
    monkeypatch.setattr(main, "_utcnow", lambda: NOW)
    conn = db.get_connection()
    try:
        db.init_schema(conn)
    finally:
        conn.close()
    return isolated_data_dir


def _computed(session_id: str, start_time: str, hrs: list[float], efs: list[float]) -> None:
    """A running session whose saved row is ``computed`` with one band minute per (hr, ef) pair."""
    conn = db.get_connection()
    try:
        session = Session(
            session_id=session_id,
            sport="running",
            source_vendor="garmin",
            start_time=start_time,
            source_device="fr945",
        )
        db.persist(conn, session, [], [], {})
        band = [
            {"minute": 10.0 + i, "gap_pace_s_km": 300.0, "hr": hr, "ef": ef}
            for i, (hr, ef) in enumerate(zip(hrs, efs, strict=True))
        ]
        # A body at the current rules: every steady minute in ``steady`` (here all in band) and
        # the fade keys of a run under 90 minutes, so the counts line reads "older rules 0".
        body = {
            "rules_version": 2,
            "status": "computed",
            "steady_minutes": len(band),
            "band_minutes": len(band),
            "steady": [dict(m) for m in band],
            "band": band,
            "decoupling_pct": None,
            "decoupling_unavailable": "too_few_band_minutes",
            "fade": None,
            "fade_unavailable": "short_run",
            "fade_minutes": None,
        }
        db._write_session_response(conn, session_id, body)
        conn.commit()
    finally:
        conn.close()


def _ac6_store() -> None:
    _computed(*MONDAY_RUN, MONDAY_HR, MONDAY_EF)
    _computed(*SUNDAY_RUN, SUNDAY_HR, SUNDAY_EF)


def test_ac11_against_the_app(store, cli_against_app) -> None:
    _ac6_store()

    result = _run("response", "--since", MONDAY)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        HEADER,
        AC6_WEEK,
        *EMPTY_WEEKS,
        "",
        "Runs with decoupling:",
        "  none",
        "",
        COUNTS,
    ]


def test_ac10_the_tied_columns_against_the_app(store, cli_against_app) -> None:
    """The phrase comes from the real route: the store holds no tagged race and no threshold
    workout, so the week's two computed runs have no threshold and the week is ``no_threshold``."""
    _ac6_store()

    result = _run("response", "--since", MONDAY, "--until", SUNDAY)

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[:3] == [HEADER, AC6_WEEK, ""]
    assert lines[3] == "Runs with decoupling:"
    assert "Tied band: not served by this API" not in result.output
    assert "Threshold could not be read" not in result.output


def test_ac11_a_one_week_range_against_the_app(store, cli_against_app) -> None:
    _ac6_store()

    result = _run("response", "--since", MONDAY, "--until", SUNDAY)

    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[:2] == [HEADER, AC6_WEEK]
    assert result.output.splitlines()[-1] == COUNTS


def test_ac11_until_before_since_against_the_app(store, cli_against_app) -> None:
    _ac6_store()

    result = _run("response", "--since", SUNDAY, "--until", "2026-11-01")

    assert result.exit_code == 1, result.output
    assert "API returned 422: query.from:" in result.output
    assert HEADER not in result.output


def test_a_run_with_no_saved_row_prints_the_fill_hint_against_the_app(store, cli_against_app) -> None:
    _ac6_store()
    conn = db.get_connection()
    try:
        conn.execute(f"DELETE FROM {db.SESSION_RESPONSE_TABLE} WHERE session_id = ?", (SUNDAY_RUN[0],))
        conn.commit()
    finally:
        conn.close()

    result = _run("response", "--since", MONDAY, "--until", SUNDAY)

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[-2] == "Computed 1, not 1 Hz 0, not chest strap 0, no segments 0, not saved 1, older rules 0"
    assert lines[-1] == "Some runs have no current summary: run `runcoach response fill` to save them."
