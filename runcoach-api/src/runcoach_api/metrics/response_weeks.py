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

**The band minutes are screened** before either median (``_band_median``): a median whose minutes
hold a value that is not a finite number (a NaN, an infinity, or an integer beyond float range,
which ``json.loads`` keeps as an int; the writer saves finite floats only, so only a write from
outside the API stores one) is NaN, never a number a median hid it behind, and never an
``OverflowError`` out of an even count's mean. Each field is screened on its own: a bad ``hr``
leaves ``ef`` served. A value that is not a number at all (a string, None) is a ``TypeError``, as
before. ``GET /state`` reads a NaN weekly EF as ``estimate_not_finite``; ``GET /metrics/response``
serves it null.

**The reason** (IDEA-232, the athlete's ruling of 2026-11-20). Each week gains ``reason``: None when
its fixed value is served, else ``{"kind", "runs"}`` with ``kind`` the first that holds of
``no_running`` (the week holds no running session; ``runs`` 0), ``not_saved`` (at least one of its
running sessions has no saved row; ``runs`` the unsaved sessions), ``no_strap_1hz`` (no computed
run, and every saved row is ``not_1hz`` or ``not_chest_strap``; ``runs`` the week's running
sessions) and ``too_few_minutes`` (otherwise: computed runs under 10 band minutes, or ``no_segments``
rows, a 1 Hz strap run with no steady minute; ``runs`` the week's computed runs, an older-rules one
included). ``unavailable`` keeps its two values and their meaning. The counts come from the
sessions this function already walks, so nothing new is read.

``counts`` covers the same whole weeks: one per body status (``computed``, ``not_1hz``,
``not_chest_strap``, ``no_segments``), ``not_saved`` for a session with no body, and
``older_rules`` for a body whose ``rules_version`` is below the current one; such a body is still
served and counted under its status. A status outside those four is refused naming the session
(the writer never saves one, and a silent extra key would change the reply's shape), as is a
computed body whose ``band`` list and ``band_minutes`` disagree.

**The tied week** (F038 reference sections 2 to 4). ``run_thresholds`` gives each computed run on
the current rules the threshold known just before it: ``threshold_pace.estimate`` over the
threshold rows at the run's aware ``start_time`` less 1 us, so a qualifying race is never in its own
threshold. Every race is converted to its 60-minute pace with the one ``b`` the caller passes for
the whole read (F043 reference section 2 item 3): computed on read, so nothing saved changes when
b moves. The run is ``tied`` when that estimate is ``high`` or ``medium`` and its value, interval
ends and error are all finite (as ``GET /state`` judges ``estimate_not_finite``), ``threshold_low``
when it is ``low`` (the value kept for display, never used), else ``no_threshold``. A naive
``start_time`` is refused naming the session, and an error from ``estimate`` propagates.

``weekly`` takes that map as ``thresholds``. A computed run on older rules is ``run_fill``; a
computed run on the current rules is its entry's status, ``no_threshold`` when it has none (an entry
for a session not passed is ignored). Only a ``tied`` run's ``steady`` list is read, so a body
without one (rules version 1) is never read for it; a ``tied`` run without a ``steady`` list, a
``tied`` entry whose threshold is not a finite positive number or whose confidence is neither
``high`` nor ``medium``, an entry of an unknown status, and a tied minute whose ``hr`` or ``ef`` is
not finite (``statistics.median`` would mask a nan) are each refused naming the session. The fixed
band's minutes are screened instead (above), so a bad one never fails the fixed band's read. A run's **tied minutes** are its steady
minutes in its own band (``steady_response.in_tied_band`` at its own ``T``).

Each week gains ``tied``: ``minutes`` (tied minutes summed), ``runs`` (tied runs with at least one
tied minute), ``threshold_from_s_km`` and ``threshold_to_s_km`` (the smallest and largest ``T`` over
the runs ``runs`` counts) and ``threshold_confidence`` (the lowest confidence over the same runs,
``medium`` below ``high``), all three None when ``runs`` is 0; with ``minutes`` >= 10 ``hr_bpm`` and
``ef``, the medians of the tied minutes' unrounded ``hr`` and ``ef``, served even beside a
``run_fill`` run (ruling R7); ``runs_by_threshold``, the week's computed runs counted by ``tied``,
``threshold_low``, ``no_threshold`` and ``run_fill`` (other statuses are counted only in
``counts``); and ``unavailable``, None when served, else the first that holds of
``threshold_unreadable``, ``no_runs``, ``run_fill``, ``no_threshold`` (no tied and no
``threshold_low`` run), ``threshold_low`` (no tied run) and ``too_few_minutes``.

With ``threshold_unreadable`` every week's ``tied`` is ``threshold_unreadable`` whatever its
minutes: ``thresholds`` and ``steady`` are not read, so ``minutes`` and ``runs`` are 0, the range,
confidence and medians None, and ``runs_by_threshold`` counts only ``run_fill`` (the other runs'
thresholds are unknown).

Each run in ``runs`` gains ``threshold_s_km``, ``threshold_confidence`` and ``tied_minutes``: all
three None for an older-rules run and when the threshold is unreadable, the first two None for
``no_threshold``, and ``tied_minutes`` None unless the run is tied. A run is listed when it has a
band minute or a tied minute; the week's fixed ``runs`` still counts band minutes only.

Rounding happens only here, in the reply: HR and decoupling to 0.1, EF to 0.001, by Python's
``round`` (half to even) applied to the unrounded median or value. Dates are served as ISO text.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import MappingProxyType
from typing import Any
from zoneinfo import ZoneInfo

from runcoach_api.metrics import threshold_pace
from runcoach_api.metrics.finite import finite
from runcoach_api.metrics.hrv_trend import local_day
from runcoach_api.metrics.steady_response import in_tied_band

DEFAULT_WEEKS = 26
MAX_WEEKS = 260
MIN_WEEK_BAND_MINUTES = 10
#: The week's two fixed-band medians, each NaN when screened (module docstring, "The band minutes are
#: screened").
FIXED_MEDIANS = ("hr_at_reference_bpm", "ef")

STATUSES = ("computed", "not_1hz", "not_chest_strap", "no_segments")
COUNT_KEYS = (*STATUSES, "not_saved", "older_rules")
#: The kinds of a week's ``reason``, in the order the first that holds is taken.
REASON_KINDS = ("no_running", "not_saved", "no_strap_1hz", "too_few_minutes")
#: The saved statuses of a run recorded without a chest strap or not at 1 Hz.
NO_STRAP_1HZ_STATUSES = ("not_1hz", "not_chest_strap")

TIED = "tied"
THRESHOLD_LOW = "threshold_low"
NO_THRESHOLD = "no_threshold"
RUN_FILL = "run_fill"
THRESHOLD_UNREADABLE = "threshold_unreadable"
#: The statuses ``run_thresholds`` gives a run; ``run_fill`` is decided by ``weekly`` alone.
RUN_THRESHOLD_STATUSES = (TIED, THRESHOLD_LOW, NO_THRESHOLD)
RUNS_BY_THRESHOLD_KEYS = (*RUN_THRESHOLD_STATUSES, RUN_FILL)
#: The confidences a tied run may carry, lowest first.
TIED_CONFIDENCES = ("medium", "high")

_WEEK = timedelta(days=7)
_JUST_BEFORE = timedelta(microseconds=1)
_NO_THRESHOLDS: Mapping[str, RunThreshold] = MappingProxyType({})


@dataclass(frozen=True)
class RunThreshold:
    """The threshold known just before one run (module docstring, "The tied week").

    ``threshold_s_km`` and ``confidence`` are None for ``no_threshold``; for ``threshold_low`` they
    hold the estimate and ``low``, for display only."""

    status: str
    threshold_s_km: float | None
    confidence: str | None


def run_thresholds(
    sessions: Iterable[Mapping[str, Any]],
    threshold_rows: Iterable[Mapping[str, Any]],
    b: float,
    *,
    rules_version: int,
) -> dict[str, RunThreshold]:
    """Each computed current-rules run's ``RunThreshold``, by session id: the estimate over
    ``threshold_rows`` at its start less 1 us, every race converted with ``b`` (module docstring,
    "The tied week")."""
    rows = list(threshold_rows)
    result: dict[str, RunThreshold] = {}
    for session in sessions:
        body = session["body"]
        if body is None or body["status"] != "computed" or body["rules_version"] != rules_version:
            continue
        session_id = session["session_id"]
        start = datetime.fromisoformat(session["start_time"])
        if start.tzinfo is None or start.utcoffset() is None:
            raise ValueError(
                f"session {session_id!r} start_time is naive ({session['start_time']!r}); its threshold cannot be read"
            )
        estimate = threshold_pace.estimate(rows, start - _JUST_BEFORE, b)
        numbers = (estimate.value, estimate.interval_low, estimate.interval_high, estimate.error)
        if estimate.unavailable is not None or not all(n is not None and math.isfinite(n) for n in numbers):
            result[session_id] = RunThreshold(NO_THRESHOLD, None, None)
        elif estimate.confidence in TIED_CONFIDENCES:
            result[session_id] = RunThreshold(TIED, estimate.value, estimate.confidence)
        else:
            result[session_id] = RunThreshold(THRESHOLD_LOW, estimate.value, estimate.confidence)
    return result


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
        "sessions": 0,
        "not_saved": 0,
        "no_strap_1hz": 0,
        "tied": [],
        "tied_runs": [],
        "by_threshold": dict.fromkeys(RUNS_BY_THRESHOLD_KEYS, 0),
    }


def _tied_reply(week: Mapping[str, Any], threshold_unreadable: bool) -> dict[str, Any]:
    tied = week["tied"]
    counted = week["tied_runs"]
    by_threshold = week["by_threshold"]
    reply: dict[str, Any] = {
        "minutes": len(tied),
        "runs": len(counted),
        "threshold_from_s_km": min(t for t, _ in counted) if counted else None,
        "threshold_to_s_km": max(t for t, _ in counted) if counted else None,
        "threshold_confidence": (
            min((c for _, c in counted), key=TIED_CONFIDENCES.index) if counted else None
        ),
        "hr_bpm": None,
        "ef": None,
        "runs_by_threshold": dict(by_threshold),
        "unavailable": None,
    }
    if threshold_unreadable:
        reply["unavailable"] = THRESHOLD_UNREADABLE
    elif len(tied) >= MIN_WEEK_BAND_MINUTES:
        reply["hr_bpm"] = round(statistics.median(m["hr"] for m in tied), 1)
        reply["ef"] = round(statistics.median(m["ef"] for m in tied), 3)
    elif week["computed"] == 0:
        reply["unavailable"] = "no_runs"
    elif by_threshold[RUN_FILL] > 0:
        reply["unavailable"] = RUN_FILL
    elif by_threshold[TIED] == 0 and by_threshold[THRESHOLD_LOW] == 0:
        reply["unavailable"] = NO_THRESHOLD
    elif by_threshold[TIED] == 0:
        reply["unavailable"] = THRESHOLD_LOW
    else:
        reply["unavailable"] = "too_few_minutes"
    return reply


def _checked_entry(session_id: str, entry: RunThreshold | None) -> RunThreshold:
    """The run's entry in ``thresholds`` (``no_threshold`` when absent), refused when unusable."""
    if entry is None:
        return RunThreshold(NO_THRESHOLD, None, None)
    if entry.status not in RUN_THRESHOLD_STATUSES:
        raise ValueError(
            f"session {session_id!r} has a threshold status {entry.status!r} this view does not know"
        )
    if entry.status == TIED:
        t = finite(entry.threshold_s_km)
        if t is None or t <= 0.0:
            raise ValueError(
                f"session {session_id!r} is tied to a threshold of {entry.threshold_s_km!r}, not a finite positive pace"
            )
        if entry.confidence not in TIED_CONFIDENCES:
            raise ValueError(f"session {session_id!r} is tied at confidence {entry.confidence!r}")
    return entry


def _tied_minutes(session_id: str, body: Mapping[str, Any], threshold_s_km: float) -> list[Mapping[str, Any]]:
    """The run's steady minutes in its own tied band, each with a finite ``hr`` and ``ef``."""
    steady = body.get("steady")
    if steady is None:
        raise ValueError(f"session {session_id!r} is tied but its saved body has no steady minutes")
    tied = [m for m in steady if in_tied_band(m["gap_pace_s_km"], threshold_s_km)]
    for minute in tied:
        if finite(minute["hr"]) is None or finite(minute["ef"]) is None:
            raise ValueError(
                f"session {session_id!r} has a tied minute with hr {minute['hr']!r} and ef {minute['ef']!r}"
            )
    return tied


def _reason(week: Mapping[str, Any]) -> dict[str, Any]:
    """Why a week's fixed value is not served (module docstring, "The reason")."""
    if week["sessions"] == 0:
        return {"kind": "no_running", "runs": 0}
    if week["not_saved"] > 0:
        return {"kind": "not_saved", "runs": week["not_saved"]}
    if week["computed"] == 0 and week["no_strap_1hz"] == week["sessions"]:
        return {"kind": "no_strap_1hz", "runs": week["sessions"]}
    return {"kind": "too_few_minutes", "runs": week["computed"]}


def _band_median(values: Iterable[Any]) -> float:
    """The median of the band minutes' values, or NaN when any is not a finite number (module
    docstring, "The band minutes are screened"); a value that is not a number is a ``TypeError``."""
    numbers = list(values)
    for value in numbers:
        if not isinstance(value, int | float):
            raise TypeError(f"a band minute's value {value!r} is not a number")
    screened = [finite(value) for value in numbers]
    if any(value is None for value in screened):
        return math.nan
    return statistics.median(screened)


def _week_reply(week: Mapping[str, Any], threshold_unreadable: bool) -> dict[str, Any]:
    band = week["band"]
    tied = _tied_reply(week, threshold_unreadable)
    reply: dict[str, Any] = {
        "week_start": week["week_start"].isoformat(),
        "band_minutes": len(band),
        "runs": week["runs"],
        "steady_minutes": week["steady_minutes"],
        "hr_at_reference_bpm": None,
        "ef": None,
        "unavailable": None,
        "reason": None,
        "tied": tied,
    }
    if week["computed"] == 0:
        reply["unavailable"] = "no_runs"
    elif len(band) < MIN_WEEK_BAND_MINUTES:
        reply["unavailable"] = "too_few_minutes"
    else:
        reply["hr_at_reference_bpm"] = round(_band_median(m["hr"] for m in band), 1)
        reply["ef"] = round(_band_median(m["ef"] for m in band), 3)
    if reply["unavailable"] is not None:
        reply["reason"] = _reason(week)
    return reply


def weekly(
    sessions: Iterable[Mapping[str, Any]],
    zone: ZoneInfo,
    first_monday: date,
    last_sunday: date,
    *,
    rules_version: int,
    thresholds: Mapping[str, RunThreshold] = _NO_THRESHOLDS,
    threshold_unreadable: bool = False,
) -> dict[str, Any]:
    """``weeks``, ``runs`` and ``counts`` over the whole weeks ``first_monday`` to ``last_sunday``
    (module docstring, "The week" and "The tied week"). ``rules_version`` is the per-run summary's
    current version; ``thresholds`` is ``run_thresholds``' map, and ``threshold_unreadable`` says the
    threshold could not be read at all."""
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
        week = weeks[week_monday(day)]
        week["sessions"] += 1
        body = session["body"]
        if body is None:
            counts["not_saved"] += 1
            week["not_saved"] += 1
            continue
        status = body["status"]
        if status not in STATUSES:
            raise ValueError(
                f"session {session_id!r} has a saved response status {status!r} this view does not know"
            )
        counts[status] += 1
        if body["rules_version"] < rules_version:
            counts["older_rules"] += 1
        if status in NO_STRAP_1HZ_STATUSES:
            week["no_strap_1hz"] += 1
        if status != "computed":
            continue
        band = list(body["band"])
        if len(band) != body["band_minutes"]:
            raise ValueError(
                f"session {session_id!r} has {len(band)} band minutes listed but band_minutes {body['band_minutes']!r}"
            )
        week["computed"] += 1
        week["steady_minutes"] += body["steady_minutes"]
        week["band"].extend(band)
        if band:
            week["runs"] += 1
        threshold_s_km = confidence = tied_minutes = None
        if body["rules_version"] < rules_version:
            week["by_threshold"][RUN_FILL] += 1
        elif not threshold_unreadable:
            entry = _checked_entry(session_id, thresholds.get(session_id))
            week["by_threshold"][entry.status] += 1
            threshold_s_km, confidence = entry.threshold_s_km, entry.confidence
            if entry.status == TIED:
                tied = _tied_minutes(session_id, body, entry.threshold_s_km)
                tied_minutes = len(tied)
                week["tied"].extend(tied)
                if tied:
                    week["tied_runs"].append((entry.threshold_s_km, entry.confidence))
        if band or tied_minutes:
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
                        "threshold_s_km": threshold_s_km,
                        "threshold_confidence": confidence,
                        "tied_minutes": tied_minutes,
                    },
                )
            )

    for week in weeks.values():
        week["band_minutes"] = len(week["band"])
    runs.sort(key=lambda item: (item[0], item[1], item[2]))
    return {
        "weeks": [_week_reply(week, threshold_unreadable) for week in weeks.values()],
        "runs": [item[3] for item in runs],
        "counts": counts,
    }
