"""``GET /state``'s ``durability`` entry (F040 AC4 to AC9 over the route; F040 reference sections 3
to 5, with the planning correction on ``rows_unreadable`` and the unavailable order).

**The store** is written through ``db``, never by upload, except for the fill test: each running
session is persisted by hand with a timer, a summary distance and duration (``persist`` saves it a
``not_1hz`` row), and its row is then written over with ``db._write_session_response`` from a body
built here: a current-rules ``computed`` body with a ``fade`` holding the run's ``fade_pct``, or an
older-rules body with no fade keys. A body the writer refuses (a NaN) is written as raw text. Race
tags go through ``PUT /race-tags``, so the read sees them live. No fixture here has run proof of a
90-minute chest-strap run, so the fades are constructed; the fill test uploads
``strap_run_hrv.fit`` (``fixtures/README.md``: kind real run, 1 Hz, chest strap, run proof yes)
and widens its timer by SQL so the refill judges it long.

**The oracle** is hand arithmetic on the seeded fades: AC4's level is the median of 2.0, -1.2 and
3.0 (2.0), and of the four with the race untagged (2.5). The trend stores below are laid out so
the three priors are 5.0 (three runs in W-14 .. W-16) and each current level is written here as
the decimal it is, never read back from the durability module.

**The clock and the zone**: ``main._utcnow`` is frozen at ``NOW`` (Wednesday 2026-11-18 12:00 UTC,
early Wednesday morning in America/Vancouver), so W0 is the local week of Monday 2026-11-16. A
week's runs start on its Tuesday (and the days after it) at 15:00 UTC, morning local. Local
instants are built with the zone itself, never a fixed offset, since the packaged tzdata decides
the zone's offset.

**Adversarial probe table** (the inputs the entry reads, fed through the route):

| input | forms fed | where |
|---|---|---|
| saved ``fade`` | absent key and null with ``fade_unavailable`` (not read, not unreadable); a list, an object without ``fade_pct``, ``fade_pct`` a string, ``true``, null (unreadable); NaN, Infinity, -Infinity, 1e400, an int beyond float range (not finite); -0.0 (served as is) | ``test_rows_unreadable_...``, ``test_ac8_a_nan_fade_...``, ``test_a_null_or_absent_fade_...``, ``test_a_negative_zero_fade_...`` |
| race tag | tagged, untagged (``PUT /race-tags``), ``Race`` (not the race tag), a tagged run with a NaN or unreadable fade | ``test_ac4_...``, ``test_a_tag_other_than_race_...``, ``test_ac8_a_nan_fade_...``, ``test_rows_unreadable_...`` |
| timer and duration | timer 5399 and 5400 on an older-rules row; timer null with duration 6000; both null | ``test_not_filled_reads_the_timer_the_duration_and_the_tag`` |
| ``rules_version`` | 1 with timer >= 5400 (not filled), 1 with timer < 5400 and 1 on a race (not counted) | the same |
| window | exactly 3 qualifying runs; a run in W-12 (prior, listed, not the level); W-25 listed, W-26 not read; an unreadable row in W-24 (not read) and W-23 (unreadable) | ``test_runs_lists_...``, ``test_an_unreadable_row_...`` |
| ``as_of`` | a run at exactly ``as_of`` (read) and one second after (not read); ``as_of`` on the calendar's first day | ``test_ac8_a_run_one_second_...``, ``test_an_as_of_on_the_calendar_s_first_day_...`` |

SQLite stores a NaN real as NULL, so a NaN timer reaches the read as a null timer (the duration
fallback); the timer's own NaN branch is pinned in the pure module's tests.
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
from runcoach_api.main import app
from runcoach_api.metrics import steady_response
from runcoach_api.models import Session

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CONTRACT = REPO / "contracts" / "openapi.yaml"
SUPPORT = TESTS / "support"
FIXTURES = TESTS / "fixtures"
STRAP_RUN = "strap_run_hrv.fit"
REF = "#/components/schemas/"

ZONE = "America/Vancouver"
NOW = datetime.datetime(2026, 11, 18, 12, 0, tzinfo=datetime.UTC)
W0 = datetime.date(2026, 11, 16)
NAMES = ["functional_threshold_pace", "riegel_exponent", "critical_speed", "running_economy", "durability"]
UNKNOWN = {"direction": "unknown", "change": None, "checks": [None, None, None]}
LONG_S = 6000.0
DISTANCE_M = 20000.0
#: AC4: fade by week k (W-k); the W0 run is the one tagged race.
AC4 = {9: 2.0, 6: -1.2, 3: 3.0, 0: 8.0}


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


# --- the store ----------------------------------------------------------------------------------------


def _start(k: int, n: int = 0, w0: datetime.date = W0) -> str:
    """Week W-k's Tuesday plus ``n`` days (0 .. 5), 15:00 UTC (morning, local)."""
    assert 0 <= n <= 5
    day = w0 - datetime.timedelta(weeks=k) + datetime.timedelta(days=1 + n)
    return datetime.datetime.combine(day, datetime.time(15, 0), tzinfo=datetime.UTC).isoformat()


def _body(fade_pct: float | None = None, *, rules_version: int = steady_response.RULES_VERSION, **fade) -> dict:
    """A ``computed`` body with no band minutes; on the current rules it carries ``fade`` (with
    ``fade_pct``) or, for None, ``fade`` null with ``fade_unavailable``; older rules carry no fade keys."""
    body: dict = {
        "rules_version": rules_version,
        "status": "computed",
        "steady": [],
        "steady_minutes": 0,
        "band_minutes": 0,
        "band": [],
        "decoupling_pct": None,
        "decoupling_unavailable": "too_few_band_minutes",
    }
    if rules_version < steady_response.RULES_VERSION:
        del body["steady"]
        return body
    if fade_pct is None and not fade:
        body.update(fade=None, fade_unavailable="too_few_minutes")
        return body
    body["fade"] = {
        "fade_pct": fade_pct,
        "ef_first": 1.40,
        "ef_final": 1.33,
        "minutes_first": 8,
        "minutes_final": 12,
        "minutes_total": 100,
        "median_steady_gap_s_km": 300.0,
        **fade,
    }
    body["fade_unavailable"] = None
    return body


def _sql(statement: str, *args) -> None:
    conn = db.get_connection()
    try:
        conn.execute(statement, args)
        conn.commit()
    finally:
        conn.close()


def _run(
    session_id: str,
    start_time: str,
    body: dict | None,
    *,
    timer: float | None = LONG_S,
    duration: float | None = LONG_S,
) -> str:
    """A running session with ``timer`` and a summary ``duration``; its saved row is ``body``, or
    no row at all for None."""
    session = Session(
        session_id=session_id,
        sport="running",
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        timer_time_s=timer,
        summary={"distance_m": DISTANCE_M, "duration_s": duration},
    )
    conn = db.get_connection()
    try:
        db.persist(conn, session, [], [], {})
        if body is None:
            conn.execute("DELETE FROM session_response WHERE session_id = ?", (session_id,))
        else:
            db._write_session_response(conn, session_id, body)
        conn.commit()
    finally:
        conn.close()
    return session_id


def _fade_run(k: int, pct: float, n: int = 0, w0: datetime.date = W0) -> str:
    return _run(f"s-dur-w{k}-{n}", _start(k, n, w0), _body(pct))


def _seed(fades: dict[int, float], w0: datetime.date = W0) -> dict[int, str]:
    return {k: _fade_run(k, pct, w0=w0) for k, pct in fades.items()}


def _raw_body(session_id: str, text: str) -> None:
    """Write a stored body as raw text, past the writer's own refusal of a non-finite value."""
    _sql("UPDATE session_response SET body = ? WHERE session_id = ?", text, session_id)


def _tag(client: TestClient, start_time: str, race: bool) -> None:
    item = {
        "connect_activity_id": 1,
        "start_time": start_time,
        "distance_m": DISTANCE_M,
        "duration_s": LONG_S,
        "race": race,
    }
    reply = client.put("/race-tags", json={"items": [item]})
    assert reply.status_code == 200, reply.text
    outcome = reply.json()["items"][0]["outcome"]
    print(f"  race-tags {race}: {outcome}")
    assert outcome == ("tagged" if race else "cleared")


def _table() -> list[tuple]:
    conn = db.get_connection()
    try:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT session_id, rules_version, status, body FROM session_response ORDER BY session_id"
            )
        ]
    finally:
        conn.close()


def _state(client: TestClient | None = None, **params) -> dict:
    response = (client or TestClient(app)).get("/state", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _entry(body: dict) -> dict:
    names = [d["name"] for d in body["determinants"]]
    assert names == NAMES, names
    entry = body["determinants"][4]
    print(
        f"  durability: estimate {entry['estimate']}, unavailable {entry['unavailable']}, "
        f"not_filled {entry['not_filled']}, runs_counted {entry['runs_counted']}, trend {entry['trend']}"
    )
    print(f"  runs {[(r['session_id'], r['fade_pct']) for r in entry['runs']]}")
    return entry


def _served(entry: dict, value: float) -> None:
    assert entry["unavailable"] is None
    assert entry["estimate"] == {"value": value, "unit": "percent", "confidence": "low"}
    assert entry["emerging"] is True


# --- AC4: the level and races ------------------------------------------------------------------------------


def test_ac4_the_level_is_the_median_of_the_qualifying_fades() -> None:
    with TestClient(app) as client:
        ids = _seed(AC4)
        _tag(client, _start(0), race=True)
        entry = _entry(_state(client))
    _served(entry, 2.0)
    assert entry["runs_counted"] == 3
    assert entry["not_filled"] == 0
    assert entry["trend"] == UNKNOWN
    assert entry["runs"] == [
        {"session_id": ids[k], "start_time": _start(k), "fade_pct": AC4[k]} for k in (9, 6, 3)
    ]


def test_ac4_untagging_the_race_moves_the_value_with_no_refill() -> None:
    with TestClient(app) as client:
        ids = _seed(AC4)
        _tag(client, _start(0), race=True)
        rows = _table()
        tagged = _entry(_state(client))
        _tag(client, _start(0), race=False)
        untagged = _entry(_state(client))
        assert _table() == rows  # nothing was written to the saved rows between the reads
        _tag(client, _start(0), race=True)
        again = _entry(_state(client))
    _served(tagged, 2.0)
    assert tagged["runs_counted"] == 3
    _served(untagged, 2.5)
    assert untagged["runs_counted"] == 4
    assert [r["session_id"] for r in untagged["runs"]] == [ids[k] for k in (9, 6, 3, 0)]
    assert again == tagged


def test_a_tag_other_than_race_counts_the_run() -> None:
    """Only the stored tag ``race`` is the race tag: ``Race`` counts, as the race reader reads it."""
    ids = _seed(AC4)
    _sql("UPDATE sessions SET activity_tag = 'Race' WHERE session_id = ?", ids[0])
    entry = _entry(_state())
    _served(entry, 2.5)
    assert entry["runs_counted"] == 4


def test_a_negative_zero_fade_is_served_as_is() -> None:
    ids = _seed({2: -0.0, 1: -0.0, 0: -0.0})
    entry = _entry(_state())
    assert entry["unavailable"] is None
    assert entry["estimate"]["value"] == 0.0
    assert math.copysign(1.0, entry["estimate"]["value"]) == -1.0
    assert [math.copysign(1.0, r["fade_pct"]) for r in entry["runs"]] == [-1.0] * 3
    assert len(ids) == 3


# --- AC5: too few runs ----------------------------------------------------------------------------------------


def test_ac5_two_runs_are_too_few_runs() -> None:
    _seed({5: 2.0, 1: 3.0})
    entry = _entry(_state())
    assert entry["estimate"] is None
    assert entry["unavailable"] == "too_few_runs"
    assert entry["runs_counted"] == 2
    assert entry["not_filled"] == 0
    assert entry["trend"] == UNKNOWN
    assert entry["emerging"] is True


def test_an_empty_store_is_too_few_runs() -> None:
    entry = _entry(_state())
    assert entry == {
        "name": "durability",
        "estimate": None,
        "emerging": True,
        "unavailable": "too_few_runs",
        "not_filled": 0,
        "trend": UNKNOWN,
        "runs_counted": 0,
        "runs": [],
    }


def test_a_store_without_the_table_is_too_few_runs() -> None:
    _seed(AC4)
    _sql("DROP TABLE session_response")
    entry = _entry(_state())
    assert entry["unavailable"] == "too_few_runs"
    assert entry["runs"] == []
    assert entry["not_filled"] == 0


# --- AC6: old rows and the fill ----------------------------------------------------------------------------------


def _older(k: int, n: int, **times) -> str:
    return _run(f"s-dur-old-w{k}-{n}", _start(k, n), _body(rules_version=1), **times)


def test_ac6_an_older_rules_run_counts_not_filled_beside_the_value() -> None:
    _seed({9: 2.0, 6: -1.2, 3: 3.0, 0: 8.0})
    _older(3, 2)
    entry = _entry(_state())
    _served(entry, 2.5)
    assert entry["runs_counted"] == 4
    assert entry["not_filled"] == 1


def test_ac6_two_current_runs_and_one_unfilled_are_run_fill() -> None:
    _seed({6: -1.2, 0: 8.0})
    _older(3, 2)
    entry = _entry(_state())
    assert entry["estimate"] is None
    assert entry["unavailable"] == "run_fill"
    assert entry["not_filled"] == 1
    assert entry["runs_counted"] == 2


def test_ac6_a_run_with_no_saved_row_is_not_counted() -> None:
    _seed({6: -1.2, 0: 8.0})
    _run("s-dur-no-row", _start(3, 2), None)
    entry = _entry(_state())
    assert entry["unavailable"] == "too_few_runs"
    assert entry["not_filled"] == 0
    assert entry["runs_counted"] == 2
    assert all(r["session_id"] != "s-dur-no-row" for r in entry["runs"])


@pytest.mark.parametrize(
    ("timer", "duration", "race", "counted"),
    [
        (5400.0, None, False, 1),
        (5399.0, 6000.0, False, 0),
        (None, 6000.0, False, 1),
        (None, 5399.0, False, 0),
        (None, None, False, 0),
        (6000.0, 6000.0, True, 0),
    ],
)
def test_not_filled_reads_the_timer_the_duration_and_the_tag(
    timer: float | None, duration: float | None, race: bool, counted: int
) -> None:
    """An older-rules row is not filled when the run is long (the timer, else the summary's
    duration, at least 5400 s) and not a race."""
    _seed({6: -1.2, 4: 1.0, 0: 8.0})
    sid = _older(3, 2, timer=timer, duration=duration)
    if race:
        _sql("UPDATE sessions SET activity_tag = 'race' WHERE session_id = ?", sid)
    entry = _entry(_state())
    assert entry["not_filled"] == counted
    _served(entry, 1.0)


def _fixture_run(client: TestClient) -> tuple[str, datetime.datetime]:
    reply = client.post("/sessions", files={"file": (STRAP_RUN, (FIXTURES / STRAP_RUN).read_bytes())})
    assert reply.status_code == 201, reply.text
    session_id = reply.json()["session_id"]
    conn = db.get_connection()
    try:
        (start_time,) = conn.execute("SELECT start_time FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    finally:
        conn.close()
    return session_id, datetime.datetime.fromisoformat(start_time)


def test_ac6_after_the_fill_not_filled_is_zero() -> None:
    """The uploaded run, its timer widened to 6000 s and its row put back on the previous rules
    (no ``steady`` or fade keys), sits in W-3 of an ``as_of`` three weeks later: not filled, then
    refilled through ``POST /sessions/{id}/response/recompute``, after which it is counted nowhere
    as not filled and the entry is served."""
    with TestClient(app) as client:
        sid, start = _fixture_run(client)
        as_of = start + datetime.timedelta(weeks=3)
        local = as_of.astimezone(ZoneInfo(ZONE)).date()
        w0 = local - datetime.timedelta(days=local.weekday())
        print(f"  fixture run {sid} at {start.isoformat()}; as_of {as_of.isoformat()}, W0 {w0}")
        for k, pct in {9: 2.0, 6: -1.2, 4: 3.0, 1: 8.0}.items():
            _fade_run(k, pct, w0=w0)
        _sql("UPDATE sessions SET timer_time_s = ? WHERE session_id = ?", LONG_S, sid)
        conn = db.get_connection()
        try:
            (text,) = conn.execute("SELECT body FROM session_response WHERE session_id = ?", (sid,)).fetchone()
        finally:
            conn.close()
        older = {k: v for k, v in json.loads(text).items() if k not in ("steady", "fade", "fade_unavailable", "fade_minutes")}
        older["rules_version"] = 1
        _sql("UPDATE session_response SET rules_version = 1, body = ? WHERE session_id = ?", json.dumps(older), sid)

        before = _entry(_state(client, as_of=as_of.isoformat()))
        assert before["not_filled"] == 1
        _served(before, 2.5)

        reply = client.post(f"/sessions/{sid}/response/recompute")
        assert reply.status_code == 200, reply.text
        assert reply.json()["rules_version"] == steady_response.RULES_VERSION
        conn = db.get_connection()
        try:
            (text,) = conn.execute("SELECT body FROM session_response WHERE session_id = ?", (sid,)).fetchone()
        finally:
            conn.close()
        saved = json.loads(text)
        print(f"  refilled: status {saved['status']}, fade {saved.get('fade')}, unavailable {saved.get('fade_unavailable')}")
        assert saved["status"] == "computed"
        assert "fade" in saved

        after = _entry(_state(client, as_of=as_of.isoformat()))
    assert after["not_filled"] == 0
    assert after["unavailable"] is None
    assert after["estimate"] is not None
    assert after["runs_counted"] == (4 if saved["fade"] is None else 5)


# --- AC7: the trend through the route ------------------------------------------------------------------------------

#: Three runs at 5.0 in W-14 .. W-16 set every prior (W-23 .. W-12, W-24 .. W-13, W-25 .. W-14) to
#: 5.0; three runs in W-9 .. W-11 set level(W-2); runs in W-1 then W0 move level(W-1) and level(W0).
PRIORS = {14: 5.0, 15: 5.0, 16: 5.0}
TREND_CASES = {
    # levels 4.0, 3.6, 3.0: deltas -1.0, -1.4, -2.0.
    "improving": (
        {9: [3.0], 10: [3.0], 11: [3.0], 1: [4.2, 4.2, 4.2], 0: [4.0]},
        {"direction": "improving", "change": -1.0, "checks": [-1.0, -1.4, -2.0]},
        4.0,
    ),
    # levels 6.0, 7.9, 6.0: deltas +1.0, +2.9, +1.0.
    "declining": (
        {9: [6.0], 10: [6.0], 11: [6.0], 1: [9.8, 9.8, 9.8], 0: [6.0]},
        {"direction": "declining", "change": 1.0, "checks": [1.0, 2.9, 1.0]},
        6.0,
    ),
    # levels 6.0, 7.9, 5.9: deltas +1.0, +2.9, +0.9.
    "stable": (
        {9: [5.9], 10: [5.9], 11: [5.9], 1: [9.9, 9.9, 9.9], 0: [6.0]},
        {"direction": "stable", "change": 1.0, "checks": [1.0, 2.9, 0.9]},
        6.0,
    ),
}


@pytest.mark.parametrize("case", [*TREND_CASES, "a_prior_with_two_runs"])
def test_ac7_trend_directions_at_one_point_held_three_checks(case: str) -> None:
    if case == "a_prior_with_two_runs":
        weeks, _, level = TREND_CASES["improving"]
        priors = {14: 5.0, 15: 5.0}
        trend = UNKNOWN
    else:
        weeks, trend, level = TREND_CASES[case]
        priors = PRIORS
    for k, pct in priors.items():
        _fade_run(k, pct)
    for k, fades in weeks.items():
        for n, pct in enumerate(fades):
            _fade_run(k, pct, n)
    entry = _entry(_state())
    _served(entry, level)
    if case == "a_prior_with_two_runs":
        # every prior holds 2 runs: no check, so the change and checks are null too
        assert entry["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}
    else:
        assert entry["trend"] == trend


# --- AC8: as-of, finiteness, unreadable rows ----------------------------------------------------------------------------


def test_ac8_a_run_one_second_after_as_of_is_not_read() -> None:
    """The W0 run starts exactly at ``as_of`` and is read; a run one second later would move the
    value (to 2.5) and is not read."""
    _seed({9: 2.0, 6: -1.2})
    at = datetime.datetime(2026, 11, 17, 15, 0, tzinfo=datetime.UTC)
    _run("s-dur-at", at.isoformat(), _body(3.0))
    later = at + datetime.timedelta(seconds=1)
    _run("s-dur-later", later.isoformat(), _body(8.0))
    entry = _entry(_state(as_of=at.isoformat()))
    _served(entry, 2.0)
    assert entry["runs_counted"] == 3
    assert entry["runs"][-1]["session_id"] == "s-dur-at"
    moved = _entry(_state(as_of=later.isoformat()))
    _served(moved, 2.5)


NOT_FINITE = {
    "nan": "NaN",
    "infinity": "Infinity",
    "minus_infinity": "-Infinity",
    "overflowing_float": "1e400",
    "int_beyond_float": "1" + "0" * 400,
}


def _with_pct(text: str) -> str:
    body = _body(12345.5)
    return json.dumps(body).replace("12345.5", text)


@pytest.mark.parametrize("case", [*NOT_FINITE, "nan_on_a_race"])
def test_ac8_a_nan_fade_is_estimate_not_finite_with_runs_served(case: str) -> None:
    ids = _seed(AC4)
    _raw_body(ids[3], _with_pct(NOT_FINITE.get(case, "NaN")))
    if case == "nan_on_a_race":
        _sql("UPDATE sessions SET activity_tag = 'race' WHERE session_id = ?", ids[3])
    entry = _entry(_state())
    assert entry["estimate"] is None
    assert entry["unavailable"] == "estimate_not_finite"
    assert entry["trend"] == UNKNOWN
    expected = {k: AC4[k] for k in (9, 6, 3, 0)}
    if case == "nan_on_a_race":
        del expected[3]
    else:
        expected[3] = None  # served null: JSON carries no NaN; the entry says why
    assert [(r["session_id"], r["fade_pct"]) for r in entry["runs"]] == [(ids[k], v) for k, v in expected.items()]


UNREADABLE = {
    "fade_a_list": '"fade": [1, 2]',
    "fade_a_string": '"fade": "2.0"',
    "fade_without_fade_pct": '"fade": {"ef_first": 1.4}',
    "fade_pct_a_string": '"fade": {"fade_pct": "2.0"}',
    "fade_pct_true": '"fade": {"fade_pct": true}',
    "fade_pct_null": '"fade": {"fade_pct": null}',
}


def _unreadable_text(case: str) -> str:
    if case == "body_not_json":
        return "{not json"
    if case == "body_a_list":
        return "[1, 2]"
    body = _body(2.0)
    del body["fade"]
    text = json.dumps(body)
    return text[:-1] + ", " + UNREADABLE[case] + "}"


@pytest.mark.parametrize("case", [*UNREADABLE, "body_not_json", "body_a_list", "on_a_race"])
def test_rows_unreadable_when_a_fade_is_not_an_object_or_lacks_a_numeric_fade_pct(case: str) -> None:
    ids = _seed(AC4)
    if case == "on_a_race":
        # tagged before the first read: the race readers see the tag in both reads
        _sql("UPDATE sessions SET activity_tag = 'race' WHERE session_id = ?", ids[3])
    before = _state()
    _raw_body(ids[3], _unreadable_text("fade_a_list" if case == "on_a_race" else case))
    after = _state()
    entry = _entry(after)
    assert entry["estimate"] is None
    assert entry["unavailable"] == "rows_unreadable"
    assert entry["trend"] == UNKNOWN
    assert entry["emerging"] is True
    # The other determinants are served as they were; economy reads the same rows, so a body it
    # cannot read itself moves it, and only those cases leave it out of the comparison.
    others = 3 if case in ("body_not_json", "body_a_list") else 4
    assert after["determinants"][:others] == before["determinants"][:others]


def test_a_stored_start_time_with_no_offset_makes_the_entry_rows_unreadable_not_too_few_runs() -> None:
    # The writer never stores a start time without an offset; one written from outside makes
    # durability raise ValueError, which the entry reads as rows it cannot read, listing nothing.
    instant = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=datetime.UTC)
    row = {
        "session_id": "naive",
        "start_time": "2026-11-18T07:00:00",
        "body": _body(3.0),
        "activity_tag": None,
        "timer_time_s": LONG_S,
        "duration_s": LONG_S,
    }
    entry = main._durability_entry([row], instant, ZoneInfo("UTC"))
    print(f"[slice compared] unavailable={entry['unavailable']} runs={entry['runs']} counted={entry['runs_counted']}")
    assert entry["unavailable"] == "rows_unreadable"
    assert entry["runs"] == [] and entry["runs_counted"] == 0 and entry["estimate"] is None
    assert entry["trend"] == UNKNOWN


@pytest.mark.parametrize("form", ["absent", "null_with_fade_unavailable"])
def test_a_null_or_absent_fade_is_not_read_and_not_unreadable(form: str) -> None:
    ids = _seed({9: 2.0, 6: -1.2, 3: 3.0, 0: 8.0})
    body = _body(None)
    if form == "absent":
        del body["fade"]
    _raw_body(ids[3], json.dumps(body))
    entry = _entry(_state())
    _served(entry, 2.0)
    assert entry["runs_counted"] == 3


@pytest.mark.parametrize(("k", "unreadable"), [(23, True), (24, False), (25, False)])
def test_an_unreadable_row_counts_in_w_minus_23_to_w0_only(k: int, unreadable: bool) -> None:
    ids = _seed({2: 2.0, 1: 3.0, 0: 4.0, k: 1.0})
    _raw_body(ids[k], _unreadable_text("fade_a_list"))
    entry = _entry(_state())
    assert (entry["unavailable"] == "rows_unreadable") is unreadable
    if not unreadable:
        _served(entry, 3.0)


def test_the_unavailable_order_is_rows_unreadable_not_finite_run_fill_too_few_runs() -> None:
    """Each store adds one reason to the one before: the first reason in the order wins."""
    _seed({6: -1.2})
    assert _entry(_state())["unavailable"] == "too_few_runs"
    _older(3, 2)
    assert _entry(_state())["unavailable"] == "run_fill"
    nan = _fade_run(2, 1.0)
    _raw_body(nan, _with_pct("NaN"))
    assert _entry(_state())["unavailable"] == "estimate_not_finite"
    bad = _fade_run(1, 1.0)
    _raw_body(bad, _unreadable_text("fade_without_fade_pct"))
    entry = _entry(_state())
    assert entry["unavailable"] == "rows_unreadable"
    assert entry["not_filled"] == 1


def test_runs_lists_w_minus_25_to_w0_oldest_first() -> None:
    """W-26 is not read; W-25 and W-12 are listed but outside the level's window; ties in the same
    week are listed by start time."""
    ids = _seed({26: 9.0, 25: 7.0, 12: 6.0, 2: 1.0, 0: 3.0})
    same_week = _fade_run(2, 2.0, n=3)
    entry = _entry(_state())
    _served(entry, 2.0)
    assert entry["runs_counted"] == 3
    assert [r["session_id"] for r in entry["runs"]] == [ids[25], ids[12], ids[2], same_week, ids[0]]
    assert [r["start_time"] for r in entry["runs"]] == [_start(25), _start(12), _start(2), _start(2, 3), _start(0)]


@pytest.mark.parametrize("as_of", ["0001-01-01T00:00:00+00:00", "0001-01-01T12:00:00Z", "0001-01-20"])
def test_an_as_of_on_the_calendar_s_first_day_is_served(as_of: str) -> None:
    """W-25 .. W0 would run off the calendar, and a UTC instant on the first day reads a local date
    before it in this zone: the entry is served from what can be read, never a 500."""
    _seed(AC4)
    entry = _entry(_state(as_of=as_of))
    assert entry["unavailable"] == "too_few_runs"
    assert entry["runs"] == []
    assert entry["not_filled"] == 0


# --- AC9: served beside the others, contract exact ------------------------------------------------------------------------


def test_ac9_durability_is_appended_after_running_economy() -> None:
    _seed(AC4)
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


def test_ac9_the_served_state_validates_against_the_contract(contract: dict) -> None:
    """A served entry, then each unavailable state, each validated whole against the contract."""
    ids = _seed(AC4)
    body = _state()
    assert body["determinants"][4]["unavailable"] is None
    _validate_state(contract, body)
    _raw_body(ids[3], _with_pct("NaN"))
    body = _state()
    assert body["determinants"][4]["unavailable"] == "estimate_not_finite"
    assert None in [r["fade_pct"] for r in body["determinants"][4]["runs"]]
    _validate_state(contract, body)
    _raw_body(ids[3], _unreadable_text("fade_a_list"))
    body = _state()
    assert body["determinants"][4]["unavailable"] == "rows_unreadable"
    _validate_state(contract, body)
    _sql("DELETE FROM session_response WHERE session_id IN (?, ?)", ids[3], ids[6])
    _older(3, 2)
    body = _state()
    assert body["determinants"][4]["unavailable"] == "run_fill"
    _validate_state(contract, body)
    _sql("DROP TABLE session_response")
    body = _state()
    assert body["determinants"][4]["unavailable"] == "too_few_runs"
    _validate_state(contract, body)
    # The validator can fail on this branch: a confidence the contract does not list is refused,
    # and so is an entry not flagged emerging.
    for change in ({"estimate": {"value": 1.0, "unit": "percent", "confidence": "medium"}}, {"emerging": False}):
        broken = {**body["determinants"][4], **change}
        errors = contract_validate.validate(contract, contract["components"]["schemas"]["Determinant"], broken)
        print(f"  {change}: {errors}")
        assert errors != []


def test_ac9_the_contract_branch_mapping_and_trend_schema(contract: dict) -> None:
    schemas = contract["components"]["schemas"]
    served = app.openapi()["components"]["schemas"]
    union = schemas["Determinant"]
    assert union["oneOf"][-1] == {"$ref": f"{REF}DurabilityDeterminant"}
    assert union["discriminator"]["mapping"]["durability"] == f"{REF}DurabilityDeterminant"
    description = " ".join(union["description"].split())
    print(f"  {description}")
    assert "`durability` (`DurabilityDeterminant`)" in description
    assert "`critical_speed` (`CriticalSpeedDeterminant`)" in description
    assert "The other name (`vvo2max`) is planned" in description

    ours, theirs = schemas["DurabilityDeterminant"], served["DurabilityDeterminant"]
    print(f"  DurabilityDeterminant contract {sorted(ours['properties'])}; served {sorted(theirs['properties'])}")
    assert set(ours["properties"]) == set(theirs["properties"]) == {
        "name", "estimate", "emerging", "unavailable", "not_filled", "trend", "runs_counted", "runs",
    }
    assert set(ours["required"]) == set(theirs["required"]) == set(ours["properties"])
    assert ours["properties"]["name"] == {"type": "string", "enum": ["durability"]}
    assert ours["properties"]["unavailable"]["enum"] == ["rows_unreadable", "estimate_not_finite", "run_fill", "too_few_runs"]
    assert ours["properties"]["trend"] == {"$ref": f"{REF}DurabilityTrend"}

    trend, served_trend = schemas["DurabilityTrend"], served["DurabilityTrend"]
    assert set(trend["properties"]) == set(served_trend["properties"]) == {"direction", "change", "checks"}
    assert "rate" not in trend["properties"]
    assert trend["properties"]["direction"]["enum"] == ["improving", "stable", "declining", "unknown"]
    assert set(trend["required"]) == {"direction", "change", "checks"}

    value = schemas["DurabilityValue"]
    assert set(value["properties"]) == set(served["DurabilityValue"]["properties"]) == {"value", "unit", "confidence"}
    assert value["properties"]["unit"]["enum"] == ["percent"]
    assert value["properties"]["confidence"]["enum"] == ["low"]
    run = schemas["DurabilityRun"]
    assert set(run["properties"]) == set(served["DurabilityRun"]["properties"]) == {"session_id", "start_time", "fade_pct"}
    assert contract["info"]["version"] == "0.8.0-draft"
