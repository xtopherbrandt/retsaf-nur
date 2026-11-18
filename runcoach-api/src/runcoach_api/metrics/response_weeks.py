"""The week and the range of the steady-stretch response signals (F037 reference section 6, and
the ``counts`` of section 8).

**Pure, by design**, on the pattern of ``metrics/load_chart.py``: it imports neither ``config`` nor
``db`` nor ``fastapi`` and reads no clock. The route resolves the athlete's zone and local today
once per request, reads the running sessions with their saved bodies, and hands them here; the
suites drive it with hand-built dicts.

**The range** (``resolve_range``): ``from`` and ``to`` are local dates, each snapped to the Monday
to Sunday week holding it (a Sunday ``from`` starts that Sunday's Monday). With neither, the 26
weeks ending with today's week; with only ``from``, through today's week; with only ``to``, the
26 weeks ending with ``to``'s week. ``to`` before ``from`` (after snapping too, so a range whose
end week is before its start week) is refused on ``from``; more than 260 weeks is refused on
``to`` when given, else on ``from``; a range that would run off the calendar is refused the same
way. Each refusal is a ``RangeError``, a ``ValueError`` carrying the query parameter it belongs to.

**The week** (``weekly``): each session is a mapping with ``session_id``, ``start_time`` (aware
ISO text) and ``body``, the saved per-run summary or None when no row is saved. A run belongs to
the week holding the local date of its ``start_time`` in the zone (``hrv_trend.local_day``, so a
naive ``start_time`` is refused naming the session; a ``start_time`` whose conversion runs off the
calendar has no local date and is in no range, as ``episode_suggestions._local_date`` reads it).
Sessions outside the range are ignored, so the caller may pass a wider slice.

For each week: ``band_minutes`` (sum over computed runs), ``runs`` (computed runs with at least one
band minute), ``steady_minutes`` (sum), and with ``band_minutes`` >= 10 ``hr_at_reference_bpm`` and
``ef``, the ``statistics.median`` of the week's band minutes' unrounded ``hr`` and ``ef``. Below
10 both are None with ``unavailable`` ``too_few_minutes``; a week with no computed run has zeros
and ``no_runs``.

``counts`` covers the same whole weeks: one per body status (``computed``, ``not_1hz``,
``not_chest_strap``, ``no_segments``), ``not_saved`` for a session with no body, and
``older_rules`` for a body whose ``rules_version`` is below the current one; such a body is still
served and counted under its status. A status outside those four is refused naming the session
(the writer never saves one, and a silent extra key would change the reply's shape), as is a
computed body whose ``band`` list and ``band_minutes`` disagree.

Rounding happens only here, in the reply: HR and decoupling to 0.1, EF to 0.001, by Python's
``round`` (half to even) applied to the unrounded median or value. Dates are served as ISO text.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from runcoach_api.metrics.hrv_trend import local_day

DEFAULT_WEEKS = 26
MAX_WEEKS = 260
MIN_WEEK_BAND_MINUTES = 10

STATUSES = ("computed", "not_1hz", "not_chest_strap", "no_segments")
COUNT_KEYS = (*STATUSES, "not_saved", "older_rules")

_WEEK = timedelta(days=7)


class RangeError(ValueError):
    """A requested range that cannot be served; ``param`` is the query parameter it is refused on."""

    def __init__(self, param: str, message: str) -> None:
        super().__init__(message)
        self.param = param
        self.message = message


def week_monday(day: date) -> date:
    """The Monday of the Monday-to-Sunday week holding ``day``."""
    return day - timedelta(days=day.weekday())


def resolve_range(from_: date | None, to: date | None, today: date) -> tuple[date, date]:
    """The first Monday and last Sunday of the requested range (module docstring, "The range").

    ``today`` is the caller's local date in the athlete's zone."""
    end_param = "to" if to is not None else "from"
    try:
        if from_ is not None and to is not None:
            if to < from_:
                raise RangeError("from", f"to {to.isoformat()} is before from {from_.isoformat()}")
            first, last = week_monday(from_), week_monday(to) + timedelta(days=6)
        elif from_ is not None:
            first, last = week_monday(from_), week_monday(today) + timedelta(days=6)
        else:
            anchor = to if to is not None else today
            last = week_monday(anchor) + timedelta(days=6)
            first = week_monday(anchor) - (DEFAULT_WEEKS - 1) * _WEEK
    except OverflowError:
        raise RangeError(end_param, "the range runs off the calendar") from None
    if last < first:
        raise RangeError(
            "from", f"from {first.isoformat()} is after this week, which ends {last.isoformat()}"
        )
    weeks = ((last - first).days + 1) // 7
    if weeks > MAX_WEEKS:
        raise RangeError(end_param, f"the range spans {weeks} weeks; at most {MAX_WEEKS} are served")
    return first, last


def _local_date(session_id: str, start_time: str, zone: ZoneInfo) -> date | None:
    """The local date of ``start_time`` in ``zone``, or None when that date is off the calendar."""
    try:
        return local_day(session_id, start_time, zone)[0]
    except OverflowError:
        return None


def _empty_week(week_start: date) -> dict[str, Any]:
    return {
        "week_start": week_start,
        "band_minutes": 0,
        "runs": 0,
        "steady_minutes": 0,
        "band": [],
        "computed": 0,
    }


def _week_reply(week: Mapping[str, Any]) -> dict[str, Any]:
    band = week["band"]
    reply: dict[str, Any] = {
        "week_start": week["week_start"].isoformat(),
        "band_minutes": len(band),
        "runs": week["runs"],
        "steady_minutes": week["steady_minutes"],
        "hr_at_reference_bpm": None,
        "ef": None,
        "unavailable": None,
    }
    if week["computed"] == 0:
        reply["unavailable"] = "no_runs"
    elif len(band) < MIN_WEEK_BAND_MINUTES:
        reply["unavailable"] = "too_few_minutes"
    else:
        reply["hr_at_reference_bpm"] = round(statistics.median(m["hr"] for m in band), 1)
        reply["ef"] = round(statistics.median(m["ef"] for m in band), 3)
    return reply


def weekly(
    sessions: Iterable[Mapping[str, Any]],
    zone: ZoneInfo,
    first_monday: date,
    last_sunday: date,
    *,
    rules_version: int,
) -> dict[str, Any]:
    """``weeks``, ``runs`` and ``counts`` over the whole weeks ``first_monday`` to ``last_sunday``
    (module docstring, "The week"). ``rules_version`` is the per-run summary's current version."""
    if first_monday.weekday() != 0 or last_sunday.weekday() != 6 or last_sunday < first_monday:
        raise ValueError(
            f"the range {first_monday.isoformat()} to {last_sunday.isoformat()} is not whole Monday-to-Sunday weeks"
        )
    weeks: dict[date, dict[str, Any]] = {}
    monday = first_monday
    while monday <= last_sunday:
        weeks[monday] = _empty_week(monday)
        if last_sunday - monday < _WEEK:
            break
        monday += _WEEK
    counts = dict.fromkeys(COUNT_KEYS, 0)
    runs: list[tuple[date, str, str, dict[str, Any]]] = []

    for session in sessions:
        session_id = session["session_id"]
        start_time = session["start_time"]
        day = _local_date(session_id, start_time, zone)
        if day is None or not first_monday <= day <= last_sunday:
            continue
        body = session["body"]
        if body is None:
            counts["not_saved"] += 1
            continue
        status = body["status"]
        if status not in STATUSES:
            raise ValueError(
                f"session {session_id!r} has a saved response status {status!r} this view does not know"
            )
        counts[status] += 1
        if body["rules_version"] < rules_version:
            counts["older_rules"] += 1
        if status != "computed":
            continue
        band = list(body["band"])
        if len(band) != body["band_minutes"]:
            raise ValueError(
                f"session {session_id!r} has {len(band)} band minutes listed but band_minutes {body['band_minutes']!r}"
            )
        week = weeks[week_monday(day)]
        week["computed"] += 1
        week["steady_minutes"] += body["steady_minutes"]
        week["band"].extend(band)
        if band:
            week["runs"] += 1
            decoupling = body["decoupling_pct"]
            runs.append(
                (
                    day,
                    start_time,
                    session_id,
                    {
                        "session_id": session_id,
                        "local_date": day.isoformat(),
                        "steady_minutes": body["steady_minutes"],
                        "band_minutes": len(band),
                        "decoupling_pct": None if decoupling is None else round(decoupling, 1),
                        "decoupling_unavailable": body["decoupling_unavailable"],
                    },
                )
            )

    for week in weeks.values():
        week["band_minutes"] = len(week["band"])
    runs.sort(key=lambda item: (item[0], item[1], item[2]))
    return {
        "weeks": [_week_reply(week) for week in weeks.values()],
        "runs": [item[3] for item in runs],
        "counts": counts,
    }
