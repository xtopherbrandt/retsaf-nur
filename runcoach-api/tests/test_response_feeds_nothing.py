"""The saved steady-stretch response rows feed nothing (F037 AC12, reference section 11; rule
project-domain-and-spec-fidelity, the last guardrail).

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
the band list doubled to match, a decoupling set) and the reads are taken a third time (read C). A,
B and C must serve the same status and the same body **bytes**, except that ``GET /state`` is
compared with the entries computed from the rows themselves (``STATE_ENTRIES_FROM_ROWS``, today the
``running_economy`` and ``durability`` entries) taken out and the rest re-encoded as the app encodes it; each listed entry
must be served.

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

- **the string rule**: a string (or bytes) constant, or a piece of an f-string, holding the table
  name ``session_response`` or one of the body keys ``band_minutes``, ``steady_minutes``,
  ``decoupling_pct`` and ``hr_at_reference_bpm``, compared in lower case. Docstrings are prose and
  are not counted.
- **the name rule**: a reference (a bare name, an attribute, or an imported name) to one of the
  store's names for the table: the five store functions ``read_session_response_inputs``,
  ``_session_response_body``, ``_save_session_response``, ``recompute_session_response`` and
  ``list_session_response_inputs``; the store's own writer ``_write_session_response`` and its
  ``_computed_body``; and ``SESSION_RESPONSE_TABLE``, the constant the store's SQL is built from,
  which a reader could name with no counted string of its own. A ``def`` of such a name is not a
  reference (``main.py``'s recompute route is itself named ``recompute_session_response``), and
  neither is the name an assignment binds (``db.py``'s ``SESSION_RESPONSE_TABLE = ...``).

None of these words is one of F036's scan words, and both scans run in the acceptance probe.

``ALLOWED`` is the list of units that may be marked, each with the rules that mark it today: the
POST response route in ``main.py`` with its reply builder; the F037 section of ``db.py`` (the
GET route's snapshot reader and missing-table message among it), its schema statement and
``persist``'s step;
``metrics/steady_response.py`` and ``metrics/response_weeks.py`` whole (a ``*`` unit); and the two
``schemas.py`` models whose ``Literal`` holds ``too_few_band_minutes``. Any other marked unit fails
``test_no_source_unit_outside_the_allowed_reads_the_response_rows``.
``test_the_allowed_list_names_no_unit_that_does_not_exist`` fails on an allowance that no longer
marks exactly the rules written beside it, and ``test_every_source_file_is_scanned`` lists the
files from its own walk.

The planted tests copy ``runcoach-api/src`` into ``tmp_path`` and edit the copy only
(``_write_planted`` refuses a path under the real source): a store call in a metric module, a read
of the table in a ``main.py`` function outside the two routes, a raw SQL string naming the table in
``db.py``, and a few neighbours of each. They are the mutation proof that the scan can fail.

**What the scan does not see.** The CLI package (``runcoach-cli`` reaches the rows only through the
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
#: The threshold band a tagged race must last in to qualify (``metrics/threshold_pace.py``).
RACE_BAND_S = (1200.0, 3600.0)
#: A made-up zone with no daylight saving; not the athlete's.
ZONE = "Asia/Tokyo"
#: A made-up goal race: a flat 10 km, 60 days after the frozen clock.
GOAL_DISTANCE_M = 10000.0
GOAL_DAYS_AHEAD = 60
#: The made-up decoupling every rewritten body carries.
REWRITTEN_DECOUPLING_PCT = 7.25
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


def _without_row_entries(content: bytes) -> bytes:
    """A ``GET /state`` body with the entries read from the saved rows (``STATE_ENTRIES_FROM_ROWS``)
    taken out of ``determinants``, re-encoded as the app encodes JSON (compact, UTF-8), so every
    other byte is still compared. Each listed entry must be served: a name missing from the reply
    is a failure, not a silent pass."""
    body = json.loads(content)
    names = [entry.get("name") for entry in body["determinants"]]
    missing = [name for name in STATE_ENTRIES_FROM_ROWS if name not in names]
    assert missing == [], f"GET /state serves no {missing} entry"
    body["determinants"] = [e for e in body["determinants"] if e.get("name") not in STATE_ENTRIES_FROM_ROWS]
    return json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _read_all(client: TestClient, routes: list[str]) -> dict[str, _Read]:
    reads = {}
    for route in routes:
        reply = client.get(route)
        content = reply.content
        if route == "/state" and reply.status_code == 200:
            content = _without_row_entries(content)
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


def _read_stage(client: TestClient, routes: list[str]) -> tuple[dict[str, _Read], Rows]:
    """One stage: every read, with the rows they were served beside, counted before and after."""
    rows = _rows()
    reads = _read_all(client, routes)
    rows_again = _rows()
    assert rows_again == rows, f"the {TABLE} rows were {rows} before the reads and {rows_again} after"
    return reads, rows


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


def _rewrite_every_row() -> int:
    """Rewrite every saved body with other values: band and steady minutes doubled, the band list
    doubled to match, and a decoupling set. Returns how many bodies changed."""
    conn = db.get_connection()
    try:
        rows = conn.execute(f"SELECT session_id, body FROM {TABLE}").fetchall()
        changed = 0
        with conn:
            for row in rows:
                body = json.loads(row["body"])
                body["band_minutes"] = 2 * (body.get("band_minutes") or 0) + 1
                body["steady_minutes"] = 2 * (body.get("steady_minutes") or 0) + 1
                band = body.get("band") or []
                body["band"] = band + band + band[:1] if band else band
                if band:
                    body["band_minutes"] = len(body["band"])
                body["decoupling_pct"] = REWRITTEN_DECOUPLING_PCT
                body["decoupling_unavailable"] = None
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
        a, rows_a = _read_stage(client, routes)

        recomputed = [client.post(f"/sessions/{sid}/response/recompute").status_code for sid in session_ids]
        b, rows_b = _read_stage(client, routes)

        rewritten = _rewrite_every_row()
        c, rows_c = _read_stage(client, routes)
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

#: The words the string rule looks for, in lower case: the table and the body keys.
WORDS = (TABLE, "band_minutes", "steady_minutes", "decoupling_pct", "hr_at_reference_bpm")
#: The names the name rule looks for: the store functions, the store's writer and body helper, and
#: the table-name constant the store's SQL is built from.
STORE_NAMES = (
    "read_session_response_inputs",
    "_session_response_body",
    "_save_session_response",
    "recompute_session_response",
    "list_session_response_inputs",
    "_write_session_response",
    "_computed_body",
    "SESSION_RESPONSE_TABLE",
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

#: Every unit that may be marked, as (file, unit, statement) -> the rules that mark it today.
#: ``statement`` is the label of a module statement and empty otherwise; ``WHOLE_FILE`` allows
#: every unit of the file, and the rules beside it are the union over the file.
ALLOWED: dict[tuple[str, str, str], frozenset[str]] = {
    # main.py: the POST response route and its reply builder.
    (MAIN, "recompute_session_response", ""): frozenset({NAME}),
    (MAIN, "_session_response_reply", ""): frozenset({STRING}),
    # db.py: the schema statement, persist's step and the F037 section.
    (DB, MODULE, "_SCHEMA_DDL"): frozenset({STRING}),
    (DB, "persist", ""): frozenset({NAME}),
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
    # The rules and the weekly view, whole.
    (STEADY, WHOLE_FILE, ""): frozenset({STRING}),
    (WEEKS, WHOLE_FILE, ""): frozenset({STRING}),
    # The served models whose Literal holds ``too_few_band_minutes``.
    (SCHEMAS, MODULE, "class SessionResponseRow"): frozenset({STRING}),
    (SCHEMAS, MODULE, "class ResponseRun"): frozenset({STRING}),
}

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


class Finding(NamedTuple):
    """One rule marking one unit: where, which rule, and the first line it fired on."""

    file: str
    unit: str
    statement: str
    how: str
    line: int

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


def _marks(nodes: Iterator[ast.AST] | list[ast.AST]) -> dict[str, int]:
    """The rules that mark these nodes: rule -> the first line it fired on."""
    marks: dict[str, int] = {}

    def mark(how: str, node: ast.AST) -> None:
        line = getattr(node, "lineno", 0)
        marks[how] = min(marks.get(how, line), line)

    for node in nodes:
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            text = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
            if any(word in text.lower() for word in WORDS):
                mark(STRING, node)
        elif (
            (isinstance(node, ast.Name) and node.id in STORE_NAMES and not isinstance(node.ctx, ast.Store))
            or (isinstance(node, ast.Attribute) and node.attr in STORE_NAMES)
            or (isinstance(node, ast.alias) and node.name.rpartition(".")[2] in STORE_NAMES)
        ):
            mark(NAME, node)
    return marks


def scan(src: Path) -> tuple[dict[str, int], list[Finding]]:
    """Every ``.py`` file under ``src`` as file -> unit count, and every finding in them."""
    report: dict[str, int] = {}
    findings: list[Finding] = []
    for path in sorted(src.rglob("*.py")):
        file = path.relative_to(src).as_posix()
        tree = ast.parse(path.read_bytes(), filename=file)
        functions, module = _split(tree)
        report[file] = len(functions) + (1 if tree.body else 0)
        for statement, nodes in module:
            for how, line in sorted(_marks(nodes).items()):
                findings.append(Finding(file, MODULE, statement, how, line))
        for name, node in functions:
            for how, line in sorted(_marks(_all_code(node)).items()):
                findings.append(Finding(file, name, "", how, line))
    return report, findings


def _allowed_rules(finding: Finding) -> frozenset[str]:
    return ALLOWED.get(finding.key, ALLOWED.get((finding.file, WHOLE_FILE, ""), frozenset()))


def not_allowed(findings: list[Finding]) -> list[Finding]:
    """The findings ``ALLOWED`` does not cover: a unit off the list, or a listed unit marked by a
    rule not written beside it."""
    return [finding for finding in findings if finding.how not in _allowed_rules(finding)]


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
    "statement",
    [
        f'saved = conn.execute("SELECT body FROM {TABLE}").fetchall()',
        "saved = db.list_session_response_inputs(conn, first_utc, last_utc)",
        'minutes = body["band_minutes"]',
    ],
    ids=["sql", "store-call", "body-key"],
)
def test_a_planted_reader_in_main_outside_the_two_routes_fails_the_scan(copy: Path, statement: str) -> None:
    """``get_state`` (``GET /state``) is a ``main.py`` function outside the two response routes."""
    _plant_in_function(copy, MAIN, "get_state", statement)
    how = NAME if "list_session_response_inputs" in statement else STRING
    assert _caught(copy) == [(MAIN, "get_state", "", how)]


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
