"""Sync's re-send rules: moved, edited or unchanged, and the range text it prints.

Pure: no I/O, no Garmin client. Targets are m/s pairs `(targetValueOne, targetValueTwo)`,
value one the slower end; the printed range is s/km, fast end first.
"""

from __future__ import annotations

from typing import Any, Literal

from runcoach_cli.garmin_workout import MOVED_MPS, difference


def moved(sent: list[tuple[float, float]], today: list[tuple[float, float]]) -> bool:
    """True when any end of any work step differs by more than MOVED_MPS (m/s).

    Equal or within 1 mm/s is not moved (AC-1); a widened band with the same centre is
    moved (AC-3); a changed number of work steps is moved (AC-2).
    """
    if len(sent) != len(today):
        return True
    for (s_one, s_two), (t_one, t_two) in zip(sent, today):
        if _over(s_one, t_one) or _over(s_two, t_two):
            return True
    return False


def _over(a: float, b: float) -> bool:
    # Rounded to 1e-6 m/s so float noise never puts exactly 1 mm/s over the line (AC-1).
    return round(abs(float(a) - float(b)), 6) > MOVED_MPS


def copy_state(
    garmin_copy: dict[str, Any],
    sent_json: dict[str, Any],
    pending_json: dict[str, Any] | None,
) -> Literal["sent", "pending", "edited"]:
    """Which recorded version Garmin's copy equals, or `edited` when neither (AC-4).

    A copy equal to the pending version (a re-send whose restore also failed) is not an
    edit, so the next sync re-sends it (AC-8).
    """
    if difference(sent_json, garmin_copy) is None:
        return "sent"
    if pending_json is not None and difference(pending_json, garmin_copy) is None:
        return "pending"
    return "edited"


def _pace(mps: float, places: int) -> str:
    scale = 10**places
    units = round(1000 / mps * scale)
    minutes, rest = divmod(units, 60 * scale)
    whole, frac = divmod(rest, scale)
    return f"{minutes}:{whole:02d}.{frac:0{places}d}"


def _band(target: tuple[float, float], places: int) -> str:
    slow_one, fast_two = target
    return f"{_pace(fast_two, places)}-{_pace(slow_one, places)}"


def range_text(before: tuple[float, float], after: tuple[float, float]) -> tuple[str, str]:
    """`4:10.7-4:26.2` for each band; both at 0.01 s/km when their 0.1 s/km forms are equal (AC-2)."""
    a, b = _band(before, 1), _band(after, 1)
    if a == b:
        return _band(before, 2), _band(after, 2)
    return a, b
