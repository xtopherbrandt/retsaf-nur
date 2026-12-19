"""``runcoach workout remove``: take runcoach's own workout off one local day, and nothing else.

Only the send-record entry for that day is touched (project rule ``project-garmin-writes``). Its
workout is read first: one renamed in Connect (its name no longer starts ``runcoach``) is no longer
runcoach's, so nothing is written and the entry is marked ``left_alone``. Otherwise it is
unscheduled, its state saved as ``remove_partial``, the workout deleted from the Garmin library,
and the entry dropped. Any other item Garmin holds on that day (a Garmin Coach workout, the
athlete's own) receives no call.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from runcoach_cli.commands.sessions import _printable
from runcoach_cli.garmin import GarminError, GarminWorkoutClient, NotFound
from runcoach_cli.workouts_record import SentEntry, change_entry, mark_left_alone, on_day, read_record

_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _label(day: date) -> str:
    """``Sat 19 Dec`` for 2026-12-19, independent of the computer's locale."""
    return f"{_DAYS[day.weekday()]} {day.day:02d} {_MONTHS[day.month - 1]}"


class _Changed(Exception):
    """The entry on disk is gone, or its state is no longer the one this remove last saved;
    ``current`` is the entry as found (``None`` when gone)."""

    def __init__(self, current: SentEntry | None) -> None:
        super().__init__()
        self.current = current


def _save(start: SentEntry, new: SentEntry | None) -> None:
    """Set ``start``'s entry to ``new`` (``None`` drops it) through ``change_entry``, only while the
    entry on disk is still present with ``start``'s state; otherwise raise ``_Changed`` and write
    nothing, so a change another runcoach command made meanwhile is kept."""

    def change(current: SentEntry | None) -> SentEntry | None:
        if current is None or current.workout_id != start.workout_id or current.state != start.state:
            raise _Changed(current)
        return new

    change_entry(start.workout_id, change)


def changed_line(entry: SentEntry, day: date) -> str:
    """What remove prints when its entry changed under it."""
    return (
        f"{entry.name} on {_label(day)} changed by another runcoach command; left as it is. Run "
        f"`runcoach workout remove {day.isoformat()}` again to remove it."
    )


def _unscheduled_changed_line(entry: SentEntry, day: date, gone: bool, current: SentEntry | None) -> str:
    """What remove prints when its entry changed under it after it took the workout off the calendar
    and before it deleted it from the library."""
    head = f"{entry.name} on {_label(day)} changed by another runcoach command after it was taken off the calendar"
    if gone:
        return f"{head}; it was already deleted in Connect, so nothing is left to remove."
    library = f"it is still in the Garmin workout library (id {entry.workout_id})"
    if current is None or current.state == "left_alone":
        # Neither a dropped entry nor a left-alone one is found by `workout remove` again.
        return (
            f"{head}; {library}, and `runcoach workout remove` will not find it again: delete it in Connect."
        )
    return f"{head}; {library}. Run `runcoach workout remove {day.isoformat()}` again to finish."


def remove(client: GarminWorkoutClient, day: date) -> tuple[bool, list[str]]:
    """Remove the recorded runcoach workout on the local ``day``; ``(done, lines to print)``.

    The send record is read here, and each step saves only this entry through ``change_entry``, so
    a failure part-way leaves the record saying how far the remove got and every other entry is
    kept as another command left it. When a save finds the entry gone or its state changed by
    another runcoach command, the remove stops with a line naming it and makes no further Garmin
    call. No call is retried. A ``NotFound`` on unschedule counts as unscheduled (taken off the
    calendar in Connect), and on the read or the delete as deleted. A workout whose name no longer
    starts ``runcoach`` gets no write: its entry is marked ``left_alone`` and the athlete is told to
    remove it in Connect. A ``RecordError`` from reading or saving the record propagates to the
    caller.
    """
    label = _label(day)
    entry = on_day(read_record(), day)  # AC-11: only the recorded entry; nothing else on that day
    if entry is None:
        return False, [f"No runcoach workout on {label}."]
    try:
        return _remove(client, entry, day, label)
    except _Changed:
        return False, [changed_line(entry, day)]


def _remove(client: GarminWorkoutClient, entry: SentEntry, day: date, label: str) -> tuple[bool, list[str]]:
    # Rule 1: runcoach's only while its id is recorded and its name still starts "runcoach".
    gone = False
    try:
        name = str(client.get_workout(entry.workout_id).get("workoutName") or "")
    except NotFound:
        gone = True
    except GarminError as exc:
        return False, [
            f"Could not remove {entry.name} on {label}: {_printable(str(exc))}. Nothing was changed."
        ]
    else:
        if not name.startswith("runcoach"):
            _save(entry, mark_left_alone(entry))
            line = (
                f'{entry.name} on {label} was changed in Connect (it is now named "{_printable(name)}"), so '
                "runcoach leaves it alone; remove it there. Nothing was changed."
            )
            return False, [line]

    unscheduled = False
    if entry.schedule_id is not None and entry.state != "remove_partial":
        try:
            client.unschedule(entry.schedule_id)
        except NotFound:
            pass  # AC-11/AC-13: already off the calendar; the day must not stay stuck
        except GarminError as exc:
            return False, [
                f"Could not remove {entry.name} on {label}: {_printable(str(exc))}. Nothing was changed."
            ]
        unscheduled = True
    partial = replace(entry, state="remove_partial", extra=dict(entry.extra))
    try:
        _save(entry, partial)
    except _Changed as changed:
        if not unscheduled:
            raise
        return False, [_unscheduled_changed_line(entry, day, gone, changed.current)]

    try:
        if not gone:
            client.delete_workout(entry.workout_id)
    except NotFound:
        pass
    except GarminError as exc:
        # AC-13: a part-done remove keeps the entry with its state
        line = (
            f"Could not remove {entry.name} on {label}: {_printable(str(exc))}. It is off the calendar but still "
            f"in the Garmin workout library (id {entry.workout_id}); run "
            f"`runcoach workout remove {day.isoformat()}` again to finish."
        )
        return False, [line]

    _save(partial, None)
    return True, [f"Removed {entry.name} from {label}."]
