"""The ``daily_resting_hr`` table and its store functions (``db.persist_resting_hr``, ``db.list_resting_hr``).

One row per (local day, watch serial), written from the readings the rule module
(``ingestion.daily_resting_hr``) gives for one file. The row is the F036 reference's section 3
and the write rule the ``write`` row of its section 2: a reading replaces the stored row only
when it ranks strictly higher, and one file is one transaction.

How the tests are built:

- **A temporary store.** Every connection is opened on the per-test data directory the autouse
  ``isolated_data_dir`` fixture makes under ``tmp_path``, handed to ``db.get_connection`` by
  path; ``_open`` asserts the file SQLite opened is the one in that directory.
- **Made-up values.** No serial, heart-rate figure, date-time or offset here is read from a
  fixture or from the athlete's data: the serials and watch names are invented, the figures sit
  in the 70s and 80s, the days are in 2031 and 2032. The readings are built as ``DayReading``
  values, the shape ``day_readings`` returns; the rule that produces them from a file has its
  own tests (``test_daily_resting_hr_rule.py``).
- **The expected rows are written out.** ``test_a_first_reading_is_stored`` and
  ``test_init_schema_creates_the_table_with_its_key_and_columns`` state the stored text and the
  create statement as literals typed from the reference's section 3; ``as_row`` (a reading as
  the dict ``list_resting_hr`` gives for it) is used only by tests that follow those.
- **Faults and order are driven through SQLite.** A fault in a write is a ``TEMP`` trigger that
  aborts the write of one day, and the order of the writes is read from a ``TEMP`` trigger's log,
  so neither depends on how the store function is split into helpers. The lock a write takes is
  shown with a second connection that holds the write lock.
- **A fault that is not SQLite's** is a stored date-time text that cannot be read back, an
  interrupt raised from the rank comparison, or an exception a hook raises.
- **What a hook writes** goes to ``hook_notes``, a table the test makes in the temporary store,
  so the write can be looked for from the writing connection and from a second one.
- **The rank steps** (``RANK_STEPS``) are typed from the reference's rank row, each with a lower
  and a higher value; nothing in the table is read from the rule module.
- **The stored row read back as a reading** is ``db._stored_resting_hr``, the read the write
  rule compares with.
"""

from __future__ import annotations

import dataclasses
import itertools
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from runcoach_api import db
from runcoach_api.ingestion.daily_resting_hr import DayReading, outranks, rank_key

TABLE = "daily_resting_hr"

#: The create statement of the reference's section 3, as SQLite keeps it (the words
#: ``IF NOT EXISTS`` are not kept), on one line.
CREATE_STATEMENT = (
    "CREATE TABLE daily_resting_hr (day TEXT, watch_serial INTEGER, watch TEXT, state TEXT, "
    "garmin_day_bpm INTEGER, garmin_7day_avg_bpm INTEGER NULL, "
    "reading_time TEXT, utc_offset_s INTEGER, file_time_created TEXT NULL, "
    "PRIMARY KEY (day, watch_serial))"
)

#: The nine columns of the reference's section 3, in its order.
COLUMNS = [
    "day",
    "watch_serial",
    "watch",
    "state",
    "garmin_day_bpm",
    "garmin_7day_avg_bpm",
    "reading_time",
    "utc_offset_s",
    "file_time_created",
]

# Two invented watches. The larger serial is past the signed 32-bit range and, read as text,
# sorts before the smaller one: an order that compared serials as text would show.
SERIAL = 2_750_018_364
SMALLER_SERIAL = 611_402_977
WATCH = "watch_one"
OTHER_WATCH = "watch_two"
OFFSET = 12_600
SETTLED = "settled"
NOT_FINAL = "not_final"

STORED = "stored"
UPDATED = "updated"
UNCHANGED = "unchanged"


def at(day: int, hour: int = 0, minute: int = 0, second: int = 0, microsecond: int = 0) -> datetime:
    """A moment of May 2031, labelled UTC as the decoder labels a file's stamps."""
    return datetime(2031, 5, day, hour, minute, second, microsecond, tzinfo=UTC)


READ_AT = at(4, 19, 42, 17)
CREATED_AT = at(4, 21, 5, 44)


def a_reading(**changes) -> DayReading:
    """A whole made-up ``DayReading``, with ``changes`` over its columns."""
    base = DayReading(
        day=date(2031, 5, 4),
        watch_serial=SERIAL,
        watch=WATCH,
        state=NOT_FINAL,
        garmin_day_bpm=73,
        garmin_7day_avg_bpm=84,
        reading_time=READ_AT,
        utc_offset_s=OFFSET,
        file_time_created=CREATED_AT,
    )
    return dataclasses.replace(base, **changes)


def on(day: date, **changes) -> DayReading:
    return a_reading(day=day, **changes)


def as_row(reading: DayReading) -> dict:
    """``reading`` as the dict ``list_resting_hr`` gives for its row (see the header)."""
    created = reading.file_time_created
    return {
        "day": reading.day.isoformat(),
        "watch_serial": reading.watch_serial,
        "watch": reading.watch,
        "state": reading.state,
        "garmin_day_bpm": reading.garmin_day_bpm,
        "garmin_7day_avg_bpm": reading.garmin_7day_avg_bpm,
        "reading_time": reading.reading_time.isoformat(),
        "utc_offset_s": reading.utc_offset_s,
        "file_time_created": None if created is None else created.isoformat(),
    }


def _open(data_dir: Path, timeout: float = 5.0) -> sqlite3.Connection:
    """A connection to the store under ``data_dir``, which must be the file SQLite opened."""
    connection = db.get_connection(data_dir, timeout=timeout)
    opened = Path(connection.execute("PRAGMA database_list").fetchone()["file"])
    assert opened.resolve() == (data_dir / db.DB_FILENAME).resolve()
    return connection


@pytest.fixture
def conn(isolated_data_dir: Path, tmp_path: Path) -> Iterator[sqlite3.Connection]:
    assert tmp_path in isolated_data_dir.parents
    connection = _open(isolated_data_dir)
    db.init_schema(connection)
    try:
        yield connection
    finally:
        connection.close()


def _statements(connection: sqlite3.Connection) -> list[str]:
    """Every statement ``connection`` runs from now on, as SQLite reports it."""
    seen: list[str] = []
    connection.set_trace_callback(seen.append)
    return seen


def _fail_writes_of(connection: sqlite3.Connection, day: date) -> None:
    """Make every write of a ``day`` row fail on ``connection``, as a fault in the store would."""
    for event in ("INSERT", "UPDATE"):
        connection.execute(
            f"CREATE TEMP TRIGGER fail_{event.lower()} BEFORE {event} ON {TABLE} "
            f"WHEN NEW.day = '{day.isoformat()}' "
            "BEGIN SELECT RAISE(ABORT, 'made to fail'); END"
        )


def _log_writes(connection: sqlite3.Connection) -> None:
    """Log the day of every row ``connection`` writes, in the order it writes them."""
    connection.execute("CREATE TEMP TABLE write_log (n INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT)")
    for event in ("INSERT", "UPDATE"):
        connection.execute(
            f"CREATE TEMP TRIGGER log_{event.lower()} AFTER {event} ON {TABLE} "
            "BEGIN INSERT INTO write_log (day) VALUES (NEW.day); END"
        )


def _written_days(connection: sqlite3.Connection) -> list[str]:
    return [row["day"] for row in connection.execute("SELECT day FROM write_log ORDER BY n")]


# --- the table ------------------------------------------------------------------------------


def _table_info(connection: sqlite3.Connection) -> dict[str, tuple[str, int, int]]:
    return {
        row["name"]: (row["type"], row["notnull"], row["pk"])
        for row in connection.execute(f"PRAGMA table_info({TABLE})")
    }


#: column -> (declared type, NOT NULL, position in the primary key), from the create statement.
TABLE_INFO = {
    "day": ("TEXT", 0, 1),
    "watch_serial": ("INTEGER", 0, 2),
    "watch": ("TEXT", 0, 0),
    "state": ("TEXT", 0, 0),
    "garmin_day_bpm": ("INTEGER", 0, 0),
    "garmin_7day_avg_bpm": ("INTEGER", 0, 0),
    "reading_time": ("TEXT", 0, 0),
    "utc_offset_s": ("INTEGER", 0, 0),
    "file_time_created": ("TEXT", 0, 0),
}


def test_init_schema_creates_the_table_with_its_key_and_columns(conn):
    statement = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,)
    ).fetchone()["sql"]
    indexes = [(row["origin"], row["unique"]) for row in conn.execute(f"PRAGMA index_list({TABLE})")]

    assert " ".join(statement.split()) == CREATE_STATEMENT
    assert _table_info(conn) == TABLE_INFO
    assert list(_table_info(conn)) == COLUMNS
    # No index beyond the key's own.
    assert indexes == [("pk", 1)]
    # The columns are the rule module's reading, name for name and in its order.
    assert [field.name for field in dataclasses.fields(DayReading)] == COLUMNS
    # The rows name no session, so deleting a session never looks at the table.
    assert TABLE not in db._child_tables()
    assert db.list_resting_hr(conn) == []


def _ddl_without_the_table() -> str:
    """``_SCHEMA_DDL`` with the table's statement cut out: a store as it was made before it."""
    ddl, removed = re.subn(rf"CREATE TABLE IF NOT EXISTS {TABLE} \(.*?\);\n", "", db._SCHEMA_DDL, flags=re.DOTALL)
    assert removed == 1
    return ddl


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_a_store_made_before_the_table_gains_it_at_startup(isolated_data_dir):
    reading = a_reading()
    connection = _open(isolated_data_dir)
    try:
        connection.executescript(_ddl_without_the_table())
        before = _table_names(connection)
        assert TABLE not in before and "episodes" in before

        db.init_schema(connection)

        assert _table_names(connection) == before | {TABLE}
        assert _table_info(connection) == TABLE_INFO
        assert db.persist_resting_hr(connection, [reading]) == [(reading, STORED)]

        # A later startup of a store that holds the table leaves its rows as they are.
        db.init_schema(connection)
        assert db.list_resting_hr(connection) == [as_row(reading)]
    finally:
        connection.close()


# --- one reading ----------------------------------------------------------------------------


def test_a_first_reading_is_stored(conn, isolated_data_dir):
    reading = a_reading()

    changes = db.persist_resting_hr(conn, [reading])

    assert changes == [(reading, STORED)]
    assert conn.in_transaction is False
    # The stored row, typed from the reference's section 3: the day as YYYY-MM-DD, the two
    # date-times as the ISO text of a UTC value, every figure as written.
    expected = {
        "day": "2031-05-04",
        "watch_serial": 2_750_018_364,
        "watch": "watch_one",
        "state": "not_final",
        "garmin_day_bpm": 73,
        "garmin_7day_avg_bpm": 84,
        "reading_time": "2031-05-04T19:42:17+00:00",
        "utc_offset_s": 12_600,
        "file_time_created": "2031-05-04T21:05:44+00:00",
    }
    listed = db.list_resting_hr(conn)
    assert listed == [expected]
    assert list(listed[0]) == COLUMNS
    assert as_row(reading) == expected
    # Committed: another connection reads the same row.
    other = _open(isolated_data_dir)
    try:
        assert db.list_resting_hr(other) == [expected]
    finally:
        other.close()


#: The seven steps of the reference's rank row, in order, then an absent value against a present
#: one and a fraction of a second: (id, the column the step reads, a lower value, a higher one).
RANK_STEPS = [
    ("settled_over_not_final", "state", NOT_FINAL, SETTLED),
    ("the_later_reading_time", "reading_time", READ_AT, READ_AT + timedelta(seconds=1)),
    ("the_later_creation_time", "file_time_created", CREATED_AT, CREATED_AT + timedelta(seconds=1)),
    ("the_larger_day_figure", "garmin_day_bpm", 73, 74),
    ("the_larger_7day_figure", "garmin_7day_avg_bpm", 84, 85),
    ("the_larger_offset", "utc_offset_s", OFFSET, OFFSET + 1),
    ("the_later_watch_name", "watch", WATCH, OTHER_WATCH),
    ("a_reading_time_a_fraction_of_a_second_later", "reading_time", READ_AT, READ_AT + timedelta(microseconds=1)),
    ("a_creation_time_over_none", "file_time_created", None, CREATED_AT),
    ("a_creation_time_equal_to_the_reading_time_over_none", "file_time_created", None, READ_AT),
    ("a_creation_time_before_the_reading_time_over_none", "file_time_created", None, READ_AT - timedelta(hours=1)),
    ("a_7day_figure_over_none", "garmin_7day_avg_bpm", None, 84),
    ("a_7day_figure_of_zero_over_none", "garmin_7day_avg_bpm", None, 0),
    ("a_7day_figure_below_zero_over_none", "garmin_7day_avg_bpm", None, -3),
    ("a_7day_figure_of_zero_over_one_below_zero", "garmin_7day_avg_bpm", -3, 0),
]
STEP_IDS = [step for step, *_ in RANK_STEPS]


@pytest.mark.parametrize(("step", "column", "low", "high"), RANK_STEPS, ids=STEP_IDS)
def test_a_higher_ranked_reading_updates_the_row(conn, step, column, low, high):
    lower, higher = a_reading(**{column: low}), a_reading(**{column: high})
    assert db.persist_resting_hr(conn, [lower]) == [(lower, STORED)]

    changes = db.persist_resting_hr(conn, [higher])

    assert changes == [(higher, UPDATED)]
    assert db.list_resting_hr(conn) == [as_row(higher)]
    assert conn.in_transaction is False


def test_a_higher_ranked_reading_replaces_every_column_but_the_key(conn):
    stored = a_reading()
    higher = DayReading(
        day=stored.day,
        watch_serial=stored.watch_serial,
        watch=OTHER_WATCH,
        state=SETTLED,
        garmin_day_bpm=71,
        garmin_7day_avg_bpm=None,
        reading_time=at(5, 3, 30, 0),
        utc_offset_s=-9_000,
        file_time_created=None,
    )
    db.persist_resting_hr(conn, [stored])

    assert db.persist_resting_hr(conn, [higher]) == [(higher, UPDATED)]

    assert db.list_resting_hr(conn) == [as_row(higher)]


@pytest.mark.parametrize(
    "reading",
    [
        a_reading(),
        a_reading(state=SETTLED, garmin_7day_avg_bpm=None, file_time_created=None),
        a_reading(garmin_7day_avg_bpm=0, reading_time=at(4, 19, 42, 17, 250_000)),
    ],
    ids=["every_column", "no_7day_figure_and_no_creation_time", "a_zero_7day_figure_and_a_fraction_of_a_second"],
)
def test_an_equal_reading_changes_nothing(conn, reading):
    db.persist_resting_hr(conn, [reading])
    before = db.list_resting_hr(conn)
    written = conn.total_changes

    # The same file again: a reading equal column for column, built anew.
    again = dataclasses.replace(reading)
    changes = db.persist_resting_hr(conn, [again])

    assert changes == [(again, UNCHANGED)]
    assert conn.total_changes == written
    assert db.list_resting_hr(conn) == before == [as_row(reading)]
    assert conn.in_transaction is False


@pytest.mark.parametrize(("step", "column", "low", "high"), RANK_STEPS, ids=STEP_IDS)
def test_a_lower_ranked_reading_changes_nothing(conn, step, column, low, high):
    lower, higher = a_reading(**{column: low}), a_reading(**{column: high})
    db.persist_resting_hr(conn, [higher])
    written = conn.total_changes

    changes = db.persist_resting_hr(conn, [lower])

    # The reply shows the reading that was given; the row keeps the one that stands.
    assert changes == [(lower, UNCHANGED)]
    assert conn.total_changes == written
    assert db.list_resting_hr(conn) == [as_row(higher)]


# --- one file -------------------------------------------------------------------------------

DAY_3, DAY_6, DAY_9 = date(2031, 5, 3), date(2031, 5, 6), date(2031, 5, 9)


def test_the_changes_come_back_in_day_order(conn):
    # Day 3 holds a higher-ranked reading and day 6 a lower-ranked one; day 9 holds none.
    db.persist_resting_hr(conn, [on(DAY_3, state=SETTLED), on(DAY_6)])
    newest, oldest, middle = on(DAY_9), on(DAY_3), on(DAY_6, state=SETTLED)

    changes = db.persist_resting_hr(conn, [newest, oldest, middle])

    assert changes == [(oldest, UNCHANGED), (middle, UPDATED), (newest, STORED)]
    assert db.list_resting_hr(conn) == [
        as_row(on(DAY_3, state=SETTLED)),
        as_row(middle),
        as_row(newest),
    ]


def test_the_readings_are_written_in_day_order(conn):
    db.persist_resting_hr(conn, [on(DAY_6)])
    _log_writes(conn)

    db.persist_resting_hr(conn, [on(DAY_9), on(DAY_6, state=SETTLED), on(DAY_3)])

    assert _written_days(conn) == ["2031-05-03", "2031-05-06", "2031-05-09"]


def test_days_are_ordered_as_dates_across_a_month_and_a_year(conn):
    days = [date(2032, 1, 1), date(2031, 10, 1), date(2031, 12, 31), date(2031, 9, 30)]
    _log_writes(conn)

    changes = db.persist_resting_hr(conn, [on(day) for day in days])

    in_order = ["2031-09-30", "2031-10-01", "2031-12-31", "2032-01-01"]
    assert [reading.day.isoformat() for reading, _ in changes] == in_order
    assert _written_days(conn) == in_order
    assert [row["day"] for row in db.list_resting_hr(conn)] == in_order


def test_one_file_is_one_transaction(conn, isolated_data_dir):
    first, second = on(DAY_3), on(DAY_6)
    _fail_writes_of(conn, DAY_6)

    with pytest.raises(sqlite3.Error, match="made to fail"):
        db.persist_resting_hr(conn, [first, second])

    # The first day's row went with the second's fault, and nothing is left open.
    assert conn.in_transaction is False
    assert db.list_resting_hr(conn) == []
    other = _open(isolated_data_dir)
    try:
        assert db.list_resting_hr(other) == []
        # The store is as usable as before: the same file goes in whole through another connection.
        assert db.persist_resting_hr(other, [first, second]) == [(first, STORED), (second, STORED)]
        assert db.list_resting_hr(other) == [as_row(first), as_row(second)]
    finally:
        other.close()


def test_a_fault_puts_a_replaced_row_back(conn):
    stood_3, stood_6 = on(DAY_3), on(DAY_6)
    db.persist_resting_hr(conn, [stood_3, stood_6])
    _fail_writes_of(conn, DAY_6)

    with pytest.raises(sqlite3.Error, match="made to fail"):
        db.persist_resting_hr(conn, [on(DAY_6, state=SETTLED), on(DAY_3, state=SETTLED)])

    assert conn.in_transaction is False
    assert db.list_resting_hr(conn) == [as_row(stood_3), as_row(stood_6)]


def test_a_fault_that_is_not_sqlites_rolls_the_file_back(conn, isolated_data_dir):
    """A stored row whose date-time text cannot be read makes the read-back raise ``ValueError``
    on the file's second day: the first day's row goes with it."""
    stood = on(DAY_6)
    db.persist_resting_hr(conn, [stood])
    conn.execute(f"UPDATE {TABLE} SET reading_time = 'not a time' WHERE day = ?", (DAY_6.isoformat(),))
    conn.commit()

    with pytest.raises(ValueError, match="not a time") as raised:
        db.persist_resting_hr(conn, [on(DAY_3), on(DAY_6, state=SETTLED)])

    assert not isinstance(raised.value, sqlite3.Error)
    assert conn.in_transaction is False
    assert [row["day"] for row in db.list_resting_hr(conn)] == ["2031-05-06"]
    other = _open(isolated_data_dir)
    try:
        assert [row["day"] for row in db.list_resting_hr(other)] == ["2031-05-06"]
    finally:
        other.close()


def test_an_interrupt_rolls_the_file_back(conn, isolated_data_dir, monkeypatch):
    """An interrupt is no ``Exception``: raised while the file's second day is compared, it
    still takes the first day's row with it."""
    stood = on(DAY_6)
    db.persist_resting_hr(conn, [stood])

    def interrupted(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(db, "_outranks", interrupted)

    with pytest.raises(KeyboardInterrupt):
        db.persist_resting_hr(conn, [on(DAY_3), on(DAY_6, state=SETTLED)])

    assert conn.in_transaction is False
    assert db.list_resting_hr(conn) == [as_row(stood)]
    other = _open(isolated_data_dir)
    try:
        assert db.list_resting_hr(other) == [as_row(stood)]
    finally:
        other.close()


def test_an_empty_list_writes_nothing_and_opens_no_transaction(conn, isolated_data_dir):
    db.persist_resting_hr(conn, [a_reading()])
    before = db.list_resting_hr(conn)
    waiting = _open(isolated_data_dir, timeout=0.05)
    try:
        # Another upload holds the write lock: a transaction opened here would be refused.
        conn.execute("BEGIN IMMEDIATE")
        statements = _statements(waiting)

        assert db.persist_resting_hr(waiting, []) == []
        assert db.persist_resting_hr(waiting, ()) == []

        assert statements == []
        assert waiting.in_transaction is False
    finally:
        conn.rollback()
        waiting.close()
    assert db.list_resting_hr(conn) == before


def test_a_write_takes_the_write_lock_before_it_reads_the_stored_row(conn, isolated_data_dir):
    """A file whose every reading would be ``unchanged`` still waits for the write lock.

    The stored row is read and compared inside the lock, so another upload of the same day
    cannot write between the comparison and the write. With a lock taken only at the first
    write, this file (which writes nothing) would be answered while the other upload is open.
    """
    reading = a_reading()
    db.persist_resting_hr(conn, [reading])
    waiting = _open(isolated_data_dir, timeout=0.05)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                db.persist_resting_hr(waiting, [reading])
            assert waiting.in_transaction is False
            # A read is not a write: the list is served while the lock is held.
            assert db.list_resting_hr(waiting) == [as_row(reading)]
        finally:
            conn.rollback()

        assert db.persist_resting_hr(waiting, [reading]) == [(reading, UNCHANGED)]
    finally:
        waiting.close()


def test_the_first_statement_of_a_write_is_begin_immediate(conn):
    statements = _statements(conn)

    db.persist_resting_hr(conn, [on(DAY_3), on(DAY_6)])

    assert statements[0] == "BEGIN IMMEDIATE"
    assert statements[-1] == "COMMIT"
    # One transaction for the file: no other statement opens or closes one.
    assert [text for text in statements if re.match(r"(?i)\s*(BEGIN|COMMIT|ROLLBACK|END|SAVEPOINT)", text)] == [
        "BEGIN IMMEDIATE",
        "COMMIT",
    ]


#: The read of one day's stored row, as SQLite reports it with its values filled in.
ROW_READ = (
    "SELECT day, watch_serial, watch, state, garmin_day_bpm, garmin_7day_avg_bpm, reading_time, "
    "utc_offset_s, file_time_created FROM daily_resting_hr WHERE day = '{day}' AND watch_serial = 2750018364"
)


@pytest.mark.parametrize(
    "hook",
    [{}, {"after_write": None}, {"after_write": lambda connection, changes: None}],
    ids=["no_hook", "a_hook_of_none", "a_hook_that_runs_nothing"],
)
def test_the_statements_of_a_write_are_its_readings_and_no_other(conn, hook):
    """A file with an unchanged, an updated and a stored day runs these statements, typed out
    from a trace of the function as it was before it took a hook; a hook adds none of its own."""
    db.persist_resting_hr(conn, [on(DAY_3, state=SETTLED), on(DAY_6)])
    statements = _statements(conn)

    changes = db.persist_resting_hr(conn, [on(DAY_9), on(DAY_3), on(DAY_6, state=SETTLED)], **hook)

    assert [change for _, change in changes] == [UNCHANGED, UPDATED, STORED]
    assert [" ".join(text.split()) for text in statements] == [
        "BEGIN IMMEDIATE",
        ROW_READ.format(day="2031-05-03"),
        ROW_READ.format(day="2031-05-06"),
        (
            "UPDATE daily_resting_hr SET watch = 'watch_one', state = 'settled', garmin_day_bpm = 73, "
            "garmin_7day_avg_bpm = 84, reading_time = '2031-05-04T19:42:17+00:00', utc_offset_s = 12600, "
            "file_time_created = '2031-05-04T21:05:44+00:00' "
            "WHERE day = '2031-05-06' AND watch_serial = 2750018364"
        ),
        ROW_READ.format(day="2031-05-09"),
        (
            "INSERT INTO daily_resting_hr (day, watch_serial, watch, state, garmin_day_bpm, "
            "garmin_7day_avg_bpm, reading_time, utc_offset_s, file_time_created) VALUES ('2031-05-09', "
            "2750018364, 'watch_one', 'not_final', 73, 84, '2031-05-04T19:42:17+00:00', 12600, "
            "'2031-05-04T21:05:44+00:00')"
        ),
        "COMMIT",
    ]


def test_two_readings_of_one_day_in_one_list_leave_the_higher(conn):
    """``day_readings`` gives one reading per day; a list with two is still judged one by one."""
    lower, higher = a_reading(), a_reading(state=SETTLED)

    assert db.persist_resting_hr(conn, [lower, higher]) == [(lower, STORED), (higher, UPDATED)]
    assert db.list_resting_hr(conn) == [as_row(higher)]

    conn.execute(f"DELETE FROM {TABLE}")
    conn.commit()
    assert db.persist_resting_hr(conn, [higher, lower]) == [(higher, STORED), (lower, UNCHANGED)]
    assert db.list_resting_hr(conn) == [as_row(higher)]


def test_two_readings_of_one_day_over_a_stored_row_leave_the_highest(conn):
    """Each reading is compared with the row as the one before it left it, not as it stood
    before the file: the second of two that both outrank the stored row changes nothing."""
    stood = a_reading()
    middle, highest = a_reading(state=SETTLED, garmin_day_bpm=74), a_reading(state=SETTLED, garmin_day_bpm=75)
    db.persist_resting_hr(conn, [stood])

    assert db.persist_resting_hr(conn, [highest, middle]) == [(highest, UPDATED), (middle, UNCHANGED)]
    assert db.list_resting_hr(conn) == [as_row(highest)]
    assert [row["garmin_day_bpm"] for row in db.list_resting_hr(conn)] == [75]

    conn.execute(f"DELETE FROM {TABLE}")
    conn.commit()
    db.persist_resting_hr(conn, [stood])
    assert db.persist_resting_hr(conn, [middle, highest]) == [(middle, UPDATED), (highest, UPDATED)]
    assert db.list_resting_hr(conn) == [as_row(highest)]


def test_any_order_of_the_same_files_leaves_the_same_table(conn):
    day_4, day_5 = date(2031, 5, 4), date(2031, 5, 5)
    closing_4 = on(day_4, state=SETTLED, garmin_day_bpm=71, reading_time=at(4, 20, 30))
    later_closing_4 = on(day_4, state=SETTLED, garmin_day_bpm=72, reading_time=at(5, 3, 30), utc_offset_s=-9_000)
    closing_5 = on(day_5, state=SETTLED, garmin_day_bpm=75, reading_time=at(5, 20, 30))
    other_watch_4 = on(day_4, watch_serial=SMALLER_SERIAL, watch=OTHER_WATCH, garmin_day_bpm=77)
    files = [
        [on(day_4)],
        [closing_4, on(day_5, garmin_day_bpm=76)],
        [later_closing_4],
        [closing_5],
        [other_watch_4],
        [on(day_4)],
    ]
    expected = [as_row(other_watch_4), as_row(later_closing_4), as_row(closing_5)]

    orders = list(itertools.permutations(range(len(files))))
    assert len(orders) == 720
    # Some five thousand commits on a temporary store: none of them needs to wait for the disk.
    conn.execute("PRAGMA synchronous = OFF")
    for order in orders:
        conn.execute(f"DELETE FROM {TABLE}")
        conn.commit()
        for index in order:
            db.persist_resting_hr(conn, files[index])
        assert db.list_resting_hr(conn) == expected, order


# --- the hook -------------------------------------------------------------------------------

NOTES = "hook_notes"
HOOK_WRITE = f"INSERT INTO {NOTES} (note) VALUES ('from the hook')"


def _make_notes(connection: sqlite3.Connection) -> None:
    """A table of the test's own in the temporary store, for what a hook writes."""
    connection.execute(f"CREATE TABLE {NOTES} (note TEXT)")
    connection.commit()


def _notes(connection: sqlite3.Connection) -> list[str]:
    return [row["note"] for row in connection.execute(f"SELECT note FROM {NOTES} ORDER BY rowid")]


def test_the_hook_is_called_once_with_the_connection_and_the_changes_in_day_order(conn):
    db.persist_resting_hr(conn, [on(DAY_3, state=SETTLED), on(DAY_6)])
    newest, oldest, middle = on(DAY_9), on(DAY_3), on(DAY_6, state=SETTLED)
    calls: list[tuple] = []

    def hook(connection, changes):
        # The list it is given, and beside it the pairs the list holds at the call.
        calls.append((connection, changes, list(changes)))

    returned = db.persist_resting_hr(conn, [newest, oldest, middle], after_write=hook)

    in_day_order = [(oldest, UNCHANGED), (middle, UPDATED), (newest, STORED)]
    assert returned == in_day_order
    assert len(calls) == 1
    connection, given, pairs_at_the_call = calls[0]
    assert connection is conn
    assert pairs_at_the_call == in_day_order
    # The list the call returns, not a copy of it.
    assert given is returned


def test_the_hook_is_given_by_keyword_only(conn):
    calls: list[tuple] = []

    with pytest.raises(TypeError):
        db.persist_resting_hr(conn, [a_reading()], lambda *given: calls.append(given))

    assert calls == []
    assert conn.in_transaction is False
    assert db.list_resting_hr(conn) == []


def test_the_hook_runs_last_inside_the_transaction(conn):
    db.persist_resting_hr(conn, [on(DAY_3)])
    _make_notes(conn)
    first, second = on(DAY_3, state=SETTLED), on(DAY_6)
    open_at_the_call: list[bool] = []

    def hook(connection, changes):
        open_at_the_call.append(connection.in_transaction)
        connection.execute(HOOK_WRITE)

    statements = _statements(conn)

    db.persist_resting_hr(conn, [first, second], after_write=hook)

    assert open_at_the_call == [True]
    # Each reading's read and write, then the hook's statement, then the commit.
    assert [text.split()[0] for text in statements] == [
        "BEGIN",
        "SELECT",
        "UPDATE",
        "SELECT",
        "INSERT",
        "INSERT",
        "COMMIT",
    ]
    assert statements[0] == "BEGIN IMMEDIATE"
    assert all(TABLE in text for text in statements[1:5])
    assert statements[5:] == [HOOK_WRITE, "COMMIT"]


def test_what_the_hook_writes_is_committed_with_the_files_rows(conn, isolated_data_dir):
    _make_notes(conn)
    first, second = on(DAY_3), on(DAY_6)
    rows = [as_row(first), as_row(second)]
    at_the_call: dict[str, tuple] = {}

    def hook(connection, changes):
        connection.execute(HOOK_WRITE)
        # The writing connection reads the file's rows and the hook's own inside the transaction ...
        at_the_call["writer"] = (connection.in_transaction, db.list_resting_hr(connection), _notes(connection))
        # ... and a second connection sees neither before the commit.
        other = _open(isolated_data_dir)
        try:
            at_the_call["other"] = (db.list_resting_hr(other), _notes(other))
        finally:
            other.close()

    assert db.persist_resting_hr(conn, [first, second], after_write=hook) == [(first, STORED), (second, STORED)]

    assert at_the_call == {"writer": (True, rows, ["from the hook"]), "other": ([], [])}
    assert conn.in_transaction is False
    other = _open(isolated_data_dir)
    try:
        assert db.list_resting_hr(other) == rows
        assert _notes(other) == ["from the hook"]
    finally:
        other.close()


@pytest.mark.parametrize("kind", [RuntimeError, KeyboardInterrupt], ids=["an_error", "an_interrupt"])
def test_a_fault_in_the_hook_rolls_the_file_and_the_hooks_write_back(conn, isolated_data_dir, kind):
    stood = on(DAY_6)
    db.persist_resting_hr(conn, [stood])
    _make_notes(conn)
    file = [on(DAY_3), on(DAY_6, state=SETTLED)]
    fault = kind("hook failed")
    seen: list[tuple] = []

    def hook(connection, changes):
        connection.execute(HOOK_WRITE)
        seen.append((db.list_resting_hr(connection), _notes(connection)))
        raise fault

    with pytest.raises(kind) as raised:
        db.persist_resting_hr(conn, file, after_write=hook)

    # Both of the file's rows and the hook's row were written when the hook raised ...
    assert seen == [([as_row(file[0]), as_row(file[1])], ["from the hook"])]
    # ... the exception that comes out is the hook's own, and nothing of the three is left.
    assert raised.value is fault
    assert conn.in_transaction is False
    assert db.list_resting_hr(conn) == [as_row(stood)]
    assert _notes(conn) == []
    other = _open(isolated_data_dir)
    try:
        assert db.list_resting_hr(other) == [as_row(stood)]
        assert _notes(other) == []
        # The store is as usable as before: the same file goes in whole through another connection.
        assert db.persist_resting_hr(other, file) == [(file[0], STORED), (file[1], UPDATED)]
    finally:
        other.close()


def test_the_hook_runs_when_every_change_is_unchanged(conn, isolated_data_dir):
    first, second = on(DAY_3), on(DAY_6)
    db.persist_resting_hr(conn, [first, second])
    _make_notes(conn)
    written = conn.total_changes
    calls: list[tuple] = []

    def hook(connection, changes):
        calls.append((list(changes), connection.in_transaction, connection.total_changes))
        connection.execute(HOOK_WRITE)

    changes = db.persist_resting_hr(conn, [second, first], after_write=hook)

    assert changes == [(first, UNCHANGED), (second, UNCHANGED)]
    # Called once, inside the transaction the file opened, with no row written before it.
    assert calls == [(changes, True, written)]
    assert conn.in_transaction is False
    assert db.list_resting_hr(conn) == [as_row(first), as_row(second)]
    other = _open(isolated_data_dir)
    try:
        assert _notes(other) == ["from the hook"]
    finally:
        other.close()


def test_an_empty_list_does_not_call_the_hook(conn):
    db.persist_resting_hr(conn, [a_reading()])
    before = db.list_resting_hr(conn)
    calls: list[tuple] = []
    statements = _statements(conn)

    assert db.persist_resting_hr(conn, [], after_write=lambda *given: calls.append(given)) == []
    assert db.persist_resting_hr(conn, (), after_write=lambda *given: calls.append(given)) == []

    assert calls == []
    assert statements == []
    assert conn.in_transaction is False
    assert db.list_resting_hr(conn) == before


@pytest.mark.parametrize("column", ["reading_time", "file_time_created"])
def test_a_refused_file_does_not_call_the_hook(conn, column):
    """A date-time that names no offset is refused before the transaction opens, so there is
    no transaction for a hook to run in."""
    stood = on(DAY_3)
    db.persist_resting_hr(conn, [stood])
    naive = on(DAY_6, **{column: at(6, 19, 42, 17).replace(tzinfo=None)})
    calls: list[tuple] = []
    statements = _statements(conn)

    with pytest.raises(ValueError, match="UTC offset"):
        db.persist_resting_hr(
            conn, [on(DAY_3, state=SETTLED), naive], after_write=lambda *given: calls.append(given)
        )

    assert calls == []
    assert statements == []
    assert conn.in_transaction is False
    assert db.list_resting_hr(conn) == [as_row(stood)]


def test_a_call_inside_an_open_transaction_is_refused_and_leaves_it_intact(conn, isolated_data_dir):
    """The caller holds no open transaction. A call made while the connection holds one raises
    at the ``BEGIN IMMEDIATE``: no reading is written, the hook is not called, and the caller's
    transaction stays open with its pending write, which the caller can still commit."""
    _make_notes(conn)
    stood = on(DAY_3)
    db.persist_resting_hr(conn, [stood])
    calls: list[tuple] = []
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(HOOK_WRITE)

    with pytest.raises(sqlite3.OperationalError, match="within a transaction"):
        db.persist_resting_hr(
            conn, [on(DAY_3, state=SETTLED), on(DAY_6)], after_write=lambda *given: calls.append(given)
        )

    assert calls == []
    assert conn.in_transaction is True
    assert _notes(conn) == ["from the hook"]
    assert db.list_resting_hr(conn) == [as_row(stood)]
    other = _open(isolated_data_dir)
    try:
        # Pending, not committed: another connection does not see the caller's write yet.
        assert _notes(other) == []
        conn.commit()
        assert _notes(other) == ["from the hook"]
        assert db.list_resting_hr(other) == [as_row(stood)]
    finally:
        other.close()


# --- two watches ----------------------------------------------------------------------------


def test_two_watches_on_one_day_are_two_rows(conn):
    one = a_reading(state=SETTLED)
    other = a_reading(watch_serial=SMALLER_SERIAL, watch=OTHER_WATCH, garmin_day_bpm=77, garmin_7day_avg_bpm=81)

    assert db.persist_resting_hr(conn, [one]) == [(one, STORED)]
    # A lower-ranked reading of the same day from another watch is that watch's first.
    assert db.persist_resting_hr(conn, [other]) == [(other, STORED)]

    assert db.list_resting_hr(conn) == [as_row(other), as_row(one)]

    # A better reading from one watch replaces that watch's row and leaves the other's.
    closing = dataclasses.replace(other, state=SETTLED, garmin_day_bpm=75)
    assert db.persist_resting_hr(conn, [closing]) == [(closing, UPDATED)]
    assert db.list_resting_hr(conn) == [as_row(closing), as_row(one)]
    assert db.persist_resting_hr(conn, [one, other]) == [(one, UNCHANGED), (other, UNCHANGED)]
    assert db.list_resting_hr(conn) == [as_row(closing), as_row(one)]


def test_one_watch_on_two_days_is_two_rows(conn):
    first, second = on(DAY_3, state=SETTLED), on(DAY_6)

    assert db.persist_resting_hr(conn, [first]) == [(first, STORED)]
    assert db.persist_resting_hr(conn, [second]) == [(second, STORED)]

    assert db.list_resting_hr(conn) == [as_row(first), as_row(second)]


# --- what is stored and what is read back ---------------------------------------------------


def _kinds(connection: sqlite3.Connection) -> dict[str, str]:
    """The storage class SQLite holds each column of the one stored row in."""
    row = connection.execute(
        f"SELECT {', '.join(f'typeof({column}) AS {column}' for column in COLUMNS)} FROM {TABLE}"
    ).fetchone()
    return {column: row[column] for column in COLUMNS}


@pytest.mark.parametrize(
    ("week_avg", "kind"),
    [(None, "null"), (0, "integer"), (-3, "integer"), (84, "integer")],
    ids=["none", "zero", "below_zero", "present"],
)
@pytest.mark.parametrize("created", [None, CREATED_AT], ids=["no_creation_time", "a_creation_time"])
def test_a_null_7day_and_a_null_time_created_round_trip(conn, week_avg, kind, created):
    reading = a_reading(garmin_7day_avg_bpm=week_avg, file_time_created=created)

    assert db.persist_resting_hr(conn, [reading]) == [(reading, STORED)]

    (row,) = db.list_resting_hr(conn)
    assert row["garmin_7day_avg_bpm"] == week_avg and type(row["garmin_7day_avg_bpm"]) is type(week_avg)
    assert row["file_time_created"] == (None if created is None else "2031-05-04T21:05:44+00:00")
    kinds = _kinds(conn)
    assert kinds["garmin_7day_avg_bpm"] == kind
    assert kinds["file_time_created"] == ("null" if created is None else "text")
    back = db._stored_resting_hr(conn, reading.day, reading.watch_serial)
    assert back == reading
    assert back.garmin_7day_avg_bpm == week_avg and type(back.garmin_7day_avg_bpm) is type(week_avg)
    assert back.file_time_created == created
    # The same reading again changes nothing: None is not read back as 0 or as another time.
    assert db.persist_resting_hr(conn, [reading]) == [(reading, UNCHANGED)]


def test_every_column_is_held_in_its_own_storage_class(conn):
    # A watch whose product has no name is named by its number, as text.
    db.persist_resting_hr(conn, [a_reading(watch="70001")])

    assert _kinds(conn) == {
        "day": "text",
        "watch_serial": "integer",
        "watch": "text",
        "state": "text",
        "garmin_day_bpm": "integer",
        "garmin_7day_avg_bpm": "integer",
        "reading_time": "text",
        "utc_offset_s": "integer",
        "file_time_created": "text",
    }
    (row,) = db.list_resting_hr(conn)
    assert row["watch"] == "70001" and type(row["watch"]) is str


#: Readings whose columns reach each shape a stored value has.
ROUND_TRIPS = {
    "every_column": a_reading(),
    "no_7day_figure": a_reading(garmin_7day_avg_bpm=None),
    "no_creation_time": a_reading(file_time_created=None),
    "neither": a_reading(garmin_7day_avg_bpm=None, file_time_created=None),
    "a_7day_figure_of_zero": a_reading(garmin_7day_avg_bpm=0),
    "a_7day_figure_below_zero": a_reading(garmin_7day_avg_bpm=-3),
    "a_fraction_of_a_second": a_reading(
        reading_time=at(4, 19, 42, 17, 250_000), file_time_created=at(4, 21, 5, 44, 1)
    ),
    "a_settled_day_west_of_utc": a_reading(state=SETTLED, utc_offset_s=-34_200, reading_time=at(5, 9, 30)),
    "a_watch_named_by_its_number": a_reading(watch="70001"),
    "the_smaller_serial": a_reading(watch_serial=SMALLER_SERIAL),
}


@pytest.mark.parametrize("reading", ROUND_TRIPS.values(), ids=ROUND_TRIPS)
def test_the_stored_row_ranks_as_the_reading_that_wrote_it(conn, reading):
    db.persist_resting_hr(conn, [reading])

    back = db._stored_resting_hr(conn, reading.day, reading.watch_serial)

    assert back == reading
    assert outranks(reading, back) is False
    assert outranks(back, reading) is False
    assert rank_key(back) == rank_key(reading)
    # Every column in the type the rule module gives it.
    assert type(back.day) is date
    assert type(back.watch_serial) is int and type(back.garmin_day_bpm) is int and type(back.utc_offset_s) is int
    assert type(back.watch) is str and type(back.state) is str
    assert type(back.garmin_7day_avg_bpm) is type(reading.garmin_7day_avg_bpm)
    # Both date-times come back aware and in UTC, so they compare with a new file's.
    assert type(back.reading_time) is datetime
    assert back.reading_time.utcoffset() == timedelta(0)
    assert back.reading_time.microsecond == reading.reading_time.microsecond
    (row,) = db.list_resting_hr(conn)
    assert row["reading_time"] == reading.reading_time.isoformat()
    assert row["reading_time"].endswith("+00:00")
    if reading.file_time_created is None:
        assert back.file_time_created is None and row["file_time_created"] is None
    else:
        assert back.file_time_created.utcoffset() == timedelta(0)
        assert row["file_time_created"].endswith("+00:00")


def test_a_day_and_serial_with_no_row_reads_back_as_none(conn):
    reading = a_reading()
    db.persist_resting_hr(conn, [reading])

    assert db._stored_resting_hr(conn, reading.day + timedelta(days=1), reading.watch_serial) is None
    assert db._stored_resting_hr(conn, reading.day, SMALLER_SERIAL) is None
    assert db._stored_resting_hr(conn, reading.day, reading.watch_serial) == reading


def test_a_date_time_under_another_offset_is_stored_as_its_utc_moment(conn):
    plus_0330 = timezone(timedelta(hours=3, minutes=30))
    reading = a_reading(
        reading_time=datetime(2031, 5, 4, 23, 12, 17, tzinfo=plus_0330),
        file_time_created=datetime(2031, 5, 5, 0, 35, 44, tzinfo=plus_0330),
    )
    assert reading == a_reading()

    assert db.persist_resting_hr(conn, [reading]) == [(reading, STORED)]

    (row,) = db.list_resting_hr(conn)
    assert row["reading_time"] == "2031-05-04T19:42:17+00:00"
    assert row["file_time_created"] == "2031-05-04T21:05:44+00:00"
    back = db._stored_resting_hr(conn, reading.day, reading.watch_serial)
    assert back == reading
    assert back.reading_time.utcoffset() == back.file_time_created.utcoffset() == timedelta(0)


@pytest.mark.parametrize("column", ["reading_time", "file_time_created"])
def test_a_date_time_with_no_offset_is_refused_and_nothing_of_its_file_is_written(conn, column):
    """A date-time that names no offset is no UTC moment: stored, it would read back as one
    that cannot be compared with a new file's. The file is refused before anything is opened."""
    stood = on(DAY_3)
    db.persist_resting_hr(conn, [stood])
    naive = on(DAY_6, **{column: at(6, 19, 42, 17).replace(tzinfo=None)})
    statements = _statements(conn)

    with pytest.raises(ValueError, match="UTC offset"):
        db.persist_resting_hr(conn, [on(DAY_3, state=SETTLED), naive])

    assert statements == []
    assert conn.in_transaction is False
    assert db.list_resting_hr(conn) == [as_row(stood)]


# --- the list -------------------------------------------------------------------------------


def _listed_keys(connection: sqlite3.Connection, **bounds) -> list[tuple[str, int]]:
    return [(row["day"], row["watch_serial"]) for row in db.list_resting_hr(connection, **bounds)]


def test_the_list_is_ordered_by_day_then_serial(conn):
    day_3, day_5, day_7 = date(2031, 5, 3), date(2031, 5, 5), date(2031, 5, 7)
    larger = {"watch_serial": SERIAL, "watch": WATCH}
    smaller = {"watch_serial": SMALLER_SERIAL, "watch": OTHER_WATCH}
    # Written in an order that is neither the list's nor its reverse.
    readings = [on(day_5, **larger), on(day_7, **smaller), on(day_3, **larger), on(day_5, **smaller)]
    for reading in readings:
        db.persist_resting_hr(conn, [reading])
    statements = _statements(conn)

    listed = db.list_resting_hr(conn)

    # Both columns are asked of SQLite in so many words. An order by day alone gives the same
    # rows today, by way of the key's index, and would stop doing so with the way the rows are read.
    assert " ".join(statements[0].split()).endswith("ORDER BY day, watch_serial")
    assert listed == [as_row(readings[2]), as_row(readings[3]), as_row(readings[0]), as_row(readings[1])]
    assert [(row["day"], row["watch_serial"]) for row in listed] == [
        ("2031-05-03", SERIAL),
        ("2031-05-05", SMALLER_SERIAL),
        ("2031-05-05", SERIAL),
        ("2031-05-07", SMALLER_SERIAL),
    ]
    assert all(list(row) == COLUMNS for row in listed)


def test_since_and_until_are_inclusive(conn):
    day_3, day_5, day_7 = date(2031, 5, 3), date(2031, 5, 5), date(2031, 5, 7)
    db.persist_resting_hr(
        conn,
        [on(day_3), on(day_5), on(day_5, watch_serial=SMALLER_SERIAL, watch=OTHER_WATCH), on(day_7)],
    )
    first, both_5, last = ("2031-05-03", SERIAL), [("2031-05-05", SMALLER_SERIAL), ("2031-05-05", SERIAL)], (
        "2031-05-07",
        SERIAL,
    )
    everything = [first, *both_5, last]

    assert _listed_keys(conn) == everything
    assert _listed_keys(conn, since=None, until=None) == everything
    assert _listed_keys(conn, since=day_5) == [*both_5, last]
    assert _listed_keys(conn, until=day_5) == [first, *both_5]
    assert _listed_keys(conn, since=day_5, until=day_5) == both_5
    assert _listed_keys(conn, since=day_3, until=day_7) == everything
    assert _listed_keys(conn, since=date(2031, 5, 4), until=date(2031, 5, 6)) == both_5
    assert _listed_keys(conn, since=date(2031, 5, 6)) == [last]
    assert _listed_keys(conn, until=date(2031, 5, 4)) == [first]
    assert _listed_keys(conn, since=day_7) == [last]
    assert _listed_keys(conn, until=day_3) == [first]
    # A range that holds no row, and one that ends before it starts.
    assert _listed_keys(conn, since=date(2031, 5, 8)) == []
    assert _listed_keys(conn, until=date(2031, 5, 2)) == []
    assert _listed_keys(conn, since=date(2031, 5, 4), until=date(2031, 5, 4)) == []
    assert _listed_keys(conn, since=day_7, until=day_3) == []
    # The bounds are positional too, since first.
    assert _listed_keys_positional(conn, day_5, None) == [*both_5, last]
    assert _listed_keys_positional(conn, None, day_5) == [first, *both_5]


def _listed_keys_positional(connection: sqlite3.Connection, since, until) -> list[tuple[str, int]]:
    return [(row["day"], row["watch_serial"]) for row in db.list_resting_hr(connection, since, until)]


def test_the_bounds_are_compared_as_days_across_a_year(conn):
    days = [date(2031, 9, 30), date(2031, 10, 1), date(2031, 12, 31), date(2032, 1, 1)]
    db.persist_resting_hr(conn, [on(day) for day in days])

    assert [key[0] for key in _listed_keys(conn, since=date(2031, 10, 1), until=date(2031, 12, 31))] == [
        "2031-10-01",
        "2031-12-31",
    ]
    assert [key[0] for key in _listed_keys(conn, since=date(2032, 1, 1))] == ["2032-01-01"]
    assert [key[0] for key in _listed_keys(conn, until=date(2031, 9, 30))] == ["2031-09-30"]


def test_an_empty_table_lists_nothing(conn):
    assert db.list_resting_hr(conn) == []
    assert db.list_resting_hr(conn, since=date(2031, 5, 1)) == []
    assert db.list_resting_hr(conn, until=date(2031, 5, 31)) == []
    assert db.list_resting_hr(conn, since=date(2031, 5, 1), until=date(2031, 5, 31)) == []
    assert conn.in_transaction is False


@pytest.mark.parametrize(
    "bounds",
    [{}, {"since": date(2031, 5, 4)}, {"until": date(2031, 5, 4)}, {"since": date(2031, 5, 4), "until": date(2031, 5, 4)}],
    ids=["no_bound", "since", "until", "both"],
)
def test_the_list_is_one_select_and_writes_nothing(conn, bounds):
    reading = a_reading()
    db.persist_resting_hr(conn, [reading])
    written = conn.total_changes
    statements = _statements(conn)

    listed = db.list_resting_hr(conn, **bounds)

    assert listed == [as_row(reading)]
    assert len(statements) == 1 and statements[0].lstrip().upper().startswith("SELECT")
    assert conn.total_changes == written
    assert conn.in_transaction is False
