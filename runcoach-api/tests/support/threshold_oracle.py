"""A threshold-pace oracle outside the code: the F024 reference's filter in information form, and
F043's conversion, confirmations and label cap (``replay_converted``, at the end).

Written from the F024 reference (section 1's constants, section 3's filter, section 4's worked
example), not from ``metrics.threshold_pace``. It imports nothing from ``runcoach_api`` and
``test_threshold_pace_estimator.py`` pins that by parsing this file's imports, so the
expected values it produces cannot share code with the module they check
(``.claude/rules/learnings/contract-tables-need-an-independent-oracle.md``).

It takes the qualifying efforts already chosen, as ``(day, gap_pace_s_per_km)`` pairs with ``day``
a fractional day count from any origin, and ``as_of_day`` on the same axis; it does not qualify
anything. The filter is restated in **information form** rather than the reference's gain form,
so a slip in the estimator's ``K`` arithmetic cannot be copied here:

- ``y = ln(1000 / pace)``, log speed in m/s; ``R = 0.025 ** 2``; ``Q = 3 R / 42`` per day.
- The first effort: ``x = y``, ``P = R``.
- Each later effort ``dt`` days after the previous: the prior variance is ``P + Q dt``; the
  posterior information is the sum of the prior's and the observation's,
  ``1 / P' = 1 / (P + Q dt) + 1 / R``; the posterior mean weights each by its information,
  ``x' = P' (x / (P + Q dt) + y / R)``. The gain it entered with is ``P' / R`` (the observation's
  share of the posterior information), which equals the reference's ``K``.
- At ``as_of_day``: ``P + Q dt``.
- Pace ``1000 / exp(x)``; error ``sqrt(P)``; 80 % interval ``1000 / exp(x +- z sqrt(P))`` with
  ``z`` the 0.9 quantile of the standard normal; label ``high`` while ``P <= R``, ``medium`` while
  ``P <= 4 R``, ``low`` above.

``WORKED_EXAMPLE`` is the reference's section 4 table typed in by hand, for the tests to compare
both the oracle and the estimator with.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

R = 0.025**2
Q_PER_DAY = 3 * R / 42
Z = NormalDist().inv_cdf(0.9)


@dataclass(frozen=True)
class OracleResult:
    pace_s_per_km: float
    error: float
    interval_fast: float
    interval_slow: float
    label: str
    gains: tuple[float, ...]
    variance: float


def replay(efforts: list[tuple[float, float]], as_of_day: float) -> OracleResult:
    """The estimate at ``as_of_day`` from ``(day, pace)`` efforts, all at or before it."""
    ordered = sorted(efforts)
    if not ordered:
        raise ValueError("the oracle needs at least one effort")
    gains: list[float] = []
    x = math.log(1000 / ordered[0][1])
    variance = R
    gains.append(1.0)
    last_day = ordered[0][0]
    for day, pace in ordered[1:]:
        prior = variance + Q_PER_DAY * (day - last_day)
        information = 1 / prior + 1 / R
        posterior = 1 / information
        x = posterior * (x / prior + math.log(1000 / pace) / R)
        gains.append(posterior / R)
        variance = posterior
        last_day = day
    variance = variance + Q_PER_DAY * (as_of_day - last_day)
    spread = Z * math.sqrt(variance)
    if variance <= R:
        label = "high"
    elif variance <= 4 * R:
        label = "medium"
    else:
        label = "low"
    return OracleResult(
        pace_s_per_km=1000 / math.exp(x),
        error=math.sqrt(variance),
        interval_fast=1000 / math.exp(x + spread),
        interval_slow=1000 / math.exp(x - spread),
        label=label,
        gains=tuple(gains),
        variance=variance,
    )


# The reference's section 4 table: (efforts as (day, pace), as_of day) -> (pace, error %, fast, slow, label).
A = (0.0, 270.0)
B = (42.0, 260.0)
WORKED_EXAMPLE = {
    "right after A": (([A], 0.0), (270.00, 2.500, 261.49, 278.79, "high")),
    "A + 42 days, before B": (([A], 42.0), (270.00, 5.000, 253.24, 287.87, "medium")),
    "right after B": (([A, B], 42.0), (261.97, 2.236, 254.57, 269.59, "high")),
    "B + 30 days": (([A, B], 72.0), (261.97, 4.289, 247.96, 276.77, "medium")),
    "B + 90 days": (([A, B], 132.0), (261.97, 6.722, 240.35, 285.54, "low")),
    "A and B on the same instant": (([A, (0.0, 260.0)], 0.0), (264.95, 1.768, 259.02, 271.02, "high")),
}


# --- F043: converted races, confirming workouts and the label cap (F043 reference sections 2, 3) ---
#
# Written from the F043 reference, not from the estimator. A race of ``duration`` s at GAP ``pace``
# enters at the pace it would hold for 60 minutes along Riegel's line with exponent ``b``:
# ``t = c * D ** b`` gives pace ``t / D`` proportional to ``t ** (1 - 1 / b)``, so the 60-minute pace
# is ``pace * (3600 / duration) ** (1 - 1 / b)``. Workouts never move the mean: a workout within 3 %
# of the threshold before it adds information as an observation of noise ``4 R`` would
# (``1 / P' = 1 / P + 1 / (4 R)``) and lowers the label cap to the label its prior variance gave;
# a race lifts the cap back to ``high``. The served label is the lower of the variance's and the cap.

HELD_S = 3600.0
BAND_S = (1200.0, 7200.0)
CONFIRM_WITHIN = 0.03
CONFIRM_NOISE = 4 * R
RANK = {"low": 0, "medium": 1, "high": 2}


def held_pace(pace: float, duration: float, b: float) -> float:
    """The pace held for 60 minutes on Riegel's line through a race of ``duration`` s at ``pace``."""
    return pace * (HELD_S / duration) ** (1 - 1 / b)


def _variance_label(variance: float) -> str:
    return "high" if variance <= R else "medium" if variance <= 4 * R else "low"


def _lower(one: str, other: str) -> str:
    return one if RANK[one] <= RANK[other] else other


@dataclass(frozen=True)
class ConvertedResult:
    """``pace_s_per_km`` etc. are ``None`` when no race has entered; ``confirmations`` holds one
    ``(confirmed, off_by, label_before)`` per workout, oldest first."""

    pace_s_per_km: float | None
    error: float | None
    label: str | None
    label_from_error: str | None
    gains: tuple[float, ...]
    confirmations: tuple[tuple[bool, float | None, str | None], ...]


def replay_converted(
    races: list[tuple[float, float, float]], workouts: list[tuple[float, float]], as_of_day: float, b: float
) -> ConvertedResult:
    """``races`` as ``(day, gap_pace, duration_s)``, ``workouts`` as ``(day, gap_pace)``, all at or
    before ``as_of_day``. A race outside the band is dropped; at one day races go first."""
    events = sorted(
        [(day, 0, pace, duration) for day, pace, duration in races if BAND_S[0] <= duration <= BAND_S[1]]
        + [(day, 1, pace, None) for day, pace in workouts]
    )
    x: float | None = None
    variance = R
    last_day = 0.0
    cap = "high"
    gains: list[float] = []
    confirmations: list[tuple[bool, float | None, str | None]] = []
    for day, order, pace, duration in events:
        if order == 0:
            y = math.log(1000 / held_pace(pace, duration, b))
            if x is None:
                x, variance = y, R
                gains.append(1.0)
            else:
                prior = variance + Q_PER_DAY * (day - last_day)
                variance = 1 / (1 / prior + 1 / R)
                x = variance * (x / prior + y / R)
                gains.append(variance / R)
            cap = "high"
            last_day = day
            continue
        if x is None:
            confirmations.append((False, None, None))
            continue
        prior = variance + Q_PER_DAY * (day - last_day)
        off_by = pace / (1000 / math.exp(x)) - 1
        before = _lower(_variance_label(prior), cap)
        if abs(off_by) <= CONFIRM_WITHIN:
            cap = _lower(cap, _variance_label(prior))
            variance = 1 / (1 / prior + 1 / CONFIRM_NOISE)
            last_day = day
            confirmations.append((True, off_by, before))
        else:
            confirmations.append((False, off_by, before))
    if x is None:
        return ConvertedResult(None, None, None, None, (), tuple(confirmations))
    variance = variance + Q_PER_DAY * (as_of_day - last_day)
    from_error = _variance_label(variance)
    return ConvertedResult(
        pace_s_per_km=1000 / math.exp(x),
        error=math.sqrt(variance),
        label=_lower(from_error, cap),
        label_from_error=from_error,
        gains=tuple(gains),
        confirmations=tuple(confirmations),
    )
