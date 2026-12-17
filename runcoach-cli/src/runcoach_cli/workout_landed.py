"""After an upload error, find what landed on Garmin; never re-post (garmin-writes rule 4).

An upload that raised may still have created the workout: a timeout or a 5xx can arrive after
Garmin stored it. ``recover_upload`` looks for that copy (exact name, id not in the send record,
created at or after the whole second the send began), reads it back, and keeps it only when it matches what was
sent. A refusal (login needed, rate limited, not found, any 4xx) created nothing, so no list read
is made. A recorded workout is never read, changed or deleted here.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime
from typing import Any

from runcoach_cli.garmin import GarminError, GarminWorkoutClient, LoginNeeded, NotFound, RateLimited
from runcoach_cli.garmin_workout import difference, to_garmin, workout_name

_PAGE = 100


def _refused(error: GarminError) -> bool:
    """A refusal created nothing: the adapter's 401/403/404/429 types, or any 4xx status."""
    if isinstance(error, (LoginNeeded, RateLimited, NotFound)):
        return True
    status = getattr(error, "status", None)
    return isinstance(status, int) and 400 <= status < 500


def _garmin_json(sent: dict[str, Any]) -> dict[str, Any]:
    """The Garmin workout JSON that was uploaded; ``sent`` is either it or the shape body."""
    return sent if "workoutSegments" in sent else to_garmin(sent)


def _created_utc(item: dict[str, Any]) -> datetime | None:
    """``createdDate`` (Garmin GMT, ``YYYY-MM-DDTHH:MM:SS.f``) as an aware UTC time, or None."""
    raw = item.get("createdDate")
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _landed_id(
    client: GarminWorkoutClient, name: str, recorded: Collection[int], since: datetime
) -> int | None:
    """The first unrecorded workout named ``name`` created at or after ``since``, else None."""
    start = 0
    while True:
        page = client.list_workouts(start, _PAGE)
        for item in page:
            workout_id = item.get("workoutId")
            if item.get("workoutName") != name or not isinstance(workout_id, int):
                continue
            if workout_id in recorded:
                continue
            created = _created_utc(item)
            if created is not None and created >= since:
                return workout_id
        if len(page) < _PAGE:
            return None
        start += _PAGE


def recover_upload(
    client: GarminWorkoutClient,
    error: GarminError,
    sent: dict[str, Any],
    recorded: Collection[int],
    started_at: datetime,
) -> int | None:
    """The id of the workout the failed upload created, when it landed and reads back as sent.

    Returns None when ``error`` is a refusal (no call made), when nothing landed, or when the
    landed copy differs from ``sent`` (that copy is deleted, since this run created it). A kept
    id is for the caller to schedule and record; this function never uploads.
    """
    # AC-8: a 4xx refusal skips the check; a timeout or 5xx looks for what landed.
    if _refused(error):
        return None
    garmin = _garmin_json(sent)
    name = str(garmin.get("workoutName") or workout_name(sent))
    since = started_at if started_at.tzinfo is not None else started_at.astimezone()
    # AC-8: createdDate is whole seconds, so a copy stored in the second the send began reads as
    # that second; compare against the start floored to the whole second.
    since = since.astimezone(UTC).replace(microsecond=0)
    landed = _landed_id(client, name, recorded, since)
    if landed is None:
        return None
    # AC-8: read back; a match is kept, a difference is undone (rule 4), never re-posted.
    if difference(garmin, client.get_workout(landed)) is None:
        return landed
    client.delete_workout(landed)
    return None
