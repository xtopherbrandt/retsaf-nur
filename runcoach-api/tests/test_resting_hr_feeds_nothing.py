"""The stored daily resting heart rate is stored and shown, and read only where a rule allows it
(F036 AC14, ruling R5; rule project-domain-and-spec-fidelity, the last guardrail; F041 AC11 and
F047 AC-4 below).

``daily_resting_hr`` holds a figure the watch computed. It may be stored and served by its own
route without a ``research_00`` rule only while nothing reads it for a decision; the first feature
that reads it brings the rule. The one decision that reads it is the morning readiness check
(F047 AC-4, ``research_00`` REG-40): ``main._judge_readiness``, the body of ``GET /readiness``,
reads the rows and ``main._readiness_rhr_days`` picks one day figure per local day from them, both
allowed statement by statement below. Besides them only the build-up report reads the rows, and
nothing reads the report. This file is the test that goes red when anything else starts to. It has
two halves, because each sees what the other cannot.

**Half one: the five reads.** A scratch store is given real content: two fixtures with run proof
``yes`` (``sample_run`` and ``strap_run_hrv``), one resting capture (``strap_hrv_capture``, an HRV
capture, declared through the config's profile name), one night (``nights/night_recent``) and a
goal. The config is this file's own, with ``athlete_timezone`` set to a made-up zone that is not
the athlete's. The clock is frozen through ``main._utcnow`` at noon UTC of the day after the
newest stored start, read back from ``GET /sessions``, so no fixture day is typed here. Then
``GET /state``, ``GET /metrics/load``, ``GET /metrics/hrv``, ``GET /sessions`` and ``GET /goal``
are read, the four monitoring fixtures of the two-watch and two-closing cases are posted
(``rhr_two_watches_fr945``, ``rhr_two_watches_fr235``, ``rhr_two_closings_first``,
``rhr_two_closings_second``), and the five are read again. Each must serve the same status and the
same body **bytes** (not parsed JSON: a reordered key or a changed float digit is a change).

``GET /goal`` answers 404 ``no_goal`` on a store without a goal, so **a goal is set** (a made-up
race through ``PUT /goal``) and the compared reply is the 200 with its projection, which reads the
load chart and the stored runs; the 404 would compare a constant.

**Each stage's reads are tied to its rows.** A stage of the walk is taken by one helper
(``_read_stage``) through one client: it asks ``GET /resting-hr`` how many rows the store serves
(no ``since`` and no ``until``: every stored row in one reply, whatever the clock), reads the five
routes, asks again, and fails when the two counts differ. ``Witness.served`` holds that count for
every stage and the tests assert it: none on the empty store and before the posts, four after the
fixtures, four and two hand-built rows a day after those, and the same again after the third run. A read
taken before its rows were stored, or rows stored in another store than the one read, therefore
fails. ``GET /resting-hr`` is the table's own list route and one of the allowed units of half two;
it is not one of the five compared reads.
``test_a_row_stored_while_a_stage_is_read_fails_the_stage`` stores a row between the two asks and
asserts the helper fails.

So that "the same" cannot mean "both empty",
``test_the_store_was_not_empty_and_the_rows_were_written`` asserts that each first reply is a 200
that differs from the same route's reply on an empty store under the same clock, and that the store
served no row before the posts and four after.

The four fixtures' rows sit on days of their own, away from the stored runs, the capture, the
night and the frozen clock, so a reader that joined the table by day would find no row to join.
``test_rows_on_the_days_of_the_stored_sessions_change_no_body_either`` therefore posts hand-built
files (``support/monitoring_fit.py``) that store one row per watch on every local day a stored
session or night starts on and on the day after it, on the frozen clock's day and on the day
before it, and asks for the same five bodies again. The files are two made-up watches on real
products (``fr945_lte`` and ``fr235``, the FIT profile's own numbers) with made-up figures inside
35-90 bpm, so a reader with a plausibility gate or a filter on the watch would still see the rows
(``test_built_rows_are_plausible_on_real_watches``).

``test_a_changed_body_with_the_same_status_is_reported`` posts a third run (``dev_fields_run``)
and asserts the comparison names the bodies that moved, so a comparison of status alone fails.

The scenario is walked once (the module-scoped ``witness`` fixture) on two scratch stores under
pytest's temporary directory, one filled and one left empty; the config and the frozen clock are
undone before any test body runs.

**What the five reads hold constant.** One zone, one clock, one goal, a store of two runs, one
capture and one night, and these five routes with their default parameters. A read that shows
only under another parameter, on another store or on a route not listed here is the scan's to
catch.

**Half two: the scan.** ``scan`` parses every ``.py`` file under ``runcoach-api/src`` with ``ast``
and judges it unit by unit. A unit is an outermost function or method (``Class.method``; a nested
function or a lambda belongs to the function it is written in, with its decorators and defaults),
and the code of a file outside any function is that file's module unit, judged one top-level
statement at a time. Two rules mark a unit:

- **the string rule**: a string (or bytes) constant, or a piece of an f-string, that holds
  ``daily_resting_hr``, ``garmin_day_bpm`` or ``garmin_7day_avg_bpm``, compared in lower case
  since SQL names are not case-sensitive. ``sessions.resting_hr_bpm`` is another figure and is
  not counted. **Docstrings are not counted**: the first statement of a module, a class or a
  function, when it is a string, is prose (``imports/job.py``'s module docstring and
  ``create_session``'s name the table and read nothing).
- **the call rule**: a reference to one of three names: the store functions
  ``persist_resting_hr`` and ``list_resting_hr``, and ``_stored_resting_hr``, the store's private
  read of one row, which ``persist_resting_hr`` calls (a caller of it reads the table with no
  counted string of its own). A reference is a bare name, an attribute
  (``db.list_resting_hr``), or an import (``from ... import list_resting_hr as other``, which
  would otherwise hide every later call). A ``def`` of that name is not a reference: ``main.py``'s
  route is itself named ``list_resting_hr``.

``ALLOWED`` is the literal list of units that may be marked, each with the rules that mark it
today. A module unit is allowed one named assignment at a time, and only while its value is a
literal (a string, or a tuple of strings): a literal reads nothing, so ``db.py``'s allowance covers
its schema statement and the store functions' column tuple and nothing else at module level, and
``main.py``'s covers the one assignment ``_NO_RESTING_HR_TABLE``. An allowed name covers one
statement, not every statement that binds it: when more than one top-level statement of a file
binds a name (a plain, an annotated or an augmented assignment, the second one before or after
the first), every marked assignment of a literal to that name is labelled
``<name> (assigned again)``, a label ``ALLOWED`` does not hold, so the file fails with the name
in the finding. Any other marked unit fails
``test_only_the_allowed_functions_name_the_table_or_call_its_functions``.

**Statement-level allowances**, as ``test_response_feeds_nothing.py`` has them. An allowance may
name one statement inside a function, as its third part. Such a function is judged statement by
statement (``_function_statements``): each simple statement alone, a compound statement's header
(an ``if``'s test, a ``for``'s target and iterable) as one statement labelled by its kind
(``<For>``), the signature as ``<signature>``. A statement is labelled by its callee and targets,
never its arguments or layout (``resting_hr = call list_resting_hr``), and a label two statements
share is ``<label> (again)`` on both, so a copy of the allowed statement, placed before or after
it, is never the allowed one. The build-up report's two reads are allowed this way (F041 AC11):
``db.read_buildup_inputs`` only at the statement that binds ``resting_hr`` from
``list_resting_hr``, and ``metrics/buildup_rows.py``'s ``_day_values`` only at the statement that
appends each settled row's ``garmin_day_bpm``. The readiness check's two are allowed the same way
(F047 AC-4): ``main._judge_readiness`` only at the statement that binds ``rhr_rows`` from
``list_resting_hr``, and ``main._readiness_rhr_days`` only at its ``if`` headers (it has two, so
they are judged together as ``<If> (again)``, holding the day column once) and at the ``return``
that serves each chosen row's ``garmin_day_bpm``. Every other statement a rule marks in them is a
finding (``test_a_second_reader_beside_the_allowed_statement_is_red``). An allowed statement is not
allowed whole: ``REFERENCES`` lists each counted reference it holds (a store-function name for the
call rule, a counted string for the string rule), labelled by the innermost keyword argument and
call around it, so a second reader written inside the statement is a finding too
(``test_a_second_reader_inside_the_allowed_statement_is_red``). What the pin does not see is a
reference changed in place for one with the same label (the day column swapped for the seven-day
column inside the same ``append``); the reads half does not read the build-ups, so nothing here
sees that one. The build-up row unit tests do: their rows carry a seven-day average 7 bpm above
the day value, so that swap changes a window's value and reds them
(``test_buildup_rows.py``'s ``test_a_seven_day_for_one_day_swap_reds_the_row_test``).

The planted tests copy ``runcoach-api/src`` into ``tmp_path`` and edit the copy only
(``_write_planted`` refuses a path under the real source). They plant a ``SELECT`` in
``db.read_session_load_rows`` (the function that reads the sessions for the load chart), one in
``metrics/session_load.py``'s ``compute_session_load``, a ``db.list_resting_hr`` call in
``metrics/load_chart.py``'s ``build_chart``, a ``db._stored_resting_hr`` call in
``compute_session_load``, a new function in ``db.py`` that returns ``_stored_resting_hr``'s result
with a caller of it in ``compute_session_load``, module-level reads in ``metrics/hrv_trend.py``,
``db.py`` and ``main.py``, a second binding of each allowed module-level name, a read naming one
column only, an import under another name, and a function that builds the table name from two
parts and calls ``list_resting_hr``. That last one is caught by the call rule: the string rule
alone would miss it, since neither part holds the name.

**What the scan does not see.**

- **The CLI package is not scanned.** ``runcoach-cli`` reaches the table only through
  ``GET /resting-hr``; it opens no store.
- **A dynamic read is the scan's stated limit**: SQL assembled at run time from parts none of
  which holds a counted name, sent without calling a store function (or a store function reached
  through ``getattr`` by a built name). The five-reads half is what catches that one, when the
  read changes a served body.
- **One step out.** The scan names the unit that references a counted name, never that unit's
  callers. A new function that returns ``_stored_resting_hr``'s result is named, because it
  references the counted name; a metric that calls the new function is not, because it holds no
  counted string and no counted name. The new function cannot be added without the scan failing
  on it, and that is where such a read is caught
  (``test_a_planted_wrapper_of_the_private_row_read_is_caught_and_its_caller_is_not``).
- **A name bound again away from the top level.** The one-statement rule counts a file's
  top-level assignments. A name bound again inside an ``if`` or a ``try``, or from inside a
  function (``global``), is marked by the string rule when its value holds a counted name; with a
  value built from parts it is the dynamic read above.

**Guards on the scan itself.** ``test_every_source_file_was_scanned_function_by_function`` lists
the files from its own directory walk and asks for a unit count above zero for every file that is
not empty, and at least one unit per top-level ``def`` line.
``test_the_allowed_list_names_no_function_that_does_not_exist`` asks that every allowed unit
exists and is marked today by exactly the rules written beside it, so a renamed function cannot
leave a dead allowance behind.

**What a failing run prints.** File names, unit names, rule names, line numbers, route names,
status codes and body lengths. Never a served body, a stored row or a value read from a fixture:
the fixtures are trimmed copies of a watch's own files and this repository is public. ``_Read``
holds a body and prints only its length, and a failed comparison prints route names with
``status`` or ``body`` beside each.
"""

from __future__ import annotations

import ast
import importlib.util
import os
import re
import shutil
import sys
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

import fitdecode.profile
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

TABLE = "daily_resting_hr"


def _load_by_path(name: str, path: Path):
    """``tests/`` is not a package (importlib mode), so a support module loads from its path,
    under a name of this file's own so that no other test file's copy is replaced."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


#: The writer of hand-built all-day files (``support/monitoring_fit.py``).
built = _load_by_path("monitoring_fit_for_feeds_nothing", TESTS / "support" / "monitoring_fit.py")

# ---------------------------------------------------------------------------
# Half one: the five reads
# ---------------------------------------------------------------------------

#: Run content: provenance rows with run proof ``yes`` (``fixtures/README.md``).
RUNS = ("sample_run.fit", "strap_run_hrv.fit")
#: A third run with run proof ``yes``, posted only to show the comparison sees a changed body.
THIRD_RUN = "dev_fields_run.fit"
#: The resting capture (kind ``HRV capture``; evidence about captures, not about runs) and the
#: profile name the config declares it by.
CAPTURE = "strap_hrv_capture.fit"
CAPTURE_PROFILE = "HRV Snapshot"
#: One real night (kind ``real night``).
NIGHT = "nights/night_recent.fit"
#: The two-watch pair and the two-closing pair: four stored rows once all four are posted.
MONITORING = (
    "monitoring/rhr_two_watches_fr945.fit",
    "monitoring/rhr_two_watches_fr235.fit",
    "monitoring/rhr_two_closings_first.fit",
    "monitoring/rhr_two_closings_second.fit",
)
ROWS_AFTER = 4


class BuiltWatch(NamedTuple):
    """One hand-built watch: a made-up serial on a real product (the FIT profile's number and its
    name there), with made-up figures in a plausible range, the same on every day."""

    serial: int
    product: int
    name: str
    day_bpm: int
    week_avg_bpm: int


#: The hand-built rows: two made-up watches on real products (``fr945_lte`` and ``fr235``), each
#: with a serial no fixture holds and figures inside 35-90 bpm, so a reader with a plausibility gate
#: or a filter on the watch would still see them. Nothing here is read from a fixture, and the walk
#: asserts that no stored fixture row holds either serial or any of the four figures.
BUILT_WATCHES = (
    BuiltWatch(serial=1234567, product=3652, name="fr945_lte", day_bpm=43, week_avg_bpm=45),
    BuiltWatch(serial=7654321, product=2431, name="fr235", day_bpm=57, week_avg_bpm=58),
)
#: A made-up zone with no daylight saving; not the athlete's.
ZONE = "Asia/Tokyo"
#: A made-up goal race: a flat 10 km, 60 days after the frozen clock.
GOAL_DISTANCE_M = 10000.0
GOAL_DAYS_AHEAD = 60

READS = ("/state", "/metrics/load", "/metrics/hrv", "/sessions", "/goal")
#: The table's own list route. With no ``since`` and no ``until`` it serves every stored row in
#: one reply, whatever the clock. It counts the rows a stage's reads were served beside; it is
#: not one of the five compared reads.
ROWS_ROUTE = "/resting-hr"
#: A made-up day for the one hand-built row of the test of ``_read_stage`` itself.
BUILT_ALONE_DAY = date(2041, 3, 5)


class _Read:
    """One reply: its status and its body bytes. It prints its length, never its body."""

    __slots__ = ("body", "status")

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self.body = body

    def __repr__(self) -> str:
        return f"<{self.status}, {len(self.body)} bytes>"


class Witness(NamedTuple):
    """What the one walk through the scenario read: route -> reply at each stage, stage -> the
    number of rows ``GET /resting-hr`` served around that stage's five reads, and how many days
    the hand-built rows cover."""

    empty: dict[str, _Read]
    before: dict[str, _Read]
    after: dict[str, _Read]
    after_built: dict[str, _Read]
    after_third_run: dict[str, _Read]
    served: dict[str, int]
    built_days: int
    built_stored: set[tuple[int, str, int, int]]

    def show(self, *stages: str) -> None:
        for stage in stages:
            print(f"  {stage}: {getattr(self, stage)}")
        print(f"  {TABLE} rows served beside each stage's reads: {self.served}")
        print(f"  the hand-built files cover {self.built_days} days for each of {len(BUILT_WATCHES)} watches")


def _serve(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> None:
    """Point the app at the scratch store ``data_dir``, as ``conftest.isolated_data_dir`` does,
    with this file's zone and the capture's profile declared, and check that it took."""
    config = AppConfig(
        host="127.0.0.1",
        port=8000,
        data_dir=data_dir,
        resting_hrv_profile_names=[CAPTURE_PROFILE],
        threshold_workout_names=[],
        athlete_timezone=ZONE,
    )
    monkeypatch.setattr(db.config_module, "load_config", lambda *a, **k: config)
    db._load_config_cached.cache_clear()
    assert db._load_config_cached().data_dir == data_dir


def _post(client: TestClient, what: str, raw: bytes, status: int) -> None:
    reply = client.post("/sessions", files={"file": ("upload.fit", raw)})
    # The status only: a refusal's text may quote the file.
    assert reply.status_code == status, f"POST /sessions {what}: {reply.status_code}, not {status}"


def _post_fixture(client: TestClient, fixture: str, status: int) -> None:
    _post(client, fixture, (FIXTURES / fixture).read_bytes(), status)


def _read_all(client: TestClient) -> dict[str, _Read]:
    reads = {}
    for route in READS:
        reply = client.get(route)
        reads[route] = _Read(reply.status_code, reply.content)
    return reads


def _served_rows(client: TestClient) -> int:
    """How many rows ``GET /resting-hr`` serves: every stored row, since no bound is sent. A
    failure names a status or a count, never a row."""
    reply = client.get(ROWS_ROUTE)
    assert reply.status_code == 200, f"GET {ROWS_ROUTE}: {reply.status_code}"
    return len(reply.json()["rows"])


def _read_stage(client: TestClient) -> tuple[dict[str, _Read], int]:
    """One stage of the walk: the five reads, with the number of stored rows they were served
    beside. The count is asked through the same client before the reads and again after them, so
    the reads and the count come from one store at one point of the walk; a count that moved
    between the two asks fails the stage."""
    served = _served_rows(client)
    reads = _read_all(client)
    served_again = _served_rows(client)
    assert served_again == served, (
        f"GET {ROWS_ROUTE} served {served} rows before the five reads and {served_again} after"
    )
    return reads, served


def _count(where: str = "1 = 1", *values: int | str) -> int:
    conn = db.get_connection()
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE {where}", values).fetchone()[0]
    finally:
        conn.close()


def _stored_starts(client: TestClient) -> list[datetime]:
    """When each stored session and night starts, read back from ``GET /sessions``. A failure
    here names a count, never a start: the starts are the fixtures' own."""
    page = client.get("/sessions", params={"include_nights": "true", "limit": 200})
    assert page.status_code == 200, f"GET /sessions: {page.status_code}"
    try:
        starts = [datetime.fromisoformat(item["start_time"]) for item in page.json()["items"]]
    except ValueError:
        raise AssertionError("GET /sessions served a start_time that is not ISO 8601") from None
    stored, posted = len(starts), len(RUNS) + 2
    assert stored == posted, "GET /sessions lists another number of sessions and nights than were posted"
    return starts


def _built_day(watch: BuiltWatch, day: date) -> bytes:
    """One settled reading of the hand-built ``watch`` for the local day ``day``, built as
    ``test_resting_hr_route.py`` builds its own: the watch's wall clock runs on the config's zone
    and the reading is stamped at the local midnight that closes the day."""
    local_noon = datetime(day.year, day.month, day.day, 12, tzinfo=UTC)  # wall clock, labelled UTC
    local_midnight = local_noon + timedelta(hours=12)
    offset = ZoneInfo(ZONE).utcoffset(local_noon.replace(tzinfo=None))
    return built.monitoring_file(
        watch.serial,
        watch.product,
        local_midnight - offset + timedelta(hours=8),
        [
            built.MonitoringInfo(local_noon - offset, local_noon),
            built.Reading(local_midnight - offset, watch.day_bpm, watch.week_avg_bpm),
        ],
    )


def _built_rows_stored(serials: tuple[int, ...]) -> set[tuple[int, str, int, int]]:
    """The distinct (serial, watch, day figure, seven-day figure) the store holds for the
    hand-built serials: made-up values only, so a failure may print them."""
    conn = db.get_connection()
    try:
        rows = conn.execute(
            f"SELECT DISTINCT watch_serial, watch, garmin_day_bpm, garmin_7day_avg_bpm FROM {TABLE}"
            f" WHERE watch_serial IN ({', '.join('?' * len(serials))})",
            serials,
        ).fetchall()
    finally:
        conn.close()
    return {tuple(row) for row in rows}


def differing_halves(first: dict[str, _Read], second: dict[str, _Read]) -> list[tuple[str, str]]:
    """Which half of which route's reply differs between two reads: ``(route, "status")`` and
    ``(route, "body")`` pairs, the body compared as bytes. Empty when the five are the same."""
    differing = []
    for route in READS:
        if first[route].status != second[route].status:
            differing.append((route, "status"))
        if first[route].body != second[route].body:
            differing.append((route, "body"))
    return differing


def _walk_the_scenario(root: Path, monkeypatch: pytest.MonkeyPatch) -> Witness:
    zone = ZoneInfo(ZONE)
    _serve(monkeypatch, root / "data")
    with TestClient(app) as client:
        for run in RUNS:
            _post_fixture(client, run, 201)
        _post_fixture(client, CAPTURE, 201)
        _post_fixture(client, NIGHT, 201)
        starts = _stored_starts(client)
    # Noon UTC of the day after the newest stored start.
    day_after = max(starts).astimezone(UTC) + timedelta(days=1)
    now = day_after.replace(hour=12, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(main_module, "_utcnow", lambda: now)
    today = now.astimezone(zone).date()
    # Every local day a stored session or night starts on and the day after it (the day a night
    # ends on), with the frozen clock's day and the day before it.
    days = {today, today - timedelta(days=1)}
    for start in starts:
        local_day = start.astimezone(zone).date()
        days |= {local_day, local_day + timedelta(days=1)}

    # Every stage is one ``_read_stage``: its five reads and the row count served beside them.
    _serve(monkeypatch, root / "empty")
    with TestClient(app) as client:
        empty, served_empty = _read_stage(client)

    _serve(monkeypatch, root / "data")
    with TestClient(app) as client:
        race = {"distance_m": GOAL_DISTANCE_M, "date": (today + timedelta(days=GOAL_DAYS_AHEAD)).isoformat()}
        goal = client.put("/goal", json={"race": race})
        assert goal.status_code == 200, f"PUT /goal: {goal.status_code}"
        before, served_before = _read_stage(client)

        for monitoring in MONITORING:
            _post_fixture(client, monitoring, 200)
        after, served_after = _read_stage(client)

        serials = tuple(watch.serial for watch in BUILT_WATCHES)
        figures = tuple(figure for watch in BUILT_WATCHES for figure in (watch.day_bpm, watch.week_avg_bpm))
        made_up = (
            f"watch_serial IN ({', '.join('?' * len(serials))})"
            f" OR garmin_day_bpm IN ({', '.join('?' * len(figures))})"
            f" OR garmin_7day_avg_bpm IN ({', '.join('?' * len(figures))})"
        )
        assert _count(made_up, *serials, *figures, *figures) == 0, (
            "a made-up value is not made up: choose other serials and other figures"
        )
        for watch in BUILT_WATCHES:
            for day in sorted(days):
                _post(client, "a hand-built file", _built_day(watch, day), 200)
        # Counts only in a failure: the days are worked out from the fixtures' own starts.
        wanted = len(days)
        for watch in BUILT_WATCHES:
            on_their_days = _count(
                f"watch_serial = ? AND day IN ({', '.join('?' * wanted)})",
                watch.serial,
                *sorted(day.isoformat() for day in days),
            )
            assert on_their_days == wanted, "a hand-built row is stored on another day than it was built for"
        built_stored = _built_rows_stored(serials)
        after_built, served_after_built = _read_stage(client)

        _post_fixture(client, THIRD_RUN, 201)
        after_third_run, served_after_third_run = _read_stage(client)
    return Witness(
        empty=empty,
        before=before,
        after=after,
        after_built=after_built,
        after_third_run=after_third_run,
        served={
            "empty": served_empty,
            "before": served_before,
            "after": served_after,
            "after_built": served_after_built,
            "after_third_run": served_after_third_run,
        },
        built_days=len(days),
        built_stored=built_stored,
    )


@pytest.fixture(scope="module")
def witness(tmp_path_factory: pytest.TempPathFactory) -> Witness:
    """The scenario, walked once for the tests of this half, on scratch stores under pytest's
    temporary directory. The config and the frozen clock are undone here, before a test body runs,
    so every test sees the suite's own isolation again."""
    root = tmp_path_factory.mktemp("resting_hr_feeds_nothing")
    with pytest.MonkeyPatch.context() as patch:
        walked = _walk_the_scenario(root, patch)
    db._load_config_cached.cache_clear()
    return walked


def test_the_five_reads_serve_the_same_body_before_and_after_the_rows(witness: Witness) -> None:
    witness.show("before", "after")
    # The first reads were served beside no row and the second beside the four fixtures' rows.
    assert (witness.served["before"], witness.served["after"]) == (0, ROWS_AFTER)
    assert differing_halves(witness.before, witness.after) == []


def test_the_store_was_not_empty_and_the_rows_were_written(witness: Witness) -> None:
    witness.show("empty", "before")
    assert {route: read.status for route, read in witness.before.items()} == dict.fromkeys(READS, 200)
    same_as_empty = [
        route
        for route in READS
        if (witness.before[route].status, witness.before[route].body)
        == (witness.empty[route].status, witness.empty[route].body)
    ]
    assert same_as_empty == [], "these routes serve an empty store's reply before the posts"
    served = witness.served
    assert (served["empty"], served["before"], served["after"]) == (0, 0, ROWS_AFTER)


def test_rows_on_the_days_of_the_stored_sessions_change_no_body_either(witness: Witness) -> None:
    """The fixtures' rows sit on days of their own, away from the stored runs, the capture, the
    night and the frozen clock, so a reader that joined the table by day would find nothing to
    join and the four fixtures alone would not show it. The hand-built rows are on those days."""
    witness.show("before", "after_built")
    assert witness.built_days >= 3, "fewer days than a run, a night and today"
    # These reads were served beside the fixtures' rows and one hand-built row a day per watch.
    assert witness.served["after_built"] == ROWS_AFTER + len(BUILT_WATCHES) * witness.built_days
    assert differing_halves(witness.before, witness.after_built) == []


def test_a_changed_body_with_the_same_status_is_reported(witness: Witness) -> None:
    """The comparison is of bytes: a third run changes bodies and no status, and is reported."""
    witness.show("after_built", "after_third_run")
    differing = differing_halves(witness.after_built, witness.after_third_run)
    print(f"  after a third run: {differing}")
    assert ("/sessions", "body") in differing
    assert ("/metrics/load", "body") in differing
    assert [half for _route, half in differing if half == "status"] == []
    # A run stores no row: the bodies moved beside the same rows.
    assert witness.served["after_third_run"] == witness.served["after_built"]


class _StoresARowOnTheFirstRead:
    """A stand-in for a client: every ``get`` goes to the client it wraps, and the first read of
    one of the five routes posts one hand-built file first, so a row is stored between the two
    row counts of a stage."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.posted = 0

    def get(self, route: str):
        if route in READS and not self.posted:
            _post(self.client, "a hand-built file", _built_day(BUILT_WATCHES[0], BUILT_ALONE_DAY), 200)
            self.posted += 1
        return self.client.get(route)


def test_a_row_stored_while_a_stage_is_read_fails_the_stage() -> None:
    """``_read_stage`` asks for the served row count before the five reads and again after them.
    On a store nothing writes to, the two agree and the stage is returned with its count. When a
    row is stored between the two asks the stage fails, so no stage reports a row count that its
    five reads were not all served beside. The store is the suite's own scratch store, and the row
    is a hand-built one (a made-up watch, made-up figures, a made-up day)."""
    with TestClient(app) as client:
        reads, served = _read_stage(client)
        assert (sorted(reads), served) == (sorted(READS), 0)

        storing = _StoresARowOnTheFirstRead(client)
        with pytest.raises(AssertionError, match="served 0 rows before the five reads and 1 after"):
            _read_stage(storing)
        assert storing.posted == 1

        _reads, served = _read_stage(client)
        assert served == 1


# ---------------------------------------------------------------------------
# Half two: the scan
# ---------------------------------------------------------------------------

#: The names the string rule looks for, in lower case.
TABLE_WORDS = ("daily_resting_hr", "garmin_day_bpm", "garmin_7day_avg_bpm")
#: The names the call rule looks for: the two store functions and the store's private read of
#: one row, which ``persist_resting_hr`` calls.
STORE_FUNCTIONS = ("persist_resting_hr", "list_resting_hr", "_stored_resting_hr")
STRING, CALL = "string", "call"
#: The unit name of a file's code outside any function.
MODULE = "<module>"

DB = "runcoach_api/db.py"
MAIN = "runcoach_api/main.py"
JOB = "runcoach_api/imports/job.py"
SESSION_LOAD = "runcoach_api/metrics/session_load.py"
LOAD_CHART = "runcoach_api/metrics/load_chart.py"
HRV_TREND = "runcoach_api/metrics/hrv_trend.py"
BUILDUP_ROWS = "runcoach_api/metrics/buildup_rows.py"

#: Every unit that may name the table or call the store, as (file, unit, statement) -> the rules
#: that mark it today. ``statement`` is the assigned name for a module unit, the label of one
#: statement for a function allowed statement by statement, and empty for a function allowed
#: whole. Written from the feature's list of the table's writers and readers and checked against
#: the tree by the scan; ``_RESTING_HR_COLUMNS`` is the store functions' own column tuple, and
#: ``persist_resting_hr`` is the one caller of ``_stored_resting_hr``.
ALLOWED: dict[tuple[str, str, str], frozenset[str]] = {
    (DB, MODULE, "_SCHEMA_DDL"): frozenset({STRING}),
    (DB, MODULE, "_RESTING_HR_COLUMNS"): frozenset({STRING}),
    (DB, "_stored_resting_hr", ""): frozenset({STRING}),
    (DB, "persist_resting_hr", ""): frozenset({STRING, CALL}),
    (DB, "list_resting_hr", ""): frozenset({STRING}),
    (MAIN, MODULE, "_NO_RESTING_HR_TABLE"): frozenset({STRING}),
    (MAIN, "_create_resting_hr", ""): frozenset({CALL}),
    (MAIN, "list_resting_hr", ""): frozenset({CALL}),
    (JOB, "_Job.read_monitoring_file", ""): frozenset({CALL}),
    # The build-up row's resting heart rate (F041 reference section 5): one value per day from the
    # rows the route hands it, at the one statement that collects the day column. It calls no
    # store function.
    (BUILDUP_ROWS, "_day_values", "call append"): frozenset({STRING}),
    # The build-up report's snapshot reader (F041 reference section 8), which reads the rows for
    # the report's resting-HR windows at the one statement that binds ``resting_hr``.
    (DB, "read_buildup_inputs", "resting_hr = call list_resting_hr"): frozenset({CALL}),
    # The morning readiness check (F047 AC-4) reads Garmin's resting heart rate for its verdict on
    # purpose: ``_judge_readiness`` at the one statement that binds ``rhr_rows`` from
    # ``list_resting_hr``, and ``_readiness_rhr_days`` at the two statements that name the day
    # column, the ``if`` that skips a row without it and the ``return`` that serves it. The function
    # has two ``if`` statements, so their headers are judged together as ``<If> (again)`` and
    # ``REFERENCES`` lets them hold the one day column between them.
    (MAIN, "_judge_readiness", "rhr_rows = call list_resting_hr"): frozenset({CALL}),
    (MAIN, "_readiness_rhr_days", "<If> (again)"): frozenset({STRING}),
    (MAIN, "_readiness_rhr_days", "return <Tuple>"): frozenset({STRING}),
}

#: Every statement-level allowance, with each counted reference in it (a counted name for the call
#: rule, a counted string for the string rule) labelled by where it sits (``_reference_label``): an
#: allowed statement may hold these references and no other, so a second reader written inside it
#: is a finding although the statement keeps its label.
REFERENCES: dict[tuple[str, str, str], tuple[str, ...]] = {
    (BUILDUP_ROWS, "_day_values", "call append"): ("call append",),
    (DB, "read_buildup_inputs", "resting_hr = call list_resting_hr"): ("call list_resting_hr",),
    (MAIN, "_judge_readiness", "rhr_rows = call list_resting_hr"): ("call list_resting_hr",),
    (MAIN, "_readiness_rhr_days", "<If> (again)"): ("-",),
    (MAIN, "_readiness_rhr_days", "return <Tuple>"): ("call float",),
}

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


class Finding(NamedTuple):
    """One rule marking one unit: where, which rule, and the first line it fired on; in a function
    judged statement by statement, each counted reference of that rule labelled by where it sits."""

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
    """How a top-level statement is named in a finding: the assigned name when it assigns a
    literal to one name, that name with ``(computed)`` when the value is not a literal, ``class
    Name`` for a class, and the statement's kind in angle brackets otherwise."""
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
    """The names a top-level statement binds by assignment: every name among the targets of a
    plain assignment (a chained or an unpacking one included), and the target of an annotated
    assignment that has a value or of an augmented one. Any other statement binds none here."""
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
    """A file's units: its outermost functions as (qualified name, node), and its module unit as
    (statement label, the nodes of that top-level statement that sit outside any function). When
    more than one top-level statement binds a name, a statement labelled by that name alone is
    labelled ``<name> (assigned again)`` instead: an allowed name covers one statement."""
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
            module.append((f"{label} (assigned again)" if bound[label] > 1 else label, sink))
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
    callee (``call append``), an assignment by its targets and its value's label
    (``resting_hr = call list_resting_hr``), a ``return`` by its value's label, a nested ``def`` or
    class by its name, anything else by its kind in angle brackets."""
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
    kind (``<For>``), and its body's statements are split in turn; a nested ``def`` or lambda stays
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
    return {(file, unit) for file, unit, statement in ALLOWED if statement and unit != MODULE}


def _rule_of(node: ast.AST) -> str | None:
    """The rule that marks ``node``, if one does: a string constant holding a counted name, or a
    reference to a counted store function."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        text = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
        return STRING if any(word in text.lower() for word in TABLE_WORDS) else None
    if (
        (isinstance(node, ast.Name) and node.id in STORE_FUNCTIONS)
        or (isinstance(node, ast.Attribute) and node.attr in STORE_FUNCTIONS)
        or (isinstance(node, ast.alias) and node.name.rpartition(".")[2] in STORE_FUNCTIONS)
    ):
        return CALL
    return None


def _marks(nodes: Iterator[ast.AST] | list[ast.AST]) -> dict[str, int]:
    """The rules that mark these nodes: rule -> the first line it fired on."""
    marks: dict[str, int] = {}
    for node in nodes:
        how = _rule_of(node)
        if how is not None:
            line = getattr(node, "lineno", 0)
            marks[how] = min(marks.get(how, line), line)
    return marks


def _reference_label(node: ast.AST, parents: dict[ast.AST, ast.AST], inside: set[int]) -> str:
    """Where a counted reference sits in its statement: the innermost keyword argument holding it
    (``rows=``) and the innermost call holding it (``call list_resting_hr``), each left out when
    there is none, ``-`` when there is neither. ``inside`` is the statement's nodes."""
    keyword = call = None
    current = parents.get(node)
    while current is not None and id(current) in inside:
        if keyword is None and isinstance(current, ast.keyword):
            keyword = f"{current.arg}="
        if call is None and isinstance(current, ast.Call):
            call = _value_label(current)
        current = parents.get(current)
    return ", ".join(part for part in (keyword, call) if part) or "-"


def _references(nodes: list[ast.AST], parents: dict[ast.AST, ast.AST], how: str) -> tuple[str, ...]:
    """Every reference among a statement's nodes that the rule ``how`` counts, labelled, sorted."""
    inside = {id(node) for node in nodes}
    return tuple(sorted(_reference_label(node, parents, inside) for node in nodes if _rule_of(node) == how))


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
                parents = {
                    child: parent for parent in ast.walk(node) for child in ast.iter_child_nodes(parent)
                }
                for statement, nodes in _function_statements(node):
                    for how, line in sorted(_marks(nodes).items()):
                        findings.append(
                            Finding(file, name, statement, how, line, _references(nodes, parents, how))
                        )
                continue
            for how, line in sorted(_marks(_all_code(node)).items()):
                findings.append(Finding(file, name, "", how, line))
    return report, findings


def _references_differ(finding: Finding) -> bool:
    """Whether a finding at a statement-level allowance holds other references than
    ``REFERENCES`` lists for it (an allowance it does not list allows none)."""
    if finding.key not in ALLOWED or finding.statement == "" or finding.unit == MODULE:
        return False
    return finding.references != REFERENCES.get(finding.key, ())


def not_allowed(findings: list[Finding]) -> list[Finding]:
    """The findings ``ALLOWED`` does not cover: a unit off the list, a listed unit marked by a
    rule not written beside it, or an allowed statement whose counted references are not the ones
    ``REFERENCES`` lists."""
    return [
        finding
        for finding in findings
        if finding.how not in ALLOWED.get(finding.key, frozenset()) or _references_differ(finding)
    ]


def stale(findings: list[Finding]) -> dict[tuple[str, str, str], tuple[list[str], list[str]]]:
    """The allowances the tree no longer bears out: key -> (rules allowed, rules found), for every
    key whose found rules differ from the allowed ones."""
    found: dict[tuple[str, str, str], set[str]] = {}
    for finding in findings:
        found.setdefault(finding.key, set()).add(finding.how)
    return {
        key: (sorted(hows), sorted(found.get(key, set())))
        for key, hows in ALLOWED.items()
        if frozenset(found.get(key, set())) != hows
    }


def _show(findings: list[Finding]) -> None:
    for finding in findings:
        statement = f" {finding.statement}" if finding.statement else ""
        print(f"  {finding.file}:{finding.line} {finding.unit}{statement}: {finding.how} rule")


def test_only_the_allowed_functions_name_the_table_or_call_its_functions() -> None:
    _report, findings = scan(SRC)
    _show(findings)
    assert [finding.place for finding in not_allowed(findings)] == []


def test_every_source_file_was_scanned_function_by_function() -> None:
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
    # The files the allowed list and the planted tests name are among them.
    assert {DB, MAIN, JOB, SESSION_LOAD, LOAD_CHART, HRV_TREND} <= set(report)
    for file, text in walked.items():
        if not text.strip():
            assert report[file] == 0, file
            continue
        # At least the module unit and one unit per top-level def line.
        top_level_defs = len(re.findall(r"^(?:async def|def) ", text, flags=re.MULTILINE))
        assert report[file] >= 1 + top_level_defs, (file, report[file], top_level_defs)


def test_the_allowed_list_names_no_function_that_does_not_exist() -> None:
    _report, findings = scan(SRC)
    found: dict[tuple[str, str, str], set[str]] = {}
    for finding in findings:
        found.setdefault(finding.key, set()).add(finding.how)
    for key, hows in ALLOWED.items():
        print(f"  {key}: allowed {sorted(hows)}, found {sorted(found.get(key, set()))}")
    assert {key: frozenset(found.get(key, set())) for key in ALLOWED} == ALLOWED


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


def _plant_before_assignment(copy: Path, file: str, name: str, code: str) -> None:
    """Write ``code`` as a top-level statement of ``file`` in the copy, on the line before the
    one statement that assigns ``name`` there."""
    path = copy / file
    text = path.read_text(encoding="utf-8")
    [real] = [node for node in ast.parse(text).body if name in _names_bound(node)]
    lines = text.split("\n")
    lines.insert(real.lineno - 1, code)
    _write_planted(path, "\n".join(lines))


def _caught(copy: Path) -> list[tuple[str, str, str, str]]:
    _report, findings = scan(copy)
    caught = not_allowed(findings)
    _show(caught)
    return [finding.place for finding in caught]


def test_the_copy_is_clean_before_anything_is_planted(copy: Path) -> None:
    """The planted tests' baseline: the unedited copy has no finding off the list, so what each
    of them catches is what it planted."""
    assert _caught(copy) == []


def test_a_reader_planted_in_the_session_load_path_of_db_is_caught(copy: Path) -> None:
    """``db.read_session_load_rows`` reads every session's saved load for the chart; a read of the
    resting heart rate table beside it is what "a metric reads the table" would look like."""
    _plant_in_function(
        copy,
        DB,
        "read_session_load_rows",
        f'conn.execute("SELECT day, garmin_day_bpm FROM {TABLE}").fetchall()',
    )
    assert _caught(copy) == [(DB, "read_session_load_rows", "", STRING)]


def test_a_reader_planted_in_the_load_metrics_module_is_caught(copy: Path) -> None:
    _plant_in_function(
        copy,
        SESSION_LOAD,
        "compute_session_load",
        f'resting = inputs["conn"].execute("SELECT * FROM {TABLE}")',
    )
    assert _caught(copy) == [(SESSION_LOAD, "compute_session_load", "", STRING)]


def test_a_planted_call_to_list_resting_hr_is_caught(copy: Path) -> None:
    """The attribute form: ``db.list_resting_hr(...)`` in the load chart's builder."""
    _plant_in_function(copy, LOAD_CHART, "build_chart", "resting = db.list_resting_hr(rows.conn, None, None)")
    assert _caught(copy) == [(LOAD_CHART, "build_chart", "", CALL)]


def test_a_planted_module_level_read_is_caught(copy: Path) -> None:
    _plant_at_module_level(
        copy, HRV_TREND, f'_RESTING_ROWS = _connection().execute("SELECT day FROM {TABLE}").fetchall()'
    )
    assert _caught(copy) == [(HRV_TREND, MODULE, "_RESTING_ROWS (computed)", STRING)]


#: Module-level code planted at the end of a file that has an allowed module statement: (code,
#: the labels the findings carry, in file order). A new name is off the list; a bare statement and
#: a class attribute have no allowed name at all; a read under an allowed name is not a literal,
#: and it binds that name a second time, so the file's real statement is a finding beside it.
_MODULE_LEVEL_PLANTS = {
    "a-new-name": (f'_RESTING_SQL = "SELECT day FROM {TABLE}"', ("_RESTING_SQL",)),
    "a-computed-value-under-the-allowed-name": (
        f'{{allowed}} = _connection().execute("SELECT day FROM {TABLE}").fetchall()',
        ("{allowed} (assigned again)", "{allowed} (computed)"),
    ),
    "a-bare-statement": (f'_connection().execute("SELECT day FROM {TABLE}")', ("<Expr>",)),
    "a-class-attribute": (f'class _Resting:\n    rows = "SELECT day FROM {TABLE}"', ("class _Resting",)),
}


@pytest.mark.parametrize("plant", list(_MODULE_LEVEL_PLANTS), ids=list(_MODULE_LEVEL_PLANTS))
def test_a_module_level_read_planted_in_db_is_caught(copy: Path, plant: str) -> None:
    """``db.py``'s module allowance covers its schema statement (and the column tuple), not the
    module unit: any other module-level statement naming the table is caught."""
    code, labels = _MODULE_LEVEL_PLANTS[plant]
    _plant_at_module_level(copy, DB, code.replace("{allowed}", "_SCHEMA_DDL"))
    assert _caught(copy) == [
        (DB, MODULE, label.replace("{allowed}", "_SCHEMA_DDL"), STRING) for label in labels
    ]


@pytest.mark.parametrize("plant", list(_MODULE_LEVEL_PLANTS), ids=list(_MODULE_LEVEL_PLANTS))
def test_a_module_level_read_planted_in_main_is_caught(copy: Path, plant: str) -> None:
    """``main.py``'s module allowance covers the one assignment ``_NO_RESTING_HR_TABLE``."""
    code, labels = _MODULE_LEVEL_PLANTS[plant]
    _plant_at_module_level(copy, MAIN, code.replace("{allowed}", "_NO_RESTING_HR_TABLE"))
    assert _caught(copy) == [
        (MAIN, MODULE, label.replace("{allowed}", "_NO_RESTING_HR_TABLE"), STRING) for label in labels
    ]


#: A second top-level statement binding an allowed module-level name: (code, how many marked
#: assignments of a literal the name then has in the file). A string and an annotated string are
#: marked themselves, so the real statement and the second one are both findings; a name built
#: from two parts and an augmented assignment hold no counted name, so the real statement alone
#: is the finding, and it is what names the file.
_SECOND_BINDINGS = {
    "a-string": (f'{{name}} = "SELECT day FROM {TABLE}"', 2),
    "an-annotated-string": (f'{{name}}: str = "SELECT day FROM {TABLE}"', 2),
    "a-name-built-from-two-parts": ('{name} = "daily_" + "resting_hr"', 1),
    "an-augmented-assignment": ("{name} += {name}", 1),
}
#: Every module-level name on the allowed list, with its file.
_ALLOWED_MODULE_NAMES = [(file, name) for file, unit, name in ALLOWED if unit == MODULE]


@pytest.mark.parametrize("where", ["after-the-real-statement", "before-the-real-statement"])
@pytest.mark.parametrize("second", list(_SECOND_BINDINGS))
@pytest.mark.parametrize(
    ("file", "name"), _ALLOWED_MODULE_NAMES, ids=[name for _file, name in _ALLOWED_MODULE_NAMES]
)
def test_a_second_statement_binding_an_allowed_module_name_is_caught(
    copy: Path, file: str, name: str, second: str, where: str
) -> None:
    """An allowed module-level name covers one statement. ``_NO_RESTING_HR_TABLE`` in ``main.py``
    and ``_RESTING_HR_COLUMNS`` and ``_SCHEMA_DDL`` in ``db.py`` are each bound a second time, at
    the end of the file and just before the real statement: every marked assignment of a literal
    to the name is then a finding labelled ``<name> (assigned again)``, the real one included, so
    a second string under an allowed name cannot pass as the first."""
    code, marked = _SECOND_BINDINGS[second]
    if where == "after-the-real-statement":
        _plant_at_module_level(copy, file, code.replace("{name}", name))
    else:
        _plant_before_assignment(copy, file, name, code.replace("{name}", name))
    assert _caught(copy) == [(file, MODULE, f"{name} (assigned again)", STRING)] * marked


def test_the_allowed_module_names_are_the_three_the_tree_has() -> None:
    """The names the test above walks are read from ``ALLOWED``; this is the list they must be."""
    assert sorted(_ALLOWED_MODULE_NAMES) == [
        (DB, "_RESTING_HR_COLUMNS"),
        (DB, "_SCHEMA_DDL"),
        (MAIN, "_NO_RESTING_HR_TABLE"),
    ]


def test_a_planted_call_to_the_private_row_read_is_caught(copy: Path) -> None:
    """``db._stored_resting_hr`` is the store's own ``SELECT`` of one row. A metric that calls it
    reads the table with no counted string and neither store function's name, so its name is one
    of the three the call rule counts."""
    _plant_in_function(
        copy,
        SESSION_LOAD,
        "compute_session_load",
        'resting = db._stored_resting_hr(inputs["conn"], inputs["day"], 0)',
    )
    assert _caught(copy) == [(SESSION_LOAD, "compute_session_load", "", CALL)]


def test_a_planted_wrapper_of_the_private_row_read_is_caught_and_its_caller_is_not(copy: Path) -> None:
    """A new function in ``db.py`` that holds no counted string and returns
    ``_stored_resting_hr``'s result, and a metric that calls the new function. The scan names the
    new function, because it references a counted name. It does not name the metric that calls
    it: that caller holds no counted string and no counted name, and the scan does not follow a
    call one step out. The read is caught where the new function is written."""
    _plant_at_module_level(
        copy,
        DB,
        "def _resting_on(conn, day, watch_serial):\n    return _stored_resting_hr(conn, day, watch_serial)",
    )
    _plant_in_function(
        copy,
        SESSION_LOAD,
        "compute_session_load",
        'resting = db._resting_on(inputs["conn"], inputs["day"], 0)',
    )
    assert _caught(copy) == [(DB, "_resting_on", "", CALL)]


def test_the_table_name_built_from_parts_is_caught_by_the_function_call_rule(copy: Path) -> None:
    """Neither part of the built name holds a counted name, so the string rule alone would miss
    this reader; the bare-name call to ``list_resting_hr`` is what marks it."""
    _plant_at_module_level(
        copy,
        HRV_TREND,
        "def _resting_days(conn):\n"
        '    table = "daily_" + "resting_hr"\n'
        "    return [row for row in list_resting_hr(conn, None, None) if table]",
    )
    assert _caught(copy) == [(HRV_TREND, "_resting_days", "", CALL)]


@pytest.mark.parametrize(
    "text",
    ["garmin_day_bpm", "garmin_7day_avg_bpm", TABLE.upper()],
    ids=["the-day-column", "the-7-day-column", "the-table-in-capitals"],
)
def test_a_read_naming_one_counted_name_only_is_caught(copy: Path, text: str) -> None:
    """Each column name marks a unit on its own, and so does the table name in capitals."""
    _plant_in_function(copy, SESSION_LOAD, "compute_session_load", f'resting = inputs["resting"]["{text}"]')
    assert _caught(copy) == [(SESSION_LOAD, "compute_session_load", "", STRING)]


def test_a_planted_import_of_a_store_function_under_another_name_is_caught(copy: Path) -> None:
    """``from ... import list_resting_hr as stored_days`` hides every later call from the name
    and attribute forms, so the import itself is a reference."""
    _plant_at_module_level(copy, LOAD_CHART, "from runcoach_api.db import list_resting_hr as stored_days")
    assert _caught(copy) == [(LOAD_CHART, MODULE, "<ImportFrom>", CALL)]


def test_a_reader_planted_in_a_nested_function_is_caught_in_the_function_around_it(copy: Path) -> None:
    """A nested function belongs to the unit it is written in, so a read cannot hide in one."""
    _plant_in_function(
        copy,
        LOAD_CHART,
        "build_chart",
        f'resting = lambda conn: conn.execute(f"SELECT day FROM {TABLE} WHERE day <= {{today}}")',
    )
    assert _caught(copy) == [(LOAD_CHART, "build_chart", "", STRING)]


def test_a_docstring_naming_the_table_is_not_a_finding(copy: Path) -> None:
    """Prose is not a read: a docstring that names the table and both columns marks nothing."""
    _plant_at_module_level(
        copy,
        HRV_TREND,
        "def _note():\n"
        f'    """Nothing here reads {TABLE}, garmin_day_bpm or garmin_7day_avg_bpm."""\n'
        "    return None",
    )
    assert _caught(copy) == []


# --- statement-level allowances (the build-up report's and the readiness check's reads) ---

#: The one statement of ``read_buildup_inputs`` and of ``_day_values`` that may be marked.
BUILDUP_READ = "resting_hr = call list_resting_hr"
DAY_VALUES_READ = "call append"
#: The one statement of ``_judge_readiness`` that may be marked, and the two of ``_readiness_rhr_days``.
READINESS_READ = "rhr_rows = call list_resting_hr"
READINESS_SKIP, READINESS_RETURN = "<If> (again)", "return <Tuple>"


@pytest.mark.parametrize(
    ("file", "function", "statement", "label", "how"),
    [
        (DB, "read_buildup_inputs", "resting_hr = list_resting_hr(conn)", f"{BUILDUP_READ} (again)", CALL),
        (DB, "read_buildup_inputs", "rows = list_resting_hr(conn)", "rows = call list_resting_hr", CALL),
        (DB, "read_buildup_inputs", "list_resting_hr(conn)", "call list_resting_hr", CALL),
        (
            DB,
            "read_buildup_inputs",
            'rows = _stored_resting_hr(conn, "", 0)',
            "rows = call _stored_resting_hr",
            CALL,
        ),
        (
            DB,
            "read_buildup_inputs",
            f'rows = conn.execute("SELECT day FROM {TABLE}").fetchall()',
            "rows = call fetchall",
            STRING,
        ),
        (
            BUILDUP_ROWS,
            "_day_values",
            'seven = {row["day"]: row["garmin_7day_avg_bpm"] for row in rows}',
            "seven = <DictComp>",
            STRING,
        ),
        (
            BUILDUP_ROWS,
            "_day_values",
            'by_day.setdefault(row["day"], []).append(row["garmin_day_bpm"])',
            f"{DAY_VALUES_READ} (again)",
            STRING,
        ),
        (
            MAIN,
            "_judge_readiness",
            "rhr_rows = db.list_resting_hr(conn, day, day)",
            f"{READINESS_READ} (again)",
            CALL,
        ),
        (
            MAIN,
            "_judge_readiness",
            "rows = db.list_resting_hr(conn, day, day)",
            "rows = call list_resting_hr",
            CALL,
        ),
        (
            MAIN,
            "_readiness_rhr_days",
            'seven = {row["day"]: row["garmin_7day_avg_bpm"] for row in rows}',
            "seven = <DictComp>",
            STRING,
        ),
        (
            MAIN,
            "_readiness_rhr_days",
            'if rows and rows[0]["garmin_7day_avg_bpm"] is None: pass',
            READINESS_SKIP,
            STRING,
        ),
    ],
    ids=[
        "same-label-in-the-reader",
        "other-target-in-the-reader",
        "bare-call-in-the-reader",
        "private-row-read-in-the-reader",
        "sql-in-the-reader",
        "seven-day-column-in-the-row-builder",
        "same-label-in-the-row-builder",
        "same-label-in-the-readiness-judge",
        "other-target-in-the-readiness-judge",
        "seven-day-column-in-the-readiness-days",
        "third-if-in-the-readiness-days",
    ],
)
def test_a_second_reader_beside_the_allowed_statement_is_red(
    copy: Path, file: str, function: str, statement: str, label: str, how: str
) -> None:
    """``read_buildup_inputs`` and ``_judge_readiness`` may read the rows at one statement,
    ``_day_values`` may name the day column at one statement and ``_readiness_rhr_days`` at two. A
    second reader planted beside the allowed statement is a finding under its own label, and a copy
    of the allowed statement makes both ``(again)``, which is not the allowed label. In
    ``_readiness_rhr_days`` the allowed label is already ``<If> (again)``, so a third ``if`` naming a
    counted column joins it and is caught by the references ``REFERENCES`` pins for it."""
    _plant_in_function(copy, file, function, statement)
    assert _caught(copy) == [(file, function, label, how)]


@pytest.mark.parametrize(
    ("file", "function", "allowed", "second", "label", "how"),
    [
        (
            DB,
            "read_buildup_inputs",
            "resting_hr = list_resting_hr(conn)",
            'resting_hr = list_resting_hr(conn, *_stored_resting_hr(conn, "", 0))',
            BUILDUP_READ,
            CALL,
        ),
        (
            BUILDUP_ROWS,
            "_day_values",
            '.append(row["garmin_day_bpm"])',
            '.append(row["garmin_day_bpm"] - row["garmin_7day_avg_bpm"])',
            DAY_VALUES_READ,
            STRING,
        ),
        (
            MAIN,
            "_judge_readiness",
            "rhr_rows = db.list_resting_hr(conn,",
            'rhr_rows = db.list_resting_hr(conn, *db._stored_resting_hr(conn, "", 0),',
            READINESS_READ,
            CALL,
        ),
        (
            MAIN,
            "_readiness_rhr_days",
            'float(row["garmin_day_bpm"])',
            'float(row["garmin_day_bpm"] - row["garmin_7day_avg_bpm"])',
            READINESS_RETURN,
            STRING,
        ),
    ],
    ids=[
        "private-row-read-inside-the-reader",
        "seven-day-column-inside-the-row-builder",
        "private-row-read-inside-the-readiness-judge",
        "seven-day-column-inside-the-readiness-days",
    ],
)
def test_a_second_reader_inside_the_allowed_statement_is_red(
    copy: Path, file: str, function: str, allowed: str, second: str, label: str, how: str
) -> None:
    """An allowed statement is not allowed whole: ``REFERENCES`` pins each counted reference it
    holds, so a second one written inside it is a finding although the statement keeps its label."""
    path = copy / file
    text = path.read_text(encoding="utf-8")
    assert text.count(allowed) == 1, f"the allowed statement of {function} is not where this test plants"
    _write_planted(path, text.replace(allowed, second))
    assert _caught(copy) == [(file, function, label, how)]


def test_the_build_up_read_is_allowed_by_statement(copy: Path) -> None:
    """In the real tree the two build-up units are marked at exactly their allowed statement, each
    with the one counted reference ``REFERENCES`` pins, and neither unit is allowed whole. The read
    moved to another statement is a finding, and the allowance then reads stale."""
    _report, findings = scan(SRC)
    units = {(DB, "read_buildup_inputs"), (BUILDUP_ROWS, "_day_values")}
    marked = [
        (finding.place, finding.references) for finding in findings if (finding.file, finding.unit) in units
    ]
    print(f"  the build-up units are marked at: {marked}")
    assert marked == [
        ((DB, "read_buildup_inputs", BUILDUP_READ, CALL), ("call list_resting_hr",)),
        ((BUILDUP_ROWS, "_day_values", DAY_VALUES_READ, STRING), ("call append",)),
    ]
    assert [key for key in ALLOWED if (key[0], key[1]) in units] == [
        (BUILDUP_ROWS, "_day_values", DAY_VALUES_READ),
        (DB, "read_buildup_inputs", BUILDUP_READ),
    ]
    # Every statement-level allowance pins its references, and REFERENCES pins nothing else.
    assert sorted(REFERENCES) == sorted(key for key in ALLOWED if key[2] and key[1] != MODULE)

    path = copy / DB
    text = path.read_text(encoding="utf-8")
    _write_planted(path, text.replace("resting_hr = list_resting_hr(conn)", "stored = list_resting_hr(conn)"))
    assert _caught(copy) == [(DB, "read_buildup_inputs", "stored = call list_resting_hr", CALL)]
    assert stale(scan(copy)[1]) == {(DB, "read_buildup_inputs", BUILDUP_READ): (["call"], [])}


def test_built_rows_are_plausible_on_real_watches(witness: Witness) -> None:
    """The hand-built rows sit in a plausible range on two real watch products, named by the FIT
    profile itself, so a reader with a plausibility gate or a filter on the watch would still see
    them. The store holds them as built: each serial under its product's name, with its figures."""
    for watch in BUILT_WATCHES:
        assert 35 <= watch.day_bpm <= 90 and 35 <= watch.week_avg_bpm <= 90, watch
        assert fitdecode.profile.FIELD_TYPES["garmin_product"].enum[watch.product] == watch.name, watch
    assert sorted(watch.name for watch in BUILT_WATCHES) == ["fr235", "fr945_lte"]
    print(f"  the hand-built rows as stored: {sorted(witness.built_stored)}")
    assert witness.built_stored == {
        (watch.serial, watch.name, watch.day_bpm, watch.week_avg_bpm) for watch in BUILT_WATCHES
    }
