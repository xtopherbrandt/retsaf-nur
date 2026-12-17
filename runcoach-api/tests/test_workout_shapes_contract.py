"""The ``/workouts/shapes/{name}`` operation in ``contracts/openapi.yaml`` against the served route
(F045, the contract half).

``check_drift.py`` compares paths, methods, success codes and required parameters only, so the
operation's parameters and responses and the response body are checked here. Bodies are read from
one isolated store as it is seeded (no race: the tempo shape is ``unavailable``; the half both
anchors rest on: tempo and vo2max ``ok``, the vo2max one with its repeat node) and each validates
against the contract's ``WorkoutShapeResponse`` with ``tests/support/contract_validate.py``, an
oracle the route did not write. Each body, knob set and step node carries exactly the contract's
properties.

The store and clock come from ``support/paces_seed.py`` (loaded by path, as the other
``tests/support`` modules are: the suite runs under ``--import-mode=importlib``), under the autouse
isolated store.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api.main import app

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "openapi.yaml"
HERE = Path(__file__).parent
PATH = "/workouts/shapes/{name}"
NOW = datetime(2026, 12, 17, 20, 0, tzinfo=UTC)  # 12:00 in Vancouver


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


contract_validate = _load_by_path("contract_validate", HERE / "support" / "contract_validate.py")
seed = _load_by_path("paces_seed", HERE / "support" / "paces_seed.py")


@pytest.fixture(scope="module")
def contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def _schema(contract: dict, name: str) -> dict:
    return contract["components"]["schemas"][name]


def test_workout_shape_operation_is_implemented(contract: dict) -> None:
    """``GET /workouts/shapes/{name}`` is ``implemented`` in the contract, with the served operation
    id and tag, the path name and the five optional queries the route accepts, the served success
    status, ``WorkoutShapeResponse`` as its body, and the 404, 422 and 500 the route declares."""
    op = contract["paths"][PATH]["get"]
    built = app.openapi()["paths"][PATH]["get"]
    print(f"  GET {PATH}: readiness {op['x-readiness']}, responses {sorted(op['responses'])}")
    assert op["x-readiness"] == "implemented"
    assert op["operationId"] == built["operationId"] == "getWorkoutShape"
    assert op["tags"] == built["tags"] == ["Workouts"]
    params = {(p["name"], p["in"], p.get("required", False)) for p in op["parameters"]}
    served = {(p["name"], p["in"], p.get("required", False)) for p in built["parameters"]}
    assert params == served == {
        ("name", "path", True),
        ("work_s", "query", False),
        ("reps", "query", False),
        ("rep_s", "query", False),
        ("recovery_s", "query", False),
        ("date", "query", False),
    }
    success = sorted(code for code in op["responses"] if code.startswith("2"))
    assert success == sorted(code for code in built["responses"] if code.startswith("2")) == ["200"]
    assert set(op["responses"]) == set(built["responses"]) == {"200", "404", "422", "500"}
    assert op["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/WorkoutShapeResponse"
    }


def _check_step(contract: dict, step: dict) -> None:
    assert set(step) == set(_schema(contract, "ShapeStep")["properties"]), sorted(step)
    if step["intensity"] is not None:
        assert set(step["intensity"]) == set(_schema(contract, "ShapeIntensity")["properties"])
    for child in step["children"]:
        _check_step(contract, child)


def _check(contract: dict, body: dict, label: str) -> None:
    errors = contract_validate.validate(contract, {"$ref": "#/components/schemas/WorkoutShapeResponse"}, body)
    print(f"  {label}: {errors or 'valid'}")
    assert errors == [], (label, errors)
    assert set(body) == set(_schema(contract, "WorkoutShapeResponse")["properties"]), sorted(body)
    assert set(body["knobs"]) == set(_schema(contract, "ShapeKnobs")["properties"]), sorted(body["knobs"])
    for step in body["steps"]:
        _check_step(contract, step)


def test_get_workout_shape_validates(
    contract: dict, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Served bodies validate against ``WorkoutShapeResponse``: tempo with no race stored
    (``unavailable``, no threshold), then tempo and vo2max on the half (``ok``, the vo2max body with
    its repeat node holding work and recovery children)."""
    seed.install(isolated_data_dir, monkeypatch, now=NOW)
    with TestClient(app) as client:
        unavailable = client.get("/workouts/shapes/tempo")
        seed.races(client, seed.HALF)
        tempo = client.get("/workouts/shapes/tempo")
        vo2max = client.get("/workouts/shapes/vo2max", params={"date": "2026-12-18"})
    assert [r.status_code for r in (unavailable, tempo, vo2max)] == [200, 200, 200]
    unavailable, tempo, vo2max = unavailable.json(), tempo.json(), vo2max.json()

    assert unavailable["status"] == "unavailable" and unavailable["reason"] == "no_threshold", unavailable
    assert tempo["status"] == "ok" and tempo["steps"][1]["intensity"]["resolved_target"] is not None
    assert vo2max["status"] == "ok" and vo2max["date"] == "2026-12-18"
    repeat = vo2max["steps"][1]
    assert repeat["repeat"] == 5 and repeat["quantity"] is None and repeat["intensity"] is None
    assert [child["role"] for child in repeat["children"]] == ["work", "recovery"]

    for label, body in (("unavailable", unavailable), ("tempo", tempo), ("vo2max", vo2max)):
        _check(contract, body, label)
