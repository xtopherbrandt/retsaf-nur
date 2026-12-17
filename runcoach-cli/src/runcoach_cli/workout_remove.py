"""``runcoach workout remove``: take runcoach's own workout off one local day, and nothing else.

Only the send-record entry for that day is touched (project rule ``project-garmin-writes``): it is
unscheduled, its state saved as ``remove_partial``, the workout deleted from the Garmin library,
and the entry dropped. Any other item Garmin holds on that day (a Garmin Coach workout, the
athlete's own) receives no call.
"""

from __future__ import annotations

from datetime import date

from runcoach_cli.garmin import GarminError, GarminWorkoutClient, NotFound
from runcoach_cli.workouts_record import SentEntry, on_day, write_record

_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _label(day: date) -> str:
    """``Fri 19 Dec``, independent of the computer's locale."""
    return f"{_DAYS[day.weekday()]} {day.day:02d} {_MONTHS[day.month - 1]}"


def remove(
    client: GarminWorkoutClient, entries: dict[int, SentEntry], day: date
) -> tuple[bool, list[str]]:
    """Remove the recorded runcoach workout on the local ``day``; ``(done, lines to print)``.

    ``entries`` is the send record; it is changed in place and saved after each step, so a failure
    part-way leaves the record saying how far the remove got. No call is retried. A ``NotFound`` on
    delete counts as deleted. A ``RecordError`` from saving the record propagates to the caller.
    """
    label = _label(day)
    entry = on_day(entries, day)  # AC-11: only the recorded entry; nothing else on that day
    if entry is None:
        return False, [f"No runcoach workout on {label}."]

    if entry.schedule_id is not None and entry.state != "remove_partial":
        try:
            client.unschedule(entry.schedule_id)
        except GarminError as exc:
            return False, [f"Could not remove {entry.name} on {label}: {exc}. Nothing was changed."]
    entry.state = "remove_partial"
    write_record(entries)

    try:
        client.delete_workout(entry.workout_id)
    except NotFound:
        pass
    except GarminError as exc:
        # AC-13: a part-done remove keeps the entry with its state
        line = (
            f"Could not remove {entry.name} on {label}: {exc}. It is off the calendar but still "
            f"in the Garmin workout library (id {entry.workout_id}); run "
            f"`runcoach workout remove {day.isoformat()}` again to finish."
        )
        return False, [line]

    del entries[entry.workout_id]
    write_record(entries)
    return True, [f"Removed {entry.name} from {label}."]
