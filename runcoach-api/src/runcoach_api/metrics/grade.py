"""The gradient window over reconstructed distance (F013 AC3, spec/03 section 3.3.1 as amended).

For each counted segment of a ``segments.TimeBase`` this module reports the
**raw** grade ``i`` over a window of ``+-GRADE_HALF_WIDTH_M`` of reconstructed
distance ``s`` around the segment's midpoint, or ``None`` when the segment has
no grade. The rule, from the F013 reference (section 3):

    m = (s[k] + s[k+1]) / 2
    window = every record j with altitude present and m - w <= s[j] <= m + w
    i = (altitude[l] - altitude[f]) / (s[l] - s[f])     f, l = first, last window record

Fewer than two window records, or ``s[l] <= s[f]``, means **no grade**; so
does a segment that is not counted (a stationary break or a dt = 0
duplicate). The window clips one-sided at the session's ends. It walks ``s``,
never the raw ``distance`` and never time, so a stationary pause (``s`` does
not advance across it) and a distance regression (which contributes 0 m)
cannot make it non-contiguous: both sides of a stationary pause sit at one
``s`` and fall in one window. A moving gap (a break crossed at
``segments.MOVING_GAP_MIN_SPEED_M_S`` or more; IDEA-126, ruled 2026-10-10) is
counted, so ``s`` advances across it by the ground covered, and the segment
is graded like any other, from the altitude records inside its +-25 m window
around the gap's midpoint. Neither end record of a gap over about 50 m lies
in that window, so such a gap has no grade and falls back to raw pace with
``gap_unavailable``.

**Why a distance window and not the gate's 3-sample smoothing window.** Every
fixture's altitude is quantized at 0.2 m, so a grade taken over three samples
reaches |i| = 4.13 on real data, far outside Minetti's measured domain. A
4 m step inside 3 m of distance is *diluted* over about 50 m here (|i| <= 0.09)
rather than clamped or dropped. The altitude is already the gate's smoothed
stream and is not re-smoothed here.

**What this module does not do.** It does not clamp and does not call
``gap.g``: the session transform clamps through ``gap.clamp_grade`` and counts
what it clamped, so the clamp stays a visible seam. It does not window on
record count, which is why the reference's measured ratios are approximations
of this rule rather than its output.

**Pure, by design.** It reads only ``tb.records[j].altitude``, ``tb.s`` and
``tb.segments[k].counted``; a non-finite altitude never reaches it because
``segments.screen`` has already made it absent. The sweep is two pointers over
the monotone ``s``, O(n): midpoints are non-decreasing in ``k``, so both window
edges only move forward.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from runcoach_api.metrics.segments import TimeBase

# The half-width of the gradient window, in metres of reconstructed distance:
# spec/03 section 3.3.1 as amended, a heuristic default ratified in F013's Decision Log
# ("gradient over +-25 m (heuristic default)"; 3 samples and +-50 m were rejected).
GRADE_HALF_WIDTH_M = 25.0


def segment_grades(tb: TimeBase, half_width_m: float = GRADE_HALF_WIDTH_M) -> list[float | None]:
    """One entry per segment of ``tb.segments``: the raw grade, or ``None`` when there is no grade.

    A segment has no grade when it is not counted, when fewer than two records
    with altitude present lie within ``half_width_m`` of its midpoint on ``s``,
    or when those records span no distance (``s[l] <= s[f]``, as when the
    runner stands still). Nothing is clamped here. ``half_width_m`` must be a
    positive finite number.
    """
    _check_half_width(half_width_m)

    s = tb.s
    # (s, altitude) of every record with altitude present, in record order, so s is non-decreasing.
    present_s: list[float] = []
    present_alt: list[float] = []
    for j, rec in enumerate(tb.records):
        if rec.altitude is not None:
            present_s.append(s[j])
            present_alt.append(rec.altitude)
    mids = [(s[seg.k] + s[seg.k + 1]) / 2 for seg in tb.segments if seg.counted]
    graded = iter(window_grades(present_s, present_alt, mids, half_width_m))
    return [next(graded) if seg.counted else None for seg in tb.segments]


def window_grades(
    s: Sequence[float],
    alt: Sequence[float],
    mids: Sequence[float],
    half_width_m: float = GRADE_HALF_WIDTH_M,
) -> list[float | None]:
    """One entry per midpoint in ``mids``: the raw grade over ``+-half_width_m`` of ``s``, or ``None``.

    ``s`` and ``alt`` are the distance and altitude of the points with altitude
    present, in order, so ``s`` is non-decreasing; ``mids`` must be
    non-decreasing too. For a midpoint ``m`` the window is every point with
    ``m - w <= s <= m + w``, inclusive at both ends and clipped one-sided where
    the points end; the grade is ``(alt[l] - alt[f]) / (s[l] - s[f])`` over its
    first and last points. Fewer than two points, or ``s[l] <= s[f]``, is no
    grade. ``segment_grades`` passes the midpoint of every counted segment; a
    course profile passes the midpoint of every grid step.
    """
    _check_half_width(half_width_m)
    n = len(s)
    first = 0  # the first point with s >= m - w
    end = 0  # one past the last point with s <= m + w

    grades: list[float | None] = []
    for m in mids:
        low, high = m - half_width_m, m + half_width_m
        while first < n and s[first] < low:
            first += 1
        while end < n and s[end] <= high:
            end += 1
        if end - first < 2:
            grades.append(None)
            continue
        s_f, alt_f = s[first], alt[first]
        s_l, alt_l = s[end - 1], alt[end - 1]
        ds = s_l - s_f
        if ds <= 0.0:
            grades.append(None)
            continue
        grades.append((alt_l - alt_f) / ds)
    return grades


def _check_half_width(half_width_m: float) -> None:
    if not math.isfinite(half_width_m) or half_width_m <= 0.0:
        raise ValueError(f"half_width_m must be positive and finite, got {half_width_m!r}")
