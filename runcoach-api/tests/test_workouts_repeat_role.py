"""The vo2max repeat node carries a role the served ``ShapeStep`` accepts (``work``)."""

from __future__ import annotations

from runcoach_api.metrics.paces import Paces, Row
from runcoach_api.metrics.workouts import Knobs, Step, resolve_shape
from runcoach_api.schemas import ShapeStep


def _row() -> Row:
    return Row(
        type="vo2max_intervals",
        anchor_type="race_line",
        relative=None,
        fast_s_per_km=220.0,
        slow_s_per_km=230.0,
        faster_than_s_per_km=None,
        rpe=None,
        confidence="medium",
        band_pct=2,
        status="ok",
        reason=None,
        garmin=None,
    )


def _node(step: Step, anchor_type: str) -> dict:
    target = None
    if step.fast_s_per_km is not None and step.slow_s_per_km is not None:
        target = {"fast_s_per_km": step.fast_s_per_km, "slow_s_per_km": step.slow_s_per_km}
    return {
        "role": step.role,
        "quantity": None if step.seconds is None else {"kind": "time", "value": step.seconds},
        "repeat": step.repeat,
        "children": [_node(child, anchor_type) for child in step.children],
        "intensity": (
            None
            if step.row is None
            else {"anchor_type": anchor_type, "row": step.row, "resolved_target": target}
        ),
    }


def test_vo2max_nodes_build_shape_steps_with_a_work_repeat_node() -> None:
    shape = resolve_shape("vo2max", Knobs(), Paces(zones=(), rows=(_row(),)))
    built = [ShapeStep.model_validate(_node(step, "race_line")) for step in shape.steps]
    repeat = built[1]
    assert repeat.repeat == 5 and len(repeat.children) == 2
    assert repeat.role == "work"
    assert [c.role for c in repeat.children] == ["work", "recovery"]
