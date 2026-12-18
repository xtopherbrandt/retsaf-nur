"""``runcoach workout remove``: take runcoach's own workout off one local day, and nothing else.

Only the send-record entry for that day is touched (project rule ``project-garmin-writes``). Its
workout is read first: one renamed in Connect (its name no longer starts ``runcoach``) is no longer
runcoach's, so nothing is written and the entry is marked ``left_alone``. Otherwise it is
unscheduled, its state saved as ``remove_partial``, the workout deleted from the Garmin library,
and the entry dropped. Any other item Garmin holds on that day (a Garmin Coach workout, the
athlete's own) receives no call.
"""

from __future__ import annotations

from datetime import date

from runcoach_cli.commands.sessions import _printable
from runcoach_cli.garmin import GarminError, GarminWorkoutClient, NotFound
from runcoach_cli.workouts_record import SentEntry, mark_left_alone, on_day, write_record

_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _label(day: date) -> str:
    """``Sat 19 Dec`` for 2026-12-19, independent of the computer's locale."""
    return f"{_DAYS[day.weekday()]} {day.day:02d} {_MONTHS[day.month - 1]}"


def remove(
    client: GarminWorkoutClient, entries: dict[int, SentEntry], day: date
) -> tuple[bool, list[str]]:
    """Remove the recorded runcoach workout on the local ``day``; ``(done, lines to print)``.

    ``entries`` is the send record; it is changed in place and saved after each step, so a failure
    part-way leaves the record saying how far the remove got. No call is retried. A ``NotFound`` on
    unschedule counts as unscheduled (taken off the calendar in Connect), and on the read or the
    delete as deleted. A workout whose name no longer starts ``runcoach`` gets no write: its entry is
    marked ``left_alone`` and the athlete is told to remove it in Connect. A ``RecordError`` from
    saving the record propagates to the caller.
    """
    label = _label(day)
    entry = on_day(entries, day)  # AC-11: only the recorded entry; nothing else on that day
    if entry is None:
        return False, [f"No runcoach workout on {label}."]

    # Rule 1: runcoach's only while its id is recorded and its name still starts "runcoach".
    gone = False
    try:
        name = str(client.get_workout(entry.workout_id).get("workoutName") or "")
    except NotFound:
        gone = True
    except GarminError as exc:
        return False, [f"Could not remove {entry.name} on {label}: {_printable(str(exc))}. Nothing was changed."]
    else:
        if not name.startswith("runcoach"):
            entries[entry.workout_id] = mark_left_alone(entry)
            write_record(entries)
            line = (
                f"{entry.name} on {label} was changed in Connect (it is now named \"{_printable(name)}\"), so "
                "runcoach leaves it alone; remove it there. Nothing was changed."
            )
            return False, [line]

    if entry.schedule_id is not None and entry.state != "remove_partial":
        try:
            client.unschedule(entry.schedule_id)
        except NotFound:
            pass  # AC-11/AC-13: already off the calendar; the day must not stay stuck
        except GarminError as exc:
            return False, [f"Could not remove {entry.name} on {label}: {_printable(str(exc))}. Nothing was changed."]
    entry.state = "remove_partial"
    write_record(entries)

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

    del entries[entry.workout_id]
    write_record(entries)
    return True, [f"Removed {entry.name} from {label}."]
