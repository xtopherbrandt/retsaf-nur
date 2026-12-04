"""The workout check list beside the threshold estimate (F043 AC8, reference section 4).

``ThresholdPace.workout_check`` lists the qualified workouts starting in ``(as_of - 42 d, as_of]``,
newest first, each with its counted time, GAP pace, the distinct speed targets of its counted reps'
steps as paces, whether the replay confirmed it, and ``vs_threshold`` (``gap_pace / value - 1``
against the served value, null when the estimate is unavailable or not finite).

The estimator is driven with hand-built rows, as ``test_threshold_pace_conversion.py`` drives it;
the reader half (``db.read_threshold_effort_rows`` putting the counted reps' step targets on the
workout row) is driven on a seeded store under the autouse isolated data dir.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest
from runcoach_api import db as db_module
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.metrics import threshold_pace as tp
from runcoach_api.models import Context, Record, Session, SessionLap, SessionWorkoutStep

AS_OF = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
B = 1.0391
GOAL_PACE_TARGET = {"target_type": "speed", "target_low": 3.6301, "target_high": 3.7914}


def _race(session_id: str, start: datetime, pace: float, duration: float = 3600.0) -> dict:
    """A tagged race; at 3600 s it enters at its own pace for any b."""
    return {
        "session_id": session_id,
        "start_time": start,
        "sport": "running",
        "kind": "race",
        "timer_time_s": duration,
        "duration_s": duration,
        "quality_flags": [],
        "gap_avg_pace_s_per_km": pace,
        "gap_coverage": 1.0,
        "gps_degraded_fraction": 0.0,
    }


def _workout(
    session_id: str,
    start: datetime,
    pace: float,
    *,
    active_s: float = 1200.0,
    step_targets: list[dict] | None = None,
    name: str | None = "Goal Pace Run",
) -> dict:
    """A threshold workout row as the reader builds one that passes orders 1 to 11."""
    return {
        "session_id": session_id,
        "start_time": start,
        "sport": "running",
        "kind": "threshold_workout",
        "admitted_by": ["name"],
        "workout_name": name,
        "laps_read_at": "2026-12-01T00:00:00+00:00",
        "lap_reason": None,
        "block_reason": None,
        "active_time_s": active_s,
        "active_blocks": 1,
        "quality_flags": [],
        "gap_avg_pace_s_per_km": pace,
        "gap_coverage": 1.0,
        "gps_degraded_fraction": 0.0,
        "step_targets": [GOAL_PACE_TARGET] if step_targets is None else step_targets,
    }


def _days_before(days: float) -> datetime:
    return AS_OF - timedelta(days=days)


# ---------------------------------------------------------------------------
# The list and its window
# ---------------------------------------------------------------------------


def test_lists_workouts_of_the_last_42_days_newest_first() -> None:
    """Qualified workouts inside the window are listed newest first; one 50 days back is replayed
    (it is a confirmation) but not listed; a race is never listed."""
    rows = [
        _race("race", _days_before(60), 260.0),
        _workout("old", _days_before(50), 262.0),
        _workout("mid", _days_before(20), 263.0, name="Progression Run"),
        _workout("new", _days_before(3), 264.0),
        _workout("newer", _days_before(1), 265.0),
    ]
    result = tp.estimate(rows, AS_OF, B)
    print([(c.session_id, c.start_time.isoformat()) for c in result.workout_check])
    assert [c.session_id for c in result.workout_check] == ["newer", "new", "mid"]
    assert [c.session_id for c in result.confirmations] == ["old", "mid", "new", "newer"]
    mid = result.workout_check[2]
    assert mid.workout_name == "Progression Run"
    assert mid.start_time == _days_before(20)
    assert mid.gap_pace_s_per_km == 263.0


def test_window_is_open_at_42_days_and_closed_at_as_of() -> None:
    """A workout exactly 42 days before ``as_of`` is out; one a second later is in; one at
    ``as_of`` is in; one after ``as_of`` is not read at all."""
    rows = [
        _race("race", _days_before(100), 260.0),
        _workout("edge", _days_before(42), 262.0),
        _workout("inside", _days_before(42) + timedelta(seconds=1), 262.0),
        _workout("at", AS_OF, 262.0),
        _workout("after", AS_OF + timedelta(seconds=1), 262.0),
    ]
    result = tp.estimate(rows, AS_OF, B)
    assert [c.session_id for c in result.workout_check] == ["at", "inside"]
    assert [c.session_id for c in result.confirmations] == ["edge", "inside", "at"]


# ---------------------------------------------------------------------------
# Targets
# ---------------------------------------------------------------------------


def test_targets_are_the_counted_reps_speed_targets_as_pace() -> None:
    """A Goal Pace step stored as (3.6301, 3.7914) m/s serves low 263.75 (the fast end, 1000 /
    high) and high 275.48 s/km, i.e. 4:23.8-4:35.5; two steps on one target serve it once, and a
    second target is ordered fast to slow."""
    fast = {"target_type": "speed", "target_low": 3.9, "target_high": 4.1}
    rows = [
        _race("race", _days_before(30), 260.0),
        _workout("w", _days_before(2), 266.0, step_targets=[GOAL_PACE_TARGET, GOAL_PACE_TARGET, fast]),
    ]
    [check] = tp.estimate(rows, AS_OF, B).workout_check
    print(check.targets)
    assert len(check.targets) == 2
    first, second = check.targets
    assert first.low_s_per_km == pytest.approx(1000 / 4.1) and first.high_s_per_km == pytest.approx(
        1000 / 3.9
    )
    assert second.low_s_per_km == pytest.approx(263.75, abs=0.01)
    assert second.high_s_per_km == pytest.approx(275.48, abs=0.01)
    assert second.low_s_per_km == 1000 / 3.7914 and second.high_s_per_km == 1000 / 3.6301


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ({"target_type": "heart_rate", "target_low": 150.0, "target_high": 160.0}, ()),
        ({"target_type": None, "target_low": 2901, "target_high": 3253}, ()),
        ({"target_type": "open", "target_low": None, "target_high": None}, ()),
        ({"target_type": "speed", "target_low": None, "target_high": 3.7914}, ()),
        ({"target_type": "speed", "target_low": 3.6301, "target_high": None}, ()),
        ({"target_type": "speed", "target_low": 0.0, "target_high": 3.7914}, ()),
        ({"target_type": "speed", "target_low": -1.0, "target_high": 3.7914}, ()),
        ({"target_type": "speed", "target_low": math.nan, "target_high": 3.7914}, ()),
        ({"target_type": "speed", "target_low": 3.6301, "target_high": math.inf}, ()),
        ({"target_type": "speed", "target_low": True, "target_high": 3.7914}, ()),
        ({"target_type": "speed", "target_low": "3.6", "target_high": 3.7914}, ()),
        (
            {"target_type": "speed", "target_low": 3.7914, "target_high": 3.6301},
            ((1000 / 3.7914, 1000 / 3.6301),),
        ),
    ],
    ids=[
        "heart_rate",
        "type_none_raw",
        "open",
        "low_none",
        "high_none",
        "low_zero",
        "low_negative",
        "low_nan",
        "high_inf",
        "low_bool",
        "low_string",
        "reversed_ordered",
    ],
)
def test_a_non_speed_or_bad_target_gives_none(step: dict, expected: tuple) -> None:
    """A step whose target is not a speed, or whose low or high is missing, non-finite or not
    above zero, contributes no target; a reversed pair is ordered (min/max)."""
    rows = [
        _race("race", _days_before(30), 260.0),
        _workout("w", _days_before(2), 266.0, step_targets=[step]),
    ]
    [check] = tp.estimate(rows, AS_OF, B).workout_check
    assert [(t.low_s_per_km, t.high_s_per_km) for t in check.targets] == list(expected)
    assert tp.workout_targets([step]) == check.targets
    assert tp.workout_targets(None) == ()


def test_a_non_positive_high_end_gives_no_target() -> None:
    """Reference section 4: a step whose target is not above zero contributes none, at either end.
    The parametrized test above drives only the low end at 0 and -1; with the high end at 0 a screen
    on the low end alone divides by zero, and at -1 it serves a target whose slow end is -1000 s/km."""
    for high in (0.0, -1.0, -3.7914):
        step = {"target_type": "speed", "target_low": 3.6301, "target_high": high}
        assert tp.workout_targets([step]) == (), high
        rows = [_race("race", _days_before(30), 260.0), _workout("w", _days_before(2), 262.0, step_targets=[step])]
        [check] = tp.estimate(rows, AS_OF, B).workout_check
        print("high end", high, "->", check.targets)
        assert check.targets == ()


def test_a_subnormal_speed_target_gives_no_target() -> None:
    """A speed target whose ends are finite and above zero but subnormal converts to an infinite pace
    (1000 / 5e-324 is inf in float division): reference section 4 says a target with no usable pace
    gives none, and JSON cannot carry inf."""
    step = {"target_type": "speed", "target_low": 5e-324, "target_high": 3.7914}
    assert tp.workout_targets([step]) == ()
    rows = [_race("race", _days_before(30), 260.0), _workout("w", _days_before(2), 262.0, step_targets=[step])]
    [check] = tp.estimate(rows, AS_OF, B).workout_check
    print("subnormal target:", check.targets)
    assert check.targets == ()


# ---------------------------------------------------------------------------
# vs_threshold
# ---------------------------------------------------------------------------


def test_vs_threshold_is_against_the_served_value() -> None:
    """Unrounded store figures: a workout at 266.8372 against a value of 259.1734 reads 0.02957
    (the rounded 4:26.8 against 4:19.17 would give 2.944 %), the value as served, not a race's
    pace or the threshold before the workout."""
    rows = [_race("race", _days_before(10), 259.1734), _workout("w", _days_before(2), 266.8372)]
    result = tp.estimate(rows, AS_OF, B)
    [check] = result.workout_check
    print(result.value, check.vs_threshold)
    assert result.value == pytest.approx(259.1734, abs=1e-9)
    assert check.vs_threshold == 266.8372 / result.value - 1
    assert check.vs_threshold == pytest.approx(0.02957, abs=5e-5)
    assert abs(check.vs_threshold - (266.8 / 259.17 - 1)) > 1e-4


def test_vs_threshold_is_null_when_unavailable() -> None:
    """Before any race the estimate is unavailable and the workouts are listed with
    ``vs_threshold`` null; an estimate whose interval is not finite (served
    ``estimate_not_finite``) gives null too."""
    only_workouts = tp.estimate([_workout("w", _days_before(2), 266.0)], AS_OF, B)
    assert only_workouts.unavailable == "no_qualifying_effort"
    [check] = only_workouts.workout_check
    assert check.vs_threshold is None and check.confirmed is False

    absurd = tp.estimate(
        [_race("race", _days_before(10), 1.75e308), _workout("w", _days_before(2), 266.0)], AS_OF, B
    )
    numbers = (absurd.value, absurd.interval_low, absurd.interval_high, absurd.error)
    print(numbers)
    assert absurd.unavailable is None and not all(math.isfinite(n) for n in numbers)
    [check] = absurd.workout_check
    assert check.vs_threshold is None


def test_vs_threshold_reads_the_served_value_not_the_threshold_before_the_workout() -> None:
    """A 60-minute race at 250 (it enters at 250 for any b), a workout at 255 two days later, then a
    second 60-minute race at 240 a day after it: the served value moves below 250, and reference
    section 4's ``vs_threshold`` is ``GAP / value - 1`` against that served value, not the workout's
    ``off_by`` against the threshold before it (255 / 250 - 1 = 0.02)."""
    rows = [
        _race("r1", _days_before(3), 250.0),
        _workout("w", _days_before(1), 255.0),
        _race("r2", _days_before(0), 240.0),
    ]
    result = tp.estimate(rows, AS_OF, B)
    [check] = result.workout_check
    print("vs_threshold after a later race:", result.value, check.vs_threshold, result.confirmations[0].off_by)
    assert result.value < 249.0
    assert abs(result.confirmations[0].off_by - 0.02) <= 1e-12
    assert abs(check.vs_threshold - (255.0 / result.value - 1)) <= 1e-12
    assert check.vs_threshold > 0.025


def test_vs_threshold_that_overflows_is_null() -> None:
    """A race at GAP 1e-300 s/km (absurd, but finite with a finite speed, so it qualifies) gives a
    finite value of 1e-300; a workout at 1e10 s/km is then 1e310 times slower, an infinite ratio:
    served null, never inf (reference section 4: null when not finite)."""
    rows = [_race("race", _days_before(3), 1e-300), _workout("w", _days_before(1), 1e10)]
    result = tp.estimate(rows, AS_OF, B)
    print("overflowing ratio:", result.value, [c.vs_threshold for c in result.workout_check])
    assert result.unavailable is None and math.isfinite(result.value)
    [check] = result.workout_check
    assert check.vs_threshold is None


def test_counted_s_and_confirmed_match_the_replay() -> None:
    """``counted_s`` is the counted time ``A``; ``confirmed`` is the replay's: one within 3 %
    confirms, one 4 % off does not."""
    rows = [
        _race("race", _days_before(30), 260.0),
        _workout("near", _days_before(10), 265.0, active_s=1500.0),
        _workout("far", _days_before(5), 270.4, active_s=900.0),
    ]
    result = tp.estimate(rows, AS_OF, B)
    by_id = {c.session_id: c for c in result.confirmations}
    assert by_id["near"].confirmed is True and by_id["far"].confirmed is False
    assert [(c.session_id, c.counted_s, c.confirmed) for c in result.workout_check] == [
        ("far", 900.0, False),
        ("near", 1500.0, True),
    ]
    for check in result.workout_check:
        assert check.confirmed is by_id[check.session_id].confirmed


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------

_PLAN = [
    # (intensity, seconds, pace s/km, wkt_step_index)
    ("warmup", 300.0, 360.0, 0),
    ("active", 1200.0, 266.0, 1),
    ("recovery", 120.0, 390.0, 2),
    ("active", 200.0, 240.0, 3),  # a short rep: not sustained, so not counted
    ("cooldown", 300.0, 390.0, 4),
]
_STEPS = [
    {"step_index": 0, "intensity": "warmup", "duration_type": "time", "target_type": "open"},
    {"step_index": 1, "intensity": "active", "duration_type": "time", **GOAL_PACE_TARGET},
    {"step_index": 2, "intensity": "recovery", "duration_type": "time", "target_type": "open"},
    {
        "step_index": 3,
        "intensity": "active",
        "duration_type": "time",
        "target_type": "speed",
        "target_low": 4.0,
        "target_high": 4.3,
    },
    {"step_index": 4, "intensity": "cooldown", "duration_type": "time", "target_type": "open"},
]


_SLOW_TARGET = {"target_type": "speed", "target_low": 3.2, "target_high": 3.4}
_PLAN_SLOW_REP = [
    # (intensity, seconds, pace s/km, wkt_step_index)
    ("warmup", 300.0, 360.0, 0),
    ("active", 1200.0, 266.0, 1),
    ("recovery", 120.0, 390.0, 2),
    ("active", 300.0, 300.0, 3),  # sustained (>= 290 s) but > 10 % off 266: not counted
    ("cooldown", 300.0, 390.0, 4),
]
_STEPS_SLOW_REP = [
    {"step_index": 0, "intensity": "warmup", "duration_type": "time", "target_type": "open"},
    {"step_index": 1, "intensity": "active", "duration_type": "time", **GOAL_PACE_TARGET},
    {"step_index": 2, "intensity": "recovery", "duration_type": "time", "target_type": "open"},
    {"step_index": 3, "intensity": "active", "duration_type": "time", **_SLOW_TARGET},
    {"step_index": 4, "intensity": "cooldown", "duration_type": "time", "target_type": "open"},
]


def _seed_workout(
    start: datetime, plan: list[tuple] | None = None, step_rows: list[dict] | None = None
) -> str:
    plan = _PLAN if plan is None else plan
    step_rows = _STEPS if step_rows is None else step_rows
    speeds: list[float] = []
    for _intensity, seconds, pace, _step in plan:
        speeds.extend([1000.0 / pace] * int(seconds))
    records = [Record(t=0.0, distance=0.0, speed=speeds[0], altitude=100.0, heart_rate=150.0)]
    distance = 0.0
    for t, speed in enumerate(speeds, start=1):
        distance += speed
        records.append(Record(t=float(t), distance=distance, speed=speed, altitude=100.0, heart_rate=150.0))
    laps, t = [], 0.0
    for index, (intensity, seconds, _pace, step) in enumerate(plan):
        laps.append(
            SessionLap(
                lap_index=index,
                start_t=t,
                end_t=t + seconds,
                timer_s=seconds,
                elapsed_s=seconds,
                distance_m=None,
                intensity=intensity,
                wkt_step_index=step,
                lap_trigger="time",
            )
        )
        t += seconds
    total = sum(seconds for _i, seconds, _p, _s in plan)
    start_time = start.isoformat()
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        sport="running",
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        activity_tag="threshold_workout",
        timer_time_s=total,
        quality_flags=[],
        summary={"duration_s": total},
        context=Context(),
    )
    steps = [SessionWorkoutStep(workout_name="Goal Pace Run", **step) for step in step_rows]
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
        db_module.persist(conn, session, records, [], {}, laps=(laps, steps))
    finally:
        conn.close()
    return session.session_id


def test_reader_serves_step_targets_on_the_workout_row() -> None:
    """The reader selects each step's target and puts the counted reps' step targets on the
    workout row: the 1200 s Goal Pace rep's, not the short rep's; ``read_workout_laps`` serves
    ``target_low`` and ``target_high`` beside ``target_type``."""
    session_id = _seed_workout(_days_before(2))
    conn = db_module.get_connection()
    try:
        _laps, steps = db_module.read_workout_laps(conn, session_id)
        rows, unreadable = db_module.read_threshold_effort_rows(conn, [])
    finally:
        conn.close()
    assert [(s["target_type"], s["target_low"], s["target_high"]) for s in steps][1] == (
        "speed",
        3.6301,
        3.7914,
    )
    assert unreadable == []
    [row] = rows
    print(row["step_targets"])
    assert row["block_reason"] is None and row["active_time_s"] == 1200.0
    assert row["step_targets"] == [GOAL_PACE_TARGET]
    [check] = tp.estimate(rows, AS_OF, B).workout_check
    assert [(t.low_s_per_km, t.high_s_per_km) for t in check.targets] == [(1000 / 3.7914, 1000 / 3.6301)]
    assert check.counted_s == 1200.0


def test_a_sustained_but_uncounted_reps_target_is_not_listed() -> None:
    """A 300 s rep at 300 s/km is sustained (at least 290 s) but more than 10 % slower than the
    1200 s rep at 266 s/km, so it is not counted: its own speed target is on neither the workout
    row's ``step_targets`` nor the check's ``targets``, while the counted rep's target is on both."""
    session_id = _seed_workout(_days_before(2), _PLAN_SLOW_REP, _STEPS_SLOW_REP)
    conn = db_module.get_connection()
    try:
        _laps, steps = db_module.read_workout_laps(conn, session_id)
        rows, unreadable = db_module.read_threshold_effort_rows(conn, [])
    finally:
        conn.close()
    assert [(s["target_type"], s["target_low"], s["target_high"]) for s in steps][3] == ("speed", 3.2, 3.4)
    assert unreadable == []
    [row] = rows
    print(row["step_targets"])
    assert row["block_reason"] is None and row["active_time_s"] == 1200.0
    assert _SLOW_TARGET not in row["step_targets"]
    assert row["step_targets"] == [GOAL_PACE_TARGET]
    [check] = tp.estimate(rows, AS_OF, B).workout_check
    served = [(t.low_s_per_km, t.high_s_per_km) for t in check.targets]
    print(served)
    assert (1000 / 3.4, 1000 / 3.2) not in served
    assert served == [(1000 / 3.7914, 1000 / 3.6301)]
    assert check.counted_s == 1200.0
