"""The running economy level, confidence and trend over 14 weekly EF values (F039 reference
sections 2-4).

Every expected value below was worked by hand from the reference text (window, prior, median,
rounded delta, the trend table, the confidence rule), not read back from the module. Each week
list is 14 values, oldest first: index i is week W(i-13), so index 13 is W0. window(Wk) is
indices 8-k .. 13-k and prior(Wk) is indices 2-k .. 7-k.
"""

from __future__ import annotations

import math
import random

import pytest
from runcoach_api.metrics import running_economy
from runcoach_api.metrics.running_economy import economy

N = None


def _delta(level: float, prior: float) -> float:
    """The reference's rounded delta, worked here so each table states what it relies on."""
    return round(level - prior, 9)


def _weeks(old: list, recent: list) -> list:
    """``old`` fills from W-13 forward, ``recent`` ends at W0, None between."""
    weeks = list(old) + [N] * (14 - len(old) - len(recent)) + list(recent)
    assert len(weeks) == 14
    return weeks


# --- AC1 / AC2: the level ------------------------------------------------------------------


def test_ac1_the_level_is_the_median_of_four_valued_weeks():
    # W-5 .. W0 = 1.30, none, 1.34, 1.36, none, 1.38; the median of four is (1.34 + 1.36) / 2.
    weeks = _weeks([], [1.30, N, 1.34, 1.36, N, 1.38])
    out = economy(weeks)
    assert abs(out["value"] - 1.35) <= 1e-12
    assert out["weeks_valued"] == 4
    assert out["confidence"] == "low"
    assert out["unavailable"] is None
    # No prior has a value: the trend cannot be judged.
    assert out["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}


def test_ac2_two_valued_weeks_are_too_few_weeks():
    weeks = _weeks([1.3] * 8, [1.40, N, N, N, N, 1.42])
    out = economy(weeks)
    assert out["value"] is None
    assert out["confidence"] is None
    assert out["unavailable"] == running_economy.TOO_FEW_WEEKS == "too_few_weeks"
    assert out["weeks_valued"] == 2
    assert out["trend"]["direction"] == "unknown"
    assert out["trend"]["change"] is None


# --- AC3: confidence -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("recent", "valued", "confidence"),
    [
        ([1.3, 1.3, 1.3, 1.3, 1.3, 1.3], 6, "medium"),
        ([1.3, N, 1.3, 1.3, 1.3, 1.3], 5, "medium"),
        ([1.3, N, 1.3, N, 1.3, 1.3], 4, "low"),
        ([N, N, 1.3, N, 1.3, 1.3], 3, "low"),
    ],
)
def test_ac3_confidence_by_valued_weeks(recent, valued, confidence):
    out = economy(_weeks([], recent))
    assert out["weeks_valued"] == valued
    assert out["confidence"] == confidence
    assert out["value"] == 1.3


def test_ac3_no_input_yields_high():
    rng = random.Random(20261120)
    seen = set()
    for _ in range(2000):
        weeks = [rng.uniform(0.8, 2.0) if rng.random() < 0.6 else None for _ in range(8)]
        valued = rng.randint(0, 6)
        recent = [rng.uniform(0.8, 2.0) for _ in range(valued)] + [None] * (6 - valued)
        rng.shuffle(recent)
        out = economy(weeks + recent)
        seen.add(out["confidence"])
        assert out["weeks_valued"] == valued
        assert out["confidence"] != "high"
    assert seen == {None, "low", "medium"}


# --- AC4 / AC5: the trend ------------------------------------------------------------------

# Improving: W-6 .. W0 hold 1.36 and the six levels are 1.36, 1.36, 1.36 against priors
# 1.34 (median of 1.33, 1.33, 1.34, 1.36, 1.36), 1.335 (median of 1.33, 1.33, 1.34, 1.36) and
# 1.33 (median of 1.33, 1.33, 1.34).
IMPROVING = [N, N, N, 1.33, 1.33, 1.34] + [1.36] * 8


def test_ac4_three_checks_of_0_02_or_more_are_improving():
    assert [_delta(1.36, 1.34), _delta(1.36, 1.335), _delta(1.36, 1.33)] == [0.02, 0.025, 0.03]
    out = economy(IMPROVING)
    assert out["value"] == 1.36
    assert out["trend"] == {"direction": "improving", "change": 0.02, "checks": [0.02, 0.025, 0.03]}


def test_ac4_a_check_of_0_019_is_stable():
    # Levels: W0 1.36 (six 1.36), W-1 1.36 (1.34 and five 1.36), W-2 1.36 (1.335, 1.34, four
    # 1.36). Priors: W0 median(1.341, 1.335, 1.34) = 1.34; W-1 median(1.335, 1.341, 1.335) =
    # 1.335; W-2 median(1.341, 1.335, 1.341) = 1.341.
    weeks = [1.341, 1.335, N, N, N, 1.341, 1.335, 1.34] + [1.36] * 6
    assert [_delta(1.36, 1.34), _delta(1.36, 1.335), _delta(1.36, 1.341)] == [0.02, 0.025, 0.019]
    out = economy(weeks)
    assert out["trend"] == {"direction": "stable", "change": 0.02, "checks": [0.02, 0.025, 0.019]}


def test_a_delta_of_exactly_0_02_after_rounding_counts():
    # Every level is 1.38 and every prior 1.36 (four or five 1.36 against at most two 1.38). In
    # floats 1.38 - 1.36 is 0.0199999999999998 (1.36 - 1.34 is 0.0200000000000000018, above 0.02,
    # so it would not test the rounding): only the 9-decimal rounding makes this check count.
    assert 1.38 - 1.36 < 0.02
    assert _delta(1.38, 1.36) == 0.02
    weeks = [1.36] * 6 + [1.38] * 8
    out = economy(weeks)
    assert out["trend"] == {"direction": "improving", "change": 0.02, "checks": [0.02, 0.02, 0.02]}


# A delta of 0.0199999999 (10 decimals) rounds to 0.02 at 9 decimals and counts; rounded at 10 it
# would stay 0.0199999999 and read stable. Levels are 1.0199999999 at W0, W-1 and W-2 (six, five
# and four of them among 1.0s) against priors of 1.0 each, so all three checks see that delta and
# W0 holds six valued weeks (medium).
TEN_DP = 1.0199999999


def test_a_delta_of_0_0199999999_rounds_to_0_02_and_counts():
    assert TEN_DP - 1.0 < 0.02
    assert round(TEN_DP - 1.0, 10) == 0.0199999999
    assert _delta(TEN_DP, 1.0) == 0.02
    out = economy([1.0] * 8 + [TEN_DP] * 6)
    assert out["confidence"] == "medium"
    assert out["trend"] == {"direction": "improving", "change": 0.02, "checks": [0.02, 0.02, 0.02]}


def test_the_served_change_keeps_nine_decimals_not_fewer():
    # Every other delta here has at most 3 decimals, so a rounding to 4 decimals would serve the
    # same numbers. Priors 1.2 and recent weeks 1.2123456789: the change is 0.012345679 at 9
    # decimals, 0.0123 at 4.
    recent, prior = 1.2123456789, 1.2
    out = economy([N, N] + [prior] * 6 + [recent] * 6)
    change = out["trend"]["change"]
    print(f"[slice compared] change={change!r} checks={out['trend']['checks']!r} raw={recent - prior!r}")
    assert change == _delta(recent, prior) == 0.012345679
    assert change != round(recent - prior, 4)
    assert out["trend"]["checks"][0] == 0.012345679


def test_a_delta_of_minus_0_0199999999_rounds_to_minus_0_02_and_counts():
    assert _delta(1.0, TEN_DP) == -0.02
    out = economy([TEN_DP] * 8 + [1.0] * 6)
    assert out["confidence"] == "medium"
    assert out["trend"] == {
        "direction": "declining",
        "change": -0.02,
        "checks": [-0.02, -0.02, -0.02],
    }


def test_ac5_three_checks_of_minus_0_02_or_less_are_declining():
    # Levels 1.30 each (W-1 has one 1.31, W-2 a 1.33 and a 1.31, among 1.30s). Priors: W0
    # median(1.33, 1.31, 1.33, 1.31) = 1.32; W-1 median(1.33, 1.31, 1.33) = 1.33; W-2
    # median(1.321, 1.33, 1.31) = 1.321.
    weeks = [1.321, N, N, N, 1.33, 1.31, 1.33, 1.31] + [1.30] * 6
    assert [_delta(1.30, 1.32), _delta(1.30, 1.33), _delta(1.30, 1.321)] == [-0.02, -0.03, -0.021]
    out = economy(weeks)
    assert out["trend"] == {
        "direction": "declining",
        "change": -0.02,
        "checks": [-0.02, -0.03, -0.021],
    }


def test_a_check_of_minus_0_019_is_stable():
    # The 0.019 table reflected about 1.35: levels 1.34 each; priors W0 median(1.359, 1.365, 1.36)
    # = 1.36, W-1 median(1.365, 1.359, 1.365) = 1.365, W-2 median(1.359, 1.365, 1.359) = 1.359.
    weeks = [1.359, 1.365, N, N, N, 1.359, 1.365, 1.36] + [1.34] * 6
    assert [_delta(1.34, 1.36), _delta(1.34, 1.365), _delta(1.34, 1.359)] == [
        -0.02,
        -0.025,
        -0.019,
    ]
    out = economy(weeks)
    assert out["trend"] == {
        "direction": "stable",
        "change": -0.02,
        "checks": [-0.02, -0.025, -0.019],
    }


def test_ac5_a_short_prior_at_w_minus_2_is_unknown_with_change_served():
    # prior(W-2) = W-13 .. W-8 holds two values: no level. prior(W-1) = median(1.34, 1.34, 1.36)
    # = 1.34; prior(W0) = median(1.34, 1.34, 1.36, 1.36) = 1.35.
    weeks = [N, N, N, N, 1.34, 1.34] + [1.36] * 8
    out = economy(weeks)
    assert out["value"] == 1.36
    assert out["confidence"] == "medium"
    assert out["unavailable"] is None
    assert out["trend"] == {"direction": "unknown", "change": 0.01, "checks": [0.01, 0.02, None]}


def test_ac5_a_short_prior_at_w0_has_null_change():
    # prior(W0) = W-11 .. W-6 has no value; prior(W-2) = median(1.34, 1.34) is two values: none.
    weeks = [1.34, 1.34, N, N, N, N, N, N] + [1.36] * 6
    out = economy(weeks)
    assert out["value"] == 1.36
    assert out["trend"]["direction"] == "unknown"
    assert out["trend"]["change"] is None
    assert out["trend"]["checks"][0] is None


def test_exactly_three_valued_weeks_in_every_window_serve_a_real_direction():
    # Values at even indices only: 1.30 at 0, 2, 4, 6 and 1.40 at 8, 10, 12, so every six-week span
    # holds exactly three. window(W0) = 8..13 -> 1.40 x3; window(W-1) = 7..12 -> 1.40 x3;
    # window(W-2) = 6..11 -> 1.30, 1.40, 1.40, median 1.40. prior(W0) = 2..7, prior(W-1) = 1..6,
    # prior(W-2) = 0..5 -> 1.30 x3 each.
    weeks = [(1.30 if i < 8 else 1.40) if i % 2 == 0 else N for i in range(14)]
    out = economy(weeks)
    assert out["weeks_valued"] == 3
    assert out["confidence"] == "low"
    assert out["value"] == 1.40
    assert _delta(1.40, 1.30) == 0.1
    assert out["trend"] == {"direction": "improving", "change": 0.1, "checks": [0.1, 0.1, 0.1]}


def test_a_zero_delta_is_served_as_positive_zero():
    # Priors at 1.300000000001 against levels at 1.30: round(-1e-12, 9) is -0.0, served as 0.0.
    assert math.copysign(1.0, _delta(1.30, 1.300000000001)) == -1.0
    out = economy([1.300000000001] * 6 + [1.30] * 8)
    checks = out["trend"]["checks"]
    assert checks == [0.0, 0.0, 0.0]
    assert all(math.copysign(1.0, c) == 1.0 for c in checks)
    assert math.copysign(1.0, out["trend"]["change"]) == 1.0
    assert out["trend"]["direction"] == "stable"


def test_all_weeks_none_are_too_few_weeks():
    out = economy([None] * 14)
    assert out["unavailable"] == "too_few_weeks"
    assert out["weeks_valued"] == 0
    assert out["value"] is None
    assert out["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}


def test_zero_and_negative_ef_are_taken_as_values():
    out = economy(_weeks([], [0.0, -1.0, 0.0, N, N, N]))
    assert out["weeks_valued"] == 3
    assert out["value"] == 0.0
    assert out["unavailable"] is None


# --- AC7: finiteness -----------------------------------------------------------------------


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("index", [0, 5, 9, 13])
def test_ac7_a_nan_week_is_estimate_not_finite(bad, index):
    # statistics.median([nan]*3 + [1.0]*8) == 1.0: a NaN must be screened before any median.
    weeks = [1.0] * 14
    weeks[index] = bad
    out = economy(weeks)
    assert out["unavailable"] == running_economy.ESTIMATE_NOT_FINITE == "estimate_not_finite"
    assert out["value"] is None
    assert out["confidence"] is None
    assert out["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}
    assert out["weeks"][index] is bad or math.isnan(out["weeks"][index])
    assert out["weeks"][:index] == weeks[:index]


def test_ac7_an_overflowing_median_is_estimate_not_finite():
    # Sorted window(W0) is 1.0, 1.7e308, 1.7e308, 1.7e308: the median averages two 1.7e308 -> inf.
    weeks = _weeks([], [1.0, 1.7e308, 1.7e308, 1.7e308, N, N])
    out = economy(weeks)
    assert out["unavailable"] == "estimate_not_finite"
    assert out["value"] is None
    assert out["weeks"] == weeks


def test_an_overflowing_delta_is_estimate_not_finite():
    # Levels 1.7e308 against priors -1.7e308: each level is finite, the difference is not.
    weeks = [-1.7e308] * 6 + [1.7e308] * 8
    out = economy(weeks)
    assert out["unavailable"] == "estimate_not_finite"
    assert out["value"] is None


# --- the input shape -----------------------------------------------------------------------


@pytest.mark.parametrize("length", [0, 13, 15])
def test_the_window_must_be_14_weeks(length):
    assert running_economy.READ_WEEKS == 14
    with pytest.raises(ValueError):
        economy([1.3] * length)


@pytest.mark.parametrize("bad", [True, False, "1.3"])
def test_a_week_that_is_not_a_number_is_a_value_error(bad):
    weeks = [1.3] * 14
    weeks[4] = bad
    with pytest.raises(ValueError):
        economy(weeks)


def test_the_weeks_are_served_oldest_first():
    weeks = [1.0 + i / 100 for i in range(14)]
    out = economy(weeks)
    assert out["weeks"] == weeks
    assert out["weeks"] is not weeks
    # Index 13 is W0: the level is the median of the last six values (1.08 .. 1.13).
    assert abs(out["value"] - 1.105) <= 1e-12
    assert sorted(out) == ["confidence", "trend", "unavailable", "value", "weeks", "weeks_valued"]
