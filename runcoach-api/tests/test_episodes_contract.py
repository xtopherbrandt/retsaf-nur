"""The ``/episodes`` operations in ``contracts/openapi.yaml`` against the served routes (F035 AC10).

``check_drift.py`` compares paths, methods, success codes and required request fields only, so the
operations' tags, readiness and response codes, and the live bodies, are checked here. The six
operations are ``x-readiness: implemented`` under the ``Episodes`` tag, which is in the top-level
tag list; they did not move ``info.version`` (``0.7.0-draft``). ``tests/support/contract_validate.py`` validates
the live ``POST``, ``GET`` and ``PUT`` episode bodies against ``Episode``, the list against
``EpisodeList``, the suggestions over reference section 6's fixture A against
``EpisodeSuggestions``, and three real 422s against the shared ``RequestValidationError``. The
contract writes the episode enums inline where the served document names them as their own
components, so component names are not compared; the enum values are, field by field.

Every test enters the app lifespan under the autouse isolated store, with ``athlete_timezone``
``America/Vancouver`` and the clock frozen through ``main._utcnow``.
"""

from __future__ import annotations

import copy
import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api import main as main_module
from runcoach_api.config import AppConfig
from runcoach_api.main import app

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "openapi.yaml"
HERE = Path(__file__).parent
NOW = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
VALIDATION_422 = {"$ref": "#/components/responses/RequestValidationError"}
# (path, method, operationId, success status, success schema or None, request body schema or None)
OPERATIONS = (
    ("/episodes", "get", "listEpisodes", "200", "EpisodeList", None),
    ("/episodes", "post", "createEpisode", "201", "Episode", "EpisodeInput"),
    ("/episodes/suggestions", "get", "suggestEpisodes", "200", "EpisodeSuggestions", None),
    ("/episodes/{episode_id}", "get", "getEpisode", "200", "Episode", None),
    ("/episodes/{episode_id}", "put", "replaceEpisode", "200", "Episode", "EpisodeInput"),
    ("/episodes/{episode_id}", "delete", "deleteEpisode", "204", None, None),
)
ENUM_FIELDS = ("cause", "body_site", "onset", "dates_from")
AC1_BODY = {
    "first_day": "2021-09-18",
    "rebuild_start": "2021-11-06",
    "cause": "load_injury",
    "body_site": "calf_achilles",
    "onset": "stopped",
    "dates_from": "notes",
    "note": "calf",
}
REPLACE_BODY = {"first_day": "2021-09-18", "back_to_normal": "2021-12-19", "cause": "existing_condition"}


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


contract_validate = _load_by_path("contract_validate", HERE / "support" / "contract_validate.py")
contract_walk = _load_by_path("contract_walk", HERE / "support" / "contract_walk.py")
fixtures = _load_by_path("episode_fixtures", HERE / "support" / "episode_fixtures.py")


@pytest.fixture(autouse=True)
def zone_and_clock(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = AppConfig(
        host="127.0.0.1",
        port=8000,
        data_dir=isolated_data_dir,
        resting_hrv_profile_names=[],
        threshold_workout_names=[],
        athlete_timezone=fixtures.ZONE_NAME,
    )
    monkeypatch.setattr(db_module.config_module, "load_config", lambda *a, **k: config)
    db_module._load_config_cached.cache_clear()
    monkeypatch.setattr(main_module, "_utcnow", lambda: NOW)


@pytest.fixture(scope="module")
def contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def served() -> dict:
    return app.openapi()


def _validate(contract: dict, name: str, body, label: str) -> list[str]:
    errors = contract_validate.validate(contract, {"$ref": f"#/components/schemas/{name}"}, body)
    print(f"  {label} against {name}: {errors or 'valid'}")
    return errors


def _enum(schema: dict, served: dict) -> list | None:
    """A property's enum, written inline (the contract) or behind a ``$ref`` or ``anyOf`` (served)."""
    if "enum" in schema:
        return schema["enum"]
    if "$ref" in schema:
        return _enum(served["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]], served)
    for branch in schema.get("anyOf", []) + schema.get("allOf", []):
        found = _enum(branch, served)
        if found is not None:
            return found
    return None


# ---------------------------------------------------------------------------
# The operations, the tag and the version
# ---------------------------------------------------------------------------


def test_each_episode_operation_is_implemented_under_the_episodes_tag(contract: dict, served: dict) -> None:
    """Each of the six operations is ``implemented``, tagged ``Episodes`` alone in the contract and
    in the served document, with the served operation id, the same response codes, the success
    schema and, on every one but ``listEpisodes``, the shared 422. The ``Episodes`` tag says
    ``x-readiness: implemented`` and names every operation."""
    for path, method, operation_id, success, schema, body in OPERATIONS:
        op = contract["paths"][path][method]
        built = served["paths"][path][method]
        print(f"  {method.upper()} {path}: {op['x-readiness']}, {op['tags']}, contract {sorted(op['responses'])}, served {sorted(built['responses'])}")
        assert op["x-readiness"] == "implemented"
        assert op["operationId"] == built["operationId"] == operation_id
        assert op["tags"] == built["tags"] == ["Episodes"]
        assert set(op["responses"]) == set(built["responses"]), operation_id
        assert success in op["responses"]
        if schema is None:
            assert "content" not in op["responses"][success]
        else:
            assert op["responses"][success]["content"]["application/json"]["schema"] == {
                "$ref": f"#/components/schemas/{schema}"
            }
        if body is None:
            assert "requestBody" not in op and "requestBody" not in built
        else:
            assert op["requestBody"]["required"] is True
            assert op["requestBody"]["content"]["application/json"]["schema"] == {
                "$ref": f"#/components/schemas/{body}"
            }
        if operation_id != "listEpisodes":
            assert op["responses"]["422"] == VALIDATION_422
    [tag] = [t for t in contract["tags"] if t["name"] == "Episodes"]
    print(f"  Episodes tag: {tag['description']}")
    assert "x-readiness: implemented" in tag["description"]
    for _path, _method, operation_id, *_rest in OPERATIONS:
        assert operation_id in tag["description"], operation_id

    for name in ("EpisodeInput", "Episode"):
        ours = contract["components"]["schemas"][name]
        theirs = served["components"]["schemas"][name]
        assert set(ours["properties"]) == set(theirs["properties"]), name
        assert set(ours.get("required", [])) == set(theirs.get("required", [])), name
        for field in ENUM_FIELDS:
            mine, built = _enum(ours["properties"][field], served), _enum(theirs["properties"][field], served)
            print(f"  {name}.{field}: contract {mine}, served {built}")
            assert mine is not None and mine == built, (name, field)


def test_episodes_is_in_the_top_level_tag_list(contract: dict) -> None:
    names = [t["name"] for t in contract["tags"]]
    print(f"  tags: {names}")
    assert names.count("Episodes") == 1


def test_info_version_is_unchanged(contract: dict) -> None:
    print(f"  info.version: {contract['info']['version']}")
    assert contract["info"]["version"] == "0.8.0-draft"


# ---------------------------------------------------------------------------
# The live bodies
# ---------------------------------------------------------------------------


def _assert_422(contract: dict, response, loc: list) -> None:
    """The body validates as ``RequestValidationError``. ``contract_validate`` reads no bare
    ``oneOf``, so ``loc``'s items (a string or an integer) are checked by hand and the rest of the
    schema by the validator."""
    assert response.status_code == 422, response.text
    schema = copy.deepcopy(
        contract["components"]["responses"]["RequestValidationError"]["content"]["application/json"]["schema"]
    )
    loc_schema = schema["properties"]["detail"]["items"]["properties"]["loc"]
    assert loc_schema["items"] == {"oneOf": [{"type": "string"}, {"type": "integer"}]}
    loc_schema["items"] = {}
    body = response.json()
    errors = contract_validate.validate(contract, schema, body)
    print(f"  422 {body}: {errors or 'valid'}")
    assert errors == []
    for entry in body["detail"]:
        assert all(isinstance(part, (str, int)) and not isinstance(part, bool) for part in entry["loc"]), entry
    assert [e["loc"] for e in body["detail"]] == [loc]


def test_served_episode_bodies_validate_against_the_contract(contract: dict) -> None:
    """Real responses: create, read, replace and list validate as ``Episode`` and ``EpisodeList``
    and carry exactly the contract's keys; suggestions over fixture A validate as
    ``EpisodeSuggestions`` (read before any episode is entered) with a note hit and a run gap served; a refused enum, a refused date
    order on an unknown id and a malformed ``since`` are each the shared 422. A body the contract
    refuses (a cause outside its list) is reported, so a pass is not the validator's blind spot."""
    with TestClient(app) as client:
        conn = db_module.get_connection()
        try:
            fixtures.fixture_a(conn)
        finally:
            conn.close()
        suggested = client.get("/episodes/suggestions")
        assert suggested.status_code == 200, suggested.text
        created = client.post("/episodes", json=AC1_BODY)
        assert created.status_code == 201, created.text
        item = f"/episodes/{created.json()['episode_id']}"
        got = client.get(item)
        assert got.status_code == 200, got.text
        replaced = client.put(item, json=REPLACE_BODY)
        assert replaced.status_code == 200, replaced.text
        listed = client.get("/episodes")
        assert listed.status_code == 200, listed.text
        bad_enum = client.post("/episodes", json={**AC1_BODY, "cause": "overuse"})
        bad_order = client.put(
            f"/episodes/{created.json()['episode_id'] + 1}", json={**AC1_BODY, "rebuild_start": "2021-09-17"}
        )
        bad_since = client.get("/episodes/suggestions", params={"since": "2021-9-1"})

    keys = set(contract["components"]["schemas"]["Episode"]["properties"])
    for label, response in (("POST", created), ("GET", got), ("PUT", replaced)):
        assert set(response.json()) == keys, sorted(response.json())
        assert _validate(contract, "Episode", response.json(), f"{label} episode") == []
    assert _validate(contract, "EpisodeInput", AC1_BODY, "AC1 body") == []
    assert _validate(contract, "EpisodeInput", REPLACE_BODY, "replace body") == []
    assert len(listed.json()["episodes"]) == 1
    assert _validate(contract, "EpisodeList", listed.json(), "GET /episodes") == []

    body = suggested.json()
    print(f"  suggestions: {body}")
    assert body["strava_rows"] == 9 and body["notes_read"] is True
    assert [c["first_day"] for c in body["candidates"]] == ["2021-08-01", "2021-09-18", "2021-11-27"]
    assert any(c["notes"] for c in body["candidates"]) and any(c["run_gaps"] for c in body["candidates"])
    assert _validate(contract, "EpisodeSuggestions", body, "GET /episodes/suggestions") == []

    _assert_422(contract, bad_enum, ["body", "cause"])
    _assert_422(contract, bad_order, ["body", "rebuild_start"])
    _assert_422(contract, bad_since, ["query", "since"])

    refused = {**replaced.json(), "cause": "overuse"}
    errors = _validate(contract, "Episode", refused, "cause overuse")
    assert any(error.startswith("$.cause") for error in errors), errors
