"""The running economy determinant: a level, a confidence and a trend over 14 weekly EF values.

F039 reference sections 2-4. Pure: imports neither the store nor the configuration nor the web
layer, and reads no clock. The caller reads the weekly EF values (``response_weeks.weekly``) for the
14 local weeks W-13 .. W0 and owns their dates; this module sees only the values, oldest first.

- **level(Wk)**, k = 0, 1, 2: the median of the valued weeks among the 6 weeks Wk-5 .. Wk when at
  least 3 have a value (R1), else none; **prior(Wk)** the same over Wk-11 .. Wk-6.
- **value** is level(W0); **confidence** ``medium`` with 5 or 6 valued weeks in W-5 .. W0, ``low``
  with 3 or 4 (R5), never ``high``.
- **trend**: delta_k = level(Wk) - prior(Wk) rounded to 9 decimals before any comparison, so
  1.38 - 1.36 (0.0199999999999998 in floats) compares as 0.02. ``unknown`` when any of the six
  levels is none, ``improving`` when every delta is >= 0.02, ``declining`` when every delta is
  <= -0.02, else ``stable`` (R1: a move of at least 0.02 held at 3 weekly checks).
- **finiteness**: every input is screened with ``math.isfinite`` before any median, because
  ``statistics.median`` can hide a NaN (``median([nan] * 3 + [1.0] * 8) == 1.0``). A non-finite
  week, level or delta makes the entry ``estimate_not_finite`` with no value and an ``unknown``
  trend whose change and checks are null; it is never silently a week without a value.

A zero or negative weekly EF is finite and is taken as a value: this module screens finiteness,
not plausibility (F037 serves the weekly values).
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence

WINDOW_WEEKS = 6  # R1: the level is the median of the last 6 weekly values
READ_WEEKS = 14  # W-13 .. W0: three windows and their priors
MIN_VALUED_WEEKS = 3  # R1: a level needs at least 3 of its 6 weeks valued
MEDIUM_MIN_WEEKS = 5  # R5: medium with 5 or 6 valued weeks, low with 3 or 4
TREND_STEP = 0.02  # R1: a move of at least 0.02 EF
TREND_CHECKS = 3  # R1: held at 3 weekly checks (W0, W-1, W-2)
DELTA_DIGITS = 9  # deltas are rounded to 9 decimals before any comparison (reference section 3)

TOO_FEW_WEEKS = "too_few_weeks"
ESTIMATE_NOT_FINITE = "estimate_not_finite"

IMPROVING = "improving"
STABLE = "stable"
DECLINING = "declining"
UNKNOWN = "unknown"


def _check_weeks(weekly_ef: Sequence[float | None]) -> list[float | None]:
    weeks = list(weekly_ef)
    if len(weeks) != READ_WEEKS:
        raise ValueError(f"economy reads {READ_WEEKS} weekly EF values, got {len(weeks)}")
    for week in weeks:
        if week is None:
            continue
        if isinstance(week, bool) or not isinstance(week, int | float):
            # A ValueError, as for a wrong length: the reference treats both as a bad week list.
            raise ValueError(f"a weekly EF is a number or None, got {week!r}")  # noqa: TRY004
    return weeks


def _level(values: list[float | None]) -> float | None:
    valued = [v for v in values if v is not None]
    if len(valued) < MIN_VALUED_WEEKS:
        return None
    return statistics.median(valued)


def _window(weeks: list[float | None], k: int) -> list[float | None]:
    """window(Wk): weeks Wk-5 .. Wk; index 13 is W0."""
    end = READ_WEEKS - 1 - k
    return weeks[end - WINDOW_WEEKS + 1 : end + 1]


def _prior(weeks: list[float | None], k: int) -> list[float | None]:
    """prior(Wk): weeks Wk-11 .. Wk-6."""
    end = READ_WEEKS - 1 - k - WINDOW_WEEKS
    return weeks[end - WINDOW_WEEKS + 1 : end + 1]


def _not_finite(weeks: list[float | None], weeks_valued: int) -> dict:
    return {
        "value": None,
        "confidence": None,
        "weeks_valued": weeks_valued,
        "unavailable": ESTIMATE_NOT_FINITE,
        "trend": {"direction": UNKNOWN, "change": None, "checks": [None] * TREND_CHECKS},
        "weeks": weeks,
    }


def economy(weekly_ef: Sequence[float | None]) -> dict:
    """The economy entry over ``weekly_ef``, the 14 weekly EF values oldest first (index i is
    week W(i-13)); None is a week with no value. Any other length, or a week that is neither a
    number nor None (a bool included), is a ``ValueError``."""
    weeks = _check_weeks(weekly_ef)
    weeks_valued = sum(1 for v in _window(weeks, 0) if v is not None)

    if any(v is not None and not math.isfinite(v) for v in weeks):
        return _not_finite(weeks, weeks_valued)

    levels = [_level(_window(weeks, k)) for k in range(TREND_CHECKS)]
    priors = [_level(_prior(weeks, k)) for k in range(TREND_CHECKS)]
    if any(x is not None and not math.isfinite(x) for x in levels + priors):
        return _not_finite(weeks, weeks_valued)

    checks: list[float | None] = []
    for level, prior in zip(levels, priors, strict=True):
        if level is None or prior is None:
            checks.append(None)
            continue
        raw = level - prior
        if not math.isfinite(raw):
            return _not_finite(weeks, weeks_valued)
        checks.append(round(raw, DELTA_DIGITS) + 0.0)  # + 0.0 turns -0.0 into 0.0

    if any(c is None for c in checks):
        direction = UNKNOWN
    elif all(c >= TREND_STEP for c in checks):
        direction = IMPROVING
    elif all(c <= -TREND_STEP for c in checks):
        direction = DECLINING
    else:
        direction = STABLE

    value = levels[0]
    if value is None:
        confidence = None
        unavailable = TOO_FEW_WEEKS
    else:
        confidence = "medium" if weeks_valued >= MEDIUM_MIN_WEEKS else "low"
        unavailable = None

    return {
        "value": value,
        "confidence": confidence,
        "weeks_valued": weeks_valued,
        "unavailable": unavailable,
        "trend": {"direction": direction, "change": checks[0], "checks": checks},
        "weeks": weeks,
    }
