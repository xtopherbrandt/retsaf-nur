"""``ready_render``: what each readiness line says, not only how it starts (F047 AC-3, AC-6, AC-8).

@unit. The CLI tests in ``test_ready_cli.py`` find each line by its prefix; these call
``ready_render.signal_lines`` and ``verdict_line`` directly on ``GET /readiness`` bodies shaped as
``ReadinessResponse`` serves them, and pin the reason each line carries, so a bare "HRV:" or a bare
"AMBER" fails here.

Today is the athlete's local Thu 17 Dec 2026 in ``America/Vancouver``; times are served as local
ISO-8601 with an offset.
"""

from __future__ import annotations

import copy
from typing import Any

from runcoach_cli import ready_render

TODAY = "2026-12-17"


def _body(
    verdict: str = "GREEN",
    fired: tuple[str, ...] = (),
    *,
    hrv: dict[str, Any] | None = None,
    resting_hr: dict[str, Any] | None = None,
    recovery: dict[str, Any] | None = None,
    feel: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A ``GET /readiness`` body; every signal dated today unless the caller says otherwise."""
    return {
        "day": TODAY,
        "timezone": "America/Vancouver",
        "verdict": verdict,
        "fired": list(fired),
        "hrv": hrv or {"verdict": "hrv_normal", "cause": None, "day": TODAY},
        "resting_hr": resting_hr
        or {"state": "normal", "bpm": 49.0, "mean_bpm": 48.9, "threshold_bpm": 52.0, "day": TODAY},
        "recovery": recovery
        or {"state": "none", "session_end": None, "load": None, "hours": None, "recovered_at": None},
        "feel": feel or {"counted": True, "days_collected": 30, "worse_items": [], "day": TODAY},
        "workout": "hard",
    }


def _lines(body: dict[str, Any]) -> dict[str, str]:
    lines = ready_render.signal_lines(copy.deepcopy(body), dated=False)
    keys = ("hrv", "rhr", "recovery", "feel")
    return dict(zip(keys, lines, strict=True))


PENDING = {
    "state": "pending",
    "session_end": "2026-12-15T07:30:00-08:00",
    "load": 96.0,
    "hours": 72,
    "recovered_at": "2026-12-18T07:30:00-08:00",
}
PASSED = {
    "state": "passed",
    "session_end": "2026-12-14T07:30:00-08:00",
    "load": 64.0,
    "hours": 48,
    "recovered_at": "2026-12-16T07:30:00-08:00",
}


def test_ac3_signal_lines_carry_their_reasons() -> None:
    # @AC-3: each of the four lines carries its reason: HRV its verdict word; resting HR today's
    # bpm, the 28-day mean and elevated or not; recent hard sessions the run's load and whether its
    # recovery time has passed; how you feel the items that are worse.
    normal = _lines(_body())
    suppressed = _lines(
        _body(
            "AMBER",
            ("hrv_suppressed", "resting_hr_elevated", "feel_worse", "recovery_pending"),
            hrv={"verdict": "hrv_suppressed", "cause": None, "day": TODAY},
            resting_hr={
                "state": "elevated",
                "bpm": 55.0,
                "mean_bpm": 48.9,
                "threshold_bpm": 52.0,
                "day": TODAY,
            },
            recovery=PENDING,
            feel={"counted": True, "days_collected": 30, "worse_items": ["sleep", "soreness"], "day": TODAY},
        )
    )
    unavailable = _lines(
        _body(hrv={"verdict": "hrv_unavailable", "cause": "no_reading", "day": TODAY}, recovery=PASSED)
    )

    # AC-3 HRV: the verdict word.
    assert normal["hrv"] == "HRV: normal", normal
    assert suppressed["hrv"] == "HRV: suppressed", suppressed
    assert unavailable["hrv"].startswith("HRV: unavailable"), unavailable

    # AC-3 resting HR: today's bpm, the 28-day mean, elevated or not.
    assert normal["rhr"] == "resting HR: 49 bpm vs 28-day mean 48.9, normal", normal
    assert suppressed["rhr"] == "resting HR: 55 bpm vs 28-day mean 48.9, elevated", suppressed

    # AC-3 recent hard sessions: the run's load and whether recovery has passed.
    assert suppressed["recovery"] == (
        "recent hard sessions: HR load 96 on Tue 15 Dec, recovering until Fri 18 Dec 07:30"
    ), suppressed
    assert unavailable["recovery"] == "recent hard sessions: HR load 64 on Mon 14 Dec, recovered", unavailable
    assert normal["recovery"] == "recent hard sessions: none in the window", normal

    # AC-3 how you feel: the worse items by name.
    assert suppressed["feel"] == "how you feel: sleep, soreness worse than usual", suppressed
    assert normal["feel"] == "how you feel: as usual", normal


def test_ac6_verdict_line_names_what_fired() -> None:
    # @AC-6: an amber (or red) verdict line names which signals fired, in plain words.
    amber = _body(
        "AMBER",
        ("hrv_suppressed", "resting_hr_elevated"),
        hrv={"verdict": "hrv_suppressed", "cause": None, "day": TODAY},
        resting_hr={"state": "elevated", "bpm": 55.0, "mean_bpm": 48.9, "threshold_bpm": 52.0, "day": TODAY},
    )
    line = ready_render.verdict_line(amber)
    assert line.startswith("AMBER"), line
    assert "HRV suppressed" in line and "resting HR elevated" in line, line

    red = _body(
        "RED",
        ("hrv_suppressed", "feel_worse"),
        hrv={"verdict": "hrv_suppressed", "cause": None, "day": TODAY},
        feel={"counted": True, "days_collected": 30, "worse_items": ["fatigue", "mood"], "day": TODAY},
    )
    line = ready_render.verdict_line(red)
    assert line.startswith("RED"), line
    assert "HRV suppressed" in line and "fatigue" in line and "mood" in line, line

    recovering = _body("AMBER", ("recovery_pending",), recovery=PENDING)
    line = ready_render.verdict_line(recovering)
    assert line.startswith("AMBER"), line
    assert "recovering from a hard session" in line, line


def test_ac8_hrv_line_names_the_cause() -> None:
    # @AC-8: HRV unavailable: the HRV line names the cause.
    body = _body(hrv={"verdict": "hrv_unavailable", "cause": "baseline_unestablished", "day": TODAY})
    hrv = _lines(body)["hrv"]
    assert hrv.startswith("HRV: unavailable"), hrv
    assert "baseline_unestablished" in hrv, hrv


def test_ac3_counted_feel_with_no_answer_today_is_not_as_usual() -> None:
    # @AC-3: a counted feel signal with no answer today (its day is null) has nothing to compare, so
    # the line says it was not answered rather than "as usual"; answered today, it reads as usual.
    unanswered = _lines(_body(feel={"counted": True, "days_collected": 30, "worse_items": [], "day": None}))
    assert unanswered["feel"] == "how you feel: not answered today", unanswered
    answered = _lines(_body())
    assert answered["feel"] == "how you feel: as usual", answered
