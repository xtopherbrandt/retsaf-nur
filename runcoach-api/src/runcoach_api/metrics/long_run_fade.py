"""One long run's fade: the EF drift from its first third to its final third (F040 reference
section 2).

**Pure, by design**, on the pattern of ``metrics.steady_response``: it imports neither the store nor
the configuration nor the web layer, and reads no clock. It takes the blocks
``steady_response.minute_blocks`` returns and the flags ``steady_response.steady_flags`` returns
(any objects with ``minute``, ``gap_pace_s_km`` and ``ef`` will do) and the session's timer and
summary duration.

- ``long_enough`` decides whether the run is long (section 2 item 1).
- ``equal_pace`` marks a steady minute within 5 % of the run's median steady GAP pace (item 2).
- ``third`` places a minute in the first or final third of the elapsed span S (item 3).
- ``run_fade`` builds the body keys the feature saves: ``fade``, ``fade_unavailable`` and
  ``fade_minutes`` (items 4 and 5).

``fade_minutes`` holds the equal-pace steady minute counts of each third, ``{"first", "final"}``,
when the run is long but a third has fewer than ``MIN_THIRD_MINUTES`` of them; it is None for a
short run and for a served fade, whose counts are ``minutes_first`` and ``minutes_final`` inside
``fade``.

Two refusals are deliberate: ``flags`` of another length than ``blocks`` raises ``ValueError``
rather than being cut short by ``zip``, and a first third whose EF median is not positive raises
``ValueError`` (a block's ``ef`` is positive by construction in ``minute_blocks``; a zero would
divide by zero and ``too_few_minutes`` does not describe it).
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from typing import Protocol

from runcoach_api.metrics.finite import finite

# The rules (ruling R2). Changing any of these constants raises ``steady_response.RULES_VERSION``,
# since the fade is saved in the run's response body.
#: A run is long when its timer (or, failing that, its summary duration) is at least this, in s.
LONG_RUN_S = 5400
#: An equal-pace minute is within this fraction of the run's median steady GAP pace.
EQUAL_PACE_TOL = 0.05
#: Each third needs at least this many equal-pace steady minutes for a fade.
MIN_THIRD_MINUTES = 5

SHORT_RUN = "short_run"
TOO_FEW_MINUTES = "too_few_minutes"

FIRST = "first"
FINAL = "final"


class _Minute(Protocol):
    minute: float
    gap_pace_s_km: float
    ef: float


def equal_pace(pace: float, median: float) -> bool:
    """Whether a GAP pace is within ``EQUAL_PACE_TOL`` of the median: |p - m| <= 0.05 x m."""
    return abs(pace - median) <= EQUAL_PACE_TOL * median


def third(minute: float, s: float) -> str | None:
    """``"first"`` when ``minute`` < S/3, ``"final"`` when ``minute`` >= 2S/3, else None."""
    if minute < s / 3:
        return FIRST
    if minute >= 2 * s / 3:
        return FINAL
    return None


def long_enough(timer_s: object, duration_s: object) -> bool:
    """Whether the run is long: the timer when it is a finite real number, else ``duration_s`` on
    the same screen, at least ``LONG_RUN_S``. With neither, the run is not long.

    A finite timer is used as it is, even when it is zero or negative (as the race reader does):
    it does not fall back to the duration. A bool, a string, None, nan or an infinity is not a
    timer and falls back.
    """
    value = finite(timer_s)
    if value is None:
        value = finite(duration_s)
    return value is not None and value >= LONG_RUN_S


def _too_few(first: int, final: int) -> dict:
    return {
        "fade": None,
        "fade_unavailable": TOO_FEW_MINUTES,
        "fade_minutes": {FIRST: first, FINAL: final},
    }


def run_fade(
    blocks: Sequence[_Minute],
    flags: Sequence[bool],
    timer_s: object,
    duration_s: object,
) -> dict:
    """The run's ``fade``, ``fade_unavailable`` and ``fade_minutes`` (reference section 2).

    S is the largest block ``minute`` plus 1 over every block, steady or not; m is the median
    ``gap_pace_s_km`` of the steady minutes; each third's EF is the median block ``ef`` of its
    equal-pace steady minutes. ``fade_pct`` is unrounded, and kept as is when negative.
    """
    if len(flags) != len(blocks):
        raise ValueError(f"{len(flags)} steady flags for {len(blocks)} blocks")
    if not long_enough(timer_s, duration_s):
        return {"fade": None, "fade_unavailable": SHORT_RUN, "fade_minutes": None}

    steady = [b for b, flag in zip(blocks, flags, strict=True) if flag]
    if not steady:
        return _too_few(0, 0)
    s = max(b.minute for b in blocks) + 1
    m = statistics.median(b.gap_pace_s_km for b in steady)
    first: list[float] = []
    final: list[float] = []
    for b in steady:
        if not equal_pace(b.gap_pace_s_km, m):
            continue
        where = third(b.minute, s)
        if where == FIRST:
            first.append(b.ef)
        elif where == FINAL:
            final.append(b.ef)
    if len(first) < MIN_THIRD_MINUTES or len(final) < MIN_THIRD_MINUTES:
        return _too_few(len(first), len(final))

    ef_first = statistics.median(first)
    ef_final = statistics.median(final)
    if not ef_first > 0.0:
        raise ValueError(f"the first third's EF is {ef_first}, not positive")
    return {
        "fade": {
            "fade_pct": (ef_first - ef_final) / ef_first * 100,
            "ef_first": ef_first,
            "ef_final": ef_final,
            "minutes_first": len(first),
            "minutes_final": len(final),
            "minutes_total": s,
            "median_steady_gap_s_km": m,
        },
        "fade_unavailable": None,
        "fade_minutes": None,
    }
