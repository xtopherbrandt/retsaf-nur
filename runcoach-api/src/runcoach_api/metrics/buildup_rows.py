"""A build-up row's load, cost-of-work and resting heart rate fields (F041 reference sections 3, 4
and 5).

**Pure, by design**, on the pattern of ``metrics/response_weeks.py``: it imports neither ``config``
nor ``db`` nor ``fastapi`` and reads no clock. Each function takes a build-up's ``start`` and
``peak`` (local dates; the cut start when a rebuild cut it, reference section 2) and inputs the
route has already read.

**The load fields** (``load_fields``) read the load chart's days (``load_chart.build_chart``'s
``days``): ``weeks`` is (peak - start) in days / 7, unrounded; ``steepest_week`` the largest
CTL(d) - CTL(d - 7) for d from start + 7 to peak, None when the build-up is under 7 days;
``runs_without_load`` the number of running sessions the chart could not count (each day's
``uncounted``) dated start..peak. A day the chart does not hold is a ``KeyError``: the route hands
the whole chart, which runs day by day to today.

**Cost of work** (``cost_of_work``) reads F037's weekly fixed-band values, the ``weeks`` of
``response_weeks.weekly`` called with no thresholds; the tied block of a week is never read. The
weeks counted are those whose ``week_start`` is from the Monday of ``start`` to the Monday of
``peak``. A week has a value when its ``hr_at_reference_bpm`` and its ``ef`` are both finite
numbers (``finite``), so a null or a NaN week has none. With n valued weeks and n >= 2, k is
min(4, n // 2): ``first`` holds the medians of the first k valued weeks' two figures (``hr_bpm``
and ``ef``) and ``last`` those of the last k, each with ``weeks`` (k) and its ``first_monday`` and ``last_monday`` as ISO
text; the medians are of the values as ``weekly`` serves them (HR to 0.1, EF to 0.001), served to
2 and 4 decimals: a median of two weeks keeps its true midpoint (145.25) and loses the float noise of
the sum (145.89999999999998 is 145.9). With n < 2 both are None and ``unavailable`` is the reason, from the counted weeks'
own ``reason.kind``: ``not_saved`` when any counted week is ``not_saved``; ``no_strap_weeks`` when
every counted week is ``no_strap_1hz`` or ``no_running`` (and there is at least one); otherwise
``too_few_weeks``. ``weeks_with_value`` is n either way.

**Resting heart rate** (``resting_hr``) reads the stored daily rows as ``db.list_resting_hr``
returns them (``day`` as ``YYYY-MM-DD`` text, the watch's local day as F036 stores it). Only
``settled`` rows count. One value per distinct day: the median of that day's settled
``garmin_day_bpm`` (two watches on one day give one value). A ``garmin_day_bpm`` that is not a
finite number (``finite``: None, a bool, text, NaN or infinity, which the nullable column or a
write from outside the app can hold) is no value for its day. ``first`` is the median of the day
values over start..start + 13 and ``last`` over peak - 13..peak, each with ``days``, the number of
distinct days it holds; under 7 days a window is ``too_few_days`` with its count and no ``bpm``.
With ``rows_in_store`` 0 (no row in the store at all) both windows are ``no_rows``. A window is
not clamped to the build-up: on a build-up under 14 days the two overlap, as the rule reads.
Windows spanning a change of watch are served as they are (F036 reference section 7).
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from runcoach_api.metrics.finite import finite
from runcoach_api.metrics.load_chart import Day
from runcoach_api.metrics.response_weeks import week_monday

#: The span ``steepest_week`` compares across.
STEEPEST_SPAN_DAYS = 7
#: At most this many valued weeks at each end of a build-up are compared.
MAX_END_WEEKS = 4
#: Fewer valued weeks than this and the cost of work is unavailable.
MIN_VALUED_WEEKS = 2
#: The decimals an end's medians are served to: one more than the weekly figures (HR to 0.1, EF to
#: 0.001), so a median of two weeks keeps its true midpoint and loses only the float noise of the sum.
HR_DECIMALS = 2
EF_DECIMALS = 4
#: The weekly reasons a strapless build-up's weeks carry (``response_weeks`` "The reason").
STRAPLESS_KINDS = ("no_strap_1hz", "no_running")
#: Each resting heart rate window covers this many days, and needs this many distinct days.
RESTING_WINDOW_DAYS = 14
MIN_RESTING_DAYS = 7
#: The state of a resting heart rate row the watch had finished writing (``ingestion.daily_resting_hr``).
SETTLED = "settled"


def load_fields(days: Iterable[Day], start: date, peak: date) -> dict[str, Any]:
    """``weeks``, ``steepest_week`` and ``runs_without_load`` (module docstring, "The load fields")."""
    by_date = {day.date: day for day in days}
    length = (peak - start).days
    steepest = None
    if length >= STEEPEST_SPAN_DAYS:
        span = timedelta(days=STEEPEST_SPAN_DAYS)
        steepest = max(
            by_date[d].ctl - by_date[d - span].ctl
            for d in (start + timedelta(days=n) for n in range(STEEPEST_SPAN_DAYS, length + 1))
        )
    runs = sum(len(day.uncounted) for d, day in by_date.items() if start <= d <= peak)
    return {"weeks": length / 7, "steepest_week": steepest, "runs_without_load": runs}


def _week_value(week: Mapping[str, Any]) -> tuple[float, float] | None:
    """A week's fixed-band HR and EF, or None when either is not a finite number."""
    hr = finite(week["hr_at_reference_bpm"])
    ef = finite(week["ef"])
    return None if hr is None or ef is None else (hr, ef)


def _end(valued: Sequence[tuple[str, tuple[float, float]]]) -> dict[str, Any]:
    return {
        "hr_bpm": round(statistics.median(value[0] for _, value in valued), HR_DECIMALS),
        "ef": round(statistics.median(value[1] for _, value in valued), EF_DECIMALS),
        "weeks": len(valued),
        "first_monday": valued[0][0],
        "last_monday": valued[-1][0],
    }


def _unavailable_reason(counted: Sequence[Mapping[str, Any]]) -> str:
    kinds = [None if week["reason"] is None else week["reason"]["kind"] for week in counted]
    if "not_saved" in kinds:
        return "not_saved"
    if kinds and all(kind in STRAPLESS_KINDS for kind in kinds):
        return "no_strap_weeks"
    return "too_few_weeks"


def cost_of_work(weeks: Iterable[Mapping[str, Any]], start: date, peak: date) -> dict[str, Any]:
    """``first``, ``last``, ``weeks_with_value`` and ``unavailable`` (module docstring, "Cost of
    work"). ``weeks`` is ``response_weeks.weekly(...)["weeks"]``."""
    first_monday, last_monday = week_monday(start).isoformat(), week_monday(peak).isoformat()
    counted = sorted(
        (week for week in weeks if first_monday <= week["week_start"] <= last_monday),
        key=lambda week: week["week_start"],
    )
    valued = [(week["week_start"], value) for week in counted if (value := _week_value(week)) is not None]
    n = len(valued)
    if n < MIN_VALUED_WEEKS:
        return {
            "first": None,
            "last": None,
            "weeks_with_value": n,
            "unavailable": _unavailable_reason(counted),
        }
    k = min(MAX_END_WEEKS, n // 2)
    return {"first": _end(valued[:k]), "last": _end(valued[-k:]), "weeks_with_value": n, "unavailable": None}


def _day_values(rows: Iterable[Mapping[str, Any]]) -> dict[date, float]:
    """One value per day: the median of the day's settled rows whose bpm is a finite number."""
    by_day: dict[date, list[Any]] = {}
    for row in rows:
        if row["state"] == SETTLED:
            by_day.setdefault(date.fromisoformat(row["day"]), []).append(row["garmin_day_bpm"])
    values: dict[date, float] = {}
    for day, readings in by_day.items():
        numbers = [bpm for reading in readings if (bpm := finite(reading)) is not None]
        if numbers:
            values[day] = statistics.median(numbers)
    return values


def _window(values: Mapping[date, float], first: date, last: date) -> dict[str, Any]:
    inside = [value for day, value in values.items() if first <= day <= last]
    if len(inside) < MIN_RESTING_DAYS:
        return {"bpm": None, "days": len(inside), "unavailable": "too_few_days"}
    return {"bpm": statistics.median(inside), "days": len(inside), "unavailable": None}


def resting_hr(
    rows: Iterable[Mapping[str, Any]], start: date, peak: date, rows_in_store: int
) -> dict[str, dict[str, Any]]:
    """``first`` and ``last`` windows (module docstring, "Resting heart rate")."""
    if rows_in_store == 0:
        no_rows = {"bpm": None, "days": 0, "unavailable": "no_rows"}
        return {"first": dict(no_rows), "last": dict(no_rows)}
    values = _day_values(rows)
    span = timedelta(days=RESTING_WINDOW_DAYS - 1)
    return {"first": _window(values, start, start + span), "last": _window(values, peak - span, peak)}
