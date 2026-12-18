"""``runcoach ready``'s Garmin writes, made only after the athlete's ``y``: soften today's workout in
place, or remove it.

Project rule ``project-garmin-writes``: only a recorded workout whose name still starts ``runcoach``
and whose copy nobody edited in Connect is changed (rule 1); the soften is Garmin's own copy with
the work length cut (rule 7: ``update_workout``, same id and date), read back, and put back once
when the read-back differs or the update failed (rule 4). No call is retried. The calls made are
``get_workout`` and ``update_workout`` for a soften, and ``workout_remove.remove``'s own for a
remove; nothing is uploaded or scheduled.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import httpx

from runcoach_cli import api_client
from runcoach_cli.commands.sessions import _printable
from runcoach_cli.garmin import GarminError, GarminWorkoutClient, NotFound
from runcoach_cli.garmin_workout import difference, to_garmin, with_targets
from runcoach_cli.resend_rules import copy_state
from runcoach_cli.soften import soften_copy, soften_knobs
from runcoach_cli.workout_remove import _label, remove
from runcoach_cli.workouts_record import (
    RecordError,
    SentEntry,
    change_entry_in_lock,
    mark_softened,
    read_record,
    record_lock,
)


def _detail(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    return str(detail) if detail is not None else resp.text[:200]


def _shape(api_url: str, entry: SentEntry) -> tuple[dict[str, Any] | None, str | None]:
    """The shape body at the recorded knobs, or ``(None, why)`` when the API cannot serve it."""
    try:
        resp = api_client.get_workout_shape(api_url, entry.shape, dict(entry.knobs))
    except api_client.ApiUnreachableError:
        return None, f"the API at {api_url} could not be reached"
    if resp.status_code == 404:
        return None, "the API has no workout shape route: update it"
    if resp.status_code != 200:
        return None, f"the API answered {resp.status_code}: {_detail(resp)}"
    try:
        body = resp.json()
    except ValueError as exc:
        return None, f"the API's shape reply could not be read ({exc})"
    if not isinstance(body, dict):
        return None, "the API's shape reply could not be read (it is not an object)"
    if body.get("status") != "ok":
        return None, f"{entry.shape} unavailable: {body.get('reason')}"
    return body, None


def _iterations(body: dict[str, Any]) -> list[Any]:
    return [
        step.get("numberOfIterations")
        for segment in body.get("workoutSegments") or []
        for step in segment.get("workoutSteps") or []
        if step.get("type") == "RepeatGroupDTO"
    ]


def _readback_difference(
    update: dict[str, Any], read: dict[str, Any], shape: str, knobs: dict[str, int]
) -> str | None:
    why = difference(update, read)
    if why is None and shape == "vo2max":
        # ``difference`` compares the repeat group's end value only; a copy that kept the old
        # iteration count would still run every rep, so it is a difference too.
        counts = _iterations(read)
        if counts != [knobs["reps"]]:
            shown = counts[0] if len(counts) == 1 else counts
            why = f"repeat count {shown} vs {knobs['reps']}"
    return None if why is None else f"Garmin's copy differs: {why}"


# AC-9: on the athlete's y, Garmin's copy of today's workout is replaced by the softened one.
def soften_today(client: GarminWorkoutClient, api_url: str, entry: SentEntry) -> tuple[bool, list[str]]:
    """Soften the recorded ``entry`` in place on Garmin; ``(softened, lines to print)``.

    The caller has shown the softened workout and read the athlete's ``y``. A copy removed, renamed
    or edited in Connect, or a shape the API cannot serve, gets no write; nor does an entry another
    runcoach command changed in the send record since ``entry`` was read (it is read again under
    ``record_lock()``, which is held through the write and the softened mark). A ``RecordError`` from
    saving the record after Garmin accepted is reported in the lines.
    """
    name = entry.name
    try:
        copy = client.get_workout(entry.workout_id)
    except NotFound:
        return False, [f"{name} was removed in Connect; nothing sent"]
    except GarminError as exc:
        return False, [f"Could not soften {name}: {_printable(str(exc))}. Nothing was sent."]

    body, reason = _shape(api_url, entry)
    if body is None:
        return False, [f"{name} not softened: {reason}; nothing sent"]
    try:
        recorded = with_targets(to_garmin(body), entry.targets_mps)
    except (ValueError, KeyError, TypeError) as exc:
        return False, [f"{name} not softened: the shape does not match the record ({exc}); nothing sent"]

    # Rule 1, judged as the re-send walk judges: a rename or an edit in Connect is left alone.
    if str(copy.get("workoutName") or "") != name or copy_state(copy, recorded, None) == "edited":
        return False, [f"{name} was changed in Connect; runcoach leaves it alone"]

    try:
        knobs = soften_knobs(entry.shape, entry.knobs)
        update = soften_copy(copy, entry.shape, knobs)
    except (ValueError, KeyError, TypeError) as exc:
        return False, [f"{name} not softened: {exc}; nothing sent"]

    # F047 AC-14: the write, its read-back, any put-back and the softened mark happen under the record
    # lock, after reading the entry again: an entry a sync's re-send (or any command) changed since
    # ready read it gets no Garmin write, and a re-send cannot land between the update and the mark.
    try:
        with record_lock():
            if read_record().get(entry.workout_id) != entry:
                return False, [f"{name} changed by another runcoach command since it was read; nothing sent"]
            return _write(client, entry, copy, update, knobs)
    except RecordError as exc:
        return False, [f"{name} not softened: {_printable(str(exc))}; nothing sent"]


def _write(
    client: GarminWorkoutClient,
    entry: SentEntry,
    copy: dict[str, Any],
    update: dict[str, Any],
    knobs: dict[str, int],
) -> tuple[bool, list[str]]:
    """The update, its read-back, a put-back once when either fails, and the softened mark; the
    caller holds ``record_lock()``."""
    name = entry.name
    why: str | None
    try:
        client.update_workout(entry.workout_id, update)
    except GarminError as exc:
        why = _printable(str(exc)) or type(exc).__name__
    else:
        try:
            read = client.get_workout(entry.workout_id)
        except GarminError as exc:
            why = f"it could not be read back ({_printable(str(exc))})"
        else:
            why = _readback_difference(update, read, entry.shape, knobs)

    if why is not None:
        # Rule 4: put Garmin's copy as it was back once; never retried.
        try:
            client.update_workout(entry.workout_id, copy)
        except GarminError as exc:
            return False, [
                f"{name} soften failed: {why}; putting it back also failed ({_printable(str(exc))})"
            ]
        return False, [f"{name} soften failed: {why}; the planned workout is unchanged"]

    new_name = str(update["workoutName"])
    lines = [f"Softened {name} to {new_name} for {_label(entry.day)}; sync your watch to get it"]
    at = datetime.now(UTC).isoformat()
    try:
        saved = change_entry_in_lock(
            entry.workout_id, lambda e: None if e is None else mark_softened(e, knobs, new_name, at)
        )
    except RecordError as exc:
        lines.append(
            f"The send record could not be updated ({exc}); the next sync will report {name} as changed in Connect"
        )
        return True, lines
    if saved is None:
        lines.append(f"{name} is no longer in the send record (another runcoach command removed it)")
    return True, lines


# AC-10: on the athlete's y, today's workout is removed as `runcoach workout remove` does.
def remove_today(client: GarminWorkoutClient, day: date) -> tuple[bool, list[str]]:
    """Remove the recorded runcoach workout on the local ``day``: ``workout_remove.remove`` unchanged."""
    return remove(client, day)
