"""The morning readiness check's signal readers (F047, spec/06 section 6.2.4).

Three pure functions, no I/O, one per register row: resting HR, how you feel and recovery. The
route reads the store and hands each one plain values; the fusion (``readiness.fuse``) turns the
signals into a verdict.
"""

import statistics
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from runcoach_api.metrics.readiness_types import (
    FEEL_DAYS_NEEDED,
    FEEL_ITEMS,
    FEEL_WINDOW_DAYS,
    FEEL_Z,
    HARD_LOAD,
    LONG_RECOVERY_HOURS,
    RECOVERY_HOURS,
    RHR_FLOOR_BPM,
    RHR_MIN_DAYS,
    RHR_SD,
    RHR_WINDOW_DAYS,
    VERY_HARD_LOAD,
    FeelSignal,
    RecoverySignal,
    RestingHrSignal,
)


def _rhr_threshold(by_day: Mapping[date, float], d: date) -> tuple[float, float] | None:
    """(mean, threshold) over the ``RHR_WINDOW_DAYS`` days before ``d``; None under ``RHR_MIN_DAYS``."""
    window = [
        by_day[d - timedelta(days=i)]
        for i in range(1, RHR_WINDOW_DAYS + 1)
        if d - timedelta(days=i) in by_day
    ]
    if len(window) < RHR_MIN_DAYS:
        return None
    mean = statistics.mean(window)
    return mean, mean + max(RHR_SD * statistics.stdev(window), RHR_FLOOR_BPM)


def _rhr_above(by_day: Mapping[date, float], d: date) -> bool:
    """Whether ``d``'s reading is at or over its own window's threshold (no reading: not above)."""
    if d not in by_day:
        return False
    band = _rhr_threshold(by_day, d)
    return band is not None and by_day[d] >= band[1]


# AC-4: elevated is today above max(2 SD, 3 bpm) over the prior 28-day mean and one of the two days
# before above its own window too; fewer than 14 of the 28 days is "not enough days".
def resting_hr_signal(by_day: Mapping[date, float], day: date) -> RestingHrSignal:
    """Today's resting HR against the 28 days before; ``by_day`` holds one bpm per local day."""
    if day not in by_day:
        return RestingHrSignal(state="no_reading", bpm=None, mean_bpm=None, threshold_bpm=None, day=None)
    bpm = by_day[day]
    band = _rhr_threshold(by_day, day)
    if band is None:
        return RestingHrSignal(state="not_enough_days", bpm=bpm, mean_bpm=None, threshold_bpm=None, day=day)
    mean, threshold = band
    elevated = bpm >= threshold and (
        _rhr_above(by_day, day - timedelta(days=1)) or _rhr_above(by_day, day - timedelta(days=2))
    )
    return RestingHrSignal(
        state="elevated" if elevated else "normal",
        bpm=bpm,
        mean_bpm=mean,
        threshold_bpm=threshold,
        day=day,
    )


def _row_day(row: Mapping[str, Any]) -> date:
    value = row["day"]
    return value if isinstance(value, date) else date.fromisoformat(value)


# AC-2: the feel row counts once 28 of the 42 days before today hold any answer (R5b, R5c); each item
# answered today is a z-score against its own answers in that window, and a zero-spread item or one
# with fewer than 2 answers is never worse (R5a).
def feel_signal(rows: Sequence[Mapping[str, Any]], day: date) -> FeelSignal:
    """How you feel today against the ``FEEL_WINDOW_DAYS`` days before; ``rows`` are wellness_answers dicts."""
    first = day - timedelta(days=FEEL_WINDOW_DAYS)
    window = [r for r in rows if first <= _row_day(r) < day]
    collected = {_row_day(r) for r in window if any(r.get(item) is not None for item in FEEL_ITEMS)}
    today = next((r for r in rows if _row_day(r) == day), None)
    answered_today = today is not None and any(today.get(item) is not None for item in FEEL_ITEMS)
    counted = len(collected) >= FEEL_DAYS_NEEDED
    worse: list[str] = []
    if counted and today is not None:
        for item in FEEL_ITEMS:
            value = today.get(item)
            if value is None:
                continue
            history = [r[item] for r in window if r.get(item) is not None]
            if len(history) < 2:
                continue
            sd = statistics.stdev(history)
            if sd == 0:
                continue
            if (value - statistics.mean(history)) / sd >= FEEL_Z:
                worse.append(item)
    return FeelSignal(
        counted=counted,
        days_collected=len(collected),
        worse_items=tuple(worse),
        day=day if answered_today else None,
    )


# AC-3 AC-6: owner ruling R1: a hard session has an HR load of 60 or more and needs 48 h from its end,
# 72 h at 90 or more; the session whose recovery ends last is the one reported.
def recovery_signal(loads: Sequence[Mapping[str, Any]], at: datetime) -> RecoverySignal:
    """The hard session whose recovery ends last among runs ended by ``at``; ``pending`` until it ends."""
    best: RecoverySignal | None = None
    for row in loads:
        load = row.get("load_value")
        if load is None or load < HARD_LOAD:
            continue
        # shortcut: end = start + timer time, not elapsed time; revisit if paused runs matter.
        end = datetime.fromisoformat(row["start_time"]) + timedelta(seconds=float(row["timer_time_s"] or 0))
        if end > at:
            continue
        hours = LONG_RECOVERY_HOURS if load >= VERY_HARD_LOAD else RECOVERY_HOURS
        recovered_at = end + timedelta(hours=hours)
        if best is None or recovered_at >= best.recovered_at:
            best = RecoverySignal(
                state="pending" if recovered_at > at else "passed",
                session_end=end,
                load=float(load),
                hours=hours,
                recovered_at=recovered_at,
            )
    if best is None:
        return RecoverySignal(state="none", session_end=None, load=None, hours=None, recovered_at=None)
    return best
