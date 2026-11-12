"""The 200 of ``POST /sessions`` for a monitoring file, in the served document and in the contract (F036 AC13).

The served document is ``app.openapi()``; the contract is ``contracts/openapi.yaml``.
``check_drift.py`` compares the success codes and the request fields of ``ingestSession`` and only
notes a response schema, so these tests are the guard on what the 200 offers:

- the 200 names ``IngestSkipped`` and ``IngestRestingHr`` in both documents (FastAPI serves a
  two-model response as ``anyOf``, the YAML writes ``oneOf``), the 201 ``IngestResponse`` alone;
- ``IngestRestingHr`` and ``RestingHrDay`` are the same component in both, property by property,
  walked with ``tests/support/contract_walk.py``;
- a reply the app serves validates against the contract's ``IngestRestingHr`` and against no
  other branch of the 200, read with ``tests/support/contract_validate.py``. That module reads a
  ``oneOf`` only with a discriminator, which this one has not, so each branch is validated on its
  own and the test counts the branches a body fits;
- every skip the route serves, one of each reason, validates against ``IngestSkipped`` and against
  no other branch. Neither component refuses an unlisted key, so the count can be two for a body
  made by hand; it is one for every body the route serves;
- the description of ``days`` says, in both documents, that an ``unchanged`` entry shows the
  file's reading;
- ``info.version`` is ``0.7.0-draft``.

The replies validated are served by the app on the scratch store of ``conftest.py``: one for a
fixture of ``tests/fixtures/monitoring/`` and one for a hand-built file with a made-up watch and
no 7-day figure (``tests/support/monitoring_fit.py``). The skips are served for the bare files of
``tests/support/import_archive.py``, for ``sample_run`` with its sport patched and for a night
fixture that holds no night. No value read from a fixture is typed here.
"""

from __future__ import annotations

import copy
import importlib.util
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args

import yaml
from fastapi.testclient import TestClient
from runcoach_api.main import app
from runcoach_api.schemas import IngestRestingHr, IngestSkipped

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CONTRACT = REPO / "contracts" / "openapi.yaml"
SUPPORT = TESTS / "support"
MONITORING = TESTS / "fixtures" / "monitoring"
REF_PREFIX = "#/components/schemas/"

BOTH_BODIES = {"IngestSkipped", "IngestRestingHr"}
DAY_FIELDS = ("day", "watch", "watch_serial", "state", "garmin_day_bpm", "garmin_7day_avg_bpm", "change")
SWITCH = {"runs_and_captures_only": "true"}


def _load(name: str, path: Path | None = None):
    """``tests/`` is not a package (importlib mode), so a sibling module loads from its path."""
    spec = importlib.util.spec_from_file_location(name, path or SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


contract_walk = _load("contract_walk")
contract_validate = _load("contract_validate")
built_fit = _load("monitoring_fit")
import_archive = _load("import_archive")
# The rule's test module, for the serials of its pinned table only; none of its tests is collected here.
rule_pins = _load("daily_resting_hr_rule_pins", TESTS / "test_daily_resting_hr_rule.py")


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def _flat(text: str) -> str:
    """Whitespace flattened: the YAML folds its prose and a wrapped sentence hides from a search."""
    return " ".join(text.split())


def _names(branches: list[dict]) -> list[str]:
    assert all(set(branch) == {"$ref"} for branch in branches), branches
    return [branch["$ref"][len(REF_PREFIX) :] for branch in branches]


def _schema(doc: dict, code: str) -> dict:
    return doc["paths"]["/sessions"]["post"]["responses"][code]["content"]["application/json"]["schema"]


def _built_without_7day() -> bytes:
    """A made-up watch's file: one settled reading for 2031-03-04 with no 7-day figure."""
    offset = timedelta(seconds=-25200)
    noon = datetime(2031, 3, 4, 19, 0, 0, tzinfo=UTC)
    local_midnight = datetime(2031, 3, 5, 0, 0, 0, tzinfo=UTC)
    return built_fit.monitoring_file(
        1234567,
        2431,
        datetime(2031, 3, 5, 8, 0, 0, tzinfo=UTC),
        [built_fit.MonitoringInfo(noon, noon + offset), built_fit.Reading(local_midnight - offset, 47, None)],
    )


def _post(client: TestClient, raw: bytes, data: dict | None = None) -> dict:
    response = client.post("/sessions", files={"file": ("upload.fit", raw)}, data=data)
    assert response.status_code == 200, response.text
    return response.json()


def _fits(contract: dict, body: dict) -> set[str]:
    """The branches of the contract's 200 that ``body`` validates against."""
    return {
        name
        for name in _names(_schema(contract, "200")["oneOf"])
        if contract_validate.validate(contract, {"$ref": f"{REF_PREFIX}{name}"}, body) == []
    }


def test_the_200_of_post_sessions_offers_both_bodies_served_and_yaml() -> None:
    contract = _contract()
    built = app.openapi()

    served = _schema(built, "200")
    written = _schema(contract, "200")
    print(f"  200: served {served}, contract {written}")
    # FastAPI's spelling of the two-model response, and the YAML's: the same two components.
    assert set(served) == {"anyOf", "title"}, served
    assert set(written) == {"oneOf"}, written
    assert sorted(_names(served["anyOf"])) == sorted(_names(written["oneOf"])) == sorted(BOTH_BODIES)

    # The 201 is an ingested session alone in both: neither 200 body is offered there.
    assert _schema(built, "201") == _schema(contract, "201") == {"$ref": f"{REF_PREFIX}IngestResponse"}

    # The new components are the same in both documents, required lists included.
    seen, compared = contract_walk.walk(contract, built, ["IngestRestingHr"])
    print(f"  {len(compared)} properties over {sorted(seen)}: {compared}")
    assert seen == {"IngestRestingHr", "RestingHrDay"}
    assert set(compared) == {
        *(f"IngestRestingHr.{field}" for field in ("resting_hr", "file_type", "filter_applied", "days")),
        *(f"RestingHrDay.{field}" for field in DAY_FIELDS),
    }
    for doc in (contract, built):
        schemas = doc["components"]["schemas"]
        assert sorted(schemas["IngestRestingHr"]["required"]) == ["days", "file_type", "filter_applied", "resting_hr"]
        # Every key of an entry is required, the 7-day figure too: it is served as null, not dropped.
        assert sorted(schemas["RestingHrDay"]["required"]) == sorted(DAY_FIELDS)
    assert contract_walk.normalised(built["components"]["schemas"]["RestingHrDay"]["properties"]["garmin_7day_avg_bpm"]) == {
        "nullable": True,
        "type": "integer",
    }


def test_the_resting_hr_reply_validates_against_the_contract() -> None:
    contract = _contract()
    with TestClient(app) as client:
        from_fixture = _post(client, (MONITORING / "rhr_two_closings_second.fit").read_bytes(), SWITCH)
        without_7day = _post(client, _built_without_7day())
        again = _post(client, _built_without_7day(), SWITCH)
        skipped = _post(client, import_archive.minimal_fit(32), SWITCH)

    # What the bodies are, so "valid" below is about replies with entries, a null and each change.
    assert [len(body["days"]) for body in (from_fixture, without_7day, again)] == [2, 1, 1]
    assert without_7day["days"][0]["garmin_7day_avg_bpm"] is None
    assert "garmin_7day_avg_bpm" in again["days"][0]
    assert (without_7day["days"][0]["change"], again["days"][0]["change"]) == ("stored", "unchanged")
    assert (without_7day["filter_applied"], again["filter_applied"]) == (False, True)

    # Each reply fits exactly one branch of the 200: the readings body its own, the skip its own.
    for body in (from_fixture, without_7day, again):
        assert contract_validate.validate(contract, {"$ref": f"{REF_PREFIX}IngestRestingHr"}, body) == []
        assert _fits(contract, body) == {"IngestRestingHr"}, body
    assert _fits(contract, skipped) == {"IngestSkipped"}, skipped

    # The validation can fail: a body off the contract in one place is reported, each place alone.
    def broken(change) -> list[str]:
        body = copy.deepcopy(without_7day)
        change(body)
        return contract_validate.validate(contract, {"$ref": f"{REF_PREFIX}IngestRestingHr"}, body)

    for key in ("resting_hr", "file_type", "filter_applied", "days"):
        assert broken(lambda body, key=key: body.pop(key)), key
    for key in DAY_FIELDS:
        assert broken(lambda body, key=key: body["days"][0].pop(key)), key
    assert broken(lambda body: body.update(resting_hr=False))
    assert broken(lambda body: body.update(file_type="monitoring_a"))
    assert broken(lambda body: body["days"][0].update(change="replaced"))
    assert broken(lambda body: body["days"][0].update(state="final"))
    assert broken(lambda body: body["days"][0].update(garmin_day_bpm=None))
    assert broken(lambda body: body["days"][0].update(watch_serial="1234567"))
    # The 7-day figure alone may be null.
    assert not broken(lambda body: body["days"][0].update(garmin_7day_avg_bpm=None))
    assert not broken(lambda body: body["days"][0].update(garmin_7day_avg_bpm=46))


def test_every_skip_the_route_serves_fits_the_skip_branch_alone() -> None:
    """One served skip of each reason, and of each shape a reason has, fits ``IngestSkipped`` and
    no other branch of the 200.

    The two components are open (a reply may gain keys, so neither refuses an unlisted one), the
    ``oneOf`` holds for every body the route serves, and a body with both components' keys is not
    one the route can serve: each served model lacks the other's required keys."""
    contract = _contract()
    fixtures = TESTS / "fixtures"
    another_sport = import_archive.fit_patch.set_field(
        (fixtures / "sample_run.fit").read_bytes(),
        import_archive.SESSION,
        import_archive.SESSION_SPORT_FIELD,
        import_archive.SPORT_CYCLING,
    )
    no_night = (fixtures / "nights" / "night_midnight_no_average.fit").read_bytes()
    with TestClient(app) as client:
        skips = {
            "a monitoring file with no reading": _post(client, import_archive.minimal_fit(32), SWITCH),
            "a file of another type": _post(client, import_archive.minimal_fit(44), SWITCH),
            "an activity of another sport": _post(client, another_sport, SWITCH),
            "a night file with no night": _post(client, no_night, SWITCH),
            "a night file with no night, no switch": _post(client, no_night),
        }
        readings = _post(client, _built_without_7day(), SWITCH)

    # What was served: every reason the model can carry, and each shape of a skip.
    for label, body in skips.items():
        print(f"  {label}: {body}")
    reasons = set(get_args(IngestSkipped.model_fields["reason"].annotation))
    assert len(reasons) == 3 and {body["reason"] for body in skips.values()} == reasons
    shapes = [(b["reason"], b.get("file_type"), b.get("sport"), b["filter_applied"]) for b in skips.values()]
    assert shapes == [
        ("non_activity", "monitoring_b", None, True),
        ("non_activity", "44", None, True),
        ("skipped_sport", None, "cycling", True),
        ("no_night", "hrv_status", None, True),
        ("no_night", "hrv_status", None, False),
    ]

    # Each served body fits its own branch alone and carries no key of the other model.
    for label, body in skips.items():
        assert _fits(contract, body) == {"IngestSkipped"}, label
        assert set(body) <= set(IngestSkipped.model_fields), label
        assert not set(body) & {"resting_hr", "days"}, label
    assert _fits(contract, readings) == {"IngestRestingHr"}
    assert set(readings) == set(IngestRestingHr.model_fields)
    assert not set(readings) & {"skipped", "reason"}

    # The served models: each requires keys the other does not have, so no reply holds both sets.
    def required(model) -> set[str]:
        return {name for name, field in model.model_fields.items() if field.is_required()}

    assert required(IngestRestingHr) - set(IngestSkipped.model_fields) == {"resting_hr", "days"}
    assert required(IngestSkipped) - set(IngestRestingHr.model_fields) == {"skipped", "reason"}

    # The count of branches can be two: a body made by hand from a skip and a readings reply fits
    # both, since neither component refuses an unlisted key. One branch is a fact about the route.
    by_hand = {**skips["a monitoring file with no reading"], **readings}
    assert _fits(contract, by_hand) == BOTH_BODIES


def test_the_days_description_says_an_unchanged_entry_shows_the_files_reading() -> None:
    sentence = "An `unchanged` entry shows the file's reading, not the stored row"
    for label, doc in (("contract", _contract()), ("served", app.openapi())):
        description = _flat(doc["components"]["schemas"]["IngestRestingHr"]["properties"]["days"]["description"])
        print(f"  {label}: {description}")
        assert sentence in description, label
        assert "ordered by `day`" in description, label


def test_info_version_is_0_7_0_draft() -> None:
    assert _contract()["info"]["version"] == "0.7.0-draft"
    # The version it moved from is written nowhere in the file, so no stale copy stays behind
    # (the file's prose names an older version as history).
    text = CONTRACT.read_text(encoding="utf-8")
    assert re.findall(r"(?m)^  version: .*$", text) == ["  version: 0.7.0-draft"]
    assert "0.6.0-draft" not in text


def test_the_changelog_names_the_version_under_migration_required() -> None:
    """The contract version moved on a breaking change, so one entry's migration section says so:
    it names the version and the new body, and tells the athlete to update the API and the CLI
    together."""
    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    migrations = [
        _flat(entry.split("### Migration required")[1].split("\n### ")[0])
        for entry in text.split("\n## ")[1:]
        if "### Migration required" in entry
    ]
    naming = [section for section in migrations if "`0.7.0-draft`" in section and "IngestRestingHr" in section]
    assert len(naming) == 1, len(naming)
    assert "Update the API and the CLI together" in naming[0]


def test_the_resting_hr_blocks_of_the_contract_are_ascii_only() -> None:
    """``check_drift.py`` opens the contract without an encoding, so a Windows console reads it as
    cp1252. The file carries non-ASCII prose from before; the operation's description and the two
    components written for the monitoring reply add none."""
    text = CONTRACT.read_text(encoding="utf-8")
    start = text.index("      operationId: ingestSession")
    description = text[start : text.index("      x-readiness:", start)]
    assert "monitoring_b" in description and description.isascii()
    start = text.index("    IngestRestingHr:")
    components = text[start : text.index("    SessionDetail:", start)]
    assert "    RestingHrDay:" in components and components.isascii()


def test_no_serial_of_a_fixture_is_written_outside_the_tests() -> None:
    """The repository is public: the route, the schemas, the contract and the CHANGELOG use made-up
    values in their examples and prose. The serials are read from the rule's pinned table."""
    serials = [str(serial) for _, serial in (rule_pins.FR235, rule_pins.FR945)]
    assert all(len(serial) >= 7 for serial in serials)
    source = REPO / "runcoach-api" / "src" / "runcoach_api"
    for path in (source / "main.py", source / "schemas.py", CONTRACT, REPO / "CHANGELOG.md"):
        text = path.read_text(encoding="utf-8")
        assert not [serial for serial in serials if serial in text], path.name
    example = _contract()["components"]["schemas"]["IngestRestingHr"]["example"]
    assert contract_validate.validate(_contract(), {"$ref": f"{REF_PREFIX}IngestRestingHr"}, example) == []
    assert [entry["watch_serial"] for entry in example["days"]] == [1234567]
