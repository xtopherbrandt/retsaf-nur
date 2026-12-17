"""Send and remove against the edges a first review found (F045 AC-6, AC-8, AC-11, AC-13).

Each test calls the module the command calls (``workout_landed``, ``workout_remove``,
``workout_send``) with ``FakeGarminWorkouts`` from the conftest, under the conftest's ``requests`` +
``curl_cffi`` block, and ends by asserting the block saw nothing. The fake fails the test on any
call naming a workout runcoach did not send (``protected``) or on a write when writes are refused.

- A workout Garmin stores in the same whole second the send began is found (``createdDate`` is
  whole seconds; the send's start keeps microseconds).
- A schedule already gone from Garmin's calendar (taken off in Connect) does not block a remove.
- A remove reads the workout first and changes nothing when its name no longer starts
  ``runcoach`` (project-garmin-writes rule 1).
- A send whose calendar entry cannot be found after scheduling says so.

Dates are the athlete's local days: the workout day 2026-12-19 (a Saturday).
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from runcoach_cli import garmin, workouts_record
from runcoach_cli.garmin_workout import to_garmin
from runcoach_cli.workout_landed import recover_upload
from runcoach_cli.workout_remove import remove
from runcoach_cli.workout_send import send

HERE = Path(__file__).parent
TEMPO = json.loads((HERE / "fixtures" / "workout_shapes" / "tempo.json").read_text(encoding="utf-8"))
DAY = date(2026, 12, 19)
NAME = "runcoach Tempo 20:00"


@pytest.fixture(autouse=True)
def offline(garmin_block: list[str]):
    """Every test here runs under the block and ends with nothing having reached the network."""
    yield garmin_block
    assert garmin_block == [], f"a request left the test: {garmin_block}"


def _stored(workout_id: int, name: str, created: str) -> dict[str, Any]:
    body = to_garmin(TEMPO)
    body.update(workoutId=workout_id, workoutName=name, createdDate=created)
    return body


def _entry(workout_id: int, schedule_id: int | None) -> workouts_record.SentEntry:
    return workouts_record.SentEntry(
        workout_id=workout_id,
        schedule_id=schedule_id,
        day=DAY,
        name=NAME,
        shape="tempo",
        knobs={"work_s": 1200},
        rows=["tempo"],
        targets_mps=[(3.5, 3.7)],
        anchors_line=str(TEMPO["anchors_line"]),
        sent_at="2026-12-10T08:00:00+00:00",
        state="sent",
    )


def _calendar(workout_id: int, schedule_id: int) -> list[dict[str, Any]]:
    return [{"id": schedule_id, "itemType": "workout", "workoutId": workout_id, "title": NAME, "date": DAY.isoformat()}]


def test_ac8_landed_in_the_same_second_the_send_began_is_found(fake_garmin_workouts) -> None:
    # AC-8: the send began at 23:33:09.361966; Garmin stamped the landed copy 23:33:09.0 (whole
    # seconds). It is this send's upload, so it is found, read back and kept: never "not sent".
    name = to_garmin(TEMPO)["workoutName"]
    fake = fake_garmin_workouts(workouts={1001: _stored(1001, name, "2026-12-17T23:33:09.0")}, allow_writes=False)
    started = datetime(2026, 12, 17, 23, 33, 9, 361966, tzinfo=UTC)
    kept = recover_upload(fake, garmin.GarminError("bad gateway", status=502), TEMPO, set(), started)
    assert kept == 1001, fake.calls
    assert fake.named("get_workout") == [(1001,)], fake.calls
    assert fake.writes == [], fake.calls


def test_ac11_ac13_remove_when_the_schedule_is_already_gone(fake_garmin_workouts) -> None:
    # AC-11/AC-13: the athlete took the workout off the calendar in Connect, so unschedule answers
    # NotFound. That counts as unscheduled: the workout is deleted and the entry dropped, so the day
    # is free again rather than stuck on "Nothing was changed".
    workouts_record.write_record({1001: _entry(1001, 7001)})
    fake = fake_garmin_workouts(
        workouts={1001: _stored(1001, NAME, "2026-12-17T08:00:00.0")},
        unschedule_error=garmin.NotFound("schedule 7001 not found"),
    )
    entries = workouts_record.read_record()
    done, lines = remove(fake, entries, DAY)
    assert done is True, lines
    assert fake.named("unschedule") == [(7001,)], fake.calls
    assert fake.named("delete_workout") == [(1001,)], fake.calls
    assert workouts_record.read_record() == {}
    assert lines == ["Removed runcoach Tempo 20:00 from Sat 19 Dec."], lines


def test_rule1_remove_leaves_a_workout_renamed_in_connect(fake_garmin_workouts) -> None:
    # Rule 1 (AC-11): the recorded workout was renamed in Connect, so it is no longer runcoach's to
    # delete. No Garmin write; the entry is kept, marked left_alone; the line says to remove it in
    # Connect.
    workouts_record.write_record({1001: _entry(1001, 7001)})
    fake = fake_garmin_workouts(
        workouts={1001: _stored(1001, "My long tempo", "2026-12-17T08:00:00.0")},
        calendar=_calendar(1001, 7001),
        allow_writes=False,
    )
    entries = workouts_record.read_record()
    done, lines = remove(fake, entries, DAY)
    assert done is False, lines
    assert fake.named("get_workout") == [(1001,)], fake.calls
    assert fake.writes == [] and fake.violations == [], fake.calls
    record = workouts_record.read_record()
    assert list(record) == [1001] and record[1001].state == "left_alone", record
    assert len(lines) == 1 and "changed in Connect" in lines[0] and "My long tempo" in lines[0], lines
    assert "remove it there" in lines[0], lines


def test_rule1_remove_when_the_workout_is_already_gone(fake_garmin_workouts) -> None:
    # Rule 1 (AC-11): the workout was deleted in Connect (read answers NotFound): there is nothing to
    # delete. Its recorded schedule is taken off (NotFound there too counts as gone), no delete is
    # sent, and the entry is dropped.
    workouts_record.write_record({1001: _entry(1001, 7001)})
    fake = fake_garmin_workouts(unschedule_error=garmin.NotFound("schedule 7001 not found"))
    entries = workouts_record.read_record()
    done, lines = remove(fake, entries, DAY)
    assert done is True, lines
    assert fake.named("get_workout") == [(1001,)], fake.calls
    assert fake.named("delete_workout") == [], fake.calls
    assert workouts_record.read_record() == {}
    assert lines == ["Removed runcoach Tempo 20:00 from Sat 19 Dec."], lines


def test_ac6_schedule_id_not_found_is_said(fake_garmin_workouts) -> None:
    # AC-6: the schedule succeeds but the month read does not list the workout, so no schedule id is
    # recorded. The send still succeeds (exit unchanged), and one more line says the calendar entry
    # could not be confirmed and may need taking off in Connect.
    fake = fake_garmin_workouts()
    real_scheduled = fake.scheduled
    fake.scheduled = lambda year, month: [i for i in real_scheduled(year, month) if i.get("workoutId") != 1001]
    result = send(fake, TEMPO, DAY, datetime.now(UTC))
    assert result.ok is True and result.workout_id == 1001 and result.schedule_id is None, result
    assert result.lines[0].startswith("Sent."), result.lines
    assert len(result.lines) == 2, result.lines
    assert "could not be confirmed" in result.lines[1] and "Connect" in result.lines[1], result.lines
    record = workouts_record.read_record()
    assert list(record) == [1001] and record[1001].schedule_id is None, record
