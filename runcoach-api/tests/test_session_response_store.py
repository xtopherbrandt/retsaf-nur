"""The store half of F037: the ``session_response`` row ``db.persist`` saves, its recompute and its
range read (F037 AC8, AC4 as stored; reference section 7).

**The fixture** is ``strap_run_hrv.fit``, whose row in ``fixtures/README.md`` reads kind ``run``,
1 Hz, FR945 LTE with an HRM-Pro Plus, run proof ``yes``. It is the repo's one 1 Hz chest-strap run;
it scores ``computed`` with 37 steady minutes and 14 band minutes, too few for decoupling (no repo
fixture reaches 20 band minutes; the decoupling path is pinned on constructed streams in the
summary module's own tests).

**The oracle** for the saved body is ``steady_response.summarize`` run here over the stored rows,
read back through ``read_session_feature_inputs`` and ``session_features.segment_rows``: the row is
checked to be that module's summary of what the store holds, not re-derived. The rules themselves
are pinned in the summary module's tests.

**The fault rows** (ruling R6) patch the seam ``db._session_response_body``, never the wrapper
``db._save_session_response``: a summary that raises leaves the session, its records, its load and
its laps stored, writes no row, and logs the session id; the connection stays usable and the next
upload on it saves its row. A seam that returns None for a running session, and a body that is not
JSON (a nan value), are faults too. A fault of the store itself (a locked, corrupt or full
database) is the exception the athlete ruled on 2026-11-18: it fails the whole upload and stores
nothing, as any store fault does. An error SQLite raised is judged by its error code: BUSY, LOCKED,
NOMEM, READONLY, IOERR, CORRUPT, FULL, CANTOPEN, PROTOCOL and NOTADB are the store's (pinned with a
real full disk and a real busy lock). An error in our own SQL ("no such column", "no such table",
a syntax error) is an ``OperationalError`` carrying SQLITE_ERROR: it is our fault, not the store's,
so the run is stored without its row (pinned with real statements). An error raised by hand with
no code is judged by type: ``OperationalError``, ``InternalError`` and a bare ``DatabaseError``
fail the upload; ``IntegrityError``, ``ProgrammingError``, ``DataError`` and
``NotSupportedError`` stay ordinary faults.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api.metrics import session_features, steady_response
from runcoach_api.main import app
from runcoach_api.models import Session

FIXTURES = Path(__file__).parent / "fixtures"
STRAP_RUN = "strap_run_hrv.fit"
CHILD_TABLES = ("records", "rr_intervals", "quarantine_sidecar", "session_loads", "laps", "workout_steps")


def _upload(client: TestClient, name: str = STRAP_RUN) -> str:
    response = client.post("/sessions", files={"file": (name, (FIXTURES / name).read_bytes())})
    assert response.status_code == 201, response.text
    return response.json()["session_id"]


def _rows() -> list[dict]:
    conn = db.get_connection()
    try:
        return [
            {
                "session_id": row["session_id"],
                "rules_version": row["rules_version"],
                "status": row["status"],
                "body": json.loads(row["body"]),
            }
            for row in conn.execute("SELECT session_id, rules_version, status, body FROM session_response")
        ]
    finally:
        conn.close()


def _row(session_id: str) -> dict | None:
    found = [row for row in _rows() if row["session_id"] == session_id]
    assert len(found) <= 1
    return found[0] if found else None


def _stored(session_id: str) -> dict[str, object]:
    """Each child table's row count for the session, plus whether the session row is there and its
    ``laps_read_at``."""
    conn = db.get_connection()
    try:
        out: dict[str, object] = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table} WHERE session_id = ?", (session_id,)).fetchone()[0]
            for table in CHILD_TABLES
        }
        row = conn.execute("SELECT laps_read_at FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        out["session"] = row is not None
        out["laps_read_at_set"] = row is not None and row["laps_read_at"] is not None
        return out
    finally:
        conn.close()


def _module_summary(session_id: str) -> dict | None:
    """``summarize`` over the stored session and records, read independently of the seam: the
    session's columns, its stored timer and its summary's ``duration_s`` (the fade reads both)."""
    conn = db.get_connection()
    try:
        row = conn.execute(
            "SELECT session_id, sport, recording_interval, hr_source, timer_time_s, summary"
            " FROM sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        session = dict(row)
        summary = json.loads(session.pop("summary"))
        session["duration_s"] = summary.get("duration_s") if isinstance(summary, dict) else None

        def load_segments():
            feature_session, records = db.read_session_feature_inputs(conn, session_id)
            return session_features.segment_rows(feature_session, records)

        return steady_response.summarize(session, load_segments)
    finally:
        conn.close()


def _session(n: int, **fields) -> Session:
    base = {
        "session_id": f"s-response-{n}",
        "sport": "running",
        "source_vendor": "garmin",
        "start_time": f"2026-11-{n:02d}T07:00:00+00:00",
        "source_device": "fr945",
    }
    base.update(fields)
    return Session(**base)


def _persist(conn, session: Session) -> None:
    db.persist(conn, session, [], [], {})


@pytest.fixture
def store():
    db.get_connection().close()
    conn = db.get_connection()
    db.init_schema(conn)
    try:
        yield conn
    finally:
        conn.close()


# --- AC8: POST /sessions saves the row --------------------------------------------------------------


def test_ac8_post_sessions_stores_one_row_at_the_current_rules_version() -> None:
    with TestClient(app) as client:
        session_id = _upload(client)
    rows = _rows()
    print(
        f"{STRAP_RUN}: rows {len(rows)}; status {rows[0]['status']}; steady {rows[0]['body']['steady_minutes']}; "
        f"band {rows[0]['body']['band_minutes']}; decoupling {rows[0]['body']['decoupling_pct']} "
        f"({rows[0]['body']['decoupling_unavailable']})"
    )
    assert [row["session_id"] for row in rows] == [session_id]
    row = rows[0]
    assert row["rules_version"] == 2 == steady_response.RULES_VERSION
    assert row["status"] == "computed" == row["body"]["status"]
    assert row["body"]["rules_version"] == 2
    assert row["body"]["steady_minutes"] == 37
    assert row["body"]["band_minutes"] == 14 == len(row["body"]["band"])
    assert row["body"]["decoupling_pct"] is None
    assert row["body"]["decoupling_unavailable"] == "too_few_band_minutes"


def test_the_saved_row_equals_the_module_summary_of_the_stored_records() -> None:
    with TestClient(app) as client:
        session_id = _upload(client)
    expected = _module_summary(session_id)
    assert expected is not None
    # Through JSON, as the row is stored: floats survive the round trip exactly.
    assert _row(session_id)["body"] == json.loads(json.dumps(expected))


def test_the_saved_row_lists_every_steady_minute() -> None:
    """The saved body of the real 1 Hz chest-strap run lists each of its steady minutes in
    increasing ``minute``, and the band is exactly the in-band subsequence of that list."""
    with TestClient(app) as client:
        session_id = _upload(client)
    body = _row(session_id)["body"]
    steady_list = body["steady"]
    minutes = [m["minute"] for m in steady_list]
    in_band = [m for m in steady_list if steady_response.in_band(m["gap_pace_s_km"])]
    print(f"[slice compared] steady_minutes={body['steady_minutes']} len(steady)={len(steady_list)} "
          f"band_minutes={body['band_minutes']} len(in-band subset)={len(in_band)}")
    assert body["steady_minutes"] == len(steady_list) == 37
    assert minutes == sorted(minutes) and len(set(minutes)) == len(minutes)
    assert all(set(m) == {"minute", "gap_pace_s_km", "hr", "ef"} for m in steady_list)
    assert in_band == body["band"]
    assert body["band_minutes"] == len(body["band"]) == 14
    assert body["rules_version"] == 2


# --- F040 AC1 and AC3: the timer and the summary duration reach the summary -------------------------


def test_read_session_response_inputs_returns_the_timer_and_summary_duration(store) -> None:
    """The stored timer as stored, and the summary's ``duration_s`` when the summary decodes to an
    object, else None (a JSON list, a summary that is not JSON, no summary)."""
    keyed = _session(20, timer_time_s=6000.0, summary={"duration_s": 6100.0})
    bare = _session(21)
    as_list = _session(22, timer_time_s=5000.0)
    not_json = _session(23, timer_time_s=5000.0)
    text_timer = _session(24, summary={"duration_s": 5500.0})
    for session in (keyed, bare, as_list, not_json, text_timer):
        _persist(store, session)
    store.execute("UPDATE sessions SET summary = '[6000]' WHERE session_id = ?", (as_list.session_id,))
    store.execute("UPDATE sessions SET summary = 'not json' WHERE session_id = ?", (not_json.session_id,))
    # The column's REAL affinity turns the text '6000' into 6000.0; text that is not a number stays
    # text, which is the stored timer the fade cannot read.
    store.execute("UPDATE sessions SET timer_time_s = '6000 s' WHERE session_id = ?", (text_timer.session_id,))
    store.commit()

    read = {s.session_id: db.read_session_response_inputs(store, s.session_id) for s in (keyed, bare, as_list, not_json, text_timer)}
    print(f"[slice compared] {[(sid[-2:], r['timer_time_s'], r['duration_s']) for sid, r in read.items()]}")
    assert set(read[keyed.session_id]) == {
        "session_id",
        "sport",
        "recording_interval",
        "hr_source",
        "start_time",
        "timer_time_s",
        "duration_s",
    }
    assert (read[keyed.session_id]["timer_time_s"], read[keyed.session_id]["duration_s"]) == (6000.0, 6100.0)
    assert (read[bare.session_id]["timer_time_s"], read[bare.session_id]["duration_s"]) == (None, None)
    assert (read[as_list.session_id]["timer_time_s"], read[as_list.session_id]["duration_s"]) == (5000.0, None)
    assert (read[not_json.session_id]["timer_time_s"], read[not_json.session_id]["duration_s"]) == (5000.0, None)
    # As stored: a text timer is handed on as text, and the fade does not read it as a timer.
    assert (read[text_timer.session_id]["timer_time_s"], read[text_timer.session_id]["duration_s"]) == ("6000 s", 5500.0)
    assert db.read_session_response_inputs(store, "no-such-session") is None


def test_the_seam_hands_the_stored_timer_and_duration_to_the_summary(monkeypatch) -> None:
    """Every write path computes its row through ``_session_response_body``; this spies on
    ``summarize`` there during an upload and checks the session mapping it was handed carries the
    stored timer and the stored summary's ``duration_s``, and the saved row carries the fade keys."""
    real = steady_response.summarize
    handed: list[dict] = []

    def spy(session, load_segments):
        handed.append(dict(session))
        return real(session, load_segments)

    monkeypatch.setattr(steady_response, "summarize", spy)
    with TestClient(app) as client:
        session_id = _upload(client)
    conn = db.get_connection()
    try:
        stored = conn.execute(
            "SELECT timer_time_s, summary FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    finally:
        conn.close()
    duration = json.loads(stored["summary"])["duration_s"]
    mine = [s for s in handed if s["session_id"] == session_id]
    print(f"[slice compared] stored timer={stored['timer_time_s']} duration={duration}; handed={mine}")
    assert mine
    assert stored["timer_time_s"] is not None and duration is not None
    for session in mine:
        assert session["timer_time_s"] == stored["timer_time_s"]
        assert session["duration_s"] == duration
    body = _row(session_id)["body"]
    assert body["status"] == "computed"
    # This real run (the provenance table: 1 Hz, chest strap, run proof yes) has 6000 s of timer,
    # so it is judged long: a mapping without the timer and duration would save ``short_run``.
    # Its equal-pace steady minutes fall 18 in the first third and 4 in the final third, so it
    # saves no fade value, with both counts.
    assert stored["timer_time_s"] >= 5400
    assert body["fade_unavailable"] == "too_few_minutes"
    assert (body["fade"], body["fade_minutes"]) == (None, {"first": 18, "final": 4})


# --- AC8 and R6: a fault of the summary code never refuses the run --------------------------------


def _raise(conn, session_id):
    raise RuntimeError("summary exploded")


def test_ac8_a_raising_summary_stores_the_session_records_load_and_laps_and_no_row(monkeypatch) -> None:
    with TestClient(app) as client:
        clean_id = _upload(client)
        clean = _stored(clean_id)
        assert client.delete(f"/sessions/{clean_id}").status_code == 204
        monkeypatch.setattr(db, "_session_response_body", _raise)
        session_id = _upload(client)
    faulted = _stored(session_id)
    print(f"clean {clean} | faulted {faulted}")
    assert session_id == clean_id
    assert faulted == clean
    assert faulted["session"] and faulted["laps_read_at_set"]
    assert faulted["records"] > 0 and faulted["session_loads"] == 1
    assert _rows() == []


def test_ac8_the_fault_log_names_the_session_id(monkeypatch, caplog) -> None:
    monkeypatch.setattr(db, "_session_response_body", _raise)
    with caplog.at_level(logging.ERROR, logger=db.logger.name):
        with TestClient(app) as client:
            session_id = _upload(client)
    messages = [r for r in caplog.records if r.name == db.logger.name and r.levelno == logging.ERROR]
    assert len(messages) == 1
    assert messages[0].getMessage() == f"session {session_id}: response summary not saved"
    assert messages[0].exc_info is not None and "summary exploded" in str(messages[0].exc_info[1])


def test_a_fault_leaves_the_connection_usable_and_the_next_upload_saves_its_row(store, monkeypatch) -> None:
    real = db._session_response_body
    calls: list[str] = []

    def first_raises(conn, session_id):
        calls.append(session_id)
        if len(calls) == 1:
            raise RuntimeError("first only")
        return real(conn, session_id)

    monkeypatch.setattr(db, "_session_response_body", first_raises)
    first, second = _session(1), _session(2)
    _persist(store, first)
    assert not store.in_transaction
    _persist(store, second)
    assert not store.in_transaction
    assert calls == [first.session_id, second.session_id]
    assert _stored(first.session_id)["session"] and _stored(first.session_id)["session_loads"] == 1
    assert _row(first.session_id) is None
    saved = _row(second.session_id)
    assert saved is not None and saved["status"] == "not_1hz"


def test_a_seam_returning_none_for_a_running_session_is_a_fault(store, monkeypatch, caplog) -> None:
    monkeypatch.setattr(db, "_session_response_body", lambda conn, session_id: None)
    session = _session(3)
    with caplog.at_level(logging.ERROR, logger=db.logger.name):
        _persist(store, session)
    assert _stored(session.session_id)["session"]
    assert _row(session.session_id) is None
    assert any(session.session_id in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


def test_a_body_that_is_not_json_is_not_saved(store, monkeypatch, caplog) -> None:
    def nan_body(conn, session_id):
        body = steady_response._body(steady_response.STATUS_COMPUTED)
        body.update(steady_minutes=1, band_minutes=0, decoupling_pct=math.nan)
        return body

    monkeypatch.setattr(db, "_session_response_body", nan_body)
    session = _session(4)
    with caplog.at_level(logging.ERROR, logger=db.logger.name):
        _persist(store, session)
    assert _stored(session.session_id)["session"]
    assert _row(session.session_id) is None
    assert any(session.session_id in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


def test_a_fault_after_the_row_insert_leaves_no_row(store, monkeypatch) -> None:
    """The writer inserts the row and then raises, so the row exists inside the savepoint when the
    fault lands: the ``ROLLBACK TO`` removes it before the release. Every other fault here raises
    before the one INSERT, so they cannot see the rollback go missing."""
    real_write = db._write_session_response

    def write_then_fail(conn, session_id, body):
        real_write(conn, session_id, body)
        raise RuntimeError("fault after the INSERT")

    monkeypatch.setattr(db, "_write_session_response", write_then_fail)
    session = _session(6)
    _persist(store, session)
    stored = _stored(session.session_id)
    row = _row(session.session_id)
    print(f"[slice compared] session stored={stored['session']} session_response row={row}")
    assert stored["session"] and stored["session_loads"] == 1
    assert row is None


# --- The athlete's ruling of 2026-11-18: a fault of the store itself fails the upload --------------


def _whole_store_counts() -> dict[str, int]:
    """Every row of the session and its child tables in the store, whatever its session id."""
    conn = db.get_connection()
    try:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("sessions", *CHILD_TABLES, "session_response")
        }
    finally:
        conn.close()


def _upload_with_seam(monkeypatch, attr: str, replacement) -> int:
    with TestClient(app, raise_server_exceptions=False) as client:
        monkeypatch.setattr(db, attr, replacement)
        response = client.post("/sessions", files={"file": (STRAP_RUN, (FIXTURES / STRAP_RUN).read_bytes())})
    return response.status_code


@pytest.mark.parametrize(
    "fault",
    [
        sqlite3.OperationalError("database is locked"),
        sqlite3.OperationalError("disk I/O error"),
        sqlite3.DatabaseError("database disk image is malformed"),
        sqlite3.InternalError("internal sqlite error"),
    ],
    ids=["locked", "disk_io", "corrupt", "internal"],
)
def test_a_store_fault_in_the_summary_step_fails_the_whole_upload(monkeypatch, fault) -> None:
    def store_breaks(conn, session_id):
        raise fault

    status = _upload_with_seam(monkeypatch, "_session_response_body", store_breaks)
    counts = _whole_store_counts()
    print(f"{fault!r}: POST /sessions -> {status}; store {counts}")
    assert status == 500
    assert counts == dict.fromkeys(counts, 0)


def test_a_real_full_disk_on_the_row_insert_fails_the_whole_upload(monkeypatch) -> None:
    real_write = db._write_session_response
    raised: list[BaseException] = []

    def full_write(conn, session_id, body):
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        conn.execute(f"PRAGMA max_page_count = {pages}")
        big = dict(body)
        big["band"] = [{"minute": float(i), "gap_pace_s_km": 300.0, "hr": 145.0, "ef": 1.3} for i in range(20000)]
        try:
            real_write(conn, session_id, big)
        except BaseException as exc:
            raised.append(exc)
            raise

    status = _upload_with_seam(monkeypatch, "_write_session_response", full_write)
    counts = _whole_store_counts()
    print(f"raised {raised!r}; POST /sessions -> {status}; store {counts}")
    assert len(raised) == 1 and isinstance(raised[0], sqlite3.OperationalError)
    assert "full" in str(raised[0])
    assert raised[0].sqlite_errorcode & 0xFF == sqlite3.SQLITE_FULL
    assert status == 500
    assert counts == dict.fromkeys(counts, 0)


def test_a_real_busy_store_in_the_summary_step_fails_the_whole_upload(monkeypatch) -> None:
    """A second connection that cannot take the write lock the upload holds raises a real
    SQLITE_BUSY (with its error code) inside the summary step: the store is locked, so the whole
    upload fails."""
    raised: list[BaseException] = []

    def locked_out(conn, session_id):
        other = db.get_connection(timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")
        except BaseException as exc:
            raised.append(exc)
            raise
        finally:
            other.close()

    status = _upload_with_seam(monkeypatch, "_session_response_body", locked_out)
    counts = _whole_store_counts()
    print(f"raised {raised!r} code {getattr(raised[0], 'sqlite_errorcode', None) if raised else None}; "
          f"POST /sessions -> {status}; store {counts}")
    assert len(raised) == 1 and raised[0].sqlite_errorcode & 0xFF == sqlite3.SQLITE_BUSY
    assert status == 500
    assert counts == dict.fromkeys(counts, 0)


@pytest.mark.parametrize(
    "statement",
    ["SELECT no_such_column FROM sessions", "SELEC 1", "SELECT * FROM no_such_table"],
    ids=["no_such_column", "syntax", "no_such_table"],
)
def test_a_real_sql_bug_in_the_summary_code_still_stores_the_run(monkeypatch, statement) -> None:
    """An error in our own SQL is an ``OperationalError`` carrying SQLITE_ERROR (1), not a fault of
    the store: the run is stored without its row."""
    raised: list[BaseException] = []

    def buggy_reader(conn, session_id):
        try:
            conn.execute(statement)
        except BaseException as exc:
            raised.append(exc)
            raise

    status = _upload_with_seam(monkeypatch, "_session_response_body", buggy_reader)
    counts = _whole_store_counts()
    print(f"raised {raised!r} code {getattr(raised[0], 'sqlite_errorcode', None) if raised else None}; "
          f"POST /sessions -> {status}; store {counts}")
    assert len(raised) == 1 and isinstance(raised[0], sqlite3.OperationalError)
    assert raised[0].sqlite_errorcode == sqlite3.SQLITE_ERROR
    assert status == 201
    assert counts["sessions"] == 1 and counts["records"] > 0 and counts["session_loads"] == 1
    assert counts["session_response"] == 0


@pytest.mark.parametrize(
    "fault",
    [
        ValueError("odd data"),
        RuntimeError("a bug"),
        TypeError("odd type"),
        sqlite3.IntegrityError("NOT NULL constraint failed: session_response.status"),
        sqlite3.ProgrammingError("Incorrect number of bindings supplied"),
        sqlite3.DataError("string or blob too big"),
        sqlite3.NotSupportedError("not supported"),
    ],
    ids=["value_error", "runtime_error", "type_error", "integrity", "programming", "data", "not_supported"],
)
def test_an_ordinary_fault_in_the_summary_code_still_stores_the_run(monkeypatch, fault) -> None:
    def code_breaks(conn, session_id):
        raise fault

    status = _upload_with_seam(monkeypatch, "_session_response_body", code_breaks)
    counts = _whole_store_counts()
    print(f"{fault!r}: POST /sessions -> {status}; store {counts}")
    assert status == 201
    assert counts["sessions"] == 1 and counts["records"] > 0 and counts["session_loads"] == 1
    assert counts["session_response"] == 0


# --- AC4 as stored: the statuses ---------------------------------------------------------------------


def test_a_non_running_session_gets_no_row(store) -> None:
    session = _session(5, sport="other", recording_interval="1hz", hr_source="chest_strap")
    _persist(store, session)
    assert _stored(session.session_id)["session"]
    assert _rows() == []


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({}, "not_1hz"),
        ({"recording_interval": "smart", "hr_source": "chest_strap"}, "not_1hz"),
        ({"recording_interval": "irregular", "hr_source": "chest_strap"}, "not_1hz"),
        ({"recording_interval": "1hz"}, "not_chest_strap"),
        ({"recording_interval": "1hz", "hr_source": "wrist_ppg"}, "not_chest_strap"),
        ({"recording_interval": "1hz", "hr_source": "chest_strap"}, "no_segments"),
    ],
)
def test_the_stored_status_of_a_run_without_records(store, fields, status) -> None:
    session = _session(6, **fields)
    _persist(store, session)
    row = _row(session.session_id)
    assert row is not None and row["status"] == status == row["body"]["status"]
    assert row["body"]["steady_minutes"] is None and row["body"]["band"] == []


def test_not_1hz_and_not_chest_strap_rows_read_no_records(store, monkeypatch) -> None:
    smart = _session(7, recording_interval="smart", hr_source="chest_strap")
    wrist = _session(8, recording_interval="1hz", hr_source="wrist_ppg")
    for session in (smart, wrist):
        _persist(store, session)
    # Spy only after seeding: the persist-time calls are not what this counts.
    real = db.read_session_feature_inputs
    reads: list[str] = []

    def spy(conn, session_id):
        reads.append(session_id)
        return real(conn, session_id)

    monkeypatch.setattr(db, "read_session_feature_inputs", spy)
    assert db.recompute_session_response(store, smart.session_id)["status"] == "not_1hz"
    assert db.recompute_session_response(store, wrist.session_id)["status"] == "not_chest_strap"
    assert reads == []
    assert _row(smart.session_id)["status"] == "not_1hz"
    assert _row(wrist.session_id)["status"] == "not_chest_strap"


# --- the delete and the duplicate --------------------------------------------------------------------


def test_deleting_the_session_deletes_its_row() -> None:
    with TestClient(app) as client:
        session_id = _upload(client)
        assert _row(session_id) is not None
        assert client.delete(f"/sessions/{session_id}").status_code == 204
    assert _rows() == []


def test_a_duplicate_upload_is_still_refused_and_writes_no_second_row() -> None:
    with TestClient(app) as client:
        session_id = _upload(client)
        before = _rows()
        again = client.post("/sessions", files={"file": (STRAP_RUN, (FIXTURES / STRAP_RUN).read_bytes())})
    assert again.status_code == 409, again.text
    assert _rows() == before and [row["session_id"] for row in before] == [session_id]


# --- the recompute --------------------------------------------------------------------------------------


def test_recompute_replaces_the_row() -> None:
    with TestClient(app) as client:
        session_id = _upload(client)
    saved = _row(session_id)
    conn = db.get_connection()
    try:
        with conn:
            conn.execute(
                "UPDATE session_response SET rules_version = 0, status = 'not_1hz', body = '{}' WHERE session_id = ?",
                (session_id,),
            )
        assert _row(session_id)["rules_version"] == 0
        body = db.recompute_session_response(conn, session_id)
        assert not conn.in_transaction
    finally:
        conn.close()
    assert body == saved["body"]
    assert _row(session_id) == saved
    assert len(_rows()) == 1


def test_recompute_of_a_session_with_no_row_inserts_it(store, monkeypatch) -> None:
    monkeypatch.setattr(db, "_session_response_body", _raise)
    session = _session(9)
    _persist(store, session)
    assert _row(session.session_id) is None
    monkeypatch.undo()
    assert db.recompute_session_response(store, session.session_id)["status"] == "not_1hz"
    assert _row(session.session_id)["status"] == "not_1hz"


def test_a_failed_recompute_leaves_the_old_row(store, monkeypatch) -> None:
    session = _session(10)
    _persist(store, session)
    before = _row(session.session_id)
    monkeypatch.setattr(db, "_session_response_body", _raise)
    with pytest.raises(RuntimeError, match="summary exploded"):
        db.recompute_session_response(store, session.session_id)
    assert not store.in_transaction
    assert _row(session.session_id) == before


def test_recompute_of_a_missing_session_returns_none(store) -> None:
    assert db.recompute_session_response(store, "no-such-session") is None
    assert not store.in_transaction
    assert _rows() == []


def test_recompute_of_a_non_running_session_raises_not_running(store) -> None:
    session = _session(11, sport="other")
    _persist(store, session)
    with pytest.raises(db.SessionNotRunning):
        db.recompute_session_response(store, session.session_id)
    assert not store.in_transaction
    assert _rows() == []


# --- the range read ------------------------------------------------------------------------------------


def test_the_range_read_returns_running_sessions_with_their_rows_or_none(store, monkeypatch) -> None:
    before = _session(1, start_time="2026-10-31T23:59:59+00:00")
    first = _session(2, start_time="2026-11-01T00:00:00+00:00")
    ride = _session(3, sport="other", start_time="2026-11-03T07:00:00+00:00")
    unsaved = _session(4, start_time="2026-11-04T07:00:00+00:00")
    last = _session(5, start_time="2026-11-07T23:59:59+00:00", recording_interval="1hz", hr_source="wrist_ppg")
    after = _session(6, start_time="2026-11-08T00:00:00+00:00")
    for session in (before, first, ride, last, after):
        _persist(store, session)
    monkeypatch.setattr(db, "_session_response_body", _raise)
    _persist(store, unsaved)

    got = db.list_session_response_inputs(store, "2026-11-01T00:00:00+00:00", "2026-11-07T23:59:59+00:00")
    print(got)
    assert [(s["session_id"], s["start_time"]) for s in got] == [
        (first.session_id, first.start_time),
        (unsaved.session_id, unsaved.start_time),
        (last.session_id, last.start_time),
    ]
    assert got[0]["body"]["status"] == "not_1hz"
    assert got[1]["body"] is None
    assert got[2]["body"]["status"] == "not_chest_strap"
    assert all(set(s) == {"session_id", "start_time", "body"} for s in got)
    assert db.list_session_response_inputs(store, "2026-12-01T00:00:00+00:00", "2026-12-07T00:00:00+00:00") == []
