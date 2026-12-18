"""The morning readiness check's fusion (F047, spec/06 section 6.2.4; research/00 REG-38, REG-39).

One pure function: the four signals and today's workout kind in, the day's verdict out.

- The HRV axis is degraded when the verdict is ``hrv_suppressed``, or ``hrv_unavailable`` with
  resting HR ``elevated``.
- Feel fires when it is counted and ``FEEL_ITEMS_NEEDED`` or more items read worse; while HRV is
  ``hrv_unavailable`` one counted item worse is enough for AMBER (never for RED).
- RED: a degraded HRV axis and feel firing.
- AMBER otherwise when HRV is suppressed, resting HR is elevated, feel fires, or a hard session's
  recovery time is pending and today's workout is ``hard`` (an ``unknown`` workout never fires it).
- GREEN otherwise. The HRV band and mean are never read.
"""

import datetime

from runcoach_api.metrics.readiness_types import (
    FEEL_ITEMS_NEEDED,
    FeelSignal,
    HrvSignal,
    Readiness,
    RecoverySignal,
    RestingHrSignal,
    WorkoutKind,
)


def fuse(
    day: datetime.date,
    hrv: HrvSignal,
    resting_hr: RestingHrSignal,
    feel: FeelSignal,
    recovery: RecoverySignal,
    workout: WorkoutKind,
) -> Readiness:
    """Fuse the four signals into GREEN, AMBER or RED, naming every signal that fired in order."""
    hrv_suppressed = hrv.verdict == "hrv_suppressed"
    hrv_unavailable = hrv.verdict == "hrv_unavailable"
    rhr_elevated = resting_hr.state == "elevated"
    worse = len(feel.worse_items) if feel.counted else 0
    feel_fires = worse >= FEEL_ITEMS_NEEDED  # AC-5 AC-6
    # AC-8: on an HRV-unavailable day one item worse already reads AMBER.
    feel_worse = feel_fires or (hrv_unavailable and worse >= 1)
    recovery_pending = recovery.state == "pending" and workout == "hard"  # AC-6

    fired = tuple(
        name
        for name, on in (
            ("hrv_suppressed", hrv_suppressed),
            ("resting_hr_elevated", rhr_elevated),
            ("feel_worse", feel_worse),
            ("recovery_pending", recovery_pending),
        )
        if on
    )
    degraded = hrv_suppressed or (hrv_unavailable and rhr_elevated)
    if degraded and feel_fires:  # AC-5
        verdict = "RED"
    elif fired:  # AC-6 AC-8
        verdict = "AMBER"
    else:  # AC-7
        verdict = "GREEN"
    return Readiness(
        day=day,
        verdict=verdict,
        fired=fired,
        hrv=hrv,
        resting_hr=resting_hr,
        recovery=recovery,
        feel=feel,
        workout=workout,
    )
