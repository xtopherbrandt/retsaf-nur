"""The courses table and the goal's course pointer (F042 reference sections 2.1, 2.2 and 5, storage).

A course is a stored snapshot. A run course holds its run's id in ``source_session_id``, never in a
``session_id`` column, so ``db._child_tables()`` does not list ``courses`` and deleting the run leaves
the course. The same GPX bytes (``sha256``) and the same run (``source_session_id``) each have a
partial unique index; ``insert_course`` answers a conflict by re-reading and returning the winner with
``created`` False. ``goals.course_id`` is reconciled onto an old store; ``set_goal_course`` updates
the active row in place and ``write_goal`` carries a course, both re-reading the active row inside
their ``BEGIN IMMEDIATE`` and raising ``GoalChanged`` (writing nothing) when it is not the row the
caller expected. Every store here is a per-test ``tmp_path`` store: nothing touches the real one.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

import pytest
from runcoach_api import db
from runcoach_api.models import Session

_NOW_1 = "2026-11-29T10:00:00+00:00"
_NOW_2 = "2026-11-29T11:00:00+00:00"
_NOW_3 = "2026-11-29T12:00:00+00:00"

_PROFILE = {"distance_m": [0.0, 5.0, 10.0], "elevation_m": [100.0, 100.5, 101.0], "lat": [0.0, 0.0, 0.0],
            "lon": [0.0, 0.00004, 0.00009]}


@pytest.fixture
def conn(tmp_path: Path):
    connection = db.get_connection(tmp_path)
    db.init_schema(connection)
    yield connection
    connection.close()


def _gpx_row(name: str = "Whistler half", sha256: str = "a" * 64, created_at: str = _NOW_1) -> dict:
    return {
        "name": name,
        "source": "gpx",
        "source_session_id": None,
        "sha256": sha256,
        "length_m": 21097.5,
        "climb_m": 317.0,
        "descent_m": 300.0,
        "net_elevation_m": 17.0,
        "hill_ratio": 1.0247,
        "interpolated_fraction": 0.01,
        "clamped_fraction": 0.0,
        "profile": _PROFILE,
        "created_at": created_at,
    }


def _run_row(session_id: str, name: str = "Chicago run", created_at: str = _NOW_1) -> dict:
    row = _gpx_row(name=name, sha256=None, created_at=created_at)
    row.update(source="run", source_session_id=session_id, interpolated_fraction=0.0, hill_ratio=1.0027)
    return row


def _persist_run(conn: sqlite3.Connection, session_id: str) -> None:
    db.persist(
        conn,
        Session(
            session_id=session_id,
            sport="running",
            source_vendor="garmin",
            start_time="2024-10-13T12:30:00+00:00",
            source_device=f"device-{session_id}",
        ),
        [],
        [],
        {},
    )


def _course_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]


def _goal_rows(conn: sqlite3.Connection) -> list[tuple]:
    return [tuple(r) for r in conn.execute("SELECT * FROM goals ORDER BY id")]


def _set_goal(conn: sqlite3.Connection, name: str, now: str, **kwargs) -> dict:
    return db.write_goal(
        conn, name=name, race_date="2027-05-02", distance_m=21097.5, target_time_s=None, now=now, **kwargs
    )


# --- the table ---------------------------------------------------------------------------------


def test_courses_is_not_a_session_child():
    """``courses`` is in the schema, names its run in ``source_session_id`` and has no ``session_id``
    column, so ``_child_tables`` does not list it."""
    schema = db._expected_schema()
    assert "courses" in schema
    columns = schema["courses"]
    print(f"  courses columns {sorted(columns)}")
    assert "session_id" not in columns
    assert "source_session_id" in columns
    assert set(columns) == {
        "id", "name", "source", "source_session_id", "sha256", "length_m", "climb_m", "descent_m",
        "net_elevation_m", "hill_ratio", "interpolated_fraction", "clamped_fraction", "profile", "created_at",
    }
    assert columns["id"].upper().startswith("TEXT")
    assert "courses" not in db._child_tables()


def test_deleting_the_run_leaves_the_course(conn):
    """A run course and a goal pointing at it are unchanged after the run is deleted."""
    _persist_run(conn, "run-chicago")
    course, created = db.insert_course(conn, _run_row("run-chicago"))
    assert created is True
    goal = _set_goal(conn, "Chicago", _NOW_1, course_id=course["id"])
    before_goals = _goal_rows(conn)
    assert db.delete_session(conn, "run-chicago") is True
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    assert db.read_course(conn, course["id"]) == course
    assert db.read_course_by_source(conn, source_session_id="run-chicago") == course
    assert _goal_rows(conn) == before_goals
    assert db.read_active_goal(conn)["course_id"] == course["id"] == goal["course_id"]


def test_inserted_course_reads_back_with_every_field(conn):
    course, created = db.insert_course(conn, _gpx_row())
    assert created is True
    assert isinstance(course["id"], str) and course["id"]
    expected = _gpx_row()
    for key, value in expected.items():
        assert course[key] == value, key
    assert db.read_course(conn, course["id"]) == course
    assert db.read_course(conn, "no-such-course") is None
    stored = conn.execute("SELECT typeof(profile), typeof(id) FROM courses").fetchone()
    assert tuple(stored) == ("text", "text")


def test_same_sha_returns_the_first_course(conn):
    """The same bytes twice: one row, the first name kept, ``created`` False on the second."""
    first, created_first = db.insert_course(conn, _gpx_row(name="first name"))
    second, created_second = db.insert_course(conn, _gpx_row(name="second name", created_at=_NOW_2))
    print(f"  first {first['id']} {first['name']!r} second {second['id']} {second['name']!r}")
    assert (created_first, created_second) == (True, False)
    assert second == first
    assert second["name"] == "first name" and second["created_at"] == _NOW_1
    assert _course_count(conn) == 1
    assert conn.in_transaction is False
    other, created_other = db.insert_course(conn, _gpx_row(name="other bytes", sha256="b" * 64))
    assert created_other is True and other["id"] != first["id"]
    assert _course_count(conn) == 2


def test_same_run_returns_the_first_course(conn):
    """The same run twice: one row, the first name kept; another run is another course."""
    first, created_first = db.insert_course(conn, _run_row("run-1", name="first name"))
    second, created_second = db.insert_course(conn, _run_row("run-1", name="second name", created_at=_NOW_2))
    assert (created_first, created_second) == (True, False)
    assert second == first and second["name"] == "first name"
    assert _course_count(conn) == 1
    other, created_other = db.insert_course(conn, _run_row("run-2"))
    assert created_other is True and other["id"] != first["id"]
    assert _course_count(conn) == 2
    assert db.read_course_by_source(conn, source_session_id="run-1") == first
    assert db.read_course_by_source(conn, source_session_id="run-3") is None


def test_two_run_courses_and_two_gpx_courses_coexist_with_null_keys(conn):
    """The unique indexes are partial: many GPX courses have a null ``source_session_id`` and many run
    courses a null ``sha256``."""
    db.insert_course(conn, _gpx_row(sha256="c" * 64))
    db.insert_course(conn, _gpx_row(sha256="d" * 64))
    db.insert_course(conn, _run_row("run-a"))
    db.insert_course(conn, _run_row("run-b"))
    assert _course_count(conn) == 4
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO courses (id, sha256) VALUES ('raw', ?)", ("c" * 64,))
    conn.rollback()


def test_concurrent_duplicate_rereads_the_winner(tmp_path):
    """Two connections on one store: the winner's insert is held open when the loser calls
    ``insert_course`` with the same bytes. The loser waits on the write lock, its insert then hits the
    unique index, and it returns the winner's row with ``created`` False."""
    winner_conn = db.get_connection(tmp_path)
    db.init_schema(winner_conn)
    try:
        winner_conn.execute("BEGIN IMMEDIATE")
        winner_conn.execute(
            "INSERT INTO courses (id, name, source, sha256, created_at) VALUES ('winner-id', 'winner', 'gpx', ?, ?)",
            ("e" * 64, _NOW_1),
        )
        result: dict = {}

        def lose() -> None:
            # The loser's connection is opened in its own thread: sqlite3 refuses a connection used
            # from a thread other than the one that made it.
            loser_conn = db.get_connection(tmp_path, timeout=30.0)
            try:
                result["value"] = db.insert_course(loser_conn, _gpx_row(name="loser", sha256="e" * 64))
                result["in_transaction"] = loser_conn.in_transaction
            except BaseException as exc:  # surfaced in the main thread
                result["error"] = exc
            finally:
                loser_conn.close()

        thread = threading.Thread(target=lose)
        thread.start()
        time.sleep(0.5)
        assert thread.is_alive(), "the loser did not wait on the winner's write lock"
        winner_conn.commit()
        thread.join(30.0)
        assert "error" not in result, result.get("error")
        course, created = result["value"]
        print(f"  loser got {course['id']} {course['name']!r} created={created}")
        assert created is False
        assert course["id"] == "winner-id" and course["name"] == "winner"
        assert result["in_transaction"] is False
        assert winner_conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0] == 1
    finally:
        winner_conn.close()


def test_list_courses_is_newest_first(conn):
    a, _ = db.insert_course(conn, _gpx_row(name="a", sha256="1" * 64, created_at=_NOW_1))
    c, _ = db.insert_course(conn, _gpx_row(name="c", sha256="3" * 64, created_at=_NOW_3))
    b, _ = db.insert_course(conn, _run_row("run-b", name="b", created_at=_NOW_2))
    assert [course["name"] for course in db.list_courses(conn)] == ["c", "b", "a"]
    assert db.list_courses(conn)[0] == c


# --- goals.course_id ---------------------------------------------------------------------------


def test_old_store_gains_goals_course_id(tmp_path):
    """A store whose goals table predates ``course_id`` gains the nullable column at ``init_schema``;
    its rows keep every value and read ``course_id`` null."""
    raw = sqlite3.connect(tmp_path / db.DB_FILENAME)
    raw.execute(
        "CREATE TABLE goals (id INTEGER PRIMARY KEY, name TEXT, race_date TEXT, distance_m REAL,"
        " target_time_s REAL, created_at TEXT, superseded_at TEXT)"
    )
    raw.execute(
        "INSERT INTO goals (name, race_date, distance_m, target_time_s, created_at, superseded_at)"
        " VALUES ('old goal', '2027-05-02', 42195.0, 10800.0, ?, NULL)",
        (_NOW_1,),
    )
    raw.commit()
    raw.close()
    connection = db.get_connection(tmp_path)
    try:
        assert "course_id" not in {r["name"] for r in connection.execute("PRAGMA table_info(goals)")}
        db.init_schema(connection)
        columns = {r["name"]: r["type"] for r in connection.execute("PRAGMA table_info(goals)")}
        print(f"  goals columns {columns}")
        assert columns["course_id"].upper().startswith("TEXT")
        active = db.read_active_goal(connection)
        assert active["name"] == "old goal" and active["target_time_s"] == 10800.0
        assert active["course_id"] is None
        assert "courses" in {
            r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    finally:
        connection.close()


def test_set_goal_course_updates_the_active_row_in_place(conn):
    """Attach and detach change ``course_id`` on the active row: same id, same row count, every other
    column unchanged."""
    goal = _set_goal(conn, "Spring half", _NOW_1)
    assert goal["course_id"] is None
    course, _ = db.insert_course(conn, _gpx_row())
    attached = db.set_goal_course(conn, goal["id"], course["id"])
    assert attached["id"] == goal["id"] and attached["course_id"] == course["id"]
    assert {k: v for k, v in attached.items() if k != "course_id"} == {
        k: v for k, v in goal.items() if k != "course_id"
    }
    assert len(_goal_rows(conn)) == 1
    assert db.read_active_goal(conn) == attached
    assert conn.in_transaction is False
    detached = db.set_goal_course(conn, goal["id"], None)
    assert detached == goal
    assert db.read_active_goal(conn) == goal
    assert len(_goal_rows(conn)) == 1


def test_set_goal_course_raises_goal_changed_when_the_active_row_moved(conn):
    first = _set_goal(conn, "first", _NOW_1)
    _set_goal(conn, "second", _NOW_2)
    course, _ = db.insert_course(conn, _gpx_row())
    before = _goal_rows(conn)
    with pytest.raises(db.GoalChanged):
        db.set_goal_course(conn, first["id"], course["id"])
    assert _goal_rows(conn) == before
    assert conn.in_transaction is False
    with pytest.raises(db.GoalChanged):
        db.set_goal_course(conn, None, course["id"])
    assert _goal_rows(conn) == before


def test_set_goal_course_with_no_active_goal_raises_goal_changed(conn):
    course, _ = db.insert_course(conn, _gpx_row())
    with pytest.raises(db.GoalChanged):
        db.set_goal_course(conn, 1, course["id"])
    assert _goal_rows(conn) == []


def test_write_goal_raises_goal_changed_when_the_active_row_moved(conn):
    """The caller read ``first`` as active; another write made ``second`` active meanwhile: the write
    expecting ``first`` raises and stores nothing. ``None`` expects no active row, so a first goal raced
    by another write raises too; the matching id writes."""
    first = _set_goal(conn, "first", _NOW_1)
    second = _set_goal(conn, "second", _NOW_2)
    before = _goal_rows(conn)
    with pytest.raises(db.GoalChanged):
        _set_goal(conn, "third", _NOW_3, expected_active_id=first["id"])
    assert _goal_rows(conn) == before
    assert conn.in_transaction is False
    with pytest.raises(db.GoalChanged):
        _set_goal(conn, "third", _NOW_3, expected_active_id=None)
    assert _goal_rows(conn) == before
    third = _set_goal(conn, "third", _NOW_3, expected_active_id=second["id"])
    assert db.read_active_goal(conn) == third
    assert len(_goal_rows(conn)) == 3


def test_write_goal_expecting_no_active_row(tmp_path):
    connection = db.get_connection(tmp_path)
    db.init_schema(connection)
    try:
        goal = _set_goal(connection, "first", _NOW_1, expected_active_id=None)
        assert db.read_active_goal(connection) == goal
    finally:
        connection.close()


def test_write_goal_unchecked_by_default(conn):
    """Old callers pass no expectation: the write supersedes whatever is active."""
    assert db.UNCHECKED is not None
    _set_goal(conn, "first", _NOW_1)
    second = _set_goal(conn, "second", _NOW_2)
    assert db.read_active_goal(conn) == second


def test_write_goal_carries_course_id(conn):
    """The new row stores the course given; without one it is null."""
    course, _ = db.insert_course(conn, _gpx_row())
    first = _set_goal(conn, "first", _NOW_1, course_id=course["id"])
    assert first["course_id"] == course["id"]
    assert conn.execute("SELECT course_id FROM goals WHERE id = ?", (first["id"],)).fetchone()[0] == course["id"]
    second = _set_goal(conn, "second", _NOW_2, expected_active_id=first["id"])
    assert second["course_id"] is None
    assert db.read_active_goal(conn)["course_id"] is None
