"""Why a response week has no fixed value: each week's ``reason`` (IDEA-232, the athlete's ruling of
2026-11-20 on the words; the module docstring of ``metrics/response_weeks.py``, "The reason").

``reason`` is null when the week's fixed value is served, else ``{kind, runs}``, ``kind`` the first
that holds of:

1. ``no_running``: the week holds no running session (``runs`` 0);
2. ``not_saved``: a running session of the week has no saved row (``runs``: the unsaved sessions);
3. ``no_strap_1hz``: no computed run, and every saved row is ``not_1hz`` or ``not_chest_strap``
   (``runs``: the week's running sessions);
4. ``too_few_minutes``: otherwise, computed runs under 10 band minutes or ``no_segments`` rows
   (``runs``: the week's computed runs).

The expected values are worked by hand from that table, not read back from the module. Sessions are
hand-built dicts in the shape ``weekly`` reads; the zone is UTC unless a test says otherwise.

**The adversarial probes** (the degenerate forms of each input the rule reads) are the
``test_probe_...`` tests; each one's docstring says why its outcome is the intended one.
"""

from __future__ import annotations

import datetime
import importlib.util
import sys
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api import db, main
from runcoach_api.main import app
from runcoach_api.metrics import steady_response
from runcoach_api.metrics.response_weeks import weekly
from runcoach_api.models import Session

UTC = ZoneInfo("UTC")
RULES = 2
MON = date(2026, 1, 5)
SUN = date(2026, 1, 11)

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CONTRACT = REPO / "contracts" / "openapi.yaml"
SUPPORT = TESTS / "support"
REF_PREFIX = "#/components/schemas/"


def _computed(band_minutes: int, *, rules_version: int = RULES) -> dict:
    band = [
        {"minute": 10.0 + k, "gap_pace_s_km": 300.0, "hr": 140.0 + k, "ef": 1.3 + k / 1000}
        for k in range(band_minutes)
    ]
    return {
        "rules_version": rules_version,
        "status": "computed",
        "steady_minutes": band_minutes,
        "band_minutes": band_minutes,
        "band": band,
        "steady": list(band),
        "decoupling_pct": None,
        "decoupling_unavailable": "too_few_band_minutes",
    }


def _status(status: str) -> dict:
    return {
        "rules_version": RULES,
        "status": status,
        "steady_minutes": None,
        "band_minutes": None,
        "band": [],
        "decoupling_pct": None,
        "decoupling_unavailable": None,
    }


def _session(session_id: str, start_time: str, body: dict | None) -> dict:
    return {"session_id": session_id, "start_time": start_time, "body": body}


def _reason(sessions: list[dict], zone: ZoneInfo = UTC, first: date = MON, last: date = SUN) -> list:
    result = weekly(sessions, zone, first, last, rules_version=RULES)
    reasons = [week["reason"] for week in result["weeks"]]
    print(f"  {[(w['week_start'], w['unavailable'], w['reason']) for w in result['weeks']]}")
    return reasons


# --------------------------------------------------------------------------- the four kinds


def test_a_week_with_no_running_reads_no_running():
    assert _reason([]) == [{"kind": "no_running", "runs": 0}]


def test_a_week_of_wrist_and_smart_runs_reads_no_strap_1hz_with_its_run_count():
    # The shape of 2023-08-14 on the athlete's store: four runs, none computed.
    sessions = [
        _session("w1", "2026-01-05T07:00:00+00:00", _status("not_chest_strap")),
        _session("w2", "2026-01-06T07:00:00+00:00", _status("not_chest_strap")),
        _session("s1", "2026-01-08T07:00:00+00:00", _status("not_1hz")),
        _session("s2", "2026-01-10T07:00:00+00:00", _status("not_1hz")),
    ]
    assert _reason(sessions) == [{"kind": "no_strap_1hz", "runs": 4}]
    # One run alone still reads it, counted 1.
    assert _reason(sessions[:1]) == [{"kind": "no_strap_1hz", "runs": 1}]


def test_a_week_with_an_unsaved_run_reads_not_saved_before_anything_else():
    unsaved = [
        _session("u1", "2026-01-06T07:00:00+00:00", None),
        _session("u2", "2026-01-07T07:00:00+00:00", None),
    ]
    # Beside a wrist run (which alone reads no_strap_1hz) and a computed run under 10 minutes
    # (which alone reads too_few_minutes): order 2 wins, counting the unsaved sessions only.
    beside = [
        _session("w", "2026-01-08T07:00:00+00:00", _status("not_1hz")),
        _session("c", "2026-01-09T07:00:00+00:00", _computed(3)),
    ]
    assert _reason(unsaved + beside) == [{"kind": "not_saved", "runs": 2}]
    assert _reason(unsaved[:1]) == [{"kind": "not_saved", "runs": 1}]


def test_a_week_of_strap_runs_under_ten_band_minutes_reads_too_few_minutes():
    sessions = [
        _session("a", "2026-01-06T07:00:00+00:00", _computed(4)),
        _session("b", "2026-01-08T07:00:00+00:00", _computed(5)),
    ]
    assert _reason(sessions) == [{"kind": "too_few_minutes", "runs": 2}]


def test_a_served_week_has_no_reason():
    sessions = [
        _session("a", "2026-01-06T07:00:00+00:00", _computed(5)),
        _session("b", "2026-01-08T07:00:00+00:00", _computed(5)),
        # A wrist run beside a served week changes nothing.
        _session("w", "2026-01-09T07:00:00+00:00", _status("not_chest_strap")),
    ]
    result = weekly(sessions, UTC, MON, SUN, rules_version=RULES)
    (week,) = result["weeks"]
    assert week["unavailable"] is None and week["hr_at_reference_bpm"] is not None
    assert week["reason"] is None


def test_a_no_segments_week_reads_too_few_minutes():
    """A 1 Hz strap run whose minutes were all unsteady: the ruled words have no phrase for it, and
    "too few minutes" is true of it. No run is computed, so ``runs`` is 0."""
    sessions = [_session("n", "2026-01-06T07:00:00+00:00", _status("no_segments"))]
    assert _reason(sessions) == [{"kind": "too_few_minutes", "runs": 0}]
    # Beside a wrist run it is still not no_strap_1hz: not every saved row is not_1hz or not_chest_strap.
    sessions.append(_session("w", "2026-01-07T07:00:00+00:00", _status("not_chest_strap")))
    assert _reason(sessions) == [{"kind": "too_few_minutes", "runs": 0}]


# --------------------------------------------------------------------------- adversarial probes


def test_probe_a_computed_run_with_no_band_minute_beside_a_wrist_run_is_too_few_minutes_counted_one():
    """Order 4, ``runs`` 1: the week has a computed run, so it is not no_strap_1hz; ``runs`` counts
    computed runs, not runs with a band minute (the week's fixed ``runs`` is 0)."""
    sessions = [
        _session("c", "2026-01-06T07:00:00+00:00", _computed(0)),
        _session("w", "2026-01-07T07:00:00+00:00", _status("not_chest_strap")),
    ]
    result = weekly(sessions, UTC, MON, SUN, rules_version=RULES)
    (week,) = result["weeks"]
    assert week["runs"] == 0
    assert week["reason"] == {"kind": "too_few_minutes", "runs": 1}


def test_probe_a_session_outside_the_range_is_ignored():
    """An unsaved run the day before the range and the day after it moves no reason: the week still
    holds no running."""
    sessions = [
        _session("before", "2026-01-04T23:59:00+00:00", None),
        _session("after", "2026-01-12T00:00:00+00:00", None),
    ]
    assert _reason(sessions) == [{"kind": "no_running", "runs": 0}]


def test_probe_an_unknown_status_is_still_refused_naming_the_session():
    sessions = [_session("odd", "2026-01-06T07:00:00+00:00", _status("treadmill"))]
    with pytest.raises(ValueError, match="'odd'"):
        weekly(sessions, UTC, MON, SUN, rules_version=RULES)


def test_probe_an_older_rules_computed_run_counts_as_computed():
    """A row saved under older rules is still computed: it is served and counted computed, so the
    week reads too_few_minutes (or is served), never no_strap_1hz."""
    sessions = [_session("old", "2026-01-06T07:00:00+00:00", _computed(4, rules_version=1))]
    assert _reason(sessions) == [{"kind": "too_few_minutes", "runs": 1}]
    sessions = [_session("old", "2026-01-06T07:00:00+00:00", _computed(10, rules_version=1))]
    assert _reason(sessions) == [None]


def test_probe_the_local_date_decides_which_week_a_reason_moves():
    """23:59 local on a Sunday is that week; 00:00 local on the Monday is the next. In Vancouver
    (UTC-8 in January) the UTC instants are 07:59 and 08:00 on the Monday."""
    zone = ZoneInfo("America/Vancouver")
    sunday_late = _session("sun", "2026-01-12T07:59:00+00:00", None)
    monday_early = _session("mon", "2026-01-12T08:00:00+00:00", _status("not_1hz"))
    reasons = _reason([sunday_late, monday_early], zone, MON, date(2026, 1, 18))
    assert reasons == [{"kind": "not_saved", "runs": 1}, {"kind": "no_strap_1hz", "runs": 1}]
    # In UTC both fall on the Monday, in the second week.
    reasons = _reason([sunday_late, monday_early], UTC, MON, date(2026, 1, 18))
    assert reasons == [{"kind": "no_running", "runs": 0}, {"kind": "not_saved", "runs": 1}]


def test_probe_ten_band_minutes_is_served_and_nine_is_too_few():
    ten = [_session("a", "2026-01-06T07:00:00+00:00", _computed(10))]
    nine = [_session("a", "2026-01-06T07:00:00+00:00", _computed(9))]
    assert _reason(ten) == [None]
    assert _reason(nine) == [{"kind": "too_few_minutes", "runs": 1}]


# --------------------------------------------------------------------------- the route and the contract


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


contract_validate = _load("contract_validate")
contract_walk = _load("contract_walk")


def _persist(session_id: str, start_time: str) -> None:
    conn = db.get_connection()
    try:
        db.init_schema(conn)
        session = Session(
            session_id=session_id,
            sport="running",
            source_vendor="garmin",
            start_time=start_time,
            source_device="fr945",
        )
        db.persist(conn, session, [], [], {})
    finally:
        conn.close()


def _write(session_id: str, body: dict) -> None:
    conn = db.get_connection()
    try:
        db._write_session_response(conn, session_id, body)
        conn.commit()
    finally:
        conn.close()


def _sql(statement: str, *args) -> None:
    conn = db.get_connection()
    try:
        conn.execute(statement, args)
        conn.commit()
    finally:
        conn.close()


def test_the_reason_is_in_the_contract_and_the_served_reply_validates(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(main, "_utcnow", lambda: datetime.datetime(2026, 11, 18, 12, 0, tzinfo=datetime.UTC))
    # Four weeks from 2026-10-12: nothing; a not_1hz run (persist's own row); a run with no row;
    # a computed run of 11 band minutes.
    _persist("s-wrist", "2026-10-20T07:00:00+00:00")
    _persist("s-unsaved", "2026-10-27T07:00:00+00:00")
    _sql("DELETE FROM session_response WHERE session_id = ?", "s-unsaved")
    _persist("s-strap", "2026-11-03T07:00:00+00:00")
    body = _computed(11, rules_version=steady_response.RULES_VERSION)
    _write("s-strap", body)
    response = TestClient(app).get("/metrics/response", params={"from": "2026-10-12", "to": "2026-11-08"})
    assert response.status_code == 200, response.text
    reply = response.json()
    print(f"  {[(w['week_start'], w['unavailable'], w['reason']) for w in reply['weeks']]}")
    assert [w["reason"] for w in reply["weeks"]] == [
        {"kind": "no_running", "runs": 0},
        {"kind": "no_strap_1hz", "runs": 1},
        {"kind": "not_saved", "runs": 1},
        None,
    ]
    # The fixed fields keep their values and meaning.
    assert [w["unavailable"] for w in reply["weeks"]] == ["no_runs", "no_runs", "no_runs", None]

    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    schema = {"$ref": f"{REF_PREFIX}ResponseMetrics"}
    assert contract_validate.validate(contract, schema, reply) == []
    week_schema = contract["components"]["schemas"]["ResponseWeek"]
    assert "reason" in week_schema["required"]
    reason = week_schema["properties"]["reason"]
    assert reason["nullable"] is True and reason["allOf"] == [{"$ref": f"{REF_PREFIX}ResponseWeekReason"}]
    component = contract["components"]["schemas"]["ResponseWeekReason"]
    assert sorted(component["required"]) == ["kind", "runs"]
    assert component["properties"]["kind"]["enum"] == [
        "no_running",
        "not_saved",
        "no_strap_1hz",
        "too_few_minutes",
    ]
    # The served schema says the same.
    built = app.openapi()["components"]["schemas"]
    assert "reason" in built["ResponseWeek"]["required"]
    assert sorted(built["ResponseWeekReason"]["properties"]["kind"]["enum"]) == sorted(
        component["properties"]["kind"]["enum"]
    )
    assert contract_walk.normalised(
        built["ResponseWeek"]["properties"]["reason"]
    ) == contract_walk.normalised(reason)

    # The validation can fail on the reason: an unknown kind, a missing key, a string runs.
    def broken(change) -> list[str]:
        import copy

        changed = copy.deepcopy(reply)
        change(changed["weeks"][0])
        return contract_validate.validate(contract, schema, changed)

    assert broken(lambda w: w.pop("reason"))
    assert broken(lambda w: w.update(reason={"kind": "rain", "runs": 0}))
    assert broken(lambda w: w.update(reason={"kind": "no_running"}))
    assert broken(lambda w: w.update(reason={"kind": "no_running", "runs": "0"}))
    # The contract's example carries it and validates.
    example = contract["components"]["schemas"]["ResponseMetrics"]["example"]
    assert all("reason" in w for w in example["weeks"])
    assert contract_validate.validate(contract, schema, example) == []
