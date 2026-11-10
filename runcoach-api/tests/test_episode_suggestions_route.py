"""F035 AC6, AC7 and AC8 (API side): ``GET /episodes/suggestions`` through the app.

The route reads every stored Strava row, the stored running sessions with their saved load and
the episodes in one read transaction, and serves ``metrics.episode_suggestions.suggest`` over them
in the configured ``athlete_timezone`` (``America/Vancouver`` here): ``{candidates, strava_rows,
notes_read}``. ``since`` is a ``YYYY-MM-DD`` query string; any other value is a 422 on
``["query", "since"]``. Nothing is written.

The stores are seeded by ``tests/support/episode_fixtures.py`` (F035 reference section 6's
fixtures A, B and C) through the store's own writers. Every expected body below is written by hand
from the reference, never computed with the module; the excerpts are the joined name, description
and private note (nulls as "", joined by " | ").

**Adversarial probe table** (rule adversarial-input-probes-are-a-task-deliverable): the inputs
the route reads after the store has them, driven through the route.

| input | result | test |
|---|---|---|
| ``since`` ``2021-9-1``, ``20210901``, ``2021-02-30``, ``2021-09-01T00:00:00``, ``""``, `` 2021-09-01`` | 422 on ``["query", "since"]`` | ``test_a_malformed_since_is_422_on_query_since`` |
| ``since`` absent | every candidate | fixture A |
| ``since`` equal to a candidate's ``last_day`` | that candidate served | ``test_since_2021_12_04_serves_only_the_last_candidate`` |
| a Strava row of a non-running type or ``deleted_in_strava`` | counted in ``strava_rows``, not read | fixture A (9 rows, 7 read) |
| a Strava row with a null ``start_time`` | counted, not read | ``test_a_null_start_time_strava_row_is_counted_and_not_read`` |
| no Strava row at all | ``strava_rows`` 0, ``notes_read`` false | fixture C |
| a running session saved as ``strava_not_running``, ``sport_not_running`` or ``declared_capture`` | no run day | ``test_strava_not_running_and_sport_not_running_sessions_make_no_run_day``, fixture A |
| a session whose sport is not ``running`` | not read | ``test_strava_not_running_and_sport_not_running_sessions_make_no_run_day`` |
| a running session with no saved load row | a run day; read with null load columns | ``test_a_running_session_with_no_saved_load_is_a_run_day``, ``test_the_reader_returns_a_running_session_with_no_saved_load_with_null_load_columns`` |
| an episode with ``first_day`` 0001-01-01 or 0001-01-14 | 201, then suggestions 200 | ``test_an_episode_in_year_one_leaves_suggestions_readable`` |
| a Strava ``start_time`` in year 0001; Strava rows and runs in late 9999 | 200: the first counted and not dated, the rest grouped | ``test_start_times_at_the_ends_of_the_calendar_leave_suggestions_readable`` |
"""

from __future__ import annotations

import importlib.util
import inspect
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api.config import AppConfig
from runcoach_api.main import app

SUPPORT = Path(__file__).parent / "support"
PATH = "/episodes/suggestions"


def _load_support(name: str):
    """``tests/`` is not a package (importlib mode), so support modules load from their path."""
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


fixtures = _load_support("episode_fixtures")
session_loads = sys.modules["session_loads"]


@pytest.fixture
def use_store(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    """``use_store(data_dir=None)``: point the app at ``data_dir`` (the isolated store when None)
    with ``athlete_timezone`` ``America/Vancouver``, and clear the cached config."""

    def _use(data_dir: Path | None = None) -> Path:
        config = AppConfig(
            host="127.0.0.1",
            port=8000,
            data_dir=data_dir or isolated_data_dir,
            resting_hrv_profile_names=[],
            threshold_workout_names=[],
            athlete_timezone=fixtures.ZONE_NAME,
        )
        monkeypatch.setattr(db_module.config_module, "load_config", lambda *a, **k: config)
        db_module._load_config_cached.cache_clear()
        return config.data_dir

    return _use


@contextmanager
def _connection() -> Iterator[sqlite3.Connection]:
    conn = db_module.get_connection()
    try:
        yield conn
    finally:
        conn.close()


def _seed(*seeders) -> None:
    with _connection() as conn:
        for seeder in seeders:
            seeder(conn)


def _suggest(**params) -> dict:
    with TestClient(app) as client:
        response = client.get(PATH, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _hit(day: str, activity_id: int, matched: list[str], excerpt: str) -> dict:
    return {"date": day, "activity_id": activity_id, "matched": matched, "excerpt": excerpt}


def _gap(first_day: str, last_day: str, days: int) -> dict:
    return {"first_day": first_day, "last_day": last_day, "days": days}


def _candidate(first_day: str, last_day: str, notes=(), run_gaps=()) -> dict:
    return {"first_day": first_day, "last_day": last_day, "notes": list(notes), "run_gaps": list(run_gaps)}


A_AUGUST = _candidate("2021-08-01", "2021-08-01", [_hit("2021-08-01", 101, ["flu"], "Still getting over the flu |  | ")])
A_SEPTEMBER = _candidate(
    "2021-09-18",
    "2021-11-06",
    [
        _hit("2021-09-18", 102, ["calf"], "Morning Run | Cut short by tight calf | "),
        _hit("2021-09-22", 103, ["calf"], "Morning Run |  | Calf still way too tight"),
        _hit("2021-10-01", 104, ["calf", "sore"], "Calf is still tight and sore |  | "),
        _hit("2021-11-06", 106, ["calf"], "Walk Run #2, calf tightened up |  | "),
    ],
    [_gap("2021-10-01", "2021-11-06", 36)],
)
A_NOVEMBER = _candidate(
    "2021-11-27",
    "2021-12-04",
    [
        _hit("2021-11-27", 107, ["calf"], "Calf tightened up half way |  | "),
        _hit("2021-12-04", 108, ["sore"], "Callaghan has a sore paw |  | "),
    ],
)


def test_fixture_a_through_the_route_serves_three_candidates_and_nine_rows(use_store) -> None:
    """AC6: the three candidates with their hits, matched words, excerpts and the 36-day run gap
    the 10-20 capture does not end; the ski and deleted rows are counted and not read."""
    use_store()
    _seed(fixtures.fixture_a)
    assert _suggest() == {"candidates": [A_AUGUST, A_SEPTEMBER, A_NOVEMBER], "strava_rows": 9, "notes_read": True}


def test_a_stored_episode_hides_the_september_candidate(use_store) -> None:
    """AC7: an episode posted through ``POST /episodes`` (2021-09-18, rebuild 2021-11-06; covered
    09-04 to 11-20) hides the 09-18 candidate; 08-01 and 11-27 are served."""
    use_store()
    _seed(fixtures.fixture_a)
    with TestClient(app) as client:
        created = client.post(
            "/episodes", json={"first_day": "2021-09-18", "rebuild_start": "2021-11-06", "cause": "load_injury"}
        )
        assert created.status_code == 201, created.text
        response = client.get(PATH)
    assert response.status_code == 200, response.text
    assert response.json() == {"candidates": [A_AUGUST, A_NOVEMBER], "strava_rows": 9, "notes_read": True}


def test_since_2021_12_04_serves_only_the_last_candidate(use_store) -> None:
    """AC7: with the episode, ``since`` 2021-12-04 serves only 11-27 to 12-04, whose last day
    equals it; without ``since`` 08-01 is served too."""
    use_store()
    _seed(fixtures.fixture_a, fixtures.fixture_a_episode)
    assert _suggest(since="2021-12-04") == {"candidates": [A_NOVEMBER], "strava_rows": 9, "notes_read": True}
    assert _suggest(since="2021-12-05")["candidates"] == []
    assert _suggest()["candidates"] == [A_AUGUST, A_NOVEMBER]


def test_fixture_b_edges_through_the_route(use_store, tmp_path: Path) -> None:
    """AC7: hits 14 days apart group, 15 days apart do not; with an episode on 2022-06-01 alone
    (covered 05-18 to 06-15), in two separate stores, a lone 06-15 hit is hidden and a lone 06-16
    hit served."""
    use_store()
    _seed(fixtures.fixture_b_pairs)
    assert _suggest() == {
        "candidates": [
            _candidate(
                "2022-01-01",
                "2022-01-15",
                [
                    _hit("2022-01-01", 201, ["sore", "calf"], "sore calf |  | "),
                    _hit("2022-01-15", 202, ["calf"], "calf again |  | "),
                ],
            ),
            _candidate("2022-03-01", "2022-03-01", [_hit("2022-03-01", 203, ["knee"], "knee niggle |  | ")]),
            _candidate("2022-03-16", "2022-03-16", [_hit("2022-03-16", 204, ["knee"], "knee again |  | ")]),
        ],
        "strava_rows": 4,
        "notes_read": True,
    }

    use_store(tmp_path / "edge-0615")
    _seed(lambda conn: fixtures.fixture_b_edge(conn, "2022-06-15"))
    assert _suggest() == {"candidates": [], "strava_rows": 1, "notes_read": True}

    use_store(tmp_path / "edge-0616")
    _seed(lambda conn: fixtures.fixture_b_edge(conn, "2022-06-16"))
    assert _suggest() == {
        "candidates": [
            _candidate(
                "2022-06-16", "2022-06-16", [_hit("2022-06-16", 205, ["hamstring"], "hamstring tight |  | ")]
            )
        ],
        "strava_rows": 1,
        "notes_read": True,
    }


def test_fixture_c_serves_one_gap_and_notes_read_false(use_store) -> None:
    """AC8: two runs 31 days apart and no Strava row: one candidate, its run gap, notes not read."""
    use_store()
    _seed(fixtures.fixture_c)
    assert _suggest() == {
        "candidates": [_candidate("2026-01-18", "2026-02-18", run_gaps=[_gap("2026-01-18", "2026-02-18", 31)])],
        "strava_rows": 0,
        "notes_read": False,
    }


@pytest.mark.parametrize(
    "since",
    ["2021-9-1", "20210901", "2021-02-30", "2021-09-01T00:00:00", "", " 2021-09-01", "2021-09-01 "],
    ids=["2021-9-1", "20210901", "2021-02-30", "date-time", "empty", "leading-space", "trailing-space"],
)
def test_a_malformed_since_is_422_on_query_since(use_store, since: str) -> None:
    """AC7 and reference section 2: a ``since`` that is not a ``YYYY-MM-DD`` calendar date is
    FastAPI's 422 on ``["query", "since"]``; ``20210901`` is not read as a Unix time."""
    use_store()
    _seed(fixtures.fixture_a)
    with TestClient(app) as client:
        response = client.get(PATH, params={"since": since})
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert [entry["loc"] for entry in detail] == [["query", "since"]]


def test_strava_not_running_and_sport_not_running_sessions_make_no_run_day(use_store) -> None:
    """Reference section 4: a running session saved as ``strava_not_running`` or
    ``sport_not_running`` is no run day, and a session whose sport is not ``running`` is not read,
    so none of them ends the 31-day run gap between the two counted runs."""
    use_store()

    def seed(conn: sqlite3.Connection) -> None:
        fixtures.add_session(conn, "2026-01-01")
        fixtures.add_session(conn, "2026-01-08", reason="strava_not_running")
        fixtures.add_session(conn, "2026-01-15", reason="sport_not_running")
        fixtures.add_session(conn, "2026-01-22", sport="cycling", device="edge")
        fixtures.add_session(conn, "2026-02-01")

    _seed(seed)
    assert _suggest() == {
        "candidates": [_candidate("2026-01-01", "2026-02-01", run_gaps=[_gap("2026-01-01", "2026-02-01", 31)])],
        "strava_rows": 0,
        "notes_read": False,
    }


def _seed_two_runs_and_a_middle_one() -> str:
    """Runs on 2026-01-01 and 2026-01-20 (19 days apart) and one on 2026-01-10; returns the middle
    session's id."""
    with _connection() as conn:
        fixtures.add_sessions(conn, ["2026-01-01", "2026-01-20"])
        return fixtures.add_session(conn, "2026-01-10")


def _delete_saved_load(session_id: str) -> None:
    with _connection() as conn, conn:
        conn.execute(f"DELETE FROM {db_module.SESSION_LOADS_TABLE} WHERE session_id = ?", (session_id,))


def test_a_running_session_with_no_saved_load_is_a_run_day(use_store) -> None:
    """A running session with no ``session_loads`` row is still read (a left join) and counts as a
    run day, so it splits the 19 days between the two counted runs into 9 and 10: no run gap.

    The saved load is deleted after the app's startup, because startup's ``init_schema`` fills a
    missing saved load back in; deleted before it, the route would read a filled row."""
    use_store()
    middle = _seed_two_runs_and_a_middle_one()
    with TestClient(app) as client:
        _delete_saved_load(middle)
        with _connection() as conn:
            assert conn.execute(
                f"SELECT COUNT(*) FROM {db_module.SESSION_LOADS_TABLE} WHERE session_id = ?", (middle,)
            ).fetchone()[0] == 0
        response = client.get(PATH)
    assert response.status_code == 200, response.text
    assert response.json() == {"candidates": [], "strava_rows": 0, "notes_read": False}


def test_the_reader_returns_a_running_session_with_no_saved_load_with_null_load_columns(use_store) -> None:
    """``db.read_episode_suggestion_inputs`` called on the store directly, with the middle run's
    saved load deleted after ``init_schema``: the run is still in ``run_rows`` (a left join), its
    ``load_value`` and ``load_reason`` both null."""
    use_store()
    middle = _seed_two_runs_and_a_middle_one()
    _delete_saved_load(middle)
    with _connection() as conn:
        inputs = db_module.read_episode_suggestion_inputs(conn)
    rows = {row["session_id"]: (row["load_value"], row["load_reason"]) for row in inputs.run_rows}
    assert len(rows) == 3
    assert rows[middle] == (None, None)
    assert all(value is not None for sid, (value, _) in rows.items() if sid != middle)


def test_the_reader_selects_running_through_the_one_shared_rule() -> None:
    """The reader picks running sessions with ``db._SPORT_IS_RUNNING``, the one copy of the rule
    the other store readers use, not a predicate of its own."""
    source = inspect.getsource(db_module.read_episode_suggestion_inputs)
    assert "WHERE s.{_SPORT_IS_RUNNING}" in source
    assert "s.sport" not in source


def test_the_reader_reads_in_one_transaction(use_store) -> None:
    """The three reads run between one ``BEGIN`` and one ``COMMIT``, so they are one snapshot:
    the connection's statement trace starts with the ``BEGIN``, ends with the ``COMMIT``, and holds
    every ``SELECT`` between them."""
    use_store()
    _seed(fixtures.fixture_a, fixtures.fixture_a_episode)
    with _connection() as conn:
        statements: list[str] = []
        conn.set_trace_callback(lambda sql: statements.append(" ".join(sql.split())))
        inputs = db_module.read_episode_suggestion_inputs(conn)
        conn.set_trace_callback(None)
    print("  " + "\n  ".join(s[:90] for s in statements))
    selects = [s for s in statements if s.upper().startswith("SELECT")]
    assert statements[0].upper() == "BEGIN", statements
    assert statements[-1].upper() == "COMMIT", statements
    assert [s.upper() for s in statements].count("BEGIN") == 1
    assert [s.upper() for s in statements].count("COMMIT") == 1
    assert len(selects) == len(statements) - 2 >= 3, statements
    assert (len(inputs.strava_rows), len(inputs.episodes)) == (9, 1)


def test_a_null_start_time_strava_row_is_counted_and_not_read(use_store) -> None:
    """A Strava row with a null ``start_time`` is counted in ``strava_rows`` and never dated or read."""
    use_store()
    _seed(lambda conn: fixtures.add_strava(conn, 301, None, "Run", "calf pain"))
    assert _suggest() == {"candidates": [], "strava_rows": 1, "notes_read": True}


@pytest.mark.parametrize("first_day", ["0001-01-01", "0001-01-14"])
def test_an_episode_in_year_one_leaves_suggestions_readable(use_store, first_day: str) -> None:
    """An episode dated in the calendar's first 14 days is accepted, and its covered span starts at
    0001-01-01 instead of making every later suggestions read a 500."""
    use_store()
    _seed(fixtures.fixture_a)
    with TestClient(app, raise_server_exceptions=False) as client:
        created = client.post("/episodes", json={"first_day": first_day, "cause": "illness"})
        assert created.status_code == 201, created.text
        response = client.get(PATH)
    assert response.status_code == 200, response.text
    assert response.json()["candidates"] == [A_AUGUST, A_SEPTEMBER, A_NOVEMBER]


def test_start_times_at_the_ends_of_the_calendar_leave_suggestions_readable(use_store) -> None:
    """A Strava row in year 0001 (before the calendar in the athlete's zone) is counted and not
    dated; rows and runs in late 9999 are dated and grouped, the grouping stopping at 9999-12-31."""
    use_store()

    def seed(conn: sqlite3.Connection) -> None:
        fixtures.add_strava(conn, 401, "2021-05-01", "Run", "calf pain")
        fixtures.add_strava(conn, 402, "9999-12-20", "Run", "calf tight")
        fixtures.add_strava(conn, 403, "9999-12-30", "Run", "calf again")
        with conn:
            conn.execute(
                "UPDATE strava_activities SET start_time = ? WHERE activity_id = 401", ("0001-01-01T03:00:00+00:00",)
            )
        fixtures.add_sessions(conn, ["9999-12-01", "9999-12-30"])

    _seed(seed)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(PATH)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "candidates": [
            _candidate(
                "9999-12-01",
                "9999-12-30",
                [
                    _hit("9999-12-20", 402, ["calf"], "calf tight |  | "),
                    _hit("9999-12-30", 403, ["calf"], "calf again |  | "),
                ],
                [_gap("9999-12-01", "9999-12-30", 29)],
            )
        ],
        "strava_rows": 3,
        "notes_read": True,
    }


def _store_state(data_dir: Path) -> tuple:
    with _connection() as conn:
        schema = [tuple(r) for r in conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name")]
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        rows = {t: sorted(map(tuple, conn.execute(f"SELECT * FROM {t}")), key=repr) for t in tables}
    return schema, rows, (data_dir / db_module.DB_FILENAME).read_bytes()


def test_the_route_writes_nothing(use_store) -> None:
    """Reading suggestions, with and without ``since`` and when refused, leaves the store's schema,
    rows and file bytes as they were."""
    data_dir = use_store()
    _seed(fixtures.fixture_a, fixtures.fixture_a_episode)
    with TestClient(app) as client:
        before = _store_state(data_dir)
        assert client.get(PATH).status_code == 200
        assert client.get(PATH, params={"since": "2021-12-04"}).status_code == 200
        assert client.get(PATH, params={"since": "2021-9-1"}).status_code == 422
        after = _store_state(data_dir)
    assert before[2] == after[2]
    assert before[:2] == after[:2]
    assert len(before[1]["episodes"]) == 1
    assert len(before[1]["strava_activities"]) == 9
