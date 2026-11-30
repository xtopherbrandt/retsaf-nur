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
- The three real runs have every segment graded, no moving gap and no clamp. A fourth case, a
  constructed record stream (``regen.CONSTRUCTED``, written through ``db.persist`` into the same
  tmp store and summarised by the same stored-record path), puts a moving gap (20 s and 65 m at
  3.25 m/s), two minutes with altitude missing and steady minutes on both sides on the pin. Its
  stream climbs at 1 %, so a gap that stops counting shortens the reconstructed distance under a
  rising altitude and steepens the grade windows that span it. It is added to version 2 by the
  fill's ``--add-case NAME``, which refuses a case already pinned.
- Steady-band membership is a threshold decision: a last-digit float difference on Linux could add
  or drop a minute. The release gate's Linux run includes this file; a Linux red is a finding.

**The mutants** apply a change in process and assert the comparison reports it: ``gap.g`` times
1.001 (patched on the ``gap`` module, the name ``session_features`` looks up; it is called on graded
segments only), and a 26 m grade window through ``grade.segment_grades.__defaults__``. Patching
``grade.GRADE_HALF_WIDTH_M`` alone would do nothing: the default is bound when the function is
defined. A third patches ``segments.MOVING_GAP_MIN_SPEED_M_S`` (read by ``_contribution`` at call
time) above the constructed gap's speed, so the gap becomes a break that counts nothing.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from runcoach_api.metrics import gap, grade, segments, steady_response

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
        assert sorted(bodies) == sorted(regen.CASES), key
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


def test_the_constructed_stream_has_a_moving_gap_and_ungraded_minutes() -> None:
    rows, body = regen.constructed_rows_and_body()
    gaps = [row for row in rows if row["moving_gap"]]
    assert len(gaps) == 1, "the constructed stream should hold exactly one moving-gap segment"
    (gap_row,) = gaps
    assert gap_row["dt"] > segments.SEGMENT_MAX_DT_S
    assert gap_row["contributed_m"] > 50.0
    speed = gap_row["contributed_m"] / gap_row["dt"]
    assert segments.MOVING_GAP_MIN_SPEED_M_S <= speed < regen.GAP_MUTANT_SPEED_M_S

    # At least one whole minute of consecutive ungraded segments (altitude missing).
    # (The gap itself is ungraded too: no altitude point lies within 25 m of its midpoint.)
    t0 = rows[0]["t_start"]
    longest = run = 0.0
    run_start = hole = None
    for row in rows:
        if row["graded"] or row["moving_gap"]:
            run, run_start = 0.0, None
            continue
        run_start = row["t_start"] if run_start is None else run_start
        run += row["dt"]
        if run > longest:
            longest, hole = run, ((run_start - t0) / 60.0, (row["t_start"] + row["dt"] - t0) / 60.0)
    assert longest >= 60.0, f"the longest ungraded stretch is {longest} s, not a whole minute"
    assert hole is not None
    assert all(row["graded"] or row["g"] == 1.0 for row in rows)
    assert not any(row["clamped"] for row in rows)

    # Steady minutes on both sides of the gap and of the ungraded stretch, so both paths sit
    # between minutes the pin holds.
    gap_minute = (gap_row["t_start"] - t0) / 60.0
    minutes = [entry["minute"] for entry in body["steady"]]
    assert body["status"] == steady_response.STATUS_COMPUTED
    for before, after in ((gap_minute, gap_minute), hole):
        assert any(m < before - 1.0 for m in minutes), before
        assert any(m > after + 1.0 for m in minutes), after
    # No steady minute lies wholly inside the hole: its ungraded share would be over UNGRADED_MAX.
    assert not any(hole[0] <= m <= hole[1] - 1.0 for m in minutes), (hole, minutes)


def test_the_constructed_stream_matches_the_pinned_rules() -> None:
    pinned = _pinned()
    assert set(regen.CONSTRUCTED) <= set(pinned), "the constructed case is not pinned"
    current = regen.constructed_bodies()
    for name in regen.CONSTRUCTED:
        assert current[name]["steady"], f"{name}: the body holds no steady entry, so it pins nothing"
        message = regen.first_difference(name, pinned[name], current[name])
        assert message is None, message


def test_a_moving_gap_threshold_change_reds_the_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    pinned = _pinned()
    # The three real runs have no moving gap, so the threshold leaves them unchanged; the red must
    # come from the constructed case.
    monkeypatch.setattr(segments, "MOVING_GAP_MIN_SPEED_M_S", regen.GAP_MUTANT_SPEED_M_S)
    rows, _body = regen.constructed_rows_and_body()
    assert not any(row["moving_gap"] for row in rows), "the patched threshold left the gap counted"
    messages = regen.compare(pinned, regen.current_bodies())
    assert messages, "a moving-gap threshold above the gap's speed left every pinned body unchanged"
    assert all(message.startswith(regen.CONSTRUCTED) for message in messages), messages
    assert all(regen.REMEDY in message for message in messages)


def test_add_case_refuses_an_existing_case(tmp_path: Path) -> None:
    path = tmp_path / "response-rules.json"
    original = regen.PIN_PATH.read_bytes()
    path.write_bytes(original)
    version = steady_response.RULES_VERSION
    pinned = _pinned()

    for name in regen.CASES:
        with pytest.raises(FileExistsError):
            regen.add_case(path, version, name, pinned[name])
        assert path.read_bytes() == original
    with pytest.raises(KeyError):
        regen.add_case(path, version, "not_a_case", pinned[regen.CONSTRUCTED[0]])
    with pytest.raises(KeyError):
        regen.add_case(path, version + 1, regen.CONSTRUCTED[0], pinned[regen.CONSTRUCTED[0]])
    assert path.read_bytes() == original

    # Adding a missing case writes that case only; every other case keeps its numbers.
    data = json.loads(original)
    del data[str(version)][regen.CONSTRUCTED[0]]
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    regen.add_case(path, version, regen.CONSTRUCTED[0], pinned[regen.CONSTRUCTED[0]])
    assert json.loads(path.read_text(encoding="utf-8")) == json.loads(original)


# The constructed case's ``decoupling_pct``, as the stored-record path serves it (42 band minutes, so
# it is computed). ``RULES_VERSION`` covers the whole body, but the frozen JSON's shape holds the
# counts and the steady entries only; adding the key there would rewrite version 2's bytes, so the
# value is pinned here instead, by the same ``math.isclose(rel_tol=1e-9)``.
CONSTRUCTED_DECOUPLING_PCT = 3.4709136857631626


def test_constructed_case_decoupling_pct_is_pinned() -> None:
    import math

    _rows, body = regen.constructed_rows_and_body()
    value = body["decoupling_pct"]
    print(f"  decoupling_pct {value!r} band_minutes {body['band_minutes']}")
    assert value is not None
    assert math.isclose(value, CONSTRUCTED_DECOUPLING_PCT, rel_tol=1e-9), (value, CONSTRUCTED_DECOUPLING_PCT)
