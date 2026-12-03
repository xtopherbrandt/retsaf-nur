"""The threshold-pace qualifier and estimator (F024 reference sections 1 to 4), driven pure.

``metrics.threshold_pace.estimate`` takes plain candidate rows and an aware ``as_of`` and needs no
database, so every test here builds dicts. The worked-example tests compare the estimator with two
things it did not write:

- **The oracle** (``tests/support/threshold_oracle.py``), written from the reference before the
  module, restating the filter in information form and importing nothing from ``runcoach_api``
  (``test_the_oracle_imports_nothing_from_the_estimator`` parses the oracle's imports to pin that).
- **The reference's section 4 table**, typed into the oracle module as ``WORKED_EXAMPLE``, to
  0.01 s/km for paces and interval ends and 0.001 percentage points for the error.

The label and short-race boundaries are asserted exactly (no tolerance), as reference section 1
rules: labels compare P with R and 4 R directly.

Every call passes the endurance exponent ``B``. The races here default to 3600 s, where F043's
60-minute pace equals the pace as run for any b (``(3600 / 3600) ** e == 1.0`` exactly), so these
filter tests keep the F024 table's values; ``test_threshold_pace_conversion.py`` holds the
conversion's own tests. Workouts no longer enter the value: the workout tests here pin that they
are read as confirmations.
"""

from __future__ import annotations

import ast
import importlib.util
import math
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ORACLE_PATH = Path(__file__).parent / "support" / "threshold_oracle.py"

# ``tests/`` is not a package (importlib mode), so the oracle is loaded from its path, as trimp_oracle is.
_SPEC = importlib.util.spec_from_file_location("threshold_oracle", ORACLE_PATH)
threshold_oracle = importlib.util.module_from_spec(_SPEC)
sys.modules["threshold_oracle"] = threshold_oracle
_SPEC.loader.exec_module(threshold_oracle)  # type: ignore[union-attr]

from runcoach_api.metrics import riegel_b, threshold_pace
from runcoach_api.metrics.threshold_pace import estimate

PACE_TOLERANCE = 0.01  # s/km
ERROR_TOLERANCE = 0.001  # percentage points

BASE = datetime(2026, 6, 1, 7, 0, tzinfo=UTC)
B = 1.0391  # any b: a 3600 s race enters at its own pace


def _race(session_id: str, day: float, pace: object, duration: object = 3600, **over: object) -> dict:
    row = {
        "session_id": session_id,
        "start_time": (BASE + timedelta(days=day)).isoformat(),
        "sport": "running",
        "activity_tag": "race",
        "timer_time_s": duration,
        "duration_s": duration,
        "quality_flags": [],
        "gap_avg_pace_s_per_km": pace,
        "gap_coverage": 1.0,
        "gps_degraded_fraction": 0.0,
    }
    row.update(over)
    # The row's kind follows its tag, so an untagged row stays an ignored one (its kind is None).
    row.setdefault("kind", row["activity_tag"])
    return row


def _workout(session_id: str, day: float, pace: object, active_s: object = 1800.0, **over: object) -> dict:
    """A threshold workout's row as the reader hands it over (F027 reference section 4): its laps
    read, orders 3 to 5 passed (``lap_reason`` null), the block decided (``block_reason`` null),
    ``active_time_s`` the counted reps' summed ``timer_s`` and the GAP pace over the counted
    windows."""
    row = {
        "session_id": session_id,
        "start_time": (BASE + timedelta(days=day)).isoformat(),
        "sport": "running",
        "activity_tag": "threshold_workout",
        "laps_read_at": "2026-10-16T00:00:00+00:00",
        "lap_reason": None,
        "block_reason": None,
        "active_time_s": active_s,
        "active_blocks": 1,
        "quality_flags": [],
        "gap_avg_pace_s_per_km": pace,
        "gap_coverage": 1.0,
        "gps_degraded_fraction": 0.0,
    }
    row.update(over)
    row.setdefault("kind", row["activity_tag"])
    return row


def _at(day: float) -> datetime:
    return BASE + timedelta(days=day)


def _rows_for(efforts: list[tuple[float, float]]) -> list[dict]:
    return [_race(f"s{i}", day, pace) for i, (day, pace) in enumerate(efforts)]


def _assert_matches_table(name: str) -> None:
    (efforts, as_of_day), (pace, error_pct, fast, slow, label) = threshold_oracle.WORKED_EXAMPLE[name]
    result = estimate(_rows_for(efforts), _at(as_of_day), B)
    oracle = threshold_oracle.replay(efforts, as_of_day)
    for got, want_oracle, want_table in (
        (result.value, oracle.pace_s_per_km, pace),
        (result.interval_low, oracle.interval_fast, fast),
        (result.interval_high, oracle.interval_slow, slow),
    ):
        assert abs(got - want_oracle) <= PACE_TOLERANCE, (name, got, want_oracle)
        assert abs(got - want_table) <= PACE_TOLERANCE + 0.005, (name, got, want_table)
    assert abs(result.error * 100 - oracle.error * 100) <= ERROR_TOLERANCE, (name, result.error, oracle.error)
    assert abs(result.error * 100 - error_pct) <= ERROR_TOLERANCE + 0.0005, (name, result.error, error_pct)
    assert result.confidence == oracle.label == label, (name, result.confidence, oracle.label, label)
    assert result.interval_low < result.value < result.interval_high
    assert result.unavailable is None
    gains = tuple(e.gain for e in result.efforts)
    assert len(gains) == len(oracle.gains)
    for got, want in zip(gains, oracle.gains, strict=True):
        assert math.isclose(got, want, rel_tol=1e-12), (name, gains, oracle.gains)


def test_the_oracle_imports_nothing_from_the_estimator() -> None:
    # Read from the oracle's source, not sys.modules: conftest has imported runcoach_api.db (and so
    # metrics.threshold_pace) before this file loads, so a module-set diff can never see that import.
    tree = ast.parse(ORACLE_PATH.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add("." * node.level + (node.module or ""))
    forbidden = {n for n in names if n.split(".")[0] == "runcoach_api" or n.startswith(".")}
    assert not forbidden, forbidden
    assert not any(hasattr(threshold_oracle, attr) for attr in ("threshold_pace", "estimate"))


# --- the worked example (reference section 4) ----------------------------------------------


def test_right_after_a_reads_270_high_against_the_oracle() -> None:
    _assert_matches_table("right after A")
    result = estimate([_race("a", 0, 270.0)], _at(0), B)
    assert result.value == pytest.approx(270.0, abs=1e-9)
    assert result.variance == threshold_pace.R
    assert result.efforts[0].gain == 1.0
    assert result.confidence == "high"


def test_a_plus_42_days_alone_reads_medium() -> None:
    _assert_matches_table("A + 42 days, before B")


def test_right_after_b_gain_is_0_8() -> None:
    _assert_matches_table("right after B")
    result = estimate(_rows_for([(0, 270.0), (42, 260.0)]), _at(42), B)
    assert [e.session_id for e in result.efforts] == ["s0", "s1"]
    assert result.efforts[1].gain == pytest.approx(0.8, abs=1e-12)


def test_b_plus_30_days_medium() -> None:
    _assert_matches_table("B + 30 days")


def test_b_plus_90_days_low() -> None:
    _assert_matches_table("B + 90 days")


def test_same_instant_pair_is_the_geometric_mean() -> None:
    _assert_matches_table("A and B on the same instant")
    result = estimate([_race("a", 0, 270.0), _race("b", 0, 260.0)], _at(0), B)
    assert result.value == pytest.approx(math.sqrt(270.0 * 260.0), abs=1e-9)
    assert result.efforts[1].gain == pytest.approx(0.5, abs=1e-12)
    assert result.variance == pytest.approx(threshold_pace.R / 2, rel=1e-12)


def test_reverse_order_tags_give_the_same_result() -> None:
    forward = [_race("a", 0, 270.0), _race("b", 42, 260.0)]
    backward = list(reversed(forward))
    for day in (42, 72, 132):
        assert estimate(forward, _at(day), B) == estimate(backward, _at(day), B)
    # Two at one instant replay in session-id order whatever order they arrive in.
    pair = [_race("b", 0, 260.0), _race("a", 0, 270.0)]
    assert estimate(pair, _at(0), B) == estimate(list(reversed(pair)), _at(0), B)
    assert [e.session_id for e in estimate(pair, _at(0), B).efforts] == ["a", "b"]


def test_third_race_at_b_has_gain_0_444() -> None:
    two = estimate(_rows_for([(0, 270.0), (42, 260.0)]), _at(42), B)
    three = estimate([*_rows_for([(0, 270.0), (42, 260.0)]), _race("s2", 42, 260.0)], _at(42), B)
    assert three.efforts[2].gain == pytest.approx(0.8 / 1.8, abs=1e-12)
    assert round(three.efforts[2].gain, 3) == 0.444
    moved_by_b = 270.0 - two.value
    moved_by_third = two.value - three.value
    assert 0 < moved_by_third < moved_by_b
    oracle = threshold_oracle.replay([(0, 270.0), (42, 260.0), (42, 260.0)], 42)
    assert abs(three.value - oracle.pace_s_per_km) <= PACE_TOLERANCE


# --- labels and the short-races flag (F024 AC3) ---------------------------------------------


def test_one_race_label_boundaries_at_42_days() -> None:
    rows = [_race("a", 0, 270.0)]
    assert estimate(rows, _at(0), B).confidence == "high"
    assert estimate(rows, _at(41.99), B).confidence == "medium"
    at_42 = estimate(rows, _at(42), B)
    assert at_42.variance == 4 * threshold_pace.R  # exact in doubles, reference section 1
    assert at_42.confidence == "medium"
    assert estimate(rows, _at(42.01), B).confidence == "low"


def test_after_b_high_until_2_8_days() -> None:
    rows = [_race("a", 0, 270.0), _race("b", 42, 260.0)]
    assert estimate(rows, _at(42 + 2.79), B).confidence == "high"
    assert estimate(rows, _at(42 + 2.81), B).confidence == "medium"
    assert estimate(rows, _at(42 + 44.79), B).confidence == "medium"
    assert estimate(rows, _at(42 + 44.81), B).confidence == "low"


def test_short_races_only_flag() -> None:
    assert estimate([_race("a", 0, 250.0, duration=1200)], _at(1), B).short_races_only is True
    assert estimate([_race("a", 0, 250.0, duration=1799)], _at(1), B).short_races_only is True
    both_short = [_race("a", 0, 250.0, duration=1200), _race("b", 1, 250.0, duration=1799)]
    assert estimate(both_short, _at(2), B).short_races_only is True
    one_long = [*both_short, _race("c", 2, 260.0, duration=1800)]
    assert estimate(one_long, _at(3), B).short_races_only is False
    assert estimate([_race("c", 0, 260.0, duration=1800)], _at(1), B).short_races_only is False
    unavailable = estimate([], _at(0), B)
    assert unavailable.short_races_only is False
    # A long race excluded (outside the band) does not clear the flag: only efforts used count.
    with_marathon = [_race("a", 0, 250.0, duration=1500), _race("m", 1, 300.0, duration=12000)]
    assert estimate(with_marathon, _at(2), B).short_races_only is True


# --- unavailable (F024 AC4) -----------------------------------------------------------------


def test_no_effort_is_unavailable() -> None:
    def assert_unavailable(result, excluded: list[tuple[str, str]]) -> None:
        assert result.unavailable == "no_qualifying_effort"
        assert result.efforts == ()
        for attr in ("value", "interval_low", "interval_high", "error", "confidence", "x", "variance"):
            assert getattr(result, attr) is None, attr
        assert [(e.session_id, e.reason) for e in result.excluded] == excluded
        assert result.parameters == threshold_pace.PARAMETERS

    assert_unavailable(estimate([], _at(0), B), [])
    marathon = _race("m", 0, 300.0, duration=3 * 3600)
    assert_unavailable(estimate([marathon], _at(1), B), [("m", "outside_threshold_band")])
    untagged = [_race(f"u{i}", i, 260.0, activity_tag=None) for i in range(3)]
    assert_unavailable(estimate(untagged, _at(5), B), [])
    flagged = _race("f", 0, 260.0, quality_flags=["smart_recording"])
    assert_unavailable(estimate([flagged], _at(1), B), [("f", "smart_recording")])
    # An as_of before every effort sees none of them, qualifying or excluded.
    assert_unavailable(estimate([_race("a", 5, 270.0), marathon], _at(-1), B), [])


def test_degenerate_gap_pace_is_excluded_never_raises() -> None:
    degenerate = [None, 0, 0.0, -0.0, -260.0, math.nan, math.inf, -math.inf, True, "260", 5e-324]
    rows = [_race(f"d{i:02d}", 0, pace) for i, pace in enumerate(degenerate)]
    result = estimate(rows, _at(1), B)
    assert result.unavailable == "no_qualifying_effort"
    assert [(e.session_id, e.reason) for e in result.excluded] == [
        (f"d{i:02d}", "gap_pace_unavailable") for i in range(len(degenerate))
    ]
    # An excluded effort changes nothing: the estimate with them equals the estimate without them.
    good = _race("good", 0.5, 265.0)
    assert estimate([good, *rows], _at(1), B).value == estimate([good], _at(1), B).value
    assert estimate([good, *rows], _at(1), B).efforts == estimate([good], _at(1), B).efforts


# --- qualifying order (reference section 2) -------------------------------------------------


def test_qualifying_order_and_reasons() -> None:
    rows = [
        _race("ride", 0, 260.0, sport="cycling"),
        _race("other", 0, 260.0, sport="other"),
        _race("short", 0, 260.0, duration=1199),
        _race("long", 0, 260.0, duration=7201),
        _race("both", 0, None, duration=10, quality_flags=["smart_recording", "distance_regressed"]),
        _race("flags", 0, None, quality_flags=["smart_recording", "distance_regressed"]),
        _race("smart", 0, None, quality_flags=["smart_recording"]),
        _race("degraded", 0, 260.0, gps_degraded_fraction=0.4),
        _race("flat", 0, 255.0, gap_coverage=0.0),
        _race("lo", 0, 262.0, duration=1200),
        _race("hi", 0, 258.0, duration=7200),
    ]
    result = estimate(rows, _at(0), B)
    assert [(e.session_id, e.reason) for e in result.excluded] == [
        ("both", "outside_threshold_band"),
        ("flags", "distance_regressed"),
        ("long", "outside_threshold_band"),
        ("short", "outside_threshold_band"),
        ("smart", "smart_recording"),
    ]
    used = {e.session_id: e for e in result.efforts}
    assert set(used) == {"degraded", "flat", "lo", "hi"}
    assert used["degraded"].gps_degraded_fraction == 0.4
    assert used["flat"].gap_coverage == 0.0
    assert used["lo"].duration_s == 1200 and used["hi"].duration_s == 7200


def test_duration_falls_back_to_summary_and_refuses_non_numbers() -> None:
    fallback = _race("fb", 0, 260.0, timer_time_s=None, duration_s=2000)
    result = estimate([fallback], _at(0), B)
    assert result.efforts[0].duration_s == 2000
    for i, bad in enumerate([True, "2000", math.nan, math.inf, None]):
        row = _race(f"b{i}", 0, 260.0, timer_time_s=None, duration_s=bad)
        assert [(e.session_id, e.reason) for e in estimate([row], _at(0), B).excluded] == [
            (f"b{i}", "outside_threshold_band")
        ]
    for i, bad in enumerate([False, "2000", math.nan, -math.inf]):
        row = _race(f"t{i}", 0, 260.0, timer_time_s=bad, duration_s=2000)
        assert estimate([row], _at(0), B).excluded[0].reason == "outside_threshold_band"
    # A timer in band wins over an elapsed summary out of band (a paused race's moving time).
    paused = _race("p", 0, 260.0, timer_time_s=3000, duration_s=8000)
    assert estimate([paused], _at(0), B).efforts[0].duration_s == 3000


def test_an_int_too_large_for_a_float_is_refused_never_raises() -> None:
    """``json.loads`` returns an int beyond float range as an int; ``float()`` of it raises
    ``OverflowError``, which the screen reads as not a number."""
    huge = 10**400
    summary = _race("s", 0, 260.0, timer_time_s=None, duration_s=huge)
    timer = _race("t", 0, 260.0, timer_time_s=huge, duration_s=2000)
    pace = _race("p", 0, huge)
    result = estimate([summary, timer, pace], _at(0), B)
    assert [(e.session_id, e.reason) for e in result.excluded] == [
        ("p", "gap_pace_unavailable"),
        ("s", "outside_threshold_band"),
        ("t", "outside_threshold_band"),
    ]


def test_parameters_and_constants() -> None:
    assert threshold_pace.PARAMETERS == {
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
        "population_b": riegel_b.POPULATION_B,
        "confirm_tolerance": 0.03,
        "confirm_noise_factor": 4,
        "workout_check_days": 42,
    }
    assert threshold_pace.R == 0.025**2
    assert threshold_pace.Q_PER_DAY == 3 * threshold_pace.R / 42
    assert threshold_pace.Z == 1.2815515655446004
    assert estimate([_race("a", 0, 270.0)], _at(0), B).parameters == threshold_pace.PARAMETERS


def test_start_time_at_as_of_counts_and_after_is_ignored() -> None:
    at = estimate([_race("a", 0, 270.0)], _at(0), B)
    assert [e.session_id for e in at.efforts] == ["a"]
    later = estimate([_race("a", 0, 270.0), _race("b", 0.5, 200.0)], _at(0.25), B)
    assert [e.session_id for e in later.efforts] == ["a"]
    assert later.value == pytest.approx(270.0, abs=1e-9)
    assert later.as_of == _at(0.25)


def test_naive_inputs_are_refused() -> None:
    with pytest.raises(ValueError, match="naive"):
        estimate([], datetime(2026, 6, 1, 7, 0), B)  # noqa: DTZ001 -- the naive value is the input under test
    with pytest.raises(ValueError, match="naive"):
        estimate([_race("a", 0, 270.0, start_time="2026-06-01T07:00:00")], _at(1), B)


# --- threshold workouts confirm, never move (F043 reference section 3) -----------------------


def test_a_workout_alone_is_unavailable_and_listed() -> None:
    """Before any race a workout sets nothing: the estimate is unavailable and the workout is a
    confirmation that did not confirm, with no ``off_by`` and no ``label_before``. Under the retired
    rule it set ``x = y`` and ``P = R`` and served 265.0 ``high``."""
    result = estimate([_workout("w", 0, 265.0, active_s=1200.0)], _at(0), B)
    print("workout alone:", result)
    assert result.unavailable == "no_qualifying_effort"
    assert result.efforts == () and result.excluded == ()
    assert result.x is None and result.variance is None and result.value is None
    [confirmation] = result.confirmations
    assert (confirmation.session_id, confirmation.gap_pace_s_per_km) == ("w", 265.0)
    assert (confirmation.confirmed, confirmation.off_by, confirmation.label_before) == (False, None, None)
    later = estimate([_workout("w", 0, 265.0)], _at(42), B)
    assert later.unavailable == "no_qualifying_effort" and later.confidence is None


def test_a_race_then_a_workout_confirms_at_a_quarter_weight() -> None:
    """Race A, then 42 days later a workout: at 265.0 (1.9 % off 270) it confirms, ``x`` stays
    and ``P`` goes from 4 R to 4 R * 4 R / 8 R = 2 R (error 3.536 %, ``medium`` from P and under the
    cap); at 260.0 (3.7 % off) it changes nothing, so the estimate is race A's alone. Under the
    retired rule the 260.0 workout entered as race B did (261.97, gain 0.8)."""
    confirming = [_race("a", 0, 270.0), _workout("w", 42, 265.0)]
    for day in (42.0, 72.0, 132.0):
        result = estimate(confirming, _at(day), B)
        oracle = threshold_oracle.replay_converted([(0.0, 270.0, 3600.0)], [(42.0, 265.0)], day, B)
        print(f"  confirming at {day}: {result.value} {result.error} {result.confidence}")
        assert abs(result.value - 270.0) <= 1e-9
        assert abs(result.value - oracle.pace_s_per_km) <= PACE_TOLERANCE
        assert abs(result.error * 100 - oracle.error * 100) <= ERROR_TOLERANCE
        assert result.confidence == oracle.label
        assert [(e.session_id, e.kind) for e in result.efforts] == [("a", "race")]
        [confirmation] = result.confirmations
        assert confirmation.confirmed is True and confirmation.label_before == "medium"
    right_after = estimate(confirming, _at(42), B)
    assert right_after.variance == pytest.approx(2 * threshold_pace.R, rel=1e-12)
    assert abs(right_after.error * 100 - 3.536) <= ERROR_TOLERANCE + 0.0005
    assert right_after.confidence == "medium"
    off = [_race("a", 0, 270.0), _workout("w", 42, 260.0)]
    for day in (42.0, 72.0, 132.0):
        result = estimate(off, _at(day), B)
        alone = estimate([_race("a", 0, 270.0)], _at(day), B)
        assert (result.x, result.variance, result.confidence) == (alone.x, alone.variance, alone.confidence)
        assert result.confirmations[0].confirmed is False
    assert [e.active_blocks for e in estimate(off, _at(42), B).efforts] == [None]


def test_short_races_only_reads_races_only() -> None:
    """Reference section 4: true when at least one race is used and every race used lasted under
    1800 s; workouts never set it (they are not efforts at all since F043)."""
    one_short_race = [_race("r", 0, 250.0, duration=1500), _workout("w", 1, 260.0, active_s=2000.0)]
    both_read = estimate(one_short_race, _at(2), B)
    assert [(e.kind, e.duration_s) for e in both_read.efforts] == [("race", 1500)]
    assert [c.session_id for c in both_read.confirmations] == ["w"]
    assert both_read.short_races_only is True
    many_workouts = [*one_short_race, _workout("v", 1.5, 262.0, active_s=700.0)]
    assert estimate(many_workouts, _at(2), B).short_races_only is True
    workouts_only = [_workout("w", 0, 260.0, active_s=700.0), _workout("v", 1, 262.0, active_s=900.0)]
    assert estimate(workouts_only, _at(2), B).short_races_only is False
    race_of_1800 = [_race("r", 0, 260.0, duration=1800), _workout("w", 1, 260.0, active_s=700.0)]
    assert estimate(race_of_1800, _at(2), B).short_races_only is False
    # An excluded short race does not set it: only races used count.
    excluded_race = [_race("r", 0, 250.0, duration=1500, quality_flags=["smart_recording"]), *workouts_only]
    assert estimate(excluded_race, _at(2), B).short_races_only is False


def test_parameters_carry_workout_min_active_s() -> None:
    """590 since the sustained-rep rule (600 before it: the same 10 s grace as the rep minimum)."""
    assert threshold_pace.PARAMETERS["workout_min_active_s"] == 590
    assert threshold_pace.WORKOUT_MIN_ACTIVE_S == 590
    result = estimate([_workout("w", 0, 260.0)], _at(0), B)
    assert result.parameters["workout_min_active_s"] == 590
    assert dict(result.parameters) == dict(threshold_pace.PARAMETERS)


# --- F027: kind, and the order of reasons (reference section 4) ------------------------------


def test_the_estimator_filters_on_kind_not_activity_tag() -> None:
    """The reader decides each row's ``kind``; the estimator never reads ``activity_tag``. A row
    tagged ``race`` whose kind is ``threshold_workout`` (a listed name beats a race tag) is a
    workout; an untagged row of that kind is read; a race-tagged row with kind None is ignored;
    a row tagged ``threshold_workout`` with kind ``race`` is a race."""
    named = _workout("n", 0, 265.0, activity_tag="race", kind="threshold_workout")
    untagged = _workout("u", 1, 265.0, activity_tag=None, kind="threshold_workout")
    ignored = _race("i", 2, 200.0, kind=None)
    as_race = _race("r", 3, 270.0, activity_tag="threshold_workout", kind="race")
    result = estimate([named, untagged, ignored, as_race], _at(4), B)
    print("by kind:", result.efforts, result.confirmations, result.excluded)
    assert [(e.session_id, e.kind, e.active_blocks) for e in result.efforts] == [("r", "race", None)]
    assert [c.session_id for c in result.confirmations] == ["n", "u"]
    assert result.excluded == ()
    assert result.efforts[0].duration_s == 3600
    assert all(e.admitted_by is None and e.workout_name is None for e in result.efforts)


def test_reasons_land_in_the_reference_order() -> None:
    """Orders 1 to 5 (``lap_reason``) decide before the flags (order 7), the flags before the
    block (``block_reason``, orders 8 to 11): failing orders 5 and 7 reads ``no_sustained_work``,
    failing 7 and 10 reads the flag, failing 1 and 5 reads ``laps_not_read``; a block reason alone
    is served as it is; a row with no block reason still has its ``A`` screened (590 counts,
    589.99 does not); an unknown ``lap_reason`` or ``block_reason`` raises."""
    rows = [
        _workout("a", 0, None, lap_reason="no_sustained_work", quality_flags=["smart_recording"]),
        _workout("b", 1, 265.0, quality_flags=["smart_recording"], block_reason="active_time_below_minimum"),
        _workout("c", 2, None, block_reason="active_time_below_minimum", active_s=None),
        _workout("d", 3, None, laps_read_at=None, lap_reason="no_sustained_work"),
        _workout("e", 4, None, block_reason="gap_pace_unavailable", active_s=None),
        _workout("f", 5, 265.0, lap_reason="lap_times_unreadable"),
        _workout("g", 6, 265.0, lap_reason="no_workout_steps"),
        _workout("h", 7, 265.0, active_s=589.99),
        _workout("i", 8, 265.0, active_s=590.0),
    ]
    result = estimate(rows, _at(9), B)
    print("order:", result.excluded, result.confirmations)
    assert [(e.session_id, e.reason) for e in result.excluded] == [
        ("a", "no_sustained_work"),
        ("b", "smart_recording"),
        ("c", "active_time_below_minimum"),
        ("d", "laps_not_read"),
        ("e", "gap_pace_unavailable"),
        ("f", "lap_times_unreadable"),
        ("g", "no_workout_steps"),
        ("h", "active_time_below_minimum"),
    ]
    assert result.efforts == ()
    assert [c.session_id for c in result.confirmations] == ["i"]
    # The qualified workout's counted time A, served on the workout check list.
    assert [(c.session_id, c.counted_s) for c in result.workout_check] == [("i", 590.0)]
    assert threshold_pace.workout_lap_reason(rows[0]) == "no_sustained_work"
    with pytest.raises(ValueError, match="lap_reason"):
        estimate([_workout("x", 0, 265.0, lap_reason="no_sustained")], _at(0), B)
    with pytest.raises(ValueError, match="block_reason"):
        estimate([_workout("x", 0, 265.0, block_reason="no_sustained_work")], _at(0), B)
