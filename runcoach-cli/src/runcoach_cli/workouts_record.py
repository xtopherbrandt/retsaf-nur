"""The send record ``workouts-sent.json``: the workouts runcoach put on the athlete's Garmin account.

It sits beside the CLI config (and ``sync-state.json``), keyed by the Garmin workout id as a
string, written atomically (a temporary file in the same folder, then a replace). A Garmin item is
runcoach's only when its id is in this record (project rule ``project-garmin-writes``), so an
unreadable record raises instead of reading as empty: an empty record would let a second send land
on a day that already holds one.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any, Literal

from runcoach_cli import config

RECORD_FILE_NAME = "workouts-sent.json"

State = Literal["sent", "left_alone", "remove_partial"]
_STATES = ("sent", "left_alone", "remove_partial")
_KNOWN_KEYS = (
    "workout_id",
    "schedule_id",
    "day",
    "name",
    "shape",
    "knobs",
    "rows",
    "targets_mps",
    "anchors_line",
    "sent_at",
    "state",
)


class RecordError(OSError):
    """The send record exists but cannot be read, or cannot be written; the message names the path."""


@dataclass
class SentEntry:
    """One sent workout. ``targets_mps`` holds, per work step, ``(slower, faster)`` in m/s as sent
    (Garmin's ``targetValueOne``, ``targetValueTwo``). ``extra`` keeps keys this version does not
    know, written back unchanged."""

    workout_id: int
    schedule_id: int | None
    day: date
    name: str
    shape: str
    knobs: dict[str, int]
    rows: list[str]
    targets_mps: list[tuple[float, float]]
    anchors_line: str
    sent_at: str
    state: State
    extra: dict[str, Any] = field(default_factory=dict)


def record_path() -> Path:
    """``workouts-sent.json`` beside the CLI config file, resolved from ``config.CONFIG_PATH`` at each call."""
    return config.CONFIG_PATH.parent / RECORD_FILE_NAME


def _int(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} {value!r} is not a whole number")
    return value


def _entry(key: str, body: Any) -> SentEntry:
    if not isinstance(body, dict):
        raise ValueError(f"entry {key!r} is not an object")
    missing = [name for name in _KNOWN_KEYS if name not in body]
    if missing:
        raise ValueError(f"entry {key!r} lacks {', '.join(missing)}")
    workout_id = _int(body["workout_id"], "workout_id")
    if str(workout_id) != key:
        raise ValueError(f"entry {key!r} holds workout_id {workout_id}")
    schedule_id = None if body["schedule_id"] is None else _int(body["schedule_id"], "schedule_id")
    if body["state"] not in _STATES:
        raise ValueError(f"entry {key!r} has state {body['state']!r}")
    knobs = body["knobs"]
    if not isinstance(knobs, dict):
        raise ValueError(f"entry {key!r} knobs is not an object")
    rows = body["rows"]
    if not isinstance(rows, list) or not all(isinstance(row, str) for row in rows):
        raise ValueError(f"entry {key!r} rows is not a list of text")
    targets = body["targets_mps"]
    if not isinstance(targets, list) or not all(
        isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, (int, float)) for v in pair)
        for pair in targets
    ):
        raise ValueError(f"entry {key!r} targets_mps is not a list of [slower, faster] pairs")
    for name in ("name", "shape", "anchors_line", "sent_at", "day"):
        if not isinstance(body[name], str):
            raise ValueError(f"entry {key!r} {name} is not text")
    return SentEntry(
        workout_id=workout_id,
        schedule_id=schedule_id,
        day=date.fromisoformat(body["day"]),
        name=body["name"],
        shape=body["shape"],
        knobs={str(k): _int(v, f"knob {k}") for k, v in knobs.items()},
        rows=list(rows),
        targets_mps=[(float(a), float(b)) for a, b in targets],
        anchors_line=body["anchors_line"],
        sent_at=body["sent_at"],
        state=body["state"],
        extra={k: v for k, v in body.items() if k not in _KNOWN_KEYS},
    )


def read_record() -> dict[int, SentEntry]:
    """The recorded workouts by Garmin workout id; ``{}`` when the file does not exist.

    Raises ``RecordError`` naming the path when the file exists but cannot be read or parsed.
    """
    path = record_path()
    if not path.exists():
        return {}
    try:
        body = json.loads(path.read_bytes().decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError("it is not an object keyed by workout id")
        entries = {}
        for key, value in body.items():
            entry = _entry(key, value)
            entries[entry.workout_id] = entry
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise RecordError(f"the send record at {path} could not be read: {exc}") from exc
    return entries


def _body(entry: SentEntry) -> dict[str, Any]:
    body: dict[str, Any] = dict(entry.extra)
    body.update(
        workout_id=entry.workout_id,
        schedule_id=entry.schedule_id,
        day=entry.day.isoformat(),
        name=entry.name,
        shape=entry.shape,
        knobs=dict(entry.knobs),
        rows=list(entry.rows),
        targets_mps=[[slower, faster] for slower, faster in entry.targets_mps],
        anchors_line=entry.anchors_line,
        sent_at=entry.sent_at,
        state=entry.state,
    )
    return body


def write_record(entries: dict[int, SentEntry]) -> None:
    """Save ``entries`` atomically; raises ``RecordError`` naming the path when it cannot."""
    path = record_path()
    body = {str(workout_id): _body(entry) for workout_id, entry in sorted(entries.items())}
    temp = path.with_name(f".{RECORD_FILE_NAME}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp.write_bytes(json.dumps(body, indent=2).encode("utf-8"))
        os.replace(temp, path)
    except OSError as exc:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise RecordError(f"could not save the send record at {path}: {exc}") from exc


def on_day(entries: dict[int, SentEntry], day: date) -> SentEntry | None:
    """The recorded workout on the local ``day`` (lowest workout id if several), else ``None``."""
    for workout_id in sorted(entries):
        if entries[workout_id].day == day:
            return entries[workout_id]
    return None


# Re-send fields. They live in ``SentEntry.extra`` so a record written before re-sends existed reads
# unchanged: ``pending_targets`` (per work step ``[slower, faster]`` in m/s, recorded before an
# update and kept until a read-back confirms it) and ``last_resent_at`` (ISO UTC). Each function
# returns a new entry; the caller writes the record.

PENDING_KEY = "pending_targets"
LAST_RESENT_KEY = "last_resent_at"


def set_pending(entry: SentEntry, targets: list[tuple[float, float]]) -> SentEntry:
    """``entry`` with ``targets`` (per work step ``(slower, faster)`` m/s) recorded as pending."""
    extra = dict(entry.extra)
    extra[PENDING_KEY] = [[float(slower), float(faster)] for slower, faster in targets]
    return replace(entry, extra=extra)


def pending_targets(entry: SentEntry) -> list[tuple[float, float]] | None:
    """The pending targets as ``(slower, faster)`` m/s pairs, or ``None`` when none are pending."""
    pending = entry.extra.get(PENDING_KEY)
    if pending is None:
        return None
    return [(float(slower), float(faster)) for slower, faster in pending]


def confirm_pending(entry: SentEntry, at: str) -> SentEntry:
    """``entry`` with its pending targets made the sent ones, pending cleared, ``last_resent_at`` = ``at``.

    Raises ``ValueError`` when nothing is pending: confirming would record targets never sent.
    """
    pending = pending_targets(entry)
    if pending is None:
        raise ValueError(f"workout {entry.workout_id} has no pending targets to confirm")
    extra = {k: v for k, v in entry.extra.items() if k != PENDING_KEY}
    extra[LAST_RESENT_KEY] = at
    return replace(entry, targets_mps=pending, extra=extra)


def mark_left_alone(entry: SentEntry) -> SentEntry:
    """``entry`` in state ``left_alone``: edited in Connect, never written again."""
    return replace(entry, state="left_alone", extra=dict(entry.extra))
