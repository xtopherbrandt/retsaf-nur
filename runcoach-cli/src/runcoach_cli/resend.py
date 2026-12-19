"""Sync's unattended re-send: replace the pace targets of recorded, upcoming runcoach workouts in place.

The walk follows project rule ``project-garmin-writes`` (rule 3): it only replaces the pace targets
of a workout that is in the send record, still bears its recorded ``runcoach`` name, is on Garmin's
calendar (this month or next) today or later in the athlete's timezone, was not run today, and that
nobody edited in Connect. It calls ``get_workout``, ``scheduled`` and ``update_workout`` and
nothing else: it never creates, moves, schedules, unschedules or deletes. An entry recorded outside
that window gets no call and no line. An update is Garmin's own copy with only the work steps'
targets (and the anchors line) replaced. Every update is read back; a failed or wrong one is put
back once and never retried within the run (the next sync tries again). A workout dragged to
another day in Connect has its recorded day moved with it (no Garmin write). An entry ``runcoach
ready`` softened is skipped as a non-``sent`` entry is: its recorded targets are still the uncut ones,
so the walk would read the cut copy as edited in Connect. Each update, its read-back, any put-back
and the save after them run under the send record's lock, after the entry is read again: an entry
another runcoach command changed since the walk's pending save gets no Garmin write. Every save of the
walk (a drop, a day move, a left-alone mark, the pending targets) is compare-and-set against the
walk's last-saved view of the entry, so a second sync that re-sent it meanwhile is kept as it left it.

Today's targets come from the API's shape route with the recorded knobs (the CLI computes no pace),
and "today" is the local day that route names.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Any

import httpx

from runcoach_cli import api_client, garmin
from runcoach_cli.garmin import GarminError, GarminWorkoutClient
from runcoach_cli.garmin_workout import difference, to_garmin, with_targets, work_targets
from runcoach_cli.resend_rules import copy_state, moved, range_text
from runcoach_cli.workouts_record import (
    SentEntry,
    change_entry,
    change_entry_in_lock,
    confirm_pending,
    is_softened,
    mark_left_alone,
    read_record,
    record_lock,
    set_pending,
)

# A run stored today is found among the day's sessions; one page of this size is read at a time.
SESSIONS_PAGE = 50
_STOPPING = (garmin.LoginNeeded, garmin.RateLimited, garmin.GarminUnreachable)


@dataclass(frozen=True)
class ResendReport:
    """One line per workout the walk touched or could not judge; ``failed`` makes sync exit 1."""

    lines: list[str]
    failed: bool


class _LeftAsItIs(Exception):
    """Ends one entry: another runcoach command changed it on disk while the walk worked on it."""

    def __init__(self, line: str) -> None:
        super().__init__(line)
        self.line = line


class _Stop(Exception):
    """Ends the walk; ``line`` is what sync prints."""

    def __init__(self, line: str) -> None:
        super().__init__(line)
        self.line = line


def _day_text(day: date) -> str:
    return day.strftime("%a %d %b")


def _left_line(start: SentEntry) -> str:
    return f"{start.name} ({_day_text(start.day)}) changed by another runcoach command; left as it is"


def _stop_line(exc: GarminError) -> str:
    """Sync's own words for a Garmin error that ends a run."""
    from runcoach_cli.commands import sync

    if isinstance(exc, garmin.LoginNeeded):
        return sync.LOGIN_NEEDED
    return sync._garmin_reason(exc)


def _detail(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    return str(detail) if detail is not None else resp.text[:200]


def shape_reply(api_url: str, entry: SentEntry) -> tuple[Any, str | None]:
    """The parsed ``GET /workouts/shapes/{shape}`` reply at the entry's recorded knobs, or
    ``(None, why)`` when the API cannot be reached, has no shape route, answers an error, or answers
    something that is not JSON. Each caller checks the body for what it reads."""
    try:
        resp = api_client.get_workout_shape(api_url, entry.shape, dict(entry.knobs))
    except api_client.ApiUnreachableError:
        return None, f"the API at {api_url} could not be reached"
    if resp.status_code == 404:
        return None, "the API has no workout shape route: update it"
    if resp.status_code != 200:
        return None, f"the API answered {resp.status_code}: {_detail(resp)}"
    try:
        return resp.json(), None
    except ValueError as exc:
        return None, f"the API's shape reply could not be read ({exc})"


def _window(today: date) -> tuple[date, date]:
    """The calendar window the walk reads: the first of this month, and the first of the month
    after next (exclusive)."""
    month = today.month + 2
    return date(today.year, today.month, 1), date(today.year + (month - 1) // 12, (month - 1) % 12 + 1, 1)


class _Walk:
    def __init__(self, client: GarminWorkoutClient, api_url: str, entries: dict[int, SentEntry]) -> None:
        self.client = client
        self.api_url = api_url
        self.entries = entries
        self.lines: list[str] = []
        self.failed = False
        self.shapes: dict[
            tuple[str, tuple[tuple[str, int], ...]], tuple[dict[str, Any] | None, str | None]
        ] = {}
        self.calendar: list[dict[str, Any]] | None = None
        self.runs_today: dict[str, set[str] | str] = {}

    # -- reads --------------------------------------------------------------------------------

    def shape(self, entry: SentEntry) -> tuple[dict[str, Any] | None, str | None]:
        """Today's shape body for the entry's knobs, or ``(None, reason)`` when the API cannot serve it."""
        key = (entry.shape, tuple(sorted(entry.knobs.items())))
        if key not in self.shapes:
            body, reason = shape_reply(self.api_url, entry)
            if reason is None:
                try:
                    date.fromisoformat(body["today"])
                except (ValueError, KeyError, TypeError) as exc:
                    body, reason = None, f"the API's shape reply could not be read ({exc})"
            self.shapes[key] = (body, reason)
        return self.shapes[key]

    def scheduled_day(self, entry: SentEntry, today: date) -> date | None:
        """The entry's day on Garmin's calendar (this month and the next, read once), matched on its
        workout id so a drag in Connect is followed; None when the id is on neither month's calendar
        (or its date cannot be read), so the workout cannot be shown to be upcoming."""
        if self.calendar is None:
            nxt = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
            items: list[dict[str, Any]] = []
            try:
                for year, month in ((today.year, today.month), (nxt.year, nxt.month)):
                    items += self.client.scheduled(year, month)
            except _STOPPING:
                raise
            except GarminError as exc:
                # Without the calendar no workout's day can be judged, so none is re-sent.
                raise _Stop(f"Re-send stopped: Garmin's calendar could not be read ({exc})") from exc
            self.calendar = items
        for item in self.calendar:
            if item.get("itemType") == "workout" and item.get("workoutId") == entry.workout_id:
                try:
                    return date.fromisoformat(str(item.get("date")))
                except ValueError:
                    break
        return None

    def names_run_on(self, day: date) -> set[str] | str:
        """The names of the sessions stored on the local ``day``, or the reason they could not be read."""
        key = day.isoformat()
        if key not in self.runs_today:
            names: set[str] = set()
            since: str | None = None
            try:
                while True:
                    resp = api_client.list_sessions_on(self.api_url, key, since, SESSIONS_PAGE)
                    if resp.status_code != 200:
                        raise ValueError(f"the API answered {resp.status_code}: {_detail(resp)}")
                    body = resp.json()
                    names |= {str(i.get("name")) for i in body["items"] if i.get("name") is not None}
                    cursor = body.get("next_cursor")
                    if cursor is None or cursor == since:
                        break
                    since = cursor
            except api_client.ApiUnreachableError:
                self.runs_today[key] = f"the API at {self.api_url} could not be reached"
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                self.runs_today[key] = f"today's runs could not be read ({exc})"
            else:
                self.runs_today[key] = names
        return self.runs_today[key]

    # -- one entry ----------------------------------------------------------------------------

    def save(self, workout_id: int, entry: SentEntry | None, start: SentEntry, *, expect: SentEntry) -> None:
        """Compare-and-set one entry: write ``entry`` (``None`` drops it) only while the entry on disk
        is still ``expect``, the walk's last-saved view of it (so present, in ``start``'s state and
        not softened). Otherwise what is on disk is kept unchanged and ``_LeftAsItIs`` ends this
        entry, before any further Garmin call for it: an entry another sync re-sent, or another
        command changed, since the walk read it is never written over. Only this entry is written;
        ``self.entries`` stays the walk's view and is never written whole."""

        def change(current: SentEntry | None) -> SentEntry | None:
            if current is None or current.state != start.state or is_softened(current):
                raise _LeftAsItIs(_left_line(start))
            if current != expect:
                raise _LeftAsItIs(_left_line(start))
            return entry

        try:
            change_entry(workout_id, change)
        except OSError as exc:
            self.failed = True
            raise _Stop(f"Re-send stopped: {exc}") from exc

    def read_copy(self, entry: SentEntry, label: str, start: SentEntry) -> dict[str, Any] | None:
        """Garmin's copy of the entry, or None when it was deleted in Connect (AC-5: the record
        forgets it and the removed line is printed). ``entry`` is the walk's last-saved view."""
        try:
            return self.client.get_workout(entry.workout_id)
        except garmin.NotFound:
            self.save(entry.workout_id, None, start, expect=entry)
            self.lines.append(f"{label} was removed in Connect")
            return None

    def entry(self, entry: SentEntry) -> None:
        start = entry
        body, reason = self.shape(entry)
        if body is None:
            # AC-7: an API without the route, or one that cannot answer, leaves the workout as sent.
            self.lines.append(f"{entry.name} ({_day_text(entry.day)}) left as sent: {reason}")
            return
        today = date.fromisoformat(body["today"])
        first, after_next = _window(today)
        if not first <= entry.day < after_next:
            # Rule 3 / AC-6: before this month it is past; after next month it is not yet on the
            # calendar the walk reads, and is walked once its month comes into the window. Neither
            # gets a Garmin call or a line.
            return
        day = self.scheduled_day(entry, today)
        if day is None:
            # Rule 3: on neither month's calendar, so not shown to be upcoming: left as sent. A
            # workout deleted in Connect is still dropped (AC-5), so its copy is read first.
            recorded_label = f"{entry.name} ({_day_text(entry.day)})"
            if self.read_copy(entry, recorded_label, start) is not None:
                self.lines.append(f"{recorded_label} not found on Garmin's calendar; left as sent")
            return
        if day != entry.day:
            # AC-6: the record follows a drag in Connect (no Garmin write), so `workout send <day>`'s
            # one-per-day check and `workout remove <day>` act on the day the workout is on.
            moved_entry = replace(entry, day=day)
            self.save(entry.workout_id, moved_entry, start, expect=entry)
            entry = moved_entry
        label = f"{entry.name} ({_day_text(day)})"
        # AC-6: a past workout, or one run today under its name, receives no call.
        if day < today:
            return
        if day == today:
            names = self.names_run_on(today)
            if isinstance(names, str):
                self.lines.append(f"{label} left as sent: {names}")
                return
            if entry.name in names:
                return
        if body.get("status") != "ok":
            # AC-7: an unavailable row never strips or guesses targets.
            self.lines.append(f"{label} left as sent: {entry.shape} unavailable: {body.get('reason')}")
            return

        try:
            today_json = to_garmin(body)
            new = work_targets(today_json)
            recorded = with_targets(today_json, entry.targets_mps)
        except (ValueError, KeyError, TypeError) as exc:
            self.lines.append(f"{label} left as sent: the shape does not match the record ({exc})")
            return
        pending = entry.extra.get("pending_targets")
        try:
            pending_json = None if pending is None else with_targets(today_json, [tuple(p) for p in pending])
        except ValueError:
            pending_json = None

        copy = self.read_copy(entry, label, start)
        if copy is None:
            return
        state = copy_state(copy, recorded, pending_json)
        name = str(copy.get("workoutName") or "")
        if not name.startswith("runcoach") or name != entry.name or state == "edited":
            # AC-4: a hand edit or a rename in Connect is never overwritten, now or later; a re-send
            # would write the recorded name back over a renamed copy. Compare-and-set against the
            # entry the walk compared: a copy another sync re-sent meanwhile is not an edit.
            self.save(entry.workout_id, mark_left_alone(entry), start, expect=entry)
            self.lines.append(f"{label} changed in Connect; not updated")
            return
        # AC-1: within 1 mm/s of what was sent is not moved. A copy holding the pending targets (a
        # restore that failed) is re-sent at today's targets (AC-8).
        if not moved(entry.targets_mps, new) and state == "sent":
            return

        # Rule 3: only the work steps' targets are replaced, in Garmin's own copy, so anything the
        # compare does not read (a step note added in Connect) is kept; the description carries
        # today's anchors line (AC-2). A restore puts the recorded targets back into the same copy.
        update = with_targets(copy, new)
        update["description"] = str(body["anchors_line"])
        restore = with_targets(copy, entry.targets_mps)

        # AC-2: pending first, then the in-place update, then the read-back. The pending save is
        # compare-and-set against the entry the walk read, so an entry another command removed,
        # softened or changed meanwhile gets no update.
        read = entry
        entry = set_pending(entry, new)
        self.save(entry.workout_id, entry, start, expect=read)
        # F047 AC-14: every Garmin write of this entry and the save after it happen under the record
        # lock, after re-reading the entry: an entry `runcoach ready` softened (or any command
        # changed) after the pending save gets no Garmin write, and a soften cannot land between the update
        # and its save.
        with self.held(entry, start):
            self.write(entry, new, label, day, update, restore, str(body["anchors_line"]))

    @contextmanager
    def held(self, entry: SentEntry, start: SentEntry) -> Iterator[None]:
        """Hold ``record_lock()`` while the entry on disk is still exactly ``entry`` (what the walk
        last saved); otherwise ``_LeftAsItIs`` before any Garmin call. A lock or record that cannot be
        had stops the walk."""
        stack = ExitStack()
        try:
            stack.enter_context(record_lock())
            current = read_record().get(entry.workout_id)
        except OSError as exc:
            stack.close()
            self.failed = True
            raise _Stop(f"Re-send stopped: {exc}") from exc
        with stack:
            if current != entry:
                raise _LeftAsItIs(_left_line(start))
            yield

    def save_held(self, entry: SentEntry) -> None:
        """Write ``entry`` while ``held`` holds the lock (the lock is not re-entrant)."""
        try:
            change_entry_in_lock(entry.workout_id, lambda _current: entry)
        except OSError as exc:
            self.failed = True
            raise _Stop(f"Re-send stopped: {exc}") from exc

    def write(
        self,
        entry: SentEntry,
        new: list[tuple[float, float]],
        label: str,
        day: date,
        update: dict[str, Any],
        restore: dict[str, Any],
        anchors_line: str,
    ) -> None:
        """The in-place update, its read-back, a put-back once when either fails, and the save."""
        why: str | None
        stop: GarminError | None = None
        try:
            self.client.update_workout(entry.workout_id, update)
        except GarminError as exc:
            why = str(exc) or type(exc).__name__
            if isinstance(exc, _STOPPING):
                stop = exc
        else:
            try:
                why = difference(update, self.client.get_workout(entry.workout_id))
                if why is not None:
                    why = f"Garmin's copy differs: {why}"
            except GarminError as exc:
                why = f"it could not be read back ({exc})"
                if isinstance(exc, _STOPPING):
                    stop = exc
        if why is not None:
            # AC-8: put the recorded version back once; pending stays for the next sync.
            self.failed = True
            try:
                self.client.update_workout(entry.workout_id, restore)
            except GarminError as exc:
                why = f"{why}; putting the sent version back also failed ({exc})"
            self.lines.append(f"{label} re-send failed: {why}")
            if stop is not None:
                raise _Stop(_stop_line(stop))
            return

        before, after = (
            ", ".join(parts) for parts in zip(*(range_text(b, a) for b, a in zip(entry.targets_mps, new)))
        )
        confirmed = confirm_pending(entry, datetime.now(UTC).isoformat())
        self.lines.append(
            f"Re-sent {entry.name} for {_day_text(day)}: {before} -> {after}; sync your watch to get it"
        )
        self.save_held(replace(confirmed, anchors_line=anchors_line))


def resend_all(client: GarminWorkoutClient, api_url: str) -> ResendReport:
    """Walk the send record and re-send each recorded workout whose paces moved (F046).

    An empty or missing record makes no call at all. A login needed, rate limit or unreachable
    Garmin stops the walk with sync's message; an unreadable record is reported, never read as empty.
    """
    try:
        entries = read_record()
    except OSError as exc:
        return ResendReport([f"Re-send skipped: {exc}"], True)
    if not entries:
        # AC-9: nothing recorded, nothing called.
        return ResendReport([], False)
    walk = _Walk(client, api_url, entries)
    try:
        for workout_id in sorted(entries):
            entry = entries[workout_id]
            # F047 AC-14: a softened entry gets no shape read, no Garmin call and no line. Its
            # recorded targets are the uncut ones, so the walk would read the cut copy as edited
            # in Connect and mark it left alone.
            if entry.state != "sent" or is_softened(entry):
                continue
            try:
                walk.entry(entry)
            except _LeftAsItIs as left:
                walk.lines.append(left.line)
            except _STOPPING as exc:
                walk.failed = True
                raise _Stop(_stop_line(exc)) from exc
            except GarminError as exc:
                walk.failed = True
                walk.lines.append(f"{entry.name} ({_day_text(entry.day)}) re-send failed: {exc}")
    except _Stop as stop:
        walk.failed = True
        walk.lines.append(stop.line)
    return ResendReport(walk.lines, walk.failed)
