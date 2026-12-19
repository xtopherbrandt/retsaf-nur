"""The text of `runcoach ready`: the four signal lines, the verdict line and the advice.

Everything here reads the `GET /readiness` body as a plain dict (the CLI does not import the API
package). Times are printed as served: ``session_end`` and ``recovered_at`` arrive as local
ISO-8601 with an offset in the athlete's timezone, so they are parsed and printed without any
conversion, and the computer's clock and zone are never read.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

# The plain words for each fired signal, in the served order.
_FIRED_WORDS = {
    "hrv_suppressed": "HRV suppressed",
    "resting_hr_elevated": "resting HR elevated",
    "feel_worse": "feel worse",
    "recovery_pending": "recovering from a hard session",
}

_HRV_WORDS = {"hrv_normal": "normal", "hrv_suppressed": "suppressed"}

# AC-11: the plain advice when today's workout is not one runcoach sent.
_ADVICE = {
    "AMBER": "cut the work by about 40% or drop one intensity",
    "RED": "run easy or rest",
}


def _short_day(day: date) -> str:
    return day.strftime("%a %d %b")


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _dated(line: str, signal_day: date | None, judged: date, dated: bool) -> str:
    """AC-13: every line is dated after a failed fetch, and a stale signal is never shown undated."""
    if dated:
        return f"{line} (as of {_short_day(signal_day or judged)})"
    if signal_day is not None and signal_day != judged:
        return f"{line} (as of {_short_day(signal_day)})"
    return line


def _hrv_line(hrv: dict[str, Any]) -> str:
    verdict = hrv["verdict"]
    if verdict in _HRV_WORDS:
        return f"HRV: {_HRV_WORDS[verdict]}"
    cause = hrv.get("cause")
    return f"HRV: unavailable ({cause})" if cause else "HRV: unavailable"


def _resting_hr_line(rhr: dict[str, Any]) -> str:
    state = rhr["state"]
    if state == "not_enough_days":
        return "resting HR: not enough days"
    if state == "no_reading":
        newest = _day(rhr.get("day"))
        if newest is None:
            return "resting HR: no reading today"
        return f"resting HR: no reading today (newest {_short_day(newest)})"
    return f"resting HR: {rhr['bpm']:.0f} bpm vs 28-day mean {rhr['mean_bpm']:.1f}, {state}"


def _recovery_line(recovery: dict[str, Any]) -> str:
    if recovery["state"] == "none":
        return "recent hard sessions: none in the window"
    ended = datetime.fromisoformat(recovery["session_end"])
    head = f"recent hard sessions: HR load {recovery['load']:.0f} on {_short_day(ended.date())}"
    if recovery["state"] == "passed":
        return f"{head}, recovered"
    until = datetime.fromisoformat(recovery["recovered_at"])
    return f"{head}, recovering until {_short_day(until.date())} {until:%H:%M}"


def _feel_line(feel: dict[str, Any], judged: date) -> str:
    if not feel["counted"]:
        # AC-2: the feel signal is shown but not counted before 28 days hold an answer.
        return f"how you feel: {feel['days_collected']} of 28 days collected, not counted yet"
    if _day(feel.get("day")) != judged:
        # AC-3: with no answer on the judged day there is nothing to compare with the baseline.
        return "how you feel: not answered today"
    worse = feel["worse_items"]
    if not worse:
        return "how you feel: as usual"
    return f"how you feel: {', '.join(worse)} worse than usual"


def signal_lines(body: dict[str, Any], dated: bool) -> list[str]:
    """AC-3: one line each for HRV, resting HR, recent hard sessions and how you feel, in that order."""
    judged = date.fromisoformat(body["day"])
    rhr = body["resting_hr"]
    recovery = body["recovery"]
    # A no-reading line already names its newest day; it is dated only after a failed fetch.
    rhr_day = None if rhr["state"] == "no_reading" and not dated else _day(rhr.get("day"))
    # The recovery signal is judged on the day itself; after a failed fetch it is dated by the
    # stored run it read.
    recovery_day = None
    if dated and recovery.get("session_end"):
        recovery_day = datetime.fromisoformat(recovery["session_end"]).date()
    return [
        _dated(_hrv_line(body["hrv"]), _day(body["hrv"].get("day")), judged, dated),
        _dated(_resting_hr_line(rhr), rhr_day, judged, dated),
        _dated(_recovery_line(recovery), recovery_day, judged, dated),
        _dated(_feel_line(body["feel"], judged), _day(body["feel"].get("day")), judged, dated),
    ]


def _fired_words(body: dict[str, Any]) -> str:
    words = []
    for name in body["fired"]:
        word = _FIRED_WORDS.get(name, name.replace("_", " "))
        if name == "feel_worse" and body["feel"]["worse_items"]:
            word = f"{word} ({', '.join(body['feel']['worse_items'])})"
        words.append(word)
    return ", ".join(words)


def verdict_line(body: dict[str, Any]) -> str:
    """The verdict and what fired, in plain words."""
    if body["verdict"] == "GREEN":
        return "GREEN: Go as planned"  # AC-7
    return f"{body['verdict']}: {_fired_words(body)}"


def advice(verdict: str) -> str | None:
    """AC-11: the plain advice for an amber or red day; green gets none."""
    return _ADVICE.get(verdict)
