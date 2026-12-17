"""The 1 mm/s line is exact: a difference of exactly 0.001 m/s is never over it, 0.0011 always is.

@AC-1 @unit: one table over pace pairs whose float sums land either side of 0.001.
"""

from __future__ import annotations

from typing import Any

import pytest
from runcoach_cli.garmin_workout import difference
from runcoach_cli.resend_rules import moved

# Pairs (slow end, fast end) in m/s; the last is built from a s/km pace as the app builds it.
_PAIRS = [
    (3.7, 4.0),
    (3.75, 3.98),
    (1000 / 266.2, 1000 / 250.7),
    (3.7572745061372634, 3.9886318),
]


def _workout(one: float, two: float) -> dict[str, Any]:
    step = {
        "type": "ExecutableStepDTO",
        "stepOrder": 2,
        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
        "endConditionValue": 1200.0,
        "targetType": {"workoutTargetTypeId": 6},
        "targetValueOne": one,
        "targetValueTwo": two,
    }
    return {"workoutSegments": [{"workoutSteps": [step]}]}


@pytest.mark.parametrize(("one", "two"), _PAIRS)
@pytest.mark.parametrize(("delta", "over"), [(0.001, False), (0.0011, True)])
@pytest.mark.parametrize("end", ["one", "two", "both"])
def test_one_millimetre_is_not_over_the_line(
    one: float, two: float, delta: float, over: bool, end: str
) -> None:
    # AC-1: exactly 1 mm/s is not moved and is no read-back mismatch; 1.1 mm/s is both.
    new_one = one + delta if end in ("one", "both") else one
    new_two = two + delta if end in ("two", "both") else two
    assert moved([(one, two)], [(new_one, new_two)]) is over
    assert (difference(_workout(one, two), _workout(new_one, new_two)) is not None) is over


def test_garmin_seven_digit_storage_does_not_differ() -> None:
    # Garmin stores 7 significant digits; the read-back of a sent float still matches.
    sent = _workout(3.7572745061372634, 3.9886318120612437)
    stored = _workout(3.7572745, 3.988632)
    assert difference(sent, stored) is None
