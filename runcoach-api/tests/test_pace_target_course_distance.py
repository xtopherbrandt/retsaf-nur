"""``metrics.pace_target`` with two distances: the official distance ``D`` and the line distance
``D_eq`` (F042 feature AC4 and AC5; reference sections 3 and 4).

The fitted line, its interval, ``halfwidth`` and the leave-one-out are read at ``x0 = ln(D_eq)``; the
closest-race route takes the race closest to ``ln(D)`` (the goal distance) and scales it by 1.06 to
``D_eq``, so a course of ``r >= 1`` never serves a faster time; the pace is the time over ``D / 1000``. ``outside_calibrated_range`` reads ``D``, ``beyond_longest_race`` reads
``D_eq``. Without a course (``line_distance_m`` omitted or equal to ``D``) every figure is
byte-identical to F032's.

The C1 figures are typed in from the F042 reference section 6, which printed them from
``captures/discuss-E005-2026-11-27/f042_oracle.py`` in the Shipyard data dir (a script that imports
nothing from ``runcoach_api``; it restates E2's fit in raw sums and grades the "one hill" course on
its own). Races are F032 reference section 8's E2: (5000 m, 1200 s), (10000 m, 2502 s), (21097.5 m,
5530 s), (42195 m, 11610 s), all at weight 1. Perturbations that go red here: reading the line at
``D`` and multiplying the time by ``r`` (5553.356 s against 5554.031 s), the pace over ``D_eq``,
the closest race scaled to ``D``, the leave-one-out at ``D``, ``outside_calibrated_range`` on
``D_eq`` and ``beyond_longest_race`` on ``D``.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest
from runcoach_api.metrics import pace_target, riegel_b
from runcoach_api.metrics.pace_target import Projection, Race, project

TIME = 1e-3
FRACTION = 1e-6

HALF = 21097.5
MARATHON = 42195.0

E1 = [(5000.0, 1200.0, 1.0), (10000.0, 2526.937004, 1.0), (HALF, 5465.036808, 1.0)]
E2 = [(5000.0, 1200.0, 1.0), (10000.0, 2502.0, 1.0), (HALF, 5530.0, 1.0), (MARATHON, 11610.0, 1.0)]
E3 = [(5000.0, 1200.0, 1.0), (10000.0, 2502.0, 1.0), (HALF, 5530.0, 1.0), (MARATHON, 11610.0, 0.5)]
ONE_RACE = [(21580.0, 5928.0, 1.0)]

# F042 reference section 6, C1: the "one hill" course over a half, r 1.001903 (printed to 1e-6 m).
C1_D_EQ = 21137.655143
C1_TIME = 5554.031214
C1_LOW = 5523.954794
C1_HIGH = 5584.271391
C1_HALFWIDTH = 0.005445
C1_PACE = 263.255420
E2_FLAT_HALF = 5542.806803

FIRST_START = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)


def _races(triples) -> list[Race]:
    return [
        Race(
            session_id=f"s{index}",
            start_time=FIRST_START + timedelta(days=index),
            d_eq_m=d_eq,
            time_s=time_s,
            weight=weight,
        )
        for index, (d_eq, time_s, weight) in enumerate(triples)
    ]


def _estimate(unavailable: str | None = None) -> riegel_b.RiegelEstimate:
    return riegel_b.RiegelEstimate(
        as_of=FIRST_START,
        efforts=(),
        excluded=(),
        value=None if unavailable else 1.06,
        interval_low=None,
        interval_high=None,
        error=None,
        t_multiplier=None,
        confidence=None if unavailable else "low",
        provisional=False,
        population_default=False,
        below_one=False,
        unavailable=unavailable,
    )


def _course(
    triples, distance_m: float, line_distance_m: float, target_time_s: float | None = None
) -> Projection:
    return project(_races(triples), _estimate(), distance_m, target_time_s, line_distance_m=line_distance_m)


def test_c1_time_interval_and_pace() -> None:
    served = _course(E2, HALF, C1_D_EQ)
    assert served.unavailable is None
    assert served.route == pace_target.FITTED_LINE
    assert served.distance_m == HALF
    assert served.line_distance_m == C1_D_EQ
    assert served.time_s == pytest.approx(C1_TIME, abs=TIME)
    assert served.interval_low == pytest.approx(C1_LOW, abs=TIME)
    assert served.interval_high == pytest.approx(C1_HIGH, abs=TIME)
    assert served.halfwidth == pytest.approx(C1_HALFWIDTH, abs=FRACTION)
    assert served.pace_s_per_km == pytest.approx(C1_PACE, abs=FRACTION)
    # The hills add section 6's 11.224411 s over the flat half.
    flat = project(_races(E2), _estimate(), HALF)
    assert served.time_s - flat.time_s == pytest.approx(11.224411, abs=TIME)


def test_line_read_at_d_eq_not_flat_times_ratio() -> None:
    served = _course(E2, HALF, C1_D_EQ)
    flat = project(_races(E2), _estimate(), HALF)
    assert flat.time_s == pytest.approx(E2_FLAT_HALF, abs=TIME)
    scaled = flat.time_s * C1_D_EQ / HALF
    assert scaled == pytest.approx(5553.356, abs=TIME)
    assert abs(served.time_s - scaled) > 0.5
    # The line itself, read at D_eq: the same time, interval and halfwidth as a flat goal of D_eq.
    at_d_eq = project(_races(E2), _estimate(), C1_D_EQ)
    assert served.time_s == at_d_eq.time_s
    assert (served.interval_low, served.interval_high) == (at_d_eq.interval_low, at_d_eq.interval_high)
    assert served.halfwidth == at_d_eq.halfwidth
    assert served.t_multiplier == at_d_eq.t_multiplier


def test_pace_over_official_distance() -> None:
    served = _course(E2, HALF, C1_D_EQ)
    km = HALF / 1000
    assert served.pace_s_per_km == served.time_s / km
    assert served.pace_low == served.interval_low / km
    assert served.pace_high == served.interval_high / km
    assert abs(served.pace_s_per_km - served.time_s / (C1_D_EQ / 1000)) > 0.4
    # The goal-time gap compares the target with the course time.
    target = 5580.0
    gap = pace_target.goal_time_gap(served, target)
    assert gap is not None and gap.gap_s == target - served.time_s


def test_closest_race_scales_to_d_eq() -> None:
    # One race: no fit, the closest race scaled by 1.06 to the line distance.
    served = _course(ONE_RACE, HALF, C1_D_EQ)
    assert served.route == pace_target.CLOSEST_RACE
    assert served.time_s == pytest.approx(5928.0 * (C1_D_EQ / 21580.0) ** 1.06, rel=1e-12)
    assert served.pace_s_per_km == served.time_s / (HALF / 1000)
    flat = project(_races(ONE_RACE), _estimate(), HALF)
    assert abs(served.time_s - flat.time_s) > 5.0
    # Two races (no fit): the race closest to ln(D), not to ln(D_eq), is taken, then scaled to D_eq.
    pair = [(21000.0, 5500.0, 1.0), (21200.0, 5600.0, 1.0)]
    line = HALF * 1.01  # 21308.475, nearer 21200 in logs; D itself is nearer 21000
    assert abs(math.log(HALF / 21000.0)) < abs(math.log(HALF / 21200.0))
    assert abs(math.log(line / 21200.0)) < abs(math.log(line / 21000.0))
    at_flat = project(_races(pair), _estimate(), HALF)
    on_course = _course(pair, HALF, line)
    assert at_flat.route == on_course.route == pace_target.CLOSEST_RACE
    assert at_flat.closest is not None and at_flat.closest.d_eq_m == 21000.0
    assert on_course.closest is not None and on_course.closest.d_eq_m == 21000.0
    assert on_course.time_s == pytest.approx(5500.0 * (line / 21000.0) ** 1.06, rel=1e-12)
    assert on_course.time_s > at_flat.time_s


# The athlete's ruling (2026-11-30, at review): two races either side of a half in logs, the 15 km
# nearer ln(D) and the 30 km nearer ln(D_eq) once r reaches 1.01.
CLOSEST_PAIR = [(15000.0, 3600.0, 1.0), (30000.0, 6900.0, 1.0)]


def test_closest_race_is_chosen_by_goal_distance() -> None:
    """The closest race is chosen by the goal distance ``D`` and scaled by 1.06 to ``D_eq = r D``:
    the same race at every ``r``, the time rising with ``r`` and the hills never taking time off.
    Chosen by ``ln(D_eq)``, r 1.01 would switch to the 30 km race and serve 4801.4 s against the flat
    5168.1 s. The expected times are ``T_race * (r D / d_race) ** 1.06`` written out here."""
    d_race, t_race = 15000.0, 3600.0
    flat = project(_races(CLOSEST_PAIR), _estimate(), HALF)
    assert flat.route == pace_target.CLOSEST_RACE
    assert flat.time_s == pytest.approx(5168.1, abs=0.05)
    times = []
    for r in (1.00, 1.01, 1.02, 1.03):
        served = _course(CLOSEST_PAIR, HALF, r * HALF)
        expected = t_race * (r * HALF / d_race) ** 1.06
        print(f"  r {r}: race {served.closest.d_eq_m if served.closest else None}, {served.time_s!r}")
        assert served.route == pace_target.CLOSEST_RACE, r
        assert served.closest is not None and served.closest.d_eq_m == d_race, r
        assert served.time_s == pytest.approx(expected, rel=1e-12), r
        assert served.pace_s_per_km == served.time_s / (HALF / 1000), r
        hills_add_s = served.time_s - flat.time_s
        assert hills_add_s >= 0, r
        times.append(served.time_s)
    assert times == sorted(times) and len(set(times)) == len(times)
    # Leave-one-out: with a 5 km race the three clear the bar, and without it the other two fall to
    # the closest race, chosen by D too (the 15 km, not the 30 km nearer ln(D_eq)).
    trio = [(5000.0, 1150.0, 1.0), *CLOSEST_PAIR]
    line = 1.01 * HALF
    served = _course(trio, HALF, line)
    assert served.route == pace_target.FITTED_LINE and served.leave_one_out is not None
    without_5k = served.leave_one_out[0]
    assert without_5k.route == pace_target.CLOSEST_RACE
    assert without_5k.time_s == pytest.approx(t_race * (line / d_race) ** 1.06, rel=1e-12)


def test_leave_one_out_at_d_eq() -> None:
    races = _races(E2)
    served = _course(E2, HALF, C1_D_EQ)
    assert served.leave_one_out is not None and len(served.leave_one_out) == len(races)
    for index, row in enumerate(served.leave_one_out):
        others = races[:index] + races[index + 1 :]
        without = project(others, _estimate(), C1_D_EQ)
        assert row.time_s == without.time_s
        assert row.shift == without.time_s / served.time_s - 1
        at_flat = project(others, _estimate(), HALF)
        assert row.time_s != at_flat.time_s
    assert served.largest == pace_target._largest(served.leave_one_out)


def test_calibrated_range_reads_official_distance() -> None:
    races = _races(E2)
    # A hilly marathon is still a marathon: D_eq over 42195 m raises nothing.
    marathon = _course(E2, MARATHON, MARATHON * 1.01)
    assert marathon.line_distance_m == MARATHON * 1.01
    confidence = pace_target.label(marathon, races, below_one=False)
    assert confidence is not None
    assert pace_target.OUTSIDE_CALIBRATED_RANGE not in confidence.reasons
    assert confidence.label != pace_target.LOW
    # The reverse: D under 5000 m with D_eq inside the range raises it.
    short = _course(E2, 4990.0, 5050.0)
    confidence = pace_target.label(short, races, below_one=False)
    assert confidence is not None
    assert pace_target.OUTSIDE_CALIBRATED_RANGE in confidence.reasons
    assert confidence.label == pace_target.LOW


def test_beyond_longest_reads_line_distance() -> None:
    triples = E2[:3]  # longest D_eq 21097.5 m, so the limit is 31646.25 m, inside the calibrated range
    races = _races(triples)
    limit = 1.5 * HALF
    over = _course(triples, 31500.0, 31500.0 * 1.01)
    assert over.distance_m < limit < over.line_distance_m
    confidence = pace_target.label(over, races, below_one=False)
    assert confidence is not None
    assert confidence.reasons == (pace_target.BEYOND_LONGEST_RACE,)
    assert confidence.label == pace_target.LOW
    under = _course(triples, 31800.0, 31800.0 * 0.99)
    assert under.line_distance_m < limit < under.distance_m
    confidence = pace_target.label(under, races, below_one=False)
    assert confidence is not None
    assert pace_target.BEYOND_LONGEST_RACE not in confidence.reasons
    assert confidence.reasons == ()
    assert confidence.label != pace_target.LOW


@pytest.mark.parametrize("name", ["E1", "E2", "E3", "ONE_RACE"])
@pytest.mark.parametrize("distance_m", [3000.0, 5000.0, HALF, MARATHON, 60000.0])
def test_equal_distances_are_byte_identical(name: str, distance_m: float) -> None:
    triples = {"E1": E1, "E2": E2, "E3": E3, "ONE_RACE": ONE_RACE}[name]
    races = _races(triples)
    flat = project(races, _estimate(), distance_m, 5500.0)
    equal = project(races, _estimate(), distance_m, 5500.0, line_distance_m=distance_m)
    assert flat.line_distance_m is None
    assert equal == flat
    assert repr(equal) == repr(flat)
    assert pace_target.label(equal, races, below_one=False) == pace_target.label(flat, races, below_one=False)


@pytest.mark.parametrize("bad", [0.0, -1.0, -0.0, math.inf, -math.inf, math.nan, True])
def test_line_distance_must_be_positive_finite(bad: float) -> None:
    served = _course(E2, HALF, bad)
    assert served.unavailable == pace_target.PROJECTION_NOT_FINITE
    assert pace_target.label(served, _races(E2), below_one=False) is None


def test_assumptions_with_course_lead_with_hills_by_grade_only() -> None:
    flat = pace_target.assumptions()
    assert pace_target.assumptions(course=False) == flat == pace_target.ASSUMPTIONS
    assert flat[0] == "flat_course"
    course = pace_target.assumptions(course=True)
    assert isinstance(course, tuple)
    assert course == (
        "hills_by_grade_only",
        "still_air",
        "cool_conditions",
        "no_economy_adjustment",
        "no_durability_adjustment",
        "projected_for_today_not_race_day",
        "watch_timer_time",
    )
    assert course[1:] == flat[1:]
    assert "flat_course" not in course
