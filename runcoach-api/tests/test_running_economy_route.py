"""``GET /state``'s ``running_economy`` entry (F039 AC1, AC2's served half, AC4 and AC5 over the
route, AC6, AC7 and AC8; F039 reference sections 2, 4 and 5).

**The store** is written through ``db``, never by upload, on the pattern of
``test_metrics_response_route.py``: each running session is persisted by hand (``persist`` saves it
a ``not_1hz`` row), and a computed run's row is then written over it with
``db._write_session_response`` from a body built here. Each valued week holds one run with ten band
minutes at one efficiency, so the week's EF (the median of its band minutes, rounded to 0.001) is
that efficiency exactly. A body the writer refuses (a NaN) is written as raw text.

**The oracle** is hand arithmetic on those weekly values: the AC1 level is the median of 1.30, 1.34,
1.36 and 1.38 (1.35); the trend stores below are laid out so that every window's level is one of its
own values (an odd count of valued weeks, or two equal middle values), and each delta is written
here as the decimal the reference rounds it to, never read back from the economy module.

**The clock and the zone**: ``main._utcnow`` is frozen at ``NOW`` (Wednesday 2026-11-18 12:00 UTC,
early Wednesday morning in America/Vancouver), so W0 is the local week of Monday 2026-11-16. Each
week's run starts on its Tuesday at 15:00 UTC (morning, local). Local instants are built with the
zone itself, never a fixed offset, since the packaged tzdata decides the zone's offset.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import math
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api import db, main
from runcoach_api.config import AppConfig
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.main import app
from runcoach_api.metrics import response_weeks, steady_response
from runcoach_api.models import Context, Record, Session

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CONTRACT = REPO / "contracts" / "openapi.yaml"
SUPPORT = TESTS / "support"
REF = "#/components/schemas/"

ZONE = "America/Vancouver"
NOW = datetime.datetime(2026, 11, 18, 12, 0, tzinfo=datetime.UTC)
W0 = datetime.date(2026, 11, 16)
NAMES = ["functional_threshold_pace", "riegel_exponent", "critical_speed", "running_economy", "durability"]
BAND = {"from_s_km": 285.0, "to_s_km": 315.0}
#: AC1: weekly EF in W-5 .. W0 (k = 5 .. 0); None is a week with no run.
AC1_WEEKS = {5: 1.30, 4: None, 3: 1.34, 2: 1.36, 1: None, 0: 1.38}


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


contract_validate = _load("contract_validate")


@pytest.fixture
def contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def athlete(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """This file's own config (America/Vancouver), the clock frozen at ``NOW`` and an initialised
    store under the per-test data dir."""
    config = AppConfig(
        host="127.0.0.1",
        port=8000,
        data_dir=isolated_data_dir,
        resting_hrv_profile_names=[],
        threshold_workout_names=[],
        athlete_timezone=ZONE,
    )
    monkeypatch.setattr(db.config_module, "load_config", lambda *a, **k: config)
    db._load_config_cached.cache_clear()
    monkeypatch.setattr(main, "_utcnow", lambda: NOW)
    conn = db.get_connection()
    try:
        db.init_schema(conn)
    finally:
        conn.close()


# --- the store --------------------------------------------------------------------------------------


def _monday(k: int) -> datetime.date:
    """The local Monday of week W-k."""
    return W0 - datetime.timedelta(weeks=k)


def _start(k: int) -> str:
    """Week W-k's Tuesday, 15:00 UTC (morning, local)."""
    day = _monday(k) + datetime.timedelta(days=1)
    return datetime.datetime.combine(day, datetime.time(15, 0), tzinfo=datetime.UTC).isoformat()


def _body(efs: list[float], *, hr: float = 150.0) -> dict:
    band = [{"minute": 10.0 + i, "gap_pace_s_km": 300.0, "hr": hr, "ef": ef} for i, ef in enumerate(efs)]
    return {
        "rules_version": steady_response.RULES_VERSION,
        "status": "computed",
        "steady_minutes": len(band),
        "band_minutes": len(band),
        "band": band,
        "decoupling_pct": None,
        "decoupling_unavailable": "too_few_band_minutes",
    }


def _run(session_id: str, start_time: str, efs: list[float]) -> str:
    """A running session whose saved row is ``computed`` with one band minute per efficiency."""
    session = Session(
        session_id=session_id, sport="running", source_vendor="garmin", start_time=start_time, source_device="fr945"
    )
    conn = db.get_connection()
    try:
        db.persist(conn, session, [], [], {})
        db._write_session_response(conn, session_id, _body(efs))
        conn.commit()
    finally:
        conn.close()
    return session_id


def _week(k: int, ef: float) -> str:
    """Week W-k valued at ``ef``: one run with ten band minutes at that efficiency."""
    return _run(f"s-economy-w{k}", _start(k), [ef] * 10)


def _seed(weeks: dict[int, float | None]) -> dict[int, str]:
    return {k: _week(k, ef) for k, ef in weeks.items() if ef is not None}


def _seed_index(values: list[float | None]) -> None:
    """The 14 weeks W-13 .. W0 as a list oldest first (index i is W(i-13))."""
    assert len(values) == 14
    _seed({13 - i: ef for i, ef in enumerate(values)})


def _sql(statement: str, *args) -> None:
    conn = db.get_connection()
    try:
        conn.execute(statement, args)
        conn.commit()
    finally:
        conn.close()


def _raw_body(session_id: str, text: str) -> None:
    """Write a stored body as raw text, past the writer's own refusal of a non-finite value."""
    _sql("UPDATE session_response SET body = ? WHERE session_id = ?", text, session_id)


def _state(**params) -> dict:
    response = TestClient(app).get("/state", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _entry(body: dict) -> dict:
    names = [d["name"] for d in body["determinants"]]
    assert names == NAMES, names
    entry = body["determinants"][3]
    print(
        f"  running_economy: estimate {entry['estimate']}, unavailable {entry['unavailable']}, "
        f"weeks_valued {entry['weeks_valued']}, trend {entry['trend']}"
    )
    print(f"  weeks {[(w['week_start'], w['ef']) for w in entry['weeks']]}")
    return entry


def _weeks(values: dict[int, float | None]) -> list[dict]:
    """The 14 served weeks W-13 .. W0, oldest first, ``values`` by k (absent is null)."""
    return [{"week_start": _monday(k).isoformat(), "ef": values.get(k)} for k in range(13, -1, -1)]


# --- AC1, AC2: the level -----------------------------------------------------------------------------


def test_ac1_the_level_is_the_median_of_the_last_six_weeks() -> None:
    _seed(AC1_WEEKS)
    entry = _entry(_state())
    assert entry["unavailable"] is None
    assert entry["estimate"]["value"] == pytest.approx(1.35, abs=1e-12)
    assert entry["estimate"]["unit"] == "ef"
    assert entry["estimate"]["confidence"] == "low"
    assert entry["weeks_valued"] == 4
    assert entry["band"] == BAND


def test_ac1_weeks_lists_w_minus_13_to_w0_oldest_first() -> None:
    _seed(AC1_WEEKS)
    entry = _entry(_state())
    assert entry["weeks"] == _weeks(AC1_WEEKS)
    assert len(entry["weeks"]) == 14
    assert entry["weeks"][0]["week_start"] == "2026-08-17"
    assert entry["weeks"][-1]["week_start"] == "2026-11-16"


def test_ac2_too_few_weeks_serves_weeks_valued_and_no_estimate() -> None:
    weeks = {4: 1.30, 1: 1.34, 9: 1.50}
    _seed(weeks)
    entry = _entry(_state())
    assert entry["estimate"] is None
    assert entry["unavailable"] == "too_few_weeks"
    assert entry["weeks_valued"] == 2
    assert entry["weeks"] == _weeks(weeks)
    assert entry["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}


def test_five_valued_weeks_are_medium() -> None:
    _seed({5: 1.30, 4: 1.31, 3: 1.32, 2: 1.33, 1: 1.34})
    entry = _entry(_state())
    assert entry["weeks_valued"] == 5
    assert entry["estimate"] == {"value": 1.32, "unit": "ef", "confidence": "medium"}


# --- AC4, AC5: the trend through the route ----------------------------------------------------------

P = None
TREND_CASES = {
    # (a) +0.02, +0.025, +0.03 at W0, W-1, W-2: priors all 1.30, levels 1.32, 1.325, 1.33.
    "improving": (
        [1.30, 1.30, 1.30, 1.30, 1.30, 1.30, 1.33, 1.325, P, P, P, 1.33, 1.32, 1.32],
        {"direction": "improving", "change": 0.02, "checks": [0.02, 0.025, 0.03]},
        1.32,
    ),
    # (b) the same with +0.019 at W-2 (level 1.319).
    "stable": (
        [1.30, 1.30, 1.30, 1.30, 1.30, 1.30, 1.319, 1.325, P, P, P, 1.319, 1.325, 1.32],
        {"direction": "stable", "change": 0.02, "checks": [0.02, 0.025, 0.019]},
        1.32,
    ),
    # (c) -0.02, -0.03, -0.021: priors 1.40, levels 1.38, 1.37, 1.379.
    "declining": (
        [1.40, 1.40, 1.40, 1.40, 1.40, 1.40, 1.379, 1.37, P, P, P, 1.38, 1.37, 1.38],
        {"direction": "declining", "change": -0.02, "checks": [-0.02, -0.03, -0.021]},
        1.38,
    ),
    # (d) W-2's prior (W-13 .. W-8) holds 2 valued weeks: prior(W0) is 1.30, 1.33, 1.325 (1.325);
    # prior(W-1) is 1.30, 1.30, 1.33 (1.30).
    "w_minus_2_prior_short": (
        [P, 1.30, P, P, P, 1.30, 1.33, 1.325, P, P, P, 1.33, 1.32, 1.32],
        {"direction": "unknown", "change": -0.005, "checks": [-0.005, 0.025, None]},
        1.32,
    ),
    # (e) W0's prior (W-11 .. W-6) holds 2 valued weeks; W-1's and W-2's priors hold 3.
    "w0_prior_short": (
        [1.30, 1.30, 1.30, P, P, P, 1.33, P, 1.33, 1.33, P, P, 1.32, P],
        {"direction": "unknown", "change": None, "checks": [None, 0.03, 0.03]},
        1.33,
    ),
}


@pytest.mark.parametrize("case", list(TREND_CASES))
def test_ac4_ac5_trend_over_the_route(case: str) -> None:
    values, trend, level = TREND_CASES[case]
    _seed_index(values)
    entry = _entry(_state())
    assert entry["trend"] == trend
    assert entry["unavailable"] is None
    assert entry["estimate"]["value"] == level


# --- AC6: as_of --------------------------------------------------------------------------------------


def test_ac6_a_run_one_second_after_as_of_is_not_read() -> None:
    """W0's run starts exactly at ``as_of`` and is read; a run one second later would move W0's EF
    (to 1.69, the median of its ten minutes at 2.00 beside W0's ten at 1.38) and is not read."""
    _seed({k: ef for k, ef in AC1_WEEKS.items() if k != 0})
    at = datetime.datetime(2026, 11, 17, 15, 0, tzinfo=datetime.UTC)
    _run("s-economy-at", at.isoformat(), [1.38] * 10)
    as_of = at.isoformat()
    before = _entry(_state(as_of=as_of))
    assert before["weeks_valued"] == 4
    assert before["weeks"][-1] == {"week_start": "2026-11-16", "ef": 1.38}

    later = at + datetime.timedelta(seconds=1)
    _run("s-economy-later", later.isoformat(), [2.00] * 10)
    after = _entry(_state(as_of=as_of))
    assert after == before
    # The same run read at its own start moves W0, so "not read" is what kept the entry equal.
    moved = _entry(_state(as_of=later.isoformat()))
    assert moved["weeks"][-1] == {"week_start": "2026-11-16", "ef": 1.69}


def test_a_monday_midnight_as_of_reads_w0_holding_only_that_instant() -> None:
    """``as_of`` at Monday 00:00 local: W0 is that week, and a run at exactly that instant is its
    only run; the run at 23:59 the Sunday before is in W-1."""
    monday = datetime.datetime(2026, 11, 16, 0, 0, tzinfo=ZoneInfo(ZONE))
    sunday = monday.astimezone(datetime.UTC) - datetime.timedelta(minutes=1)
    print(f"  Monday 00:00 local is {monday.astimezone(datetime.UTC).isoformat()}")
    _run("s-economy-sunday", sunday.isoformat(), [1.31] * 10)
    _run("s-economy-monday", monday.astimezone(datetime.UTC).isoformat(), [1.33] * 10)
    entry = _entry(_state(as_of=monday.isoformat()))
    assert entry["weeks"][-2:] == [{"week_start": "2026-11-09", "ef": 1.31}, {"week_start": "2026-11-16", "ef": 1.33}]


@pytest.mark.parametrize("as_of", ["0001-01-01T00:00:00+00:00", "0001-01-01T12:00:00Z", "0001-01-20"])
def test_an_as_of_on_the_calendar_s_first_weeks_is_served(as_of: str) -> None:
    """W-13 .. W0 would run off the calendar: only the weeks from 0001-01-01 (a Monday) are listed
    and read, the rest read as no value; a UTC instant on the first day, whose local date in this
    zone falls before the calendar, reads the first week. Never a 500."""
    _seed(AC1_WEEKS)
    entry = _entry(_state(as_of=as_of))
    assert entry["unavailable"] == "too_few_weeks"
    assert entry["weeks_valued"] == 0
    assert entry["weeks"][0]["week_start"] == "0001-01-01"
    expected = 3 if as_of == "0001-01-20" else 1
    assert entry["weeks"] == [
        {"week_start": (datetime.date.min + datetime.timedelta(weeks=i)).isoformat(), "ef": None}
        for i in range(expected)
    ]


# --- AC7: not finite, unreadable, no table -----------------------------------------------------------

NOT_FINITE_BANDS = {
    "nan": '{"ef": NaN}',
    "inf": '{"ef": Infinity}',
    "minus_inf": '{"ef": -Infinity}',
    "median_overflows": None,
}


def _not_finite_body(case: str) -> str:
    if case == "median_overflows":
        efs = [1e308] * 5 + [1.7e308] * 5
        return json.dumps(_body(efs))
    body = _body([1.34] * 10)
    text = json.dumps(body)
    return text.replace('"ef": 1.34', NOT_FINITE_BANDS[case][1:-1])


@pytest.mark.parametrize("case", list(NOT_FINITE_BANDS))
def test_ac7_a_nan_weekly_ef_is_estimate_not_finite_with_weeks_served(case: str) -> None:
    ids = _seed(AC1_WEEKS)
    _raw_body(ids[3], _not_finite_body(case))
    entry = _entry(_state())
    assert entry["estimate"] is None
    assert entry["unavailable"] == "estimate_not_finite"
    assert entry["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}
    # The non-finite week is served null (JSON carries no NaN); the entry says why.
    assert entry["weeks"] == _weeks({**AC1_WEEKS, 3: None})
    assert entry["weeks_valued"] == 4


def test_a_weekly_ef_too_large_for_a_float_is_estimate_not_finite() -> None:
    # Eleven band minutes (an odd count) whose EF is the integer 10**400, which no float holds.
    # The week's EF is not finite, and the entry says so rather than reading the week as one
    # without a value. The even counts are pinned below.
    ids = _seed(AC1_WEEKS)
    body = _body([1.34] * 11)
    text = json.dumps(body).replace('"ef": 1.34', '"ef": ' + "1" + "0" * 400)
    _raw_body(ids[3], text)
    entry = _entry(_state())
    assert entry["estimate"] is None
    assert entry["unavailable"] == "estimate_not_finite"
    assert entry["weeks"] == _weeks({**AC1_WEEKS, 3: None})
    assert entry["weeks_valued"] == 4


HUGE = "1" + "0" * 400
#: W-3's ten band minutes (an even count), EF 1.34 and 1.35 written apart so either can be replaced
#: in the raw text: each case is a body the writer cannot save (it dumps finite floats only).
EVEN_NOT_FINITE_EF = {
    "every_ef_beyond_float": ([1.34] * 10, '"ef": 1.34', '"ef": ' + HUGE),
    "half_beyond_float_half_normal": ([1.34] * 5 + [1.35] * 5, '"ef": 1.35', '"ef": ' + HUGE),
    "every_ef_beyond_float_negative": ([1.34] * 10, '"ef": 1.34', '"ef": -' + HUGE),
    "one_nan_among_nine": ([1.34] * 9 + [1.35], '"ef": 1.35', '"ef": NaN'),
}


def _others(body: dict) -> dict:
    """``/state`` without the economy entry: every other determinant and top-level field."""
    out = {k: v for k, v in body.items() if k != "determinants"}
    out["determinants"] = [d for d in body["determinants"] if d["name"] != "running_economy"]
    return out


@pytest.mark.parametrize("case", list(EVEN_NOT_FINITE_EF))
def test_an_even_count_of_band_minutes_with_an_ef_no_float_holds_is_estimate_not_finite(case: str) -> None:
    # An even count takes the mean of the middle two, which overflows on an integer beyond float
    # range (it failed the whole response); a NaN among finite minutes was hidden by the median.
    ids = _seed(AC1_WEEKS)
    before = _state()
    efs, old, new = EVEN_NOT_FINITE_EF[case]
    text = json.dumps(_body(efs)).replace(old, new)
    assert text.count(new) == efs.count(float(old.split(": ")[1]))
    _raw_body(ids[3], text)
    after = _state()
    entry = _entry(after)
    assert entry["estimate"] is None
    assert entry["unavailable"] == "estimate_not_finite"
    assert entry["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}
    assert entry["weeks"] == _weeks({**AC1_WEEKS, 3: None})
    assert entry["weeks_valued"] == 4
    # Every other determinant is still served, as it was before the row was written.
    assert _others(after) == _others(before)


def test_an_even_count_of_band_minutes_with_an_hr_no_float_holds_changes_nothing_served() -> None:
    # The entry reads the weekly EF only; a heart rate beyond float range in ten band minutes
    # (an even count) failed the whole response, since the weekly HR median is computed too.
    ids = _seed(AC1_WEEKS)
    before = _state()
    text = json.dumps(_body([1.34] * 10, hr=150.0)).replace('"hr": 150.0', '"hr": ' + HUGE)
    assert text.count(HUGE) == 10
    _raw_body(ids[3], text)
    after = _state()
    _entry(after)
    assert after == before


def _computed_text(**changes) -> str:
    body = _body([1.34] * 10)
    body.update(changes)
    return json.dumps(body)


UNREADABLE = {
    "band_and_band_minutes_disagree": _computed_text(band_minutes=11),
    "status_unknown": _computed_text(status="sideways"),
    "rules_version_a_string": _computed_text(rules_version="1"),
    "band_a_number": _computed_text(band=5),
    "band_a_string": _computed_text(band="abcdefghij", band_minutes=10),
    "body_not_json": "{not json",
    "body_a_list": "[1, 2]",
}


@pytest.mark.parametrize("case", list(UNREADABLE))
def test_ac7_a_row_weekly_rejects_is_rows_unreadable_and_the_others_are_served(case: str) -> None:
    ids = _seed(AC1_WEEKS)
    before = _state()
    _raw_body(ids[3], UNREADABLE[case])
    after = _state()
    entry = _entry(after)
    assert entry == {
        "name": "running_economy",
        "estimate": None,
        "unavailable": "rows_unreadable",
        "trend": {"direction": "unknown", "change": None, "checks": [None, None, None]},
        "weeks_valued": None,
        "weeks": [],
        "band": BAND,
    }
    assert after["determinants"][:3] == before["determinants"][:3]


@pytest.mark.parametrize("missing", ["band", "status", "rules_version", "band_minutes", "steady_minutes"])
def test_a_body_missing_a_key_is_rows_unreadable_not_a_500(missing: str) -> None:
    ids = _seed(AC1_WEEKS)
    body = _body([1.34] * 10)
    del body[missing]
    _raw_body(ids[3], json.dumps(body))
    entry = _entry(_state())
    assert entry["unavailable"] == "rows_unreadable"
    assert entry["estimate"] is None


def test_ac7_a_store_without_the_table_is_too_few_weeks() -> None:
    _seed(AC1_WEEKS)
    _sql("DROP TABLE session_response")
    entry = _entry(_state())
    assert entry["estimate"] is None
    assert entry["unavailable"] == "too_few_weeks"
    assert entry["weeks_valued"] == 0
    assert entry["weeks"] == _weeks({})


def test_an_empty_table_is_too_few_weeks() -> None:
    entry = _entry(_state())
    assert entry["unavailable"] == "too_few_weeks"
    assert entry["weeks_valued"] == 0
    assert entry["weeks"] == _weeks({})


def test_a_valued_week_only_in_w_minus_13_is_read_but_not_in_the_level() -> None:
    _seed({13: 1.50, 2: 1.30, 1: 1.32, 0: 1.34})
    entry = _entry(_state())
    assert entry["weeks"][0] == {"week_start": "2026-08-17", "ef": 1.50}
    assert entry["estimate"]["value"] == 1.32
    assert entry["weeks_valued"] == 3


def test_a_run_before_w_minus_13_is_not_read() -> None:
    _seed({14: 1.50, 2: 1.30, 1: 1.32, 0: 1.34})
    entry = _entry(_state())
    assert entry["weeks"] == _weeks({2: 1.30, 1: 1.32, 0: 1.34})


# --- the fixed band, whatever the threshold ------------------------------------------------------------


def _race(start: datetime.datetime, *, pace: float, duration_s: float = 1800.0) -> str:
    """A tagged race with 1 Hz records, as ``test_state_contract.py`` stores one."""
    start_time = start.isoformat()
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        sport="running",
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        activity_tag="race",
        timer_time_s=duration_s,
        quality_flags=[],
        summary={"duration_s": duration_s},
        context=Context(),
    )
    speed = 1000.0 / pace
    records = [
        Record(t=float(t), distance=t * speed, speed=speed, altitude=100.0, heart_rate=150.0)
        for t in range(int(duration_s) + 1)
    ]
    conn = db.get_connection()
    try:
        db.persist(conn, session, records, [], {})
    finally:
        conn.close()
    return session.session_id


def test_the_fixed_band_is_read_with_an_empty_threshold_map(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []
    real = response_weeks.weekly

    def spy(*args, **kwargs):
        calls.append(dict(kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(response_weeks, "weekly", spy)
    _seed(AC1_WEEKS)
    without = _entry(_state())
    for day in (6, 13, 20):
        _race(datetime.datetime(2026, 10, day, 7, 0, tzinfo=datetime.UTC), pace=270.0)
    body = _state()
    threshold = body["determinants"][0]
    print(f"  threshold estimate {threshold['estimate']}")
    assert threshold["estimate"] is not None
    assert threshold["estimate"]["confidence"] in ("medium", "high")
    assert _entry(body) == without
    print(f"  weekly keywords {[sorted(c) for c in calls]}")
    assert len(calls) == 2
    for call in calls:
        assert call["thresholds"] == {}
        assert call.get("threshold_unreadable", False) is False
        assert call["rules_version"] == steady_response.RULES_VERSION


# --- AC8: served beside the others, contract exact ------------------------------------------------------


def test_ac8_running_economy_is_appended_after_critical_speed() -> None:
    _seed(AC1_WEEKS)
    body = _state()
    assert [d["name"] for d in body["determinants"]] == NAMES


def _validate_state(contract: dict, body: dict) -> None:
    schemas = contract["components"]["schemas"]
    for index, determinant in enumerate(body["determinants"]):
        errors = contract_validate.validate(contract, schemas["Determinant"], determinant, f"$.determinants[{index}]")
        print(f"  {determinant['name']} ({determinant.get('unavailable')}): {errors or 'valid'}")
        assert errors == [], errors
    errors = contract_validate.validate(contract, schemas["StateModel"], body)
    assert errors == [], errors


def test_ac8_the_served_state_validates_against_the_contract(contract: dict) -> None:
    """A served entry, then each unavailable state, each validated whole against the contract."""
    ids = _seed(AC1_WEEKS)
    _validate_state(contract, _state())
    _raw_body(ids[3], _not_finite_body("nan"))
    body = _state()
    assert body["determinants"][3]["unavailable"] == "estimate_not_finite"
    _validate_state(contract, body)
    _raw_body(ids[3], UNREADABLE["band_and_band_minutes_disagree"])
    body = _state()
    assert body["determinants"][3]["unavailable"] == "rows_unreadable"
    _validate_state(contract, body)
    _sql("DROP TABLE session_response")
    body = _state()
    assert body["determinants"][3]["unavailable"] == "too_few_weeks"
    _validate_state(contract, body)
    # The validator can fail on this branch: a confidence the contract does not list is refused.
    broken = json.loads(json.dumps(body))
    broken["determinants"][3]["estimate"] = {"value": 1.3, "unit": "ef", "confidence": "high"}
    errors = contract_validate.validate(contract, contract["components"]["schemas"]["Determinant"], broken["determinants"][3])
    print(f"  a high confidence: {errors}")
    assert errors != []


def test_ac8_the_contract_branch_mapping_and_trend_schema(contract: dict) -> None:
    schemas = contract["components"]["schemas"]
    served = app.openapi()["components"]["schemas"]
    union = schemas["Determinant"]
    assert union["oneOf"][3] == {"$ref": f"{REF}RunningEconomyDeterminant"}
    assert union["discriminator"]["mapping"]["running_economy"] == f"{REF}RunningEconomyDeterminant"
    description = " ".join(union["description"].split())
    assert "`running_economy` (`RunningEconomyDeterminant`)" in description

    ours, theirs = schemas["RunningEconomyDeterminant"], served["RunningEconomyDeterminant"]
    print(f"  RunningEconomyDeterminant contract {sorted(ours['properties'])}; served {sorted(theirs['properties'])}")
    assert set(ours["properties"]) == set(theirs["properties"]) == {
        "name", "estimate", "unavailable", "trend", "weeks_valued", "weeks", "band",
    }
    assert set(ours["required"]) == set(theirs["required"]) == set(ours["properties"])
    assert ours["properties"]["name"] == {"type": "string", "enum": ["running_economy"]}
    assert ours["properties"]["unavailable"]["enum"] == ["too_few_weeks", "estimate_not_finite", "rows_unreadable"]
    assert ours["properties"]["trend"] == {"$ref": f"{REF}EconomyTrend"}

    trend, served_trend = schemas["EconomyTrend"], served["EconomyTrend"]
    assert set(trend["properties"]) == set(served_trend["properties"]) == {"direction", "change", "checks"}
    assert "rate" not in trend["properties"]
    assert trend["properties"]["direction"]["enum"] == ["improving", "stable", "declining", "unknown"]
    assert set(trend["required"]) == {"direction", "change", "checks"}

    value = schemas["RunningEconomyValue"]
    assert set(value["properties"]) == set(served["RunningEconomyValue"]["properties"]) == {"value", "unit", "confidence"}
    assert value["properties"]["unit"]["enum"] == ["ef"]
    assert value["properties"]["confidence"]["enum"] == ["low", "medium"]
    # The served schema too: ruling R5 says never high, so the served enum cannot widen alone.
    served_confidence = served["RunningEconomyValue"]["properties"]["confidence"]
    print(f"  [slice compared] served confidence {served_confidence}")
    assert served_confidence["enum"] == ["low", "medium"]
    week = schemas["EconomyWeek"]
    assert set(week["properties"]) == set(served["EconomyWeek"]["properties"]) == {"week_start", "ef"}


def test_ac8_the_contract_version_stays_0_7_0_draft(contract: dict) -> None:
    assert contract["info"]["version"] == "0.7.0-draft"


def test_a_served_value_is_finite_and_rounded_input() -> None:
    """The level is a median of the weekly values, each already rounded to 0.001 (reference
    section 2): ten minutes at 1.3004 serve 1.3 for their week."""
    _run("s-economy-round", _start(0), [1.3004] * 10)
    _seed({3: 1.31, 2: 1.32})
    entry = _entry(_state())
    assert entry["weeks"][-1] == {"week_start": "2026-11-16", "ef": 1.3}
    assert math.isfinite(entry["estimate"]["value"])
    assert entry["estimate"]["value"] == 1.31
