"""``difference`` names every field as ``<read back> vs <sent>``."""

from __future__ import annotations

from typing import Any

import pytest
from runcoach_cli.garmin_workout import difference


def _step(**over: Any) -> dict[str, Any]:
    step: dict[str, Any] = {
        "type": "ExecutableStepDTO",
        "stepOrder": 2,
        "stepType": {"stepTypeId": 3, "stepTypeKey": "interval"},
        "endConditionValue": 1200.0,
        "targetType": {"workoutTargetTypeId": 6},
        "targetValueOne": 3.7572,
        "targetValueTwo": 3.9,
    }
    step.update(over)
    return step


def _workout(step: dict[str, Any]) -> dict[str, Any]:
    return {"workoutSegments": [{"workoutSteps": [step]}]}


@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"stepType": {"stepTypeId": 4, "stepTypeKey": "interval"}}, "stepType 4 vs 3"),
        ({"endConditionValue": 1260.0}, "endConditionValue 1260.0 vs 1200.0"),
        ({"targetType": {"workoutTargetTypeId": 1}}, "targetType 1 vs 6"),
        ({"targetValueOne": 3.7552}, "targetValueOne 3.7552 vs 3.7572"),
        ({"targetValueTwo": 3.95}, "targetValueTwo 3.95 vs 3.9"),
    ],
)
def test_difference_puts_the_read_back_value_first(over: dict[str, Any], expected: str) -> None:
    sentence = difference(_workout(_step()), _workout(_step(**over)))
    assert sentence is not None and sentence.endswith(expected), sentence


def test_difference_puts_the_read_back_step_count_first() -> None:
    read = {"workoutSegments": [{"workoutSteps": [_step(), _step(stepOrder=3)]}]}
    assert difference(_workout(_step()), read) == "step count 2 vs 1"
