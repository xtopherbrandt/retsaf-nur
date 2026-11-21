"""F040 AC1 to AC3: one long run's fade from its blocks and steady flags (reference section 2).

``metrics.long_run_fade`` reads the blocks ``steady_response.minute_blocks`` returns and the flags
``steady_response.steady_flags`` returns; it decides whether the run is long enough, which steady
minutes are at equal pace, which third each minute falls in, and the fade between the thirds.

The blocks here are hand-built ``steady_response.Block`` values: only ``minute``,
``gap_pace_s_km`` and ``ef`` are read. Held fixed and not entering the fade: heart rate (145),
grade (flat, ``max_grade`` 0, nothing ungraded), the 60 s block time (1 s ``dt``) and one chain.
The steady flags are given directly rather than derived by ``steady_flags``.

Every expected number was written from the reference text before the module existed: at a median
of 300 s/km the equal-pace edge is ``0.05 * 300 == 15.0`` exactly; at S = 90 the thirds' edges are
30.0 and ``2 * 90 / 3 == 60.0`` exactly; (1.40 - 1.33) / 1.40 * 100 is 4.999999999999989 in floats.
"""

from __future__ import annotations

import math
import statistics

import pytest
from runcoach_api.metrics import long_run_fade as LRF
from runcoach_api.metrics.steady_response import Block


def blk(minute: float, pace: float = 300.0, ef: float = 1.40) -> Block:
    return Block(
        minute=float(minute),
        t=60.0,
        gap_pace_s_km=pace,
        hr=145.0,
        max_grade=0.0,
        ungraded_share=0.0,
        ef=ef,
        chain=0,
    )


def build(span: int, steady: dict[int, tuple[float, float]]) -> tuple[list[Block], list[bool]]:
    """Blocks at minutes 0 .. span-1; the minutes in ``steady`` are steady with (pace, ef), the
    rest are unsteady at 360 s/km and EF 1.0 (unread)."""
    blocks: list[Block] = []
    flags: list[bool] = []
    for m in range(span):
        if m in steady:
            pace, ef = steady[m]
            blocks.append(blk(m, pace, ef))
            flags.append(True)
        else:
            blocks.append(blk(m, 360.0, 1.0))
            flags.append(False)
    return blocks, flags


def hundred_minute_run(final_count: int = 12, first_ef: float = 1.40, final_ef: float = 1.33):
    """S = 100: first third minutes < 33.33.., final third minutes >= 66.66..

    8 equal-pace steady minutes in the first third (minutes 10-17, EF ``first_ef``), one steady
    first-third minute far off pace (minute 20, 400 s/km: not equal-pace), 5 steady middle minutes
    (40-44), and ``final_count`` equal-pace steady minutes in the final third from minute 80
    (EF ``final_ef``). Every equal-pace minute is at 300 s/km, so the steady median is 300.
    """
    steady: dict[int, tuple[float, float]] = {}
    for m in range(10, 18):
        steady[m] = (300.0, first_ef)
    steady[20] = (400.0, 9.9)
    for m in range(40, 45):
        steady[m] = (300.0, 1.2)
    for m in range(80, 80 + final_count):
        steady[m] = (300.0, final_ef)
    return build(100, steady)


# --- AC2: the edges ------------------------------------------------------------------------------


def test_ac2_equal_pace_edges_at_median_300():
    assert 0.05 * 300 == 15.0
    assert LRF.equal_pace(315.0, 300.0) is True
    assert LRF.equal_pace(285.0, 300.0) is True
    assert LRF.equal_pace(300.0, 300.0) is True
    assert LRF.equal_pace(315.01, 300.0) is False
    assert LRF.equal_pace(284.99, 300.0) is False


def test_ac2_third_edges_at_s_90():
    assert LRF.third(29.99, 90) == "first"
    assert LRF.third(0.0, 90) == "first"
    assert LRF.third(30.0, 90) is None
    assert LRF.third(59.99, 90) is None
    assert LRF.third(60.0, 90) == "final"
    assert LRF.third(89.0, 90) == "final"


def test_a_minute_exactly_at_s_over_3_is_in_neither_third():
    assert LRF.third(100 / 3, 100) is None
    assert LRF.third(2 * 99 / 3, 99) == "final"


# --- AC1: the fade -------------------------------------------------------------------------------


def test_ac1_a_100_minute_run_fades_5_0():
    blocks, flags = hundred_minute_run()
    out = LRF.run_fade(blocks, flags, 6000, None)
    assert out["fade_unavailable"] is None
    assert out["fade_minutes"] is None
    fade = out["fade"]
    assert abs(fade["fade_pct"] - 5.0) <= 1e-9
    assert fade["fade_pct"] == (1.40 - 1.33) / 1.40 * 100
    assert fade["ef_first"] == 1.40
    assert fade["ef_final"] == 1.33


def test_ac1_the_fade_keeps_its_counts_total_and_median():
    blocks, flags = hundred_minute_run()
    fade = LRF.run_fade(blocks, flags, 6000, None)["fade"]
    steady_paces = [b.gap_pace_s_km for b, f in zip(blocks, flags) if f]
    assert fade == {
        "fade_pct": (1.40 - 1.33) / 1.40 * 100,
        "ef_first": 1.40,
        "ef_final": 1.33,
        "minutes_first": 8,
        "minutes_final": 12,
        "minutes_total": 100,
        "median_steady_gap_s_km": statistics.median(steady_paces),
    }
    assert fade["median_steady_gap_s_km"] == 300.0


def test_the_ef_of_a_third_is_the_median_of_its_equal_pace_minutes():
    steady = {m: (300.0, 1.0 + m / 100) for m in range(5, 12)}  # first: EF 1.05 .. 1.11
    steady.update({m: (300.0, 1.0) for m in range(70, 76)})  # final: EF 1.0 x6
    blocks, flags = build(100, steady)
    fade = LRF.run_fade(blocks, flags, 6000, None)["fade"]
    assert fade["ef_first"] == statistics.median([1.0 + m / 100 for m in range(5, 12)])
    assert fade["minutes_first"] == 7
    assert fade["minutes_final"] == 6


def test_each_third_is_read_at_the_median_ef_not_the_mean_when_one_minute_is_an_outlier():
    # The test above spaces the first third's EFs evenly, so their mean equals their median. Here
    # each third holds one outlier minute among equal ones, so the mean moves and the median does not.
    steady = {m: (300.0, 1.0) for m in range(5, 12)}
    steady[7] = (300.0, 4.0)
    steady.update({m: (300.0, 1.0) for m in range(70, 76)})
    steady[72] = (300.0, 0.4)
    blocks, flags = build(100, steady)
    fade = LRF.run_fade(blocks, flags, 6000, None)["fade"]
    first = [steady[m][1] for m in range(5, 12)]
    final = [steady[m][1] for m in range(70, 76)]
    print(f"[slice compared] ef_first={fade['ef_first']} ef_final={fade['ef_final']} fade_pct={fade['fade_pct']}")
    assert statistics.fmean(first) != statistics.median(first)
    assert statistics.fmean(final) != statistics.median(final)
    assert fade["ef_first"] == 1.0 and fade["ef_final"] == 1.0
    assert fade["fade_pct"] == 0.0


def test_a_negative_fade_is_kept():
    blocks, flags = hundred_minute_run(first_ef=1.30, final_ef=1.40)
    fade = LRF.run_fade(blocks, flags, 6000, None)["fade"]
    assert fade["fade_pct"] == (1.30 - 1.40) / 1.30 * 100
    assert fade["fade_pct"] < 0


def test_s_is_the_largest_block_minute_plus_one():
    # Blocks dropped at the end shorten S: the last block sits at minute 89.5, so S = 90.5 and
    # the final third starts at 60.333..; minute 60.0 is middle, 60.5 is final.
    steady = {m: (300.0, 1.40) for m in range(5, 10)}
    blocks, flags = build(60, steady)
    extra = [blk(60.0, 300.0, 9.0)] + [blk(60.5 + k, 300.0, 1.33) for k in range(5)]
    blocks += extra + [blk(89.5, 360.0, 1.0)]
    flags += [True] * 6 + [False]
    fade = LRF.run_fade(blocks, flags, 6000, None)["fade"]
    assert fade["minutes_total"] == 90.5
    assert fade["minutes_final"] == 5
    assert fade["ef_final"] == 1.33
    # Out of order, S is still the largest minute plus one.
    rev = LRF.run_fade(list(reversed(blocks)), list(reversed(flags)), 6000, None)["fade"]
    assert rev == fade


# --- AC3: what gives no fade ---------------------------------------------------------------------


def test_ac3_5399_s_is_a_short_run():
    blocks, flags = hundred_minute_run()
    assert LRF.run_fade(blocks, flags, 5399, 6000) == {
        "fade": None,
        "fade_unavailable": "short_run",
        "fade_minutes": None,
    }
    assert LRF.long_enough(5399, None) is False
    assert LRF.long_enough(5399.999, None) is False


def test_ac3_5400_s_is_judged():
    assert LRF.long_enough(5400, None) is True
    blocks, flags = hundred_minute_run()
    out = LRF.run_fade(blocks, flags, 5400, None)
    assert out["fade_unavailable"] is None
    assert out["fade"]["minutes_first"] == 8


def test_ac3_a_null_timer_falls_back_to_duration():
    blocks, flags = hundred_minute_run()
    out = LRF.run_fade(blocks, flags, None, 6000)
    assert out["fade_unavailable"] is None
    assert LRF.long_enough(None, 5400) is True
    assert LRF.long_enough(None, 5399) is False


def test_ac3_neither_timer_nor_duration_is_a_short_run():
    blocks, flags = hundred_minute_run()
    assert LRF.run_fade(blocks, flags, None, None)["fade_unavailable"] == "short_run"
    # A string is not a value: with the timer missing too, short.
    assert LRF.long_enough(None, "6000") is False
    assert LRF.run_fade(blocks, flags, None, "6000")["fade_unavailable"] == "short_run"


@pytest.mark.parametrize("timer", [math.nan, math.inf, -math.inf, True, "6000"])
def test_a_non_finite_timer_falls_back_to_duration(timer):
    assert LRF.long_enough(timer, 6000) is True
    assert LRF.long_enough(timer, 5399) is False
    assert LRF.long_enough(timer, None) is False
    blocks, flags = hundred_minute_run()
    assert LRF.run_fade(blocks, flags, timer, 6000)["fade_unavailable"] is None


@pytest.mark.parametrize("timer", [-1, 0, 0.0])
def test_a_finite_timer_below_5400_does_not_fall_back(timer):
    # As the race reader does: a finite timer is the duration, even when it is implausible.
    assert LRF.long_enough(timer, 6000) is False


def test_ac3_four_equal_pace_minutes_in_a_third_are_too_few():
    blocks, flags = hundred_minute_run(final_count=4)
    out = LRF.run_fade(blocks, flags, 6000, None)
    assert out["fade"] is None
    assert out["fade_unavailable"] == "too_few_minutes"
    blocks5, flags5 = hundred_minute_run(final_count=5)
    assert LRF.run_fade(blocks5, flags5, 6000, None)["fade"]["minutes_final"] == 5


def test_ac3_too_few_minutes_saves_fade_minutes_beside_a_null_fade():
    blocks, flags = hundred_minute_run(final_count=4)
    assert LRF.run_fade(blocks, flags, 6000, None) == {
        "fade": None,
        "fade_unavailable": "too_few_minutes",
        "fade_minutes": {"first": 8, "final": 4},
    }
    assert LRF.run_fade(blocks, flags, 5399, None)["fade_minutes"] is None
    served_blocks, served_flags = hundred_minute_run()
    served = LRF.run_fade(served_blocks, served_flags, 6000, None)
    assert served["fade"] is not None
    assert served["fade_minutes"] is None


def test_no_blocks_or_no_steady_minute_is_too_few_with_zero_counts():
    expected = {
        "fade": None,
        "fade_unavailable": "too_few_minutes",
        "fade_minutes": {"first": 0, "final": 0},
    }
    assert LRF.run_fade([], [], 6000, None) == expected
    blocks, flags = build(100, {})
    assert LRF.run_fade(blocks, flags, 6000, None) == expected


def test_all_minutes_equal_pace_over_s_3_is_too_few():
    blocks, flags = build(3, {0: (300.0, 1.4), 1: (300.0, 1.4), 2: (300.0, 1.4)})
    assert LRF.run_fade(blocks, flags, 6000, None)["fade_minutes"] == {"first": 1, "final": 1}


@pytest.mark.parametrize("cut", [-1, 1])
def test_flags_and_blocks_of_different_lengths_are_refused(cut):
    blocks, flags = hundred_minute_run()
    flags = flags[:-1] if cut < 0 else flags + [True]
    with pytest.raises(ValueError):
        LRF.run_fade(blocks, flags, 6000, None)


def test_flags_of_another_length_are_refused_on_a_short_run_too():
    # The length check comes before the long-run decision, so it is not left to zip.
    blocks, flags = hundred_minute_run()
    with pytest.raises(ValueError):
        LRF.run_fade(blocks, flags[:-1], 5399, None)


def test_four_equal_pace_minutes_in_the_first_third_are_too_few():
    steady = {m: (300.0, 1.40) for m in range(10, 14)}
    steady.update({m: (300.0, 1.33) for m in range(80, 92)})
    blocks, flags = build(100, steady)
    assert LRF.run_fade(blocks, flags, 6000, None) == {
        "fade": None,
        "fade_unavailable": "too_few_minutes",
        "fade_minutes": {"first": 4, "final": 12},
    }


def test_an_ef_first_of_zero_is_refused():
    # A block ef is positive by construction in minute_blocks; a zero would divide by zero.
    blocks, flags = hundred_minute_run(first_ef=0.0)
    with pytest.raises(ValueError):
        LRF.run_fade(blocks, flags, 6000, None)


def test_the_rule_constants():
    assert LRF.LONG_RUN_S == 5400
    assert LRF.EQUAL_PACE_TOL == 0.05
    assert LRF.MIN_THIRD_MINUTES == 5
    assert LRF.SHORT_RUN == "short_run"
    assert LRF.TOO_FEW_MINUTES == "too_few_minutes"
