"""``POST /sessions/{session_id}/response/recompute`` (F037 AC9's route half, AC13's contract for it;
reference section 8).

**The fixture** is ``strap_run_hrv.fit``, whose row in ``fixtures/README.md`` reads kind ``run``,
1 Hz, FR945 LTE with an HRM-Pro Plus, run proof ``yes``: the repo's one 1 Hz chest-strap run, which
scores ``computed``. The other sessions are persisted by hand: a running session with no recording
interval (``not_1hz``) and a ``cycling`` session (not a run, so the route's 422).

**The oracle** for a reply is the saved row the store holds after the call, read with SQL here: the
reply is that row's body with the band minutes left out and ``decoupling_pct`` rounded to 0.1. The
summary rules are pinned in the summary module's tests; the store's recompute in the store's tests.

**The fault** patches the seam ``db._session_response_body`` (the one the store's tests patch) after
a first good row, so the 500 is shown to keep that row.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api.main import app
from runcoach_api.models import Session

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CONTRACT = REPO / "contracts" / "openapi.yaml"
SUPPORT = TESTS / "support"
FIXTURES = TESTS / "fixtures"
STRAP_RUN = "strap_run_hrv.fit"
PATH = "/sessions/{session_id}/response/recompute"
REF_PREFIX = "#/components/schemas/"
REPLY_FIELDS = (
    "session_id",
    "rules_version",
    "status",
    "steady_minutes",
    "band_minutes",
    "decoupling_pct",
    "decoupling_unavailable",
)


def _load(name: str):
    """``tests/`` is not a package (importlib mode), so a sibling module loads from its path."""
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


contract_walk = _load("contract_walk")
contract_validate = _load("contract_validate")


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def _url(session_id: str) -> str:
    return f"/sessions/{session_id}/response/recompute"


def _upload(client: TestClient) -> str:
    response = client.post("/sessions", files={"file": (STRAP_RUN, (FIXTURES / STRAP_RUN).read_bytes())})
    assert response.status_code == 201, response.text
    return response.json()["session_id"]


def _persist(session_id: str, **fields) -> str:
    base = {
        "session_id": session_id,
        "sport": "running",
        "source_vendor": "garmin",
        "start_time": "2026-11-02T07:00:00+00:00",
        "source_device": "fr945",
    }
    base.update(fields)
    conn = db.get_connection()
    try:
        db.init_schema(conn)
        db.persist(conn, Session(**base), [], [], {})
    finally:
        conn.close()
    return session_id


def _row(session_id: str) -> dict | None:
    conn = db.get_connection()
    try:
        rows = conn.execute(
            "SELECT session_id, rules_version, status, body FROM session_response WHERE session_id = ?",
            (session_id,),
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) <= 1
    if not rows:
        return None
    row = rows[0]
    return {
        "session_id": row["session_id"],
        "rules_version": row["rules_version"],
        "status": row["status"],
        "body": json.loads(row["body"]),
    }


def _served_from(row: dict) -> dict:
    """What the route serves for a saved row: the body less the band minutes, decoupling rounded."""
    body = row["body"]
    decoupling = body["decoupling_pct"]
    return {
        "session_id": row["session_id"],
        "rules_version": body["rules_version"],
        "status": body["status"],
        "steady_minutes": body["steady_minutes"],
        "band_minutes": body["band_minutes"],
        "decoupling_pct": None if decoupling is None else round(decoupling, 1),
        "decoupling_unavailable": body["decoupling_unavailable"],
    }


def _raise(conn, session_id):
    raise RuntimeError("summary exploded")


# --- the route --------------------------------------------------------------------------------------


def test_recompute_returns_the_new_row() -> None:
    with TestClient(app) as client:
        session_id = _upload(client)
        response = client.post(_url(session_id))
    assert response.status_code == 200, response.text
    reply = response.json()
    print(f"  reply: {reply}")
    assert list(reply) == list(REPLY_FIELDS)
    row = _row(session_id)
    assert row is not None
    assert reply == _served_from(row)
    # What the reply is, so the equality above is about a computed run with values.
    assert reply["session_id"] == session_id
    assert reply["status"] == "computed" and reply["rules_version"] == 2
    assert isinstance(reply["steady_minutes"], int) and reply["steady_minutes"] > 0
    assert isinstance(reply["band_minutes"], int) and reply["band_minutes"] > 0
    assert reply["decoupling_pct"] is None and reply["decoupling_unavailable"] == "too_few_band_minutes"
    # The band minutes are saved but not served.
    assert len(row["body"]["band"]) == reply["band_minutes"]
    assert "band" not in reply


def test_a_not_1hz_run_is_served_with_null_values() -> None:
    session_id = _persist("s-recompute-not-1hz")
    with TestClient(app) as client:
        response = client.post(_url(session_id))
    assert response.status_code == 200, response.text
    assert response.json() == {
        "session_id": session_id,
        "rules_version": 2,
        "status": "not_1hz",
        "steady_minutes": None,
        "band_minutes": None,
        "decoupling_pct": None,
        "decoupling_unavailable": None,
    }
    assert _row(session_id)["status"] == "not_1hz"


def test_decoupling_is_served_rounded_to_a_tenth_and_saved_unrounded(monkeypatch) -> None:
    session_id = _persist("s-recompute-decoupling")
    body = {
        "rules_version": 2,
        "status": "computed",
        "steady_minutes": 30,
        "band_minutes": 21,
        "band": [{"minute": 10.0 + i, "gap_pace_s_km": 300.0, "hr": 145.0, "ef": 1.4} for i in range(21)],
        "decoupling_pct": 5.04999,
        "decoupling_unavailable": None,
    }
    monkeypatch.setattr(db, "_session_response_body", lambda conn, sid: copy.deepcopy(body))
    with TestClient(app) as client:
        response = client.post(_url(session_id))
    assert response.status_code == 200, response.text
    assert response.json()["decoupling_pct"] == 5.0
    assert _row(session_id)["body"]["decoupling_pct"] == 5.04999


def test_a_second_recompute_leaves_the_row_equal() -> None:
    with TestClient(app) as client:
        session_id = _upload(client)
        first = client.post(_url(session_id))
        row_after_first = _row(session_id)
        second = client.post(_url(session_id))
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json() == second.json()
    assert _row(session_id) == row_after_first


def test_recompute_writes_a_row_where_none_was_saved(monkeypatch) -> None:
    monkeypatch.setattr(db, "_session_response_body", _raise)
    with TestClient(app) as client:
        session_id = _upload(client)
        assert _row(session_id) is None
        monkeypatch.undo()
        response = client.post(_url(session_id))
    assert response.status_code == 200, response.text
    row = _row(session_id)
    assert row is not None and row["status"] == "computed"
    assert response.json() == _served_from(row)


def test_recompute_replaces_an_older_rules_row() -> None:
    with TestClient(app) as client:
        session_id = _upload(client)
        saved = _row(session_id)
        # A row as the previous rules saved it: version 1, with no steady list and no fade keys.
        older = {
            k: v
            for k, v in saved["body"].items()
            if k not in ("steady", "fade", "fade_unavailable", "fade_minutes")
        }
        older["rules_version"] = 1
        conn = db.get_connection()
        try:
            with conn:
                conn.execute(
                    "UPDATE session_response SET rules_version = 1, body = ? WHERE session_id = ?",
                    (json.dumps(older), session_id),
                )
        finally:
            conn.close()
        assert _row(session_id)["rules_version"] == 1
        response = client.post(_url(session_id))
    assert response.status_code == 200, response.text
    assert response.json()["rules_version"] == 2
    assert _row(session_id) == saved
    assert {"steady", "fade", "fade_unavailable", "fade_minutes"} <= set(saved["body"])


def test_an_unknown_session_is_404_naming_it() -> None:
    with TestClient(app) as client:
        response = client.post(_url("no-such-session"))
    assert response.status_code == 404
    assert response.json() == {"detail": "session no-such-session not found"}
    assert _row("no-such-session") is None


def test_a_non_running_session_is_422() -> None:
    session_id = _persist("s-recompute-cycling", sport="cycling")
    with TestClient(app) as client:
        response = client.post(_url(session_id))
    assert response.status_code == 422
    detail = response.json()["detail"]
    print(f"  422: {detail}")
    assert isinstance(detail, str)
    assert detail == (
        f"session {session_id} is not a run (sport: cycling): only running sessions have a response summary"
    )
    assert _row(session_id) is None


def test_a_session_gone_before_the_reread_is_404_as_not_stored(monkeypatch) -> None:
    """The recompute refused the session as not a run, and the session was deleted before the route
    read its sport back: it is a session that is not stored, so the route's own rule for one
    applies, a 404 with the unknown-session detail, not a 422 (and not "a None session")."""
    session_id = _persist("s-recompute-vanished", sport="other")
    monkeypatch.setattr(db, "read_session_response_inputs", lambda conn, sid: None)
    with TestClient(app) as client:
        response = client.post(_url(session_id))
    detail = response.json()["detail"]
    print(f"  {response.status_code}: {detail}")
    assert response.status_code == 404
    assert detail == f"session {session_id} not found"
    assert _row(session_id) is None


def test_a_fault_is_500_and_keeps_the_old_row(monkeypatch) -> None:
    with TestClient(app) as client:
        session_id = _upload(client)
        before = _row(session_id)
        assert before is not None
        monkeypatch.setattr(db, "_session_response_body", _raise)
        response = client.post(_url(session_id))
    assert response.status_code == 500
    detail = response.json()["detail"]
    print(f"  500: {detail}")
    assert session_id in detail
    assert _row(session_id) == before


# --- the contract -----------------------------------------------------------------------------------


def test_the_route_is_implemented_in_the_contract_with_404_and_422() -> None:
    contract = _contract()
    built = app.openapi()
    assert set(contract["paths"][PATH]) == set(built["paths"][PATH]) == {"post"}
    op = contract["paths"][PATH]["post"]
    served = built["paths"][PATH]["post"]
    print(
        f"  {op['x-readiness']}, {op['tags']}, contract {sorted(op['responses'])}, served {sorted(served['responses'])}"
    )
    assert op["x-readiness"] == "implemented"
    assert op["operationId"] == served["operationId"] == "recomputeSessionResponse"
    assert op["tags"] == served["tags"] == ["State & Metrics"]
    assert set(op["responses"]) == set(served["responses"]) == {"200", "404", "422", "500"}
    for document in (op, served):
        assert document["responses"]["200"]["content"]["application/json"]["schema"] == {
            "$ref": f"{REF_PREFIX}SessionResponseRow"
        }
        assert "requestBody" not in document
    assert op["responses"]["404"] == {"$ref": "#/components/responses/NotFound"}
    assert op["parameters"] == [{"$ref": "#/components/parameters/SessionId"}]
    assert [(p["name"], p["in"], p["required"]) for p in served["parameters"]] == [
        ("session_id", "path", True)
    ]

    # The component is the same in both documents, required list included: every key is required.
    seen, compared = contract_walk.walk(contract, built, ["SessionResponseRow"])
    print(f"  {len(compared)} properties over {sorted(seen)}: {compared}")
    assert seen == {"SessionResponseRow"}
    for document in (contract, built):
        schema = document["components"]["schemas"]["SessionResponseRow"]
        assert list(schema["properties"]) == list(REPLY_FIELDS)
        assert sorted(schema["required"]) == sorted(REPLY_FIELDS)
        properties = schema["properties"]
        assert contract_walk.normalised(properties["status"])["enum"] == sorted(
            ["computed", "not_1hz", "not_chest_strap", "no_segments"]
        )
        assert contract_walk.normalised(properties["decoupling_pct"]) == {"nullable": True, "type": "number"}
        assert contract_walk.normalised(properties["steady_minutes"]) == {"nullable": True, "type": "integer"}
        # Reference section 4 in full: rules 2 and 4 beside the pace and grade rules.
        steady = " ".join(properties["steady_minutes"]["description"].split())
        assert "no more than a fifth of it (20 %) ungraded" in steady, steady
        assert "both neighbours in its chain (no block or segment dropped between)" in steady, steady

    # The tag's description names the operation; the version stays.
    tag = next(t for t in contract["tags"] if t["name"] == "State & Metrics")["description"]
    assert "recomputeSessionResponse" in tag
    assert contract["info"]["version"] == "0.8.0-draft"

    # Placement and ASCII: the path comes right after /resting-hr (a path appended later may follow
    # it), the component sits right before GET /metrics/response's components (ResponseBand first,
    # ResponseMetrics last), which run unbroken to ThresholdPaceParameters; what follows
    # ThresholdPaceParameters is not pinned. Both blocks and the tag are ASCII.
    paths = list(contract["paths"])
    print(f"  [slice compared] paths around it: {paths[paths.index(PATH) - 1 : paths.index(PATH) + 2]}")
    assert paths.index(PATH) == paths.index("/resting-hr") + 1
    components = list(contract["components"]["schemas"])
    start = components.index("SessionResponseRow")
    end = components.index("ThresholdPaceParameters")
    print(f"  [slice compared] {components[start : end + 1]}")
    assert start < end
    assert components[start + 1] == "ResponseBand"
    assert components[end - 1] == "ResponseMetrics"
    assert all(name.startswith("Response") for name in components[start + 1 : end])
    text = CONTRACT.read_text(encoding="utf-8")
    start = text.index(f"  {PATH}:")
    ends = [i for i in (text.find("\n  /", start + 1), text.find("\ncomponents:", start)) if i != -1]
    path_block = text[start : min(ends)]
    start = text.index("    SessionResponseRow:")
    component_block = text[start : text.index("    ThresholdPaceParameters:", start)]
    assert "operationId: recomputeSessionResponse" in path_block
    assert path_block.isascii() and component_block.isascii() and tag.isascii()

    # Both descriptions say why this answers 422 where the load recompute answers 200.
    for label, description in (("contract", op["description"]), ("served", served["description"])):
        flat = " ".join(description.split())
        print(f"  {label}: {flat}")
        assert "load recompute" in flat and "running sessions only" in flat, label


def test_the_reply_validates_against_the_contract() -> None:
    contract = _contract()
    schema = {"$ref": f"{REF_PREFIX}SessionResponseRow"}
    not_1hz = _persist("s-recompute-validate-not-1hz")
    with TestClient(app) as client:
        computed = client.post(_url(_upload(client))).json()
        nulls = client.post(_url(not_1hz)).json()
    print(f"  computed: {computed}\n  not_1hz: {nulls}")
    assert (computed["status"], nulls["status"]) == ("computed", "not_1hz")
    for body in (computed, nulls):
        assert contract_validate.validate(contract, schema, body) == []

    # The validation can fail: a body off the contract in one place is reported, each place alone.
    def broken(change) -> list[str]:
        changed = copy.deepcopy(computed)
        change(changed)
        return contract_validate.validate(contract, schema, changed)

    for key in REPLY_FIELDS:
        assert broken(lambda changed, key=key: changed.pop(key)), key
    assert broken(lambda changed: changed.update(status="smart"))
    assert broken(lambda changed: changed.update(rules_version=None))
    assert broken(lambda changed: changed.update(session_id=None))
    assert broken(lambda changed: changed.update(steady_minutes="37"))
    assert broken(lambda changed: changed.update(decoupling_unavailable="too_few_minutes"))
    # The nullable values may be null or a value.
    assert not broken(lambda changed: changed.update(decoupling_pct=5.0, decoupling_unavailable=None))
    assert not broken(lambda changed: changed.update(steady_minutes=None, band_minutes=None))


@pytest.mark.parametrize("method", ["get", "put", "delete"])
def test_only_post_is_served(method: str) -> None:
    with TestClient(app) as client:
        response = getattr(client, method)(_url("no-such-session"))
    assert response.status_code == 405
