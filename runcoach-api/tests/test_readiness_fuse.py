"""@unit table for the readiness fusion rule (REG-38, REG-39): one row per input combination."""

import datetime

import pytest
from runcoach_api.metrics.readiness import fuse
from runcoach_api.metrics.readiness_types import (
    FeelSignal,
    HrvSignal,
    RecoverySignal,
    RestingHrSignal,
)

DAY = datetime.date(2026, 12, 18)


def _hrv(verdict: str) -> HrvSignal:
    cause = "too_few_readings" if verdict == "hrv_unavailable" else None
    return HrvSignal(verdict=verdict, cause=cause, day=DAY)


def _rhr(state: str) -> RestingHrSignal:
    return RestingHrSignal(state=state, bpm=50.0, mean_bpm=46.0, threshold_bpm=49.0, day=DAY)


def _feel(worse: int, counted: bool = True) -> FeelSignal:
    items = ("fatigue", "sleep", "soreness", "stress", "mood")[:worse]
    return FeelSignal(counted=counted, days_collected=30 if counted else 10, worse_items=items, day=DAY)


def _rec(state: str) -> RecoverySignal:
    return RecoverySignal(state=state, session_end=None, load=None, hours=None, recovered_at=None)


# (hrv, resting_hr, worse items, feel counted, recovery, workout, verdict, fired)
ROWS = [
    # AC-5: red needs a degraded HRV axis and 2+ feel items worse
    ("hrv_suppressed", "normal", 2, True, "none", "easy", "RED", ("hrv_suppressed", "feel_worse")),
    ("hrv_unavailable", "elevated", 3, True, "none", "easy", "RED", ("resting_hr_elevated", "feel_worse")),
    ("hrv_suppressed", "elevated", 2, True, "pending", "hard", "RED",
     ("hrv_suppressed", "resting_hr_elevated", "feel_worse", "recovery_pending")),
    # resting HR elevated alone does not degrade the axis while HRV is read
    ("within_band", "elevated", 2, True, "none", "easy", "AMBER", ("resting_hr_elevated", "feel_worse")),
    # AC-6: amber, each signal alone, and the fired names in order
    ("hrv_suppressed", "normal", 0, True, "none", "easy", "AMBER", ("hrv_suppressed",)),
    ("hrv_suppressed", "normal", 1, True, "none", "easy", "AMBER", ("hrv_suppressed",)),
    ("within_band", "elevated", 0, True, "none", "easy", "AMBER", ("resting_hr_elevated",)),
    ("within_band", "normal", 2, True, "none", "easy", "AMBER", ("feel_worse",)),
    ("within_band", "normal", 0, True, "pending", "hard", "AMBER", ("recovery_pending",)),
    ("hrv_unavailable", "elevated", 0, True, "none", "easy", "AMBER", ("resting_hr_elevated",)),
    ("hrv_unavailable", "elevated", 1, True, "none", "easy", "AMBER", ("resting_hr_elevated", "feel_worse")),
    # AC-7: green otherwise; recovery fires only on a hard workout, never on unknown
    ("within_band", "normal", 0, True, "none", "easy", "GREEN", ()),
    ("within_band", "normal", 1, True, "none", "easy", "GREEN", ()),
    ("within_band", "normal", 0, True, "pending", "easy", "GREEN", ()),
    ("within_band", "normal", 0, True, "pending", "unknown", "GREEN", ()),
    ("within_band", "normal", 0, True, "pending", "none", "GREEN", ()),
    ("within_band", "normal", 0, True, "passed", "hard", "GREEN", ()),
    ("within_band", "not_enough_days", 0, True, "none", "hard", "GREEN", ()),
    # uncounted feel plays no part, however many items read worse
    ("hrv_suppressed", "normal", 3, False, "none", "easy", "AMBER", ("hrv_suppressed",)),
    ("within_band", "normal", 3, False, "none", "easy", "GREEN", ()),
    # AC-8: HRV unavailable biases conservative: one counted item worse reads AMBER, never GREEN
    ("hrv_unavailable", "normal", 1, True, "none", "easy", "AMBER", ("feel_worse",)),
    ("hrv_unavailable", "no_reading", 2, True, "none", "easy", "AMBER", ("feel_worse",)),
    ("hrv_unavailable", "normal", 1, False, "none", "easy", "GREEN", ()),
    ("hrv_unavailable", "normal", 0, True, "none", "easy", "GREEN", ()),
]


@pytest.mark.parametrize(("hrv", "rhr", "worse", "counted", "rec", "workout", "verdict", "fired"), ROWS)
def test_fuse_table(hrv, rhr, worse, counted, rec, workout, verdict, fired):  # AC-5 AC-6 AC-7 AC-8
    hrv_s, rhr_s, feel_s, rec_s = _hrv(hrv), _rhr(rhr), _feel(worse, counted), _rec(rec)
    got = fuse(DAY, hrv_s, rhr_s, feel_s, rec_s, workout)
    assert (got.verdict, got.fired) == (verdict, fired)
    assert (got.day, got.hrv, got.resting_hr, got.feel, got.recovery, got.workout) == (
        DAY, hrv_s, rhr_s, feel_s, rec_s, workout,
    )
