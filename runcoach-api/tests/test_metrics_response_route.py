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
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api import db, main
from runcoach_api.config import AppConfig
from runcoach_api.main import app
from runcoach_api.metrics import steady_response
from runcoach_api.models import Session

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CONTRACT = REPO / "contracts" / "openapi.yaml"
SUPPORT = TESTS / "support"
PATH = "/metrics/response"
REF_PREFIX = "#/components/schemas/"
COMPONENTS = ["ResponseBand", "ResponseCounts", "ResponseMetrics", "ResponseRun", "ResponseWeek"]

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


def _computed(session_id: str, start_time: str, hrs, efs, *, rules_version: int = steady_response.RULES_VERSION, extra_steady: int = 0) -> str:
    """A running session whose saved row is ``computed`` with one band minute per (hr, ef) pair, and
    ``extra_steady`` steady minutes outside the band."""
    _persist(session_id, start_time)
    band = [
        {"minute": 10.0 + i, "gap_pace_s_km": 300.0, "hr": hr, "ef": ef} for i, (hr, ef) in enumerate(zip(hrs, efs))
    ]
    body = {
        "rules_version": rules_version,
        "status": "computed",
        "steady_minutes": len(band) + extra_steady,
        "band_minutes": len(band),
        "band": band,
        "decoupling_pct": None,
        "decoupling_unavailable": "too_few_band_minutes",
    }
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
        }
    ]
    assert [(r["session_id"], r["local_date"], r["band_minutes"]) for r in reply["runs"]] == [
        (MONDAY_RUN[0], MONDAY, 6),
        (SUNDAY_RUN[0], SUNDAY, 5),
    ]
    for run in reply["runs"]:
        assert run["decoupling_pct"] is None and run["decoupling_unavailable"] == "too_few_band_minutes"
    assert reply["counts"] == {**ZERO_COUNTS, "computed": 2}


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
        ("s-response-monday", 1, "computed"),
        ("s-response-not-1hz", 1, "not_1hz"),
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
    assert contract["info"]["version"] == "0.7.0-draft"

    # Placement: the path right after /metrics/load; the components before ThresholdPaceParameters.
    paths = list(contract["paths"])
    assert paths.index(PATH) == paths.index("/metrics/load") + 1
    components = list(contract["components"]["schemas"])
    assert components[-6:] == [
        "ResponseBand",
        "ResponseWeek",
        "ResponseRun",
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
    # repairs the two counts, and that nothing reads the values; in the contract and as served.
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
            "nothing reads these values",
            # The two reachable refusals beyond the reference's three (section 6).
            "a from after this week is a 422 on from",
            "a range that runs off the calendar is a 422",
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
