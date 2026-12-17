"""The Garmin workout JSON a runcoach shape must upload as, built by hand (F045 AC-6).

Written from the spec, not from ``runcoach_cli.garmin_workout``: the structure is the stored Garmin
Coach Tempo Run's (warm-up and cool-down open, the work step with a pace range) and the VO2 Max
workout's (a repeat of work and recovery), in the form of ``garminconnect/workout.py`` (step types
warmup 1, cooldown 2, interval 3, recovery 4, repeat 6; end condition time 2, iterations 7; target
no.target 1, pace.zone 6). Each pace target is m/s typed in here as ``1000 / s_per_km`` of the
served float, unrounded, with value one the slower end (the F045-F046 reference, "Garmin JSON
mapping"). This module imports nothing from ``runcoach_cli``.

Loaded by path (the suite runs under ``--import-mode=importlib``).
"""

from __future__ import annotations

from typing import Any

RUNNING = {"sportTypeId": 1, "sportTypeKey": "running"}


def mps(s_per_km: float) -> float:
    """A pace in s/km as Garmin's speed in m/s."""
    return 1000 / s_per_km


def _time_step(order: int, type_id: int, type_key: str, seconds: float) -> dict[str, Any]:
    return {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "stepType": {"stepTypeId": type_id, "stepTypeKey": type_key},
        "endCondition": {"conditionTypeId": 2, "conditionTypeKey": "time"},
        "endConditionValue": seconds,
        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target"},
    }


def _work_step(order: int, seconds: float, fast_s_per_km: float, slow_s_per_km: float) -> dict[str, Any]:
    step = _time_step(order, 3, "interval", seconds)
    step["targetType"] = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone"}
    step["targetValueOne"] = mps(slow_s_per_km)
    step["targetValueTwo"] = mps(fast_s_per_km)
    return step


def _workout(name: str, description: str, total_s: float, steps: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "workoutName": name,
        "description": description,
        "sportType": dict(RUNNING),
        "estimatedDurationInSecs": total_s,
        "workoutSegments": [{"segmentOrder": 1, "sportType": dict(RUNNING), "workoutSteps": steps}],
    }


def tempo(
    fast_s_per_km: float, slow_s_per_km: float, anchors_line: str, work_s: int = 1200
) -> dict[str, Any]:
    """``runcoach Tempo M:SS``: warm-up 15:00 open, work ``work_s`` at the tempo range, cool-down 15:00."""
    minutes, seconds = divmod(work_s, 60)
    return _workout(
        f"runcoach Tempo {minutes}:{seconds:02d}",
        anchors_line,
        900 + work_s + 900,
        [
            _time_step(1, 1, "warmup", 900.0),
            _work_step(2, float(work_s), fast_s_per_km, slow_s_per_km),
            _time_step(3, 2, "cooldown", 900.0),
        ],
    )


def vo2max(
    fast_s_per_km: float,
    slow_s_per_km: float,
    anchors_line: str,
    reps: int = 5,
    rep_s: int = 180,
    recovery_s: int = 120,
) -> dict[str, Any]:
    """``runcoach VO2max NxM:SS``: warm-up 10:00, ``reps`` x (work ``rep_s`` at the VO2max range,
    recovery ``recovery_s`` open), cool-down 10:00."""
    minutes, seconds = divmod(rep_s, 60)
    repeat = {
        "type": "RepeatGroupDTO",
        "stepOrder": 2,
        "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
        "numberOfIterations": reps,
        "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations"},
        "endConditionValue": reps,
        "smartRepeat": False,
        "workoutSteps": [
            _work_step(3, float(rep_s), fast_s_per_km, slow_s_per_km),
            _time_step(4, 4, "recovery", float(recovery_s)),
        ],
    }
    return _workout(
        f"runcoach VO2max {reps}x{minutes}:{seconds:02d}",
        anchors_line,
        600 + reps * (rep_s + recovery_s) + 600,
        [_time_step(1, 1, "warmup", 600.0), repeat, _time_step(5, 2, "cooldown", 600.0)],
    )


def work_steps(workout: dict[str, Any]) -> list[dict[str, Any]]:
    """Every interval step of ``workout``, repeats opened, in document order."""
    found: list[dict[str, Any]] = []

    def walk(steps: list[dict[str, Any]]) -> None:
        for step in steps:
            if step.get("stepType", {}).get("stepTypeId") == 3:
                found.append(step)
            walk(step.get("workoutSteps") or [])

    for segment in workout.get("workoutSegments") or []:
        walk(segment.get("workoutSteps") or [])
    return found
