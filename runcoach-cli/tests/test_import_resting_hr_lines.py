"""``runcoach import`` and ``runcoach import-status``: the daily resting heart rate lines (F036 AC12's
numbers as the command prints them), against a mocked API.

The API is an ``httpx.MockTransport`` serving ``POST /imports`` and ``GET /imports/{id}`` with
``Import`` bodies shaped as the API's models: ``counts.resting_hr`` (``files``, ``days_stored``,
``days_updated``, ``days_unchanged``) and ``progress.monitoring_files_total`` /
``monitoring_files_processed``. An API older than those fields serves none of them. The poll sleep
is patched, so no test waits. Every count, id and name here is made up.

The report line, ``Resting HR: N files (days stored S, updated U, unchanged C)``, each input
driven through the command:

| ``counts.resting_hr`` on a Garmin body | printed |
|---|---|
| four whole numbers | the line, directly before ``Non-activity files:`` |
| four zeros (a job stored before the fields, as a newer API serves it) | the line with zeros: the key is what is read, not the numbers |
| the key absent (an older API) | no line; every other line as before |
| ``{"files": "4"}``, a key missing, a null, a bool or a float among the four | exit 1, the report could not be understood |
| null, a list, a string, a number in place of the object | exit 1, the same |
| any of the above on a Strava body (``source`` ``strava``) | no line: the Strava report does not read the key |

The progress line, ``Resting HR files: X of N``, by the ``monitoring_files_processed`` each poll
serves (the step is 2,000; the API writes its progress with every file that has a reading or fails,
and at least every 200 other files, so a poll can skip a multiple):

| polled counts, total | printed |
|---|---|
| 0, 1999, 2000, 2001, 4500 of 4500 | 2000 and 4500: one line per multiple passed, the poll's own count shown |
| 1800, 2200, 2400, 4200 of 4200 | 2200 and 4200: a multiple passed without being served still gives its line |
| 0, 6100 of 6100 | 6100 once, though three multiples were passed |
| 0, 7 of 7 | the final count, once |
| 2000, then the job ends at 2500 (``completed`` or ``interrupted``) | 2000, then 2500 once |
| the job ends at exactly 4000, already printed | nothing more |
| the job ends at 0 of 7 (it failed before its monitoring files) | no line: the count never passed 0 |
| both fields absent, either one absent, either one null | no line |
| total 0, whatever the processed count | no line |
"""

from __future__ import annotations

import zipfile
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from runcoach_cli.commands import imports, sync
from runcoach_cli.main import app
from typer.testing import CliRunner

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("prewritten_config")

IMPORT_ID = "imp-rest-1"
REPORT_START = "Resting HR: "
PROGRESS_START = "Resting HR files: "
ABSENT = object()


@pytest.fixture(autouse=True)
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(imports, "sleep", lambda _seconds: None)


def _resting(files: int, stored: int, updated: int, unchanged: int) -> dict[str, int]:
    return {"files": files, "days_stored": stored, "days_updated": updated, "days_unchanged": unchanged}


def _counts(resting_hr: Any = ABSENT, **overrides: Any) -> dict[str, Any]:
    counts: dict[str, Any] = {
        "stored": 0,
        "already_stored": 0,
        "failed": 0,
        "skipped_sport": {},
        "non_activity": {},
        "not_fit": {},
        "unreadable_archives": [],
    }
    counts.update(overrides)
    if resting_hr is not ABSENT:
        counts["resting_hr"] = resting_hr
    return counts


def _import(status: str, monitoring: Any = ABSENT, total: Any = ABSENT, **extra: Any) -> dict[str, Any]:
    """An ``Import`` body; ``monitoring`` and ``total`` are the two monitoring progress fields, each
    left out of ``progress`` when not given (as an older API serves it)."""
    progress: dict[str, Any] = {"fit_files_scanned": 0, "activities_total": 3, "activities_processed": 3}
    if total is not ABSENT:
        progress["monitoring_files_total"] = total
    if monitoring is not ABSENT:
        progress["monitoring_files_processed"] = monitoring
    body: dict[str, Any] = {
        "import_id": IMPORT_ID,
        "archive_name": "export.zip",
        "archive_bytes": 1234,
        "status": status,
        "error": None,
        "created_at": "2030-01-01T08:00:00+00:00",
        "started_at": "2030-01-01T08:00:01+00:00",
        "finished_at": None,
        "progress": progress,
        "counts": _counts(),
        "files": [],
    }
    body.update(extra)
    return body


def _row(seq: int, entry: str, outcome: str, **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "seq": seq,
        "entry": entry,
        "time_created": "2030-01-01T00:00:00+00:00",
        "outcome": outcome,
        "session_id": None,
        "sport": None,
        "activity_tag": None,
        "quality_flags": [],
        "status": None,
        "detail": None,
    }
    row.update(extra)
    return row


REPORT_FILES = [
    _row(1, "a/run1.fit", "stored", session_id="s1", sport="running"),
    _row(2, "a/run2.fit", "stored", session_id="s2", sport="running"),
    _row(3, "a/dup.fit", "already_stored", session_id="s1", sport="running"),
    _row(4, "a/bad.fit", "failed", status=400, detail="not a FIT file: truncated"),
    _row(5, "a/odd.fit", "failed", status=None, detail="ValueError: boom"),
]


def _report_body(resting_hr: Any = ABSENT, status: str = "completed", **extra: Any) -> dict[str, Any]:
    """A finished Garmin job with two failed rows; ``resting_hr`` is its ``counts.resting_hr``."""
    counts = _counts(
        resting_hr,
        stored=2,
        already_stored=1,
        failed=2,
        skipped_sport={"cycling": 1},
        non_activity={"monitoring_b": 3},
    )
    return _import(status, counts=counts, files=REPORT_FILES, **extra)


# The report of ``_report_body`` as the command printed it before the resting heart rate line
# existed: what an API without ``counts.resting_hr`` still gets, line for line.
REPORT_WITHOUT_THE_LINE = [
    "Stored: 2 runs, 0 resting captures",
    "Already stored: 1",
    "Skipped by sport: 1 (cycling 1)",
    "Failed: 2",
    "  a/bad.fit  400  not a FIT file: truncated",
    "  a/odd.fit  -  ValueError: boom",
    "Non-activity files: 3",
    "Not FIT: 0",
    "Unreadable archives: 0",
]


class _Api:
    """Serve ``POST /imports`` with a queued body and each ``GET /imports/{id}`` with the next of
    ``polls`` (the last one repeats); any other request is answered 599."""

    def __init__(self, polls: list[dict[str, Any]], names: dict[int, str] | None = None) -> None:
        self.polls = list(polls)
        self.names = names or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/imports":
            return httpx.Response(202, json=_import("queued"))
        if request.method == "GET" and path.startswith("/imports/"):
            return httpx.Response(200, json=self.polls.pop(0) if len(self.polls) > 1 else self.polls[0])
        if request.method == "GET" and path.startswith("/strava-activities/"):
            return httpx.Response(200, json={"name": self.names[int(path.rsplit("/", 1)[1])]})
        return httpx.Response(599, text=f"unexpected {request.method} {path}")


def _zip_file(tmp_path: Path) -> Path:
    path = tmp_path / "export.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("x.fit", b"not really fit")
    return path


def _run_import(tmp_path: Path, install_mock_client, polls: list[dict[str, Any]]):
    install_mock_client(_Api(polls))
    return runner.invoke(app, ["import", str(_zip_file(tmp_path))])


def _report(output: str) -> list[str]:
    """The report's lines: everything from the ``Stored:`` line on."""
    lines = output.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Stored: "))
    return lines[start:]


def _progress(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith(PROGRESS_START)]


def _polls(counts: list[int], total: int, end: str | None = "completed") -> list[dict[str, Any]]:
    """One ``running`` body per count, then (unless ``end`` is None) the last count again on a body
    whose status is ``end``."""
    bodies = [_import("running", monitoring=count, total=total) for count in counts]
    if end is not None:
        bodies.append(_import(end, monitoring=counts[-1], total=total))
    return bodies


# --- the report line -------------------------------------------------------------------------


def test_the_report_line_follows_the_failed_rows_and_precedes_non_activity_files(
    tmp_path: Path, install_mock_client
) -> None:
    result = _run_import(tmp_path, install_mock_client, [_report_body(_resting(4, 3, 1, 0))])

    assert result.exit_code == 0, result.output
    report = _report(result.output)
    assert report == [
        "Stored: 2 runs, 0 resting captures",
        "Already stored: 1",
        "Skipped by sport: 1 (cycling 1)",
        "Failed: 2",
        "  a/bad.fit  400  not a FIT file: truncated",
        "  a/odd.fit  -  ValueError: boom",
        "Resting HR: 4 files (days stored 3, updated 1, unchanged 0)",
        "Non-activity files: 3",
        "Not FIT: 0",
        "Unreadable archives: 0",
    ]
    # With no failed row the line follows the ``Failed`` count itself.
    clean = _import("completed", counts=_counts(_resting(4, 3, 1, 0)), files=[])
    result = _run_import(tmp_path, install_mock_client, [clean])
    assert result.exit_code == 0, result.output
    report = _report(result.output)
    at = report.index("Resting HR: 4 files (days stored 3, updated 1, unchanged 0)")
    assert report[at - 1] == "Failed: 0"
    assert report[at + 1] == "Non-activity files: 0"
    assert sum(line.startswith(REPORT_START) for line in result.output.splitlines()) == 1


@pytest.mark.parametrize(
    "day_changes",
    [
        [("stored",), ("updated", "unchanged"), ("stored",)],
        [("unchanged",)],
        [("unchanged", "updated", "unchanged", "unchanged"), ("stored", "stored")],
    ],
)
def test_the_report_line_reads_as_the_sync_line_reads(
    tmp_path: Path, install_mock_client, day_changes: list[tuple[str, ...]]
) -> None:
    """The oracle is the sync summary itself, built from files with the same days: the two commands
    print one line, word for word."""
    start = date(2030, 1, 1)
    results = [
        sync.ItemResult(day=start, item=f"file-{n}", outcome=sync.RESTING_HR, day_changes=changes)
        for n, changes in enumerate(day_changes)
    ]
    [sync_line] = [line for line in sync.summary_lines(results, start) if line.startswith(REPORT_START)]
    days = [change for changes in day_changes for change in changes]
    counts = _resting(
        len(day_changes),
        days.count(sync.DAY_STORED),
        days.count(sync.DAY_UPDATED),
        days.count(sync.DAY_UNCHANGED),
    )

    result = _run_import(tmp_path, install_mock_client, [_report_body(counts)])

    assert result.exit_code == 0, result.output
    [import_line] = [line for line in result.output.splitlines() if line.startswith(REPORT_START)]
    assert import_line == sync_line


def test_the_report_line_shows_each_count_in_its_own_place(tmp_path: Path, install_mock_client) -> None:
    """Four different numbers, so a count read from the wrong key shows."""
    result = _run_import(tmp_path, install_mock_client, [_report_body(_resting(41, 7, 13, 29))])
    assert result.exit_code == 0, result.output
    assert "Resting HR: 41 files (days stored 7, updated 13, unchanged 29)" in result.output.splitlines()


def test_a_report_without_counts_resting_hr_prints_no_line(tmp_path: Path, install_mock_client) -> None:
    result = _run_import(tmp_path, install_mock_client, [_report_body()])

    assert result.exit_code == 0, result.output
    assert _report(result.output) == REPORT_WITHOUT_THE_LINE
    assert "Resting HR" not in result.output
    # The same job from an API that reports the key differs by that one line only.
    with_key = _run_import(tmp_path, install_mock_client, [_report_body(_resting(4, 3, 1, 0))])
    assert [
        line for line in with_key.output.splitlines() if not line.startswith(REPORT_START)
    ] == result.output.splitlines()


def test_a_report_with_four_zeros_prints_the_line_with_zeros(tmp_path: Path, install_mock_client) -> None:
    body = _report_body(_resting(0, 0, 0, 0), total=0, monitoring=0)

    result = _run_import(tmp_path, install_mock_client, [body])

    assert result.exit_code == 0, result.output
    report = _report(result.output)
    assert report == [
        *REPORT_WITHOUT_THE_LINE[:6],
        "Resting HR: 0 files (days stored 0, updated 0, unchanged 0)",
        *REPORT_WITHOUT_THE_LINE[6:],
    ]


@pytest.mark.parametrize(
    "resting_hr",
    [
        {"files": "4"},
        {"files": "4", "days_stored": 3, "days_updated": 1, "days_unchanged": 0},
        {"files": 4, "days_stored": 3, "days_updated": 1},
        {"files": 4, "days_stored": 3, "days_updated": 1, "days_unchanged": None},
        {"files": 4, "days_stored": True, "days_updated": 1, "days_unchanged": 0},
        {"files": 4, "days_stored": 3, "days_updated": 1.5, "days_unchanged": 0},
        {"files": 4, "days_stored": 3, "days_updated": 1, "days_unchanged": [0]},
        {},
        None,
        [4, 3, 1, 0],
        "4 files",
        4,
    ],
    ids=[
        "the_task_table_row",
        "files_a_string",
        "a_key_missing",
        "a_null_count",
        "a_bool_count",
        "a_fraction",
        "a_list_count",
        "an_empty_object",
        "null",
        "a_list",
        "a_string",
        "a_number",
    ],
)
def test_a_malformed_resting_hr_count_is_an_unparseable_report(
    tmp_path: Path, install_mock_client, resting_hr: Any
) -> None:
    result = _run_import(tmp_path, install_mock_client, [_report_body(resting_hr)])

    assert result.exit_code == 1, result.output
    assert "could not be understood" in result.output
    assert "counts.resting_hr" in result.output
    # Nothing of a report that cannot be read is printed, as for any malformed count.
    assert "Stored:" not in result.output
    assert REPORT_START not in result.output


def test_import_status_prints_the_same_report_line(tmp_path: Path, install_mock_client) -> None:
    body = _report_body(_resting(4, 3, 1, 0), total=7, monitoring=7)
    imported = _run_import(tmp_path, install_mock_client, [body])

    install_mock_client(_Api([body]))
    result = runner.invoke(app, ["import-status", IMPORT_ID])

    assert result.exit_code == 0, result.output
    assert _report(result.output) == _report(imported.output)
    report = _report(result.output)
    at = report.index("Resting HR: 4 files (days stored 3, updated 1, unchanged 0)")
    assert report[at + 1] == "Non-activity files: 3"
    # A job that is still running is reported through the same function.
    install_mock_client(_Api([_report_body(_resting(2, 2, 0, 0), status="running")]))
    running = runner.invoke(app, ["import-status", IMPORT_ID])
    assert running.exit_code == 0, running.output
    assert "Resting HR: 2 files (days stored 2, updated 0, unchanged 0)" in running.output.splitlines()
    # An older API's report has no such line there either; a malformed one is refused there too.
    install_mock_client(_Api([_report_body()]))
    assert "Resting HR" not in runner.invoke(app, ["import-status", IMPORT_ID]).output
    install_mock_client(_Api([_report_body({"files": "4"})]))
    refused = runner.invoke(app, ["import-status", IMPORT_ID])
    assert refused.exit_code == 1, refused.output
    assert "counts.resting_hr" in refused.output


STRAVA_ACTIVITY_ID = 501


@pytest.mark.parametrize(
    "resting_hr",
    [ABSENT, _resting(0, 0, 0, 0), _resting(4, 3, 1, 0), {"files": "4"}, None],
    ids=["absent", "four_zeros", "numbers", "malformed", "null"],
)
def test_a_strava_report_prints_no_resting_hr_line(
    tmp_path: Path, install_mock_client, resting_hr: Any
) -> None:
    """A Strava job holds no monitoring file: its report is the Strava one whatever the key holds
    (the API serves four zeros and 0 for both progress fields)."""
    counts = _counts(resting_hr, failed=1, strava={"attached": 2, "failed": 1})
    failed = _row(1, "activities/501.fit.gz", "failed", status=400, detail="boom")
    files = [dict(failed, strava_activity_id=STRAVA_ACTIVITY_ID)]
    body = _import("completed", total=0, monitoring=0, source="strava", counts=counts, files=files)
    install_mock_client(_Api([body], names={STRAVA_ACTIVITY_ID: "Made-up Run"}))

    result = runner.invoke(app, ["import", str(_zip_file(tmp_path))])

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert any(line.startswith("Strava: attached 2, ") for line in lines), result.output
    assert any("Made-up Run" in line for line in lines), result.output
    assert not any(line.startswith("Resting HR") for line in lines), result.output
    # The same counts on a Garmin body are read: the key is ignored only by the Strava report.
    if resting_hr == _resting(4, 3, 1, 0):
        garmin = _import("completed", counts=_counts(resting_hr), files=[])
        assert REPORT_START in _run_import(tmp_path, install_mock_client, [garmin]).output


# --- the progress line -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("counts", "total", "end", "expected"),
    [
        ([0, 1999, 2000, 2001, 4500], 4500, "completed", [2000, 4500]),
        # The same counts when the last one arrives with the final status.
        ([0, 1999, 2000, 2001], 4500, None, [2000]),
        # A poll can skip a multiple: the line is for passing it, not for landing on it.
        ([1800, 2200, 2400, 4200], 4200, "completed", [2200, 4200]),
        ([0, 6100], 6100, "completed", [6100]),
        ([0, 2000, 4000, 6000, 8000], 8000, "completed", [2000, 4000, 6000, 8000]),
        # A count served twice, or falling back, gives no second line.
        ([2000, 2000, 1900, 2000, 3999], 4000, None, [2000]),
    ],
    ids=["the_task_table_row", "still_running", "multiples_skipped", "one_jump", "each_multiple", "repeats"],
)
def test_a_progress_line_is_printed_each_time_processed_passes_a_multiple_of_2000(
    tmp_path: Path,
    install_mock_client,
    counts: list[int],
    total: int,
    end: str | None,
    expected: list[int],
) -> None:
    polls = _polls(counts, total, end)
    if end is None:
        # The job is stopped where the last line stands, so no final count follows.
        polls.append(_import("interrupted", monitoring=expected[-1], total=total))

    result = _run_import(tmp_path, install_mock_client, polls)

    assert _progress(result.output) == [f"Resting HR files: {count} of {total}" for count in expected]
    # The activity lines keep their own step: three activities never reach it.
    assert imports.PROGRESS_STEP == 100
    assert not any(line.startswith("Processed") for line in result.output.splitlines())


def test_the_last_count_arriving_with_the_final_status_is_printed_once(
    tmp_path: Path, install_mock_client
) -> None:
    """The task table's first row with its last count on the ``completed`` body: it passes a
    multiple and ends the job at once, and is one line."""
    polls = [*_polls([0, 1999, 2000, 2001], 4500, None), _import("completed", monitoring=4500, total=4500)]

    result = _run_import(tmp_path, install_mock_client, polls)

    assert result.exit_code == 0, result.output
    assert _progress(result.output) == ["Resting HR files: 2000 of 4500", "Resting HR files: 4500 of 4500"]


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"monitoring": 4500},
        {"total": 4500},
        {"monitoring": None, "total": None},
        {"monitoring": 4500, "total": None},
        {"monitoring": None, "total": 4500},
    ],
    ids=["both_absent", "total_absent", "processed_absent", "both_null", "total_null", "processed_null"],
)
def test_no_progress_line_when_the_api_reports_no_monitoring_fields(
    tmp_path: Path, install_mock_client, fields: dict[str, Any]
) -> None:
    polls = [_import("running", **fields), _import("completed", **fields)]

    result = _run_import(tmp_path, install_mock_client, polls)

    assert result.exit_code == 0, result.output
    assert "Resting HR" not in result.output
    assert "Status: completed" in result.output.splitlines()


@pytest.mark.parametrize("processed", [0, 7, 2000, 6100])
def test_no_progress_line_when_the_total_is_zero(tmp_path: Path, install_mock_client, processed: int) -> None:
    polls = [
        _import("running", monitoring=0, total=0),
        _import("running", monitoring=processed, total=0),
        _import("completed", monitoring=processed, total=0),
    ]

    result = _run_import(tmp_path, install_mock_client, polls)

    assert result.exit_code == 0, result.output
    assert _progress(result.output) == []
    assert "Resting HR" not in result.output


@pytest.mark.parametrize(
    ("counts", "total", "end", "expected"),
    [
        ([0, 7], 7, "completed", [7]),
        ([0, 2000, 2500], 4500, "completed", [2000, 2500]),
        ([0, 2000, 2500], 4500, "interrupted", [2000, 2500]),
        ([0, 2000, 2500], 4500, "failed", [2000, 2500]),
        ([1999], 1999, "completed", [1999]),
        # The job ends on a count already printed: nothing more.
        ([0, 2000, 4000], 4000, "completed", [2000, 4000]),
        # It ends before its first monitoring file: the count never passed 0.
        ([0], 7, "failed", []),
    ],
    ids=[
        "seven_of_seven",
        "past_a_line",
        "interrupted",
        "failed",
        "under_one_step",
        "on_a_line",
        "none_read",
    ],
)
def test_the_final_count_is_printed_once_when_it_is_not_a_multiple(
    tmp_path: Path,
    install_mock_client,
    counts: list[int],
    total: int,
    end: str,
    expected: list[int],
) -> None:
    result = _run_import(tmp_path, install_mock_client, _polls(counts, total, end))

    assert result.exit_code == (0 if end == "completed" else 1), result.output
    assert _progress(result.output) == [f"Resting HR files: {count} of {total}" for count in expected]
    lines = result.output.splitlines()
    # The final count is printed before the report, not inside or after it.
    if expected:
        last = max(i for i, line in enumerate(lines) if line.startswith(PROGRESS_START))
        assert last < next(i for i, line in enumerate(lines) if line.startswith("Stored: "))


def test_a_job_still_running_gets_no_final_count(tmp_path: Path, install_mock_client, monkeypatch) -> None:
    """Ctrl-C stops the CLI, not the job: the count between two multiples is not printed as final."""
    install_mock_client(_Api(_polls([0, 2000, 2500], 4500, None)))
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 4:
            raise KeyboardInterrupt

    monkeypatch.setattr(imports, "sleep", sleep)

    result = runner.invoke(app, ["import", str(_zip_file(tmp_path))])

    assert result.exit_code == 130, result.output
    assert _progress(result.output) == ["Resting HR files: 2000 of 4500"]


# --- the help --------------------------------------------------------------------------------


def test_the_import_help_says_to_import_the_whole_export() -> None:
    result = runner.invoke(app, ["import", "--help"])

    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert "told apart only by their folder in the export" in flat
    assert "import the whole export, not a zip taken out of it" in flat
    # The sentence names no folder and no account.
    assert "Uploaded-Files" not in flat
    assert "DI-Connect" not in flat
