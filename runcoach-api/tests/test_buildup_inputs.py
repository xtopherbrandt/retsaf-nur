"""``db.read_buildup_inputs``: one snapshot of what the build-up report reads (F041 AC8 and AC10;
reference section 8, "Reads").

One deferred ``BEGIN``, always rolled back, reads the load chart's rows
(``read_session_load_rows``), the running sessions with their saved response bodies over the whole
history (``list_session_response_inputs``; on a store without the ``session_response`` table every
run is read with ``body`` None, as ``read_response_inputs`` does), the stored resting-HR rows
(``list_resting_hr``), the episodes (``list_episodes``) and the race rows: the running sessions
tagged ``race`` with their stored summary's distance, duration and average HR, the stored
``hr_source`` and name, and the saved load body's ``inputs.threshold_hr_bpm.value``. Nothing is
written and no session feature is recomputed (reference section 8, "Cost").

Adversarial rows (each is a test below or a case inside one):

| input | what happens |
|---|---|
| no ``session_response`` table | every run read with ``body`` None; the other four reads unchanged |
| a race with no saved load row | ``threshold_hr_bpm`` None; the summary fields still read |
| a saved load body with a null threshold value | ``threshold_hr_bpm`` None |
| a race whose summary is null | distance, duration and average HR None |
| a race that is not running (a ride tagged race) | not a race row |
| a running session not tagged race | not a race row |
| a store fault (``database is locked``) in any read | re-raised; no transaction left open |
| a "no such table" error naming another table in the response read | re-raised, not read as unsaved |
"""

from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from runcoach_api import db as db_module
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.metrics import session_features
from runcoach_api.models import Context, Record, Session

DURATION = 1800.0


def _records(duration_s: float = DURATION, pace: float = 270.0) -> list[Record]:
    speed = 1000.0 / pace
    return [
        Record(t=float(t), distance=t * speed, speed=speed, altitude=100.0, heart_rate=150.0)
        for t in range(int(duration_s) + 1)
    ]


def _store(
    start: datetime,
    *,
    tag: str | None = "race",
    sport: str = "running",
    name: str | None = "Parkrun",
    hr_source: str | None = "chest_strap",
    summary: dict | None = None,
) -> str:
    start_time = start.isoformat()
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        sport=sport,
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        activity_tag=tag,
        hr_source=hr_source,
        name=name,
        timer_time_s=DURATION,
        quality_flags=[],
        summary=summary if summary is not None else {"duration_s": DURATION, "distance_m": 6666.0, "avg_heart_rate": 171},
        context=Context(),
    )
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
        db_module.persist(conn, session, _records(), [], {})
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


def _set_threshold(session_id: str, value) -> None:
    """Write ``value`` into the saved load body's ``inputs.threshold_hr_bpm.value``."""
    conn = db_module.get_connection()
    try:
        body = json.loads(
            conn.execute(
                f"SELECT body FROM {db_module.SESSION_LOADS_TABLE} WHERE session_id = ?", (session_id,)
            ).fetchone()["body"]
        )
        body["inputs"]["threshold_hr_bpm"]["value"] = value
        conn.execute(
            f"UPDATE {db_module.SESSION_LOADS_TABLE} SET body = ? WHERE session_id = ?",
            (json.dumps(body), session_id),
        )
        conn.commit()
    finally:
        conn.close()


def _resting_row(day: str, bpm: int) -> None:
    _sql(
        "INSERT INTO daily_resting_hr (day, watch_serial, watch, state, garmin_day_bpm, garmin_7day_avg_bpm,"
        " reading_time, utc_offset_s, file_time_created) VALUES (?, 1, 'w', 'settled', ?, NULL, ?, 0, NULL)",
        day,
        bpm,
        f"{day}T12:00:00+00:00",
    )


def _episode() -> dict:
    conn = db_module.get_connection()
    try:
        return db_module.create_episode(
            conn,
            {"first_day": "2026-03-01", "cause": "injury", "body_site": "calf", "rebuild_start": "2026-03-05"},
            now="2026-03-02T00:00:00+00:00",
        )
    finally:
        conn.close()


def _read() -> dict:
    conn = db_module.get_connection()
    try:
        out = db_module.read_buildup_inputs(conn)
        assert conn.in_transaction is False
        return out
    finally:
        conn.close()


def _one_of_each() -> dict[str, str]:
    """A race, an easy run, a ride tagged race, a resting-HR row and an episode."""
    ids = {
        "race": _store(datetime(2026, 4, 5, 7, 0, tzinfo=UTC), name="Spring 10k"),
        "easy": _store(datetime(2026, 4, 7, 7, 0, tzinfo=UTC), tag=None, name="Easy"),
        "ride": _store(datetime(2026, 4, 9, 7, 0, tzinfo=UTC), sport="cycling", name="Crit"),
    }
    _resting_row("2026-04-06", 47)
    _episode()
    return ids


def _all_running() -> list[tuple[str, str]]:
    conn = db_module.get_connection()
    try:
        return [
            (r["session_id"], r["start_time"])
            for r in conn.execute(
                "SELECT session_id, start_time FROM sessions WHERE sport = 'running' ORDER BY start_time, session_id"
            )
        ]
    finally:
        conn.close()


# ---------------------------------------------------------------------------


def test_one_snapshot_reads_every_input() -> None:
    ids = _one_of_each()
    # A run far in the past and one far ahead: the response read covers the whole history.
    old = _store(datetime(2009, 6, 1, 7, 0, tzinfo=UTC), tag=None, name="Old")
    new = _store(datetime(2099, 6, 1, 7, 0, tzinfo=UTC), tag=None, name="Ahead")
    inputs = _read()
    print(f"  keys: {sorted(inputs)}")
    assert sorted(inputs) == ["episodes", "load_rows", "races", "response_sessions", "resting_hr"]

    conn = db_module.get_connection()
    try:
        expected_load = [tuple(row) for row in db_module.read_session_load_rows(conn)]
        expected_resting = db_module.list_resting_hr(conn)
        expected_episodes = db_module.list_episodes(conn)
    finally:
        conn.close()
    assert [tuple(row) for row in inputs["load_rows"]] == expected_load
    assert len(expected_load) == 5
    assert inputs["resting_hr"] == expected_resting and len(expected_resting) == 1
    assert inputs["episodes"] == expected_episodes and len(expected_episodes) == 1

    sessions = inputs["response_sessions"]
    assert [(r["session_id"], r["start_time"]) for r in sessions] == _all_running()
    assert [r["session_id"] for r in sessions][0] == old and sessions[-1]["session_id"] == new
    assert ids["ride"] not in [r["session_id"] for r in sessions]
    assert all(isinstance(r["body"], dict) for r in sessions)

    assert [r["session_id"] for r in inputs["races"]] == [ids["race"]]


def test_the_reads_hold_one_snapshot_against_a_concurrent_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Between the first and the last read a second connection tries to store a run: the reader's
    SHARED lock (rollback-journal mode) refuses it, so the five reads are one snapshot."""
    _one_of_each()
    conn_b = db_module.get_connection(timeout=0.1)
    refused: list[str] = []
    real = db_module.list_episodes

    def writing_between(conn):
        try:
            conn_b.execute("UPDATE sessions SET name = 'late'")
            conn_b.commit()
        except sqlite3.OperationalError as exc:
            refused.append(str(exc))
        return real(conn)

    monkeypatch.setattr(db_module, "list_episodes", writing_between)
    try:
        _read()
    finally:
        conn_b.close()
    print(f"  refused: {refused}")
    assert refused == ["database is locked"]


def test_a_store_without_the_response_table_reads_not_saved() -> None:
    ids = _one_of_each()
    with_table = _read()
    _sql(f"DROP TABLE {db_module.SESSION_RESPONSE_TABLE}")
    inputs = _read()
    print(f"  {[(r['session_id'][:8], r['body']) for r in inputs['response_sessions']]}")
    assert [(r["session_id"], r["start_time"]) for r in inputs["response_sessions"]] == _all_running()
    assert len(inputs["response_sessions"]) == 2
    assert all(r["body"] is None for r in inputs["response_sessions"])
    assert inputs["races"] == with_table["races"] and inputs["races"][0]["session_id"] == ids["race"]
    assert inputs["resting_hr"] == with_table["resting_hr"]
    assert inputs["episodes"] == with_table["episodes"]
    assert [tuple(r) for r in inputs["load_rows"]] == [tuple(r) for r in with_table["load_rows"]]
    conn = db_module.get_connection()
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()
    assert db_module.SESSION_RESPONSE_TABLE not in tables


def test_race_rows_carry_the_summary_hr_and_the_saved_threshold() -> None:
    first = _store(datetime(2026, 5, 3, 7, 0, tzinfo=UTC), name="Half", hr_source="chest_strap",
                   summary={"duration_s": 5400.0, "distance_m": 21097.5, "avg_heart_rate": 168})
    second = _store(datetime(2026, 5, 1, 7, 0, tzinfo=UTC), name="Mile", hr_source="wrist",
                    summary={"duration_s": 300.0, "distance_m": 1609.0, "avg_heart_rate": 175})
    null_summary = _store(datetime(2026, 5, 10, 7, 0, tzinfo=UTC), name=None, hr_source=None, summary={})
    _sql("UPDATE sessions SET summary = NULL WHERE session_id = ?", null_summary)
    _store(datetime(2026, 5, 2, 7, 0, tzinfo=UTC), tag="training", name="Not a race")
    _store(datetime(2026, 5, 4, 7, 0, tzinfo=UTC), sport="cycling", name="Ride race")
    _set_threshold(first, 172)
    _set_threshold(second, None)
    races = _read()["races"]
    for row in races:
        print(f"  {row}")
    assert [row["session_id"] for row in races] == [second, first, null_summary]
    by_id = {row["session_id"]: row for row in races}
    assert by_id[first] == {
        "session_id": first,
        "start_time": "2026-05-03T07:00:00+00:00",
        "name": "Half",
        "hr_source": "chest_strap",
        "avg_heart_rate": 168,
        "distance_m": 21097.5,
        "duration_s": 5400.0,
        "threshold_hr_bpm": 172,
    }
    assert by_id[second]["threshold_hr_bpm"] is None
    assert by_id[second]["hr_source"] == "wrist" and by_id[second]["name"] == "Mile"
    assert {k: by_id[null_summary][k] for k in ("name", "hr_source", "avg_heart_rate", "distance_m", "duration_s")} == {
        "name": None,
        "hr_source": None,
        "avg_heart_rate": None,
        "distance_m": None,
        "duration_s": None,
    }


def test_a_race_with_no_saved_load_has_no_threshold() -> None:
    race = _store(datetime(2026, 6, 7, 7, 0, tzinfo=UTC))
    _set_threshold(race, 170)
    assert _read()["races"][0]["threshold_hr_bpm"] == 170
    _sql(f"DELETE FROM {db_module.SESSION_LOADS_TABLE} WHERE session_id = ?", race)
    row = _read()["races"][0]
    print(f"  {row}")
    assert row["session_id"] == race
    assert row["threshold_hr_bpm"] is None
    assert row["avg_heart_rate"] == 171 and row["distance_m"] == 6666.0 and row["duration_s"] == DURATION


def _fingerprint(data_dir: Path) -> tuple[str, list]:
    digest = hashlib.sha256((data_dir / db_module.DB_FILENAME).read_bytes()).hexdigest()
    return digest, sorted((entry.name, entry.stat().st_size) for entry in data_dir.iterdir())


def test_nothing_is_written(isolated_data_dir: Path) -> None:
    _one_of_each()
    for table_present in (True, False):
        if not table_present:
            _sql(f"DROP TABLE {db_module.SESSION_RESPONSE_TABLE}")
        before = _fingerprint(isolated_data_dir)
        conn = db_module.get_connection()
        try:
            changes = conn.total_changes
            db_module.read_buildup_inputs(conn)
            print(f"  table present {table_present}: total_changes {changes} -> {conn.total_changes}")
            assert conn.total_changes == changes
            assert conn.in_transaction is False
        finally:
            conn.close()
        assert _fingerprint(isolated_data_dir) == before


def _busy() -> sqlite3.OperationalError:
    exc = sqlite3.OperationalError("busy, by its code")
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY  # type: ignore[attr-defined]
    return exc


@pytest.mark.parametrize(
    ("reader", "make"),
    [
        ("read_session_load_rows", lambda: sqlite3.OperationalError("database is locked")),
        ("list_session_response_inputs", lambda: sqlite3.OperationalError("database is locked")),
        ("list_session_response_inputs", _busy),
        ("list_session_response_inputs", lambda: sqlite3.OperationalError("no such table: sessions")),
        ("list_resting_hr", lambda: sqlite3.OperationalError("database is locked")),
        ("list_episodes", lambda: sqlite3.OperationalError("database is locked")),
    ],
    ids=["load_rows", "response_locked", "response_busy", "response_other_table", "resting_hr", "episodes"],
)
def test_a_store_fault_is_re_raised(monkeypatch: pytest.MonkeyPatch, reader: str, make) -> None:
    _one_of_each()
    exc = make()

    def failing(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(db_module, reader, failing)
    conn = db_module.get_connection()
    try:
        with pytest.raises(sqlite3.OperationalError) as raised:
            db_module.read_buildup_inputs(conn)
        print(f"  {reader}: {raised.value}")
        assert raised.value is exc
        assert conn.in_transaction is False
    finally:
        conn.close()


def test_a_fault_in_the_race_read_is_re_raised() -> None:
    _init()
    conn = db_module.get_connection()
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(f"DROP TABLE {db_module.SESSION_LOADS_TABLE}")
        conn.commit()
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            db_module.read_buildup_inputs(conn)
        assert conn.in_transaction is False
    finally:
        conn.close()


def test_no_session_features_are_computed(monkeypatch: pytest.MonkeyPatch) -> None:
    _one_of_each()
    calls: list[str] = []
    entry_points = [
        name
        for name, value in vars(session_features).items()
        if inspect.isfunction(value) and value.__module__ == session_features.__name__
    ]
    assert {"compute_session_features", "segment_rows"} <= set(entry_points)
    for name in entry_points:
        real = getattr(session_features, name)

        def spy(*args, _name=name, _real=real, **kwargs):
            calls.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(session_features, name, spy)
    real_inputs = db_module.read_session_feature_inputs

    def spy_inputs(*args, **kwargs):
        calls.append("read_session_feature_inputs")
        return real_inputs(*args, **kwargs)

    monkeypatch.setattr(db_module, "read_session_feature_inputs", spy_inputs)
    inputs = _read()
    print(f"  spied {len(entry_points)} entry points; calls {calls}")
    assert inputs["races"]
    assert calls == []
    # The spies are live: an upload, which computes features for its saved load, is seen.
    _store(datetime(2026, 4, 11, 7, 0, tzinfo=UTC), tag=None)
    print(f"  an upload under the spies: {sorted(set(calls))}")
    assert "compute_session_features" in calls
