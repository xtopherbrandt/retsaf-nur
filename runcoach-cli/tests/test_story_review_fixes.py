"""The edges the per-story gap analysis of F045 and F046 found, each pinned by a journey.

F046 (``runcoach sync``'s unattended re-send, ``project-garmin-writes`` rule 3):

- an entry recorded outside the calendar window the walk reads (before the first of this month, or
  after the end of next month) gets no Garmin call and no line;
- the re-send replaces only the work steps' targets in Garmin's own copy, so a field the compare
  does not read survives, and a copy whose end condition type or secondary target was changed in
  Connect counts as edited;
- a workout dragged to another day in Connect has its recorded day moved with it, written or not.

F045 (``runcoach workout send|remove``): the schedule failure branches, a login needed or a rate
limit while sending, remove's error branches, an upload reply with no workout id (looked for as a
timeout is, never an ``AttributeError``), and Garmin's own text printed with control characters
replaced.

The re-send tests run the real CLI against the F046 journey tests' mock API and fake
(``test_resend_on_sync.py``), with ``sync.today`` pinned to Thu 17 Dec 2026; the send and remove
tests run ``runcoach workout`` as the F045 command tests do (``test_workout_command.py``). Both
modules' helpers are reused unchanged. Every test runs under the conftest's ``requests`` +
``curl_cffi`` block and ends by asserting the block saw nothing; the fake fails loudly on a call
naming a workout it protects.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from runcoach_cli import garmin, workouts_record
from runcoach_cli.commands import sync
from runcoach_cli.workout_remove import remove
from typer.testing import CliRunner

HERE = Path(__file__).parent


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


journeys = _load_by_path("resend_journey_helpers", HERE / "test_resend_on_sync.py")
commands = _load_by_path("workout_command_helpers", HERE / "test_workout_command.py")

# The two modules' fixtures, used as they are.
env = journeys.env
garmin_class = journeys.garmin_class
cli = commands.cli
pytestmark = pytest.mark.usefixtures("fresh_sync_state")

TODAY, YESTERDAY, DAY = journeys.TODAY, journeys.YESTERDAY, journeys.DAY
WORKOUT_ID, NAME = journeys.WORKOUT_ID, journeys.NAME
SENT, MOVED = journeys.SENT, journeys.MOVED
SENT_RANGE, MOVED_RANGE = journeys.SENT_RANGE, journeys.MOVED_RANGE
_entry, _stored, _item = journeys._entry, journeys._stored, journeys._item
_write_record, _record, _sync = journeys._write_record, journeys._record, journeys._sync
_resend_lines, _same_targets, _targets = journeys._resend_lines, journeys._same_targets, journeys._targets
oracle = journeys.oracle

SEND_DAY = commands.DAY
SENT_LINE = commands.SENT_LINE
runner = CliRunner()


@pytest.fixture(autouse=True)
def offline(garmin_block: list[str]):
    """Every test here runs under the block and ends with nothing having reached the network."""
    yield garmin_block
    assert garmin_block == [], f"a request left the test: {garmin_block}"


def _work_step(workout: dict[str, Any]) -> dict[str, Any]:
    (work,) = oracle.work_steps(workout)
    return work


# ---------------------------------------------------------------------------
# F046 rule 3 and AC-6: outside the calendar window, no call and no line
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "recorded_day",
    [date(2026, 11, 28), date(2027, 2, 3)],
    ids=["previous-month", "month-after-next"],
)
def test_outside_the_calendar_window_no_call_no_line(env, recorded_day: date) -> None:
    # Rule 3 / AC-6: the walk reads Dec and Jan. An entry recorded for 28 Nov is past; one for 3 Feb
    # is not yet in reach. Neither gets a Garmin call (no calendar read, no get_workout, no write)
    # or a line, and the record is unchanged.
    _write_record(_entry(day=recorded_day))
    _api, fake, _log = env({"targets": MOVED}, {"calendar": [], "protected": {WORKOUT_ID}})

    result = _sync()

    assert result.exit_code == 0, result.output
    assert fake.violations == []
    assert fake.named("get_workout") == [] and fake.named("scheduled") == []
    assert fake.writes == []
    assert NAME not in result.output
    entry = _record()[WORKOUT_ID]
    assert entry.day == recorded_day and entry.state == "sent"
    assert _same_targets(entry.targets_mps, [SENT])


# ---------------------------------------------------------------------------
# F046 rule 3 and AC-4: only the targets are replaced, in Garmin's own copy
# ---------------------------------------------------------------------------


def _to_distance(served: dict[str, Any]) -> None:
    # The 20:00 work step made 1200 m in Connect: the value is the same number, the end condition
    # type is not.
    _work_step(served)["endCondition"] = {"conditionTypeId": 3, "conditionTypeKey": "distance"}


def _heart_rate_added(served: dict[str, Any]) -> None:
    work = _work_step(served)
    work["secondaryTargetType"] = {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"}
    work["secondaryTargetValueOne"] = 150.0
    work["secondaryTargetValueTwo"] = 165.0


@pytest.mark.parametrize(
    "edit", [_to_distance, _heart_rate_added], ids=["time-to-distance", "secondary-target"]
)
def test_ac4_end_condition_or_secondary_target_edit_left_alone(env, edit) -> None:
    # AC-4: the paces moved, but Garmin's copy was edited in Connect in a way the pace targets do
    # not show. Nothing is written, the left-alone line prints, the entry is marked.
    _write_record(_entry())
    _api, fake, _log = env({"targets": MOVED}, {"edit_on_read": {WORKOUT_ID: edit}})

    result = _sync()

    assert result.exit_code == 0, result.output
    assert fake.writes == []
    assert f"{NAME} (Sat 19 Dec) changed in Connect; not updated" in result.output.splitlines()
    assert _record()[WORKOUT_ID].state == "left_alone"


def test_rule3_resend_keeps_what_the_compare_ignores(env) -> None:
    # Rule 3 / AC-2: Garmin's copy carries a work-step description (added in Connect; the compare
    # does not read it). The re-send replaces only the targets in that copy, so the body sent and
    # the stored workout keep it, with the new targets and today's anchors line.
    stored = _stored()
    _work_step(stored)["description"] = "keep it smooth"
    _write_record(_entry())
    _api, fake, _log = env(
        {"targets": MOVED, "anchors": journeys.NEW_ANCHORS}, {"workouts": {WORKOUT_ID: stored}}
    )

    result = _sync()

    assert result.exit_code == 0, result.output
    assert _resend_lines(result.output) == [
        f"Re-sent {NAME} for Sat 19 Dec: {SENT_RANGE} -> {MOVED_RANGE}; sync your watch to get it"
    ]
    ((_id, body),) = fake.updates
    assert _work_step(body).get("description") == "keep it smooth"
    assert _same_targets(_targets(body), [MOVED])
    assert body["description"] == journeys.NEW_ANCHORS
    assert _work_step(fake.workouts[WORKOUT_ID]).get("description") == "keep it smooth"


# ---------------------------------------------------------------------------
# F046 AC-6: the record follows a drag
# ---------------------------------------------------------------------------


def test_ac6_record_day_follows_a_drag(env) -> None:
    # AC-6: 501 recorded for Sat 19 Dec was dragged to Tue 22 Dec; 502 recorded for Sun 20 Dec was
    # dragged to yesterday. Paces unchanged: no Garmin write, but each recorded day becomes the
    # calendar day, so `workout send <day>` and `workout remove <day>` act on the day it is on.
    _write_record(_entry(501, DAY, schedule_id=7101), _entry(502, date(2026, 12, 20), schedule_id=7102))
    _api, fake, _log = env(
        {"targets": SENT},
        {
            "workouts": {501: _stored(501), 502: _stored(502)},
            "calendar": [_item(501, 7101, date(2026, 12, 22)), _item(502, 7102, YESTERDAY)],
        },
    )

    result = _sync()

    assert result.exit_code == 0, result.output
    assert fake.writes == []
    assert _resend_lines(result.output) == []
    record = _record()
    assert record[501].day == date(2026, 12, 22) and record[502].day == YESTERDAY
    assert workouts_record.on_day(record, date(2026, 12, 22)).workout_id == 501
    assert workouts_record.on_day(record, DAY) is None


# ---------------------------------------------------------------------------
# F045 AC-13: the schedule failure branches
# ---------------------------------------------------------------------------


def test_ac13_schedule_raises_but_month_read_finds_it(cli, fake_garmin_workouts, library_garmin) -> None:
    # AC-13: scheduling answered 502 after Garmin stored the calendar item. The month read finds it:
    # no delete, recorded with the month-read schedule id, "Sent.", exit 0.
    fake = fake_garmin_workouts(
        schedule_error=commands._garmin_error(library_garmin, 502), schedule_lands=True
    )
    result, _opened = commands._send_tempo(cli, fake)
    assert result.exit_code == 0, result.output
    assert fake.named("delete_workout") == [], fake.calls
    assert fake.named("schedule_workout") == [(1001, SEND_DAY)], fake.calls
    assert SENT_LINE in result.output, result.output
    record = _record()
    assert list(record) == [1001] and record[1001].schedule_id == 7001, record


def test_ac13_schedule_raises_and_month_read_fails(cli, fake_garmin_workouts, library_garmin) -> None:
    # AC-13: scheduling fails and the month read after it fails too: the upload is deleted, nothing
    # is recorded, exit 1.
    fake = fake_garmin_workouts(schedule_error=commands._garmin_error(library_garmin, 502))
    real_scheduled = fake.scheduled
    reads = {"n": 0}

    def scheduled(year: int, month: int) -> list[dict[str, Any]]:
        reads["n"] += 1
        if reads["n"] > 1:  # the clash note's read succeeds; the read after the schedule fails
            fake.calls.append(("scheduled", (year, month)))
            raise garmin.GarminUnreachable("connection reset")
        return real_scheduled(year, month)

    fake.scheduled = scheduled
    result, _opened = commands._send_tempo(cli, fake)
    assert result.exit_code == 1, result.output
    assert fake.named("delete_workout") == [(1001,)], fake.calls
    assert "the calendar could not be read" in result.output, result.output
    assert commands._no_record_written()


# ---------------------------------------------------------------------------
# F045 Paths: login needed or rate limited while sending
# ---------------------------------------------------------------------------


@pytest.fixture
def send_with(prewritten_config: Path, monkeypatch: pytest.MonkeyPatch, install_mock_client):
    """``send_with(open_client)`` runs ``runcoach workout send tempo --date 2026-12-19`` with a y,
    the Garmin client coming from ``open_client()``."""
    monkeypatch.setattr(sync, "_library_missing", lambda: False)
    monkeypatch.setattr(sync, "today", lambda: TODAY)

    def run(open_client):
        from runcoach_cli.main import app

        install_mock_client(commands.ShapeApi())
        monkeypatch.setattr(sync, "_adapter", lambda: SimpleNamespace(open_client=open_client))
        result = runner.invoke(app, ["workout", "send", "tempo", "--date", SEND_DAY.isoformat()], input="y\n")
        print(f"-> exit {result.exit_code}\n{result.output}")
        return result

    return run


@pytest.mark.parametrize(
    ("status", "message"),
    [(401, sync.LOGIN_NEEDED), (429, "Garmin is limiting requests")],
    ids=["login-needed", "rate-limited"],
)
@pytest.mark.parametrize("where", ["open_client", "scheduled"])
def test_paths_login_needed_or_rate_limited_on_send(
    send_with, fake_garmin_workouts, library_garmin, status: int, message: str, where: str
) -> None:
    # F045 Paths: the adapter's own LoginNeeded (401) or RateLimited (429), raised opening the
    # client or reading the calendar during the send: sync's message, exit 1, no write, no record.
    error = commands._garmin_error(library_garmin, status)
    assert isinstance(error, garmin.LoginNeeded if status == 401 else garmin.RateLimited)
    fake = fake_garmin_workouts(allow_writes=False)

    if where == "open_client":

        def open_client():
            raise error
    else:

        def scheduled(year: int, month: int) -> list[dict[str, Any]]:
            raise error

        fake.scheduled = scheduled

        def open_client():
            return fake

    result = send_with(open_client)

    assert result.exit_code == 1, result.output
    assert message in result.output, result.output
    assert fake.writes == [] and fake.violations == [], fake.calls
    assert commands._no_record_written()
    assert SENT_LINE not in result.output


# ---------------------------------------------------------------------------
# F045 AC-13: remove's error branches, and the send read-back raising
# ---------------------------------------------------------------------------


def _send_record_entry(state: str = "sent") -> dict[int, workouts_record.SentEntry]:
    workouts_record.write_record({1001: commands._entry(1001, SEND_DAY, schedule_id=7001, state=state)})
    return workouts_record.read_record()


def _library(name: str = NAME) -> dict[int, dict[str, Any]]:
    return {1001: commands._stored(1001, name, "2026-12-17T08:00:00.0")}


def _calendar() -> list[dict[str, Any]]:
    return [
        {"id": 7001, "itemType": "workout", "workoutId": 1001, "title": NAME, "date": SEND_DAY.isoformat()}
    ]


def _raise_on_read(served: dict[str, Any]) -> None:
    raise garmin.GarminUnreachable("connection reset")


@pytest.mark.parametrize("where", ["get_workout", "unschedule"])
def test_ac13_remove_error_changes_nothing(fake_garmin_workouts, where: str) -> None:
    # AC-13: the read or the unschedule fails with an error other than not found: nothing was
    # changed, the entry is unchanged.
    _send_record_entry()
    if where == "get_workout":
        fake = fake_garmin_workouts(
            workouts=_library(), calendar=_calendar(), edit_on_read={1001: _raise_on_read}, allow_writes=False
        )
    else:
        fake = fake_garmin_workouts(
            workouts=_library(),
            calendar=_calendar(),
            unschedule_error=garmin.GarminUnreachable("connection reset"),
        )

    done, lines = remove(fake, SEND_DAY)

    assert done is False, lines
    assert len(lines) == 1 and "Nothing was changed" in lines[0], lines
    assert fake.named("delete_workout") == [], fake.calls
    record = workouts_record.read_record()
    assert list(record) == [1001] and record[1001].state == "sent", record
    assert fake.calendar == _calendar()


def test_ac13_remove_again_finishes_a_partial_remove(fake_garmin_workouts) -> None:
    # AC-13: the entry is remove_partial (off the calendar, still in the library): remove again
    # deletes the workout without another unschedule and drops the entry.
    _send_record_entry("remove_partial")
    fake = fake_garmin_workouts(workouts=_library())

    done, lines = remove(fake, SEND_DAY)

    assert done is True, lines
    assert fake.named("unschedule") == [], fake.calls
    assert fake.named("delete_workout") == [(1001,)], fake.calls
    assert workouts_record.read_record() == {}


def test_ac7_send_readback_raising_deletes_the_upload(cli, fake_garmin_workouts) -> None:
    # AC-7 / AC-13: the read-back after the upload raises a GarminError: the upload is deleted,
    # nothing is scheduled or recorded, exit 1.
    fake = fake_garmin_workouts(edit_on_read={1001: _raise_on_read})
    result, _opened = commands._send_tempo(cli, fake)
    assert result.exit_code == 1, result.output
    assert fake.named("delete_workout") == [(1001,)], fake.calls
    assert fake.named("schedule_workout") == [], fake.calls
    assert "could not be read back" in result.output, result.output
    assert commands._no_record_written()


# ---------------------------------------------------------------------------
# F045 rule 4: an upload reply with no workout id is looked for, as a timeout is
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reply", [{}, "OK"], ids=["empty-dict", "not-a-dict"])
def test_rule4_upload_reply_without_id_looks_for_what_landed(cli, fake_garmin_workouts, reply: Any) -> None:
    # Rule 4: Garmin answered 2xx but the reply holds no workout id. The upload is never re-posted:
    # the library is paged for what landed, it reads back as sent and is kept, scheduled, recorded.
    fake = fake_garmin_workouts()
    real_upload = fake.upload_workout

    def upload(body: dict[str, Any]) -> Any:
        real_upload(body)
        return reply

    fake.upload_workout = upload
    result, _opened = commands._send_tempo(cli, fake)
    assert result.exit_code == 0, result.output
    assert len(fake.uploads) == 1, fake.calls
    assert fake.named("list_workouts"), fake.calls
    assert fake.named("schedule_workout") == [(1001, SEND_DAY)], fake.calls
    assert SENT_LINE in result.output, result.output
    assert list(_record()) == [1001]


# ---------------------------------------------------------------------------
# F045: Garmin's text is printed with control characters replaced
# ---------------------------------------------------------------------------


def test_garmin_text_printed_without_control_characters(cli, fake_garmin_workouts) -> None:
    # A calendar title, a workout name and an error message come from Garmin: each prints with its
    # control characters as `?`, never as a terminal escape.
    coach = {
        "id": 6001,
        "itemType": "workout",
        "workoutId": 900,
        "title": "Coach\x1b[2J run",
        "date": SEND_DAY.isoformat(),
    }
    fake = fake_garmin_workouts(
        calendar=[coach],
        protected={900},
        schedule_error=garmin.GarminError("bad\x1b[31m gateway", status=502),
    )
    sent, _opened = commands._send_tempo(cli, fake)
    assert "\x1b" not in sent.output, repr(sent.output)
    assert '"Coach?[2J run"' in sent.output, sent.output
    assert "bad?[31m gateway" in sent.output, sent.output

    _send_record_entry()
    renamed = fake_garmin_workouts(workouts=_library("My\x1b]0;tempo"), allow_writes=False)
    _done, lines = remove(renamed, SEND_DAY)
    assert "\x1b" not in "".join(lines) and "My?]0;tempo" in lines[0], lines

    failing = fake_garmin_workouts(workouts=_library(), edit_on_read={1001: _raise_on_read_escape})
    # A fresh runcoach entry: the remove above marked 1001 left_alone, which no longer holds the day.
    _send_record_entry()
    _done, lines = remove(failing, SEND_DAY)
    assert "\x1b" not in "".join(lines) and "reset?[0m" in lines[0], lines


def _raise_on_read_escape(served: dict[str, Any]) -> None:
    raise garmin.GarminUnreachable("connection reset\x1b[0m")
