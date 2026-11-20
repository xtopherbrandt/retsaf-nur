"""The durability determinant: a level, a trend and the served entry over the saved fades of 26
local weeks (F040 reference sections 3-5, with the planning correction of 2026-11-20 on
``rows_unreadable`` and the unavailable order).

**Pure, by design**: it imports neither the store nor the configuration nor the web layer, and
reads no clock. The ``/state`` read hands it the running sessions with their saved response body,
their live ``activity_tag``, ``timer_time_s`` and summary ``duration_s``; ``as_of`` and the zone
come from the caller.

**Weeks.** Local Monday weeks in ``zone``; W0 holds ``as_of``'s local date and Wk is the week k
before. A run belongs to the week holding the local date of its ``start_time``
(``hrv_trend.local_day``, so a naive ``start_time`` is refused naming the session; one whose
conversion runs off the calendar is in no week). Runs starting after ``as_of`` are dropped (the
read also bounds them; this is the module's own guard), and runs outside W-25 .. W0 are ignored.

**Qualifying.** A body that is a mapping with ``status`` ``computed``, ``rules_version`` equal to
the current one, a ``fade`` mapping with a numeric ``fade_pct``, on a run whose ``activity_tag``
is not ``race``. The tag is matched as stored, exactly as the race reader matches it
(``race_tags.RACE_TAG``): ``"Race"`` and ``None`` are not the race tag. The tag is live and never
saved in the body, so a tag change moves a run in or out with no refill.

**Levels.** window(Wk) = qualifying runs of Wk-11 .. Wk; prior(Wk) = Wk-23 .. Wk-12; a level is
the ``statistics.median`` of the ``fade_pct`` values when there are ``MIN_RUNS`` or more, else
None. The served value is level(W0), unrounded; a negative fade (and -0.0) is kept as it is.

**not_filled** (ruling R7) counts the non-race runs of W-11 .. W0 that are long
(``long_run_fade.long_enough``: the timer, or ``duration_s`` for a null or non-finite timer, at
least 5400 s) and whose body is a mapping with an older ``rules_version``, whatever its status or
``fade``. A run with no body is not counted (F037's ``not_saved``).

**Trend.** delta_k = round(level(Wk) - prior(Wk), 9) for k = 0, 1, 2; ``unknown`` when any of the
six levels is None, ``improving`` when every delta <= -1.0 (the fade shrinks), ``declining`` when
every delta >= 1.0, else ``stable``. ``change`` is delta_0, ``checks`` the three deltas, W0 first.

**Unavailable, the first that holds:**

1. ``rows_unreadable``: in W-23 .. W0 (after the as-of guard, whatever the tag), a body that is not
   a mapping (the ``/state`` reader hands stored text that is not JSON on as a ``str``), or a
   current-rules ``computed`` body whose ``fade`` is not None and is not a mapping, or lacks
   ``fade_pct``, or whose ``fade_pct`` is not a number (a ``bool``, a ``str``, None). In W-25 and
   W-24 such a row is not read at all: it is neither qualifying nor unreadable.
2. ``estimate_not_finite``: any numeric ``fade_pct`` on a current-rules computed body in
   W-25 .. W0 is not finite (nan, an infinity, an int beyond float range), or a level or a delta
   is not finite. ``statistics.median`` is never trusted to surface a NaN, so the inputs are
   screened first.
3. ``run_fill``: level(W0) is None and ``not_filled`` > 0.
4. ``too_few_runs``: level(W0) is None.

With any of them the ``estimate`` is None; ``runs``, ``not_filled`` and ``runs_counted`` are still
served. For the first two the trend is ``unknown`` with null ``change`` and ``checks``.

The entry: ``estimate`` {``value``, ``unit`` ``percent``, ``confidence`` ``low``} or None (R5:
always ``low``), ``emerging`` True always, ``unavailable``, ``not_filled``, ``trend``,
``runs_counted`` (window(W0)'s qualifying count) and ``runs`` (each qualifying run of
W-25 .. W0 as ``session_id``, ``start_time``, ``fade_pct``, oldest first).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from runcoach_api.metrics.finite import finite
from runcoach_api.metrics.hrv_trend import local_day
from runcoach_api.metrics.long_run_fade import LONG_RUN_S, long_enough
from runcoach_api.race_tags import RACE_TAG

WINDOW_WEEKS = 12  # R3: the level is the median of the last 12 weeks' qualifying runs
READ_WEEKS = 26  # W-25 .. W0: three windows and their priors
UNREADABLE_WEEKS = 24  # W-23 .. W0: the weeks a malformed row makes the entry rows_unreadable
MIN_RUNS = 3  # R3: a level needs at least 3 qualifying runs
TREND_STEP = 1.0  # R3: a move of 1 point of fade
TREND_CHECKS = 3  # R3: held at 3 weekly checks (W0, W-1, W-2)
DELTA_DIGITS = 9  # deltas are rounded to 9 decimals before any comparison (reference section 4)

__all__ = [
    "DELTA_DIGITS",
    "LONG_RUN_S",
    "MIN_RUNS",
    "READ_WEEKS",
    "TREND_CHECKS",
    "TREND_STEP",
    "WINDOW_WEEKS",
    "durability",
    "long_enough",
]

UNIT = "percent"
CONFIDENCE = "low"  # R5

ROWS_UNREADABLE = "rows_unreadable"
ESTIMATE_NOT_FINITE = "estimate_not_finite"
RUN_FILL = "run_fill"
TOO_FEW_RUNS = "too_few_runs"

IMPROVING = "improving"
STABLE = "stable"
DECLINING = "declining"
UNKNOWN = "unknown"

COMPUTED = "computed"


def _week_index(day: date, w0_monday: date) -> int:
    """k for the week Wk holding ``day``: 0 for W0, -1 for the week before, and so on."""
    monday = day - timedelta(days=day.weekday())
    return (monday - w0_monday).days // 7


def _is_int_version(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _fade_pct(fade: object) -> tuple[bool, object]:
    """``(readable, fade_pct)`` of a saved ``fade`` that is not None."""
    if not isinstance(fade, Mapping):
        return False, None
    try:
        pct = fade["fade_pct"]
    except (KeyError, TypeError):
        return False, None
    if isinstance(pct, bool) or not isinstance(pct, int | float):
        return False, None
    return True, pct


def _level(values: list[Any]) -> float | None:
    if len(values) < MIN_RUNS:
        return None
    return statistics.median(values)


def _not_finite(value: object) -> bool:
    return value is not None and finite(value) is None


def _unknown_trend() -> dict[str, Any]:
    return {"direction": UNKNOWN, "change": None, "checks": [None] * TREND_CHECKS}


def durability(
    runs: Iterable[Mapping[str, Any]],
    zone: ZoneInfo,
    as_of: datetime,
    *,
    rules_version: int,
) -> dict[str, Any]:
    """The durability entry (module docstring). ``as_of`` must be aware: a naive one is a
    ``ValueError``, since its local date cannot be found without guessing its zone."""
    if as_of.tzinfo is None or as_of.tzinfo.utcoffset(as_of) is None:
        raise ValueError(f"as_of {as_of.isoformat()} is naive; the weeks need an aware instant")
    as_of_day = as_of.astimezone(zone).date()
    w0_monday = as_of_day - timedelta(days=as_of_day.weekday())

    unreadable = False
    saved_not_finite = False
    not_filled = 0
    # (k, instant, session_id, start_time, fade_pct) of each qualifying run in W-25 .. W0
    qualifying: list[tuple[int, datetime, str, str, Any]] = []

    for run in runs:
        session_id = run["session_id"]
        start_time = run["start_time"]
        try:
            day, instant = local_day(session_id, start_time, zone)
        except OverflowError:
            continue
        if instant > as_of:
            continue
        k = _week_index(day, w0_monday)
        if not -READ_WEEKS < k <= 0:
            continue
        body = run["body"]
        if body is None:
            continue
        if not isinstance(body, Mapping):
            if k > -UNREADABLE_WEEKS:
                unreadable = True
            continue

        is_race = run["activity_tag"] == RACE_TAG
        version = body.get("rules_version")
        if _is_int_version(version) and version < rules_version:
            long = long_enough(run["timer_time_s"], run["duration_s"])
            if not is_race and k > -WINDOW_WEEKS and long:
                not_filled += 1
            continue
        if not (_is_int_version(version) and version == rules_version):
            continue
        if body.get("status") != COMPUTED:
            continue
        fade = body.get("fade")
        if fade is None:
            continue
        readable, pct = _fade_pct(fade)
        if not readable:
            if k > -UNREADABLE_WEEKS:
                unreadable = True
            continue
        if _not_finite(pct):
            saved_not_finite = True
        if is_race:
            continue
        qualifying.append((k, instant, session_id, start_time, pct))

    qualifying.sort(key=lambda item: (item[1], item[2]))
    served_runs = [
        {"session_id": sid, "start_time": st, "fade_pct": pct} for _, _, sid, st, pct in qualifying
    ]

    def in_weeks(end_k: int) -> list[Any]:
        """``fade_pct`` of the qualifying runs in weeks end_k-11 .. end_k."""
        return [pct for k, _, _, _, pct in qualifying if end_k - WINDOW_WEEKS < k <= end_k]

    runs_counted = len(in_weeks(0))
    entry: dict[str, Any] = {
        "estimate": None,
        "emerging": True,
        "unavailable": None,
        "not_filled": not_filled,
        "trend": _unknown_trend(),
        "runs_counted": runs_counted,
        "runs": served_runs,
    }

    if unreadable:
        entry["unavailable"] = ROWS_UNREADABLE
        return entry
    if saved_not_finite:
        entry["unavailable"] = ESTIMATE_NOT_FINITE
        return entry

    levels = [_level(in_weeks(-k)) for k in range(TREND_CHECKS)]
    priors = [_level(in_weeks(-k - WINDOW_WEEKS)) for k in range(TREND_CHECKS)]
    if any(_not_finite(x) for x in levels + priors):
        entry["unavailable"] = ESTIMATE_NOT_FINITE
        return entry

    checks: list[float | None] = []
    for level, prior in zip(levels, priors, strict=True):
        if level is None or prior is None:
            checks.append(None)
            continue
        raw = level - prior
        if not math.isfinite(raw):
            entry["unavailable"] = ESTIMATE_NOT_FINITE
            return entry
        checks.append(round(raw, DELTA_DIGITS) + 0.0)  # + 0.0 turns -0.0 into 0.0

    if any(c is None for c in checks):
        direction = UNKNOWN
    elif all(c <= -TREND_STEP for c in checks):
        direction = IMPROVING
    elif all(c >= TREND_STEP for c in checks):
        direction = DECLINING
    else:
        direction = STABLE
    entry["trend"] = {"direction": direction, "change": checks[0], "checks": checks}

    value = levels[0]
    if value is None:
        entry["unavailable"] = RUN_FILL if not_filled > 0 else TOO_FEW_RUNS
        return entry
    entry["estimate"] = {"value": value, "unit": UNIT, "confidence": CONFIDENCE}
    return entry
