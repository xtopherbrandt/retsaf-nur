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
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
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


# The lock file beside the record. Two runcoach commands (a remove and a sync's re-send, say) that
# each read the whole record, worked and wrote it all back undid each other's change; a change now
# goes through ``change_entry``, which re-reads and writes back one entry under this lock.
LOCK_FILE_NAME = "workouts-sent.json.lock"
LOCK_WAIT_S = 10.0
LOCK_STALE_S = 60.0
_LOCK_POLL_S = 0.1


def _lock_path() -> Path:
    return record_path().with_name(LOCK_FILE_NAME)


def _lock_is_stale(lock: Path) -> bool:
    """Older than ``LOCK_STALE_S`` by mtime, or (POSIX only) its PID is not alive.

    Off POSIX the age alone decides: on Windows ``os.kill(pid, 0)`` terminates the process instead
    of probing it. Raises ``FileNotFoundError`` when the lock went away meanwhile.
    """
    if time.time() - os.stat(lock).st_mtime > LOCK_STALE_S:
        return True
    if os.name != "posix":
        return False
    try:
        pid = int(lock.read_text(encoding="utf-8").split()[0])
    except (ValueError, IndexError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _lock_text() -> str:
    return f"{os.getpid()} {datetime.now(UTC).isoformat()}"


def _create_lock(lock: Path, text: str | None = None) -> bool:
    """Create the lock with ``O_EXCL`` and write ``text`` (default ``"<pid> <ISO UTC time>"``).

    ``False`` if the lock exists.
    """
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    if text is None:
        text = _lock_text()
    try:
        os.write(fd, text.encode())
    finally:
        os.close(fd)
    return True


def _read_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _unlink_if_text(path: Path, text: str) -> None:
    """Remove ``path`` only while its text is still ``text`` (a lock never deletes another holder's).

    On Windows an unlink fails while another command has the file open for its brief read; retry for
    up to a second rather than leave a lock nobody holds behind.
    """
    deadline = time.monotonic() + 1.0
    while _read_or_none(path) == text:
        try:
            os.unlink(path)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def _in_use(lock: Path) -> str:
    return (
        f"the send record at {record_path()} is in use by another runcoach command (lock {lock}); try again"
    )


def _clear_stale_breaker(breaker: Path) -> None:
    """Remove a breaker older than ``LOCK_STALE_S`` (its command crashed holding it), if unchanged."""
    judged = _read_or_none(breaker)
    try:
        old = time.time() - os.stat(breaker).st_mtime > LOCK_STALE_S
    except FileNotFoundError:
        return
    if judged is not None and old:
        _unlink_if_text(breaker, judged)


def _take_over_stale(lock: Path, judged: str, text: str | None = None) -> bool:
    """Replace the stale lock with ours (``text``) under ``<lock>.breaker``; ``True`` when taken.

    ``judged`` is the lock's text as read when it was judged stale. Only the command holding the
    breaker (``O_EXCL``) may unlink a lock, and only while the lock's text still equals ``judged``:
    a lock another command took over or released meanwhile is left alone. A lock is never moved,
    so a command that gets ``False`` keeps waiting and never leaves a lock nobody holds. On Windows
    the unlink fails while another command has the lock open for its brief read; it is retried as a
    release's is, and still refused it raises ``RecordError`` (the record is in use; try again).
    """
    breaker = lock.with_name(lock.name + ".breaker")
    mine = _lock_text()
    if not _create_lock(breaker, mine):
        _clear_stale_breaker(breaker)
        return False
    try:
        if _read_or_none(lock) != judged:
            return False
        try:
            _unlink_if_text(lock, judged)
        except PermissionError as exc:
            raise RecordError(_in_use(lock)) from exc
        # A command creating the lock in this gap (not by takeover) wins the O_EXCL; we then wait.
        return _create_lock(lock, text)
    finally:
        _unlink_if_text(breaker, mine)


# Never hold the lock across a prompt or a login: a second command would wait out the athlete's
# answer and fail. Most commands take it only for the re-read and the write (``change_entry``). Sync's
# re-send and ``runcoach ready``'s soften also hold it across their own Garmin write of one recorded
# entry (update, read-back, any put-back) and the save after it, so neither writes over the other;
# those calls are bounded by the Garmin client's own timeouts.
@contextmanager
def _record_lock(wait_s: float) -> Iterator[None]:
    lock = _lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait_s
    own = _lock_text()
    while not _create_lock(lock, own):
        try:
            judged = lock.read_text(encoding="utf-8")
            if _lock_is_stale(lock) and _take_over_stale(lock, judged, own):
                break
        except FileNotFoundError:
            continue
        if time.monotonic() >= deadline:
            raise RecordError(_in_use(lock))
        time.sleep(_LOCK_POLL_S)
    try:
        yield
    finally:
        _unlink_if_text(lock, own)


def record_lock(wait_s: float = LOCK_WAIT_S) -> AbstractContextManager[None]:
    """Hold ``workouts-sent.json.lock`` beside the record for the ``with`` block.

    Waits up to ``wait_s`` seconds for another command's lock, polling every 0.1 s, and takes over a
    stale one (see ``_lock_is_stale``). Raises ``RecordError`` naming the record and the lock when
    the wait runs out. The lock file is removed on leaving the block.
    """
    return _record_lock(wait_s)


def change_entry(workout_id: int, change: Callable[[SentEntry | None], SentEntry | None]) -> SentEntry | None:
    """Re-read the record under ``record_lock()``, set ``workout_id`` to ``change(current)``, write.

    ``change`` gets the entry as re-read (``None`` when absent); its ``None`` drops the entry. Every
    other entry is written back exactly as re-read, so a change another command made meanwhile
    survives. Returns the new entry. ``change`` runs under the lock: it must not call Garmin or
    prompt.
    """
    with record_lock():
        return change_entry_in_lock(workout_id, change)


def change_entry_in_lock(
    workout_id: int, change: Callable[[SentEntry | None], SentEntry | None]
) -> SentEntry | None:
    """``change_entry`` for a caller already inside ``record_lock()``, which is not re-entrant.

    Re-reads the record, sets ``workout_id`` to ``change(current)`` (``None`` drops it) and writes,
    keeping every other entry as re-read; returns the new entry. Never call it without the lock held.
    """
    entries = read_record()
    new = change(entries.get(workout_id))
    if new is None:
        entries.pop(workout_id, None)
    else:
        entries[workout_id] = new
    write_record(entries)
    return new


def on_day(entries: dict[int, SentEntry], day: date) -> SentEntry | None:
    """The recorded runcoach workout on the local ``day`` (lowest workout id if several), else ``None``.

    A ``left_alone`` entry is skipped: it was renamed in Connect, so it is no longer runcoach's
    (project-garmin-writes rule 1) and does not hold its day for a send or a remove.
    """
    for workout_id in sorted(entries):
        entry = entries[workout_id]
        if entry.day == day and entry.state != "left_alone":
            return entry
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


# Softened fields (F047 AC-9, AC-14). They live in ``SentEntry.extra`` so an older record reads
# unchanged: ``softened_at`` (ISO UTC), ``softened_knobs`` (the cut knobs) and ``softened_name``
# (the Garmin name after the cut). The entry's own ``knobs``, ``name``, ``targets_mps`` and ``rows``
# stay as sent: ``workout list`` reads today's range from the shape route with ``knobs``, and a cut
# knob below send's range would answer 422 there. ``is_softened`` is what the re-send walk reads
# to skip a softened entry and to refuse to write over one.

SOFTENED_AT_KEY = "softened_at"
SOFTENED_KNOBS_KEY = "softened_knobs"
SOFTENED_NAME_KEY = "softened_name"


def mark_softened(entry: SentEntry, knobs: dict[str, int], name: str, at: str) -> SentEntry:
    """``entry`` marked softened at ``at`` with the cut ``knobs`` and ``name``; state stays as it was."""
    extra = dict(entry.extra)
    extra[SOFTENED_AT_KEY] = at
    extra[SOFTENED_KNOBS_KEY] = dict(knobs)
    extra[SOFTENED_NAME_KEY] = name
    return replace(entry, extra=extra)


def is_softened(entry: SentEntry) -> bool:
    """Whether ``entry`` was softened (``softened_at`` in its extra)."""
    return SOFTENED_AT_KEY in entry.extra


def softened_at(entry: SentEntry) -> str | None:
    """When ``entry`` was softened (ISO UTC), or ``None`` when it was not."""
    value = entry.extra.get(SOFTENED_AT_KEY)
    return None if value is None else str(value)
