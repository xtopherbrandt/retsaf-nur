"""The response summary's output pin: ``RULES_VERSION`` follows the code the summary reads.

``metrics/steady_response.py`` says a change to the segment stream, grade or GAP code it reads must
raise ``RULES_VERSION``, so saved rows computed under older rules show as such. This module holds
that sentence to an **output pin**, not a source digest: three fixtures (``strap_run_hrv.fit``,
``dev_fields_run.fit``, ``hilly_long_run_17k_fr945.fit``, all run proof ``yes`` in
``fixtures/README.md``) are uploaded into the test's tmp store and summarised through the
stored-record path ``db._session_response_body`` (``read_session_feature_inputs``, then
``session_features.segment_rows``, then ``steady_response.summarize``). Each body's status, steady
and band minute counts, and every ``steady`` entry's ``minute``, ``gap_pace_s_km``, ``hr`` and
``ef`` are compared with ``tests/data/response-rules.json`` under ``str(RULES_VERSION)``, by
``math.isclose(rel_tol=1e-9)`` (float.hex literals are not portable to Linux).

The helpers and the fill are ``tests/support/regen_response_rules.py``. The fill writes only a new
version's key and refuses an existing one.

**Limits.**

- Any pin can be hand-edited. This one turns a silent change into a red test plus a reviewable diff
  of ``response-rules.json``; it does not stop someone editing version 2's numbers by hand.
- The pin uploads its fixtures, so a decoder or gate change fires it too (the red message says so).
- It covers the graded steady path of three real runs. Moving-gap and ungraded segments are not on
  it.
- Steady-band membership is a threshold decision: a last-digit float difference on Linux could add
  or drop a minute. The release gate's Linux run includes this file; a Linux red is a finding.

**The mutants** apply a change in process and assert the comparison reports it: ``gap.g`` times
1.001 (patched on the ``gap`` module, the name ``session_features`` looks up; it is called on graded
segments only), and a 26 m grade window through ``grade.segment_grades.__defaults__``. Patching
``grade.GRADE_HALF_WIDTH_M`` alone would do nothing: the default is bound when the function is
defined.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from runcoach_api.metrics import gap, grade, steady_response

SUPPORT = Path(__file__).parent / "support"


def _load_support(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


regen = _load_support("regen_response_rules")


def _pinned() -> dict:
    data = regen.read_pin()
    key = str(steady_response.RULES_VERSION)
    assert key in data, (
        f"response-rules.json has no key {key!r} for RULES_VERSION {steady_response.RULES_VERSION}. "
        + regen.REMEDY
    )
    return data[key]


def test_bodies_match_the_pinned_rules() -> None:
    current = regen.current_bodies()
    for name in regen.FIXTURES:
        assert current[name]["steady"], f"{name}: the body holds no steady entry, so it pins nothing"
    messages = regen.compare(_pinned(), current)
    assert not messages, "\n".join(messages)


def test_the_pin_is_keyed_by_the_current_rules_version() -> None:
    data = regen.read_pin()
    assert str(steady_response.RULES_VERSION) in data
    assert all(int(key) <= steady_response.RULES_VERSION for key in data)
    for key, bodies in data.items():
        assert sorted(bodies) == sorted(regen.FIXTURES), key
        for name, body in bodies.items():
            assert set(body) == {*regen.COUNT_KEYS, "steady"}, (key, name)
            assert body["steady_minutes"] == len(body["steady"]), (key, name)
            for entry in body["steady"]:
                assert set(entry) == set(regen.STEADY_KEYS), (key, name)


def test_a_one_permille_cost_change_reds_the_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    original = gap.g
    calls = []

    def costlier(i: float) -> float:
        calls.append(i)
        return original(i) * 1.001

    monkeypatch.setattr(gap, "g", costlier)
    current = regen.current_bodies()
    assert calls, "the patched gap.g was never called on the summary's path"
    messages = regen.compare(_pinned(), current)
    assert messages, "a 1 permille change to the GAP cost left every pinned body unchanged"
    assert all(regen.REMEDY in message for message in messages)


def test_a_wider_grade_window_reds_the_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    assert grade.segment_grades.__defaults__ == (grade.GRADE_HALF_WIDTH_M,)
    monkeypatch.setattr(grade.segment_grades, "__defaults__", (grade.GRADE_HALF_WIDTH_M + 1.0,))
    messages = regen.compare(_pinned(), regen.current_bodies())
    assert messages, "a 26 m grade window left every pinned body unchanged"


def test_the_red_message_names_the_first_minute_and_no_paste_block() -> None:
    pinned = _pinned()
    name = regen.FIXTURES[0]
    new = copy.deepcopy(pinned[name])
    index = len(new["steady"]) // 2
    entry = new["steady"][index]
    old_hr = entry["hr"]
    entry["hr"] = old_hr * (1 + 1e-6)
    later = new["steady"][index + 1:]
    for other in later:
        other["ef"] = other["ef"] * 1.01

    message = regen.first_difference(name, pinned[name], new)
    assert message is not None
    assert name in message
    assert f"first differing minute {entry['minute']!r}" in message
    assert repr(old_hr) in message and repr(entry["hr"]) in message
    assert "Raise RULES_VERSION and re-run the fill" in message
    assert "tests/support/regen_response_rules.py writes the new version's key" in message
    assert "decoder or gate change" in message
    # One value, no block to paste: no JSON, no later minute's numbers, one line.
    assert "\n" not in message
    assert "{" not in message and "[" not in message
    for other in later:
        assert repr(other["ef"]) not in message
        assert repr(other["minute"]) not in message

    # A count change alone is named too, still without a block.
    counted = copy.deepcopy(pinned[name])
    counted["steady"].pop()
    counted["steady_minutes"] -= 1
    message = regen.first_difference(name, pinned[name], counted)
    assert message is not None and "steady_minutes" in message and "\n" not in message
    assert regen.first_difference(name, pinned[name], copy.deepcopy(pinned[name])) is None


def test_regen_refuses_an_existing_version(tmp_path: Path) -> None:
    path = tmp_path / "response-rules.json"
    original = regen.PIN_PATH.read_bytes()
    path.write_bytes(original)
    version = steady_response.RULES_VERSION
    bodies = copy.deepcopy(_pinned())

    with pytest.raises(FileExistsError):
        regen.write_new_version(path, version, bodies)
    assert path.read_bytes() == original

    changed = copy.deepcopy(bodies)
    changed[regen.FIXTURES[0]]["steady"][0]["hr"] += 1.0
    regen.write_new_version(path, version + 1, changed)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data[str(version)] == json.loads(original)[str(version)]
    assert data[str(version + 1)] == changed
