"""Threshold pace from races converted to a 60-minute pace, workouts confirming it (F043 AC1 to AC5,
AC7a; reference sections 1 to 3 and 6), driven pure.

Each test compares ``metrics.threshold_pace.estimate`` with two things it did not write: the literal
oracles of F043's acceptance criteria (the reference's section 6 table, to 0.001), and
``tests/support/threshold_oracle.py``'s ``replay_converted``, written from the reference in
information form and importing nothing from ``runcoach_api``. Converted paces are never compared
with ``==`` or float hex: Windows and Linux ``pow`` can differ by an ulp.

Worked rows (b = 1.0391): a 1200 s race at GAP 240 enters at 250.129; 42 days later a 5400 s race
at 260 (256.063) gives gain 0.8, 254.865, error 2.236 %, ``high``; 7 days later a workout at 260.0
(2.015 % off) confirms: value 254.865, P = 0.98113 R (2.476 %), served ``medium`` under the cap;
14 days later a 1200 s race at 255 (265.762) enters with gain 0.66456 (0.69697 without the workout).
"""

from __future__ import annotations

import importlib.util
import math
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ORACLE_PATH = Path(__file__).parent / "support" / "threshold_oracle.py"
_SPEC = importlib.util.spec_from_file_location("threshold_oracle", ORACLE_PATH)
threshold_oracle = importlib.util.module_from_spec(_SPEC)
sys.modules["threshold_oracle"] = threshold_oracle
_SPEC.loader.exec_module(threshold_oracle)  # type: ignore[union-attr]

from runcoach_api.metrics import riegel_b, threshold_pace
from runcoach_api.metrics.threshold_pace import estimate

B = 1.0391
TOL = 0.001  # s/km, and percentage points for the error, and the gain
BASE = datetime(2026, 6, 1, 7, 0, tzinfo=UTC)


def _at(day: float) -> datetime:
    return BASE + timedelta(days=day)


def _race(session_id: str, day: float, pace: object, duration: object = 3600, **over: object) -> dict:
    row = {
        "session_id": session_id,
        "start_time": _at(day).isoformat(),
        "sport": "running",
        "kind": "race",
        "timer_time_s": duration,
        "duration_s": duration,
        "quality_flags": [],
        "gap_avg_pace_s_per_km": pace,
        "gap_coverage": 1.0,
        "gps_degraded_fraction": 0.0,
    }
    row.update(over)
    return row


def _workout(session_id: str, day: float, pace: object, active_s: object = 1800.0, **over: object) -> dict:
    """A qualified threshold workout's row as the reader hands it over (laps read, no lap or block
    reason, counted time ``active_s``, GAP pace over the counted windows)."""
    row = {
        "session_id": session_id,
        "start_time": _at(day).isoformat(),
        "sport": "running",
        "kind": "threshold_workout",
        "laps_read_at": "2026-10-16T00:00:00+00:00",
        "lap_reason": None,
        "block_reason": None,
        "active_time_s": active_s,
        "active_blocks": 1,
        "quality_flags": [],
        "gap_avg_pace_s_per_km": pace,
        "gap_coverage": 1.0,
        "gps_degraded_fraction": 0.0,
        "workout_name": "Progression Run",
    }
    row.update(over)
    return row


FIVE_K = ("a", 0, 240.0, 1200)
HALF = ("h", 42, 260.0, 5400)


def _two_races() -> list[dict]:
    return [_race(sid, day, pace, duration) for sid, day, pace, duration in (FIVE_K, HALF)]


def _oracle(races: list[tuple], workouts: list[tuple], as_of_day: float, b: float = B):
    return threshold_oracle.replay_converted(
        [(day, pace, duration) for _sid, day, pace, duration in races], workouts, as_of_day, b
    )


def _assert_against_oracle(result, oracle) -> None:
    assert abs(result.value - oracle.pace_s_per_km) <= TOL
    assert abs(result.error * 100 - oracle.error * 100) <= TOL
    assert result.confidence == oracle.label
    assert result.confidence_from_error == oracle.label_from_error
    assert len(result.efforts) == len(oracle.gains)
    for effort, gain in zip(result.efforts, oracle.gains, strict=True):
        assert abs(effort.gain - gain) <= 1e-9
    assert len(result.confirmations) == len(oracle.confirmations)
    for got, (confirmed, off_by, label_before) in zip(result.confirmations, oracle.confirmations, strict=True):
        assert got.confirmed is confirmed
        assert got.label_before == label_before
        if off_by is None:
            assert got.off_by is None
        else:
            assert abs(got.off_by - off_by) <= 1e-9


# --- AC1, AC2: the conversion and the band ------------------------------------------------------


def test_ac1_a_race_enters_at_its_60_minute_pace() -> None:
    result = estimate([_race("a", 0, 240.0, duration=1200)], _at(0), B)
    print("AC1:", result.efforts, result.value)
    [effort] = result.efforts
    assert effort.gap_pace_s_per_km == 240.0
    assert abs(effort.held_pace_s_per_km - 250.129) <= TOL
    assert abs(effort.held_pace_s_per_km - threshold_oracle.held_pace(240.0, 1200.0, B)) <= 1e-9
    assert effort.duration_s == 1200
    assert abs(result.value - 250.129) <= TOL
    assert result.confidence == "high" and result.confidence_capped is False
    # The same race under the population b converts to 255.398 (reference section 6).
    population = estimate([_race("a", 0, 240.0, duration=1200)], _at(0), riegel_b.POPULATION_B)
    assert abs(population.value - 255.398) <= TOL
    # A 60-minute race enters at its own pace for any b.
    for b in (0.97, 1.0391, 1.06, 1.2):
        sixty = estimate([_race("s", 0, 250.0, duration=3600)], _at(0), b)
        assert abs(sixty.efforts[0].held_pace_s_per_km - 250.0) <= 1e-9
        assert abs(sixty.value - 250.0) <= 1e-9


def test_ac2_band_is_1200_to_7200_inclusive() -> None:
    rows = [
        _race("r1199", 0, 260.0, duration=1199),
        _race("r1200", 1, 260.0, duration=1200),
        _race("r7200", 2, 260.0, duration=7200),
        _race("r7201", 3, 260.0, duration=7201),
    ]
    result = estimate(rows, _at(4), B)
    print("AC2:", [(e.session_id, e.held_pace_s_per_km) for e in result.efforts], result.excluded)
    assert [e.session_id for e in result.efforts] == ["r1200", "r7200"]
    assert [(e.session_id, e.reason) for e in result.excluded] == [
        ("r1199", "outside_threshold_band"),
        ("r7201", "outside_threshold_band"),
    ]
    alone = estimate([_race("r7200", 0, 260.0, duration=7200)], _at(0), B)
    assert abs(alone.efforts[0].held_pace_s_per_km - 253.306) <= TOL
    assert abs(alone.value - 253.306) <= TOL
    assert threshold_pace.in_band(7200.0) and not threshold_pace.in_band(7200.001)
    assert threshold_pace.in_band(1200.0) and not threshold_pace.in_band(1199.999)


# --- AC3: two races through the unchanged filter ------------------------------------------------


def test_ac3_two_races_replay_through_the_unchanged_filter() -> None:
    result = estimate(_two_races(), _at(42), B)
    print("AC3:", result.value, result.error, result.confidence, [e.gain for e in result.efforts])
    assert [e.session_id for e in result.efforts] == ["a", "h"]
    assert abs(result.efforts[1].held_pace_s_per_km - 256.063) <= TOL
    assert abs(result.efforts[1].gain - 0.8) <= TOL
    assert abs(result.value - 254.865) <= TOL
    assert abs(result.error * 100 - 2.236) <= TOL
    assert result.confidence == "high"
    assert result.confirmations == ()
    _assert_against_oracle(result, _oracle([FIVE_K, HALF], [], 42))


# --- AC4: a workout within 3 % confirms under the cap -------------------------------------------


def _ac4(pace: float = 260.0) -> list[dict]:
    return [*_two_races(), _workout("w", 49, pace)]


def test_ac4_a_workout_within_3_percent_confirms_under_the_cap() -> None:
    result = estimate(_ac4(), _at(49), B)
    print("AC4:", result.value, result.error, result.confidence, result.confirmations)
    assert abs(result.value - 254.865) <= TOL
    assert abs(result.error * 100 - 2.476) <= TOL
    assert abs(result.variance / threshold_pace.R - 0.98113) <= 1e-5
    assert result.confidence == "medium"
    assert result.confidence_from_error == "high"
    assert result.confidence_capped is True
    [confirmation] = result.confirmations
    assert confirmation.session_id == "w"
    assert confirmation.start_time == _at(49)
    assert confirmation.workout_name == "Progression Run"
    assert confirmation.gap_pace_s_per_km == 260.0
    assert confirmation.confirmed is True
    assert confirmation.label_before == "medium"
    assert abs(confirmation.off_by - 0.02015) <= 1e-5
    # The workout is in neither efforts nor excluded; the value did not move.
    assert [e.session_id for e in result.efforts] == ["a", "h"]
    assert result.excluded == ()
    assert result.x == estimate(_two_races(), _at(49), B).x
    _assert_against_oracle(result, _oracle([FIVE_K, HALF], [(49, 260.0)], 49))


def test_ac4_without_the_cap_the_label_reads_high(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(threshold_pace, "_cap_label", lambda label_from_p, cap: label_from_p)
    result = estimate(_ac4(), _at(49), B)
    print("AC4 without the cap:", result.confidence)
    assert result.confidence == "high"
    assert result.confidence_capped is False


def test_a_confirmations_label_before_is_the_capped_label() -> None:
    """Reference section 3: ``label_before`` is the served, capped label just before a workout.
    After the first confirmation the cap is ``medium``; three hours later P alone still gives
    ``high`` (error 2.488 %, clear of the 2.5 % bar), so a second workout's ``label_before`` reads
    ``medium`` only through the cap."""
    second = 49.125  # three hours after the first workout
    before_second = estimate(_ac4(), _at(second), B)
    print("label_before premise:", before_second.error, before_second.confidence_from_error)
    assert abs(before_second.error * 100 - 2.488) <= TOL
    assert before_second.confidence_from_error == "high"
    assert before_second.confidence == "medium"
    result = estimate([*_ac4(), _workout("w2", second, 261.0)], _at(second), B)
    print("label_before:", result.confirmations)
    first, later = result.confirmations
    assert (first.session_id, first.confirmed, first.label_before) == ("w", True, "medium")
    assert (later.session_id, later.confirmed) == ("w2", True)
    assert abs(later.off_by - 0.02407) <= 1e-5
    assert later.label_before == "medium"
    assert result.confidence == "medium" and result.confidence_from_error == "high"
    _assert_against_oracle(result, _oracle([FIVE_K, HALF], [(49, 260.0), (second, 261.0)], second))


def test_a_confirmation_while_high_keeps_the_cap_high() -> None:
    """A 60-minute race at 250 and, at the same instant, a workout at 250: P just before the workout is
    R (``high``), so the cap the confirmation sets is ``high``, not ``medium``; P after is
    R * 4R / 5R = 0.8 R, so the served label is ``high`` and not capped (reference section 3: the cap
    is the label just before)."""
    result = estimate([_race("r", 0, 250.0), _workout("w", 0, 250.0)], _at(0), B)
    [confirmation] = result.confirmations
    print("cap after a high confirmation:", confirmation, result.confidence, result.variance / threshold_pace.R)
    assert confirmation.confirmed is True and confirmation.label_before == "high"
    assert abs(result.variance / threshold_pace.R - 0.8) <= 1e-12
    assert result.confidence_from_error == "high"
    assert result.confidence == "high"
    assert result.confidence_capped is False


_LABEL_RANK = {"low": 0, "medium": 1, "high": 2}


def _random_history(rng: random.Random) -> tuple[list[dict], float]:
    """A random history of races and qualified workouts and the day to read it on: 1 to 4 races of
    20 minutes to 2 hours, 0 to 8 workouts, gaps of 0 to 120 days (some at one instant), workout paces
    within 3 % of the race paces and beyond, a few before the first race."""
    rows: list[dict] = []
    day = 0.0
    base_pace = rng.uniform(230.0, 290.0)
    for index in range(rng.randint(1, 4)):
        day += rng.choice((0.0, rng.uniform(0.0, 120.0)))
        pace = base_pace * rng.uniform(0.95, 1.05)
        rows.append(_race(f"r{index}", day, pace, duration=rng.choice((1200, 2400, 3600, 5400, 7200))))
    last = day
    for index in range(rng.randint(0, 8)):
        if rng.random() < 0.2:
            when = rows[rng.randrange(len(rows))]["start_time"]
            workout_day = (datetime.fromisoformat(when) - BASE).total_seconds() / 86400
        else:
            workout_day = rng.uniform(-10.0, last + 60.0)
        off = rng.choice((rng.uniform(-0.03, 0.03), rng.uniform(-0.10, 0.10)))
        rows.append(_workout(f"w{index}", workout_day, base_pace * (1 + off)))
    latest = max((datetime.fromisoformat(r["start_time"]) - BASE).total_seconds() / 86400 for r in rows)
    return rows, latest + rng.choice((0.0, rng.uniform(0.0, 150.0)))


def test_the_cap_never_serves_below_the_races_only_label() -> None:
    """Reference section 3: a confirmation only narrows the error and the cap is the label just before
    it, so the served label is never below the label the same races give with the workouts removed.
    Seeded, a few hundred random histories (gaps, paces within and beyond 3 %, same-instant pairs);
    each must confirm at least sometimes for the property to say anything, so the count is asserted."""
    rng = random.Random(20261203)
    confirmed_histories = 0
    capped = 0
    for _ in range(400):
        rows, as_of_day = _random_history(rng)
        with_workouts = estimate(rows, _at(as_of_day), B)
        races_only = estimate([r for r in rows if r["kind"] == "race"], _at(as_of_day), B)
        confirmed_histories += any(c.confirmed for c in with_workouts.confirmations)
        capped += with_workouts.confidence_capped
        assert _LABEL_RANK[with_workouts.confidence] >= _LABEL_RANK[races_only.confidence], (
            rows,
            as_of_day,
            with_workouts.confidence,
            races_only.confidence,
        )
    print("histories with a confirmation:", confirmed_histories, "capped:", capped)
    assert confirmed_histories >= 100
    assert capped >= 5


# --- AC5: no confirmation, and workouts never in the value --------------------------------------


def test_ac5_a_workout_more_than_3_percent_off_changes_nothing() -> None:
    result = estimate(_ac4(262.6), _at(49), B)
    races_only = estimate(_two_races(), _at(49), B)
    print("AC5 off:", result.value, result.error, result.confidence, result.confirmations)
    assert abs(result.value - 254.865) <= TOL
    assert abs(result.error * 100 - 2.850) <= TOL
    assert result.confidence == "medium"
    assert result.confidence_capped is False
    [confirmation] = result.confirmations
    assert confirmation.confirmed is False
    assert abs(confirmation.off_by - 0.03035) <= 1e-5
    assert confirmation.label_before == "medium"
    for attr in ("x", "variance", "value", "error", "confidence", "interval_low", "interval_high"):
        assert getattr(result, attr) == getattr(races_only, attr), attr
    _assert_against_oracle(result, _oracle([FIVE_K, HALF], [(49, 262.6)], 49))


def test_ac5_a_workout_before_any_race_is_unavailable() -> None:
    alone = estimate([_workout("w", 0, 250.0)], _at(0), B)
    print("AC5 no race:", alone)
    assert alone.unavailable == "no_qualifying_effort"
    assert alone.efforts == () and alone.excluded == ()
    for attr in ("value", "interval_low", "interval_high", "error", "confidence", "x", "variance"):
        assert getattr(alone, attr) is None, attr
    [confirmation] = alone.confirmations
    assert (confirmation.confirmed, confirmation.off_by, confirmation.label_before) == (False, None, None)
    # Before the first race of a later store, the same: the race then enters as if alone.
    later = estimate([_workout("w", 0, 240.0), _race("a", 1, 240.0, duration=3600)], _at(1), B)
    assert later.variance == threshold_pace.R and later.confidence == "high"
    assert (later.confirmations[0].confirmed, later.confirmations[0].off_by) == (False, None)
    assert later.confirmations[0].label_before is None


def test_ac5_workouts_never_enter_the_value() -> None:
    """A race plus workouts at very different paces (one far off, one confirming) serves the race's
    60-minute pace; putting workouts back into the value moves it and turns this red."""
    race = _race("a", 0, 240.0, duration=1200)
    p60 = threshold_oracle.held_pace(240.0, 1200.0, B)
    rows = [race, _workout("far", 3, 200.0), _workout("near", 5, p60 * 1.02), _workout("slow", 6, 320.0)]
    result = estimate(rows, _at(7), B)
    print("AC5 never:", result.value, p60, [(c.session_id, c.confirmed) for c in result.confirmations])
    assert result.value == pytest.approx(p60, abs=1e-9)
    assert [e.session_id for e in result.efforts] == ["a"]
    assert [(c.session_id, c.confirmed) for c in result.confirmations] == [
        ("far", False),
        ("near", True),
        ("slow", False),
    ]
    assert result.excluded == ()


# --- AC7a: a confirmation weighs the next race less ---------------------------------------------


def test_ac7a_a_confirmation_weighs_the_next_race_less() -> None:
    next_race = ("n", 63, 255.0, 1200)
    with_workout = estimate([*_ac4(), _race(*next_race[:3], duration=1200)], _at(63), B)
    without = estimate([*_two_races(), _race(*next_race[:3], duration=1200)], _at(63), B)
    print("AC7a:", with_workout.efforts[-1].gain, with_workout.value, without.efforts[-1].gain, without.value)
    assert abs(with_workout.efforts[-1].held_pace_s_per_km - 265.762) <= TOL
    assert abs(with_workout.efforts[-1].gain - 0.66456) <= TOL
    assert abs(with_workout.value - 262.056) <= TOL
    assert abs(with_workout.error * 100 - 2.038) <= TOL
    assert abs(without.efforts[-1].gain - 0.69697) <= TOL
    assert abs(without.value - 262.412) <= TOL
    assert abs(without.error * 100 - 2.087) <= TOL
    # A race lifts the cap: the label is the error's again.
    assert with_workout.confidence == with_workout.confidence_from_error == "high"
    assert with_workout.confidence_capped is False
    _assert_against_oracle(with_workout, _oracle([FIVE_K, HALF, next_race], [(49, 260.0)], 63))
    _assert_against_oracle(without, _oracle([FIVE_K, HALF, next_race], [], 63))


# --- ordering and the b guard -------------------------------------------------------------------


def test_races_go_before_workouts_at_one_instant() -> None:
    """A workout and a race at one instant: the race enters first, so the workout confirms against
    it, whatever their session ids and the order they arrive in."""
    rows = [_workout("a-workout", 0, 250.0), _race("z-race", 0, 250.0, duration=3600)]
    for given in (rows, list(reversed(rows))):
        result = estimate(given, _at(0), B)
        print("one instant:", result.confirmations)
        [confirmation] = result.confirmations
        assert confirmation.confirmed is True
        assert confirmation.label_before == "high"
        assert confirmation.off_by == pytest.approx(0.0, abs=1e-12)
        assert [e.session_id for e in result.efforts] == ["z-race"]
    # Two workouts at one instant replay in session-id order.
    pair = [_race("r", 0, 250.0), _workout("w2", 1, 300.0), _workout("w1", 1, 251.0)]
    assert [c.session_id for c in estimate(pair, _at(1), B).confirmations] == ["w1", "w2"]


def test_b_must_be_finite_and_above_zero() -> None:
    rows = [_race("a", 0, 240.0, duration=1200)]
    for bad in (0, 0.0, -1, -1.0, math.nan, math.inf, -math.inf, True, None, "1.06"):
        with pytest.raises(ValueError, match="b"):
            estimate(rows, _at(0), bad)  # type: ignore[arg-type]
    # The check is the caller's guard: it holds with no row at all.
    with pytest.raises(ValueError, match="b"):
        estimate([], _at(0), 0.0)
    # A tiny b is accepted, not refused: 3 ** (1 - 1 / 0.001) underflows to 0, so the race has no
    # usable 60-minute pace and is excluded, leaving no race.
    tiny = estimate(rows, _at(0), 1e-3)
    print("b 1e-3:", tiny.unavailable, tiny.excluded)
    assert tiny.unavailable == "no_qualifying_effort"
    assert [(e.session_id, e.reason) for e in tiny.excluded] == [("a", "gap_pace_unavailable")]


def test_a_conversion_that_overflows_is_gap_pace_unavailable_never_raises() -> None:
    """A tiny b drives ``(3600 / d) ** (1 - 1 / b)`` to 0 or past float range; the race is excluded as
    having no usable pace, and nothing raises."""
    rows = [_race("short", 0, 240.0, duration=1200), _race("long", 1, 240.0, duration=7200)]
    result = estimate(rows, _at(2), 1e-6)
    print("tiny b:", result.excluded, result.efforts)
    assert [(e.session_id, e.reason) for e in result.excluded] == [
        ("short", "gap_pace_unavailable"),
        ("long", "gap_pace_unavailable"),
    ]
    assert result.unavailable == "no_qualifying_effort"


def test_parameters_carry_the_conversion_constants() -> None:
    params = threshold_pace.PARAMETERS
    assert params["held_s"] == 3600
    assert params["band_min_s"] == 1200
    assert params["band_max_s"] == 7200
    assert params["population_b"] == riegel_b.POPULATION_B == 1.06
    assert params["confirm_tolerance"] == 0.03
    assert params["confirm_noise_factor"] == 4
    assert params["workout_check_days"] == 42
    assert threshold_pace.BAND_MAX_S == 7200 and threshold_pace.HELD_S == 3600
