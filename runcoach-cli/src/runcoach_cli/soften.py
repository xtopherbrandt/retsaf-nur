"""Amber's softened workout: the 40% cut on Garmin's copy, and whether today's workout is hard.

Pure: no I/O, no Garmin client. The cut is the soften register row (owner ruling R3, 2026-12-18):
amber keeps 60% of the work, even below send's knob ranges (never clamped to them).
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from runcoach_cli.garmin_workout import _mss

# Soften register row (R3): keep 60% of the work; a VO2max session keeps at least 2 reps.
SOFTEN_FACTOR: float = 0.6
MIN_REPS: int = 2

# R9: a non-runcoach workout is easy when its lowercased name contains one of these.
EASY_WORDS: tuple[str, ...] = ("easy", "recovery", "stride")

_WORK_STEP_TYPE_ID = 3


# AC-9: the softened knobs, name and Garmin copy amber offers.
def soften_knobs(shape: str, knobs: dict[str, int]) -> dict[str, int]:
    """Tempo work time -> 60% rounded down to the whole minute; VO2max reps -> 60%, at least 2.

    Integer arithmetic (x * 6 // 10), so float error in 0.6 never drops a minute or a rep.
    """
    out = dict(knobs)
    if shape == "tempo":
        out["work_s"] = int(knobs["work_s"]) * 6 // 10 // 60 * 60
    elif shape == "vo2max":
        out["reps"] = max(MIN_REPS, int(knobs["reps"]) * 6 // 10)
    else:
        raise ValueError(f"unknown shape: {shape}")
    return out


def softened_name(shape: str, knobs: dict[str, int]) -> str:
    """The name garmin_workout.workout_name gives the same workout sent at these knobs."""
    if shape == "tempo":
        return f"runcoach Tempo {_mss(knobs['work_s'])}"
    if shape == "vo2max":
        return f"runcoach VO2max {knobs['reps']}x{_mss(knobs['rep_s'])}"
    raise ValueError(f"unknown shape: {shape}")


def _is_work(step: dict[str, Any]) -> bool:
    return (step.get("stepType") or {}).get("stepTypeId") == _WORK_STEP_TYPE_ID


def _step_seconds(step: dict[str, Any]) -> float:
    """A step's time as to_garmin sums it: a repeat group is its children times its iterations."""
    if step.get("type") == "RepeatGroupDTO":
        children = sum(_step_seconds(c) for c in step.get("workoutSteps") or [])
        return children * step["numberOfIterations"]
    return step.get("endConditionValue") or 0


def soften_copy(copy: dict[str, Any], shape: str, knobs: dict[str, int]) -> dict[str, Any]:
    """Garmin's copy with only the work length, the estimated duration and the name changed."""
    out = deepcopy(copy)
    segments = out.get("workoutSegments") or []
    top = [s for seg in segments for s in seg.get("workoutSteps") or []]
    if shape == "tempo":
        work = [s for s in top if _is_work(s)]
        if len(work) != 1:
            raise ValueError(f"tempo copy has {len(work)} top-level work steps")
        work[0]["endConditionValue"] = knobs["work_s"]
    elif shape == "vo2max":
        groups = [s for s in top if s.get("type") == "RepeatGroupDTO"]
        if len(groups) != 1:
            raise ValueError(f"vo2max copy has {len(groups)} repeat groups")
        groups[0]["numberOfIterations"] = knobs["reps"]
        groups[0]["endConditionValue"] = knobs["reps"]
    else:
        raise ValueError(f"unknown shape: {shape}")
    out["estimatedDurationInSecs"] = float(sum(_step_seconds(s) for s in top))
    out["workoutName"] = softened_name(shape, knobs)
    return out


# AC-6: "today's workout is hard" in the amber recovery-time arm.
def workout_is_hard(name: str) -> bool:
    """R5e: a runcoach workout is hard; any other is hard unless its name holds an EASY_WORDS word."""
    if name.startswith("runcoach"):
        return True
    lowered = name.lower()
    return not any(word in lowered for word in EASY_WORDS)
