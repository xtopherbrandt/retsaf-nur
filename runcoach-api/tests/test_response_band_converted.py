"""``GET /metrics/response``'s tied band reads the converted threshold with the route's own b
(F043 AC7; reference section 2 item 3 and the F038 row of section 5).

**The store**: one race of 1200 s at GAP 240 s/km, stored through ``db.persist`` with flat 1 Hz
records and tagged a race, and three days later a steady run whose saved row is ``computed`` on the
current rules with ten steady minutes at 300 s/km (inside the tied band at either b below).

**The seam**: one race cannot fit b, so the route's riegel entry is fixed through
``main._response_riegel_entry``, the builder the route hands its snapshot's Riegel rows to. With b
1.0391 ``high`` the race enters at p60 250.129 s/km, so the run's tied band is 250.129 / 0.88 to
250.129 / 0.80 = 284.238-312.662 s/km; with b 1.0446 p60 is 251.526 and the band 285.825-314.407
(reference section 6, F038 band row). Under the population b (1.06) p60 is 255.398.

**The oracle** for "the route's own b" is ``threshold_pace.estimate`` over the stored rows at the
run's start less 1 us with that b; literal bands come from the reference's worked examples.
"""

from __future__ import annotations

import dataclasses
import datetime
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db, main
from runcoach_api.config import AppConfig
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.main import app
from runcoach_api.metrics import load_chart, riegel_b, steady_response, threshold_pace
from runcoach_api.models import Context, Record, Session

ZONE = "Europe/Berlin"
NOW = datetime.datetime(2026, 11, 18, 12, 0, tzinfo=datetime.UTC)
RANGE = {"from": "2026-11-02", "to": "2026-11-08"}
RACE_START = datetime.datetime(2026, 11, 1, 7, 0, tzinfo=datetime.UTC)
RACE_S = 1200.0
RACE_PACE = 240.0
RUN = ("s-steady-run", "2026-11-04T07:00:00+00:00")
STEADY_PACE = 300.0
JUST_BEFORE = datetime.timedelta(microseconds=1)


@pytest.fixture
def athlete(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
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
    _race()
    _steady_run()
    yield isolated_data_dir
    db._load_config_cached.cache_clear()


def _race() -> str:
    start_time = RACE_START.isoformat()
    speed = 1000.0 / RACE_PACE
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
        activity_tag="race",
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


def _steady_run() -> None:
    session_id, start_time = RUN
    conn = db.get_connection()
    try:
        db.persist(
            conn,
            Session(
                session_id=session_id,
                sport="running",
                source_vendor="garmin",
                start_time=start_time,
                source_device="fr945",
            ),
            [],
            [],
            {},
        )
        steady = [
            {"minute": 10.0 + i, "gap_pace_s_km": STEADY_PACE, "hr": 150.0 + i, "ef": 1.30 + i / 100}
            for i in range(10)
        ]
        body = {
            "rules_version": steady_response.RULES_VERSION,
            "status": "computed",
            "steady_minutes": len(steady),
            "band_minutes": len(steady),
            "band": steady,
            "steady": steady,
            "decoupling_pct": None,
            "decoupling_unavailable": "too_few_band_minutes",
        }
        db._write_session_response(conn, session_id, body)
        conn.commit()
    finally:
        conn.close()


def _entry(b: float, confidence: str = "high") -> riegel_b.RiegelEstimate:
    """A fitted riegel entry at ``b``: what the route's builder would return on a store that fits."""
    return riegel_b.RiegelEstimate(
        as_of=NOW,
        efforts=(),
        excluded=(),
        value=b,
        interval_low=b - 0.01,
        interval_high=b + 0.01,
        error=0.005,
        t_multiplier=1.0,
        confidence=confidence,
        provisional=False,
        population_default=False,
        below_one=False,
        unavailable=None,
    )


def _seam(monkeypatch: pytest.MonkeyPatch, result) -> list:
    """Fix the route's riegel builder: ``result`` is returned, or raised when an exception. The
    list records each call's Riegel rows."""
    calls: list = []

    def builder(riegel_rows, instant, chart, zone):
        calls.append((list(riegel_rows), instant, chart, zone))
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(main, "_response_riegel_entry", builder)
    return calls


def _get(client: TestClient | None = None):
    response = (client or TestClient(app)).get("/metrics/response", params=RANGE)
    return response


def _run(reply: dict) -> dict:
    (run,) = [r for r in reply["runs"] if r["session_id"] == RUN[0]]
    print(f"  run: {run}")
    return run


def _band(reply: dict) -> tuple[float, float]:
    t = _run(reply)["threshold_s_km"]
    band = (t / steady_response.TIED_TO_FRACTION, t / steady_response.TIED_FROM_FRACTION)
    print(f"  [slice compared] T={t!r} band={band!r}")
    return band


def _expected(b: float) -> threshold_pace.ThresholdPace:
    conn = db.get_connection()
    try:
        rows, _unreadable = db.read_threshold_effort_rows(conn, [])
    finally:
        conn.close()
    start = datetime.datetime.fromisoformat(RUN[1])
    return threshold_pace.estimate(rows, start - JUST_BEFORE, b)


def _session_response_rows() -> list[tuple]:
    conn = db.get_connection()
    try:
        return [
            tuple(r)
            for r in conn.execute(
                "SELECT session_id, rules_version, status, body FROM session_response ORDER BY session_id"
            ).fetchall()
        ]
    finally:
        conn.close()


def _busy() -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError("busy, by its code")
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY  # type: ignore[attr-defined]
    return exc


# ---------------------------------------------------------------------------
# AC7
# ---------------------------------------------------------------------------


def test_ac7_band_at_b_1_0391(athlete, monkeypatch) -> None:
    calls = _seam(monkeypatch, _entry(1.0391))
    response = _get()
    assert response.status_code == 200, response.text
    reply = response.json()
    low, high = _band(reply)
    assert _run(reply)["threshold_s_km"] == pytest.approx(250.129, abs=0.001)
    assert low == pytest.approx(284.238, abs=0.001)
    assert high == pytest.approx(312.662, abs=0.001)
    assert _run(reply)["tied_minutes"] == 10
    assert reply["tied_unavailable"] is None
    # The builder read the snapshot's Riegel rows (the race) at the request's instant.
    (call,) = calls
    assert [r["session_id"] for r in call[0]] == [derive_session_id("fr945", RACE_START.isoformat())]
    assert call[1] == NOW
    assert isinstance(call[2], load_chart.LoadChart)
    # The route serves the b it converted with, fitted, so with no fallback reason.
    assert (reply["b_used"], reply["b_fallback_reason"]) == (1.0391, None)


def test_ac7_band_at_b_1_0446(athlete, monkeypatch) -> None:
    _seam(monkeypatch, _entry(1.0446))
    reply = _get().json()
    low, high = _band(reply)
    assert _run(reply)["threshold_s_km"] == pytest.approx(251.526, abs=0.001)
    assert low == pytest.approx(285.825, abs=0.001)
    assert high == pytest.approx(314.407, abs=0.001)


def test_ac7_no_saved_row_rewritten_and_rules_version_unchanged(athlete, monkeypatch) -> None:
    before = _session_response_rows()
    assert len(before) == 2
    for b in (1.0391, 1.0446):
        _seam(monkeypatch, _entry(b))
        reply = _get().json()
        assert reply["rules_version"] == 2
        assert _session_response_rows() == before
    assert steady_response.RULES_VERSION == 2


def test_run_threshold_equals_estimate_with_the_routes_b(athlete, monkeypatch) -> None:
    for b in (1.0391, 1.0446):
        _seam(monkeypatch, _entry(b))
        served = _run(_get().json())
        expected = _expected(b)
        print(f"  b={b}: served {served['threshold_s_km']!r} expected {expected.value!r}")
        assert served["threshold_s_km"] == expected.value
        assert served["threshold_confidence"] == expected.confidence
        assert served["threshold_s_km"] != _expected(riegel_b.POPULATION_B).value
    # A riegel entry choose_b does not trust (low) converts with the population b.
    _seam(monkeypatch, _entry(1.0391, confidence="low"))
    served = _run(_get().json())
    assert served["threshold_s_km"] == _expected(riegel_b.POPULATION_B).value
    assert served["threshold_s_km"] == pytest.approx(255.398, abs=0.001)


def test_ordinary_riegel_fault_gives_population_b(athlete, monkeypatch) -> None:
    population = _expected(riegel_b.POPULATION_B).value
    assert population == pytest.approx(255.398, abs=0.001)
    # The builder raising an ordinary fault: b_unavailable, so 1.06.
    _seam(monkeypatch, ValueError("riegel entry could not be built"))
    response = _get()
    assert response.status_code == 200, response.text
    assert _run(response.json())["threshold_s_km"] == population
    assert response.json()["tied_unavailable"] is None
    # An ordinary fault inside the snapshot's Riegel half (the chart cannot be built, the Riegel
    # rows cannot be read), with the builder trusting 1.0391 were it reached: still 1.06.
    _seam(monkeypatch, _entry(1.0391))
    with monkeypatch.context() as patch:

        def no_chart(*_args, **_kwargs):
            raise ValueError("a session has no saved load row")

        patch.setattr(load_chart, "build_chart", no_chart)
        reply = _get().json()
        assert _run(reply)["threshold_s_km"] == population
        assert reply["tied_unavailable"] is None
    with monkeypatch.context() as patch:

        # An error in our own SQL carries SQLITE_ERROR: an ordinary fault, by its code.
        ordinary = sqlite3.OperationalError("no such column: oops")
        ordinary.sqlite_errorcode = sqlite3.SQLITE_ERROR  # type: ignore[attr-defined]
        assert not db._is_store_fault(ordinary)

        def no_rows(*_args, **_kwargs):
            raise ordinary

        patch.setattr(db, "_read_riegel_races", no_rows)
        reply = _get().json()
        assert _run(reply)["threshold_s_km"] == population
    # Unfaulted, the same seam gives 1.0391's threshold: the faults above are what moved b.
    assert _run(_get().json())["threshold_s_km"] == pytest.approx(250.129, abs=0.001)


def test_store_fault_propagates(athlete, monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)
    assert db._is_store_fault(_busy())
    with monkeypatch.context() as patch:
        _seam(patch, _busy())
        assert _get(client).status_code == 500
    for name in ("_read_riegel_races", "read_session_load_rows"):
        with monkeypatch.context() as patch:

            def locked(*_args, **_kwargs):
                raise sqlite3.OperationalError("database is locked")

            patch.setattr(db, name, locked)
            response = _get(client)
            print(f"  {name}: {response.status_code}")
            assert response.status_code == 500
    assert _get(client).status_code == 200


def test_the_riegel_read_is_inside_the_one_snapshot(athlete, monkeypatch) -> None:
    calls = {"read_response_inputs": 0, "read_state_inputs": 0, "read_threshold_effort_rows": 0}
    for name in calls:
        real = getattr(db, name)

        def spy(*args, _real=real, _name=name, **kwargs):
            calls[_name] += 1
            return _real(*args, **kwargs)

        monkeypatch.setattr(db, name, spy)
    _seam(monkeypatch, _entry(1.0391))
    assert _get().status_code == 200
    assert calls == {"read_response_inputs": 1, "read_state_inputs": 0, "read_threshold_effort_rows": 0}


def test_without_the_seam_one_race_reads_the_population_b(athlete) -> None:
    # One race cannot fit b: the real builder's entry falls back, so the run reads 1.06.
    reply = _get().json()
    assert _run(reply)["threshold_s_km"] == _expected(riegel_b.POPULATION_B).value
    assert dataclasses.is_dataclass(riegel_b.RiegelEstimate)
