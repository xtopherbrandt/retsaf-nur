"""Shape body (GET /workouts/shapes/{name}) -> Garmin workout JSON, and the read-back compare.

Pure: no I/O, no Garmin client. Targets are m/s with value one the slower end.
"""

from __future__ import annotations

import copy
from typing import Any

# Garmin's stored speed step. captures/F045/test-send.txt (2026-12-17) measured
# `stored_step_mps: 0` (Garmin keeps ~7 significant digits, error <= 1.7e-8 m/s);
# athlete ruling 2026-12-17: "READBACK_TOLERANCE_MPS = 0.001 ... the plan's 1 mm/s kept".
READBACK_TOLERANCE_MPS: float = 0.001

# F046's "moved" threshold (1 mm/s); independent of the capture above.
MOVED_MPS: float = 0.001

_SHAPE_LABEL = {"tempo": "Tempo", "vo2max": "VO2max"}
_STEP_TYPES = {
    "warmup": (1, "warmup"),
    "cooldown": (2, "cooldown"),
    "work": (3, "interval"),
    "recovery": (4, "recovery"),
}
_RUNNING = {"sportTypeId": 1, "sportTypeKey": "running"}
_NO_TARGET = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"}
_PACE_ZONE = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"}


def _mss(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}"


def workout_name(body: dict[str, Any]) -> str:
    """`runcoach Tempo 20:00` / `runcoach VO2max 5x3:00`."""
    label = _SHAPE_LABEL.get(str(body["name"]), str(body["name"]))
    for node in body["steps"]:
        if node.get("repeat") and node.get("children"):
            work = next(c for c in node["children"] if c["role"] == "work")
            return f"runcoach {label} {node['repeat']}x{_mss(work['quantity']['value'])}"
        if node.get("role") == "work":
            return f"runcoach {label} {_mss(node['quantity']['value'])}"
    raise ValueError("shape body has no work step")


def _leaf(node: dict[str, Any], order: int) -> dict[str, Any]:
    type_id, key = _STEP_TYPES[node["role"]]
    if node["quantity"]["kind"] != "time":
        raise ValueError(f"unsupported quantity kind: {node['quantity']['kind']}")
    step: dict[str, Any] = {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "stepType": {"stepTypeId": type_id, "stepTypeKey": key},
        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
        "endConditionValue": node["quantity"]["value"],
        "targetType": dict(_NO_TARGET),
    }
    if node["role"] == "work":
        rt = node["intensity"]["resolved_target"]
        step["targetType"] = dict(_PACE_ZONE)
        step["targetValueOne"] = 1000 / rt["slow_s_per_km"]
        step["targetValueTwo"] = 1000 / rt["fast_s_per_km"]
    return step


def to_garmin(body: dict[str, Any]) -> dict[str, Any]:
    order = 0
    total = 0.0
    steps: list[dict[str, Any]] = []
    for node in body["steps"]:
        order += 1
        if node.get("repeat") and node.get("children"):
            group: dict[str, Any] = {
                "type": "RepeatGroupDTO",
                "stepOrder": order,
                "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
                "numberOfIterations": node["repeat"],
                "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
                "endConditionValue": node["repeat"],
                "smartRepeat": False,
                "workoutSteps": [],
            }
            child_total = 0.0
            for child in node["children"]:
                order += 1
                group["workoutSteps"].append(_leaf(child, order))
                child_total += child["quantity"]["value"]
            total += child_total * node["repeat"]
            steps.append(group)
        else:
            steps.append(_leaf(node, order))
            total += node["quantity"]["value"]
    return {
        "workoutName": workout_name(body),
        "description": body["anchors_line"],
        "sportType": dict(_RUNNING),
        "estimatedDurationInSecs": total,
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": dict(_RUNNING),
            "workoutSteps": steps,
        }],
    }


def _flat(garmin: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def walk(steps: list[dict[str, Any]]) -> None:
        for s in steps:
            out.append(s)
            walk(s.get("workoutSteps") or [])

    for seg in garmin.get("workoutSegments") or []:
        walk(seg.get("workoutSteps") or [])
    return out


def _is_work(step: dict[str, Any]) -> bool:
    return (step.get("stepType") or {}).get("stepTypeId") == 3


def work_targets(garmin: dict[str, Any]) -> list[tuple[float, float]]:
    return [(s["targetValueOne"], s["targetValueTwo"]) for s in _flat(garmin) if _is_work(s)]


def with_targets(garmin: dict[str, Any], targets: list[tuple[float, float]]) -> dict[str, Any]:
    out = copy.deepcopy(garmin)
    work = [s for s in _flat(out) if _is_work(s)]
    if len(work) != len(targets):
        raise ValueError(f"{len(targets)} targets for {len(work)} work steps")
    for step, (one, two) in zip(work, targets):
        step["targetValueOne"], step["targetValueTwo"] = one, two
    return out


def _num_differs(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is not b
    # Rounded to 1e-6 m/s so float noise never puts exactly 1 mm/s over the line.
    return round(abs(float(a) - float(b)), 6) > READBACK_TOLERANCE_MPS


def _secondary_type(step: dict[str, Any]) -> Any:
    type_id = (step.get("secondaryTargetType") or {}).get("workoutTargetTypeId")
    return None if type_id == _NO_TARGET["workoutTargetTypeId"] else type_id


def difference(sent: dict[str, Any], read: dict[str, Any]) -> str | None:
    """None, or a sentence naming the first differing step, each value as ``<read back> vs <sent>``."""
    a, b = _flat(sent), _flat(read)
    if len(a) != len(b):
        return f"step count {len(b)} vs {len(a)}"
    for s, r in zip(a, b):
        label = f"step {s.get('stepOrder')} ({(s.get('stepType') or {}).get('stepTypeKey')})"
        st_s = (s.get("stepType") or {}).get("stepTypeId")
        st_r = (r.get("stepType") or {}).get("stepTypeId")
        if st_s != st_r:
            return f"{label}: stepType {st_r} vs {st_s}"
        ec_s = (s.get("endCondition") or {}).get("conditionTypeId")
        ec_r = (r.get("endCondition") or {}).get("conditionTypeId")
        if ec_s != ec_r:
            return f"{label}: endCondition {ec_r} vs {ec_s}"
        ev_s, ev_r = s.get("endConditionValue"), r.get("endConditionValue")
        if (ev_s is None) != (ev_r is None) or (ev_s is not None and float(ev_s) != float(ev_r)):
            return f"{label}: endConditionValue {ev_r} vs {ev_s}"
        tt_s = (s.get("targetType") or {}).get("workoutTargetTypeId")
        tt_r = (r.get("targetType") or {}).get("workoutTargetTypeId")
        if tt_s != tt_r:
            return f"{label}: targetType {tt_r} vs {tt_s}"
        for key in ("targetValueOne", "targetValueTwo"):
            if _num_differs(s.get(key), r.get(key)):
                return f"{label}: {key} {r.get(key)} vs {s.get(key)}"
        # A secondary target (a heart-rate zone added in Connect) is an edit; absent, null and
        # no.target (1) all mean none.
        st2_s, st2_r = _secondary_type(s), _secondary_type(r)
        if st2_s != st2_r:
            return f"{label}: secondaryTargetType {st2_r} vs {st2_s}"
        for key in ("secondaryTargetValueOne", "secondaryTargetValueTwo"):
            if _num_differs(s.get(key), r.get(key)):
                return f"{label}: {key} {r.get(key)} vs {s.get(key)}"
    return None
