"""The threshold-tied band end to end, through the app (F038 AC2's ``GET /state`` half, AC8 and
AC11; reference sections 2 to 5).

**The run.** ``strap_run_hrv`` is uploaded through ``POST /sessions``; its row in
``fixtures/README.md`` reads kind ``real run``, 1 Hz, FR945 LTE with an HRM-Pro Plus, run proof
``yes``. Its upload saves a ``computed`` row with 37 steady minutes whose GAP paces run from 304.4
to 334.7 s/km (printed by ``_steady_paces``). Of the other committed runs only ``dev_fields_run``
has ten or more steady minutes, and it is from 2024; so the races' paces are chosen to put this
run's tied band on its steady minutes, and the run's records stay the watch's own.

**The races** are stored through ``db.persist`` with 1 Hz chest-strap records on flat ground at one
GAP pace, as ``test_threshold_pace_qualifying.py`` builds them, 3600 s long (inside the 1200-7200 s
threshold band; a 60-minute race enters threshold at its own pace for any b, F043), so each race's
own row is ``computed`` too:

- AC2: race 1 at 250 s/km on 2026-08-22 and race 2 at 290 s/km a week later, both tagged at
  persist. Race 2 is judged on race 1 alone (tied band about 284-313 s/km, which holds its 290 s/km
  minutes); an estimate that held race 2 itself would sit near 273 s/km, whose band (about
  310-342 s/km) holds none of them. The run, eight days after race 2, has a threshold near
  273 s/km, whose band holds most of its steady minutes.
- AC8: one untagged race at 272 s/km on 2026-08-29, tagged later through ``PUT /race-tags``.

**The oracle** for a run's threshold is ``GET /state?as_of=<its start less 1 us>``, never a literal
pace: the threshold entry's ``estimate.value`` and ``estimate.confidence``.

**The zone and the clock**: this file's own config with ``Asia/Tokyo`` (no daylight saving, not the
athlete's), and ``main._utcnow`` frozen at 2026-09-08 12:00 UTC, two days after the run. The served
range is 2026-08-17 to 2026-09-06 local (three Monday-to-Sunday weeks; the run starts on Sunday
2026-09-06 at 23:01 local).

**AC11** uses the against-app harness of ``tests/support/against_app.py``, as
``test_response_fill_against_app.py`` does: ``strap_run_hrv`` and ``sample_run`` uploaded, and a
``smart`` run persisted by hand (``not_1hz``). Each upload's own row is kept, then rewritten as the
release before this one saved it (``rules_version`` 1, no ``steady`` and no fade keys); the oracle
for the fill is the row the upload saved, byte for byte.

**What is held constant**: one zone, one clock, one real run, flat hand-built races at one pace
each, the routes' default parameters but ``from``/``to`` and ``as_of``.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db, main
from runcoach_api.config import AppConfig
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.main import app
from runcoach_api.metrics import steady_response, threshold_pace
from runcoach_api.models import Context, Record, Session

TESTS = Path(__file__).parent
FIXTURES = TESTS / "fixtures"
SUPPORT = TESTS / "support"

ZONE = "Asia/Tokyo"
NOW = datetime.datetime(2026, 9, 8, 12, 0, tzinfo=datetime.UTC)
FROM, TO = "2026-08-17", "2026-09-06"
RUN_WEEK = "2026-08-31"
RUN_FILE = "strap_run_hrv.fit"
RACE_S = 3600.0
RACE_1 = (datetime.datetime(2026, 8, 22, 7, 0, tzinfo=datetime.UTC), 250.0)
RACE_2 = (datetime.datetime(2026, 8, 29, 7, 0, tzinfo=datetime.UTC), 290.0)
LATER_RACE = (datetime.datetime(2026, 8, 29, 7, 0, tzinfo=datetime.UTC), 272.0)
JUST_BEFORE = datetime.timedelta(microseconds=1)
FADE_KEYS = ("fade", "fade_unavailable", "fade_minutes")


def _load_support(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# The store, the races and the reads
# ---------------------------------------------------------------------------


@pytest.fixture
def client(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    """The app on the per-test store, with this file's zone and the clock frozen at ``NOW``."""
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
    assert db._load_config_cached().data_dir == isolated_data_dir
    monkeypatch.setattr(main, "_utcnow", lambda: NOW)
    conn = db.get_connection()
    try:
        db.init_schema(conn)
    finally:
        conn.close()
    with TestClient(app) as test_client:
        yield test_client
    db._load_config_cached.cache_clear()


def _race(start: datetime.datetime, pace: float, *, tagged: bool) -> str:
    """One flat 1 Hz chest-strap race of ``RACE_S`` at ``pace`` s/km, stored through
    ``db.persist`` (which saves its load and its response row), tagged a race when ``tagged``."""
    start_time = start.isoformat()
    speed = 1000.0 / pace
    records = [
        Record(t=float(t), distance=t * speed, speed=speed, altitude=100.0, heart_rate=170.0)
        for t in range(int(RACE_S) + 1)
    ]
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        sport="running",
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        recording_interval="1hz",
        hr_source="chest_strap",
        activity_tag="race" if tagged else None,
        timer_time_s=RACE_S,
        quality_flags=[],
        summary={"duration_s": RACE_S, "distance_m": records[-1].distance},
        context=Context(),
    )
    conn = db.get_connection()
    try:
        db.persist(conn, session, records, [], {})
    finally:
        conn.close()
    return session.session_id


def _upload(client: TestClient, name: str) -> tuple[str, str]:
    """Upload a fixture; its session id and stored start time."""
    reply = client.post("/sessions", files={"file": (name, (FIXTURES / name).read_bytes())})
    assert reply.status_code == 201, reply.text
    session_id = reply.json()["session_id"]
    return session_id, _stored(session_id)[0]


def _stored(session_id: str) -> tuple[str, dict]:
    conn = db.get_connection()
    try:
        row = conn.execute(
            "SELECT start_time, summary FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    finally:
        conn.close()
    return row["start_time"], json.loads(row["summary"])


def _response_rows() -> list[tuple]:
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


def _steady_paces(session_id: str) -> list[float]:
    body = json.loads({row[0]: row[3] for row in _response_rows()}[session_id])
    paces = sorted(minute["gap_pace_s_km"] for minute in body.get("steady") or [])
    print(f"  {session_id}: {body['status']}, steady GAP paces {[round(p, 1) for p in paces]}")
    return paces


def _response(client: TestClient) -> dict:
    reply = client.get("/metrics/response", params={"from": FROM, "to": TO})
    assert reply.status_code == 200, reply.text
    return reply.json()


def _run(reply: dict, session_id: str) -> dict:
    (run,) = [r for r in reply["runs"] if r["session_id"] == session_id]
    print(f"  run {session_id}: {run}")
    return run


def _week(reply: dict, week_start: str) -> dict:
    (week,) = [w for w in reply["weeks"] if w["week_start"] == week_start]
    print(f"  week {week_start}: tied {week['tied']}")
    return week


def _state(client: TestClient, as_of: datetime.datetime | None = None) -> tuple[bytes, dict]:
    """``GET /state`` at ``as_of`` (now when None): its body bytes and its threshold entry."""
    params = {} if as_of is None else {"as_of": as_of.isoformat()}
    reply = client.get("/state", params=params)
    assert reply.status_code == 200, f"GET /state {params}: {reply.status_code} {reply.text[:300]}"
    (entry,) = [e for e in reply.json()["determinants"] if e["name"] == "functional_threshold_pace"]
    estimate = entry["estimate"] or {}
    print(
        f"  GET /state {params}: T {estimate.get('value')!r} {estimate.get('confidence')}, "
        f"efforts {[e['session_id'] for e in entry['efforts']]}"
    )
    return reply.content, entry


def _just_before(start_time: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(start_time) - JUST_BEFORE


def _ac2_store(client: TestClient) -> tuple[str, str, str, str]:
    """The two tagged races and the real run; returns race 1, race 2, the run and its start."""
    race_1 = _race(*RACE_1, tagged=True)
    race_2 = _race(*RACE_2, tagged=True)
    run, start = _upload(client, RUN_FILE)
    assert len(_steady_paces(run)) >= 10
    assert len(_steady_paces(race_2)) >= 1
    return race_1, race_2, run, start


# ---------------------------------------------------------------------------
# AC2: the threshold is the one GET /state serves just before the run
# ---------------------------------------------------------------------------


def test_ac2_a_runs_threshold_equals_state_at_the_instant_before_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _race_1, _race_2, run, start = _ac2_store(client)
    route_b: list[tuple[float, str, str | None]] = []
    real_b = main._response_b

    def spy(*args, **kwargs):
        route_b.append(real_b(*args, **kwargs))
        return route_b[-1]

    monkeypatch.setattr(main, "_response_b", spy)
    reply = _response(client)
    served = _run(reply, run)
    _body, entry = _state(client, _just_before(start))
    # The threshold is the estimate just before the run with the route's own b (F043 AC7); the
    # races are 60 minutes long, so GET /state agrees whatever b either read uses.
    ((b, _b_source, _b_reason),) = route_b
    conn = db.get_connection()
    try:
        rows, _unreadable = db.read_threshold_effort_rows(conn, [])
    finally:
        conn.close()
    expected = threshold_pace.estimate(rows, _just_before(start), b)
    print(f"  [slice compared] route b {b!r}: served {served['threshold_s_km']!r} estimate {expected.value!r}")
    assert served["threshold_s_km"] == expected.value
    assert served["threshold_confidence"] == expected.confidence

    assert entry["estimate"] is not None
    assert entry["estimate"]["confidence"] in ("medium", "high")
    assert served["threshold_s_km"] == entry["estimate"]["value"]
    assert served["threshold_confidence"] == entry["estimate"]["confidence"]
    # The band holds the run's minutes, so the value is served, not only the threshold.
    assert served["tied_minutes"] >= 10
    week = _week(reply, RUN_WEEK)
    assert week["tied"]["unavailable"] is None
    assert week["tied"]["hr_bpm"] is not None
    assert reply["tied_unavailable"] is None


def test_ac2_a_race_is_not_in_its_own_threshold(client: TestClient) -> None:
    race_1, race_2, _run_id, _start = _ac2_store(client)
    race_2_start = _stored(race_2)[0]
    reply = _response(client)
    served = _run(reply, race_2)
    _before_body, before = _state(client, _just_before(race_2_start))
    _at_body, at = _state(client, datetime.datetime.fromisoformat(race_2_start))

    # Just before race 2 the estimate holds race 1 alone; at its start it holds race 2 too.
    assert [e["session_id"] for e in before["efforts"]] == [race_1]
    assert [e["session_id"] for e in at["efforts"]] == [race_1, race_2]
    assert served["threshold_s_km"] == before["estimate"]["value"]
    assert served["threshold_confidence"] == before["estimate"]["confidence"]
    assert served["threshold_s_km"] != at["estimate"]["value"]
    # Judged on race 1 alone, every one of race 2's steady minutes is tied; judged on an estimate
    # holding itself, none would be.
    paces = _steady_paces(race_2)
    assert served["tied_minutes"] == len(paces) >= 1
    assert all(steady_response.in_tied_band(p, before["estimate"]["value"]) for p in paces)
    assert not any(steady_response.in_tied_band(p, at["estimate"]["value"]) for p in paces)


def test_ac2_state_is_byte_equal_with_and_without_the_tied_fields_read(client: TestClient) -> None:
    _race_1, _race_2, run, start = _ac2_store(client)
    first, _entry = _state(client)
    again, _entry = _state(client)
    first_before, _entry = _state(client, _just_before(start))

    reply = _response(client)
    assert _run(reply, run)["tied_minutes"] >= 10, "the response read served no tied run"

    after, _entry = _state(client)
    after_before, _entry = _state(client, _just_before(start))
    print(f"  /state bodies: {len(first)}, {len(again)}, {len(after)} bytes")
    assert first == again
    assert after == first
    assert after_before == first_before


# ---------------------------------------------------------------------------
# AC8: a later race tag serves the week with no recompute
# ---------------------------------------------------------------------------


def _tag(client: TestClient, session_id: str) -> None:
    """Tag a stored run a race through ``PUT /race-tags``: Connect's start second, distance 0.5 %
    long and duration 0.5 % short, as ``test_response_feeds_nothing.py`` does."""
    start, summary = _stored(session_id)
    item = {
        "connect_activity_id": 7001,
        "start_time": datetime.datetime.fromisoformat(start)
        .astimezone(datetime.UTC)
        .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "distance_m": summary["distance_m"] * 1.005,
        "duration_s": summary["duration_s"] * 0.995,
        "race": True,
    }
    reply = client.put("/race-tags", json={"items": [item]})
    assert reply.status_code == 200, reply.text
    assert [(i["outcome"], i["session_id"]) for i in reply.json()["items"]] == [("tagged", session_id)]


class _Recomputes:
    """Counts every summary computed while it is installed: the store's recompute and the body
    builder every write path calls."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[str] = []
        for name in ("recompute_session_response", "_session_response_body"):
            real = getattr(db, name)

            def spy(*args, _real=real, _name=name, **kwargs):
                self.calls.append(_name)
                return _real(*args, **kwargs)

            monkeypatch.setattr(db, name, spy)


def _ac8_walk(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    race = _race(*LATER_RACE, tagged=False)
    run, _start = _upload(client, RUN_FILE)
    _steady_paces(run)
    rows_before = _response_rows()
    recomputes = _Recomputes(monkeypatch)
    before = _response(client)
    _tag(client, race)
    after = _response(client)
    rows_after = _response_rows()
    print(f"  summaries computed between the reads: {recomputes.calls}")
    return run, before, after, rows_before, rows_after, recomputes.calls


def test_ac8_a_later_race_tag_serves_the_tied_week_with_no_recompute(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, before, after, _rows_before, _rows_after, calls = _ac8_walk(client, monkeypatch)

    week_before = _week(before, RUN_WEEK)["tied"]
    assert week_before["unavailable"] == "no_threshold"
    assert week_before["hr_bpm"] is None
    assert week_before["runs_by_threshold"]["no_threshold"] == 1
    assert _run(before, run)["threshold_s_km"] is None

    week_after = _week(after, RUN_WEEK)["tied"]
    assert week_after["unavailable"] is None
    assert week_after["hr_bpm"] is not None and week_after["ef"] is not None
    assert week_after["minutes"] >= 10
    assert week_after["threshold_confidence"] in ("medium", "high")
    assert week_after["runs_by_threshold"]["tied"] == 1
    assert _run(after, run)["threshold_confidence"] in ("medium", "high")
    assert calls == []


def test_ac8_no_row_changed_between_the_two_reads(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_id, before, after, rows_before, rows_after, _calls = _ac8_walk(client, monkeypatch)
    assert _week(before, RUN_WEEK)["tied"]["hr_bpm"] is None
    assert _week(after, RUN_WEEK)["tied"]["hr_bpm"] is not None, "the tag served no tied value"
    print(f"  {len(rows_before)} rows before, {len(rows_after)} after")
    assert len(rows_before) == 2
    assert rows_after == rows_before
    for old, new in zip(rows_before, rows_after, strict=True):
        assert old[3].encode("utf-8") == new[3].encode("utf-8")


# ---------------------------------------------------------------------------
# AC11: the fill rewrites rules-version-1 rows
# ---------------------------------------------------------------------------

against_app = _load_support("against_app")
# The harness's fixture, bound here so pytest finds it.
cli_against_app = against_app.cli_against_app
SMART_ID = "smart-recorded-run"


def _v1_rows(client: TestClient) -> tuple[list[tuple], list[tuple]]:
    """Store two uploaded runs and a ``smart`` run, keep the rows their saves wrote, and rewrite
    each as rules version 1 saved it: no ``steady`` and no fade keys. Returns (saved, rewritten)."""
    for name in ("strap_run_hrv.fit", "sample_run.fit"):
        reply = client.post("/sessions", files={"file": (name, (FIXTURES / name).read_bytes())})
        assert reply.status_code == 201, reply.text
    smart = Session(
        session_id=SMART_ID,
        sport="running",
        source_vendor="garmin",
        start_time="2026-09-02T07:00:00+00:00",
        source_device="fr945",
        recording_interval="smart",
        hr_source="chest_strap",
    )
    conn = db.get_connection()
    try:
        db.persist(conn, smart, [], [], {})
        saved = _response_rows()
        with conn:
            for session_id, _version, _status, text in saved:
                body = json.loads(text)
                for key in ("steady", *FADE_KEYS):
                    body.pop(key, None)
                body["rules_version"] = 1
                db._write_session_response(conn, session_id, body)
    finally:
        conn.close()
    rewritten = _response_rows()
    for session_id, version, status, text in rewritten:
        body = json.loads(text)
        print(f"  v1 {session_id}: {status}, keys {sorted(body)}")
        assert version == 1 and body["rules_version"] == 1
        assert not {"steady", *FADE_KEYS} & set(body)
    return saved, rewritten


def test_ac11_the_fill_rewrites_rules_1_rows_to_rules_2_with_steady_and_fade(
    cli_against_app: TestClient,
) -> None:
    saved, rewritten = _v1_rows(cli_against_app)
    assert sorted(row[2] for row in rewritten) == ["computed", "computed", "not_1hz"]

    result = against_app._run("response", "fill")

    assert result.exit_code == 0, result.output
    print(result.output)
    filled = _response_rows()
    for session_id, version, status, text in filled:
        body = json.loads(text)
        print(f"  filled {session_id}: {status}, rules {version}, keys {sorted(body)}")
        assert version == 2 and body["rules_version"] == 2
        if status == "computed":
            assert isinstance(body["steady"], list)
            assert set(FADE_KEYS) <= set(body)
            assert (body["fade"] is None) != (body["fade_unavailable"] is None)
        else:
            # A run that is not 1 Hz gets an empty ``steady`` and no fade key.
            assert status == "not_1hz"
            assert body["steady"] == []
            assert not set(FADE_KEYS) & set(body)
    # The oracle: each filled row is the row its own upload saved, byte for byte.
    assert filled == saved
    for old, new in zip(saved, filled, strict=True):
        assert old[3].encode("utf-8") == new[3].encode("utf-8")


def test_ac11_a_second_fill_leaves_every_row_byte_equal(cli_against_app: TestClient) -> None:
    _v1_rows(cli_against_app)
    first = against_app._run("response", "fill")
    assert first.exit_code == 0, first.output
    after_first = _response_rows()
    assert {row[1] for row in after_first} == {2}

    second = against_app._run("response", "fill")

    assert second.exit_code == 0, second.output
    assert second.output == first.output
    after_second = _response_rows()
    assert after_second == after_first
    for old, new in zip(after_first, after_second, strict=True):
        assert old[3].encode("utf-8") == new[3].encode("utf-8")
