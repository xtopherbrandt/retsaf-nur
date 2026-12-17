"""``GET /metrics/response`` (F037 AC6, AC7 and AC10 over HTTP, AC13's contract for the route;
reference sections 6 and 8).

**The store** is written through ``db``, never by upload: each running session is persisted by
hand with no recording interval (so ``persist`` saves it a ``not_1hz`` row), and a computed run's
row is then written over it with ``db._write_session_response`` from a body built here, its band
minutes chosen so the week's medians are known by hand. A run with no row has its row deleted; a
store last opened before the feature has the whole table dropped.

**The oracle** for each week is hand arithmetic on the band minutes written here (the AC6 week's
11 heart rates are 140-145 and 150-154, median 145; its efficiencies 1.30-1.35 and 1.40-1.44,
median 1.35), never the weekly module's own output.

**The clock and the zone**: ``main._utcnow`` is frozen per test, and the zone is set in this file's
own config (the conftest pins UTC): Europe/Berlin for AC6, America/Vancouver for AC7 and the
default range, each beside a UTC contrast where the zone is what decides the answer.

**The tied week** (F038 AC7, AC9 and AC13 over HTTP; reference sections 2, 4 and 5): a computed
row on the current rules also lists its steady minutes, the band minutes at 300 s/km, any tied-only
minutes at 320 s/km and any other steady minutes at 400 s/km. Two 30-minute races at 270 s/km,
stored through ``db.persist`` with their records on 2026-10-26 and 2026-11-01, give a threshold
near 270 s/km, whose tied band (about 307-338 s/km) holds 320 and neither 300 nor 400. The oracle
for a run's threshold is ``threshold_pace.estimate`` over the same stored rows at the run's start
less 1 us, never a literal pace (the log-speed filter does not round-trip); the tied medians are
hand arithmetic on the tied minutes written here (heart rates 160-170, median 165; efficiencies
1.20-1.30, median 1.25).
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api import db, main
from runcoach_api.config import AppConfig
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.main import app
from runcoach_api.metrics import response_weeks, riegel_b, steady_response, threshold_pace
from runcoach_api.models import Context, Record, Session

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CONTRACT = REPO / "contracts" / "openapi.yaml"
SUPPORT = TESTS / "support"
PATH = "/metrics/response"
REF_PREFIX = "#/components/schemas/"
COMPONENTS = [
    "ResponseBand",
    "ResponseCounts",
    "ResponseMetrics",
    "ResponseRun",
    "ResponseRunsByThreshold",
    "ResponseTiedBand",
    "ResponseTiedWeek",
    "ResponseWeek",
    "ResponseWeekReason",
]
#: A steady minute's GAP pace: in the fixed band only, in the tied band only, in neither.
BAND_PACE, TIED_PACE, OTHER_PACE = 300.0, 320.0, 400.0
TIED_HR = [160.0, 161.0, 162.0, 163.0, 164.0, 165.0, 166.0, 167.0, 168.0, 169.0, 170.0]
TIED_EF = [1.20, 1.21, 1.22, 1.23, 1.24, 1.25, 1.26, 1.27, 1.28, 1.29, 1.30]
RACES = (
    datetime.datetime(2026, 10, 26, 7, 0, tzinfo=datetime.UTC),
    datetime.datetime(2026, 11, 1, 7, 0, tzinfo=datetime.UTC),
)
RACE_S = 1800.0
RACE_PACE = 270.0
NO_RUNS_BY_THRESHOLD = {"tied": 0, "threshold_low": 0, "no_threshold": 0, "run_fill": 0}
NEW_TOP_KEYS = {"tied_band", "tied_unavailable", "b_used", "b_fallback_reason"}
NEW_RUN_KEYS = {"threshold_s_km", "threshold_confidence", "tied_minutes"}
NEW_WEEK_KEYS = {"tied", "reason"}

MONDAY = "2026-11-02"
WEDNESDAY = "2026-11-04"
SUNDAY = "2026-11-08"
MONDAY_RUN = ("s-response-monday", "2026-11-02T07:00:00+00:00")
# 23:30 on the Sunday in Berlin: still the same local week.
SUNDAY_RUN = ("s-response-sunday", "2026-11-08T22:30:00+00:00")
MONDAY_HR = [140.0, 141.0, 142.0, 143.0, 144.0, 145.0]
MONDAY_EF = [1.30, 1.31, 1.32, 1.33, 1.34, 1.35]
SUNDAY_HR = [150.0, 151.0, 152.0, 153.0, 154.0]
SUNDAY_EF = [1.40, 1.41, 1.42, 1.43, 1.44]
NOW = datetime.datetime(2026, 11, 18, 12, 0, tzinfo=datetime.UTC)
ZERO_COUNTS = {
    "computed": 0,
    "not_1hz": 0,
    "not_chest_strap": 0,
    "no_segments": 0,
    "not_saved": 0,
    "older_rules": 0,
}


def _load(name: str):
    """``tests/`` is not a package (importlib mode), so a sibling module loads from its path."""
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


contract_walk = _load("contract_walk")
contract_validate = _load("contract_validate")


@pytest.fixture
def athlete(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    """``athlete("America/Vancouver", now)``: this file's own config with that zone, the clock frozen
    at ``now`` through ``main._utcnow``, and an initialised store under the per-test data dir."""

    def _set(zone: str, now: datetime.datetime = NOW) -> None:
        config = AppConfig(
            host="127.0.0.1",
            port=8000,
            data_dir=isolated_data_dir,
            resting_hrv_profile_names=[],
            threshold_workout_names=[],
            athlete_timezone=zone,
        )
        monkeypatch.setattr(db.config_module, "load_config", lambda *a, **k: config)
        db._load_config_cached.cache_clear()
        monkeypatch.setattr(main, "_utcnow", lambda: now)
        conn = db.get_connection()
        try:
            db.init_schema(conn)
        finally:
            conn.close()

    return _set


def _persist(session_id: str, start_time: str, sport: str = "running", **fields) -> str:
    """One session persisted by hand; a running one gets ``persist``'s own ``not_1hz`` row."""
    base = {
        "session_id": session_id,
        "sport": sport,
        "source_vendor": "garmin",
        "start_time": start_time,
        "source_device": "fr945",
    }
    base.update(fields)
    conn = db.get_connection()
    try:
        db.persist(conn, Session(**base), [], [], {})
    finally:
        conn.close()
    return session_id


def _computed(
    session_id: str,
    start_time: str,
    hrs,
    efs,
    *,
    rules_version: int = steady_response.RULES_VERSION,
    extra_steady: int = 0,
    tied_hrs=(),
    tied_efs=(),
) -> str:
    """A running session whose saved row is ``computed`` with one band minute per (hr, ef) pair, one
    tied-only minute per (tied hr, tied ef) pair and ``extra_steady`` steady minutes in neither band.
    A row on the current rules lists every steady minute in ``steady``; an older one has no list."""
    _persist(session_id, start_time)
    band = [
        {"minute": 10.0 + i, "gap_pace_s_km": BAND_PACE, "hr": hr, "ef": ef}
        for i, (hr, ef) in enumerate(zip(hrs, efs))
    ]
    tied = [
        {"minute": 10.0 + len(band) + i, "gap_pace_s_km": TIED_PACE, "hr": hr, "ef": ef}
        for i, (hr, ef) in enumerate(zip(tied_hrs, tied_efs))
    ]
    other = [
        {"minute": 10.0 + len(band) + len(tied) + i, "gap_pace_s_km": OTHER_PACE, "hr": 130.0, "ef": 1.0}
        for i in range(extra_steady)
    ]
    body = {
        "rules_version": rules_version,
        "status": "computed",
        "steady_minutes": len(band) + len(tied) + extra_steady,
        "band_minutes": len(band),
        "band": band,
        "decoupling_pct": None,
        "decoupling_unavailable": "too_few_band_minutes",
    }
    if rules_version >= steady_response.RULES_VERSION:
        body["steady"] = band + tied + other
    conn = db.get_connection()
    try:
        db._write_session_response(conn, session_id, body)
        conn.commit()
    finally:
        conn.close()
    return session_id


def _sql(statement: str, *args) -> list:
    conn = db.get_connection()
    try:
        rows = conn.execute(statement, args).fetchall()
        conn.commit()
    finally:
        conn.close()
    return rows


def _get(**params) -> dict:
    response = TestClient(app).get(PATH, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _refused(**params) -> list:
    response = TestClient(app).get(PATH, params=params)
    print(f"  {params} -> {response.status_code} {response.text}")
    assert response.status_code == 422, response.text
    return response.json()["detail"]


def _week(reply: dict, week_start: str) -> dict:
    (week,) = [w for w in reply["weeks"] if w["week_start"] == week_start]
    return week


def _untied(unavailable: str, **by_threshold: int) -> dict:
    """A week's ``tied`` with no tied minute: every value null or zero, the runs counted as given."""
    return {
        "minutes": 0,
        "runs": 0,
        "threshold_from_s_km": None,
        "threshold_to_s_km": None,
        "threshold_confidence": None,
        "hr_bpm": None,
        "ef": None,
        "runs_by_threshold": {**NO_RUNS_BY_THRESHOLD, **by_threshold},
        "unavailable": unavailable,
    }


def _race(start: datetime.datetime) -> str:
    """One 30-minute race at ``RACE_PACE`` on flat ground, stored through ``db.persist`` with its
    records and tagged a race, so the threshold reader admits it."""
    start_time = start.isoformat()
    speed = 1000.0 / RACE_PACE
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        sport="running",
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        activity_tag="race",
        timer_time_s=RACE_S,
        quality_flags=[],
        summary={"duration_s": RACE_S},
        context=Context(),
    )
    records = [
        Record(t=float(t), distance=t * speed, speed=speed, altitude=100.0, heart_rate=170.0)
        for t in range(int(RACE_S) + 1)
    ]
    conn = db.get_connection()
    try:
        db.persist(conn, session, records, [], {})
    finally:
        conn.close()
    return session.session_id


def _races() -> None:
    for start in RACES:
        _race(start)


def _expected_threshold(start_time: str) -> threshold_pace.ThresholdPace:
    """The oracle for a run's threshold: ``estimate`` over the stored rows at its start less 1 us."""
    conn = db.get_connection()
    try:
        rows, _unreadable = db.read_threshold_effort_rows(conn, [])
    finally:
        conn.close()
    start = datetime.datetime.fromisoformat(start_time)
    return threshold_pace.estimate(rows, start - datetime.timedelta(microseconds=1), riegel_b.POPULATION_B)


def _f037(reply: dict) -> dict:
    """The reply with every field added after F037 dropped (F038's and the week's ``reason``):
    what F037 served."""
    out = {k: v for k, v in reply.items() if k not in NEW_TOP_KEYS}
    out["weeks"] = [{k: v for k, v in w.items() if k not in NEW_WEEK_KEYS} for w in reply["weeks"]]
    out["runs"] = [{k: v for k, v in r.items() if k not in NEW_RUN_KEYS} for r in reply["runs"]]
    return out


def _ac6_store() -> None:
    _computed(*MONDAY_RUN, MONDAY_HR, MONDAY_EF)
    _computed(*SUNDAY_RUN, SUNDAY_HR, SUNDAY_EF)


# --- AC6: the week -----------------------------------------------------------------------------------


def test_ac6_the_week_over_the_route(athlete) -> None:
    athlete("Europe/Berlin")
    _ac6_store()
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    print(f"  {reply}")
    assert reply["weeks"] == [
        {
            "week_start": MONDAY,
            "band_minutes": 11,
            "runs": 2,
            "steady_minutes": 11,
            "hr_at_reference_bpm": 145.0,
            "ef": 1.35,
            "unavailable": None,
            "reason": None,
            "tied": _untied("no_threshold", no_threshold=2),
        }
    ]
    assert [(r["session_id"], r["local_date"], r["band_minutes"]) for r in reply["runs"]] == [
        (MONDAY_RUN[0], MONDAY, 6),
        (SUNDAY_RUN[0], SUNDAY, 5),
    ]
    for run in reply["runs"]:
        assert run["decoupling_pct"] is None and run["decoupling_unavailable"] == "too_few_band_minutes"
        # No race is stored, so neither run has a threshold.
        assert (run["threshold_s_km"], run["threshold_confidence"], run["tied_minutes"]) == (None, None, None)
    assert reply["counts"] == {**ZERO_COUNTS, "computed": 2}
    assert reply["tied_unavailable"] is None


HUGE = "1" + "0" * 400
#: A run's band minutes as (count, the field replaced, the replacement, how many minutes take it):
#: each a body the writer cannot save (it dumps finite floats only).
NOT_FINITE_BAND = {
    "ef_beyond_float_odd": (11, "ef", HUGE, 11),
    "ef_beyond_float_even": (10, "ef", HUGE, 10),
    "ef_beyond_float_negative_even": (10, "ef", "-" + HUGE, 10),
    "ef_half_beyond_float_even": (10, "ef", HUGE, 5),
    "ef_one_nan": (11, "ef", "NaN", 1),
    "hr_beyond_float_odd": (11, "hr", HUGE, 11),
    "hr_beyond_float_even": (10, "hr", HUGE, 10),
}


@pytest.mark.parametrize("case", list(NOT_FINITE_BAND))
def test_a_band_minute_no_float_holds_serves_that_median_null_not_a_500(athlete, case: str) -> None:
    # The week's median of a field whose saved values hold one that is not a finite number is
    # served null; the other field's median, the minutes, the run and the counts are served as
    # they are. Before, an integer beyond float range failed the request and a NaN was hidden.
    athlete("Europe/Berlin")
    count, field, replacement, replaced = NOT_FINITE_BAND[case]
    hrs, efs = [150.0] * count, [1.34] * count
    _computed(*MONDAY_RUN, hrs, efs)
    ((text,),) = _sql("SELECT body FROM session_response WHERE session_id = ?", MONDAY_RUN[0])
    body = json.loads(text)
    for minute in body["band"][:replaced]:
        minute[field] = "@"
    text = json.dumps(body).replace(f'"{field}": "@"', f'"{field}": {replacement}')
    assert text.count(f'"{field}": {replacement}') == replaced
    _sql("UPDATE session_response SET body = ? WHERE session_id = ?", text, MONDAY_RUN[0])
    response = TestClient(app, raise_server_exceptions=False).get(PATH, params={"from": MONDAY, "to": SUNDAY})
    print(f"  {case}: {response.status_code} {response.text[:600]}")
    assert response.status_code == 200
    reply = response.json()
    (week,) = reply["weeks"]
    assert {k: v for k, v in week.items() if k != "tied"} == {
        "week_start": MONDAY,
        "band_minutes": count,
        "runs": 1,
        "steady_minutes": count,
        "hr_at_reference_bpm": None if field == "hr" else 150.0,
        "ef": None if field == "ef" else 1.34,
        "unavailable": None,
        "reason": None,
    }
    assert [(r["session_id"], r["band_minutes"]) for r in reply["runs"]] == [(MONDAY_RUN[0], count)]
    assert reply["counts"] == {**ZERO_COUNTS, "computed": 1}


def test_ac6_the_monday_run_alone_is_too_few_minutes_over_the_route(athlete) -> None:
    athlete("Europe/Berlin")
    _computed(*MONDAY_RUN, MONDAY_HR, MONDAY_EF, extra_steady=3)
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    print(f"  {reply['weeks']}")
    assert reply["weeks"] == [
        {
            "week_start": MONDAY,
            "band_minutes": 6,
            "runs": 1,
            "steady_minutes": 9,
            "hr_at_reference_bpm": None,
            "ef": None,
            "unavailable": "too_few_minutes",
            "reason": {"kind": "too_few_minutes", "runs": 1},
            "tied": _untied("no_threshold", no_threshold=1),
        }
    ]


def test_ac6_a_week_without_a_run_is_listed_as_no_runs(athlete) -> None:
    athlete("Europe/Berlin")
    _ac6_store()
    # A run outside the range is not counted, and a non-running session is never listed.
    _computed("s-response-later", "2026-11-10T07:00:00+00:00", MONDAY_HR, MONDAY_EF)
    _persist("s-response-ride", "2026-10-28T07:00:00+00:00", sport="cycling")
    reply = _get(**{"from": "2026-10-26", "to": SUNDAY})
    print(f"  {reply['weeks']}")
    assert [w["week_start"] for w in reply["weeks"]] == ["2026-10-26", MONDAY]
    assert reply["weeks"][0] == {
        "week_start": "2026-10-26",
        "band_minutes": 0,
        "runs": 0,
        "steady_minutes": 0,
        "hr_at_reference_bpm": None,
        "ef": None,
        "unavailable": "no_runs",
        # The ride in this week is not a running session.
        "reason": {"kind": "no_running", "runs": 0},
        "tied": _untied("no_runs"),
    }
    assert reply["weeks"][1]["band_minutes"] == 11
    assert reply["counts"] == {**ZERO_COUNTS, "computed": 2}


def test_ac6_from_on_a_wednesday_includes_the_monday_run(athlete) -> None:
    athlete("Europe/Berlin")
    _ac6_store()
    reply = _get(**{"from": WEDNESDAY, "to": WEDNESDAY})
    print(f"  {reply['weeks']}")
    assert [w["week_start"] for w in reply["weeks"]] == [MONDAY]
    assert reply["weeks"][0]["band_minutes"] == 11 and reply["weeks"][0]["runs"] == 2
    assert [r["session_id"] for r in reply["runs"]] == [MONDAY_RUN[0], SUNDAY_RUN[0]]
    # A Sunday from starts that Sunday's Monday week.
    assert [w["week_start"] for w in _get(**{"from": SUNDAY, "to": SUNDAY})["weeks"]] == [MONDAY]


# --- AC7: the local week -----------------------------------------------------------------------------


def test_ac7_the_local_week_over_the_route(athlete) -> None:
    # 06:30 UTC on Monday 2026-11-09 is 23:30 on Sunday 2026-11-08 in Vancouver.
    run = ("s-response-vancouver", "2026-11-09T06:30:00+00:00")
    athlete("America/Vancouver")
    _computed(*run, MONDAY_HR + SUNDAY_HR, MONDAY_EF + SUNDAY_EF)
    reply = _get(**{"from": MONDAY, "to": "2026-11-15"})
    print(f"  Vancouver: {reply['weeks']} {reply['runs']}")
    assert [(w["week_start"], w["band_minutes"]) for w in reply["weeks"]] == [(MONDAY, 11), ("2026-11-09", 0)]
    assert reply["runs"][0]["local_date"] == SUNDAY

    # The same run in UTC is a Monday, in the week after.
    athlete("UTC")
    reply = _get(**{"from": MONDAY, "to": "2026-11-15"})
    print(f"  UTC: {reply['weeks']}")
    assert [(w["week_start"], w["band_minutes"]) for w in reply["weeks"]] == [(MONDAY, 0), ("2026-11-09", 11)]
    assert reply["runs"][0]["local_date"] == "2026-11-09"


def test_the_read_window_reaches_past_the_utc_edges_of_the_local_weeks(athlete) -> None:
    # A Vancouver run on the range's last local evening starts on the next UTC day.
    athlete("America/Vancouver")
    _computed("s-response-late", "2026-11-09T06:30:00+00:00", MONDAY_HR, MONDAY_EF)
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    print(f"  Vancouver: {reply['runs']}")
    assert [(r["session_id"], r["local_date"]) for r in reply["runs"]] == [("s-response-late", SUNDAY)]

    # A Berlin run just after the range's first local midnight starts on the UTC day before.
    athlete("Europe/Berlin")
    _computed("s-response-early", "2026-11-01T23:30:00+00:00", SUNDAY_HR, SUNDAY_EF)
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    print(f"  Berlin: {reply['runs']}")
    # The Vancouver run is a Monday morning in Berlin, in the week after.
    assert [(r["session_id"], r["local_date"]) for r in reply["runs"]] == [("s-response-early", MONDAY)]


# --- AC10: the counts --------------------------------------------------------------------------------


def test_ac10_the_counts_over_the_route(athlete) -> None:
    athlete("Europe/Berlin")
    _computed(*MONDAY_RUN, MONDAY_HR, MONDAY_EF)
    _persist("s-response-not-1hz", "2026-11-03T07:00:00+00:00")
    _persist("s-response-no-row", "2026-11-04T07:00:00+00:00")
    _sql("DELETE FROM session_response WHERE session_id = ?", "s-response-no-row")
    _computed("s-response-older", "2026-11-05T07:00:00+00:00", SUNDAY_HR, SUNDAY_EF, rules_version=0)
    statuses = _sql("SELECT session_id, rules_version, status FROM session_response ORDER BY session_id")
    print(f"  saved: {[tuple(row) for row in statuses]}")
    assert [tuple(row) for row in statuses] == [
        ("s-response-monday", 2, "computed"),
        ("s-response-not-1hz", 2, "not_1hz"),
        ("s-response-older", 0, "computed"),
    ]
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    print(f"  counts: {reply['counts']}")
    assert reply["counts"] == {**ZERO_COUNTS, "computed": 2, "not_1hz": 1, "not_saved": 1, "older_rules": 1}
    # The older row is still served.
    assert [r["session_id"] for r in reply["runs"]] == [MONDAY_RUN[0], "s-response-older"]
    assert reply["weeks"][0]["band_minutes"] == 11


def test_the_band_and_rules_version_are_served(athlete) -> None:
    athlete("Europe/Berlin")
    reply = _get()
    assert reply["band"] == {"from_s_km": 285, "to_s_km": 315}
    assert reply["rules_version"] == 2 == steady_response.RULES_VERSION


# --- F038: the tied week -----------------------------------------------------------------------------


#: A run with tied minutes and no band minute, on the evening of the second race (the Sunday of the
#: week before the AC6 week, in Berlin).
TIED_ONLY_RUN = ("s-response-tied-only", "2026-11-01T18:00:00+00:00")


def _tied_store() -> None:
    """The two races, then the AC6 week with six tied-only minutes on the Monday run and five on
    the Sunday run (heart rates 160-170, efficiencies 1.20-1.30: medians 165 and 1.25), and in the
    week before it ``TIED_ONLY_RUN`` with the eleven tied minutes and no band minute."""
    _races()
    _computed(*MONDAY_RUN, MONDAY_HR, MONDAY_EF, tied_hrs=TIED_HR[:6], tied_efs=TIED_EF[:6])
    _computed(*SUNDAY_RUN, SUNDAY_HR, SUNDAY_EF, tied_hrs=TIED_HR[6:], tied_efs=TIED_EF[6:])
    _computed(*TIED_ONLY_RUN, [], [], tied_hrs=TIED_HR, tied_efs=TIED_EF)


def _tied_threshold(start_time: str) -> threshold_pace.ThresholdPace:
    """The run's expected threshold, checked usable and placing 320 s/km alone in its tied band."""
    expected = _expected_threshold(start_time)
    print(f"  {start_time}: T {expected.value!r} {expected.confidence}")
    assert expected.unavailable is None and expected.confidence in ("medium", "high")
    for pace, inside in ((BAND_PACE, False), (TIED_PACE, True), (OTHER_PACE, False)):
        assert steady_response.in_tied_band(pace, expected.value) is inside, pace
    return expected


#: The AC6 week as F037 serves it over ``_tied_store``: the band values of AC6, the steady minutes
#: grown by the eleven tied-only minutes.
TIED_STORE_F037 = {
    "band": {"from_s_km": 285.0, "to_s_km": 315.0},
    "rules_version": 2,
    "weeks": [
        {
            "week_start": MONDAY,
            "band_minutes": 11,
            "runs": 2,
            "steady_minutes": 22,
            "hr_at_reference_bpm": 145.0,
            "ef": 1.35,
            "unavailable": None,
        }
    ],
    "runs": [
        {
            "session_id": MONDAY_RUN[0],
            "local_date": MONDAY,
            "steady_minutes": 12,
            "band_minutes": 6,
            "decoupling_pct": None,
            "decoupling_unavailable": "too_few_band_minutes",
        },
        {
            "session_id": SUNDAY_RUN[0],
            "local_date": SUNDAY,
            "steady_minutes": 10,
            "band_minutes": 5,
            "decoupling_pct": None,
            "decoupling_unavailable": "too_few_band_minutes",
        },
    ],
    "counts": {**ZERO_COUNTS, "computed": 2},
}


def test_f038_the_tied_week_over_the_route(athlete) -> None:
    athlete("Europe/Berlin")
    _tied_store()
    monday, sunday = _tied_threshold(MONDAY_RUN[1]), _tied_threshold(SUNDAY_RUN[1])
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    print(f"  {reply['weeks']}\n  {reply['runs']}")
    lowest = "medium" if "medium" in (monday.confidence, sunday.confidence) else "high"
    assert reply["weeks"][0]["tied"] == {
        "minutes": 11,
        "runs": 2,
        "threshold_from_s_km": min(monday.value, sunday.value),
        "threshold_to_s_km": max(monday.value, sunday.value),
        "threshold_confidence": lowest,
        "hr_bpm": 165.0,
        "ef": 1.25,
        "runs_by_threshold": {**NO_RUNS_BY_THRESHOLD, "tied": 2},
        "unavailable": None,
    }
    assert [(r["threshold_s_km"], r["threshold_confidence"], r["tied_minutes"]) for r in reply["runs"]] == [
        (monday.value, monday.confidence, 6),
        (sunday.value, sunday.confidence, 5),
    ]
    assert reply["tied_unavailable"] is None
    assert _f037(reply) == TIED_STORE_F037


def test_f038_ac9_every_f037_field_keeps_its_name_and_value(athlete) -> None:
    athlete("Europe/Berlin")
    _tied_store()
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    # The new keys are added beside F037's, none renamed or dropped.
    assert set(reply) == set(TIED_STORE_F037) | NEW_TOP_KEYS
    assert set(reply["weeks"][0]) == set(TIED_STORE_F037["weeks"][0]) | NEW_WEEK_KEYS
    for run in reply["runs"]:
        assert set(run) == set(TIED_STORE_F037["runs"][0]) | NEW_RUN_KEYS
    # Every F037 value is the hand-computed one, as if no threshold were read.
    print(f"  {_f037(reply)}")
    assert _f037(reply) == TIED_STORE_F037
    # And equal to the same store read with the threshold half refused.
    _sql("UPDATE sessions SET activity_tag = NULL WHERE activity_tag = 'race'")
    untied = _get(**{"from": MONDAY, "to": SUNDAY})
    assert untied["weeks"][0]["tied"]["unavailable"] == "no_threshold"
    assert _f037(untied) == _f037(reply)


def test_f038_ac9_the_snapshot_reader_is_called_once_per_request(athlete, monkeypatch) -> None:
    athlete("Europe/Berlin")
    _tied_store()
    calls = {"read_response_inputs": 0, "read_threshold_effort_rows": 0}
    for name in calls:
        real = getattr(db, name)

        def spy(*args, _real=real, _name=name, **kwargs):
            calls[_name] += 1
            return _real(*args, **kwargs)

        monkeypatch.setattr(db, name, spy)
    for params, weeks in (({}, 26), ({"from": MONDAY, "to": SUNDAY}, 1)):
        for name in calls:
            calls[name] = 0
        reply = _get(**params)
        print(f"  {params}: {len(reply['weeks'])} weeks, {calls}")
        assert len(reply["weeks"]) == weeks
        assert calls == {"read_response_inputs": 1, "read_threshold_effort_rows": 0}
    # The threshold was read in that one call: the AC6 week is tied.
    assert reply["weeks"][0]["tied"]["runs_by_threshold"]["tied"] == 2


def test_f038_ac9_the_tied_band_and_rules_version_2_are_served(athlete) -> None:
    athlete("Europe/Berlin")
    _computed(*MONDAY_RUN, MONDAY_HR, MONDAY_EF)
    _computed("s-response-v1", "2026-11-04T07:00:00+00:00", SUNDAY_HR, SUNDAY_EF, rules_version=1)
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    print(f"  {reply['tied_band']} {reply['rules_version']} {reply['counts']}")
    assert reply["tied_band"] == {"from_fraction": 0.80, "to_fraction": 0.88}
    assert reply["tied_band"] == {
        "from_fraction": steady_response.TIED_FROM_FRACTION,
        "to_fraction": steady_response.TIED_TO_FRACTION,
    }
    assert reply["rules_version"] == 2 == steady_response.RULES_VERSION
    # A version-1 row counts older_rules and is still served, its threshold fields null.
    assert reply["counts"] == {**ZERO_COUNTS, "computed": 2, "older_rules": 1}
    (v1,) = [r for r in reply["runs"] if r["session_id"] == "s-response-v1"]
    assert (v1["band_minutes"], v1["threshold_s_km"], v1["threshold_confidence"], v1["tied_minutes"]) == (
        5,
        None,
        None,
        None,
    )


def _older_not_1hz(session_id: str, start_time: str) -> None:
    """A running session whose saved ``not_1hz`` row is rewritten as saved under rules version 1."""
    _persist(session_id, start_time)
    ((text,),) = _sql("SELECT body FROM session_response WHERE session_id = ?", session_id)
    body = json.loads(text)
    assert body["status"] == "not_1hz"
    body["rules_version"] = 1
    conn = db.get_connection()
    try:
        db._write_session_response(conn, session_id, body)
        conn.commit()
    finally:
        conn.close()


def test_f038_ac7_old_rows_wait_for_the_fill_over_the_route(athlete) -> None:
    athlete("Europe/Berlin")
    _races()
    # Week one: a version-1 computed run, a version-1 not_1hz run and 5 tied minutes.
    _computed("s-v1-a", "2026-11-03T07:00:00+00:00", MONDAY_HR, MONDAY_EF, rules_version=1)
    _older_not_1hz("s-v1-not-1hz", "2026-11-04T07:00:00+00:00")
    _computed("s-v2-a", "2026-11-05T07:00:00+00:00", [], [], tied_hrs=TIED_HR[:5], tied_efs=TIED_EF[:5])
    # Week two: a version-1 computed run beside 12 tied minutes (heart rates 160-171, median
    # 165.5; efficiencies with 1.25 twice in the middle, median 1.25).
    _computed("s-v1-b", "2026-11-10T07:00:00+00:00", SUNDAY_HR, SUNDAY_EF, rules_version=1)
    twelve_ef = [1.20, 1.21, 1.22, 1.23, 1.24, 1.25, 1.25, 1.26, 1.27, 1.28, 1.29, 1.30]
    _computed("s-v2-b", "2026-11-11T07:00:00+00:00", [], [], tied_hrs=TIED_HR + [171.0], tied_efs=twelve_ef)
    first = _tied_threshold("2026-11-05T07:00:00+00:00")
    second = _tied_threshold("2026-11-11T07:00:00+00:00")
    reply = _get(**{"from": MONDAY, "to": "2026-11-15"})
    print(f"  {reply['weeks']}\n  {reply['runs']}\n  {reply['counts']}")
    one, two = reply["weeks"]
    # The fixed values are served as before.
    assert {k: v for k, v in one.items() if k != "tied"} == {
        "week_start": MONDAY,
        "band_minutes": 6,
        "runs": 1,
        "steady_minutes": 11,
        "hr_at_reference_bpm": None,
        "ef": None,
        "unavailable": "too_few_minutes",
        # Two computed runs (one on older rules) beside the not_1hz one.
        "reason": {"kind": "too_few_minutes", "runs": 2},
    }
    assert (two["band_minutes"], two["runs"], two["steady_minutes"], two["unavailable"]) == (
        5,
        1,
        17,
        "too_few_minutes",
    )
    assert one["tied"] == {
        "minutes": 5,
        "runs": 1,
        "threshold_from_s_km": first.value,
        "threshold_to_s_km": first.value,
        "threshold_confidence": first.confidence,
        "hr_bpm": None,
        "ef": None,
        # The not_1hz row is not counted here.
        "runs_by_threshold": {**NO_RUNS_BY_THRESHOLD, "tied": 1, "run_fill": 1},
        "unavailable": "run_fill",
    }
    assert two["tied"] == {
        "minutes": 12,
        "runs": 1,
        "threshold_from_s_km": second.value,
        "threshold_to_s_km": second.value,
        "threshold_confidence": second.confidence,
        "hr_bpm": 165.5,
        "ef": 1.25,
        "runs_by_threshold": {**NO_RUNS_BY_THRESHOLD, "tied": 1, "run_fill": 1},
        "unavailable": None,
    }
    by_id = {r["session_id"]: r for r in reply["runs"]}
    for older in ("s-v1-a", "s-v1-b"):
        assert (by_id[older]["threshold_s_km"], by_id[older]["threshold_confidence"], by_id[older]["tied_minutes"]) == (
            None,
            None,
            None,
        )
    assert reply["counts"] == {**ZERO_COUNTS, "computed": 4, "not_1hz": 1, "older_rules": 3}


def test_f038_a_tied_only_run_is_listed_over_the_route(athlete) -> None:
    athlete("Europe/Berlin")
    _races()
    _computed("s-tied-only", "2026-11-03T07:00:00+00:00", [], [], tied_hrs=TIED_HR, tied_efs=TIED_EF)
    expected = _tied_threshold("2026-11-03T07:00:00+00:00")
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    print(f"  {reply['weeks']}\n  {reply['runs']}")
    assert reply["runs"] == [
        {
            "session_id": "s-tied-only",
            "local_date": "2026-11-03",
            "steady_minutes": 11,
            "band_minutes": 0,
            "decoupling_pct": None,
            "decoupling_unavailable": "too_few_band_minutes",
            "threshold_s_km": expected.value,
            "threshold_confidence": expected.confidence,
            "tied_minutes": 11,
        }
    ]
    (week,) = reply["weeks"]
    # The fixed runs count keeps F037's meaning: no band minute, no fixed run.
    assert (week["band_minutes"], week["runs"], week["unavailable"]) == (0, 0, "too_few_minutes")
    assert (week["tied"]["minutes"], week["tied"]["runs"], week["tied"]["hr_bpm"], week["tied"]["ef"]) == (
        11,
        1,
        165.0,
        1.25,
    )


# --- F038 AC13: an unreadable threshold never breaks the fixed band ------------------------------------

AC13_RANGE = {"from": "2026-10-26", "to": SUNDAY}


def _assert_unreadable(reply: dict, baseline: dict, message: str) -> None:
    """``reply`` keeps every F037 field of ``baseline`` but one: ``TIED_ONLY_RUN``, listed in
    ``runs`` with the threshold readable, is not listed (its tied minutes cannot be known, and it
    has no band minute). Every week is ``threshold_unreadable``, every run's threshold fields null,
    and ``message`` is once at the top."""
    print(f"  tied_unavailable: {reply['tied_unavailable']!r}")
    listed = [r["session_id"] for r in baseline["runs"]], [r["session_id"] for r in reply["runs"]]
    print(f"  runs: baseline {listed[0]}, reply {listed[1]}")
    [tied_only] = [r for r in baseline["runs"] if r["session_id"] == TIED_ONLY_RUN[0]]
    assert (tied_only["band_minutes"], tied_only["tied_minutes"]) == (0, 11)
    assert TIED_ONLY_RUN[0] not in listed[1]
    without = _f037(baseline)
    without["runs"] = [r for r in without["runs"] if r["session_id"] != TIED_ONLY_RUN[0]]
    assert len(without["runs"]) == len(baseline["runs"]) - 1 == len(reply["runs"])
    assert _f037(reply) == without
    assert [w["tied"] for w in reply["weeks"]] == [_untied("threshold_unreadable")] * len(baseline["weeks"])
    assert len(reply["weeks"]) == 2
    for run in reply["runs"]:
        assert (run["threshold_s_km"], run["threshold_confidence"], run["tied_minutes"]) == (None, None, None)
    assert reply["tied_unavailable"] == message
    # No race was converted, so no b is served.
    assert (reply["b_used"], reply["b_fallback_reason"]) == (None, None)
    # The fault changed something: the read without it served a tied week.
    assert baseline["weeks"][1]["tied"]["unavailable"] is None


def test_f038_ac13_an_estimate_fault_keeps_the_fixed_band(athlete, monkeypatch) -> None:
    athlete("Europe/Berlin")
    _tied_store()
    baseline = _get(**AC13_RANGE)
    message = "the estimate refused a row: été"

    def failing(rows, as_of, b):
        raise ValueError(message)

    monkeypatch.setattr(response_weeks.threshold_pace, "estimate", failing)
    _assert_unreadable(_get(**AC13_RANGE), baseline, message)


def test_f038_ac13_a_reader_fault_keeps_the_fixed_band(athlete, monkeypatch) -> None:
    athlete("Europe/Berlin")
    _tied_store()
    baseline = _get(**AC13_RANGE)

    def failing(conn, workout_names, features, blocks=None):
        raise ValueError("a threshold row could not be read")

    monkeypatch.setattr(db, "_threshold_effort_rows_in", failing)
    _assert_unreadable(_get(**AC13_RANGE), baseline, "a threshold row could not be read")


def test_f038_ac13_a_naive_race_start_is_threshold_unreadable(athlete) -> None:
    athlete("Europe/Berlin")
    _tied_store()
    # A third race, long before the range, whose stored start_time is then made naive.
    race = _race(datetime.datetime(2026, 8, 2, 7, 0, tzinfo=datetime.UTC))
    baseline = _get(**AC13_RANGE)
    _sql("UPDATE sessions SET start_time = ? WHERE session_id = ?", "2026-08-02T07:00:00", race)
    # The oracle: the message estimate itself raises on the stored rows.
    conn = db.get_connection()
    try:
        rows, _unreadable = db.read_threshold_effort_rows(conn, [])
    finally:
        conn.close()
    with pytest.raises(ValueError) as refused:
        threshold_pace.estimate(rows, datetime.datetime.fromisoformat(MONDAY_RUN[1]), riegel_b.POPULATION_B)
    # F037's own read survives the row: it is outside the read window.
    _assert_unreadable(_get(**AC13_RANGE), baseline, str(refused.value))


def _busy() -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError("busy, by its code")
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY  # type: ignore[attr-defined]
    return exc


def test_f038_ac13_a_store_fault_in_the_threshold_half_fails(athlete, monkeypatch) -> None:
    athlete("Europe/Berlin")
    _tied_store()
    client = TestClient(app, raise_server_exceptions=False)

    # In the reader's threshold half.
    def locked(conn, workout_names, features, blocks=None):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(db, "_threshold_effort_rows_in", locked)
        response = client.get(PATH, params=AC13_RANGE)
        print(f"  reader: {response.status_code}")
        assert response.status_code == 500

    # In the threshold estimate itself, a fault judged by its code.
    def busy(*_args, **_kwargs):
        raise _busy()

    assert db._is_store_fault(_busy())
    with monkeypatch.context() as patch:
        patch.setattr(response_weeks, "run_thresholds", busy)
        response = client.get(PATH, params=AC13_RANGE)
        print(f"  estimate: {response.status_code}")
        assert response.status_code == 500
    # Without the fault the same read is served.
    assert client.get(PATH, params=AC13_RANGE).status_code == 200


def test_f038_ac13_a_keyboard_interrupt_is_not_caught(athlete, monkeypatch) -> None:
    athlete("Europe/Berlin")
    _tied_store()

    def interrupted(rows, as_of, b):
        raise KeyboardInterrupt

    monkeypatch.setattr(response_weeks.threshold_pace, "estimate", interrupted)
    with pytest.raises(KeyboardInterrupt):
        TestClient(app).get(PATH, params=AC13_RANGE)


def test_population_b_fallback_is_served(athlete) -> None:
    # The b each run's threshold was converted with is served, and why it is the population b
    # (the athlete's ruling at sprint-034 planning): no silent 1.06.
    athlete("Europe/Berlin")
    _tied_store()
    client = TestClient(app, raise_server_exceptions=False)
    unfaulted = _get(**AC13_RANGE)
    print(f"  unfaulted: b_used {unfaulted['b_used']!r}, b_fallback_reason {unfaulted['b_fallback_reason']!r}")
    # Two 30-minute races fit no b of their own: the riegel entry is the population default.
    assert unfaulted["b_used"] == riegel_b.POPULATION_B == 1.06
    assert unfaulted["b_fallback_reason"] == "population_default"

    # A store whose load chart cannot be built: a run with no saved load row.
    _sql(f"DELETE FROM {db.SESSION_LOADS_TABLE} WHERE session_id = ?", MONDAY_RUN[0])
    state = client.get("/state")
    print(f"  GET /state: {state.status_code}")
    assert state.status_code == 500  # GET /state keeps its 500 on the same store.
    reply = _get(**AC13_RANGE)
    print(f"  faulted: b_used {reply['b_used']!r}, b_fallback_reason {reply['b_fallback_reason']!r}")
    assert reply["b_used"] == 1.06
    assert reply["b_fallback_reason"] == "b_unavailable"
    # The b served is the b the run's threshold was converted with.
    (monday,) = [r for r in reply["runs"] if r["session_id"] == MONDAY_RUN[0]]
    assert monday["threshold_s_km"] == _expected_threshold(MONDAY_RUN[1]).value
    assert reply["tied_unavailable"] is None


# --- the range ---------------------------------------------------------------------------------------


def test_the_default_range_is_26_weeks_in_the_athlete_timezone(athlete) -> None:
    # 03:00 UTC on Monday 2026-11-16 is 19:00 on Sunday 2026-11-15 in Vancouver.
    now = datetime.datetime(2026, 11, 16, 3, 0, tzinfo=datetime.UTC)
    athlete("America/Vancouver", now)
    weeks = [w["week_start"] for w in _get()["weeks"]]
    print(f"  Vancouver: {len(weeks)} weeks, {weeks[0]} to {weeks[-1]}")
    assert (len(weeks), weeks[0], weeks[-1]) == (26, "2026-05-18", "2026-11-09")
    # With only to: the 26 weeks ending with its week; with only from: through this week.
    weeks = [w["week_start"] for w in _get(to=SUNDAY)["weeks"]]
    assert (len(weeks), weeks[-1]) == (26, MONDAY)
    weeks = [w["week_start"] for w in _get(**{"from": WEDNESDAY})["weeks"]]
    assert weeks == [MONDAY, "2026-11-09"]

    athlete("UTC", now)
    weeks = [w["week_start"] for w in _get()["weeks"]]
    print(f"  UTC: {len(weeks)} weeks, {weeks[0]} to {weeks[-1]}")
    assert (len(weeks), weeks[0], weeks[-1]) == (26, "2026-05-25", "2026-11-16")


@pytest.mark.parametrize("value", ["", "2026-02-30", "20260101", "2026-1-01", "2026-11-02T00:00", "monday"])
def test_a_malformed_from_is_422_on_from(athlete, value: str) -> None:
    athlete("Europe/Berlin")
    (error,) = _refused(**{"from": value, "to": SUNDAY})
    assert (error["type"], error["loc"], error["input"]) == ("value_error", ["query", "from"], value)


@pytest.mark.parametrize("value", ["", "2026-02-29", "2026-13-01", "20261108", "9999-99-99", "sunday"])
def test_a_malformed_or_unreal_to_is_422_on_to(athlete, value: str) -> None:
    athlete("Europe/Berlin")
    (error,) = _refused(**{"from": MONDAY, "to": value})
    assert (error["type"], error["loc"], error["input"]) == ("value_error", ["query", "to"], value)


def test_to_before_from_is_422(athlete) -> None:
    athlete("Europe/Berlin")
    for params in ({"from": SUNDAY, "to": "2026-11-07"}, {"from": SUNDAY, "to": "2026-10-01"}):
        (error,) = _refused(**params)
        assert (error["type"], error["loc"]) == ("value_error", ["query", "from"])
    # A from after this week, with no to, is refused on from too.
    (error,) = _refused(**{"from": "2026-12-01"})
    assert error["loc"] == ["query", "from"]
    # The same day is a one-week range.
    assert len(_get(**{"from": SUNDAY, "to": SUNDAY})["weeks"]) == 1


def test_a_span_over_260_weeks_is_422(athlete) -> None:
    athlete("Europe/Berlin")
    assert len(_get(**{"from": "2021-11-15", "to": SUNDAY})["weeks"]) == 260
    (error,) = _refused(**{"from": "2021-11-08", "to": SUNDAY})
    assert (error["type"], error["loc"], error["input"]) == ("value_error", ["query", "to"], SUNDAY)
    # With only from, through this week (2026-11-16's): refused on from.
    assert len(_get(**{"from": "2021-11-29"})["weeks"]) == 260
    (error,) = _refused(**{"from": "2021-11-22"})
    assert (error["loc"], error["input"]) == (["query", "from"], "2021-11-22")
    # A range that would run off the calendar is refused, not a 500.
    (error,) = _refused(to="9999-12-31")
    assert error["loc"] == ["query", "to"]
    # The calendar's first week is served: its read window stays on the calendar.
    assert [w["week_start"] for w in _get(**{"from": "0001-01-01", "to": "0001-01-02"})["weeks"]] == ["0001-01-01"]


# --- the store ---------------------------------------------------------------------------------------


def _fingerprint(data_dir: Path) -> tuple[str, list]:
    digest = hashlib.sha256((data_dir / db.DB_FILENAME).read_bytes()).hexdigest()
    return digest, sorted((entry.name, entry.stat().st_size) for entry in data_dir.iterdir())


def test_the_read_writes_nothing(athlete, isolated_data_dir: Path) -> None:
    athlete("Europe/Berlin")
    _ac6_store()
    _persist("s-response-no-row", "2026-11-04T07:00:00+00:00")
    _sql("DELETE FROM session_response WHERE session_id = ?", "s-response-no-row")
    before = _fingerprint(isolated_data_dir)
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    assert reply["counts"]["not_saved"] == 1
    _get()
    _refused(**{"from": SUNDAY, "to": MONDAY})
    after = _fingerprint(isolated_data_dir)
    print(f"  before {before}\n  after  {after}")
    assert after == before
    assert _sql("SELECT session_id FROM session_response WHERE session_id = ?", "s-response-no-row") == []


def test_a_store_without_the_table_counts_every_run_not_saved(athlete, isolated_data_dir: Path) -> None:
    athlete("Europe/Berlin")
    _ac6_store()
    _persist("s-response-not-1hz", "2026-11-03T07:00:00+00:00")
    _persist("s-response-ride", "2026-11-04T07:00:00+00:00", sport="cycling")
    _persist("s-response-outside", "2026-11-10T07:00:00+00:00")
    _sql("DROP TABLE session_response")
    before = _fingerprint(isolated_data_dir)
    reply = _get(**{"from": MONDAY, "to": SUNDAY})
    print(f"  {reply}")
    assert reply["counts"] == {**ZERO_COUNTS, "not_saved": 3}
    assert reply["runs"] == []
    assert reply["weeks"][0]["unavailable"] == "no_runs"
    # No table is made by the read, and nothing else changes.
    assert _fingerprint(isolated_data_dir) == before
    assert _sql("SELECT name FROM sqlite_master WHERE name = 'session_response'") == []


@pytest.mark.parametrize("message", ["database is locked", "no such table: sessions"])
def test_a_store_error_other_than_the_missing_table_is_not_served(athlete, monkeypatch, message: str) -> None:
    athlete("Europe/Berlin")

    def failing(*_args, **_kwargs):
        raise sqlite3.OperationalError(message)

    monkeypatch.setattr(db, "list_session_response_inputs", failing)
    response = TestClient(app, raise_server_exceptions=False).get(PATH)
    print(f"  {message}: {response.status_code}")
    assert response.status_code == 500


# --- the contract ------------------------------------------------------------------------------------


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def test_the_route_is_implemented_in_the_contract() -> None:
    contract = _contract()
    built = app.openapi()
    assert set(contract["paths"][PATH]) == set(built["paths"][PATH]) == {"get"}
    op = contract["paths"][PATH]["get"]
    served = built["paths"][PATH]["get"]
    print(f"  {op['x-readiness']}, {op['tags']}, contract {sorted(op['responses'])}, served {sorted(served['responses'])}")
    assert op["x-readiness"] == "implemented"
    assert op["operationId"] == served["operationId"] == "getResponseMetrics"
    assert op["tags"] == served["tags"] == ["State & Metrics"]
    assert set(op["responses"]) == set(served["responses"]) == {"200", "422"}
    for document in (op, served):
        assert document["responses"]["200"]["content"]["application/json"]["schema"] == {
            "$ref": f"{REF_PREFIX}ResponseMetrics"
        }
    assert [(p["name"], p["in"], p["required"], p["schema"]) for p in op["parameters"]] == [
        ("from", "query", False, {"type": "string", "format": "date"}),
        ("to", "query", False, {"type": "string", "format": "date"}),
    ]
    assert [(p["name"], p["in"], p.get("required", False)) for p in served["parameters"]] == [
        ("from", "query", False),
        ("to", "query", False),
    ]

    # The components are the same in both documents, required lists included.
    seen, compared = contract_walk.walk(contract, built, ["ResponseMetrics"])
    print(f"  {len(compared)} properties over {sorted(seen)}")
    assert sorted(seen) == COMPONENTS
    for document in (contract, built):
        schemas = document["components"]["schemas"]
        for name in COMPONENTS:
            assert sorted(schemas[name]["required"]) == sorted(schemas[name]["properties"]), name
        assert contract_walk.normalised(schemas["ResponseWeek"]["properties"]["unavailable"])["enum"] == sorted(
            ["too_few_minutes", "no_runs"]
        )
        assert contract_walk.normalised(schemas["ResponseWeek"]["properties"]["ef"]) == {
            "nullable": True,
            "type": "number",
        }
        assert contract_walk.normalised(schemas["ResponseWeek"]["properties"]["week_start"]) == {
            "format": "date",
            "nullable": False,
            "type": "string",
        }

    # The tag names both operations of the feature; the version stays.
    tag = next(t for t in contract["tags"] if t["name"] == "State & Metrics")["description"]
    assert "getResponseMetrics (GET /metrics/response" in tag and "recomputeSessionResponse" in tag
    assert contract["info"]["version"] == "0.8.0-draft"

    # Placement: the path right after /metrics/load; the components one contiguous run, in this
    # order, right after SessionResponseRow (the recompute route's) and right before
    # ThresholdPaceParameters. Whatever is appended after ThresholdPaceParameters is not pinned.
    paths = list(contract["paths"])
    assert paths.index(PATH) == paths.index("/metrics/load") + 1
    components = list(contract["components"]["schemas"])
    start = components.index("SessionResponseRow")
    print(f"  [slice compared] {components[start : start + 11]}")
    assert components[start : start + 11] == [
        "SessionResponseRow",
        "ResponseBand",
        "ResponseWeek",
        "ResponseWeekReason",
        "ResponseRun",
        "ResponseTiedBand",
        "ResponseRunsByThreshold",
        "ResponseTiedWeek",
        "ResponseCounts",
        "ResponseMetrics",
        "ThresholdPaceParameters",
    ]
    text = CONTRACT.read_text(encoding="utf-8")
    start = text.index(f"  {PATH}:")
    path_block = text[start : text.index("\n  # ----", start)]
    start = text.index("    ResponseBand:")
    component_block = text[start : text.index("    ThresholdPaceParameters:", start)]
    assert "operationId: getResponseMetrics" in path_block
    assert path_block.isascii() and component_block.isascii() and tag.isascii()

    # The description says what the band is, what a steady minute is, what values need, what
    # repairs the two counts, and who reads the values; in the contract and as served.
    for label, description in (("contract", op["description"]), ("served", served["description"])):
        flat = " ".join(description.split())
        print(f"  {label}: {flat}")
        assert flat.isascii(), label
        for phrase in (
            "4:45-5:15/km hill-adjusted",
            "A steady minute is a one-minute block from minute 10 on",
            "within 5 % of the minutes either side",
            "steepest grade is 3 % or less",
            # Reference section 4 rules 2 and 4: the ungraded share and the unbroken neighbours.
            "no more than a fifth of it (20 %) is ungraded",
            "the minutes either side are in its chain: no block or segment was dropped between them",
            "a pause that falls exactly between two minutes drops nothing",
            "Values need 1 Hz runs recorded with a chest strap",
            "repaired by runcoach response fill",
            # GET /state's economy entry reads the weekly EF and the build-up report reads the
            # weekly HR and EF; nothing reads either for a decision.
            "GET /state's running_economy entry reads the weekly EF of the fixed band",
            "the build-up report (GET /metrics/buildups) reads the weekly HR and EF of the fixed band",
            "nothing reads either for a decision",
            # The two reachable refusals beyond the reference's three (section 6).
            "a from after this week is a 422 on from",
            "a range that runs off the calendar is a 422",
            # A run is listed for band or tied minutes, and the tied band and the week's reason
            # are named in the operation text as well as in the components.
            "runs holds each computed run with band or tied minutes and its decoupling",
            "Each week's reason is null when its fixed-band values are served, else {kind, runs}",
            "no_running, not_saved, no_strap_1hz and too_few_minutes",
            "Each week's tied is the same reading on a band tied to threshold pace",
            "served beside the fixed band in tied_band",
            "the error's message once in tied_unavailable",
            # F043: races of 20 minutes to 2 hours, converted with one b per read, that b served.
            "recomputes the session features of every threshold workout and every race the threshold or b reads",
            "converts every race of 20 minutes to 2 hours to its 60-minute pace with one b for the whole read",
            "The route serves that b as b_used",
        ):
            assert phrase in flat.replace("``", ""), (label, phrase)
    for label, document in (("contract", op), ("served", served)):
        refusals = document["responses"]["422"]["description"]
        print(f"  {label} 422: {refusals}")
        assert "a from after this week" in refusals and "a range that runs off the calendar" in refusals, label
    assert op["responses"]["422"]["description"] == served["responses"]["422"]["description"]


def test_the_reply_validates_against_the_contract(athlete) -> None:
    contract = _contract()
    schema = {"$ref": f"{REF_PREFIX}ResponseMetrics"}
    athlete("Europe/Berlin")
    _ac6_store()
    _computed("s-response-older", "2026-10-27T07:00:00+00:00", MONDAY_HR, MONDAY_EF, rules_version=0)
    reply = _get(**{"from": "2026-10-19", "to": SUNDAY})
    print(f"  {reply}")
    assert [w["unavailable"] for w in reply["weeks"]] == ["no_runs", "too_few_minutes", None]
    assert contract_validate.validate(contract, schema, reply) == []

    # The validation can fail: a body off the contract in one place is reported, each place alone.
    def broken(change) -> list[str]:
        changed = copy.deepcopy(reply)
        change(changed)
        return contract_validate.validate(contract, schema, changed)

    for key in ("band", "rules_version", "weeks", "runs", "counts"):
        assert broken(lambda changed, key=key: changed.pop(key)), key
    for key in ZERO_COUNTS:
        assert broken(lambda changed, key=key: changed["counts"].pop(key)), key
    for key in reply["weeks"][0]:
        assert broken(lambda changed, key=key: changed["weeks"][0].pop(key)), key
    for key in reply["runs"][0]:
        assert broken(lambda changed, key=key: changed["runs"][0].pop(key)), key
    assert broken(lambda changed: changed["weeks"][0].update(unavailable="too_few_runs"))
    assert broken(lambda changed: changed["weeks"][0].update(band_minutes=None))
    assert broken(lambda changed: changed["runs"][0].update(decoupling_pct="5.0"))
    assert broken(lambda changed: changed["band"].update(from_s_km=None))
    # The nullable values may be null or a value.
    assert not broken(lambda changed: changed["runs"][0].update(decoupling_pct=5.0, decoupling_unavailable=None))
    assert not broken(lambda changed: changed["weeks"][2].update(hr_at_reference_bpm=None, ef=None))

    # With a tied week served: every tied key is required, its enums and types are checked.
    _races()
    _computed("s-response-tied", "2026-11-03T07:00:00+00:00", [], [], tied_hrs=TIED_HR, tied_efs=TIED_EF)
    reply = _get(**{"from": "2026-10-19", "to": SUNDAY})
    print(f"  tied: {reply['weeks'][2]['tied']} {reply['runs']}")
    assert reply["weeks"][2]["tied"]["unavailable"] is None and reply["weeks"][2]["tied"]["minutes"] == 11
    assert contract_validate.validate(contract, schema, reply) == []
    tied_run = next(i for i, r in enumerate(reply["runs"]) if r["session_id"] == "s-response-tied")
    for key in NEW_TOP_KEYS:
        assert broken(lambda changed, key=key: changed.pop(key)), key
    for key in reply["tied_band"]:
        assert broken(lambda changed, key=key: changed["tied_band"].pop(key)), key
    for key in reply["weeks"][2]["tied"]:
        assert broken(lambda changed, key=key: changed["weeks"][2]["tied"].pop(key)), key
    for key in NO_RUNS_BY_THRESHOLD:
        assert broken(lambda changed, key=key: changed["weeks"][2]["tied"]["runs_by_threshold"].pop(key)), key
    for key in NEW_RUN_KEYS:
        assert broken(lambda changed, key=key: changed["runs"][tied_run].pop(key)), key
    assert broken(lambda changed: changed["weeks"][2]["tied"].update(unavailable="too_few_runs"))
    assert broken(lambda changed: changed["weeks"][2]["tied"].update(threshold_confidence="low"))
    assert broken(lambda changed: changed["runs"][tied_run].update(threshold_confidence="certain"))
    assert broken(lambda changed: changed["runs"][tied_run].update(tied_minutes="11"))
    assert broken(lambda changed: changed.update(tied_unavailable=5))
    # A run's confidence may be low (threshold_low); the message may be any text or null.
    assert not broken(lambda changed: changed["runs"][tied_run].update(threshold_confidence="low"))
    assert not broken(lambda changed: changed.update(tied_unavailable="a start_time is naive"))


def test_f038_the_contract_carries_the_tied_fields() -> None:
    contract = _contract()
    built = app.openapi()
    for label, document in (("contract", contract), ("served", built)):
        schemas = document["components"]["schemas"]
        print(f"  {label}: {sorted(schemas['ResponseMetrics']['required'])}")
        assert {"tied_band", "tied_unavailable"} <= set(schemas["ResponseMetrics"]["required"])
        assert "tied" in schemas["ResponseWeek"]["required"]
        assert NEW_RUN_KEYS <= set(schemas["ResponseRun"]["required"])
        assert sorted(schemas["ResponseTiedBand"]["required"]) == ["from_fraction", "to_fraction"]
        assert sorted(schemas["ResponseRunsByThreshold"]["required"]) == sorted(NO_RUNS_BY_THRESHOLD)
        tied = schemas["ResponseTiedWeek"]["properties"]
        assert contract_walk.normalised(tied["unavailable"]) == {
            "nullable": True,
            "type": "string",
            "enum": sorted(
                ["threshold_unreadable", "no_runs", "run_fill", "no_threshold", "threshold_low", "too_few_minutes"]
            ),
        }
        assert contract_walk.normalised(tied["threshold_confidence"])["enum"] == ["high", "medium"]
        run_confidence = schemas["ResponseRun"]["properties"]["threshold_confidence"]
        assert contract_walk.normalised(run_confidence)["enum"] == ["high", "low", "medium"]
        assert contract_walk.normalised(schemas["ResponseMetrics"]["properties"]["tied_unavailable"]) == {
            "nullable": True,
            "type": "string",
        }
        flat = " ".join(schemas["ResponseRun"]["description"].split())
        assert flat.startswith("One computed run with at least one band or tied minute"), flat
        runs = " ".join(schemas["ResponseWeek"]["properties"]["runs"]["description"].split())
        assert runs == "The week's computed runs with at least one band minute.", runs
    # The validator reads every new schema whole: no keyword it does not support.
    new = ("ResponseTiedBand", "ResponseRunsByThreshold", "ResponseTiedWeek")
    text = CONTRACT.read_text(encoding="utf-8")
    for name in new:
        start = text.index(f"    {name}:")
        block = text[start : text.index("\n    Response", start + 1)]
        assert block.isascii(), name
        for keyword in ("minItems", "maxItems", "minimum"):
            assert keyword not in block, (name, keyword)
    # The example carries the tied fields and validates.
    example = contract["components"]["schemas"]["ResponseMetrics"]["example"]
    assert NEW_TOP_KEYS <= set(example) and "tied" in example["weeks"][0]
    assert NEW_RUN_KEYS <= set(example["runs"][0])
    assert contract_validate.validate(contract, {"$ref": f"{REF_PREFIX}ResponseMetrics"}, example) == []
    assert contract["info"]["version"] == "0.8.0-draft"
