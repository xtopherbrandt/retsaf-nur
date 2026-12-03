"""The saved steady-stretch response rows feed nothing (F037 AC12, reference section 11; F038 AC12,
F039 AC10-AC11, F040 AC10-AC11; rule project-domain-and-spec-fidelity, the last guardrail).

``session_response`` holds a per-run summary that only its own route and its own command serve. It
may be stored without a ``research_00`` rule only while no metric reads it for a decision, and this
file is the test that goes red when one starts to. It has two halves, as
``test_resting_hr_feeds_nothing.py`` has, because each sees what the other cannot.

**Half one: the reads.** A scratch store gets two runs with run proof ``yes`` in
``fixtures/README.md`` (``sample_run`` and ``strap_run_hrv``), so it holds saved loads and the load
chart. The run whose duration lies in the threshold band (20 to 60 min) is tagged a race through
``PUT /race-tags``, so ``GET /state`` serves a threshold pace, and a made-up goal race is set through
``PUT /goal``, so ``GET /goal`` serves a projection. The config is this file's own, with
``athlete_timezone`` a made-up zone that is not the athlete's; the clock is frozen through
``main._utcnow`` at noon UTC of the day after the newest stored start.

Every upload already saves a response row (``persist``'s step), so the walk first deletes every
``session_response`` row. Then ``GET /state``, ``GET /metrics/load``, ``GET /sessions/{id}/load``
for every stored session and ``GET /goal`` are read (read A); every running session's row is
recomputed through ``POST /sessions/{id}/response/recompute`` (the fill); the reads are taken again
(read B); every row's body is rewritten with other values (band minutes and steady minutes doubled,
the band list doubled to match, a decoupling set, each ``steady`` and ``band`` minute's ``hr`` and
``ef`` changed, and a made-up ``fade`` on every ``computed`` row) and the reads are taken a third
time (read C). A, B and C must serve the same status and the same body **bytes**, except that
``GET /state`` is compared with the entries computed from the rows themselves
(``STATE_ENTRIES_FROM_ROWS``, today the ``running_economy`` and ``durability`` entries) taken out
and the rest re-encoded as the app encodes it; each listed entry must be served, and the rewrite
must move each of them between B and C (by value, not by making a row unreadable), so the byte
equality of the rest is not vacuous. ``GET /goal`` is byte-equal over A, B and C and its projection
still lists ``no_economy_adjustment`` and ``no_durability_adjustment``.

**Each stage's reads are tied to its rows.** ``_read_stage`` counts the table's rows (and its
``computed`` rows with band minutes) in the store the app serves, reads every route, counts again,
and fails when the counts moved. The witness holds those counts and the tests assert them: no row
before read A, at least one ``computed`` row with band minutes before read B, and the rewritten rows
before read C.

**What the reads hold constant.** One zone, one clock, one goal, one race tag, two runs, and these
routes with their default parameters. A read that shows only under another parameter, on another
store or on a route not listed here is the scan's to catch.

**Half two: the scan.** ``scan`` parses every ``.py`` file under ``runcoach-api/src`` with ``ast``
and judges it unit by unit, as F036's scan does: a unit is an outermost function or method
(``Class.method``; a nested function or a lambda belongs to the function around it), and the code
of a file outside any function is that file's module unit, judged one top-level statement at a time
(an assignment by its name, ``(computed)`` when its value is not a literal; a class as ``class
Name``). Two rules mark a unit:

- **the string rule**: a string (or bytes) constant, or a piece of an f-string, compared in lower
  case, that holds anywhere the table name ``session_response`` or one of the F037 body keys
  ``band_minutes``, ``steady_minutes``, ``decoupling_pct`` and ``hr_at_reference_bpm``; or is
  exactly one of the keys ``steady``, ``tied``, ``fade``, ``running_economy`` and ``durability``;
  or holds one of the saved fade's keys (``FADE_KEYS``: ``fade_pct``, ``ef_first``, ``ef_final``,
  ``minutes_first``, ``minutes_final``, ``minutes_total``, ``median_steady_gap_s_km``,
  ``fade_unavailable``, ``fade_minutes``) as a whole token, with no word character either side.
  So ``riegel_b.py``'s ``fade_days`` and a ``Field`` description that says "steady" in prose are
  not findings, and ``pace_target.py``'s local variable ``tied`` is a name the string rule does not
  read. Docstrings are prose and are not counted.
- **the name rule**: a reference (a bare name, an attribute, or an imported name) to one of the
  store's names for the table: the five store functions ``read_session_response_inputs``,
  ``_session_response_body``, ``_save_session_response``, ``recompute_session_response`` and
  ``list_session_response_inputs``; the store's own writer ``_write_session_response`` and its
  ``_computed_body``; the ``GET /state`` response rows reader ``_state_response_rows_in``;
  ``SESSION_RESPONSE_TABLE``, the constant the store's SQL is built from, which a reader could name
  with no counted string of its own; and the names that carry the ``GET /state`` rows from the
  snapshot to the two entries, ``response_rows``, ``response_window`` and
  ``_state_response_window``, so a goal route that asks the snapshot for the rows is a finding;
  and the fixed-band weeks, ``response_weeks.weekly`` and its ``FIXED_MEDIANS``, so a new reader
  of the weekly view is a finding although it names no store function. ``weekly`` is a generic
  name: the scan counts any name, attribute or import spelled so, and today it is referenced only
  at the allowed statements (``test_weekly_and_fixed_medians_are_counted`` prints them).
  ``response_weeks.py`` itself only defines it (a ``def`` is not a reference). A ``def`` of such a name is not a reference (``main.py``'s
  recompute route is itself named ``recompute_session_response``), and neither is the name an
  assignment binds (``db.py``'s ``SESSION_RESPONSE_TABLE = ...``).

None of these words is one of F036's scan words, and both scans run in the acceptance probe.

**Statement-level allowances.** An allowance may name one statement inside a function, as its
third part. Such a function is judged statement by statement (``_function_statements``): each
simple statement alone, a compound statement's header (an ``if``'s test, a ``with``'s items) as
one statement labelled by its kind (``<With>``), the signature as ``<signature>``. A statement is
labelled by its callee and targets, never its arguments or layout (``call _save_session_response``,
``response_rows = call _state_response_rows_in``), and a label two statements share is
``<label> (again)`` on both, so a copy of the allowed statement, placed before or after it, is
never the allowed one. ``persist`` may be marked only at its ``_save_session_response`` call; ``read_state_inputs`` only
at the statement that calls the ``/state`` response rows reader, the window's ``if`` and its
``return``; ``get_state`` only at its ``_riegel_at`` call and its ``return``; and ``_riegel_at`` only
at the window's ``if``, the line that passes the window on and its ``return``; and
``metrics/buildup_rows.py``'s ``_week_value`` only at the statement that reads a week's fixed-band
``hr_at_reference_bpm`` (the build-up row's cost of work, F041); and
``read_buildup_inputs`` (the build-up report's snapshot, F041) only at its
``list_session_response_inputs`` call over the whole history. The three readers of the
fixed-band weeks are allowed their ``weekly`` call statement each: ``GET /metrics/response``
(``get_response_metrics``, with the statement that serves a non-finite ``FIXED_MEDIANS`` median
null), the ``GET /state`` economy builder (``_economy_determinant``, whose two returns, which name
the entry, share the label ``return call RunningEconomyDeterminant (again)``) and the build-up
route (``get_buildups``, at ``BUILDUPS_WEEKS``); a second ``weekly(`` call planted beside the
build-up route's is a finding (``test_a_second_weekly_call_in_the_buildups_code_is_red``). Every other statement
a rule marks in them is a finding. An allowed statement is not allowed whole: ``REFERENCES``
lists each counted-name reference it holds, labelled by the innermost keyword argument and call
around it (``determinants=, call _economy_determinant`` in ``get_state``'s return), so a second
reader written inside the statement (``readiness=_readiness_from(at.response_rows)``) is a finding.
``read_state_inputs`` has two ``if`` headers, which share the label ``<If> (again)`` and so one
pinned list, so a reader written into either adds a reference and is a finding. What the pin does
not see is a reference changed in place for one with the same label (the rows handed to a
different reader inside the same ``_economy_determinant`` call): the reads half is what would see
it.

``ALLOWED`` is the list of units that may be marked, each with the rules that mark it today: the
POST response route in ``main.py`` with its reply builder, and the ``GET /state`` economy and
durability builders (``_economy_determinant`` at its returns, ``_durability_determinant``
whole), which name their entry; the three readers of the fixed-band weeks at their ``weekly``
statements; the F037 section of ``db.py`` (the GET route's snapshot reader and missing-table message
among it, and the ``/state`` response rows reader), its schema statement, and the two statements
above; ``metrics/steady_response.py``, ``metrics/response_weeks.py``, ``metrics/long_run_fade.py``
(the fade's writer) and ``metrics/durability.py`` whole (a ``*`` unit); and the ``schemas.py``
models whose ``Literal`` holds ``too_few_band_minutes``, names one of the two ``/state`` entries,
or whose description names ``fade_pct``. ``metrics/running_economy.py`` is pure over weekly EF
values and names no counted word, so no rule marks it and it needs no allowance (one would read
stale). Any other marked unit fails
``test_no_source_unit_outside_the_allowed_reads_the_response_rows``.
``test_the_allowed_list_names_no_unit_that_does_not_exist`` fails on an allowance that no longer
marks exactly the rules written beside it, and ``test_every_source_file_is_scanned`` lists the
files from its own walk.

The planted tests copy ``runcoach-api/src`` into ``tmp_path`` and edit the copy only
(``_write_planted`` refuses a path under the real source): a store call in a metric module, a read
of the table in a ``main.py`` function outside the two routes, a raw SQL string naming the table in
``db.py``, and a few neighbours of each; a store read inside ``persist`` (the sprint-029 review's
mutant MF1) and a second response read inside ``read_state_inputs``; a reader of ``steady``,
``tied``, ``fade`` and each saved fade key, and of the ``running_economy`` and ``durability``
entries, in metric modules; a goal route's projection that asks the snapshot for the ``GET /state``
rows, and a second reader of those rows in each function that carries them. They are the mutation
proof that the scan can fail.

**What the scan does not see.** A reader planted in a module the scan allows whole
(``metrics/response_weeks.py``, say) is not a finding, by design: those modules are the response
rules themselves. The CLI package (``runcoach-cli`` reaches the rows only through the
API's routes). SQL assembled at run time from parts none of which holds a counted word, sent without
a counted name. A caller one step out: the scan names the unit that references a counted name, not
that unit's callers. A metric that calls ``steady_response.summarize`` afresh and reads its result
without naming a body key. The reads half catches any of these that changes a served body.

**What a failing run prints.** File names, unit names, rule names, line numbers, route names,
status codes, body lengths and row counts; never a served body or a stored row.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api import main as main_module
from runcoach_api.config import AppConfig
from runcoach_api.main import app

TESTS = Path(__file__).resolve().parent
FIXTURES = TESTS / "fixtures"
#: The API package's source tree: the only tree the scan reads, and one no test writes.
SRC = TESTS.parent / "src"

TABLE = "session_response"

# ---------------------------------------------------------------------------
# Half one: the reads
# ---------------------------------------------------------------------------

#: Two runs with run proof ``yes`` (``fixtures/README.md``); ``strap_run_hrv`` is a 1 Hz
#: chest-strap run whose summary is ``computed`` with band minutes.
RUNS = ("sample_run.fit", "strap_run_hrv.fit")
#: The durations a run is tagged a race in: 20 to 60 min, inside the threshold band (20 minutes to
#: 2 hours, ``metrics/threshold_pace.py``), so ``sample_run`` is tagged and the 100-minute
#: ``strap_run_hrv`` is not.
RACE_BAND_S = (1200.0, 3600.0)
#: A made-up zone with no daylight saving; not the athlete's.
ZONE = "Asia/Tokyo"
#: A made-up goal race: a flat 10 km, 60 days after the frozen clock.
GOAL_DISTANCE_M = 10000.0
GOAL_DAYS_AHEAD = 60
#: The made-up decoupling every rewritten body carries.
REWRITTEN_DECOUPLING_PCT = 7.25
#: How every rewritten steady and band minute's ``hr`` and ``ef`` move.
REWRITTEN_HR_STEP = 7
REWRITTEN_EF_FACTOR = 1.5
#: The made-up fade every rewritten ``computed`` body carries (F040 reference section 2's keys).
REWRITTEN_FADE = {
    "fade_pct": 4.5,
    "ef_first": 1.2,
    "ef_final": 1.146,
    "minutes_first": 20,
    "minutes_final": 20,
    "minutes_total": 95,
    "median_steady_gap_s_km": 330.0,
}
#: The ``GET /state`` entries computed from the saved rows themselves (F039 and F040 reference section 8):
#: the reads compare ``/state`` with these entries taken out, every other byte still equal.
STATE_ENTRIES_FROM_ROWS = ("running_economy", "durability")


class _Read:
    """One reply: its status and its body bytes. It prints its length, never its body."""

    __slots__ = ("body", "status")

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self.body = body

    def __repr__(self) -> str:
        return f"<{self.status}, {len(self.body)} bytes>"


class Rows(NamedTuple):
    """The table's rows beside a stage's reads: every row, and the ``computed`` rows with at least
    one band minute."""

    saved: int
    computed_with_band: int


class Witness(NamedTuple):
    """What the one walk read: route -> reply for the empty store and the three stages, the rows
    beside each stage, the stored sessions, the recompute statuses and the rewritten row count."""

    empty: dict[str, _Read]
    a: dict[str, _Read]
    b: dict[str, _Read]
    c: dict[str, _Read]
    rows: dict[str, Rows]
    sessions: int
    recomputed: list[int]
    rewritten: int
    threshold_pace: object
    #: stage -> the ``GET /state`` entries computed from the rows (name -> the entry's JSON).
    entries: dict[str, dict[str, str]]

    def show(self, *stages: str) -> None:
        for stage in stages:
            print(f"  {stage}: {getattr(self, stage)}")
        print(f"  {TABLE} rows beside each stage's reads: {self.rows}")
        print(
            f"  sessions {self.sessions}, recompute statuses {self.recomputed}, rows rewritten {self.rewritten}"
        )


def _serve(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> None:
    """Point the app at the scratch store ``data_dir`` with this file's zone, and check that it
    took."""
    config = AppConfig(
        host="127.0.0.1",
        port=8000,
        data_dir=data_dir,
        resting_hrv_profile_names=[],
        threshold_workout_names=[],
        athlete_timezone=ZONE,
    )
    monkeypatch.setattr(db.config_module, "load_config", lambda *a, **k: config)
    db._load_config_cached.cache_clear()
    assert db._load_config_cached().data_dir == data_dir


def _routes(session_ids: list[str]) -> list[str]:
    return ["/state", "/metrics/load", *(f"/sessions/{sid}/load" for sid in session_ids), "/goal"]


def _without_row_entries(content: bytes) -> tuple[bytes, dict[str, str]]:
    """A ``GET /state`` body with the entries read from the saved rows (``STATE_ENTRIES_FROM_ROWS``)
    taken out of ``determinants``, re-encoded as the app encodes JSON (compact, UTF-8), so every
    other byte is still compared, and the entries taken out (name -> the entry re-encoded the same
    way). Each listed entry must be served: a name missing from the reply is a failure, not a
    silent pass."""
    body = json.loads(content)
    names = [entry.get("name") for entry in body["determinants"]]
    missing = [name for name in STATE_ENTRIES_FROM_ROWS if name not in names]
    assert missing == [], f"GET /state serves no {missing} entry"

    def encode(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    taken = {e["name"]: encode(e) for e in body["determinants"] if e.get("name") in STATE_ENTRIES_FROM_ROWS}
    body["determinants"] = [e for e in body["determinants"] if e.get("name") not in STATE_ENTRIES_FROM_ROWS]
    return encode(body).encode("utf-8"), taken


def _read_all(
    client: TestClient, routes: list[str], entries: dict[str, str] | None = None
) -> dict[str, _Read]:
    """Every route's reply; the ``GET /state`` entries taken out are put in ``entries`` when given."""
    reads = {}
    for route in routes:
        reply = client.get(route)
        content = reply.content
        if route == "/state" and reply.status_code == 200:
            content, taken = _without_row_entries(content)
            if entries is not None:
                entries.update(taken)
        reads[route] = _Read(reply.status_code, content)
    return reads


def _rows() -> Rows:
    """The table's rows in the store the app serves (``db.get_connection`` reads the same config)."""
    conn = db.get_connection()
    try:
        saved = conn.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0]
        computed = conn.execute(
            f"SELECT COUNT(*) FROM {TABLE} WHERE status = 'computed' "
            "AND json_extract(body, '$.band_minutes') > 0"
        ).fetchone()[0]
    finally:
        conn.close()
    return Rows(saved, computed)


def _read_stage(client: TestClient, routes: list[str]) -> tuple[dict[str, _Read], Rows, dict[str, str]]:
    """One stage: every read, with the rows they were served beside, counted before and after, and
    the ``GET /state`` entries computed from those rows."""
    rows = _rows()
    entries: dict[str, str] = {}
    reads = _read_all(client, routes, entries)
    rows_again = _rows()
    assert rows_again == rows, f"the {TABLE} rows were {rows} before the reads and {rows_again} after"
    return reads, rows, entries


def differing_halves(first: dict[str, _Read], second: dict[str, _Read]) -> list[tuple[str, str]]:
    """Which half of which route's reply differs between two reads, the body compared as bytes."""
    assert sorted(first) == sorted(second), "the two reads are of different routes"
    differing = []
    for route, read in first.items():
        if read.status != second[route].status:
            differing.append((route, "status"))
        if read.body != second[route].body:
            differing.append((route, "body"))
    return differing


def _stored_session(session_id: str) -> tuple[str, dict]:
    conn = db.get_connection()
    try:
        row = conn.execute(
            "SELECT start_time, summary FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    finally:
        conn.close()
    return row["start_time"], json.loads(row["summary"])


def _tag_a_race(client: TestClient, session_ids: list[str]) -> str:
    """Tag the one stored run whose duration lies in the threshold band as a race, as
    ``support/goal_seed.py`` does: Connect's start second, distance 0.5 % long, duration 0.5 %
    short."""
    in_band = []
    for session_id in session_ids:
        start, summary = _stored_session(session_id)
        if RACE_BAND_S[0] <= summary["duration_s"] <= RACE_BAND_S[1]:
            in_band.append((session_id, start, summary))
    assert len(in_band) >= 1, "no stored run lasts 20 to 60 min, so no race can give a threshold pace"
    session_id, start, summary = in_band[0]
    item = {
        "connect_activity_id": 5000 + int(hashlib.sha256(session_id.encode()).hexdigest()[:6], 16),
        "start_time": datetime.fromisoformat(start).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "distance_m": summary["distance_m"] * 1.005,
        "duration_s": summary["duration_s"] * 0.995,
        "race": True,
    }
    reply = client.put("/race-tags", json={"items": [item]})
    assert reply.status_code == 200, f"PUT /race-tags: {reply.status_code}"
    assert [i["session_id"] for i in reply.json()["items"]] == [session_id], (
        "the race tag matched another run"
    )
    return session_id


def _rewritten_minute(minute: dict) -> dict:
    """A saved minute (of ``steady`` or ``band``) with other ``hr`` and ``ef`` values."""
    return {**minute, "hr": minute["hr"] + REWRITTEN_HR_STEP, "ef": minute["ef"] * REWRITTEN_EF_FACTOR}


def _rewrite_every_row() -> int:
    """Rewrite every saved body with other values: band and steady minutes doubled, the band list
    doubled to match (a ``computed`` row's ``band_minutes`` always equals its list's length, so
    the rows stay readable and the entries computed from them move by value), a decoupling set;
    each ``steady`` and ``band`` minute's ``hr`` and ``ef``
    changed (the ``steady`` list kept the same length); and on every ``computed`` row a made-up
    ``fade`` (``REWRITTEN_FADE``) with ``fade_unavailable`` null. Returns how many bodies
    changed."""
    conn = db.get_connection()
    try:
        rows = conn.execute(f"SELECT session_id, body FROM {TABLE}").fetchall()
        changed = 0
        with conn:
            for row in rows:
                body = json.loads(row["body"])
                body["band_minutes"] = 2 * (body.get("band_minutes") or 0) + 1
                body["steady_minutes"] = 2 * (body.get("steady_minutes") or 0) + 1
                body["steady"] = [_rewritten_minute(m) for m in body.get("steady") or []]
                band = [_rewritten_minute(m) for m in body.get("band") or []]
                body["band"] = band + band + band[:1] if band else band
                if band or body.get("status") == "computed":
                    body["band_minutes"] = len(body["band"])
                body["decoupling_pct"] = REWRITTEN_DECOUPLING_PCT
                body["decoupling_unavailable"] = None
                if body.get("status") == "computed":
                    body["fade"] = dict(REWRITTEN_FADE)
                    body["fade_unavailable"] = None
                    body["fade_minutes"] = None
                text = json.dumps(body)
                if text != row["body"]:
                    changed += 1
                conn.execute(f"UPDATE {TABLE} SET body = ? WHERE session_id = ?", (text, row["session_id"]))
    finally:
        conn.close()
    return changed


def _walk_the_scenario(root: Path, monkeypatch: pytest.MonkeyPatch) -> Witness:
    zone = ZoneInfo(ZONE)
    _serve(monkeypatch, root / "data")
    with TestClient(app) as client:
        for run in RUNS:
            reply = client.post("/sessions", files={"file": ("upload.fit", (FIXTURES / run).read_bytes())})
            assert reply.status_code == 201, f"POST /sessions {run}: {reply.status_code}"
        page = client.get("/sessions", params={"limit": 200})
        assert page.status_code == 200, f"GET /sessions: {page.status_code}"
        items = page.json()["items"]
        assert len(items) == len(RUNS), "GET /sessions lists another number of sessions than were posted"
        session_ids = sorted(item["session_id"] for item in items)
        starts = [datetime.fromisoformat(item["start_time"]) for item in items]
    now = (max(starts).astimezone(UTC) + timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    monkeypatch.setattr(main_module, "_utcnow", lambda: now)
    today = now.astimezone(zone).date()
    routes = _routes(session_ids)

    # The same routes on an empty store under the same clock: what "not empty" is judged against.
    _serve(monkeypatch, root / "empty")
    with TestClient(app) as client:
        empty = _read_all(client, routes)

    _serve(monkeypatch, root / "data")
    with TestClient(app) as client:
        _tag_a_race(client, session_ids)
        race = {"distance_m": GOAL_DISTANCE_M, "date": (today + timedelta(days=GOAL_DAYS_AHEAD)).isoformat()}
        goal = client.put("/goal", json={"race": race})
        assert goal.status_code == 200, f"PUT /goal: {goal.status_code}"
        state = client.get("/state")
        assert state.status_code == 200, f"GET /state: {state.status_code}"
        threshold = next(
            (
                entry
                for entry in state.json()["determinants"]
                if entry.get("name") == "functional_threshold_pace"
            ),
            None,
        )

        uploaded = _rows()
        conn = db.get_connection()
        try:
            with conn:
                conn.execute(f"DELETE FROM {TABLE}")
        finally:
            conn.close()
        a, rows_a, entries_a = _read_stage(client, routes)

        recomputed = [client.post(f"/sessions/{sid}/response/recompute").status_code for sid in session_ids]
        b, rows_b, entries_b = _read_stage(client, routes)

        rewritten = _rewrite_every_row()
        c, rows_c, entries_c = _read_stage(client, routes)
    return Witness(
        empty=empty,
        a=a,
        b=b,
        c=c,
        rows={"uploaded": uploaded, "a": rows_a, "b": rows_b, "c": rows_c},
        sessions=len(session_ids),
        recomputed=recomputed,
        rewritten=rewritten,
        threshold_pace=threshold,
        entries={"a": entries_a, "b": entries_b, "c": entries_c},
    )


@pytest.fixture(scope="module")
def witness(tmp_path_factory: pytest.TempPathFactory) -> Witness:
    """The scenario, walked once on scratch stores under pytest's temporary directory. The config
    and the frozen clock are undone here, before a test body runs."""
    root = tmp_path_factory.mktemp("response_feeds_nothing")
    with pytest.MonkeyPatch.context() as patch:
        walked = _walk_the_scenario(root, patch)
    db._load_config_cached.cache_clear()
    return walked


def test_ac12_state_load_chart_session_loads_and_goal_are_byte_equal_after_the_fill(witness: Witness) -> None:
    witness.show("a", "b")
    assert witness.recomputed == [200] * witness.sessions
    assert differing_halves(witness.a, witness.b) == []


def test_the_table_is_empty_before_the_first_read(witness: Witness) -> None:
    """The uploads saved rows (``persist``'s step), and the walk deleted them before read A."""
    witness.show("a")
    assert witness.rows["uploaded"].saved == witness.sessions
    assert witness.rows["a"] == Rows(0, 0)


def test_the_stage_witness_holds_rows_after_the_fill(witness: Witness) -> None:
    witness.show("b")
    assert witness.rows["b"].saved == witness.sessions
    assert witness.rows["b"].computed_with_band >= 1


def test_rewritten_rows_leave_the_reads_byte_equal(witness: Witness) -> None:
    witness.show("a", "c")
    assert witness.rewritten == witness.sessions
    assert witness.rows["c"].saved == witness.sessions
    assert differing_halves(witness.a, witness.c) == []
    assert differing_halves(witness.b, witness.c) == []


def test_the_rewrite_moves_the_economy_and_durability_entries(witness: Witness) -> None:
    """So that the byte equality of everything else is not vacuous: the rewritten rows moved each
    ``GET /state`` entry computed from them (``STATE_ENTRIES_FROM_ROWS``) between read B and read
    C, while the rest of ``/state`` stayed byte-equal."""
    witness.show("b", "c")
    lengths = {
        stage: {name: len(entry) for name, entry in witness.entries[stage].items()} for stage in ("b", "c")
    }
    print(f"  entry lengths: {lengths}")
    assert sorted(witness.entries["b"]) == sorted(witness.entries["c"]) == sorted(STATE_ENTRIES_FROM_ROWS)
    unmoved = [
        name for name in STATE_ENTRIES_FROM_ROWS if witness.entries["b"][name] == witness.entries["c"][name]
    ]
    assert unmoved == [], "the rewrite did not move these entries"
    unavailable = {name: json.loads(entry)["unavailable"] for name, entry in witness.entries["c"].items()}
    print(f"  unavailable at read C: {unavailable}")
    assert "rows_unreadable" not in unavailable.values(), (
        "the rewritten rows moved an entry only by being unreadable"
    )
    assert differing_halves({"/state": witness.b["/state"]}, {"/state": witness.c["/state"]}) == []


def _assumptions(content: bytes) -> list[list[str]]:
    """Every ``assumptions`` list in a JSON body, wherever it sits."""
    found: list[list[str]] = []

    def walk(value: object) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                if key == "assumptions":
                    found.append(inner)
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk(json.loads(content))
    return found


def _goal_is_byte_equal_and_assumes(witness: Witness, assumption: str) -> None:
    witness.show("a", "b", "c")
    goal = {stage: getattr(witness, stage)["/goal"] for stage in ("a", "b", "c")}
    assert {stage: read.status for stage, read in goal.items()} == dict.fromkeys(goal, 200)
    assert goal["a"].body == goal["b"].body == goal["c"].body, "GET /goal's bytes moved with the rows"
    lists = _assumptions(goal["a"].body)
    print(f"  /goal assumptions lists: {lists}")
    assert len(lists) == 1 and assumption in lists[0]


def test_f039_ac10_goal_is_byte_equal_and_lists_no_economy_adjustment(witness: Witness) -> None:
    _goal_is_byte_equal_and_assumes(witness, "no_economy_adjustment")


def test_f040_ac10_goal_is_byte_equal_and_lists_no_durability_adjustment(witness: Witness) -> None:
    _goal_is_byte_equal_and_assumes(witness, "no_durability_adjustment")


def test_the_reads_are_not_an_empty_stores(witness: Witness) -> None:
    """So that "the same" cannot mean "both empty": every read is a 200 that differs from the same
    route's reply on an empty store under the same clock, and ``GET /state`` serves a threshold
    pace from the tagged race."""
    witness.show("empty", "a")
    assert {route: read.status for route, read in witness.a.items()} == dict.fromkeys(witness.a, 200)
    same_as_empty = [
        route
        for route in witness.a
        if (witness.a[route].status, witness.a[route].body)
        == (witness.empty[route].status, witness.empty[route].body)
    ]
    assert same_as_empty == [], "these routes serve an empty store's reply"
    assert isinstance(witness.threshold_pace, dict), "GET /state serves no functional_threshold_pace entry"
    assert (witness.threshold_pace.get("estimate") or {}).get("value") is not None, (
        "the tagged race gave no threshold pace"
    )


def test_a_changed_body_is_reported() -> None:
    """The comparison is of bytes: one changed byte with the same status is a difference."""
    first = {"/state": _Read(200, b'{"a":1}'), "/goal": _Read(200, b"{}")}
    second = {"/state": _Read(200, b'{"a":2}'), "/goal": _Read(200, b"{}")}
    assert differing_halves(first, second) == [("/state", "body")]


# ---------------------------------------------------------------------------
# Half two: the scan
# ---------------------------------------------------------------------------

#: The words the string rule looks for anywhere inside a string, in lower case: the table and the
#: F037 body keys.
WORDS = (TABLE, "band_minutes", "steady_minutes", "decoupling_pct", "hr_at_reference_bpm")
#: The words the string rule looks for as exact keys (a string constant equal to the word, in lower
#: case): the F038 steady list and tied fields, the F040 saved fade, and the two ``GET /state``
#: entries computed from the rows (F039, F040).
KEYS = ("steady", "tied", "fade", "running_economy", "durability")
#: The keys of the saved fade (F040 reference section 2), with ``fade_unavailable`` and
#: ``fade_minutes`` saved beside it; the string rule looks for each as a whole token (no word
#: character either side), so ``riegel_b``'s ``fade_days`` is not one.
FADE_KEYS = (
    "fade_pct",
    "ef_first",
    "ef_final",
    "minutes_first",
    "minutes_final",
    "minutes_total",
    "median_steady_gap_s_km",
    "fade_unavailable",
    "fade_minutes",
)
_FADE_TOKEN = re.compile(r"(?<!\w)(?:" + "|".join(FADE_KEYS) + r")(?!\w)")
#: The names the name rule looks for: the store functions, the store's writer and body helper,
#: the ``GET /state`` response rows reader, and the table-name constant the store's SQL is built
#: from.
STORE_NAMES = (
    "read_session_response_inputs",
    "_session_response_body",
    "_save_session_response",
    "recompute_session_response",
    "list_session_response_inputs",
    "_write_session_response",
    "_computed_body",
    "_state_response_rows_in",
    "SESSION_RESPONSE_TABLE",
    "response_rows",
    "response_window",
    "_state_response_window",
    "weekly",
    "FIXED_MEDIANS",
)
STRING, NAME = "string", "name"
#: The unit name of a file's code outside any function, and of a whole allowed file.
MODULE = "<module>"
WHOLE_FILE = "*"

DB = "runcoach_api/db.py"
MAIN = "runcoach_api/main.py"
SCHEMAS = "runcoach_api/schemas.py"
STEADY = "runcoach_api/metrics/steady_response.py"
WEEKS = "runcoach_api/metrics/response_weeks.py"
SESSION_LOAD = "runcoach_api/metrics/session_load.py"
LOAD_CHART = "runcoach_api/metrics/load_chart.py"
FADE = "runcoach_api/metrics/long_run_fade.py"
DURABILITY = "runcoach_api/metrics/durability.py"
ECONOMY = "runcoach_api/metrics/running_economy.py"
PACE_TARGET = "runcoach_api/metrics/pace_target.py"
RIEGEL = "runcoach_api/metrics/riegel_b.py"
BUILDUP_ROWS = "runcoach_api/metrics/buildup_rows.py"
#: The build-up route's one reading of the fixed-band weeks (F041 reference section 8): the
#: statement binding ``weeks`` to the ``weeks`` of a ``weekly(...)`` reply, labelled by its subscript.
BUILDUPS_WEEKS = "weeks = <Subscript>"

#: Every unit that may be marked, as (file, unit, statement) -> the rules that mark it today.
#: ``statement`` is the label of a module statement and empty otherwise; ``WHOLE_FILE`` allows
#: every unit of the file, and the rules beside it are the union over the file.
ALLOWED: dict[tuple[str, str, str], frozenset[str]] = {
    # main.py: the POST response route and its reply builder.
    (MAIN, "recompute_session_response", ""): frozenset({NAME}),
    (MAIN, "_session_response_reply", ""): frozenset({STRING}),
    # db.py: the schema statement, persist's step and the F037 section.
    (DB, MODULE, "_SCHEMA_DDL"): frozenset({STRING}),
    (DB, "persist", "call _save_session_response"): frozenset({NAME}),
    (DB, "read_state_inputs", "response_rows = call _state_response_rows_in"): frozenset({NAME}),
    # read_state_inputs: the test of the window and the snapshot it returns with the rows. Its two
    # ``if`` headers share a label, so the window's test is allowed as ``<If> (again)``.
    (DB, "read_state_inputs", "<If> (again)"): frozenset({NAME}),
    (DB, "read_state_inputs", "return call StateInputs"): frozenset({NAME}),
    # main.py: GET /state asks _riegel_at for the rows in its window and hands them to the economy
    # and durability builders; _riegel_at passes the window on and the rows back. The goal routes
    # call _riegel_at with no window, so their rows are empty.
    (MAIN, "get_state", "at = call _riegel_at"): frozenset({NAME}),
    (MAIN, "get_state", "return call StateModel"): frozenset({NAME}),
    (MAIN, "_riegel_at", "<If>"): frozenset({NAME}),
    (MAIN, "_riegel_at", "cs['response_window'] = <Name>"): frozenset({NAME}),
    (MAIN, "_riegel_at", "return call RiegelAt"): frozenset({NAME}),
    # The build-up row's cost of work (F041) reads a week's fixed-band HR in this one statement.
    (BUILDUP_ROWS, "_week_value", "hr = call finite"): frozenset({STRING}),
    (DB, MODULE, "SESSION_RESPONSE_TABLE"): frozenset({STRING}),
    (DB, "_session_response_body", ""): frozenset({NAME}),
    (DB, "_write_session_response", ""): frozenset({NAME}),
    (DB, "_computed_body", ""): frozenset({NAME}),
    (DB, "_save_session_response", ""): frozenset({STRING, NAME}),
    (DB, "recompute_session_response", ""): frozenset({NAME}),
    (DB, "list_session_response_inputs", ""): frozenset({NAME}),
    (DB, MODULE, "_NO_SESSION_RESPONSE_TABLE (computed)"): frozenset({NAME}),
    (DB, "read_response_inputs", ""): frozenset({NAME}),
    (DB, "_state_response_rows_in", ""): frozenset({NAME}),
    # db.py: the build-up report's snapshot reader (F041), allowed only its read of the saved
    # bodies over the whole history.
    (DB, "read_buildup_inputs", "response_sessions = call list_session_response_inputs"): frozenset({NAME}),
    # main.py: the fixed-band weeks (response_weeks.weekly and its FIXED_MEDIANS), read once by each
    # of their three readers: GET /metrics/response (the weeks, then its non-finite medians served
    # null), the GET /state economy builder (F039) and the build-up route (F041, no thresholds).
    (MAIN, "get_response_metrics", "reply = call weekly"): frozenset({NAME}),
    (MAIN, "get_response_metrics", "call update"): frozenset({NAME}),
    (MAIN, "_economy_determinant", "reply = call weekly"): frozenset({NAME}),
    (MAIN, "get_buildups", BUILDUPS_WEEKS): frozenset({NAME}),
    # main.py: the GET /state economy and durability builders (F039, F040), which name their entry;
    # the economy builder's two returns (the entry, and the rows_unreadable one) share a label.
    (MAIN, "_economy_determinant", "return call RunningEconomyDeterminant (again)"): frozenset({STRING}),
    (MAIN, "_durability_determinant", ""): frozenset({STRING}),
    # The rules, the fade, the weekly view and the durability level, whole.
    (STEADY, WHOLE_FILE, ""): frozenset({STRING}),
    (WEEKS, WHOLE_FILE, ""): frozenset({STRING}),
    (FADE, WHOLE_FILE, ""): frozenset({STRING}),
    (DURABILITY, WHOLE_FILE, ""): frozenset({STRING}),
    # The served models whose Literal holds ``too_few_band_minutes``, and those that name the two
    # GET /state entries or the saved fade's ``fade_pct``.
    (SCHEMAS, MODULE, "class SessionResponseRow"): frozenset({STRING}),
    (SCHEMAS, MODULE, "class ResponseRun"): frozenset({STRING}),
    (SCHEMAS, MODULE, "class RunningEconomyDeterminant"): frozenset({STRING}),
    (SCHEMAS, MODULE, "class DurabilityValue"): frozenset({STRING}),
    (SCHEMAS, MODULE, "class DurabilityDeterminant"): frozenset({STRING}),
}

#: Every statement-level allowance the name rule marks, with each counted-name reference in it
#: labelled by where it sits (``_reference_label``): an allowed statement may hold these references
#: and no other, so a second reader written inside it (``readiness=_readiness_from(at.response_rows)``
#: in ``get_state``'s return) is a finding although the statement keeps its label.
REFERENCES: dict[tuple[str, str, str], tuple[str, ...]] = {
    (DB, "persist", "call _save_session_response"): ("call _save_session_response",),
    (DB, "read_state_inputs", "response_rows = call _state_response_rows_in"): (
        "call _state_response_rows_in",
        "call _state_response_rows_in",
    ),
    (DB, "read_state_inputs", "<If> (again)"): ("-",),
    (DB, "read_state_inputs", "return call StateInputs"): ("call StateInputs",),
    (MAIN, "get_state", "at = call _riegel_at"): ("response_window=, call _state_response_window",),
    (MAIN, "get_state", "return call StateModel"): (
        "determinants=, call _durability_determinant",
        "determinants=, call _economy_determinant",
    ),
    (MAIN, "_riegel_at", "<If>"): ("-",),
    (MAIN, "_riegel_at", "cs['response_window'] = <Name>"): ("-",),
    (MAIN, "_riegel_at", "return call RiegelAt"): ("response_rows=, call RiegelAt",),
    (DB, "read_buildup_inputs", "response_sessions = call list_session_response_inputs"): (
        "call list_session_response_inputs",
    ),
    (MAIN, "get_response_metrics", "reply = call weekly"): ("call weekly",),
    (MAIN, "get_response_metrics", "call update"): ("call update",),
    (MAIN, "_economy_determinant", "reply = call weekly"): ("call weekly",),
    (MAIN, "get_buildups", BUILDUPS_WEEKS): ("call weekly",),
}

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


class Finding(NamedTuple):
    """One rule marking one unit: where, which rule, and the first line it fired on; for the name
    rule in a statement-level allowance, each counted-name reference labelled by where it sits."""

    file: str
    unit: str
    statement: str
    how: str
    line: int
    references: tuple[str, ...] = ()

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.file, self.unit, self.statement)

    @property
    def place(self) -> tuple[str, str, str, str]:
        return (self.file, self.unit, self.statement, self.how)


def _docstring_of(node: ast.AST) -> ast.stmt | None:
    """The docstring statement of a module, class or function, when it has one."""
    if not isinstance(node, (ast.Module, ast.ClassDef, *_DEFS)) or not node.body:
        return None
    first = node.body[0]
    if not (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)):
        return None
    return first if isinstance(first.value.value, str) else None


def _all_code(node: ast.AST) -> Iterator[ast.AST]:
    """``node`` and every node under it, nested functions included, docstrings left out."""
    yield node
    docstring = _docstring_of(node)
    for child in ast.iter_child_nodes(node):
        if child is not docstring:
            yield from _all_code(child)


def _is_literal(value: ast.AST) -> bool:
    if isinstance(value, ast.Constant):
        return True
    if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_literal(element) for element in value.elts)
    return False


def _statement_label(statement: ast.stmt) -> str:
    """How a top-level statement is named: the assigned name for a literal, that name with
    ``(computed)`` otherwise, ``class Name`` for a class, the statement's kind in angle brackets
    for anything else."""
    target, value = None, None
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target, value = statement.targets[0], statement.value
    elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
        target, value = statement.target, statement.value
    if isinstance(target, ast.Name) and value is not None:
        return target.id if _is_literal(value) else f"{target.id} (computed)"
    if isinstance(statement, ast.ClassDef):
        return f"class {statement.name}"
    return f"<{type(statement).__name__}>"


def _names_bound(statement: ast.stmt) -> set[str]:
    """The names a top-level statement binds by assignment."""
    if isinstance(statement, ast.Assign):
        targets = statement.targets
    elif isinstance(statement, ast.AugAssign) or (
        isinstance(statement, ast.AnnAssign) and statement.value is not None
    ):
        targets = [statement.target]
    else:
        return set()
    names = (node for target in targets for node in ast.walk(target) if isinstance(node, ast.Name))
    return {name.id for name in names if isinstance(name.ctx, ast.Store)}


def _split(tree: ast.Module) -> tuple[list[tuple[str, ast.AST]], list[tuple[str, list[ast.AST]]]]:
    """A file's units: its outermost functions as (qualified name, node), and its module statements
    as (label, the nodes of that statement outside any function). A name bound by more than one
    top-level statement is labelled ``<name> (assigned again)``: an allowed name covers one
    statement."""
    functions: list[tuple[str, ast.AST]] = []
    module: list[tuple[str, list[ast.AST]]] = []

    def outside(node: ast.AST, prefix: str, sink: list[ast.AST]) -> None:
        if isinstance(node, _DEFS):
            functions.append((prefix + node.name, node))
            return
        sink.append(node)
        docstring = _docstring_of(node)
        inner = f"{prefix}{node.name}." if isinstance(node, ast.ClassDef) else prefix
        for child in ast.iter_child_nodes(node):
            if child is not docstring:
                outside(child, inner, sink)

    module_docstring = _docstring_of(tree)
    statements = [statement for statement in tree.body if statement is not module_docstring]
    bound = Counter(name for statement in statements for name in _names_bound(statement))
    for statement in statements:
        sink: list[ast.AST] = []
        outside(statement, "", sink)
        if sink:
            label = _statement_label(statement)
            name = label.removesuffix(" (computed)")
            module.append((f"{label} (assigned again)" if bound[name] > 1 else label, sink))
    return functions, module


#: The statements that hold other statements; their own header (an ``if``'s test, a ``with``'s
#: items, a ``for``'s target and iterable, an ``except``'s type) is one statement of its own.
_COMPOUND = (
    ast.If,
    ast.While,
    ast.For,
    ast.AsyncFor,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.TryStar,
    ast.Match,
    ast.ExceptHandler,
    ast.match_case,
)


def _value_label(value: ast.AST | None) -> str:
    """A value by its callee (``call name``) when it is a call, awaited or not, else by its kind."""
    if isinstance(value, ast.Await):
        value = value.value
    if isinstance(value, ast.Call):
        func = value.func
        if isinstance(func, ast.Name):
            return f"call {func.id}"
        if isinstance(func, ast.Attribute):
            return f"call {func.attr}"
        return f"call <{type(func).__name__}>"
    return f"<{type(value).__name__}>"


def _function_statement_label(statement: ast.stmt) -> str:
    """How a simple statement inside a function is named, stable under formatting: a call by its
    callee (``call _save_session_response``), an assignment by its targets and its value's label
    (``rows = call reader``), a ``return`` by its value's label, a nested ``def`` or class by its
    name, anything else by its kind in angle brackets."""
    if isinstance(statement, ast.Expr):
        return _value_label(statement.value)
    if isinstance(statement, ast.Assign):
        targets = " = ".join(ast.unparse(target) for target in statement.targets)
        return f"{targets} = {_value_label(statement.value)}"
    if isinstance(statement, (ast.AnnAssign, ast.AugAssign)) and statement.value is not None:
        operator = "=" if isinstance(statement, ast.AnnAssign) else f"<{type(statement.op).__name__}>="
        return f"{ast.unparse(statement.target)} {operator} {_value_label(statement.value)}"
    if isinstance(statement, ast.Return):
        return "return" if statement.value is None else f"return {_value_label(statement.value)}"
    if isinstance(statement, (*_DEFS, ast.ClassDef)):
        return f"{'class' if isinstance(statement, ast.ClassDef) else 'def'} {statement.name}"
    return f"<{type(statement).__name__}>"


def _function_statements(function: ast.AST) -> list[tuple[str, list[ast.AST]]]:
    """A function split into its simple statements as (label, nodes), for a function an allowance
    names one statement of. A compound statement's header counts as one statement labelled by its
    kind (``<With>``), and its body's statements are split in turn; a nested ``def`` or lambda stays
    inside the statement that holds it; the signature (decorators, defaults, annotations) is
    ``<signature>``. A label borne by more than one statement is ``<label> (again)`` on all of them,
    so an allowed label covers one statement only and a copy of it, placed before or after, is
    never allowed."""
    entries: list[tuple[str, list[ast.AST]]] = []

    def visit(statement: ast.AST) -> None:
        if isinstance(statement, _COMPOUND):
            header: list[ast.AST] = []
            inner: list[ast.AST] = []
            for child in ast.iter_child_nodes(statement):
                if isinstance(child, (ast.stmt, ast.excepthandler, ast.match_case)):
                    inner.append(child)
                else:
                    header.extend(_all_code(child))
            if header:
                entries.append((f"<{type(statement).__name__}>", header))
            for child in inner:
                visit(child)
            return
        entries.append((_function_statement_label(statement), list(_all_code(statement))))

    signature = [
        node
        for part in (*function.decorator_list, function.args, function.returns)
        if part is not None
        for node in _all_code(part)
    ]
    if signature:
        entries.append(("<signature>", signature))
    docstring = _docstring_of(function)
    for statement in function.body:
        if statement is not docstring:
            visit(statement)
    count = Counter(label for label, _ in entries)
    grouped: dict[str, list[ast.AST]] = {}
    for label, nodes in entries:
        grouped.setdefault(f"{label} (again)" if count[label] > 1 else label, []).extend(nodes)
    return list(grouped.items())


def _split_functions() -> set[tuple[str, str]]:
    """The (file, function) pairs an allowance names one statement of: judged statement by
    statement."""
    return {
        (file, unit) for file, unit, statement in ALLOWED if statement and unit not in (MODULE, WHOLE_FILE)
    }


def _counted(text: str) -> bool:
    """Whether a lower-cased string holds a counted word: a ``WORDS`` word anywhere, a ``KEYS``
    word as the whole string, or a ``FADE_KEYS`` key as a whole token."""
    return any(word in text for word in WORDS) or text in KEYS or _FADE_TOKEN.search(text) is not None


def _marks(nodes: Iterator[ast.AST] | list[ast.AST]) -> dict[str, int]:
    """The rules that mark these nodes: rule -> the first line it fired on."""
    marks: dict[str, int] = {}

    def mark(how: str, node: ast.AST) -> None:
        line = getattr(node, "lineno", 0)
        marks[how] = min(marks.get(how, line), line)

    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            text = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
            if _counted(text.lower()):
                mark(STRING, node)
        elif _is_store_name(node):
            mark(NAME, node)
    return marks


def _is_store_name(node: ast.AST) -> bool:
    """Whether the name rule marks ``node``: a reference to a ``STORE_NAMES`` name."""
    return (
        (isinstance(node, ast.Name) and node.id in STORE_NAMES and not isinstance(node.ctx, ast.Store))
        or (isinstance(node, ast.Attribute) and node.attr in STORE_NAMES)
        or (isinstance(node, ast.alias) and node.name.rpartition(".")[2] in STORE_NAMES)
    )


def _reference_label(node: ast.AST, parents: dict[ast.AST, ast.AST], inside: set[int]) -> str:
    """Where a counted-name reference sits in its statement: the innermost keyword argument holding
    it (``determinants=``) and the innermost call holding it (``call _economy_determinant``), each
    left out when there is none, ``-`` when there is neither. ``inside`` is the statement's nodes."""
    keyword = call = None
    current = parents.get(node)
    while current is not None and id(current) in inside:
        if keyword is None and isinstance(current, ast.keyword):
            keyword = f"{current.arg}="
        if call is None and isinstance(current, ast.Call):
            call = _value_label(current)
        current = parents.get(current)
    return ", ".join(part for part in (keyword, call) if part) or "-"


def _references(nodes: list[ast.AST], parents: dict[ast.AST, ast.AST]) -> tuple[str, ...]:
    """Every counted-name reference among a statement's nodes, labelled, sorted."""
    inside = {id(node) for node in nodes}
    return tuple(sorted(_reference_label(node, parents, inside) for node in nodes if _is_store_name(node)))


def scan(src: Path) -> tuple[dict[str, int], list[Finding]]:
    """Every ``.py`` file under ``src`` as file -> unit count, and every finding in them."""
    report: dict[str, int] = {}
    findings: list[Finding] = []
    split = _split_functions()
    for path in sorted(src.rglob("*.py")):
        file = path.relative_to(src).as_posix()
        tree = ast.parse(path.read_bytes(), filename=file)
        functions, module = _split(tree)
        report[file] = len(functions) + (1 if tree.body else 0)
        for statement, nodes in module:
            for how, line in sorted(_marks(nodes).items()):
                findings.append(Finding(file, MODULE, statement, how, line))
        for name, node in functions:
            if (file, name) in split:
                parents = {child: parent for parent in ast.walk(node) for child in ast.iter_child_nodes(parent)}
                for statement, nodes in _function_statements(node):
                    for how, line in sorted(_marks(nodes).items()):
                        references = _references(nodes, parents) if how == NAME else ()
                        findings.append(Finding(file, name, statement, how, line, references))
                continue
            for how, line in sorted(_marks(_all_code(node)).items()):
                findings.append(Finding(file, name, "", how, line))
    return report, findings


def _allowed_rules(finding: Finding) -> frozenset[str]:
    return ALLOWED.get(finding.key, ALLOWED.get((finding.file, WHOLE_FILE, ""), frozenset()))


def _references_differ(finding: Finding) -> bool:
    """Whether a name-rule finding at a statement-level allowance holds other references than
    ``REFERENCES`` lists for it (an allowance it does not list allows none)."""
    if finding.how != NAME or finding.key not in ALLOWED or finding.statement == "" or finding.unit == MODULE:
        return False
    return finding.references != REFERENCES.get(finding.key, ())


def not_allowed(findings: list[Finding]) -> list[Finding]:
    """The findings ``ALLOWED`` does not cover: a unit off the list, a listed unit marked by a
    rule not written beside it, or an allowed statement whose counted-name references are not the
    ones ``REFERENCES`` lists."""
    return [
        finding
        for finding in findings
        if finding.how not in _allowed_rules(finding) or _references_differ(finding)
    ]


def stale(findings: list[Finding]) -> dict[tuple[str, str, str], tuple[list[str], list[str]]]:
    """The allowances the tree no longer bears out: key -> (rules allowed, rules found), for every
    key whose found rules differ from the allowed ones. A whole file's found rules are the union
    over its units."""
    found: dict[tuple[str, str, str], set[str]] = {}
    for finding in findings:
        found.setdefault(finding.key, set()).add(finding.how)
        if (finding.file, WHOLE_FILE, "") in ALLOWED:
            found.setdefault((finding.file, WHOLE_FILE, ""), set()).add(finding.how)
    return {
        key: (sorted(hows), sorted(found.get(key, set())))
        for key, hows in ALLOWED.items()
        if frozenset(found.get(key, set())) != hows
    }


def _show(findings: list[Finding]) -> None:
    for finding in findings:
        statement = f" {finding.statement}" if finding.statement else ""
        print(f"  {finding.file}:{finding.line} {finding.unit}{statement}: {finding.how} rule")


def test_no_source_unit_outside_the_allowed_reads_the_response_rows() -> None:
    _report, findings = scan(SRC)
    _show(findings)
    assert [finding.place for finding in not_allowed(findings)] == []


def test_every_source_file_is_scanned() -> None:
    report, _findings = scan(SRC)
    walked = {}
    for folder, _folders, names in os.walk(SRC):
        for name in names:
            if name.endswith(".py"):
                path = Path(folder) / name
                walked[path.relative_to(SRC).as_posix()] = path.read_text(encoding="utf-8")
    for file, units in sorted(report.items()):
        print(f"  {file}: {units} units")
    assert sorted(report) == sorted(walked)
    assert {DB, MAIN, SCHEMAS, STEADY, WEEKS, SESSION_LOAD, LOAD_CHART} <= set(report)
    for file, text in walked.items():
        if not text.strip():
            assert report[file] == 0, file
            continue
        top_level_defs = len(re.findall(r"^(?:async def|def) ", text, flags=re.MULTILINE))
        assert report[file] >= 1 + top_level_defs, (file, report[file], top_level_defs)


def test_the_allowed_list_names_no_unit_that_does_not_exist() -> None:
    _report, findings = scan(SRC)
    for key, hows in ALLOWED.items():
        print(f"  {key}: allowed {sorted(hows)}")
    assert stale(findings) == {}


# --- planted readers, on a copy of the source ------------------------------


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    """A copy of ``runcoach-api/src`` under ``tmp_path``; the planted tests edit this and nothing else."""
    target = tmp_path / "planted_src"
    shutil.copytree(SRC, target, ignore=shutil.ignore_patterns("__pycache__"))
    return target


def _write_planted(path: Path, text: str) -> None:
    resolved = path.resolve()
    assert SRC.resolve() not in resolved.parents, f"refusing to write under the real source: {resolved}"
    resolved.write_text(text, encoding="utf-8")


def _plant_in_function(copy: Path, file: str, function: str, statement: str) -> None:
    """Write ``statement`` as the first statement after the docstring of the top-level
    ``function`` of ``file`` in the copy."""
    path = copy / file
    text = path.read_text(encoding="utf-8")
    [node] = [n for n in ast.parse(text).body if isinstance(n, _DEFS) and n.name == function]
    docstring = _docstring_of(node)
    first = next(s for s in node.body if s is not docstring)
    start = min([first.lineno, *(d.lineno for d in getattr(first, "decorator_list", []))])
    lines = text.split("\n")
    lines.insert(start - 1, " " * first.col_offset + statement)
    _write_planted(path, "\n".join(lines))


def _plant_at_module_level(copy: Path, file: str, code: str) -> None:
    path = copy / file
    _write_planted(path, path.read_text(encoding="utf-8").rstrip("\n") + "\n\n\n" + code + "\n")


def _caught(copy: Path) -> list[tuple[str, str, str, str]]:
    _report, findings = scan(copy)
    caught = not_allowed(findings)
    _show(caught)
    return [finding.place for finding in caught]


def test_the_copy_is_clean_before_anything_is_planted(copy: Path) -> None:
    """The planted tests' baseline: what each of them catches is what it planted."""
    assert _caught(copy) == []
    assert stale(scan(copy)[1]) == {}


@pytest.mark.parametrize(
    ("file", "function", "statement"),
    [
        (LOAD_CHART, "build_chart", 'saved = db.list_session_response_inputs(conn, "", "")'),
        (
            SESSION_LOAD,
            "compute_session_load",
            'saved = db.read_session_response_inputs(inputs["conn"], "x")',
        ),
        (SESSION_LOAD, "compute_session_load", 'body = db._session_response_body(inputs["conn"], "x")'),
        (SESSION_LOAD, "compute_session_load", "table = db.SESSION_RESPONSE_TABLE"),
    ],
    ids=[
        "list-inputs-in-the-load-chart",
        "read-inputs-in-session-load",
        "body-in-session-load",
        "table-constant",
    ],
)
def test_a_planted_reader_in_a_metric_module_fails_the_scan(
    copy: Path, file: str, function: str, statement: str
) -> None:
    """A metric module calling a store function (or naming the store's table constant)."""
    _plant_in_function(copy, file, function, statement)
    assert _caught(copy) == [(file, function, "", NAME)]


@pytest.mark.parametrize(
    ("statement", "label"),
    [
        (f'saved = conn.execute("SELECT body FROM {TABLE}").fetchall()', "saved = call fetchall"),
        ("saved = db.list_session_response_inputs(conn, first_utc, last_utc)", "saved = call list_session_response_inputs"),
        ('minutes = body["band_minutes"]', "minutes = <Subscript>"),
    ],
    ids=["sql", "store-call", "body-key"],
)
def test_a_planted_reader_in_main_outside_the_two_routes_fails_the_scan(
    copy: Path, statement: str, label: str
) -> None:
    """``get_state`` (``GET /state``) is a ``main.py`` function outside the two response routes. It
    carries the ``GET /state`` response rows, so it is judged statement by statement, and the
    planted statement is a finding under its own label."""
    _plant_in_function(copy, MAIN, "get_state", statement)
    how = NAME if "list_session_response_inputs" in statement else STRING
    assert _caught(copy) == [(MAIN, "get_state", label, how)]


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT body FROM {TABLE}",
        f"SELECT body FROM {TABLE.upper()} WHERE session_id = ?",
        f"SELECT s.start_time FROM sessions s JOIN {TABLE} r USING (session_id)",
    ],
    ids=["plain", "capitals", "join"],
)
def test_a_planted_sql_read_of_the_table_fails_the_scan(copy: Path, sql: str) -> None:
    """A raw SQL string naming the table, in ``db.read_session_load_rows`` (the load chart's read)."""
    _plant_in_function(copy, DB, "read_session_load_rows", f'conn.execute("{sql}").fetchall()')
    assert _caught(copy) == [(DB, "read_session_load_rows", "", STRING)]


def test_a_planted_module_level_read_fails_the_scan(copy: Path) -> None:
    """``db.py``'s module allowance covers its schema statement and the table constant only."""
    _plant_at_module_level(copy, DB, f'_SAVED = "SELECT body FROM {TABLE}"')
    assert _caught(copy) == [(DB, MODULE, "_SAVED", STRING)]


def test_a_planted_import_of_a_store_function_under_another_name_fails_the_scan(copy: Path) -> None:
    _plant_at_module_level(
        copy, LOAD_CHART, "from runcoach_api.db import list_session_response_inputs as saved"
    )
    assert _caught(copy) == [(LOAD_CHART, MODULE, "<ImportFrom>", NAME)]


def test_a_renamed_allowed_unit_is_reported_stale(copy: Path) -> None:
    """The stale check: an allowed function renamed in the copy leaves its allowance unmarked, and
    the renamed function is a finding off the list."""
    path = copy / MAIN
    text = path.read_text(encoding="utf-8")
    _write_planted(path, text.replace("_session_response_reply", "_response_reply_renamed"))
    _report, findings = scan(copy)
    assert stale(findings) == {(MAIN, "_session_response_reply", ""): (["string"], [])}
    assert _caught(copy) == [(MAIN, "_response_reply_renamed", "", STRING)]


def test_a_docstring_naming_the_table_is_not_a_finding(copy: Path) -> None:
    _plant_at_module_level(
        copy,
        LOAD_CHART,
        f'def _note():\n    """Nothing here reads {TABLE}, band_minutes or decoupling_pct."""\n    return None',
    )
    assert _caught(copy) == []


# --- statement-level allowances (persist, read_state_inputs) ----------------

#: The one statement of ``persist`` and of ``read_state_inputs`` that may be marked.
PERSIST_SAVE = "call _save_session_response"
STATE_ROWS_READ = "response_rows = call _state_response_rows_in"


def test_a_planted_reader_inside_persist_fails_the_scan(copy: Path) -> None:
    """The sprint-029 review's mutant MF1 replayed: a store read placed as ``persist``'s first
    statement gets its own label, never the allowed one."""
    _plant_in_function(copy, DB, "persist", 'saved = list_session_response_inputs(conn, "", "")')
    assert _caught(copy) == [(DB, "persist", "saved = call list_session_response_inputs", NAME)]


def test_persist_is_allowed_only_the_save_call_statement(copy: Path) -> None:
    """In the real tree ``persist`` is marked at exactly one statement, the save call; a second
    save call makes both ``(again)``, so neither is allowed and the allowance reads stale."""
    _report, findings = scan(SRC)
    marked = [finding.place for finding in findings if finding.file == DB and finding.unit == "persist"]
    print(f"  persist marked at: {marked}")
    assert marked == [(DB, "persist", PERSIST_SAVE, NAME)]

    _plant_in_function(copy, DB, "persist", "_save_session_response(conn, session.session_id)")
    assert _caught(copy) == [(DB, "persist", f"{PERSIST_SAVE} (again)", NAME)]
    assert stale(scan(copy)[1]) == {(DB, "persist", PERSIST_SAVE): (["name"], [])}


@pytest.mark.parametrize(
    ("statement", "label"),
    [
        ('response_rows = _state_response_rows_in(conn, "", "")', f"{STATE_ROWS_READ} (again)"),
        ("rows = _state_response_rows_in(conn, *response_window)", "rows = call _state_response_rows_in"),
        ("_state_response_rows_in(conn, *response_window)", "call _state_response_rows_in"),
        ('saved = list_session_response_inputs(conn, "", "")', "saved = call list_session_response_inputs"),
    ],
    ids=["same-label", "other-target", "bare-call", "list-inputs"],
)
def test_a_second_response_read_inside_read_state_inputs_fails_the_scan(
    copy: Path, statement: str, label: str
) -> None:
    """``read_state_inputs`` may call the ``/state`` response rows reader once, at the statement
    that binds ``response_rows``, beside the window's ``if`` and the ``return`` that carry the
    rows; any other response read in it is a finding."""
    _report, findings = scan(SRC)
    marked = [f.place for f in findings if f.file == DB and f.unit == "read_state_inputs"]
    assert marked == [
        (DB, "read_state_inputs", "<If> (again)", NAME),
        (DB, "read_state_inputs", STATE_ROWS_READ, NAME),
        (DB, "read_state_inputs", "return call StateInputs", NAME),
    ]

    _plant_in_function(copy, DB, "read_state_inputs", statement)
    assert _caught(copy) == [(DB, "read_state_inputs", label, NAME)]


def test_a_goal_route_reading_the_state_response_rows_fails_the_scan(copy: Path) -> None:
    """A goal route's projection that asks the snapshot for the ``GET /state`` response rows and
    reads a weekly EF from them names no counted string and no store function: only the names
    ``_state_response_window``, ``response_window`` and ``response_rows`` show it."""
    planted = [
        "at = _riegel_at(conn, instant, zone, today, response_window=_state_response_window(instant, zone))",
        "ef_now = _response_weeks.weekly(at.response_rows, zone, today, today, rules_version=2)['weeks'][0]['ef']",
    ]
    for statement in reversed(planted):
        _plant_in_function(copy, MAIN, "_projection", statement)
    text = (copy / MAIN).read_text(encoding="utf-8")
    assert all(statement in text for statement in planted)
    assert _caught(copy) == [(MAIN, "_projection", "", NAME)]


@pytest.mark.parametrize(
    ("function", "statement", "label"),
    [
        ("get_state", "ef_now = at.response_rows[0]", "ef_now = <Subscript>"),
        ("_riegel_at", "rows = inputs.response_rows", "rows = <Attribute>"),
        ("read_state_inputs", "rows = list(response_rows)", "rows = call list"),
    ],
    ids=["get-state", "riegel-at", "read-state-inputs"],
)
def test_a_second_reader_of_the_state_response_rows_in_an_allowed_function_fails_the_scan(
    copy: Path, function: str, statement: str, label: str
) -> None:
    """The functions that carry the ``GET /state`` response rows are allowed only the statements
    that carry them today; another statement reading them is a finding."""
    file = DB if function == "read_state_inputs" else MAIN
    _plant_in_function(copy, file, function, statement)
    assert _caught(copy) == [(file, function, label, NAME)]


@pytest.mark.parametrize(
    ("function", "old", "new", "label", "references"),
    [
        (
            "get_state",
            "        readiness=None,\n",
            "        readiness=_readiness_from(at.response_rows),\n",
            "return call StateModel",
            (
                "determinants=, call _durability_determinant",
                "determinants=, call _economy_determinant",
                "readiness=, call _readiness_from",
            ),
        ),
        (
            "_riegel_at",
            "        response_rows=inputs.response_rows,\n",
            "        response_rows=inputs.response_rows,\n        planted_pick=_pick(inputs.response_rows),\n",
            "return call RiegelAt",
            ("planted_pick=, call _pick", "response_rows=, call RiegelAt"),
        ),
    ],
    ids=["get-state-return", "riegel-at-return"],
)
def test_a_reader_written_inside_an_allowed_statement_fails_the_scan(
    copy: Path, function: str, old: str, new: str, label: str, references: tuple[str, ...]
) -> None:
    """An allowed statement keeps its label when a second reader of the rows is written inside it
    (a field of ``get_state``'s reply filled from them, or a pick beside the rows ``_riegel_at``
    passes back); the references it holds are pinned, so the extra one is a finding."""
    path = copy / MAIN
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    _write_planted(path, text.replace(old, new))
    _report, findings = scan(copy)
    [planted] = [f for f in findings if f.key == (MAIN, function, label) and f.how == NAME]
    print(f"  planted {new.strip()!r}: references {planted.references}")
    assert planted.references == references
    assert _caught(copy) == [(MAIN, function, label, NAME)]


def test_every_statement_level_name_allowance_pins_its_references() -> None:
    """``REFERENCES`` lists exactly the statement-level allowances the name rule marks, and the
    tree holds the references written beside each."""
    _report, findings = scan(SRC)
    marked = {f.key: f.references for f in findings if _references_differ(f) or f.key in REFERENCES}
    statement_level = {
        key for key, hows in ALLOWED.items() if NAME in hows and key[2] and key[1] not in (MODULE, WHOLE_FILE)
    }
    for key, references in sorted(marked.items()):
        print(f"  {key}: {references}")
    assert set(REFERENCES) == statement_level
    assert marked == REFERENCES


def test_a_statement_label_is_stable_under_formatting() -> None:
    """The label names the callee and the targets, not the arguments or the layout."""
    one = ast.parse("def f():\n    rows = db.reader(a, b)\n    x.save(c)\n").body[0]
    two = ast.parse(
        "def f():\n    rows = db.reader(\n        a,\n        b,\n    )  # moved\n    x.save(  c )\n"
    ).body[0]
    labels = [label for label, _ in _function_statements(one)]
    assert labels == ["<signature>", "rows = call reader", "call save"]
    assert [label for label, _ in _function_statements(two)] == labels


# --- the F038, F039 and F040 words ------------------------------------------


def test_a_planted_reader_of_steady_fails_the_scan(copy: Path) -> None:
    _plant_in_function(copy, LOAD_CHART, "build_chart", 'steady = body["steady"]')
    assert _caught(copy) == [(LOAD_CHART, "build_chart", "", STRING)]


def test_a_planted_reader_of_tied_fails_the_scan(copy: Path) -> None:
    _plant_in_function(copy, SESSION_LOAD, "compute_session_load", 'tied = body["tied"]')
    assert _caught(copy) == [(SESSION_LOAD, "compute_session_load", "", STRING)]


@pytest.mark.parametrize("key", ["fade", *FADE_KEYS])
def test_a_planted_reader_of_each_saved_fade_key_fails_the_scan(copy: Path, key: str) -> None:
    _plant_in_function(copy, PACE_TARGET, "project", f'value = body["{key}"]')
    assert _caught(copy) == [(PACE_TARGET, "project", "", STRING)]


def test_a_planted_reader_of_the_running_economy_entry_fails_the_scan(copy: Path) -> None:
    _plant_in_function(
        copy,
        PACE_TARGET,
        "project",
        'economy = next(d for d in determinants if d["name"] == "running_economy")',
    )
    assert _caught(copy) == [(PACE_TARGET, "project", "", STRING)]


def test_a_planted_reader_of_the_durability_entry_fails_the_scan(copy: Path) -> None:
    _plant_in_function(
        copy,
        PACE_TARGET,
        "project",
        'durability = next(d for d in determinants if d["name"] == "durability")',
    )
    assert _caught(copy) == [(PACE_TARGET, "project", "", STRING)]


def test_fade_days_and_prose_naming_steady_are_not_findings(copy: Path) -> None:
    """The new words are exact keys or whole tokens, so a neighbour that only contains one is not
    a finding: ``riegel_b``'s ``fade_days``, a ``Field`` description saying "steady" in prose, and
    ``pace_target``'s local variable ``tied`` (a name, which the string rule does not read)."""
    assert [_counted(word) for word in ("steady", "tied", "fade", "running_economy", "durability")] == [
        True
    ] * 5
    assert [_counted(text) for text in ("x fade_pct.", "`ef_first`", "fade_minutes")] == [True] * 3
    near = ("fade_days", "a steady stretch", "steady ", "tied band", "fade_pct2", "xfade_pct", "durability_x")
    assert [_counted(text) for text in near] == [False] * len(near)

    _report, findings = scan(SRC)
    assert [f.place for f in findings if f.file in (RIEGEL, PACE_TARGET)] == []
    riegel = ast.parse((SRC / RIEGEL).read_bytes())
    assert "fade_days" in {n.value for n in ast.walk(riegel) if isinstance(n, ast.Constant)}
    pace = ast.parse((SRC / PACE_TARGET).read_bytes())
    assert "tied" in {n.id for n in ast.walk(pace) if isinstance(n, ast.Name)}

    schemas = ast.parse((SRC / SCHEMAS).read_bytes())
    prose = [
        n.value
        for n in ast.walk(schemas)
        if isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and re.search(r"\bsteady\b", n.value.lower())
    ]
    print(f"  schemas strings saying steady: {len(prose)}")
    only_prose = [text for text in prose if not any(word in text.lower() for word in WORDS)]
    assert only_prose, "no schemas string says steady in prose alone; the check is vacuous"
    assert [text for text in only_prose if _counted(text.lower())] == []

    _plant_at_module_level(copy, LOAD_CHART, 'NOTE = "a steady run; fade_days 3; the tied band"')
    assert _caught(copy) == []


# --- the fixed-band weeks (F041) ---------------------------------------------

#: The statements that read the fixed-band weeks, as the name rule marks them for ``weekly`` and
#: ``FIXED_MEDIANS`` alone.
WEEKS_READERS = [
    (MAIN, "_economy_determinant", "reply = call weekly", NAME),
    (MAIN, "get_buildups", BUILDUPS_WEEKS, NAME),
    (MAIN, "get_response_metrics", "call update", NAME),
    (MAIN, "get_response_metrics", "reply = call weekly", NAME),
]
#: The build-up route's reading of the weeks, as written in ``main.py``: the end of the allowed
#: statement, beside which the plants go.
_BUILDUPS_WEEKS_TAIL = (
    '                inputs["response_sessions"], zone, first_monday, last_sunday, '
    "rules_version=_steady_response.RULES_VERSION\n"
    '            )["weeks"]\n'
)


def test_weekly_and_fixed_medians_are_counted(copy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The name rule counts ``response_weeks.weekly`` and ``FIXED_MEDIANS``: in the real tree they
    are read at exactly the allowed statements of their three readers, and a reader of either
    planted in a metric module or in the ``GET /state`` builder is a finding."""
    assert {"weekly", "FIXED_MEDIANS"} <= set(STORE_NAMES)
    with monkeypatch.context() as patched:
        patched.setattr(f"{__name__}.STORE_NAMES", ("weekly", "FIXED_MEDIANS"))
        _report, findings = scan(SRC)
    readers = sorted(f.place for f in findings if f.how == NAME)
    for place in readers:
        print(f"  weeks read at: {place}")
    assert readers == WEEKS_READERS

    _plant_in_function(copy, BUILDUP_ROWS, "cost_of_work", "medians = response_weeks.FIXED_MEDIANS")
    _plant_in_function(copy, MAIN, "get_state", "medians = _response_weeks.FIXED_MEDIANS")
    _plant_at_module_level(
        copy, BUILDUP_ROWS, "from runcoach_api.metrics.response_weeks import weekly as _fixed_band_weeks"
    )
    assert sorted(_caught(copy)) == [
        (MAIN, "get_state", "medians = <Attribute>", NAME),
        (BUILDUP_ROWS, MODULE, "<ImportFrom>", NAME),
        (BUILDUP_ROWS, "cost_of_work", "", NAME),
    ]


@pytest.mark.parametrize(
    ("beside", "replaced", "label", "references"),
    [
        (
            "            weeks = _response_weeks.weekly(inputs['response_sessions'], zone, first_monday, "
            "last_sunday, rules_version=_steady_response.RULES_VERSION)['weeks']\n",
            False,
            f"{BUILDUPS_WEEKS} (again)",
            # The two statements sharing a label are one (again) entry holding both calls.
            ("call weekly", "call weekly"),
        ),
        (
            "            again = _response_weeks.weekly(inputs['response_sessions'], zone, first_monday, "
            "last_sunday, rules_version=_steady_response.RULES_VERSION)\n",
            False,
            "again = call weekly",
            ("call weekly",),
        ),
        (
            '                _response_weeks.weekly(inputs["response_sessions"], zone, first_monday, '
            'last_sunday)["weeks"] and inputs["response_sessions"], zone, first_monday, last_sunday, '
            "rules_version=_steady_response.RULES_VERSION\n"
            '            )["weeks"]\n',
            True,
            BUILDUPS_WEEKS,
            ("call weekly", "call weekly"),
        ),
    ],
    ids=["same-label-beside", "other-target-beside", "inside-the-allowed-statement"],
)
def test_a_second_weekly_call_in_the_buildups_code_is_red(
    copy: Path, beside: str, replaced: bool, label: str, references: tuple[str, ...]
) -> None:
    """``main.get_buildups`` reads the fixed-band weeks once, at the statement ``BUILDUPS_WEEKS``
    (F041 AC11). A second ``weekly(`` call written beside it, under the same label or another, or
    inside it, is a finding; the copy without the plant has none."""
    _report, findings = scan(SRC)
    marked = [f.place for f in findings if f.file == MAIN and f.unit == "get_buildups"]
    print(f"  get_buildups marked at: {marked}")
    assert marked == [(MAIN, "get_buildups", BUILDUPS_WEEKS, NAME)]
    assert _caught(copy) == []

    path = copy / MAIN
    text = path.read_text(encoding="utf-8")
    assert text.count(_BUILDUPS_WEEKS_TAIL) == 1
    _write_planted(path, text.replace(_BUILDUPS_WEEKS_TAIL, beside if replaced else _BUILDUPS_WEEKS_TAIL + beside))
    _report, planted = scan(copy)
    [finding] = [f for f in planted if f.key == (MAIN, "get_buildups", label) and f.how == NAME]
    print(f"  planted at {label!r}: references {finding.references}")
    assert finding.references == references
    assert _caught(copy) == [(MAIN, "get_buildups", label, NAME)]
