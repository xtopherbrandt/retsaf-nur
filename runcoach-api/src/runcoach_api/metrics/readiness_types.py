"""The morning readiness check's types and constants (F047, spec/06 section 6.2.4).

Pure types, no logic: the four signal readers, the fusion, the ``GET /readiness`` route and the
CLI renderer all build on these. Each signal carries the ``day`` (or ``session_end``) of the
reading it used, so a line can be dated when the morning fetch failed (AC-13).

``Readiness.fired`` names appear in this order when several fire: ``hrv_suppressed``,
``resting_hr_elevated``, ``feel_worse``, ``recovery_pending``.
"""

import datetime
from dataclasses import dataclass
from typing import Literal

# AC-1 AC-2: the feel row: five items on a 1-5 scale (1 = best), each a z-score against the athlete's own
# last 42 days once 28 days hold an answer; 2 or more items 1.5 z or more worse fire the signal.
FEEL_ITEMS: tuple[str, ...] = ("fatigue", "sleep", "soreness", "stress", "mood")
FEEL_Z = 1.5
FEEL_ITEMS_NEEDED = 2
FEEL_DAYS_NEEDED = 28
FEEL_WINDOW_DAYS = 42

# AC-4: the resting-HR row: elevated is max(2 SD, 3 bpm) above the mean of the 28 days before, on today
# and on at least one of the two days before; fewer than 14 of those 28 days is "not enough days".
RHR_WINDOW_DAYS = 28
RHR_MIN_DAYS = 14
RHR_SD = 2.0
RHR_FLOOR_BPM = 3.0

# AC-3 AC-6: the recovery row: a hard session has an F017 HR load of 60 or more and needs 48 h from its end;
# at 90 or more it needs 72 h.
HARD_LOAD = 60.0
VERY_HARD_LOAD = 90.0
RECOVERY_HOURS = 48
LONG_RECOVERY_HOURS = 72

WorkoutKind = Literal["hard", "easy", "none", "unknown"]


@dataclass(frozen=True)
class HrvSignal:
    """The F005/F028 verdict for the day; ``cause`` names why an ``hrv_unavailable`` verdict was given."""

    verdict: str
    cause: str | None
    day: datetime.date | None


@dataclass(frozen=True)
class RestingHrSignal:
    """Today's Garmin resting HR against the mean of the 28 days before, in bpm."""

    state: Literal["elevated", "normal", "not_enough_days", "no_reading"]
    bpm: float | None
    mean_bpm: float | None
    threshold_bpm: float | None
    day: datetime.date | None


@dataclass(frozen=True)
class FeelSignal:
    """How you feel: counted only with ``FEEL_DAYS_NEEDED`` answered days in the window."""

    counted: bool
    days_collected: int
    worse_items: tuple[str, ...]
    day: datetime.date | None


@dataclass(frozen=True)
class RecoverySignal:
    """The last hard session and whether its recovery time has passed; ``hours`` is 48 or 72."""

    state: Literal["pending", "passed", "none"]
    session_end: datetime.datetime | None
    load: float | None
    hours: int | None
    recovered_at: datetime.datetime | None


# AC-5 AC-6 AC-7 AC-8 AC-13: the fused verdict and every dated signal reading.
@dataclass(frozen=True)
class Readiness:
    """The day's verdict, the signals that fired (in the module's order) and each signal's reading."""

    day: datetime.date
    verdict: Literal["GREEN", "AMBER", "RED"]
    fired: tuple[str, ...]
    hrv: HrvSignal
    resting_hr: RestingHrSignal
    recovery: RecoverySignal
    feel: FeelSignal
    workout: WorkoutKind
