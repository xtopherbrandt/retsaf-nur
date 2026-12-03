"""Which b converts a race to its 60-minute pace (F043 AC6; reference section 2 item 3, R7 and R8).

``threshold_pace.choose_b`` takes the endurance exponent's ``riegel_b.RiegelEstimate`` and returns
``(b, b_source, b_fallback_reason)``: today's fitted b when it is available, finite, not the
population default, at least 1 and labelled ``medium`` or ``high``; otherwise the population b
(``riegel_b.POPULATION_B``, 1.06) with the first reason that applies, in the order
``b_unavailable``, ``population_default``, ``below_one``, ``low_confidence``.

Every entry here is built with ``dataclasses.replace`` on one real ``riegel_b.estimate`` result, so
the tests read the dataclass the routes hold, never a hand-rolled dict. The oracles (1.06, the four
reasons, 255.398 s/km for AC1's race) are F043's literals, written before the function.
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from runcoach_api.metrics import riegel_b, threshold_pace
from runcoach_api.metrics.threshold_pace import choose_b

AS_OF = datetime(2026, 6, 1, 7, 0, tzinfo=UTC)
TOL = 0.001

# One real estimate: with no races it is the population default (value 1.06, ``low``).
BASE = riegel_b.estimate([], AS_OF, None)


def _fitted(value: float | None, confidence: str | None) -> riegel_b.RiegelEstimate:
    """A fitted entry: not the population default, available, ``below_one`` as the fit sets it."""
    below = value is not None and isinstance(value, float) and math.isfinite(value) and value < 1
    return replace(
        BASE,
        value=value,
        confidence=confidence,
        provisional=False,
        population_default=False,
        below_one=below,
        unavailable=None,
    )


def _unavailable(value: float | None = None) -> riegel_b.RiegelEstimate:
    return replace(
        BASE,
        value=value,
        interval_low=None,
        interval_high=None,
        error=None,
        t_multiplier=None,
        confidence=None,
        provisional=False,
        population_default=False,
        below_one=False,
        unavailable="no_races",
    )


def _assert_fallback(result: tuple, reason: str) -> None:
    b, source, why = result
    assert b == riegel_b.POPULATION_B
    assert source == "population"
    assert why == reason


def test_base_is_a_real_population_default() -> None:
    print("BASE:", BASE.value, BASE.confidence, BASE.population_default, BASE.unavailable)
    assert BASE.population_default is True and BASE.value == riegel_b.POPULATION_B
    assert BASE.confidence == "low" and BASE.unavailable is None


def test_ac6_unavailable_falls_back() -> None:
    _assert_fallback(choose_b(None), "b_unavailable")
    _assert_fallback(choose_b(_unavailable()), "b_unavailable")
    assert choose_b(None) == (1.06, "population", "b_unavailable")


def test_ac6_population_default_falls_back() -> None:
    _assert_fallback(choose_b(BASE), "population_default")
    # A population entry is also ``low``; the population reason comes first.
    _assert_fallback(choose_b(replace(BASE, confidence="medium")), "population_default")


def test_ac6_below_one_falls_back() -> None:
    _assert_fallback(choose_b(_fitted(0.97, "medium")), "below_one")
    _assert_fallback(choose_b(_fitted(0.97, "low")), "below_one")
    _assert_fallback(choose_b(_fitted(0.97, "high")), "below_one")
    # The value decides, even when the flag was not set.
    _assert_fallback(choose_b(replace(_fitted(0.97, "medium"), below_one=False)), "below_one")


def test_ac6_low_confidence_falls_back() -> None:
    _assert_fallback(choose_b(_fitted(1.0391, "low")), "low_confidence")
    _assert_fallback(choose_b(_fitted(1.0391, None)), "low_confidence")


def test_ac6_fitted_medium_is_used() -> None:
    assert choose_b(_fitted(1.0391, "medium")) == (1.0391, "fitted", None)
    assert choose_b(_fitted(1.0391, "high")) == (1.0391, "fitted", None)
    # Exactly 1 is not below one.
    assert choose_b(_fitted(1.0, "high")) == (1.0, "fitted", None)


def _ac1_race() -> dict:
    return {
        "session_id": "a",
        "start_time": AS_OF.isoformat(),
        "sport": "running",
        "kind": "race",
        "timer_time_s": 1200,
        "duration_s": 1200,
        "quality_flags": [],
        "gap_avg_pace_s_per_km": 240.0,
        "gap_coverage": 1.0,
        "gps_degraded_fraction": 0.0,
    }


def test_ac6_fallback_converts_at_255_398() -> None:
    entries = (
        (None, "b_unavailable"),
        (_unavailable(), "b_unavailable"),
        (BASE, "population_default"),
        (_fitted(0.97, "low"), "below_one"),
        (_fitted(1.0391, "low"), "low_confidence"),
    )
    for entry, reason in entries:
        b, source, why = choose_b(entry)
        assert (source, why) == ("population", reason)
        result = threshold_pace.estimate([_ac1_race()], AS_OF, b)
        print(reason, b, result.value)
        assert abs(result.efforts[0].held_pace_s_per_km - 255.398) <= TOL
        assert abs(result.value - 255.398) <= TOL
    b, source, why = choose_b(_fitted(1.0391, "medium"))
    fitted = threshold_pace.estimate([_ac1_race()], AS_OF, b)
    assert (source, why) == ("fitted", None)
    assert abs(fitted.value - 250.129) <= TOL


def test_reason_order_is_unavailable_population_below_one_low() -> None:
    # A population entry at 0.97 and ``low`` reads the population reason, not below_one or low.
    population_low = replace(BASE, value=0.97, below_one=True, confidence="low")
    _assert_fallback(choose_b(population_low), "population_default")
    # An unavailable entry carrying a value reads b_unavailable before anything else.
    _assert_fallback(choose_b(_unavailable(0.5)), "b_unavailable")
    _assert_fallback(choose_b(replace(_unavailable(0.5), population_default=True)), "b_unavailable")
    # below_one comes before low_confidence.
    _assert_fallback(choose_b(_fitted(0.5, "low")), "below_one")


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, None])
def test_non_finite_or_null_value_is_unavailable(value: float | None) -> None:
    entry = replace(_fitted(1.0391, "high"), value=value)
    _assert_fallback(choose_b(entry), "b_unavailable")
    _assert_fallback(choose_b(replace(entry, population_default=True)), "b_unavailable")


def test_choose_b_reads_the_population_b_constant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(riegel_b, "POPULATION_B", 1.07)
    assert choose_b(None)[0] == 1.07
