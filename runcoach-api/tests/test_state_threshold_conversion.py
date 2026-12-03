"""``GET /state`` serves the converted threshold (F043 AC2 through the route, AC4 through the route, AC8's
API half; reference sections 2 to 5).

One b per read: the route chooses it from the ``riegel_exponent`` entry it serves in the same
response (``threshold_pace.choose_b``), converts every race with it, and serves ``b_used``,
``b_source`` and ``b_fallback_reason`` (also when the estimate is unavailable), each race's
``held_pace_s_per_km``, the capped label with ``confidence_capped`` and ``confidence_from_error``,
every qualified workout in ``confirmations`` and those of the last 42 days in ``workout_check``.
``efforts`` holds races only.

Sessions are stored through ``db.persist`` with synthetic 1 Hz flat records, so F013's GAP pace is
the given pace exactly; every request runs under the autouse isolated store with the clock frozen
through ``main._utcnow``. Where a test needs b 1.0391 ``high`` (one or two races cannot fit b), the
seam is ``riegel_b.estimate``, replaced by a fixed result the route then serves as its
``riegel_exponent`` entry, as AC7 fixes the route's riegel entry. Converted paces are checked against
the reference's literal values (section 6, to 0.001) and against ``_held``, the formula typed in
here, never with ``==``.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api import main as main_module
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.main import app
from runcoach_api.metrics import riegel_b
from runcoach_api.models import Context, Record, Session, SessionLap, SessionWorkoutStep

NOW = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
TOL = 0.001
B = 1.0391
GOAL_PACE_TARGET = (3.6301, 3.7914)  # m/s: 4:23.8-4:35.5/km, a Goal Pace Run's step
RACE_FIELDS = {
    "session_id",
    "start_time",
    "kind",
    "duration_s",
    "gap_pace_s_per_km",
    "held_pace_s_per_km",
    "gap_coverage",
    "gps_degraded_fraction",
    "gain",
}
# F024, F027 and F043 reference section 1, typed in from the references.
PARAMETERS = {
    "typical_error": 0.025,
    "doubling_days": 42,
    "coverage": 0.80,
    "high_max_error": 0.025,
    "medium_max_error": 0.05,
    "short_race_s": 1800,
    "workout_min_active_s": 590,
    "workout_min_rep_s": 290,
    "workout_rep_band": 1.10,
    "held_s": 3600,
    "band_min_s": 1200,
    "band_max_s": 7200,
    "population_b": 1.06,
    "confirm_tolerance": 0.03,
    "confirm_noise_factor": 4,
    "workout_check_days": 42,
}


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "_utcnow", lambda: NOW)


def _held(pace: float, duration: float, b: float) -> float:
    """``p * (3600 / d) ** (1 - 1 / b)``, typed in from F043 reference section 2 item 2."""
    return pace * (3600.0 / duration) ** (1.0 - 1.0 / b)


def _persist(session: Session, records: list[Record], laps=None) -> str:
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
        db_module.persist(conn, session, records, [], {}, laps=laps)
    finally:
        conn.close()
    return session.session_id


def _race(start: datetime, duration_s: float, pace: float) -> str:
    """A tagged race of ``duration_s`` at ``pace`` s/km, 1 Hz flat records."""
    start_time = start.isoformat()
    speed = 1000.0 / pace
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        sport="running",
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        activity_tag="race",
        timer_time_s=duration_s,
        summary={"duration_s": duration_s, "distance_m": duration_s * speed},
        context=Context(),
    )
    records = [
        Record(t=float(t), distance=t * speed, speed=speed, altitude=100.0, heart_rate=150.0)
        for t in range(int(duration_s) + 1)
    ]
    return _persist(session, records)


def _workout(
    start: datetime,
    pace: float,
    *,
    active_s: float = 1200.0,
    target: tuple[str, float | None, float | None] = ("speed", *GOAL_PACE_TARGET),
    workout_name: str | None = "Goal Pace Run",
) -> str:
    """A Training-tagged workout: 300 s warm-up at 6:00/km, one work lap of ``active_s`` at ``pace``
    naming step 1 (its target ``target``: type, low m/s, high m/s), 300 s cool-down at 6:30/km."""
    plan = [("warmup", 300.0, 360.0, 0), ("active", active_s, pace, 1), ("cooldown", 300.0, 390.0, 2)]
    records, distance, t = [Record(t=0.0, distance=0.0, speed=1000.0 / 360.0, altitude=100.0)], 0.0, 0
    laps, lap_start = [], 0.0
    for index, (intensity, seconds, step_pace, step) in enumerate(plan):
        for _ in range(int(seconds)):
            t += 1
            distance += 1000.0 / step_pace
            records.append(Record(t=float(t), distance=distance, speed=1000.0 / step_pace, altitude=100.0))
        laps.append(
            SessionLap(
                lap_index=index,
                start_t=lap_start,
                end_t=lap_start + seconds,
                timer_s=seconds,
                intensity=intensity,
                wkt_step_index=step,
            )
        )
        lap_start += seconds
    target_type, low, high = target
    steps = [
        SessionWorkoutStep(step_index=0, workout_name=workout_name, intensity="warmup", duration_type="time"),
        SessionWorkoutStep(
            step_index=1,
            workout_name=workout_name,
            intensity="active",
            duration_type="time",
            target_type=target_type,
            target_low=low,
            target_high=high,
        ),
        SessionWorkoutStep(
            step_index=2, workout_name=workout_name, intensity="cooldown", duration_type="time"
        ),
    ]
    start_time = start.isoformat()
    total = sum(seconds for _i, seconds, _p, _s in plan)
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        sport="running",
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        activity_tag="threshold_workout",
        timer_time_s=total,
        summary={"duration_s": total},
        context=Context(),
    )
    return _persist(session, records, laps=(laps, steps))


def _fixed_riegel(
    monkeypatch: pytest.MonkeyPatch,
    value: float | None = B,
    confidence: str | None = "high",
    *,
    unavailable: str | None = None,
) -> list[int]:
    """The seam: ``riegel_b.estimate`` returns a fixed b (the route serves it as ``riegel_exponent``).
    Returns a list that grows by one per call, so a test can count the reads."""
    calls: list[int] = []

    def fixed(rows, as_of, fitness, zone):
        calls.append(1)
        available = unavailable is None
        return riegel_b.RiegelEstimate(
            as_of=as_of,
            efforts=(),
            excluded=(),
            value=value if available else None,
            interval_low=value - 0.01 if available and value is not None else None,
            interval_high=value + 0.01 if available and value is not None else None,
            error=0.01 if available else None,
            t_multiplier=3.077684 if available else None,
            confidence=confidence if available else None,
            provisional=False,
            population_default=False,
            below_one=available and value is not None and value < 1,
            unavailable=unavailable,
        )

    monkeypatch.setattr(riegel_b, "estimate", fixed)
    return calls


def _counted_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Wrap the real ``riegel_b.estimate`` to count its calls."""
    calls: list[int] = []
    real = riegel_b.estimate

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(riegel_b, "estimate", counted)
    return calls


def _body(as_of: str | None = None) -> dict:
    with TestClient(app) as client:
        response = client.get("/state", params={} if as_of is None else {"as_of": as_of})
    assert response.status_code == 200, response.text
    return response.json()


def _entries(body: dict) -> tuple[dict, dict]:
    threshold, riegel = body["determinants"][:2]
    assert (threshold["name"], riegel["name"]) == ("functional_threshold_pace", "riegel_exponent")
    return threshold, riegel


def _print(threshold: dict, riegel: dict) -> None:
    print(
        f"  riegel {riegel['estimate']} unavailable {riegel['unavailable']} default {riegel['population_default']}"
    )
    print(
        f"  b_used {threshold['b_used']} source {threshold['b_source']} reason {threshold['b_fallback_reason']}; "
        f"estimate {threshold['estimate']} error {threshold['error']} capped {threshold['confidence_capped']} "
        f"from_error {threshold['confidence_from_error']}"
    )
    for effort in threshold["efforts"]:
        print(f"  effort {effort}")
    for row in threshold["confirmations"]:
        print(f"  confirmation {row}")
    for row in threshold["workout_check"]:
        print(f"  check {row}")
    for row in threshold["excluded"]:
        print(f"  excluded {row}")


# Three races on one Riegel line (b 1.05), each within 28 days of the last, so the real fit of
# b is trusted (`medium` or `high`); every one lies in the threshold band.
LINE_B = 1.05
LINE = [
    (datetime(2026, 9, 6, 7, 0, tzinfo=UTC), 5000.0),
    (datetime(2026, 9, 13, 7, 0, tzinfo=UTC), 10000.0),
    (datetime(2026, 9, 20, 7, 0, tzinfo=UTC), 21097.5),
]


def _line_races() -> list[tuple[str, float, float]]:
    """``(session_id, duration_s, pace)`` of the three races on the line ``t = 1200 (d / 5000) ** 1.05``."""
    stored = []
    for start, distance in LINE:
        duration = float(round(1200.0 * (distance / 5000.0) ** LINE_B))
        pace = duration * 1000.0 / distance
        stored.append((_race(start, duration, pace), duration, pace))
    return stored


# ---------------------------------------------------------------------------
# b and each race's 60-minute pace
# ---------------------------------------------------------------------------


def test_state_serves_held_pace_b_and_source() -> None:
    """Three races fit a trusted b: the route converts each race with the b it serves beside it,
    ``fitted``, and serves each race's pace as run and at 60 minutes."""
    races = _line_races()
    threshold, riegel = _entries(_body())
    _print(threshold, riegel)
    assert riegel["unavailable"] is None and riegel["population_default"] is False
    assert riegel["estimate"]["confidence"] in ("medium", "high")
    b = riegel["estimate"]["value"]
    assert abs(b - LINE_B) < 0.01
    assert (threshold["b_used"], threshold["b_source"], threshold["b_fallback_reason"]) == (b, "fitted", None)
    assert [e["session_id"] for e in threshold["efforts"]] == [s for s, _d, _p in races]
    for effort, (_sid, duration, pace) in zip(threshold["efforts"], races, strict=True):
        assert effort["kind"] == "race"
        assert effort["duration_s"] == duration
        assert effort["gap_pace_s_per_km"] == pytest.approx(pace, rel=1e-9)
        assert abs(effort["held_pace_s_per_km"] - _held(pace, duration, b)) <= TOL
    # The half (over 60 minutes) converts faster than it was run; the 5K and 10K slower.
    five, ten, half = threshold["efforts"]
    assert five["held_pace_s_per_km"] > five["gap_pace_s_per_km"]
    assert ten["held_pace_s_per_km"] > ten["gap_pace_s_per_km"]
    assert half["held_pace_s_per_km"] < half["gap_pace_s_per_km"]


def test_state_uses_the_riegel_entry_it_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    """``b_used`` is the served ``riegel_exponent.value`` when it is fitted and trusted, from one
    riegel read per request; two races give the population default and 1.06 with its reason; a
    fitted b labelled ``low`` gives 1.06 and ``low_confidence``, the riegel entry served as read."""
    calls = _counted_reads(monkeypatch)
    _line_races()
    threshold, riegel = _entries(_body())
    _print(threshold, riegel)
    assert len(calls) == 1, "one riegel read per GET /state"
    assert threshold["b_used"] == riegel["estimate"]["value"]
    assert threshold["b_source"] == "fitted" and threshold["b_fallback_reason"] is None


def test_state_uses_the_riegel_entry_it_serves_population_and_low(monkeypatch: pytest.MonkeyPatch) -> None:
    _race(datetime(2026, 9, 6, 7, 0, tzinfo=UTC), 1200.0, 240.0)
    _race(datetime(2026, 9, 13, 7, 0, tzinfo=UTC), 3600.0, 250.0)
    threshold, riegel = _entries(_body())
    _print(threshold, riegel)
    assert riegel["population_default"] is True and riegel["estimate"]["value"] == 1.06
    assert (threshold["b_used"], threshold["b_source"], threshold["b_fallback_reason"]) == (
        1.06,
        "population",
        "population_default",
    )
    [five, hour] = threshold["efforts"]
    assert abs(five["held_pace_s_per_km"] - 255.398) <= TOL  # reference section 6: 1200 s at 240, b 1.06
    assert abs(hour["held_pace_s_per_km"] - 250.0) <= 1e-9

    _fixed_riegel(monkeypatch, B, "low")
    threshold, riegel = _entries(_body())
    _print(threshold, riegel)
    assert (riegel["estimate"]["value"], riegel["estimate"]["confidence"]) == (B, "low")
    assert (threshold["b_used"], threshold["b_source"], threshold["b_fallback_reason"]) == (
        1.06,
        "population",
        "low_confidence",
    )
    assert abs(threshold["efforts"][0]["held_pace_s_per_km"] - 255.398) <= TOL


def test_state_b_fields_served_when_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    """No race: the estimate is unavailable and the b fields are still served. On an empty store the
    riegel entry is the population default; with workouts only and the riegel read unavailable,
    ``b_unavailable``, and each workout is a confirmation with no ``off_by`` or ``label_before`` and
    a check row with no ``vs_threshold``."""
    threshold, riegel = _entries(_body())
    _print(threshold, riegel)
    assert threshold["unavailable"] == "no_qualifying_effort" and threshold["estimate"] is None
    assert (threshold["b_used"], threshold["b_source"], threshold["b_fallback_reason"]) == (
        1.06,
        "population",
        "population_default",
    )
    assert threshold["confidence_capped"] is False and threshold["confidence_from_error"] is None
    assert threshold["confirmations"] == [] and threshold["workout_check"] == []

    _fixed_riegel(monkeypatch, unavailable="estimate_not_finite")
    workout = _workout(NOW - timedelta(days=3), 250.0)
    threshold, riegel = _entries(_body())
    _print(threshold, riegel)
    assert riegel["unavailable"] == "estimate_not_finite"
    assert threshold["unavailable"] == "no_qualifying_effort"
    assert (threshold["b_used"], threshold["b_source"], threshold["b_fallback_reason"]) == (
        1.06,
        "population",
        "b_unavailable",
    )
    assert threshold["efforts"] == [] and threshold["excluded"] == []
    [confirmation] = threshold["confirmations"]
    assert (confirmation["session_id"], confirmation["confirmed"]) == (workout, False)
    assert confirmation["off_by"] is None and confirmation["label_before"] is None
    [check] = threshold["workout_check"]
    assert (check["session_id"], check["vs_threshold"], check["confirmed"]) == (workout, None, False)


# ---------------------------------------------------------------------------
# The band through the route (AC2)
# ---------------------------------------------------------------------------


def test_state_band_edges_through_the_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """Races of 1199, 1200, 7200 and 7201 s: the 1200 s and 7200 s races are used (250.129 and
    253.306 at b 1.0391), the others excluded as ``outside_threshold_band``."""
    _fixed_riegel(monkeypatch)
    under = _race(datetime(2026, 9, 1, 7, 0, tzinfo=UTC), 1199.0, 240.0)
    low = _race(datetime(2026, 9, 8, 7, 0, tzinfo=UTC), 1200.0, 240.0)
    high = _race(datetime(2026, 9, 15, 7, 0, tzinfo=UTC), 7200.0, 260.0)
    over = _race(datetime(2026, 9, 22, 7, 0, tzinfo=UTC), 7201.0, 260.0)
    threshold, riegel = _entries(_body())
    _print(threshold, riegel)
    assert (threshold["b_used"], threshold["b_source"]) == (B, "fitted")
    assert [(e["session_id"], e["duration_s"]) for e in threshold["efforts"]] == [
        (low, 1200.0),
        (high, 7200.0),
    ]
    held = [e["held_pace_s_per_km"] for e in threshold["efforts"]]
    assert abs(held[0] - 250.129) <= TOL and abs(held[1] - 253.306) <= TOL
    assert [(e["session_id"], e["reason"]) for e in threshold["excluded"]] == [
        (under, "outside_threshold_band"),
        (over, "outside_threshold_band"),
    ]


# ---------------------------------------------------------------------------
# Confirmations, the cap and the workout check (AC4, AC8)
# ---------------------------------------------------------------------------


AC4_RACE_1 = datetime(2026, 7, 1, 7, 0, tzinfo=UTC)
AC4_RACE_2 = AC4_RACE_1 + timedelta(days=42)
AC4_WORKOUT = AC4_RACE_2 + timedelta(days=7)


def test_state_serves_confirmations_and_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC4's store through GET /state at b 1.0391 ``high``: a 1200 s race at 240, 42 days later a
    5400 s race at 260, 7 days later a workout at 260.0 (2.015 % off). Read at the workout: value
    254.865, error 2.476 %, served ``medium`` (capped; the error alone reads ``high``), the workout
    ``confirmed`` with ``label_before`` ``medium``, and listed in the workout check."""
    _fixed_riegel(monkeypatch)
    first = _race(AC4_RACE_1, 1200.0, 240.0)
    second = _race(AC4_RACE_2, 5400.0, 260.0)
    workout = _workout(AC4_WORKOUT, 260.0)
    threshold, riegel = _entries(_body(as_of=AC4_WORKOUT.isoformat()))
    _print(threshold, riegel)
    assert (threshold["b_used"], threshold["b_source"], threshold["b_fallback_reason"]) == (B, "fitted", None)
    assert [e["session_id"] for e in threshold["efforts"]] == [first, second]
    assert abs(threshold["efforts"][0]["held_pace_s_per_km"] - 250.129) <= TOL
    assert abs(threshold["efforts"][1]["held_pace_s_per_km"] - 256.063) <= TOL
    assert abs(threshold["efforts"][1]["gain"] - 0.8) <= TOL
    assert abs(threshold["estimate"]["value"] - 254.865) <= TOL
    assert abs(threshold["error"] * 100 - 2.476) <= TOL
    assert threshold["estimate"]["confidence"] == "medium"
    assert threshold["confidence_capped"] is True and threshold["confidence_from_error"] == "high"
    assert threshold["excluded"] == []
    [confirmation] = threshold["confirmations"]
    assert confirmation["session_id"] == workout and confirmation["workout_name"] == "Goal Pace Run"
    assert confirmation["gap_pace_s_per_km"] == pytest.approx(260.0, rel=1e-9)
    assert (confirmation["confirmed"], confirmation["label_before"]) == (True, "medium")
    assert abs(confirmation["off_by"] * 100 - 2.015) <= TOL
    [check] = threshold["workout_check"]
    assert (check["session_id"], check["confirmed"], check["counted_s"]) == (workout, True, 1200.0)
    assert check["vs_threshold"] == pytest.approx(260.0 / threshold["estimate"]["value"] - 1, rel=1e-9)

    # Read before the workout: the races alone (error 2.850 %, medium, not capped), no confirmation.
    threshold, _riegel = _entries(_body(as_of=(AC4_WORKOUT - timedelta(microseconds=1)).isoformat()))
    assert abs(threshold["estimate"]["value"] - 254.865) <= TOL
    assert abs(threshold["error"] * 100 - 2.850) <= TOL
    assert threshold["estimate"]["confidence"] == "medium" and threshold["confidence_capped"] is False
    assert threshold["confirmations"] == [] and threshold["workout_check"] == []


def test_state_serves_the_workout_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """One 60-minute race at 250 (250.0 for any b), then four workouts: one 50 days before now (a
    confirmation, not listed), one 10 days before at 255 (2 % off: confirmed), one 5 days before
    with a heart-rate target (no speed target) and one 3 days before at 262 (4.8 % off). The check
    lists the last three newest first, each with its counted time, targets, confirmed and
    ``vs_threshold`` against the served value."""
    _fixed_riegel(monkeypatch)
    race = _race(NOW - timedelta(days=60), 3600.0, 250.0)
    old = _workout(NOW - timedelta(days=50), 252.0)
    near = _workout(NOW - timedelta(days=10), 255.0, active_s=900.0)
    hr = _workout(NOW - timedelta(days=5), 256.0, target=("heart_rate", 150.0, 160.0), workout_name=None)
    off = _workout(NOW - timedelta(days=3), 262.0)
    threshold, riegel = _entries(_body())
    _print(threshold, riegel)
    assert [e["session_id"] for e in threshold["efforts"]] == [race]
    assert [c["session_id"] for c in threshold["confirmations"]] == [old, near, hr, off]
    value = threshold["estimate"]["value"]
    assert value == pytest.approx(250.0, abs=1e-9)
    goal = {"low_s_per_km": 1000 / GOAL_PACE_TARGET[1], "high_s_per_km": 1000 / GOAL_PACE_TARGET[0]}
    expected = [
        (off, "Goal Pace Run", 1200.0, 262.0, [goal], False),
        (hr, None, 1200.0, 256.0, [], True),
        (near, "Goal Pace Run", 900.0, 255.0, [goal], True),
    ]
    assert len(threshold["workout_check"]) == len(expected)
    for row, (sid, name, counted, pace, targets, confirmed) in zip(
        threshold["workout_check"], expected, strict=True
    ):
        assert (row["session_id"], row["workout_name"], row["counted_s"], row["confirmed"]) == (
            sid,
            name,
            counted,
            confirmed,
        )
        assert row["gap_pace_s_per_km"] == pytest.approx(pace, rel=1e-9)
        assert row["targets"] == [pytest.approx(t, rel=1e-12) for t in targets]
        assert row["vs_threshold"] == pytest.approx(pace / value - 1, rel=1e-9)
    assert threshold["workout_check"][0]["vs_threshold"] > 0.03


# ---------------------------------------------------------------------------
# The served shape
# ---------------------------------------------------------------------------


def test_state_parameters_serve_the_new_keys() -> None:
    """``parameters`` serves F043's constants beside F024's and F027's, with their JSON types."""
    _race(datetime(2026, 9, 20, 8, 0, tzinfo=UTC), 3600.0, 262.0)
    threshold, _riegel = _entries(_body())
    print(f"  parameters {threshold['parameters']}")
    assert threshold["parameters"] == PARAMETERS
    for key, value in PARAMETERS.items():
        assert type(threshold["parameters"][key]) is type(value), key


def test_efforts_hold_races_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """A race, a qualified workout and a workout under the counted-time floor: ``efforts`` holds the
    race alone with the race fields only (no workout field), the qualified workout is a confirmation
    in neither list, the short one is excluded with its reason."""
    _fixed_riegel(monkeypatch)
    race = _race(datetime(2026, 9, 6, 7, 0, tzinfo=UTC), 3600.0, 255.0)
    qualified = _workout(datetime(2026, 9, 13, 7, 0, tzinfo=UTC), 258.0)
    short = _workout(datetime(2026, 9, 20, 7, 0, tzinfo=UTC), 258.0, active_s=300.0)
    threshold, riegel = _entries(_body())
    _print(threshold, riegel)
    [effort] = threshold["efforts"]
    assert set(effort) == RACE_FIELDS
    assert (effort["session_id"], effort["kind"]) == (race, "race")
    assert [c["session_id"] for c in threshold["confirmations"]] == [qualified]
    assert [(e["session_id"], e["kind"], e["reason"]) for e in threshold["excluded"]] == [
        (short, "threshold_workout", "active_time_below_minimum")
    ]
    assert math.isfinite(threshold["estimate"]["value"])


def test_state_at_the_calendars_first_day_serves_an_empty_check() -> None:
    """``as_of=0001-01-01``: the 42-day window would start before the calendar; the read is a 200
    with no workout listed, never an ``OverflowError``."""
    _race(datetime(2026, 9, 6, 7, 0, tzinfo=UTC), 3600.0, 255.0)
    _workout(datetime(2026, 9, 13, 7, 0, tzinfo=UTC), 258.0)
    threshold, _riegel = _entries(_body(as_of="0001-01-01"))
    assert threshold["unavailable"] == "no_qualifying_effort"
    assert threshold["confirmations"] == [] and threshold["workout_check"] == []
    assert threshold["b_source"] == "population"
