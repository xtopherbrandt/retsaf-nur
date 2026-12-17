"""The ``/paces`` operation in ``contracts/openapi.yaml`` against the served route (F044, the contract
half).

``check_drift.py`` compares paths, methods, success codes and required parameters only, so the
response is checked here: ``GET /paces`` bodies on one isolated store, read three times as it is
seeded (neither anchor; a race line and no threshold; every anchor with a goal and Garmin Coach
targets), each validate against the contract's ``PacesResponse`` with
``tests/support/contract_validate.py``, an oracle the route did not write. Each body and each of its
rows and anchors carries exactly the contract's properties.

The store and clock come from ``support/paces_seed.py`` (loaded by path, as the other
``tests/support`` modules are: the suite runs under ``--import-mode=importlib``), under the autouse
isolated store.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api.main import app

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "openapi.yaml"
HERE = Path(__file__).parent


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
# The marathon a week before the half, so the two are distinct sessions in one store.
MARATHON = (seed.MARATHON[0] - timedelta(days=7), *seed.MARATHON[1:])


@pytest.fixture(scope="module")
def contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def _schema(contract: dict, name: str) -> dict:
    return contract["components"]["schemas"][name]


def test_paces_operation_is_implemented(contract: dict) -> None:
    """``GET /paces`` is ``implemented`` in the contract, with the served operation id, tag, no
    parameters, the served success status and ``PacesResponse`` as its body, and the 500 the route
    declares."""
    op = contract["paths"]["/paces"]["get"]
    built = app.openapi()["paths"]["/paces"]["get"]
    print(f"  GET /paces: readiness {op['x-readiness']}, responses {sorted(op['responses'])}")
    assert op["x-readiness"] == "implemented"
    assert op["operationId"] == built["operationId"] == "getPaces"
    assert op["tags"] == built["tags"] == ["State & Metrics"]
    assert "parameters" not in op and "parameters" not in built
    success = sorted(code for code in op["responses"] if code.startswith("2"))
    assert success == sorted(code for code in built["responses"] if code.startswith("2")) == ["200"]
    assert set(op["responses"]) == set(built["responses"]) == {"200", "500"}
    assert op["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PacesResponse"
    }


def _check(contract: dict, body: dict, label: str) -> None:
    errors = contract_validate.validate(contract, {"$ref": "#/components/schemas/PacesResponse"}, body)
    print(f"  {label}: {errors or 'valid'}")
    assert errors == [], (label, errors)
    assert set(body) == set(_schema(contract, "PacesResponse")["properties"]), sorted(body)
    for row in body["types"]:
        assert set(row) == set(_schema(contract, "PaceTypeRow")["properties"]), sorted(row)
    for anchor in body["anchors"]:
        assert set(anchor) == set(_schema(contract, "PaceAnchor")["properties"]), sorted(anchor)
    for zone in body["zones"]:
        assert set(zone) == set(_schema(contract, "PaceZone")["properties"]), sorted(zone)


def test_get_paces_validates(contract: dict, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Served bodies validate against ``PacesResponse``: with neither anchor (zones empty, every
    anchor null), with a race line and no threshold (a marathon alone), and with every anchor, a
    goal and Garmin Coach targets (the half added)."""
    seed.install(isolated_data_dir, monkeypatch)
    with TestClient(app) as client:
        neither = seed.paces(client)
        seed.races(client, MARATHON)
        no_threshold = seed.paces(client)
        seed.races(client, seed.HALF)
        seed.garmin_workouts()
        seed.put_goal(client, 10000.0, "2027-04-11", 2400.0)
        every = seed.paces(client)

    assert neither["zones"] == [] and all(a["value_s_per_km"] is None for a in neither["anchors"])
    no_threshold_anchors = seed.anchors(no_threshold)
    assert no_threshold["zones"] == [] and no_threshold_anchors["threshold_pace"]["value_s_per_km"] is None
    assert no_threshold_anchors["race_line"]["value_s_per_km"] is not None
    every_anchors = seed.anchors(every)
    assert len(every["zones"]) == 3 and all(a["value_s_per_km"] is not None for a in every["anchors"])
    assert sorted(every_anchors) == ["goal_race_pace", "race_line", "threshold_pace"]
    assert any(row["garmin"] is not None for row in every["types"])
    assert any(a["source_race"] is not None for a in every["anchors"])

    for label, body in (("neither anchor", neither), ("no threshold", no_threshold), ("every anchor", every)):
        _check(contract, body, label)
