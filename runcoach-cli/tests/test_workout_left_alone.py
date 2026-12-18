"""A ``left_alone`` entry no longer holds its day (F045 AC-3, AC-9, AC-11).

A runcoach workout renamed in Connect is marked ``left_alone`` in the send record: it is no longer
runcoach's (project-garmin-writes rule 1). Such an entry does not count as the day's runcoach
workout: ``workout send`` on that day uploads instead of refusing, the clash note names the renamed
workout like any other workout runcoach did not send, and ``workout remove`` on that day says there
is no runcoach workout and opens no Garmin client.

Each test runs the real CLI through the ``cli`` fixture of ``test_workout_command.py`` (a mock API
serving the shape fixtures, ``FakeGarminWorkouts`` handed in through ``sync._adapter``) under the
conftest's ``requests`` + ``curl_cffi`` block, and ends by asserting the block saw nothing. The
renamed workout is ``protected`` in the fake, so any call naming it fails the test.

Dates are the athlete's local days: today 2026-12-17, the workout day 2026-12-19 (a Saturday).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from runcoach_cli import workouts_record


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


command_tests = _load_by_path("workout_command_helpers", Path(__file__).parent / "test_workout_command.py")

# The command tests' fixtures, used as they are (``offline`` is autouse: nothing reaches the network).
cli = command_tests.cli
offline = command_tests.offline

DAY, DAY_TEXT, SENT_LINE = command_tests.DAY, command_tests.DAY_TEXT, command_tests.SENT_LINE
_entry, _record, _send_tempo, _stored = (
    command_tests._entry,
    command_tests._record,
    command_tests._send_tempo,
    command_tests._stored,
)

# The renamed workout: runcoach sent it as "runcoach Tempo 20:00"; the athlete renamed it in Connect.
RENAMED_ID, RENAMED_SCHEDULE_ID = 500, 7000
RENAMED_NAME = "Saturday tempo with Sam"


def _left_alone_record() -> None:
    workouts_record.write_record(
        {RENAMED_ID: _entry(RENAMED_ID, DAY, schedule_id=RENAMED_SCHEDULE_ID, state="left_alone")}
    )


@pytest.fixture
def renamed_on_garmin(fake_garmin_workouts):
    """A fake Garmin holding the renamed workout in its library and on the day's calendar."""

    def make():
        return fake_garmin_workouts(
            workouts={RENAMED_ID: _stored(RENAMED_ID, RENAMED_NAME, "2026-12-10T08:00:00.0")},
            calendar=[
                {
                    "id": RENAMED_SCHEDULE_ID,
                    "itemType": "workout",
                    "workoutId": RENAMED_ID,
                    "title": RENAMED_NAME,
                    "date": DAY.isoformat(),
                }
            ],
            protected={RENAMED_ID, RENAMED_SCHEDULE_ID},
        )

    return make


def test_send_on_a_day_holding_only_a_left_alone_entry(cli, renamed_on_garmin) -> None:
    # AC-3: only a runcoach workout holds its day; a left_alone entry is not one, so y uploads once,
    # schedules, and records the new workout beside the left_alone entry, which is kept unchanged.
    _left_alone_record()
    fake = renamed_on_garmin()
    result, _opened = _send_tempo(cli, fake)
    assert result.exit_code == 0, result.output
    assert "remove it first" not in result.output, result.output
    assert len(fake.named("upload_workout")) == 1, fake.calls
    assert fake.named("schedule_workout") == [(1001, DAY)], fake.calls
    assert SENT_LINE in result.output, result.output
    record = _record()
    assert sorted(record) == [RENAMED_ID, 1001], record
    assert record[RENAMED_ID].state == "left_alone", record[RENAMED_ID]
    assert record[1001].state == "sent", record[1001]


def test_clash_note_names_the_renamed_workout(cli, renamed_on_garmin) -> None:
    # AC-9: the renamed workout is not runcoach's, so it counts as a workout runcoach did not send:
    # the note names it by its Connect name and it receives no call.
    _left_alone_record()
    fake = renamed_on_garmin()
    result, _opened = _send_tempo(cli, fake)
    assert result.exit_code == 0, result.output
    note = (
        f'Note: Garmin\'s calendar already has "{RENAMED_NAME}" on {DAY_TEXT}. '
        "Both will be there; pick one on the watch."
    )
    assert note in result.output, result.output
    assert fake.violations == [], fake.violations


def test_remove_on_a_day_holding_only_a_left_alone_entry(cli) -> None:
    # AC-11: a day holding only a left_alone entry has no recorded runcoach workout: remove prints
    # that, exits 1, opens no Garmin client and leaves the record as it was.
    _left_alone_record()
    before = _record()
    result, opened = cli(["remove", DAY.isoformat()], fake=None, input="y\n")
    assert result.exit_code == 1, result.output
    assert f"No runcoach workout on {DAY_TEXT}." in result.output, result.output
    assert opened == [], opened
    assert _record() == before
