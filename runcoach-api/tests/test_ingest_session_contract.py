"""``ingestSession`` (``POST /sessions``) against its contract entry, with ``runs_and_captures_only`` (F022 AC9).

Nothing here drives the store. The served document is ``app.openapi()``; the contract is
``contracts/openapi.yaml``. ``check_drift.py`` compares the 2xx codes and the required request
fields but only notes a multipart field the contract lacks, so this test is the guard on the
optional fields and on the 200: it is the declared ``responses={200: ...}`` on the route that puts a
200 in the served document (runtime validation of the skipped body does not need it), and dropping
that declaration turns the success-code comparison red.

The route's ``response_model`` is ``IngestResponse`` alone and the 200 is declared in
``responses=``, so the served 201 is exactly a ``$ref`` to ``IngestResponse`` (a 201 never carries
a 200 body) and the 200 names ``IngestSkipped`` and ``IngestRestingHr`` and nothing else: FastAPI
serves the two-model 200 as ``anyOf``, the contract writes it ``oneOf``. The skip branches and the
monitoring branch return a ``JSONResponse`` of their own. ``IngestResponse`` and ``IngestSkipped``
are walked property by property with ``tests/support/contract_walk.py`` (which compares
``required`` too, and reads the 201's optional ``filter_applied`` and ``replaced_session_id`` as
non-nullable); ``IngestRestingHr`` is walked in ``test_resting_hr_contract.py``.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import yaml
from runcoach_api.main import app

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "openapi.yaml"
SUPPORT = Path(__file__).parent / "support"
REF_PREFIX = "#/components/schemas/"

SUCCESS_CODES = {"200", "201"}
MULTIPART_FIELDS = {"file", "resting_capture", "runs_and_captures_only"}
# The components each success code offers: the 201 an ingested session alone; the 200 a file the
# switch's rule does not keep, or a monitoring file's resting heart rate readings.
SUCCESS_COMPONENTS = {"201": {"IngestResponse"}, "200": {"IngestSkipped", "IngestRestingHr"}}


def _load_support(name: str):
    """``tests/`` is not a package (importlib mode), so support modules load from their path."""
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


contract_walk = _load_support("contract_walk")


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def _resolve(doc: dict, schema: dict) -> dict:
    while "$ref" in schema:
        node = doc
        for part in schema["$ref"][2:].split("/"):
            node = node[part]
        schema = node
    return schema


def _named(schema: dict, union_key: str) -> set[str]:
    """The components a response schema offers: its own ``$ref``, or each ``$ref`` of its union.

    ``union_key`` is the one spelling the document may use for a union (``anyOf`` served, ``oneOf``
    in the contract). A schema of any other shape, a branch that is not a bare ``$ref`` or a union
    of one branch offers nothing this reads, and fails here.
    """
    if "$ref" in schema:
        assert set(schema) == {"$ref"}, schema
        return {schema["$ref"][len(REF_PREFIX) :]}
    assert set(schema) - {"title"} == {union_key}, schema
    branches = schema[union_key]
    assert len(branches) > 1 and all(set(branch) == {"$ref"} for branch in branches), schema
    names = [branch["$ref"][len(REF_PREFIX) :] for branch in branches]
    assert len(set(names)) == len(names), names
    return set(names)


def test_contract_and_served_route_agree_on_codes_and_components() -> None:
    contract = _contract()
    built = app.openapi()
    op = contract["paths"]["/sessions"]["post"]
    built_op = built["paths"]["/sessions"]["post"]
    assert op["operationId"] == "ingestSession"
    assert op["x-readiness"] == "implemented"

    # Success codes: the same set in both documents.
    ours = {code for code in op["responses"] if code.startswith("2")}
    theirs = {code for code in built_op["responses"] if code.startswith("2")}
    print(f"  success codes: contract {sorted(ours)}, served {sorted(theirs)}")
    assert ours == theirs == SUCCESS_CODES, (sorted(ours), sorted(theirs))

    # Each success code offers the same components in both documents, and no other.
    for code, components in SUCCESS_COMPONENTS.items():
        contract_schema = op["responses"][code]["content"]["application/json"]["schema"]
        served_schema = built_op["responses"][code]["content"]["application/json"]["schema"]
        print(f"  {code}: contract {contract_schema}, served {served_schema}")
        assert _named(contract_schema, "oneOf") == components, code
        assert _named(served_schema, "anyOf") == components, code

    # The multipart fields: the same names, `file` alone required, the two switches booleans.
    body = op["requestBody"]["content"]["multipart/form-data"]["schema"]
    served_body = _resolve(built, built_op["requestBody"]["content"]["multipart/form-data"]["schema"])
    print(f"  multipart: contract {sorted(body['properties'])}, served {sorted(served_body['properties'])}")
    assert set(body["properties"]) == set(served_body["properties"]) == MULTIPART_FIELDS
    assert body["required"] == served_body["required"] == ["file"]
    for name in ("resting_capture", "runs_and_captures_only"):
        assert body["properties"][name]["type"] == served_body["properties"][name]["type"] == "boolean", name
        assert body["properties"][name]["default"] is served_body["properties"][name]["default"] is False, name

    # Both components, property by property, required lists included.
    seen, compared = contract_walk.walk(contract, built, ["IngestResponse", "IngestSkipped"])
    print(f"  {len(compared)} properties over {sorted(seen)}: {compared}")
    assert seen == {"IngestResponse", "IngestSkipped"}, seen
    assert {"IngestResponse.filter_applied", "IngestResponse.replaced_session_id"} <= set(compared)
    assert {f"IngestSkipped.{f}" for f in ("skipped", "reason", "file_type", "sport", "filter_applied")} <= set(
        compared
    )


def test_the_201_serves_ingest_response_alone() -> None:
    """The served 201 is exactly one ``$ref``, the served 200 its two bodies, and the 201's optional
    keys are never null.

    A ``response_model`` union merged with ``responses=`` served the 201 as ``anyOf [IngestResponse,
    IngestSkipped]``; this pins the literal schemas, so the union coming back goes red.
    """
    built = app.openapi()
    responses = built["paths"]["/sessions"]["post"]["responses"]
    served = {code: responses[code]["content"]["application/json"]["schema"] for code in sorted(SUCCESS_CODES)}
    print(f"  served success schemas: {served}")
    assert served == {
        "200": {
            "anyOf": [{"$ref": f"{REF_PREFIX}IngestSkipped"}, {"$ref": f"{REF_PREFIX}IngestRestingHr"}],
            "title": "Response 200 Create Session Sessions Post",
        },
        "201": {"$ref": f"{REF_PREFIX}IngestResponse"},
    }
    response = built["components"]["schemas"]["IngestResponse"]
    print(f"  IngestResponse: {response}")
    assert sorted(response["required"]) == ["quality_flags", "session_id"]
    assert response["properties"]["filter_applied"] == {"type": "boolean", "title": "Filter Applied"}
    assert response["properties"]["replaced_session_id"] == {"type": "string", "title": "Replaced Session Id"}
    skipped = built["components"]["schemas"]["IngestSkipped"]
    print(f"  IngestSkipped.reason {skipped['properties']['reason']}, filter_applied {skipped['properties']['filter_applied']}")
    assert sorted(skipped["properties"]["reason"]["enum"]) == ["no_night", "non_activity", "skipped_sport"]
    assert skipped["properties"]["filter_applied"] == {"type": "boolean", "title": "Filter Applied"}
    assert sorted(skipped["required"]) == ["filter_applied", "reason", "skipped"]
