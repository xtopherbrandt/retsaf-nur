"""The attended send, after the athlete's y: clash note, upload, read back, schedule, record.

Every Garmin call here goes through a ``GarminWorkoutClient``. Nothing is retried, and only the
workout uploaded in this call is ever changed or deleted (project rule ``project-garmin-writes``):
a Garmin Coach workout or the athlete's own on the same day is read for the clash note and
nothing else. An upload error propagates unchanged with nothing recorded; the caller looks for
what landed and hands a kept id to ``finish``.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from runcoach_cli.commands.sessions import _printable
from runcoach_cli.garmin import GarminError, GarminWorkoutClient
from runcoach_cli.garmin_workout import difference, to_garmin, work_targets
from runcoach_cli.workouts_record import SentEntry, change_entry


@dataclass(frozen=True)
class SendResult:
    """What the send did. ``ok`` only when the workout is on the calendar and recorded."""

    ok: bool
    lines: list[str]
    workout_id: int | None
    schedule_id: int | None


def _day_text(day: date) -> str:
    return day.strftime("%a %d %b")


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _workout_items(items: list[dict[str, Any]], day: date) -> list[dict[str, Any]]:
    """The month's calendar items of type workout on ``day`` (activities and notes are not workouts)."""
    return [i for i in items if i.get("itemType") == "workout" and i.get("date") == day.isoformat()]


def clash_note(client: GarminWorkoutClient, day: date, recorded: Collection[int]) -> str | None:
    """The note for a workout runcoach did not send already on ``day``, else ``None``. Reads only."""
    # AC-9: only workout items that are not in the send record count.
    items = client.scheduled(day.year, day.month)
    others = [i for i in _workout_items(items, day) if i.get("workoutId") not in recorded]
    if not others:
        return None
    names = " and ".join(f'"{_printable(str(i.get("title") or "a workout"))}"' for i in others)
    return (
        f"Note: Garmin's calendar already has {names} on {_day_text(day)}. "
        "Both will be there; pick one on the watch."
    )


def _schedule_id(client: GarminWorkoutClient, workout_id: int, day: date) -> tuple[bool | None, int | None]:
    """Whether ``workout_id`` is on ``day``'s calendar (None when the month cannot be read), and its
    schedule id."""
    try:
        items = client.scheduled(day.year, day.month)
    except GarminError:
        return None, None
    for item in _workout_items(items, day):
        if item.get("workoutId") == workout_id:
            return True, _int_or_none(item.get("id"))
    return False, None


def _undo_upload(client: GarminWorkoutClient, workout_id: int) -> str:
    try:
        client.delete_workout(workout_id)
    except GarminError as exc:
        return f"It could not be deleted ({_printable(str(exc))}); delete Garmin workout {workout_id} in Connect."
    return f"The uploaded workout {workout_id} was deleted."


def _rows(body: dict[str, Any]) -> list[str]:
    """The paces row of each work step, in step order (a repeat's work step once)."""
    rows: list[str] = []

    def walk(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            if node.get("role") == "work" and not node.get("children"):
                rows.append(str((node.get("intensity") or {}).get("row")))
            walk(node.get("children") or [])

    walk(body["steps"])
    return rows


def _knobs(body: dict[str, Any]) -> dict[str, int]:
    return {k: v for k, v in (body.get("knobs") or {}).items() if isinstance(v, int) and not isinstance(v, bool)}


def _finish(
    client: GarminWorkoutClient,
    garmin_json: dict[str, Any],
    workout_id: int,
    day: date,
    body: dict[str, Any],
    sent_at: datetime,
) -> SendResult:
    name = str(garmin_json["workoutName"])
    when = _day_text(day)
    try:
        client.schedule_workout(workout_id, day)
    except GarminError as exc:
        # AC-13: look for it on the calendar; never post the schedule again.
        on_calendar, schedule_id = _schedule_id(client, workout_id, day)
        if not on_calendar:
            seen = "it is not on the calendar" if on_calendar is False else "the calendar could not be read"
            line = f"Scheduling {name} for {when} failed ({_printable(str(exc))}); {seen}. {_undo_upload(client, workout_id)}"
            return SendResult(False, [line], workout_id, None)
    else:
        # AC-6: the schedule id comes from the month read, matched on the workout id.
        _, schedule_id = _schedule_id(client, workout_id, day)

    entry = SentEntry(
        workout_id=workout_id,
        schedule_id=schedule_id,
        day=day,
        name=name,
        shape=str(body["name"]),
        knobs=_knobs(body),
        rows=_rows(body),
        targets_mps=work_targets(garmin_json),
        anchors_line=str(body["anchors_line"]),
        sent_at=sent_at.isoformat(),
        state="sent",
    )
    try:
        # Only this entry is written, under the record's lock: an entry another runcoach command
        # changed while this send uploaded is kept as it left it.
        change_entry(workout_id, lambda _current: entry)
    except OSError as exc:
        # AC-13: the record write failed; name both Garmin ids so the athlete can find them.
        line = (
            f"{name} is on your Garmin calendar for {when}, but the send record could not be saved "
            f"({exc}). Garmin workout id {workout_id}, schedule id {schedule_id}."
        )
        return SendResult(False, [line], workout_id, schedule_id)
    lines = [f"Sent. It is on your Garmin calendar for {when}; sync your watch to get it."]
    if schedule_id is None:
        # AC-6: no schedule id recorded, so a later remove can delete only the workout.
        lines.append(
            "Its calendar entry could not be confirmed, so `runcoach workout remove` will delete only "
            "the workout; you may need to take it off the calendar in Garmin Connect."
        )
    return SendResult(True, lines, workout_id, schedule_id)


def finish(
    client: GarminWorkoutClient,
    garmin_json: dict[str, Any],
    workout_id: int,
    day: date,
    body: dict[str, Any],
) -> SendResult:
    """Schedule ``workout_id`` (uploaded and read back as ``garmin_json``) on ``day`` and record it."""
    return _finish(client, garmin_json, workout_id, day, body, datetime.now(UTC))


def send(
    client: GarminWorkoutClient,
    body: dict[str, Any],
    day: date,
    started_at: datetime,
) -> SendResult:
    """Upload the workout ``body`` maps to once, read it back, then schedule and record it.

    A ``GarminError`` from the upload propagates unchanged and nothing is recorded. A 2xx reply
    with no workout id (``{}``, or not a dict) raises a ``GarminError`` too, so the caller looks for
    what landed as it does after a timeout (rule 4), never re-posting.
    """
    garmin_json = to_garmin(body)
    created = client.upload_workout(garmin_json)
    workout_id = _int_or_none(created.get("workoutId")) if isinstance(created, dict) else None
    if workout_id is None:
        raise GarminError(f"Garmin's upload reply held no workout id for {garmin_json['workoutName']}")

    # AC-7: a read-back that differs is undone; nothing is scheduled or recorded.
    try:
        read = client.get_workout(workout_id)
        differs = difference(garmin_json, read)
    except GarminError as exc:
        differs = f"it could not be read back ({_printable(str(exc))})"
    if differs is not None:
        line = (
            f"Garmin's copy of {garmin_json['workoutName']} differs from what was sent: {differs}. "
            f"{_undo_upload(client, workout_id)} Nothing was scheduled."
        )
        return SendResult(False, [line], workout_id, None)
    return _finish(client, garmin_json, workout_id, day, body, started_at)
