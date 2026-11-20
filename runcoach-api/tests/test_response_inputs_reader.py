"""``db.read_response_inputs``: one snapshot of what ``GET /metrics/response`` reads (F038 AC9 and
AC13; reference section 2, "rows are read once per request by a new db reader").

One deferred ``BEGIN``, always rolled back, reads the running sessions with their saved summary
bodies (``list_session_response_inputs``, or every run unsaved on a store without the
``session_response`` table) and then the threshold rows exactly as ``read_threshold_effort_rows``
reads them. An ordinary fault in the threshold half is carried as ``threshold_error``; a fault of
the store itself (``db._is_store_fault``) and any error in the sessions half propagate.

**The one-snapshot oracle** is SQLite's own locking, not the reader's code: ``db.get_connection``
sets no journal mode, so the store is in rollback-journal (DELETE) mode, where a reader inside an
open transaction holds a SHARED lock from its first SELECT until it ends, and another connection's
commit is refused "database is locked" until then. A reader that committed between its halves
would let that commit through.

Adversarial rows (each is a test below):

| input | what happens |
|---|---|
| no ``session_response`` table and no races | sessions all ``body`` None, ``threshold_rows`` [], ``threshold_error`` None |
| no ``sessions`` table | propagates (a 500 at the route) |
| a stored race ``start_time`` that is naive text | rows read as stored (the reader parses no date); ``threshold_error`` None |
| ``workout_names`` empty | the rows are races only |
| the threshold half raising ``KeyboardInterrupt`` | propagates (``Exception``, not ``BaseException``, is caught); rolled back |
| ``first_utc`` after ``last_utc`` | no sessions; the thresholds are still read |
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.main import app
from runcoach_api.models import Context, Record, Session, SessionLap, SessionWorkoutStep

LISTED = "Progression Run"
NAMES = [LISTED]
IN_BAND = 1800.0  # a 30-minute race: inside the threshold band
FIRST = "2026-01-01T00:00:00+00:00"
LAST = "2026-12-31T00:00:00+00:00"


def _records(duration_s: float, pace: float = 270.0) -> list[Record]:
    speed = 1000.0 / pace
    return [
        Record(t=float(t), distance=t * speed, speed=speed, altitude=100.0, heart_rate=150.0)
        for t in range(int(duration_s) + 1)
    ]


def _session(start: datetime, *, tag: str | None = "race", sport: str = "running") -> Session:
    start_time = start.isoformat()
    return Session(
        session_id=derive_session_id("fr945", start_time),
        sport=sport,
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        activity_tag=tag,
        timer_time_s=IN_BAND,
        quality_flags=[],
        summary={"duration_s": IN_BAND},
        context=Context(),
    )


def _laps(duration_s: float = IN_BAND) -> tuple[list[SessionLap], list[SessionWorkoutStep]]:
    """One warm-up, one active and one cool-down lap on a four-step plan named ``LISTED``."""
    return (
        [
            SessionLap(lap_index=0, start_t=0.0, end_t=300.0, timer_s=300.0, intensity="warmup", wkt_step_index=0),
            SessionLap(
                lap_index=1,
                start_t=300.0,
                end_t=duration_s - 300.0,
                timer_s=duration_s - 600.0,
                intensity="active",
                wkt_step_index=1,
            ),
            SessionLap(
                lap_index=2,
                start_t=duration_s - 300.0,
                end_t=duration_s,
                timer_s=300.0,
                intensity="cooldown",
                wkt_step_index=3,
            ),
        ],
        [
            SessionWorkoutStep(step_index=0, workout_name=LISTED, intensity="warmup", duration_type="time"),
            SessionWorkoutStep(
                step_index=1, workout_name=LISTED, intensity="active", duration_type="time", target_type="speed"
            ),
            SessionWorkoutStep(step_index=2, workout_name=LISTED, intensity="recovery", duration_type="time"),
            SessionWorkoutStep(step_index=3, workout_name=LISTED, intensity="cooldown", duration_type="time"),
        ],
    )


def _store(start: datetime, *, tag: str | None = "race", named: bool = False, sport: str = "running") -> str:
    """One 30-minute session at 270 s/km persisted through ``db.persist`` (a running one gets its
    ``not_1hz`` summary row); ``named`` stores laps and a listed workout name."""
    session = _session(start, tag=tag, sport=sport)
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
        db_module.persist(conn, session, _records(IN_BAND), [], {}, laps=_laps() if named else None)
    finally:
        conn.close()
    return session.session_id


def _sql(statement: str, *params) -> None:
    conn = db_module.get_connection()
    try:
        conn.execute(statement, params)
        conn.commit()
    finally:
        conn.close()


def _init() -> None:
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
    finally:
        conn.close()


def _read(names=NAMES, first: str = FIRST, last: str = LAST) -> db_module.ResponseInputs:
    conn = db_module.get_connection()
    try:
        return db_module.read_response_inputs(conn, first, last, names)
    finally:
        conn.close()


def _fingerprint(data_dir: Path) -> tuple[str, list]:
    digest = hashlib.sha256((data_dir / db_module.DB_FILENAME).read_bytes()).hexdigest()
    return digest, sorted((entry.name, entry.stat().st_size) for entry in data_dir.iterdir())


def _ids(rows: list[dict]) -> list[str]:
    return [row["session_id"] for row in rows]


def _three_runs() -> tuple[str, str, str]:
    """Two races and a listed threshold workout, all running sessions in the window."""
    first = _store(datetime(2026, 8, 2, 7, 0, tzinfo=UTC))
    second = _store(datetime(2026, 8, 9, 7, 0, tzinfo=UTC))
    workout = _store(datetime(2026, 8, 16, 7, 0, tzinfo=UTC), tag="threshold_workout", named=True)
    return first, second, workout


def _raising_threshold_half(monkeypatch: pytest.MonkeyPatch, exc: BaseException) -> None:
    def failing(conn, workout_names, features, blocks=None):
        raise exc

    monkeypatch.setattr(db_module, "_threshold_effort_rows_in", failing)


# ---------------------------------------------------------------------------
# One snapshot
# ---------------------------------------------------------------------------


def test_the_sessions_and_threshold_rows_are_read_in_one_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Between the two halves a second connection tries to commit a new race. The store is in
    rollback-journal (DELETE) mode (``get_connection`` sets none), so the reader's SHARED lock,
    taken by the sessions half's SELECT and held until its rollback, refuses that commit
    "database is locked"; after the reader returns the same commit goes through."""
    _three_runs()
    late = _session(datetime(2026, 8, 23, 7, 0, tzinfo=UTC))
    conn_b = db_module.get_connection(timeout=0.1)
    mode = conn_b.execute("PRAGMA journal_mode").fetchone()[0]
    print(f"  journal mode: {mode}")
    assert mode.lower() == "delete"
    refused: list[str] = []
    real = db_module._threshold_effort_rows_in

    def writing_between(conn, workout_names, features, blocks=None):
        try:
            db_module.persist(conn_b, late, _records(IN_BAND), [], {})
        except sqlite3.OperationalError as exc:
            refused.append(str(exc))
        return real(conn, workout_names, features, blocks)

    monkeypatch.setattr(db_module, "_threshold_effort_rows_in", writing_between)
    try:
        inputs = _read()
        print(f"  refused between the halves: {refused}")
        assert refused == ["database is locked"]
        assert late.session_id not in _ids(inputs.sessions)
        assert late.session_id not in _ids(inputs.threshold_rows)
        monkeypatch.setattr(db_module, "_threshold_effort_rows_in", real)
        db_module.persist(conn_b, late, _records(IN_BAND), [], {})
    finally:
        conn_b.close()
    after = _read()
    assert late.session_id in _ids(after.sessions) and late.session_id in _ids(after.threshold_rows)


def test_the_sessions_equal_list_session_response_inputs() -> None:
    _three_runs()
    _store(datetime(2026, 8, 20, 7, 0, tzinfo=UTC), tag=None, sport="cycling")
    outside = _store(datetime(2025, 6, 1, 7, 0, tzinfo=UTC), tag=None)
    conn = db_module.get_connection()
    try:
        expected = db_module.list_session_response_inputs(conn, FIRST, LAST)
    finally:
        conn.close()
    inputs = _read()
    print(f"  {inputs.sessions}")
    assert len(expected) == 3 and outside not in _ids(expected)
    assert inputs.sessions == expected
    assert all(row["body"] is not None for row in inputs.sessions)


def test_the_threshold_rows_equal_read_threshold_effort_rows() -> None:
    first, second, workout = _three_runs()
    conn = db_module.get_connection()
    try:
        expected, _unreadable = db_module.read_threshold_effort_rows(conn, NAMES)
    finally:
        conn.close()
    inputs = _read()
    print(f"  {[(r['session_id'], r['kind']) for r in inputs.threshold_rows]}")
    assert sorted(_ids(expected)) == sorted([first, second, workout])
    assert inputs.threshold_rows == expected
    assert inputs.threshold_error is None


def test_a_store_without_the_table_reads_every_run_unsaved_and_still_reads_the_thresholds() -> None:
    first, second, workout = _three_runs()
    with_table = _read()
    _sql(f"DROP TABLE {db_module.SESSION_RESPONSE_TABLE}")
    inputs = _read()
    print(f"  {inputs.sessions}")
    assert _ids(inputs.sessions) == [first, second, workout]
    assert [row["start_time"] for row in inputs.sessions] == [row["start_time"] for row in with_table.sessions]
    assert all(row["body"] is None for row in inputs.sessions)
    assert inputs.threshold_rows == with_table.threshold_rows and len(inputs.threshold_rows) == 3
    assert inputs.threshold_error is None


def test_a_store_without_the_table_and_no_races_reads_nothing_else() -> None:
    _store(datetime(2026, 8, 2, 7, 0, tzinfo=UTC), tag=None)
    _sql(f"DROP TABLE {db_module.SESSION_RESPONSE_TABLE}")
    inputs = _read()
    assert [row["body"] for row in inputs.sessions] == [None]
    assert inputs.threshold_rows == [] and inputs.threshold_error is None


# ---------------------------------------------------------------------------
# Faults
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["value_error", "sqlite_error_code"])
def test_an_ordinary_error_in_the_threshold_half_is_carried_as_a_message(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    _three_runs()
    expected_sessions = _read().sessions
    if kind == "value_error":
        _raising_threshold_half(monkeypatch, ValueError("naive start_time"))
        message = "naive start_time"
    else:
        # A real SQLite error in our own SQL: SQLITE_ERROR, an ordinary fault.
        def no_such_column(conn, workout_names, features, blocks=None):
            conn.execute("SELECT no_such_column FROM sessions")

        monkeypatch.setattr(db_module, "_threshold_effort_rows_in", no_such_column)
        message = "no such column: no_such_column"
    inputs = _read()
    print(f"  {kind}: {inputs.threshold_error!r}")
    assert inputs.threshold_error == message
    assert inputs.threshold_rows == []
    assert inputs.sessions == expected_sessions


def test_an_ordinary_error_with_no_message_is_carried_by_its_type_name(monkeypatch: pytest.MonkeyPatch) -> None:
    _init()
    _raising_threshold_half(monkeypatch, KeyError())
    assert _read().threshold_error == "KeyError"


def _busy() -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError("busy, by its code")
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY  # type: ignore[attr-defined]
    return exc


@pytest.mark.parametrize(
    "make", [lambda: sqlite3.OperationalError("database is locked"), _busy], ids=["by_type", "by_code"]
)
def test_a_store_fault_in_the_threshold_half_propagates(monkeypatch: pytest.MonkeyPatch, make) -> None:
    _three_runs()
    exc = make()
    assert db_module._is_store_fault(exc)
    _raising_threshold_half(monkeypatch, exc)
    conn = db_module.get_connection()
    try:
        with pytest.raises(sqlite3.OperationalError) as raised:
            db_module.read_response_inputs(conn, FIRST, LAST, NAMES)
        assert raised.value is exc
        assert conn.in_transaction is False
    finally:
        conn.close()


@pytest.mark.parametrize("message", ["database is locked", "no such table: sessions", "naive"])
def test_an_error_in_the_sessions_half_propagates(monkeypatch: pytest.MonkeyPatch, message: str) -> None:
    _init()
    exc = sqlite3.OperationalError(message) if message != "naive" else ValueError(message)

    def failing(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(db_module, "list_session_response_inputs", failing)
    conn = db_module.get_connection()
    try:
        with pytest.raises(type(exc)) as raised:
            db_module.read_response_inputs(conn, FIRST, LAST, NAMES)
        assert raised.value is exc
        assert conn.in_transaction is False
    finally:
        conn.close()


def test_a_store_without_the_sessions_table_propagates() -> None:
    _init()
    conn = db_module.get_connection()
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall()]
        for name in names:
            conn.execute(f'DROP TABLE "{name}"')
        conn.commit()
        with pytest.raises(sqlite3.OperationalError, match="no such table: sessions"):
            db_module.read_response_inputs(conn, FIRST, LAST, NAMES)
        assert conn.in_transaction is False
    finally:
        conn.close()


def test_a_keyboard_interrupt_in_the_threshold_half_propagates_and_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _init()
    _raising_threshold_half(monkeypatch, KeyboardInterrupt())
    conn = db_module.get_connection()
    try:
        with pytest.raises(KeyboardInterrupt):
            db_module.read_response_inputs(conn, FIRST, LAST, NAMES)
        assert conn.in_transaction is False
    finally:
        conn.close()


def test_the_read_writes_nothing_and_leaves_no_transaction_open(
    monkeypatch: pytest.MonkeyPatch, isolated_data_dir: Path
) -> None:
    _three_runs()
    before = _fingerprint(isolated_data_dir)
    conn = db_module.get_connection()
    try:
        db_module.read_response_inputs(conn, FIRST, LAST, NAMES)
        assert conn.in_transaction is False
        for exc in (sqlite3.OperationalError("database is locked"), _busy(), KeyboardInterrupt()):
            _raising_threshold_half(monkeypatch, exc)
            with pytest.raises(type(exc)):
                db_module.read_response_inputs(conn, FIRST, LAST, NAMES)
            assert conn.in_transaction is False, exc
        _raising_threshold_half(monkeypatch, ValueError("ordinary"))
        db_module.read_response_inputs(conn, FIRST, LAST, NAMES)
        assert conn.in_transaction is False
    finally:
        conn.close()
    assert _fingerprint(isolated_data_dir) == before


# ---------------------------------------------------------------------------
# Adversarial inputs
# ---------------------------------------------------------------------------


def test_a_naive_race_start_time_is_read_as_stored() -> None:
    race = _store(datetime(2026, 8, 2, 7, 0, tzinfo=UTC))
    _sql("UPDATE sessions SET start_time = ? WHERE session_id = ?", "2026-08-02T07:00:00", race)
    inputs = _read()
    (row,) = inputs.threshold_rows
    assert row["start_time"] == "2026-08-02T07:00:00"
    assert inputs.threshold_error is None


def test_empty_workout_names_read_races_only() -> None:
    first, second, workout = _three_runs()
    _sql("UPDATE sessions SET activity_tag = NULL WHERE session_id = ?", workout)
    inputs = _read(names=[])
    assert sorted(_ids(inputs.threshold_rows)) == sorted([first, second])
    assert {row["kind"] for row in inputs.threshold_rows} == {"race"}


def test_a_reversed_window_reads_no_sessions_and_still_the_thresholds() -> None:
    _three_runs()
    inputs = _read(first=LAST, last=FIRST)
    assert inputs.sessions == []
    assert len(inputs.threshold_rows) == 3


# ---------------------------------------------------------------------------
# The route
# ---------------------------------------------------------------------------


def test_the_route_reads_the_snapshot_once_per_request(monkeypatch: pytest.MonkeyPatch) -> None:
    _three_runs()
    calls = {"snapshot": 0, "threshold": 0}
    real_snapshot = db_module.read_response_inputs
    real_threshold = db_module.read_threshold_effort_rows

    def snapshot(*args, **kwargs):
        calls["snapshot"] += 1
        return real_snapshot(*args, **kwargs)

    def threshold(*args, **kwargs):
        calls["threshold"] += 1
        return real_threshold(*args, **kwargs)

    monkeypatch.setattr(db_module, "read_response_inputs", snapshot)
    monkeypatch.setattr(db_module, "read_threshold_effort_rows", threshold)
    client = TestClient(app)
    for params in ({}, {"from": "2026-08-03", "to": "2026-08-09"}):
        calls.update(snapshot=0, threshold=0)
        response = client.get("/metrics/response", params=params)
        print(f"  {params}: {response.status_code} {calls}")
        assert response.status_code == 200, response.text
        assert calls == {"snapshot": 1, "threshold": 0}
