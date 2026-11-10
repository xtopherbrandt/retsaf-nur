"""Breakdown-episode suggestions (F035 reference section 4): run-note hits and run gaps, those in
a recorded episode's covered span dropped, the rest grouped into candidate spans and filtered by
``since``.

**Pure, by design**, on the pattern of ``metrics/load_chart.py``: ``suggest`` takes plain rows, a
``ZoneInfo`` and an optional ``since`` and returns a dataclass; it imports neither ``config`` nor
``db``. Rows are read **by key**, so a ``sqlite3.Row`` and a plain dict are interchangeable:

- a Strava row: ``activity_id``, ``start_time``, ``activity_type``, ``name``, ``description``,
  ``private_note``, ``deleted_in_strava``;
- a run row (a stored **running** session): ``session_id``, ``start_time``, ``load_value``,
  ``load_reason``;
- an episode: ``first_day``, ``rebuild_start``, ``back_to_normal`` (``YYYY-MM-DD`` text or
  ``date``; the last two may be null).

**Note hits.** A Strava row with a non-null ``start_time``, an ``activity_type`` in F031's
``STRAVA_RUNNING_TYPES`` and ``deleted_in_strava`` false, whose name, description and private note
(nulls read as "", joined by " | ") match ``WORD_PATTERN``. A hit spans the local date of its
``start_time`` in the athlete's zone (``hrv_trend.local_day``). It serves ``matched``, each match's
text lowercased, duplicates removed, in first-occurrence order, and ``excerpt``, the first
``EXCERPT_CHARS`` characters of the joined text. A row with a null ``start_time`` is never dated
or read, but every stored row of any type counts in ``strava_rows``.

**Run gaps.** A run day is the local date of a running session unless its saved load reason is
one of the load chart's ``EXCLUSION_REASONS``; as ``load_chart._is_running`` reads it, a row with a
load value, or with no saved load at all, counts. Two consecutive run days ``GAP_DAYS`` or more
apart are a run gap spanning the earlier day to the later.

**Hidden, before grouping.** An episode's covered span is ``first_day - HIDE_DAYS`` to
``(back_to_normal, else rebuild_start, else first_day) + HIDE_DAYS``, inclusive; an open episode
(no back_to_normal) covers only to its rebuild_start, else its first_day, plus ``HIDE_DAYS``, not
to today. A note hit dated inside any covered span is dropped, and so is a run gap that meets one,
whole, even when only part of it is inside. Only what remains is grouped, so a covered hit or gap
never links a later breakdown to an episode. A grouped candidate cannot meet a covered span: two
remaining spans on opposite sides of one (at least 29 days wide) are more than ``LINK_DAYS``
apart.

**Grouping.** Spans sorted by first day, hits before gaps on the same day; a span whose first day
is on or before the group's last day + ``LINK_DAYS`` joins the group, whose last day becomes the
later of the two. Each group is one candidate.

**The ends of the calendar.** The covered span and the grouping's ``+ LINK_DAYS`` stop at
``date.min`` and ``date.max`` instead of raising. A ``start_time`` whose local date in the zone is
off the calendar (year 0001 west of UTC, year 9999 east of it) is not dated, as a null one is not:
it makes no hit and no run day, and still counts in ``strava_rows``.

**``since``.** When given, only candidates whose ``last_day`` is on or after it are served.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

from runcoach_api.metrics.hrv_trend import local_day
from runcoach_api.metrics.load_chart import EXCLUSION_REASONS
from runcoach_api.metrics.session_load import STRAVA_RUNNING_TYPES

WORD_PATTERN = re.compile(
    r"\b(?:injur|pain|sore|achill|calf|hamstring|knee|hip\b|plantar|nerve|sciatic|shin|strain|tear\b"
    r"|sick|ill\b|flu\b|covid|fever|fell\b|ankle|physio|rehab|back at it|first run)",
    re.IGNORECASE,
)
"""The note word pattern of F035 reference section 4, matched with ``re.I``."""

GAP_DAYS = 14
"""Two consecutive run days this many days apart or more are a run gap."""

LINK_DAYS = 14
"""A span whose first day is within this many days after a group's last day joins the group."""

HIDE_DAYS = 14
"""An episode's covered span reaches this many days before its first day and after its end."""

EXCERPT_CHARS = 120
"""A hit's excerpt is the first this-many characters of the joined text."""

TEXT_SEPARATOR = " | "


@dataclass(frozen=True)
class NoteHit:
    date: date
    activity_id: Any
    matched: tuple[str, ...]
    excerpt: str


@dataclass(frozen=True)
class RunGap:
    first_day: date
    last_day: date
    days: int


@dataclass(frozen=True)
class Candidate:
    first_day: date
    last_day: date
    notes: tuple[NoteHit, ...]
    run_gaps: tuple[RunGap, ...]


@dataclass(frozen=True)
class Suggestions:
    candidates: tuple[Candidate, ...]
    strava_rows: int
    notes_read: bool


def _as_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def _shift(day: date, days: int) -> date:
    """``day`` moved by ``days``, held at ``date.min`` or ``date.max`` where the calendar ends."""
    try:
        return day + timedelta(days=days)
    except OverflowError:
        return date.max if days > 0 else date.min


def _local_date(key: str, start_time: str, zone: ZoneInfo) -> date | None:
    """The local date of ``start_time`` in ``zone``, or None when that date is off the calendar."""
    try:
        return local_day(key, start_time, zone)[0]
    except OverflowError:
        return None


def _note_hits(strava_rows: list[Mapping[str, Any]], zone: ZoneInfo) -> list[NoteHit]:
    hits = []
    for row in strava_rows:
        if row["start_time"] is None:
            continue
        if row["activity_type"] not in STRAVA_RUNNING_TYPES or row["deleted_in_strava"]:
            continue
        text = TEXT_SEPARATOR.join(row[key] or "" for key in ("name", "description", "private_note"))
        matched: list[str] = []
        for match in WORD_PATTERN.finditer(text):
            word = match.group(0).lower()
            if word not in matched:
                matched.append(word)
        if not matched:
            continue
        day = _local_date(str(row["activity_id"]), row["start_time"], zone)
        if day is None:
            continue
        hits.append(NoteHit(day, row["activity_id"], tuple(matched), text[:EXCERPT_CHARS]))
    hits.sort(key=lambda h: (h.date, h.activity_id))
    return hits


def _is_run_day(row: Mapping[str, Any]) -> bool:
    return row["load_value"] is not None or row["load_reason"] not in EXCLUSION_REASONS


def _run_gaps(run_rows: Iterable[Mapping[str, Any]], zone: ZoneInfo) -> list[RunGap]:
    days = sorted(
        {
            day
            for row in run_rows
            if _is_run_day(row)
            and (day := _local_date(str(row["session_id"]), row["start_time"], zone)) is not None
        }
    )
    gaps = []
    for earlier, later in pairwise(days):
        length = (later - earlier).days
        if length >= GAP_DAYS:
            gaps.append(RunGap(earlier, later, length))
    return gaps


def _group(hits: list[NoteHit], gaps: list[RunGap]) -> list[Candidate]:
    spans: list[tuple[date, int, date, NoteHit | RunGap]] = [(h.date, 0, h.date, h) for h in hits]
    spans += [(g.first_day, 1, g.last_day, g) for g in gaps]
    spans.sort(key=lambda s: (s[0], s[1]))

    groups: list[tuple[date, date, list[NoteHit], list[RunGap]]] = []
    for first, kind, last, item in spans:
        if groups and first <= _shift(groups[-1][1], LINK_DAYS):
            g_first, g_last, notes, run_gaps = groups[-1]
            groups[-1] = (g_first, max(g_last, last), notes, run_gaps)
        else:
            groups.append((first, last, [], []))
        if kind == 0:
            groups[-1][2].append(item)
        else:
            groups[-1][3].append(item)

    return [
        Candidate(
            first_day=first,
            last_day=last,
            notes=tuple(sorted(notes, key=lambda h: (h.date, h.activity_id))),
            run_gaps=tuple(sorted(run_gaps, key=lambda g: g.first_day)),
        )
        for first, last, notes, run_gaps in groups
    ]


def _covered_spans(episodes: Iterable[Mapping[str, Any]]) -> list[tuple[date, date]]:
    spans = []
    for episode in episodes:
        first = _as_date(episode["first_day"])
        end = _as_date(episode["back_to_normal"]) or _as_date(episode["rebuild_start"]) or first
        spans.append((_shift(first, -HIDE_DAYS), _shift(end, HIDE_DAYS)))
    return spans


def suggest(
    strava_rows: Iterable[Mapping[str, Any]],
    run_rows: Iterable[Mapping[str, Any]],
    episodes: Iterable[Mapping[str, Any]],
    zone: ZoneInfo,
    since: date | None,
) -> Suggestions:
    """The candidate breakdown spans for the athlete to review, by ``first_day``."""
    strava_rows = list(strava_rows)
    covered = _covered_spans(episodes)

    def touches(first: date, last: date) -> bool:
        return any(first <= end and last >= start for start, end in covered)

    hits = [h for h in _note_hits(strava_rows, zone) if not touches(h.date, h.date)]
    gaps = [g for g in _run_gaps(run_rows, zone) if not touches(g.first_day, g.last_day)]
    candidates = [c for c in _group(hits, gaps) if since is None or c.last_day >= since]
    return Suggestions(
        candidates=tuple(candidates), strava_rows=len(strava_rows), notes_read=len(strava_rows) > 0
    )
