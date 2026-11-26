"""A race's real-effort label from its heart rate (F041 reference section 6; IDEA-199's heart-rate
half, built once as a shared helper).

Pure: imports neither the store nor the configuration nor the web layer.

- ``real``: the run's HR came from a chest strap and 10 x average HR >= 9 x the threshold HR of the
  run's saved load body.
- ``below``: a chest strap, both numbers finite, and 10 x average HR < 9 x threshold.
- ``unknown``: not a chest strap, or either number missing or not a finite number.

The compare is exact: both numbers are taken as exact fractions, so an integer and its float
compare alike and a float a hair under the line is ``below`` rather than rounded onto it.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Literal

from runcoach_api.metrics.finite import finite

CHEST_STRAP = "chest_strap"

Effort = Literal["real", "below", "unknown"]


def effort(hr_source: object, avg_hr: object, threshold_hr: object) -> Effort:
    """``real``, ``below`` or ``unknown`` for one run (module docstring)."""
    if hr_source != CHEST_STRAP:
        return "unknown"
    if finite(avg_hr) is None or finite(threshold_hr) is None:
        return "unknown"
    # finite() accepted them, so each is an int or a finite float: Fraction holds it exactly.
    return "real" if 10 * Fraction(avg_hr) >= 9 * Fraction(threshold_hr) else "below"  # type: ignore[arg-type]
