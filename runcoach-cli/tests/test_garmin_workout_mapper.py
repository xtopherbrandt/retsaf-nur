"""The shape body -> Garmin workout JSON mapping against a hand-built oracle (F045 AC-6).

The shape bodies are the JSON fixtures under ``fixtures/workout_shapes/`` (what ``GET
/workouts/shapes/{name}`` serves on the paces seed store: the half of 20 786.39 m in 5496.5 s on
2026-11-29, today 2026-12-17). The expected JSON comes from ``support/garmin_workout_oracle.py``,
typed in from the spec and ``1000 / s_per_km`` of the served floats, never from
``garmin_workout.py``. Each target end is pinned on its own before the whole workout is compared,
so a swap of the ends or a rounding fails by name (project-garmin-writes rule 5).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from runcoach_cli import garmin_workout

HERE = Path(__file__).parent
SHAPES = HERE / "fixtures" / "workout_shapes"


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


oracle = _load_by_path("garmin_workout_oracle", HERE / "support" / "garmin_workout_oracle.py")


def _shape(name: str) -> dict:
    return json.loads((SHAPES / f"{name}.json").read_text(encoding="utf-8"))


def _work_target(body: dict) -> dict:
    """The served ``resolved_target`` of the first work leaf, repeats opened."""
    for node in body["steps"]:
        for leaf in [node, *node["children"]]:
            if leaf["role"] == "work" and leaf["intensity"] is not None:
                return leaf["intensity"]["resolved_target"]
    raise AssertionError("no work leaf with a target")


def test_ac6_tempo_json_equals_oracle() -> None:
    # AC-6: `runcoach Tempo 20:00`, value one 1000 / served slow (about 3.7572 m/s), value two
    # 1000 / served fast (about 3.9896 m/s), unrounded, each end pinned separately.
    body = _shape("tempo")
    target = _work_target(body)
    expected = oracle.tempo(target["fast_s_per_km"], target["slow_s_per_km"], body["anchors_line"])
    got = garmin_workout.to_garmin(body)
    print("tempo work step", oracle.work_steps(got))
    [work] = oracle.work_steps(got)
    assert work["targetValueOne"] == 1000 / target["slow_s_per_km"], (
        "AC-6 value one is 1000 / slow, unrounded"
    )
    assert work["targetValueTwo"] == 1000 / target["fast_s_per_km"], (
        "AC-6 value two is 1000 / fast, unrounded"
    )
    assert work["targetValueTwo"] > work["targetValueOne"], "AC-6 value one is the slower end"
    assert abs(work["targetValueOne"] - 3.7572) < 0.0001 and abs(work["targetValueTwo"] - 3.9896) < 0.0001, (
        work
    )
    assert got["workoutName"] == "runcoach Tempo 20:00"
    assert got == expected


def test_ac6_vo2max_json_equals_oracle() -> None:
    # AC-6 (VO2max form, AC-2's shape): `runcoach VO2max 5x3:00`, a repeat of 5 x (work 180 s at the
    # VO2max range, recovery 120 s no target), each end pinned separately.
    body = _shape("vo2max")
    target = _work_target(body)
    expected = oracle.vo2max(target["fast_s_per_km"], target["slow_s_per_km"], body["anchors_line"])
    got = garmin_workout.to_garmin(body)
    print("vo2max work step", oracle.work_steps(got))
    [work] = oracle.work_steps(got)
    assert work["targetValueOne"] == 1000 / target["slow_s_per_km"], "value one is 1000 / slow, unrounded"
    assert work["targetValueTwo"] == 1000 / target["fast_s_per_km"], "value two is 1000 / fast, unrounded"
    assert work["targetValueTwo"] > work["targetValueOne"], "value one is the slower end"
    assert (
        abs(work["targetValueOne"] - 1000 / 250.65) < 0.0005
        and abs(work["targetValueTwo"] - 1000 / 226.8) < 0.0005
    )
    assert got["workoutName"] == "runcoach VO2max 5x3:00"
    assert got == expected
