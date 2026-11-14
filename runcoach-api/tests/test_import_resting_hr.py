"""An archive import reads the held monitoring files and stores their daily resting heart rate.

F036 AC12 and the import half of AC13 (reference section 6, "Import" and "Another profile's
archive"; section 4, the shared write). The job holds the ``monitoring_b`` files of the scan,
processes the activities as before, then decodes each held file in archive order and stores its
readings with ``db.persist_resting_hr``, the call the upload makes.

How the tests are built:

- **Every archive is built here**, from the trimmed fixtures of ``tests/fixtures/monitoring/``,
  from ``sample_run`` and from hand-built files with a made-up watch
  (``tests/support/monitoring_fit.py``). No test reads an export, and no value read from a
  fixture is typed here: the expected rows come from the pinned table of
  ``test_daily_resting_hr_rule.py``.
- **The AC12 archive.** One inner archive under the athlete's own folder holds, in this order:
  two files for one day of one watch (the settled one first), two watches' files for another
  day, two files with no usable reading, a copy of the first file cut just after its first
  reading, and one run. A second inner archive under a folder named like another profile's
  (``-TEST``, a suffix no export carries) holds one hand-built file whose reading is for
  2030-01-01.
- **Temporary stores.** A job runs on the per-test data directory of ``conftest.py``, handed to
  ``job.run_job`` by path; a second store, where a test compares two, is a directory under
  ``tmp_path``.
- **Faults are made at the seams the job calls through its modules**: ``fit_parser.decode``,
  ``daily_resting_hr.day_readings`` and ``db.persist_resting_hr`` are replaced on their modules,
  which is how the job reaches them. A stop of the process is ``_ApiStopped``, a
  ``BaseException`` the job's per-file handler does not catch.
- **What another connection sees** is read on a second connection to the same store, opened
  where the test looks.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import io
import json
import shutil
import sqlite3
import sys
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api.imports import job
from runcoach_api.ingestion import daily_resting_hr, fit_parser, pipeline
from runcoach_api.ingestion.exceptions import FitParseFailure, http_status_detail
from runcoach_api.main import app

TESTS = Path(__file__).parent
SUPPORT = TESTS / "support"
MONITORING = TESTS / "fixtures" / "monitoring"


def _load(name: str, path: Path | None = None):
    """``tests/`` is not a package (importlib mode), so a sibling module loads from its path."""
    spec = importlib.util.spec_from_file_location(name, path or SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a dataclass looks its module up by name
    spec.loader.exec_module(module)
    return module


IA = _load("import_archive")
MF = _load("monitoring_fit")
SA = _load("strava_archive")
trim = _load("trim_fit_monitoring")
# The rule's test module, for its pinned table only; none of its tests is collected here.
rule_pins = _load("daily_resting_hr_rule_pins", TESTS / "test_daily_resting_hr_rule.py")

UTC_ZONE = ZoneInfo("UTC")
DRAIN_TIMEOUT_S = 60.0
LOWERED_TIMEOUT_S = 0.2
LOCKED_ATTEMPT_BOUND_S = 2.0
FILE_TYPE_MONITORING_B = 32

# The athlete's own archive folder, and a folder named like another profile's.
OWN = "DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip"
OWN_2 = "DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part2.zip"
OTHER = "DI_CONNECT/DI-Connect-Uploaded-Files-TEST/UploadedFiles_0-_Part1.zip"

SETTLED = "rhr_fr235_settled"
DAYTIME = "rhr_fr235_daytime"
WATCH_A = "rhr_two_watches_fr945"
WATCH_B = "rhr_two_watches_fr235"
READING_FILES = (SETTLED, DAYTIME, WATCH_A, WATCH_B)
NO_READING_FILES = ("rhr_no_day_value", "rhr_strap_no_reading")
TRUNCATED = "truncated.fit"
RUN = "run.fit"
OTHER_FILE = "other.fit"
OTHER_DAY = "2030-01-01"

FOUR_ZEROS = {"files": 0, "days_stored": 0, "days_updated": 0, "days_unchanged": 0}
AC12_RESTING_HR = {"files": 4, "days_stored": 3, "days_updated": 0, "days_unchanged": 1}


class _ApiStopped(BaseException):
    """Stands in for the process ending under the daemon worker."""


@pytest.fixture(autouse=True)
def _drain_workers():
    yield
    assert job.wait_idle(DRAIN_TIMEOUT_S), "an import worker outlived its test"


# --- the files ------------------------------------------------------------------------------


def _fit(name: str) -> bytes:
    return (MONITORING / f"{name}.fit").read_bytes()


def _entry(name: str) -> tuple[str, bytes]:
    return f"{name}.fit", _fit(name)


def _truncated() -> bytes:
    """The settled file cut just after its first resting heart rate message."""
    raw = _fit(SETTLED)
    cut = trim.first_reading_end(raw)
    assert 0 < cut < len(raw)
    return raw[:cut]


def _built(n: int, day: int = 1) -> bytes:
    """A hand-built file of a made-up watch with one reading for the ``day`` of January 2030."""
    stamp = datetime(2030, 1, day, 8, tzinfo=UTC)
    return MF.monitoring_file(
        1000 + n,
        1,
        datetime(2030, 1, day, tzinfo=UTC),
        [MF.MonitoringInfo(stamp, stamp), MF.Reading(stamp, 50 + n, 50 + n)],
    )


def _days(raw: bytes) -> list[str]:
    """The days the rule reads from ``raw``, decoded here and not by the job."""
    return [reading.day.isoformat() for reading in daily_resting_hr.day_readings(fit_parser.decode(raw))]


def _no_reading(n: int = 0) -> bytes:
    """A bare ``monitoring_b`` file: a ``file_id`` and nothing else. ``n`` makes its bytes distinct."""
    return IA.minimal_fit(FILE_TYPE_MONITORING_B, time_created=IA.MINIMAL_TIME_CREATED + n)


def _zip(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buffer.getvalue()


def _archive(tmp_path: Path, entries: list[tuple[str, bytes]], name: str = "export.zip") -> Path:
    """An outer zip of ``entries`` under ``tmp_path/archives``."""
    folder = tmp_path / "archives"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_bytes(_zip(entries))
    return path


def _own_inner() -> list[tuple[str, bytes]]:
    return [
        *(_entry(name) for name in READING_FILES),
        *(_entry(name) for name in NO_READING_FILES),
        (TRUNCATED, _truncated()),
        (RUN, IA._fixture("sample_run")),
    ]


def _ac12_archive(tmp_path: Path, name: str = "export.zip") -> Path:
    return _archive(tmp_path, [(OWN, _zip(_own_inner())), (OTHER, _zip([(OTHER_FILE, _built(1))]))], name)


def _label(inner: str, outer: str = OWN) -> str:
    return f"{outer}!{inner}"


# --- the store and the job ------------------------------------------------------------------


def _connect(data_dir: Path) -> sqlite3.Connection:
    conn = db.get_connection(data_dir)
    db.init_schema(conn)
    return conn


def _create(data_dir: Path, archive: Path) -> str:
    """A ``queued`` job whose archive sits at ``job.archive_path``."""
    conn = _connect(data_dir)
    try:
        import_id = job.create_job(conn, archive.name, archive.stat().st_size)
    finally:
        conn.close()
    target = job.archive_path(data_dir, import_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(archive, target)
    return import_id


def _report(data_dir: Path, import_id: str) -> dict:
    conn = db.get_connection(data_dir)
    try:
        report = job.read_import(conn, import_id)
    finally:
        conn.close()
    assert report is not None
    return report


def _run(data_dir: Path, import_id: str) -> dict:
    job.run_job(import_id, data_dir, [], UTC_ZONE)
    return _report(data_dir, import_id)


def _import(data_dir: Path, archive: Path) -> dict:
    report = _run(data_dir, _create(data_dir, archive))
    assert report["status"] == "completed", report["error"]
    assert not job.job_dir(data_dir, report["import_id"]).exists()
    return report


def _table(data_dir: Path) -> list[dict]:
    conn = db.get_connection(data_dir)
    try:
        return db.list_resting_hr(conn)
    finally:
        conn.close()


def _job_row(data_dir: Path, import_id: str) -> dict:
    """The job's row and the table's size as a connection opened now reads them."""
    conn = db.get_connection(data_dir)
    try:
        row = conn.execute(
            "SELECT status, activities_total, activities_processed, monitoring_files_total,"
            " monitoring_files_processed, counts FROM imports WHERE import_id = ?",
            (import_id,),
        ).fetchone()
        rows = conn.execute("SELECT COUNT(*) FROM daily_resting_hr").fetchone()[0]
        report_rows = conn.execute(
            "SELECT COUNT(*) FROM import_files WHERE import_id = ?", (import_id,)
        ).fetchone()[0]
    finally:
        conn.close()
    return {
        "status": row["status"],
        "activities": (row["activities_total"], row["activities_processed"]),
        "monitoring": (row["monitoring_files_total"], row["monitoring_files_processed"]),
        "counts": json.loads(row["counts"]),
        "rows": rows,
        "report_rows": report_rows,
    }


def as_row(reading) -> dict:
    """A reading of the pinned table as the dict ``list_resting_hr`` gives for its row."""
    created = reading.file_time_created
    return {
        "day": reading.day.isoformat(),
        "watch_serial": reading.watch_serial,
        "watch": reading.watch,
        "state": reading.state,
        "garmin_day_bpm": reading.garmin_day_bpm,
        "garmin_7day_avg_bpm": reading.garmin_7day_avg_bpm,
        "reading_time": reading.reading_time.astimezone(UTC).isoformat(),
        "utc_offset_s": reading.utc_offset_s,
        "file_time_created": None if created is None else created.astimezone(UTC).isoformat(),
    }


def _pinned(name: str):
    (reading,) = rule_pins.EXPECTED[name]
    return reading


def _rows_of(*names: str) -> list[dict]:
    """The rows of the pinned readings of ``names``, in the table's order."""
    rows = [as_row(_pinned(name)) for name in names]
    return sorted(rows, key=lambda row: (row["day"], row["watch_serial"]))


def _full_table() -> list[dict]:
    """What the four reading files leave: the settled reading of the first day, both watches of the second."""
    settled, daytime = _pinned(SETTLED), _pinned(DAYTIME)
    # The premise of "three stored, one unchanged": one day and one watch, the first file settled.
    assert (settled.day, settled.watch_serial) == (daytime.day, daytime.watch_serial)
    assert (settled.state, daytime.state) == ("settled", "not_final")
    assert _pinned(WATCH_A).day == _pinned(WATCH_B).day != settled.day
    assert _pinned(WATCH_A).watch_serial != _pinned(WATCH_B).watch_serial
    return _rows_of(SETTLED, WATCH_A, WATCH_B)


def _failed_rows(report: dict) -> list[dict]:
    return [row for row in report["files"] if row["outcome"] == "failed"]


# --- AC12: the archive of the criterion -----------------------------------------------------


def test_the_ac12_archive_counts(isolated_data_dir: Path, tmp_path: Path) -> None:
    """Four files gave a reading: three days stored, and the daytime file of a day whose settled
    reading came first changed nothing. The table holds the three pinned rows."""
    report = _import(isolated_data_dir, _ac12_archive(tmp_path))

    print(f"  resting_hr: {report['counts']['resting_hr']}")
    assert report["counts"]["resting_hr"] == AC12_RESTING_HR
    assert report["counts"]["failed"] == 1
    assert report["counts"]["stored"] == 1
    table = _table(isolated_data_dir)
    assert len(table) == 3
    assert table == _full_table()


def test_no_row_has_the_other_profiles_day(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file under the other profile's folder reads as 2030-01-01, and no row has that day:
    its bytes never reach the decoder. The same bytes under the athlete's own folder are stored."""
    other = _built(1)
    assert _days(other) == [OTHER_DAY]
    decoded: list[bytes] = []
    real = fit_parser.decode

    def spy(raw: bytes):
        decoded.append(raw)
        return real(raw)

    monkeypatch.setattr(fit_parser, "decode", spy)
    _import(isolated_data_dir, _ac12_archive(tmp_path))

    assert OTHER_DAY not in [row["day"] for row in _table(isolated_data_dir)]
    assert other not in decoded
    # The spy saw the job's decodes: every held file of the athlete's own archive went through it.
    held = [data for name, data in _own_inner() if name != RUN]
    assert [raw for raw in decoded if raw in held] == held

    # The control: under the athlete's own folder the same file is read and its day stored.
    control = tmp_path / "control"
    report = _import(control, _archive(tmp_path, [(OWN, _zip([(OTHER_FILE, other)]))], "control.zip"))
    assert report["counts"]["resting_hr"] == {**FOUR_ZEROS, "files": 1, "days_stored": 1}
    assert [row["day"] for row in _table(control)] == [OTHER_DAY]


def test_non_activity_monitoring_b_counts_the_no_reading_files_and_the_file_not_read(
    isolated_data_dir: Path, tmp_path: Path
) -> None:
    """Three: the two files read that held no usable reading, and the other profile's file,
    counted by the scan and not read. Each part is shown by an archive holding it alone."""
    report = _import(isolated_data_dir, _ac12_archive(tmp_path))
    assert report["counts"]["non_activity"] == {"monitoring_b": 3}

    own_only = _import(tmp_path / "own", _archive(tmp_path, [(OWN, _zip(_own_inner()))], "own.zip"))
    assert own_only["counts"]["non_activity"] == {"monitoring_b": 2}
    assert own_only["counts"]["resting_hr"] == AC12_RESTING_HR
    other_only = _import(
        tmp_path / "other", _archive(tmp_path, [(OTHER, _zip([(OTHER_FILE, _built(1))]))], "other.zip")
    )
    assert other_only["counts"]["non_activity"] == {"monitoring_b": 1}


def test_the_truncated_file_is_the_only_monitoring_report_row(isolated_data_dir: Path, tmp_path: Path) -> None:
    """One ``failed`` row, the cut file's, after the run's row, with the status and the detail the
    upload answers for the same bytes. No file that was read, or not read, has a row."""
    with pytest.raises(FitParseFailure) as refused:
        fit_parser.decode(_truncated())
    status, detail = http_status_detail(refused.value)
    assert status == 400

    report = _import(isolated_data_dir, _ac12_archive(tmp_path))

    assert [(row["seq"], row["entry"], row["outcome"]) for row in report["files"]] == [
        (1, _label(RUN), "stored"),
        (2, _label(TRUNCATED), "failed"),
    ]
    failed = report["files"][1]
    assert (failed["status"], failed["detail"]) == (status, detail)
    assert failed["time_created"] is None
    assert [failed[key] for key in ("session_id", "sport", "activity_tag", "quality_flags")] == [None] * 4
    assert failed["strava_activity_id"] is None


def _session_facts(data_dir: Path) -> dict:
    conn = db.get_connection(data_dir)
    try:
        sessions = [
            tuple(row)
            for row in conn.execute(
                "SELECT start_time, sport, activity_tag, source_device, summary, import_id FROM sessions"
            )
        ]
        sizes = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("sessions", "records", "rr_intervals", "quarantine_sidecar", "session_loads")
        }
    finally:
        conn.close()
    return {"sessions": sessions, "sizes": sizes}


def test_the_run_is_stored_as_before(isolated_data_dir: Path, tmp_path: Path) -> None:
    """The run of the AC12 archive is stored as it is from an archive holding the run alone: the
    same report row, the same session and the same number of rows in every session table."""
    report = _import(isolated_data_dir, _ac12_archive(tmp_path))
    alone_dir = tmp_path / "run-only"
    alone = _import(alone_dir, _archive(tmp_path, [(OWN, _zip([(RUN, IA._fixture("sample_run"))]))], "run.zip"))

    def row_facts(body: dict) -> dict:
        (row,) = [row for row in body["files"] if row["entry"] == _label(RUN)]
        assert row["session_id"] is not None
        return {key: value for key, value in row.items() if key != "session_id"}

    assert row_facts(report) == row_facts(alone)
    assert row_facts(report)["outcome"] == "stored" and row_facts(report)["seq"] == 1
    here, there = _session_facts(isolated_data_dir), _session_facts(alone_dir)
    assert here["sizes"] == there["sizes"] and here["sizes"]["sessions"] == 1
    assert [facts[:5] for facts in here["sessions"]] == [facts[:5] for facts in there["sessions"]]
    assert [facts[5] for facts in here["sessions"]] == [report["import_id"]]
    for key in ("stored", "already_stored", "replaced", "no_night", "skipped_sport", "not_fit"):
        assert report["counts"][key] == alone["counts"][key], key
    assert alone["counts"]["resting_hr"] == FOUR_ZEROS
    assert alone["progress"]["monitoring_files_total"] == alone["progress"]["monitoring_files_processed"] == 0


def test_both_monitoring_progress_fields_are_seven(isolated_data_dir: Path, tmp_path: Path) -> None:
    """Seven files were held and read: the four with a reading, the two without and the cut one.
    The other profile's file is screened by the scan and is not among them."""
    report = _import(isolated_data_dir, _ac12_archive(tmp_path))

    print(f"  progress: {report['progress']}")
    assert report["progress"] == {
        "fit_files_scanned": 9,
        "activities_total": 1,
        "activities_processed": 1,
        "monitoring_files_total": 7,
        "monitoring_files_processed": 7,
    }


def test_a_second_import_stores_nothing_and_leaves_equal_rows(isolated_data_dir: Path, tmp_path: Path) -> None:
    archive = _ac12_archive(tmp_path)
    _import(isolated_data_dir, archive)
    first = _table(isolated_data_dir)

    second = _import(isolated_data_dir, archive)

    print(f"  second resting_hr: {second['counts']['resting_hr']}")
    assert second["counts"]["resting_hr"] == {"files": 4, "days_stored": 0, "days_updated": 0, "days_unchanged": 4}
    assert _table(isolated_data_dir) == first == _full_table()
    assert second["counts"]["non_activity"] == {"monitoring_b": 3}
    assert (second["counts"]["stored"], second["counts"]["already_stored"], second["counts"]["failed"]) == (0, 1, 1)
    assert second["progress"]["monitoring_files_total"] == second["progress"]["monitoring_files_processed"] == 7


def test_the_total_is_known_when_the_scan_ends_and_no_row_is_written_before(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the first activity is about to be stored the job reads ``running`` with the total at
    seven, nothing processed and the table empty. Read after each write of the job's own row, no
    state has ``running`` without the total, and no row is stored while the job scans."""
    import_id = _create(isolated_data_dir, _ac12_archive(tmp_path))
    at_the_first_activity: list[dict] = []
    real_ingest = pipeline.ingest_fit_bytes

    def watching(raw, **kwargs):
        at_the_first_activity.append(_job_row(isolated_data_dir, import_id))
        return real_ingest(raw, **kwargs)

    after_each_update: list[dict] = []
    real_update = job._Job.update

    def recording(self, sql, params):
        real_update(self, sql, params)
        after_each_update.append(_job_row(isolated_data_dir, import_id))

    monkeypatch.setattr(job.pipeline, "ingest_fit_bytes", watching)
    monkeypatch.setattr(job._Job, "update", recording)
    report = _run(isolated_data_dir, import_id)
    assert report["status"] == "completed", report["error"]

    assert [(seen["status"], seen["monitoring"], seen["rows"]) for seen in at_the_first_activity] == [
        ("running", (7, 0), 0)
    ]
    # The job's own row is written three times through ``update``: the scan's start, the scan's
    # end and the terminal status. The monitoring progress is written beside the rows instead.
    statuses = [seen["status"] for seen in after_each_update]
    assert statuses == ["scanning", "running", "completed"], statuses
    scanning, running = after_each_update[:2]
    assert scanning["rows"] == 0 and scanning["monitoring"] == (0, 0)
    assert (running["monitoring"], running["rows"], running["activities"]) == ((7, 0), 0, (1, 0))
    assert running["counts"]["resting_hr"] == FOUR_ZEROS


def test_activities_total_and_processed_exclude_monitoring_files(isolated_data_dir: Path, tmp_path: Path) -> None:
    """Seven monitoring files beside one run: the activity numbers are the run's alone. With no
    activity at all they are 0 and 0, and the job completes with the monitoring numbers equal."""
    report = _import(isolated_data_dir, _ac12_archive(tmp_path))
    assert (report["progress"]["activities_total"], report["progress"]["activities_processed"]) == (1, 1)

    inner = [entry for entry in _own_inner() if entry[0] != RUN]
    only = _import(tmp_path / "only", _archive(tmp_path, [(OWN, _zip(inner))], "monitoring.zip"))
    assert only["progress"] == {
        "fit_files_scanned": 7,
        "activities_total": 0,
        "activities_processed": 0,
        "monitoring_files_total": 7,
        "monitoring_files_processed": 7,
    }
    assert only["counts"]["resting_hr"] == AC12_RESTING_HR
    assert [(row["seq"], row["outcome"]) for row in only["files"]] == [(1, "failed")]


def test_a_failed_monitoring_row_does_not_move_activities_processed(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two cut files beside one run: their rows are 2 and 3, after the run's, and the activity
    progress stays at 1 of 1. Each row is committed with the monitoring progress it moves: a
    second connection sees neither while the row is being written."""
    cut = _truncated()
    inner = [("first_cut.fit", cut), (RUN, IA._fixture("sample_run")), ("second_cut.fit", cut + b"")]
    import_id = _create(isolated_data_dir, _archive(tmp_path, [(OWN, _zip(inner))]))
    during: list[dict] = []
    real_insert = job._insert_file_row

    def watching(conn, an_import_id, row):
        real_insert(conn, an_import_id, row)
        if row.outcome == "failed":
            during.append(_job_row(isolated_data_dir, import_id))

    monkeypatch.setattr(job, "_insert_file_row", watching)
    report = _run(isolated_data_dir, import_id)
    assert report["status"] == "completed", report["error"]

    assert [(row["seq"], row["entry"], row["outcome"]) for row in report["files"]] == [
        (1, _label(RUN), "stored"),
        (2, _label("first_cut.fit"), "failed"),
        (3, _label("second_cut.fit"), "failed"),
    ]
    assert report["progress"] == {
        "fit_files_scanned": 3,
        "activities_total": 1,
        "activities_processed": 1,
        "monitoring_files_total": 2,
        "monitoring_files_processed": 2,
    }
    assert report["counts"]["failed"] == 2
    # While each failed row is written and not yet committed, another connection reads the state
    # before it: the report rows and the progress of the files already done.
    assert [(seen["report_rows"], seen["monitoring"], seen["counts"]["failed"]) for seen in during] == [
        (1, (2, 0), 0),
        (2, (2, 1), 1),
    ]
    assert [seen["activities"] for seen in during] == [(1, 1), (1, 1)]


def test_a_job_stopped_part_way_keeps_its_rows_and_a_second_import_completes_them(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process ends at the third held file. The job is left ``running`` with the rows of the
    first two files and their progress; its work directory is still there. Startup recovery marks
    it ``interrupted`` and removes the directory, and a second import of the archive stores the
    day that was missing."""
    order = (SETTLED, WATCH_A, WATCH_B, DAYTIME)
    archive = _archive(tmp_path, [(OWN, _zip([_entry(name) for name in order]))])
    third = _fit(order[2])
    real = fit_parser.decode
    armed = [True]

    def stopping(raw: bytes):
        if armed[0] and raw == third:
            raise _ApiStopped()
        return real(raw)

    monkeypatch.setattr(fit_parser, "decode", stopping)
    stopped = _create(isolated_data_dir, archive)
    with pytest.raises(_ApiStopped):
        job.run_job(stopped, isolated_data_dir, [], UTC_ZONE)

    left = _report(isolated_data_dir, stopped)
    assert (left["status"], left["finished_at"]) == ("running", None)
    assert left["progress"]["monitoring_files_total"] == 4
    assert left["progress"]["monitoring_files_processed"] == 2
    assert left["counts"]["resting_hr"] == {**FOUR_ZEROS, "files": 2, "days_stored": 2}
    assert _table(isolated_data_dir) == _rows_of(SETTLED, WATCH_A)
    assert job.job_dir(isolated_data_dir, stopped).is_dir()

    conn = db.get_connection(isolated_data_dir)
    try:
        assert job.recover_at_startup(conn, isolated_data_dir) == [stopped]
    finally:
        conn.close()
    recovered = _report(isolated_data_dir, stopped)
    assert recovered["status"] == "interrupted" and recovered["finished_at"] is not None
    assert not job.job_dir(isolated_data_dir, stopped).exists()
    assert _table(isolated_data_dir) == _rows_of(SETTLED, WATCH_A)
    assert recovered["counts"]["resting_hr"] == left["counts"]["resting_hr"]

    armed[0] = False
    second = _import(isolated_data_dir, archive)
    assert second["counts"]["resting_hr"] == {"files": 4, "days_stored": 1, "days_updated": 0, "days_unchanged": 3}
    assert _table(isolated_data_dir) == _full_table()


def test_the_import_and_the_upload_store_equal_rows(isolated_data_dir: Path, tmp_path: Path) -> None:
    """The four reading files, imported into one store and posted one by one to another, in the
    same order, leave equal tables."""
    import_store = tmp_path / "import-store"
    archive = _archive(tmp_path, [(OWN, _zip([_entry(name) for name in READING_FILES]))])
    report = _import(import_store, archive)
    assert report["counts"]["resting_hr"] == AC12_RESTING_HR

    with TestClient(app) as client:
        for name in READING_FILES:
            response = client.post("/sessions", files={"file": (f"{name}.fit", _fit(name))})
            assert response.status_code == 200, (name, response.status_code)
            assert response.json()["resting_hr"] is True

    uploaded = _table(isolated_data_dir)
    assert len(uploaded) == 3
    assert _table(import_store) == uploaded == _full_table()


def test_a_report_stored_before_serves_four_zeros_and_zero_progress(isolated_data_dir: Path, tmp_path: Path) -> None:
    """A job stored before the counts and the two columns existed holds ``counts`` without
    ``resting_hr`` and null in both columns: it is served with the four zeros and 0 and 0, by the
    reader and by both routes."""
    report = _import(isolated_data_dir, _ac12_archive(tmp_path))
    import_id = report["import_id"]
    old_counts = {key: value for key, value in report["counts"].items() if key != "resting_hr"}
    conn = db.get_connection(isolated_data_dir)
    try:
        with conn:
            conn.execute(
                "UPDATE imports SET counts = ?, monitoring_files_total = NULL, monitoring_files_processed = NULL"
                " WHERE import_id = ?",
                (json.dumps(old_counts), import_id),
            )
        stored = conn.execute(
            "SELECT counts, monitoring_files_total, monitoring_files_processed FROM imports WHERE import_id = ?",
            (import_id,),
        ).fetchone()
    finally:
        conn.close()
    assert "resting_hr" not in json.loads(stored["counts"])
    assert (stored["monitoring_files_total"], stored["monitoring_files_processed"]) == (None, None)

    read = _report(isolated_data_dir, import_id)
    with TestClient(app) as client:
        one = client.get(f"/imports/{import_id}")
        page = client.get("/imports")
    assert one.status_code == 200 and page.status_code == 200
    (listed,) = page.json()["items"]
    for label, body in (("read_import", read), ("getImport", one.json()), ("listImports", listed)):
        assert body["counts"]["resting_hr"] == FOUR_ZEROS, label
        assert body["progress"]["monitoring_files_total"] == 0, label
        assert body["progress"]["monitoring_files_processed"] == 0, label
        # The rest of the stored report is served as it was.
        assert body["counts"]["non_activity"] == {"monitoring_b": 3}, label
        assert body["progress"]["activities_processed"] == 1, label


def test_a_strava_job_serves_four_zeros_and_zero_progress(isolated_data_dir: Path, tmp_path: Path) -> None:
    """A Strava import reads no monitoring file: its stored ``counts`` carry the four zeros and
    its progress serves 0 and 0."""
    path = SA.case_zip(tmp_path / "strava.zip", [SA.by_key("not_running")])
    with TestClient(app) as client:
        with path.open("rb") as fh:
            started = client.post("/imports", files={"file": (path.name, fh, "application/zip")})
        assert started.status_code == 202, started.status_code
        assert job.wait_idle(DRAIN_TIMEOUT_S)
        body = client.get(f"/imports/{started.json()['import_id']}").json()

    assert (body["source"], body["status"]) == ("strava", "completed"), body["error"]
    assert body["counts"]["strava"]["not_running"] == 1
    assert body["counts"]["resting_hr"] == FOUR_ZEROS
    assert body["progress"]["monitoring_files_total"] == 0
    assert body["progress"]["monitoring_files_processed"] == 0
    # The 202 body, written before the worker ran, says the same.
    assert started.json()["counts"]["resting_hr"] == FOUR_ZEROS
    assert started.json()["progress"]["monitoring_files_total"] == 0
    assert _job_row(isolated_data_dir, body["import_id"])["counts"]["resting_hr"] == FOUR_ZEROS
    assert _table(isolated_data_dir) == []


def _import_columns(conn: sqlite3.Connection) -> dict[str, str]:
    return {row["name"]: row["type"] for row in conn.execute("PRAGMA table_info(imports)")}


def test_a_store_made_before_gains_the_two_columns(isolated_data_dir: Path, tmp_path: Path) -> None:
    """A store whose ``imports`` table has neither column, holding a job: opening it adds both as
    INTEGER, null on the old job, which is served 0 and 0; and an import then runs on it."""
    new = ("monitoring_files_total", "monitoring_files_processed")
    conn = _connect(isolated_data_dir)
    try:
        today = list(_import_columns(conn))
        assert all(_import_columns(conn).get(column) == "INTEGER" for column in new)
        # The table as it was created before the two columns, written out: every other column of
        # today's table, in its order.
        conn.executescript(
            "DROP TABLE imports;"
            " CREATE TABLE imports (import_id TEXT PRIMARY KEY, archive_name TEXT, archive_bytes INTEGER,"
            " status TEXT NOT NULL, error TEXT, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,"
            " fit_files_scanned INTEGER, activities_total INTEGER, activities_processed INTEGER, counts TEXT,"
            " source TEXT, load_changes TEXT);"
        )
        assert list(_import_columns(conn)) == [column for column in today if column not in new]
        with conn:
            conn.execute(
                "INSERT INTO imports (import_id, archive_name, archive_bytes, status, created_at,"
                " fit_files_scanned, activities_total, activities_processed, counts)"
                " VALUES ('old-job', 'old.zip', 1, 'completed', '2030-01-01T00:00:00+00:00', 2, 1, 1, NULL)"
            )

        db.init_schema(conn)

        columns = _import_columns(conn)
        assert [columns.get(column) for column in new] == ["INTEGER", "INTEGER"]
        old = conn.execute("SELECT * FROM imports WHERE import_id = 'old-job'").fetchone()
        assert (old["monitoring_files_total"], old["monitoring_files_processed"]) == (None, None)
    finally:
        conn.close()

    served = _report(isolated_data_dir, "old-job")
    assert served["progress"] == {
        "fit_files_scanned": 2,
        "activities_total": 1,
        "activities_processed": 1,
        "monitoring_files_total": 0,
        "monitoring_files_processed": 0,
    }
    assert served["counts"]["resting_hr"] == FOUR_ZEROS

    report = _import(isolated_data_dir, _ac12_archive(tmp_path))
    assert report["counts"]["resting_hr"] == AC12_RESTING_HR
    assert report["progress"]["monitoring_files_processed"] == 7


# --- the probe table ------------------------------------------------------------------------


def test_the_truncated_file_first_fails_alone_and_the_other_counts_are_unchanged(
    isolated_data_dir: Path, tmp_path: Path
) -> None:
    inner = _own_inner()
    cut_first = [entry for entry in inner if entry[0] == TRUNCATED] + [entry for entry in inner if entry[0] != TRUNCATED]
    assert [name for name, _ in cut_first][0] == TRUNCATED and len(cut_first) == len(inner)
    usual = _import(tmp_path / "usual", _ac12_archive(tmp_path, "usual.zip"))

    report = _import(
        isolated_data_dir,
        _archive(tmp_path, [(OWN, _zip(cut_first)), (OTHER, _zip([(OTHER_FILE, _built(1))]))]),
    )

    assert report["counts"] == usual["counts"]
    assert report["counts"]["failed"] == 1
    assert report["progress"] == usual["progress"]
    assert [(row["seq"], row["entry"]) for row in _failed_rows(report)] == [(2, _label(TRUNCATED))]
    assert _table(isolated_data_dir) == _full_table()


def test_the_other_profiles_inner_archive_alone_is_counted_and_not_read(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An outer zip holding only the inner archive under the suffixed folder: nothing is held,
    nothing is decoded, the file is counted and no row is written."""
    calls: list[bytes] = []
    real = fit_parser.decode

    def spy(raw: bytes):
        calls.append(raw)
        return real(raw)

    monkeypatch.setattr(fit_parser, "decode", spy)
    report = _import(isolated_data_dir, _archive(tmp_path, [(OTHER, _zip([(OTHER_FILE, _built(1))]))]))

    assert calls == []
    assert report["progress"] == {
        "fit_files_scanned": 1,
        "activities_total": 0,
        "activities_processed": 0,
        "monitoring_files_total": 0,
        "monitoring_files_processed": 0,
    }
    assert report["counts"]["non_activity"] == {"monitoring_b": 1}
    assert report["counts"]["resting_hr"] == FOUR_ZEROS
    assert report["files"] == []
    assert _table(isolated_data_dir) == []


def test_a_loose_reading_file_at_the_outer_root_is_read_and_stored(isolated_data_dir: Path, tmp_path: Path) -> None:
    """A file under no folder of another profile is the athlete's, wherever it sits: loose at the
    outer zip's root it is read and its day stored."""
    loose = _built(2, day=3)
    assert _days(loose) == ["2030-01-03"]

    report = _import(isolated_data_dir, _archive(tmp_path, [("loose_reading.fit", loose)]))

    assert report["counts"]["resting_hr"] == {**FOUR_ZEROS, "files": 1, "days_stored": 1}
    assert report["progress"]["monitoring_files_total"] == report["progress"]["monitoring_files_processed"] == 1
    assert [row["day"] for row in _table(isolated_data_dir)] == ["2030-01-03"]
    assert report["counts"]["non_activity"] == {}


def test_two_inner_archives_holding_the_same_file_store_its_day_once(isolated_data_dir: Path, tmp_path: Path) -> None:
    inner = _zip([_entry(SETTLED)])
    report = _import(isolated_data_dir, _archive(tmp_path, [(OWN, inner), (OWN_2, inner)]))

    assert report["counts"]["resting_hr"] == {"files": 2, "days_stored": 1, "days_updated": 0, "days_unchanged": 1}
    assert report["progress"]["monitoring_files_total"] == report["progress"]["monitoring_files_processed"] == 2
    assert _table(isolated_data_dir) == _rows_of(SETTLED)
    assert report["files"] == []


def test_bytes_after_the_crc_fail_one_row_with_no_status(isolated_data_dir: Path, tmp_path: Path) -> None:
    """A decoder error no status is mapped to: one ``failed`` row with a null status and the
    error's name in its detail, and the file after it is stored all the same."""
    trailing = _built(3, day=5) + b"garbage"
    with pytest.raises(Exception) as refused:  # noqa: PT011 -- the class is read from the decoder below
        fit_parser.decode(trailing)
    status, detail = http_status_detail(refused.value)
    name = type(refused.value).__name__
    assert status is None and detail.startswith(f"{name}: ")

    inner = [("trailing.fit", trailing), ("after.fit", _built(4, day=6))]
    report = _import(isolated_data_dir, _archive(tmp_path, [(OWN, _zip(inner))]))

    (failed,) = report["files"]
    assert (failed["seq"], failed["entry"], failed["outcome"]) == (1, _label("trailing.fit"), "failed")
    assert (failed["status"], failed["detail"]) == (None, detail)
    assert name in failed["detail"]
    assert report["counts"]["failed"] == 1
    assert report["counts"]["resting_hr"] == {**FOUR_ZEROS, "files": 1, "days_stored": 1}
    assert report["counts"]["non_activity"] == {}
    assert report["progress"]["monitoring_files_total"] == report["progress"]["monitoring_files_processed"] == 2
    assert [row["day"] for row in _table(isolated_data_dir)] == ["2030-01-06"]


def test_201_files_with_no_reading_reach_201(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files that write nothing are written to the job's row at least every 200 and always after
    the last: when the 201st is decoded the stored progress is 200, and it ends at 201."""
    entries = [(f"quiet/{n:03d}.fit", _no_reading(n)) for n in range(201)]
    import_id = _create(isolated_data_dir, _archive(tmp_path, entries))
    stored_at_each_decode: list[int] = []
    real = fit_parser.decode

    def watching(raw: bytes):
        stored_at_each_decode.append(_job_row(isolated_data_dir, import_id)["monitoring"][1])
        return real(raw)

    monkeypatch.setattr(fit_parser, "decode", watching)
    report = _run(isolated_data_dir, import_id)

    assert report["status"] == "completed", report["error"]
    assert len(stored_at_each_decode) == 201
    assert stored_at_each_decode[200] == 200
    assert stored_at_each_decode == sorted(stored_at_each_decode)
    assert report["progress"] == {
        "fit_files_scanned": 201,
        "activities_total": 0,
        "activities_processed": 0,
        "monitoring_files_total": 201,
        "monitoring_files_processed": 201,
    }
    assert report["counts"]["non_activity"] == {"monitoring_b": 201}
    assert report["counts"]["resting_hr"] == FOUR_ZEROS
    assert report["files"] == [] and _table(isolated_data_dir) == []


# --- the write ------------------------------------------------------------------------------


def test_a_files_rows_and_its_progress_commit_together(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job opens no transaction before the store call, and writes the file's progress and
    counts inside the call's own: the writing connection reads the rows and the new progress,
    a second connection neither, until the call returns. So also for a file that changes nothing."""
    inner = [("first.fit", _built(5, day=7)), ("again.fit", _built(5, day=7)), ("second.fit", _built(6, day=8))]
    import_id = _create(isolated_data_dir, _archive(tmp_path, [(OWN, _zip(inner))]))
    seen: list[dict] = []
    real = db.persist_resting_hr

    def spying(conn, readings, *, after_write=None):
        assert after_write is not None
        entry: dict = {"open_before": conn.in_transaction}

        def hook(connection, changes):
            after_write(connection, changes)
            row = connection.execute(
                "SELECT monitoring_files_processed, counts FROM imports WHERE import_id = ?", (import_id,)
            ).fetchone()
            entry["inside"] = (row[0], json.loads(row[1])["resting_hr"], len(db.list_resting_hr(connection)))
            other = _job_row(isolated_data_dir, import_id)
            entry["outside"] = (other["monitoring"][1], other["counts"]["resting_hr"], other["rows"])

        changes = real(conn, readings, after_write=hook)
        entry["changes"] = [change for _, change in changes]
        after = _job_row(isolated_data_dir, import_id)
        entry["after"] = (after["monitoring"][1], after["counts"]["resting_hr"], after["rows"])
        entry["open_after"] = conn.in_transaction
        seen.append(entry)
        return changes

    monkeypatch.setattr(db, "persist_resting_hr", spying)
    report = _run(isolated_data_dir, import_id)
    assert report["status"] == "completed", report["error"]

    one = {**FOUR_ZEROS, "files": 1, "days_stored": 1}
    two = {**one, "files": 2, "days_unchanged": 1}
    three = {**two, "files": 3, "days_stored": 2}
    assert [entry["changes"] for entry in seen] == [["stored"], ["unchanged"], ["stored"]]
    assert [(entry["open_before"], entry["open_after"]) for entry in seen] == [(False, False)] * 3
    assert [entry["inside"] for entry in seen] == [(1, one, 1), (2, two, 1), (3, three, 2)]
    assert [entry["outside"] for entry in seen] == [(0, FOUR_ZEROS, 0), (1, one, 1), (2, two, 1)]
    assert [entry["after"] for entry in seen] == [entry["inside"] for entry in seen]
    assert report["counts"]["resting_hr"] == three


def test_a_locked_store_fails_one_monitoring_row_and_the_next_file_is_stored(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second connection holds ``BEGIN EXCLUSIVE`` while the first file is written: the write
    gives up within the job's store timeout with no transaction open, the row is ``failed`` with
    "database is locked" and a null status, and the next file is stored."""
    monkeypatch.setattr(job, "STORE_TIMEOUT_S", LOWERED_TIMEOUT_S)
    inner = [("locked.fit", _built(7, day=9)), ("after.fit", _built(8, day=10))]
    archive = _archive(tmp_path, [(OWN, _zip(inner))])
    seen: dict[str, object] = {}
    real = db.persist_resting_hr

    def locked_once(conn, readings, **kwargs):
        if seen:
            return real(conn, readings, **kwargs)
        holder = sqlite3.connect(isolated_data_dir / db.DB_FILENAME)
        holder.execute("BEGIN EXCLUSIVE")
        started = time.perf_counter()
        try:
            return real(conn, readings, **kwargs)
        finally:
            seen["elapsed"] = time.perf_counter() - started
            seen["open"] = conn.in_transaction
            holder.rollback()
            holder.close()

    import_id = _create(isolated_data_dir, archive)
    monkeypatch.setattr(db, "persist_resting_hr", locked_once)
    report = _run(isolated_data_dir, import_id)

    assert report["status"] == "completed", report["error"]
    assert seen["open"] is False
    assert LOWERED_TIMEOUT_S * 0.5 <= seen["elapsed"] < LOCKED_ATTEMPT_BOUND_S, seen["elapsed"]
    (failed,) = report["files"]
    assert (failed["entry"], failed["outcome"], failed["status"], failed["detail"]) == (
        _label("locked.fit"),
        "failed",
        None,
        "database is locked",
    )
    assert report["counts"]["failed"] == 1
    assert report["counts"]["resting_hr"] == {**FOUR_ZEROS, "files": 1, "days_stored": 1}
    assert report["progress"]["monitoring_files_processed"] == 2
    assert [row["day"] for row in _table(isolated_data_dir)] == ["2030-01-10"]


def test_a_value_error_from_the_write_fails_that_row_only(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reading whose date-time names no UTC offset is refused by the store call with a
    ``ValueError``: one ``failed`` row with a null status, nothing of the file stored, and the
    next file stored."""
    inner = [("naive.fit", _built(9, day=11)), ("after.fit", _built(10, day=12))]
    archive = _archive(tmp_path, [(OWN, _zip(inner))])
    real = daily_resting_hr.day_readings
    calls: list[int] = []

    def naive_first(messages):
        readings = real(messages)
        calls.append(len(readings))
        if len(calls) > 1:
            return readings
        return [
            dataclasses.replace(reading, reading_time=reading.reading_time.replace(tzinfo=None))
            for reading in readings
        ]

    import_id = _create(isolated_data_dir, archive)
    monkeypatch.setattr(daily_resting_hr, "day_readings", naive_first)
    report = _run(isolated_data_dir, import_id)

    assert report["status"] == "completed", report["error"]
    assert calls == [1, 1]
    (failed,) = report["files"]
    assert (failed["entry"], failed["outcome"], failed["status"]) == (_label("naive.fit"), "failed", None)
    assert failed["detail"].startswith("ValueError: ")
    assert report["counts"]["failed"] == 1
    assert report["counts"]["resting_hr"] == {**FOUR_ZEROS, "files": 1, "days_stored": 1}
    assert report["progress"]["monitoring_files_total"] == report["progress"]["monitoring_files_processed"] == 2
    assert [row["day"] for row in _table(isolated_data_dir)] == ["2030-01-12"]


def test_a_held_file_is_removed_once_it_has_been_read(
    isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job's work directory holds one file fewer at each decode: a held file is read into
    memory and removed before it is decoded, so a long import does not keep them all on disk."""
    inner = [(f"{n}.fit", _built(10 + n, day=13 + n)) for n in range(3)]
    import_id = _create(isolated_data_dir, _archive(tmp_path, [(OWN, _zip(inner))]))
    work = job.job_dir(isolated_data_dir, import_id)
    left: list[int] = []
    real = fit_parser.decode

    def counting(raw: bytes):
        left.append(len([path for path in work.iterdir() if path.name != job.ARCHIVE_FILENAME]))
        return real(raw)

    monkeypatch.setattr(fit_parser, "decode", counting)
    report = _run(isolated_data_dir, import_id)

    assert report["status"] == "completed", report["error"]
    assert left == [2, 1, 0]
    assert not work.exists()


def test_a_file_that_outranks_the_stored_day_is_counted_updated(isolated_data_dir: Path, tmp_path: Path) -> None:
    """The daytime file (not final) is read first and stored; the settled file of the same watch and
    day is read second and replaces the row, so the import counts one day updated, none unchanged."""
    inner = _zip([_entry(DAYTIME), _entry(SETTLED)])
    report = _import(isolated_data_dir, _archive(tmp_path, [(OWN, inner)]))
    assert report["counts"]["resting_hr"] == {
        "files": 2,
        "days_stored": 1,
        "days_updated": 1,
        "days_unchanged": 0,
    }
    assert _table(isolated_data_dir) == _rows_of(SETTLED)
