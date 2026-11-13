"""``runcoach sync`` and the API's daily resting heart rate reply (F036 reference section 6).

``POST /sessions`` answers a watch's all-day file that holds a usable daily resting heart rate
with a 200 whose body has ``resting_hr: true`` and one ``days`` entry per local day, each with a
``change`` of ``stored``, ``updated`` or ``unchanged``. The sync reads that reply as the outcome
``resting_hr``: not a failure, never retried, the exit code unaffected, counted on the summary
line ``Resting HR: N files (days stored S, updated U, unchanged C)`` directly after ``No night``.
Before the first upload the served ``/openapi.json`` must define ``IngestRestingHr``, or the sync
stops having uploaded nothing.

A fake Garmin client serves the range 2026-10-10 to 10-12 and a mock API answers each upload by
the bytes it was sent, as in ``test_sync_outcomes.py``: every file is opaque bytes naming itself
and nothing is decoded. Every reply here is made up: a watch that does not exist, days in 2034 and
figures no watch would write. No value comes from a fixture.

The expectations are written from the reference's section 6 and the adversarial table of the
feature's sync task, not from the code: each row of that table is one test or one case here.
"""

from __future__ import annotations

import io
import zipfile
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from runcoach_cli.commands import sessions, sync
from runcoach_cli.main import app
from typer.testing import CliRunner

pytestmark = pytest.mark.usefixtures("fresh_sync_state")

runner = CliRunner()

TODAY = date(2026, 10, 12)
START = date(2026, 10, 10)
API_URL = "http://example.test"

# The reference's words, typed here and not read from the module under test.
STOP_MESSAGE = "the API does not store daily resting HR: update it and restart the API"
ZEROS_LINE = "Resting HR: 0 files (days stored 0, updated 0, unchanged 0)"
SWITCH_STOP = "the API does not support runs_and_captures_only: update it"
NIGHTS_STOP = "the API does not store overnight HRV (no_night): update it and restart the API"
COMPLETED = b'{"last_completed": "2026-10-12", "oldest_failed": null}'


def _zip(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return buffer.getvalue()


def _activity(activity_id: int, local: str, name: str) -> dict[str, Any]:
    """A listed run starting at ``local`` in the tests' UTC-7 zone."""
    gmt = (datetime.fromisoformat(local) + timedelta(hours=7)).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "activityId": activity_id,
        "activityName": name,
        "startTimeLocal": local,
        "startTimeGMT": gmt,
        "activityType": {"typeKey": "running", "typeId": 1, "parentTypeId": 17},
        "eventType": {"typeKey": "uncategorized", "typeId": 9},
        "manualActivity": False,
    }


def _days(*changes: Any) -> list[dict[str, Any]]:
    """One made-up ``days`` entry per change, as the reply lists them (no watch serial is typed:
    the sync reads ``change`` alone)."""
    return [
        {
            "day": f"2034-03-{n:02d}",
            "watch": "made-up watch",
            "state": "settled",
            "garmin_day_bpm": 20 + n,
            "garmin_7day_avg_bpm": None,
            "change": change,
        }
        for n, change in enumerate(changes, start=1)
    ]


def _body(*changes: Any, **fields: Any) -> dict[str, Any]:
    body = {"resting_hr": True, "file_type": "monitoring_b", "filter_applied": True, "days": _days(*changes)}
    return {**body, **fields}


def _resting_hr(*changes: Any, **fields: Any) -> httpx.Response:
    """The API's 200 for an all-day file with one usable reading per change given."""
    return httpx.Response(200, json=_body(*changes, **fields))


def _non_activity() -> httpx.Response:
    """The API's 200 for an all-day file with no usable reading."""
    return httpx.Response(
        200,
        json={
            "resting_hr": False,
            "skipped": True,
            "reason": "non_activity",
            "file_type": "monitoring_b",
            "filter_applied": True,
        },
    )


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, install_mock_client):
    monkeypatch.setattr(sync, "_library_missing", lambda: False)
    monkeypatch.setattr(sync, "today", lambda: TODAY)
    monkeypatch.setattr(sessions, "LOCAL_ZONE", timezone(timedelta(hours=-7)))

    def setup(fake: Any, api: Any) -> Any:
        install_mock_client(api)
        monkeypatch.setattr(sync, "_adapter", lambda: SimpleNamespace(open_client=lambda: fake))
        return api

    return setup


def _sync(*args: str):
    return runner.invoke(app, ["sync", "--since", "2026-10-10", *args], input=b"")


def _tags_line(unchanged: int = 0) -> str:
    """The race tags step's counts line, which follows the summary of a run that did not stop."""
    return (
        f"Race tags: tagged 0, retagged 0, cleared 0, unchanged {unchanged}, not stored 0, mismatch 0, "
        "ambiguous 0, other tag 0, skipped 0, workouts tagged 0"
    )


def _summary(output: str) -> list[str]:
    """The lines after the ``From`` line."""
    lines = output.splitlines()
    assert lines[0] == "From 2026-10-10 to 2026-10-12", output
    return lines[1:]


def _resting_line(summary: list[str]) -> str:
    """The summary's only ``Resting HR`` line."""
    found = [line for line in summary if line.startswith("Resting HR")]
    assert len(found) == 1, summary
    return found[0]


def _failed(summary: list[str]) -> list[str]:
    return [line for line in summary if line.startswith("Failed")]


def test_a_resting_hr_reply_is_its_own_outcome_not_failed_not_retried(
    env, fake_garmin, fake_api, fresh_sync_state
) -> None:
    """The reply is the outcome ``resting_hr``, carrying its days' changes; it is not a failure and
    no failed day is remembered for it. The API's other 200 for an all-day file, the ``non_activity``
    skip with ``resting_hr`` false, stays ``non_activity``; only a true ``resting_hr`` is the outcome."""
    snapshot = _zip([("1_WELLNESS.fit", b"MON-READING"), ("2_WELLNESS.fit", b"MON-NONE")])
    fake = fake_garmin([], snapshots={START: snapshot})
    replies = {b"MON-READING": _resting_hr("stored", "updated"), b"MON-NONE": _non_activity()}
    api = env(fake, fake_api(replies=replies))

    result = _sync()

    assert result.exit_code == 0, result.output
    summary = _summary(result.output)
    assert _failed(summary) == []
    assert "Not an activity: 1" in summary
    assert api.uploads == [b"MON-READING", b"MON-NONE"]
    assert fresh_sync_state.read_bytes() == COMPLETED

    results = sync.fetch(fake, API_URL, START, TODAY)
    assert [(r.item, r.status, r.outcome, r.detail, r.day_changes) for r in results] == [
        ("snapshot 2026-10-10: 1_WELLNESS.fit", 200, "resting_hr", "monitoring_b", ("stored", "updated")),
        ("snapshot 2026-10-10: 2_WELLNESS.fit", 200, "non_activity", "monitoring_b", ()),
    ]

    # Anything but the JSON value true names no resting-HR reply: it is read as the reply it
    # otherwise is (here one with no known skip reason), never as the outcome.
    for not_true in (False, None, 1, "true", [True]):
        reply = httpx.Response(200, json=_body("stored", resting_hr=not_true))
        outcome, detail, applied = sync._classify(reply)
        assert (outcome, applied) == ("failed", True), not_true
        assert "unknown skip reason" in detail, not_true


_MISSING = object()


@pytest.mark.parametrize(
    "filter_applied",
    [_MISSING, False, None, "true", 1],
    ids=["no key", "false", "null", "a string", "a number"],
)
def test_a_resting_hr_reply_without_filter_applied_stops_the_sync(
    env, fake_garmin, fake_api, filter_applied: Any
) -> None:
    """The switch check still comes first: a resting-HR 200 that does not say the switch was applied
    is the old-API stop, as for any 200 without it, and nothing more is uploaded."""
    body = _body("stored", filter_applied=filter_applied)
    if filter_applied is _MISSING:
        del body["filter_applied"]
    snapshot = _zip([("1_WELLNESS.fit", b"MON-1"), ("2_WELLNESS.fit", b"MON-2")])
    fake = fake_garmin([_activity(101, "2026-10-11 07:00:00", "Run")], snapshots={START: snapshot})
    api = env(fake, fake_api(replies={b"MON-1": httpx.Response(200, json=body)}))

    result = _sync()

    assert result.exit_code == 1, result.output
    assert result.output.rstrip().splitlines()[-1] == f"Error: {SWITCH_STOP}", result.output
    assert api.uploads == [b"MON-1"]
    # The reply is not counted as a file with a reading.
    assert ZEROS_LINE in result.output.splitlines()


def test_the_line_counts_files_and_the_three_changes(env, fake_garmin, fake_api) -> None:
    """N counts the files answered with the reply; S, U and C sum the ``change`` values of all their
    days. Each of the four numbers is different here, so none can stand in for another."""
    first = _zip([("1_WELLNESS.fit", b"MON-A"), ("2_WELLNESS.fit", b"MON-NONE")])
    second = _zip([("1_WELLNESS.fit", b"MON-B"), ("2_WELLNESS.fit", b"MON-C")])
    third = _zip([("1_WELLNESS.fit", b"MON-D")])
    fake = fake_garmin(
        [], snapshots={START: first, START + timedelta(days=1): second, START + timedelta(days=2): third}
    )
    replies = {
        b"MON-A": _resting_hr("stored", "unchanged", "unchanged"),
        b"MON-NONE": _non_activity(),
        b"MON-B": _resting_hr("updated", "unchanged"),
        b"MON-C": _resting_hr("unchanged"),
        b"MON-D": _resting_hr("unchanged", "updated", "unchanged", "unchanged"),
    }
    env(fake, fake_api(replies=replies))

    result = _sync()

    assert result.exit_code == 0, result.output
    summary = _summary(result.output)
    assert _resting_line(summary) == "Resting HR: 4 files (days stored 1, updated 2, unchanged 7)"
    assert "Not an activity: 1" in summary

    # One file, one day: the line keeps its wording.
    one = [sync.ItemResult(day=START, item="file", outcome="resting_hr", day_changes=("updated",))]
    assert _resting_line(sync.summary_lines(one, START)) == (
        "Resting HR: 1 files (days stored 0, updated 1, unchanged 0)"
    )


def test_the_line_follows_no_night(env, fake_garmin, fake_api) -> None:
    snapshot = _zip(
        [
            ("1_WELLNESS.fit", b"MON-READING"),
            ("2_HRV_STATUS.fit", b"NIGHT-NONE"),
            ("3_WELLNESS.fit", b"MON-NONE"),
        ]
    )
    fake = fake_garmin([_activity(101, "2026-10-11 07:00:00", "Run")], snapshots={START: snapshot})
    no_night = httpx.Response(
        200, json={"skipped": True, "reason": "no_night", "file_type": "hrv_status", "filter_applied": True}
    )
    replies = {b"MON-READING": _resting_hr("stored"), b"NIGHT-NONE": no_night, b"MON-NONE": _non_activity()}
    env(fake, fake_api(replies=replies))

    result = _sync()

    assert result.exit_code == 0, result.output
    assert _summary(result.output) == [
        "Stored: 1",
        "Already stored: 0",
        "Not an activity: 1",
        "No night: 1",
        "Resting HR: 1 files (days stored 1, updated 0, unchanged 0)",
        "No FIT file: 0",
        _tags_line(unchanged=1),
    ]


def test_the_line_is_printed_with_zeros_when_no_file_had_a_reading(env, fake_garmin, fake_api) -> None:
    """The line is always printed: for a range with nothing in it, and for one whose all-day files
    hold no usable reading (each a ``non_activity``)."""
    env(fake_garmin([]), fake_api())

    empty = _sync()

    assert empty.exit_code == 0, empty.output
    assert _summary(empty.output) == [
        "Stored: 0",
        "Already stored: 0",
        "Not an activity: 0",
        "No night: 0",
        ZEROS_LINE,
        "No FIT file: 0",
        _tags_line(),
    ]

    fake = fake_garmin([], snapshots={START: _zip([("1_WELLNESS.fit", b"MON-NONE")])})
    env(fake, fake_api(replies={b"MON-NONE": _non_activity()}))

    no_reading = _sync()

    assert no_reading.exit_code == 0, no_reading.output
    summary = _summary(no_reading.output)
    assert "Not an activity: 1" in summary
    assert _resting_line(summary) == ZEROS_LINE


WITHOUT_DAYS = "API returned 200 for daily resting HR without a list of days"
NOT_AN_OBJECT = "API returned 200 for daily resting HR with a day that is not an object"
UNKNOWN_CHANGE = "API returned 200 for daily resting HR with an unknown change"


def _without_days() -> dict[str, Any]:
    body = _body()
    del body["days"]
    return body


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        (_without_days(), WITHOUT_DAYS),
        (_body(days=None), WITHOUT_DAYS),
        (_body(days={"change": "stored"}), WITHOUT_DAYS),
        (_body(days="stored"), WITHOUT_DAYS),
        (_body(days=1), WITHOUT_DAYS),
        (_body(days=["stored"]), NOT_AN_OBJECT),
        (_body(days=[None]), NOT_AN_OBJECT),
        (_body(days=[["stored"]]), NOT_AN_OBJECT),
        (_body(days=[{"change": "merged"}]), f"{UNKNOWN_CHANGE} 'merged'"),
        (_body(days=[{"day": "2034-03-01"}]), f"{UNKNOWN_CHANGE} None"),
        (_body(days=[{"change": None}]), f"{UNKNOWN_CHANGE} None"),
        (_body(days=[{"change": "Stored"}]), f"{UNKNOWN_CHANGE} 'Stored'"),
        (_body(days=[{"change": ["stored"]}]), f"{UNKNOWN_CHANGE} ['stored']"),
        (_body(days=[{"change": True}]), f"{UNKNOWN_CHANGE} True"),
        # A good entry before a bad one does not make the reply readable.
        (_body("stored", "merged", "updated"), f"{UNKNOWN_CHANGE} 'merged'"),
    ],
    ids=[
        "no days",
        "days null",
        "days an object",
        "days a string",
        "days a number",
        "an entry a string",
        "an entry null",
        "an entry a list",
        "change merged",
        "no change",
        "change null",
        "change in another case",
        "change a list",
        "change a boolean",
        "a good entry then a bad one",
    ],
)
def test_a_reply_with_a_malformed_days_list_is_failed(
    env, fake_garmin, fake_api, fresh_sync_state, body: dict[str, Any], detail: str
) -> None:
    """A resting-HR reply whose ``days`` is not a list of objects each with one of the three changes
    is ``failed`` with a detail naming what was wrong, so a reply this CLI cannot read is never
    counted silently: none of its days is counted, the exit code is 1 and the day is remembered."""
    snapshot = _zip([("1_WELLNESS.fit", b"MON-BAD"), ("2_WELLNESS.fit", b"MON-GOOD")])
    fake = fake_garmin([], snapshots={START: snapshot})
    replies = {b"MON-BAD": httpx.Response(200, json=body), b"MON-GOOD": _resting_hr("unchanged")}
    api = env(fake, fake_api(replies=replies))

    result = _sync()

    assert result.exit_code == 1, result.output
    summary = _summary(result.output)
    assert _failed(summary) == [
        f"Failed: 2026-10-10, snapshot 2026-10-10: 1_WELLNESS.fit, {detail}, runcoach sync --since 2026-10-10"
    ]
    # The sync goes on to the next file, and only that file's day is counted.
    assert api.uploads == [b"MON-BAD", b"MON-GOOD"]
    assert _resting_line(summary) == "Resting HR: 1 files (days stored 0, updated 0, unchanged 1)"
    assert fresh_sync_state.read_bytes() == b'{"last_completed": "2026-10-12", "oldest_failed": "2026-10-10"}'


def test_a_400_for_a_monitoring_file_is_failed_and_not_retried(
    env, fake_garmin, fake_api, fresh_sync_state
) -> None:
    """An all-day file the API cannot decode is answered 400: ``failed`` as any 400 is, permanent
    (its day is not remembered and its line says later runs do not return for it), exit code 1."""
    snapshot = _zip([("1_WELLNESS.fit", b"MON-BROKEN"), ("2_WELLNESS.fit", b"MON-GOOD")])
    fake = fake_garmin([], snapshots={START: snapshot})
    replies = {
        b"MON-BROKEN": httpx.Response(400, json={"detail": "made-up decode error"}),
        b"MON-GOOD": _resting_hr("stored"),
    }
    api = env(fake, fake_api(replies=replies))

    result = _sync()

    assert result.exit_code == 1, result.output
    summary = _summary(result.output)
    assert _failed(summary) == [
        (
            "Failed: 2026-10-10, snapshot 2026-10-10: 1_WELLNESS.fit, API returned 400: made-up decode error, "
            "later runs do not return for it: it would fail the same way again, runcoach sync --since 2026-10-10"
        )
    ]
    assert api.uploads == [b"MON-BROKEN", b"MON-GOOD"]
    assert _resting_line(summary) == "Resting HR: 1 files (days stored 1, updated 0, unchanged 0)"
    assert fresh_sync_state.read_bytes() == COMPLETED
    results = sync.fetch(fake, API_URL, START, TODAY)
    assert [(r.outcome, r.retry) for r in results] == [("failed", False), ("resting_hr", True)]


def test_the_exit_code_is_zero_when_only_resting_hr_files_came(env, fake_garmin, fake_api) -> None:
    snapshot = _zip([("1_WELLNESS.fit", b"MON-1"), ("2_WELLNESS.fit", b"MON-2")])
    fake = fake_garmin([], snapshots={START: snapshot})
    replies = {b"MON-1": _resting_hr("stored"), b"MON-2": _resting_hr("unchanged")}
    api = env(fake, fake_api(replies=replies))

    result = _sync()

    assert result.exit_code == 0, result.output
    assert _summary(result.output) == [
        "Stored: 0",
        "Already stored: 0",
        "Not an activity: 0",
        "No night: 0",
        "Resting HR: 2 files (days stored 1, updated 0, unchanged 1)",
        "No FIT file: 0",
        _tags_line(),
    ]
    assert api.uploads == [b"MON-1", b"MON-2"]


@pytest.mark.parametrize(
    "component",
    [_MISSING, None, [], "IngestRestingHr", True, {"$ref": "#/components/schemas/Nowhere"}],
    ids=["no component", "null", "a list", "a string", "a boolean", "a reference to nothing"],
)
def test_a_served_contract_without_ingest_resting_hr_stops_before_any_upload(
    env, fake_garmin, fake_api, openapi_with, component: Any
) -> None:
    """A served contract that lists the switch and ``no_night`` but does not define
    ``IngestRestingHr`` (an API from before daily resting HR) stops before the first upload, having
    uploaded nothing. A component that is not a schema object defines nothing."""
    doc = openapi_with("setRaceTags", resting_hr=False)
    schemas = doc["components"]["schemas"]
    assert "no_night" in schemas["IngestSkipped"]["properties"]["reason"]["enum"]
    assert "IngestRestingHr" not in schemas
    if component is not _MISSING:
        schemas["IngestRestingHr"] = component
    snapshot = _zip([("1_WELLNESS.fit", b"MON-READING")])
    fake = fake_garmin([_activity(101, "2026-10-10 07:00:00", "Run")], snapshots={START: snapshot})
    api = env(fake, fake_api(doc=doc, replies={b"MON-READING": _resting_hr("stored")}))

    result = _sync()

    assert result.exit_code == 1, result.output
    assert STOP_MESSAGE in result.output.rstrip().splitlines()[-1], result.output
    assert api.uploads == []
    assert "POST /sessions" not in api.calls
    assert api.calls.count("GET /openapi.json") == 1
    assert "PUT /race-tags" not in api.calls
    assert ("original", 101) not in fake.events


def test_the_stop_message_is_the_references(env, fake_garmin, fake_api, openapi_with) -> None:
    """The stop prints the reference's sentence and nothing else; the two older checks keep their
    place before it, so an API missing more than one thing is named by its oldest gap."""
    assert sync.OLD_API_RESTING_HR == STOP_MESSAGE
    fake = fake_garmin([_activity(101, "2026-10-10 07:00:00", "Run")])
    env(fake, fake_api(doc=openapi_with("setRaceTags", resting_hr=False)))

    result = _sync()

    assert result.exit_code == 1, result.output
    assert result.output.rstrip().splitlines()[-1] == f"Error: {STOP_MESSAGE}", result.output

    env(fake, fake_api(doc=openapi_with("setRaceTags", resting_hr=False, no_night=False)))

    older = _sync()

    assert older.exit_code == 1, older.output
    assert older.output.rstrip().splitlines()[-1] == f"Error: {NIGHTS_STOP}", older.output

    # A contract that defines the reply passes the check: the sync uploads.
    api = env(fake, fake_api(doc=openapi_with("setRaceTags")))

    current = _sync()

    assert current.exit_code == 0, current.output
    assert api.uploads == [b"ACT-101"]


def test_the_help_names_the_outcome_the_line_and_the_stop() -> None:
    help_text = " ".join(sync.HELP.split())

    assert "resting_hr" in help_text
    assert "Resting HR: N files (days stored S, updated U, unchanged C)" in help_text
    assert STOP_MESSAGE in help_text

    shown = runner.invoke(app, ["sync", "--help"])

    assert shown.exit_code == 0, shown.output
    assert "resting_hr" in shown.output


def test_the_state_file_advances_as_for_any_non_failed_outcome(
    env, fake_garmin, fake_api, fresh_sync_state
) -> None:
    """A sync whose only item is a resting-HR file completes: ``last_completed`` moves to its end
    and no failed day is remembered, so the next default sync starts where the store and the
    completed run put it, not on that file's day."""
    fake = fake_garmin([], snapshots={START: _zip([("1_WELLNESS.fit", b"MON-READING")])})
    api = env(fake, fake_api(replies={b"MON-READING": _resting_hr("updated")}))

    result = _sync()

    assert result.exit_code == 0, result.output
    assert api.uploads == [b"MON-READING"]
    assert fresh_sync_state.read_bytes() == COMPLETED

    # The store's newest run is on 10-12, so the store rule and the completed run both start on
    # 10-11; a remembered day would have moved the start back to 10-10.
    newest = {"session_id": "r1", "start_time": "2026-10-12T14:00:00+00:00", "sport": "running"}
    env(fake_garmin([]), fake_api(pages=[[newest]]))

    again = runner.invoke(app, ["sync"], input=b"")

    assert again.exit_code == 0, again.output
    assert again.output.splitlines()[0] == "From 2026-10-11 to 2026-10-12", again.output
    assert "a failed item on that day" not in again.output
