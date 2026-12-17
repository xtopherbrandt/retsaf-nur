"""``tests/support/paces_seed.py``: the store and clock the ``GET /paces`` tests read (F044).

Loaded by path, as the other ``tests/support`` modules are (the suite runs under
``--import-mode=importlib``). Every store is the autouse ``isolated_data_dir``; nothing here opens
a path outside it.

- **The half** is the race both anchors rest on today: 20 786.39 m (its GAP-equivalent distance)
  in 5496.5 s on 2026-11-29, stored as ``support/goal_seed.py`` stores races (flat 1 Hz records,
  tagged through ``PUT /race-tags``, a saved load each). On it threshold reads 258.17 s/km
  ``medium`` (b 1.06, the population default, one race) and the race line reads b 1.06 ``low``,
  F044's worked anchors.
- **The marathon** (42 195 m in 11 610 s) is outside the threshold's duration band, so threshold
  is not served while the race line is (AC-10). **The old half** (the same race 1200 days before
  the clock) is outside the race line's window, so the race line is not served while threshold is.
- **Garmin Coach sessions** carry ``workout_steps`` the way a structured workout file does: a
  warm-up, the active steps with their speed targets (m/s), recoveries between, a cool-down.
- **The clock** is ``main._utcnow`` frozen at a holder a test can move (a goal set before its race
  date reads ``completed`` once the clock passes it).
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api import main as main_module
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.metrics import critical_speed, threshold_pace
from runcoach_api.models import Context, Record, Session, SessionLap, SessionWorkoutStep

SUPPORT = Path(__file__).parent


def _load_support(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


goal_seed = _load_support("goal_seed")
oracle = _load_support("paces_oracle")

NOW = datetime(2026, 12, 16, 20, 0, tzinfo=UTC)  # 12:00 in Vancouver
ZONE = "America/Vancouver"
HALF_M, HALF_S = 20786.39, 5496.5
HALF = (datetime(2026, 11, 29, 16, 0, tzinfo=UTC), HALF_M, HALF_S)  # 08:00 local, 2026-11-29
MARATHON = (datetime(2026, 11, 29, 16, 0, tzinfo=UTC), 42195.0, 11610.0)
OLD_HALF = (NOW - timedelta(days=1200), HALF_M, HALF_S)
POPULATION_B = 1.06

# The half's anchors from the oracle's formulas (F043 section 2 item 2; F029/F032's closest race).
THRESHOLD_S = oracle.held(HALF_S / (HALF_M / 1000.0), HALF_S, POPULATION_B)
HALF_LINE = oracle.RaceLine(HALF_M, HALF_S, POPULATION_B, "low")
MARATHON_LINE = oracle.RaceLine(MARATHON[1], MARATHON[2], POPULATION_B, "low")

# Garmin Coach targets, (low, high) m/s. Tempo Run: the latest session's first active step reads
# 4:05-4:18/km; its second step is faster, and an older Tempo Run is slower again. Speed Repeats:
# 3:47-3:59 then the fastest, 3:09-3:22.
TEMPO_LATEST_START = datetime(2026, 11, 13, 0, 59, tzinfo=UTC)  # 2026-11-12 16:59 local
TEMPO_FIRST = (3.876, 4.082)
TEMPO_SECOND = (4.20, 4.35)
TEMPO_OLDER_START = datetime(2026, 11, 1, 15, 0, tzinfo=UTC)
TEMPO_OLDER = (3.70, 3.80)
SPEED_START = datetime(2026, 10, 16, 14, 30, tzinfo=UTC)  # 07:30 local, 2026-10-16
SPEED_FIRST = (4.182, 4.412)
SPEED_FASTEST = (4.955, 5.28)


class Clock:
    """``main._utcnow`` reads ``now``; a test may move it."""

    def __init__(self, now: datetime) -> None:
        self.now = now


def install(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch, now: datetime = NOW) -> Clock:
    """The isolated store under ``athlete_timezone`` America/Vancouver, the clock frozen at ``now``."""
    goal_seed._install_zone(isolated_data_dir, monkeypatch, ZONE)
    clock = Clock(now)
    monkeypatch.setattr(main_module, "_utcnow", lambda: clock.now)
    return clock


def races(client: TestClient, *items: tuple[datetime, float, float]) -> list[str]:
    """Store, tag and load each ``(start, distance m, time s)`` race."""
    return goal_seed._races(client, *items)


def garmin_session(start: datetime, workout_name: str, targets: list[tuple[float, float]]) -> str:
    """A running session with a Garmin Coach workout: 120 s warm-up, one 180 s active lap per
    target (speed, ``(low, high)`` m/s) with a 60 s recovery between, 120 s cool-down."""
    plan: list[tuple[str, float, float, tuple[float, float] | None]] = [("warmup", 120.0, 360.0, None)]
    for n, target in enumerate(targets):
        if n:
            plan.append(("recovery", 60.0, 420.0, None))
        plan.append(("active", 180.0, 1000.0 / ((target[0] + target[1]) / 2.0), target))
    plan.append(("cooldown", 120.0, 390.0, None))
    records = [Record(t=0.0, distance=0.0, speed=1000.0 / 360.0, altitude=100.0)]
    laps, steps, distance, t, lap_start = [], [], 0.0, 0, 0.0
    for index, (intensity, seconds, pace, target) in enumerate(plan):
        for _ in range(int(seconds)):
            t += 1
            distance += 1000.0 / pace
            records.append(Record(t=float(t), distance=distance, speed=1000.0 / pace, altitude=100.0))
        laps.append(
            SessionLap(
                lap_index=index,
                start_t=lap_start,
                end_t=lap_start + seconds,
                timer_s=seconds,
                intensity=intensity,
                wkt_step_index=index,
            )
        )
        steps.append(
            SessionWorkoutStep(
                step_index=index,
                workout_name=workout_name,
                intensity=intensity,
                duration_type="time",
                target_type="speed" if target else None,
                target_low=target[0] if target else None,
                target_high=target[1] if target else None,
            )
        )
        lap_start += seconds
    start_time = start.isoformat()
    total = sum(seconds for _i, seconds, _p, _t in plan)
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        sport="running",
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        timer_time_s=total,
        summary={"duration_s": total, "distance_m": distance},
        context=Context(),
    )
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
        db_module.persist(conn, session, records, [], {}, laps=(laps, steps))
    finally:
        conn.close()
    return session.session_id


def garmin_workouts() -> None:
    """The Garmin Coach sessions of AC-9: two Tempo Runs (the latest stored at 2026-11-13T00:59Z,
    the local day 2026-11-12) and one Speed Repeats; no hill workout."""
    garmin_session(TEMPO_OLDER_START, "Tempo Run", [TEMPO_OLDER])
    garmin_session(TEMPO_LATEST_START, "Tempo Run", [TEMPO_FIRST, TEMPO_SECOND])
    garmin_session(SPEED_START, "Speed Repeats", [SPEED_FIRST, SPEED_FASTEST])


def delete_workout_steps() -> int:
    """Remove every Garmin step target from the store; the sessions stay."""
    conn = db_module.get_connection()
    try:
        with conn:
            deleted = conn.execute("DELETE FROM workout_steps").rowcount
    finally:
        conn.close()
    return deleted


def paces(client: TestClient) -> dict:
    response = client.get("/paces")
    assert response.status_code == 200, f"GET /paces -> {response.status_code}: {response.text[:300]}"
    return response.json()


def rows(body: dict) -> dict[str, dict]:
    """The type rows by ``type``; every spec type exactly once."""
    by_type = {row["type"]: row for row in body["types"]}
    assert sorted(by_type) == sorted(oracle.TYPES) and len(body["types"]) == len(oracle.TYPES), body["types"]
    return by_type


def anchors(body: dict) -> dict[str, dict]:
    return {anchor["name"]: anchor for anchor in body["anchors"]}


def served_labels(client: TestClient) -> tuple[dict | None, dict | None]:
    """``GET /state``'s threshold and endurance-exponent estimates (``None`` when unavailable)."""
    response = client.get("/state")
    assert response.status_code == 200, response.text[:300]
    by_name = {d["name"]: d for d in response.json()["determinants"]}
    return by_name["functional_threshold_pace"]["estimate"], by_name["riegel_exponent"]["estimate"]


_REAL_ESTIMATE = threshold_pace.estimate


def threshold_label(monkeypatch: pytest.MonkeyPatch, label: str) -> None:
    """The seam for AC-2 and AC-13: ``threshold_pace.estimate`` serves its own value with ``label``
    (each call wraps the real estimator, so a test may set the label again)."""

    def labelled(*args, **kwargs):
        result = _REAL_ESTIMATE(*args, **kwargs)
        return result if result.unavailable is not None else replace(result, confidence=label)

    monkeypatch.setattr(threshold_pace, "estimate", labelled)


def critical_speed_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every critical-speed entry point a route could reach raises (AC-4)."""

    def boom(*args, **kwargs):
        raise AssertionError("critical speed was read")

    monkeypatch.setattr(critical_speed, "estimate", boom)
    monkeypatch.setattr(critical_speed, "needs_records", boom)
    monkeypatch.setattr(main_module, "_cs_determinant", boom)
    monkeypatch.setattr(main_module, "_cs_needs_records", boom)


def put_goal(client: TestClient, distance_m: float, race_date: str, target_time_s: float | None) -> dict:
    body: dict = {"race": {"distance_m": distance_m, "date": race_date}}
    if target_time_s is not None:
        body["target_time_s"] = target_time_s
    response = client.put("/goal", json=body)
    assert response.status_code == 200, response.text[:300]
    return response.json()


def get_goal(client: TestClient) -> dict:
    response = client.get("/goal")
    assert response.status_code == 200, response.text[:300]
    return response.json()
