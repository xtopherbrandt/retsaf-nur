"""A course's profile and hill ratio from its points (F042 reference sections 1, 2.2 and 6).

``profile(points)`` takes ``(lat, lon, ele)`` points in course order (tracks and segments already
joined in document order by the reader) and returns a ``CourseProfile`` or a ``CourseRefused``:

1. **Distance**: the cumulative haversine distance between consecutive points, radius
   ``EARTH_RADIUS_M``; the step between two segments counts like any other. ``L`` is the last
   cumulative distance. ``L = 0`` is ``course_too_few_points`` and ``L > MAX_COURSE_LENGTH_M`` is
   ``course_too_long``, both checked before any grid is built.
2. **Resample**: grid points at ``x_k = k * COURSE_GRID_M`` (a product, never a running sum) for
   ``k = 0 .. floor(L / COURSE_GRID_M)``, plus ``L`` when ``L - x_last > 1e-9``. Elevation, latitude
   and longitude are interpolated linearly between the two source points bracketing each grid
   point; a zero-length source step takes the earlier point.
3. **Smooth**: ``profile.centred_mean`` over the grid elevations with the session gate's
   ``ALTITUDE_SMOOTHING_WINDOW`` (3 samples), clipped one-sided at the ends.
4. **Grade**: ``grade.window_grades`` over the smoothed grid at every grid step's midpoint (the
   inclusive +-``GRADE_HALF_WIDTH_M`` window), then ``gap.clamp_grade``, priced by ``gap.g``.
5. ``r = sum(step_m * g) / L``; climb and descent by ``descriptors.hysteresis_climb`` over the
   smoothed grid; ``interpolated_fraction`` = the source steps longer than ``INTERPOLATION_GAP_M``
   over ``L``; ``clamped_fraction`` = the metres priced at a clamped grade over ``L``;
   ``net_elevation_m`` = the last grid elevation minus the first, read before smoothing: the
   grid's ends are the course's ends, so C9 (200 m falling to 0) reads -200 as reference
   section 6 states, where the one-sided smoothed ends would read about -199.96.

Finite elevations can still overflow in steps 2-5 (6e307 m everywhere makes the 3-sample sum
infinite). When any value the steps compute is non-finite (an interpolated or smoothed elevation, a
grade, the climb, the descent, the net elevation or ``r``), the course is ``course_not_gpx``, "the
elevations are too large to read". No plausibility bound is applied: a finite but implausible
course whose figures stay finite is profiled.

``profile_from_distances`` runs the same steps from a distance series instead of coordinates.
``resample`` is step 2 alone: a recorded run's stored profile is its own distance and gate-smoothed
altitude resampled to the grid (reference section 2.1), with no second smoothing.

Pure: lists of floats, no numpy, nothing from ``runcoach_api.ingestion``. A 250 km course is about
50,000 grid points.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass

from runcoach_api.metrics.descriptors import hysteresis_climb
from runcoach_api.metrics.gap import clamp_grade, g
from runcoach_api.metrics.grade import GRADE_HALF_WIDTH_M, window_grades
from runcoach_api.metrics.profile import ALTITUDE_SMOOTHING_WINDOW, centred_mean

MAX_LENGTH_MISMATCH = 0.05
"""F042 reference section 1, row ``max_length_mismatch``: a course more than 5 % (with a 1e-9
relative slack) off the goal distance is refused; within it the course is fitted to the goal."""

MAX_COURSE_LENGTH_M = 250000
"""F042 reference section 1, row ``max_course_length_m``: a course longer than 250 km is refused
before any grid is built (a resource guard against a stray point)."""

COURSE_GRID_M = 5
"""F042 reference section 1, row ``course_grid_m``: the uniform resampling grid, in metres."""

INTERPOLATION_GAP_M = 50
"""F042 reference section 1, row ``interpolation_gap_m`` (REG-12): a source step longer than 50 m is
filled by linear interpolation and its length counted as interpolated."""

EARTH_RADIUS_M = 6371008.8
"""F042 reference section 2.2 step 1: the haversine radius, the mean Earth radius in metres."""

_GRID_END_SLACK_M = 1e-9  # reference section 2.2 step 2: L joins the grid when L - x_last > 1e-9

TOO_FEW_POINTS = "course_too_few_points"
TOO_LONG = "course_too_long"
NOT_GPX = "course_not_gpx"


@dataclass(frozen=True)
class CourseRefused:
    """A course that is not profiled: ``code`` is the 422 code, ``detail`` names the figure."""

    code: str
    detail: str


_NOT_FINITE = CourseRefused(NOT_GPX, "the elevations are too large to read")
"""Finite elevations whose profile arithmetic overflows (an interpolated or smoothed elevation, a
grade, the climb or descent, the net elevation or ``r`` comes out non-finite). This is an overflow
screen, not a plausibility bound: a finite but implausible course whose figures stay finite is
profiled."""


def _all_finite(*series: Sequence[float]) -> bool:
    return all(math.isfinite(v) for values in series for v in values)


@dataclass(frozen=True)
class CourseGrid:
    """A course resampled to the grid: one entry per grid point in each list.

    ``lat`` and ``lon`` are ``None`` when the source had no positions.
    """

    distance_m: list[float]
    elevation_m: list[float]
    lat: list[float] | None
    lon: list[float] | None


@dataclass(frozen=True)
class CourseProfile:
    """The figures of reference section 2.2 step 5, with the smoothed grid they were read from."""

    length_m: float
    hill_ratio: float
    climb_m: float
    descent_m: float
    net_elevation_m: float
    interpolated_fraction: float
    clamped_fraction: float
    grid: CourseGrid


def haversine_m(a: Sequence[float], b: Sequence[float]) -> float:
    """The great-circle distance between two ``(lat, lon, ...)`` points in degrees, metres."""
    phi1 = math.radians(a[0])
    phi2 = math.radians(b[0])
    dlon = math.radians(b[1] - a[1])
    h = math.sin((phi2 - phi1) / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(min(1.0, h)))


def cumulative_distance(points: Sequence[Sequence[float]]) -> list[float]:
    """The cumulative haversine distance along ``points``, starting at 0."""
    s = [0.0]
    for a, b in itertools.pairwise(points):
        s.append(s[-1] + haversine_m(a, b))
    return s


def grid_distances(length_m: float) -> list[float]:
    """The grid ``x_k = k * COURSE_GRID_M`` over ``[0, length_m]``, plus ``length_m`` past the last.

    Each grid distance is a product, never a running sum, so no rounding accumulates.
    """
    step = float(COURSE_GRID_M)
    n = math.floor(length_m / step)
    xs = [k * step for k in range(n + 1)]
    if length_m - xs[-1] > _GRID_END_SLACK_M:
        xs.append(length_m)
    return xs


def resample(
    s: Sequence[float],
    elevation: Sequence[float],
    lat: Sequence[float] | None = None,
    lon: Sequence[float] | None = None,
) -> CourseGrid:
    """Step 2: the series resampled to ``grid_distances(s[-1])`` by linear interpolation.

    ``s`` is non-decreasing with at least two entries and ``s[-1] > 0``. A grid point is
    interpolated between the source points ``j`` and ``j + 1`` where ``j`` is the last point before
    it (``s[j + 1] >= x``); a zero-length source step takes the earlier point's values.
    """
    if len(s) < 2 or len(elevation) != len(s):
        raise ValueError("resample needs at least two points and one elevation per distance")
    series: list[Sequence[float]] = [elevation]
    if lat is not None and lon is not None:
        series += [lat, lon]
    xs = grid_distances(s[-1])
    out: list[list[float]] = [[] for _ in series]
    j = 0
    last = len(s) - 1
    for x in xs:
        while j + 1 < last and s[j + 1] < x:
            j += 1
        ds = s[j + 1] - s[j]
        f = 0.0 if ds == 0.0 else (x - s[j]) / ds
        for values, column in zip(series, out):
            column.append(values[j] + f * (values[j + 1] - values[j]))
    has_positions = len(out) == 3
    return CourseGrid(
        distance_m=xs,
        elevation_m=out[0],
        lat=out[1] if has_positions else None,
        lon=out[2] if has_positions else None,
    )


def length_refusal(length_m: float) -> CourseRefused | None:
    """The ``course_too_long`` refusal of a course ``length_m`` long, or None within the limit.

    Both add paths check it before any grid is built: a GPX course on its haversine length, a run
    course on its features' ``distance_m`` (reference section 2.1's ``L``)."""
    if length_m > MAX_COURSE_LENGTH_M:
        return CourseRefused(
            TOO_LONG,
            f"the course is {length_m:.1f} m long, over the {MAX_COURSE_LENGTH_M} m limit",
        )
    return None


def profile(points: Sequence[Sequence[float]]) -> CourseProfile | CourseRefused:
    """The profile of ``(lat, lon, ele)`` points in course order, or the refusal (module docstring)."""
    if len(points) < 2:
        return CourseRefused(TOO_FEW_POINTS, f"a course needs at least two points, got {len(points)}")
    s = cumulative_distance(points)
    return profile_from_distances(
        s,
        [p[2] for p in points],
        [p[0] for p in points],
        [p[1] for p in points],
    )


def profile_from_distances(
    s: Sequence[float],
    elevation: Sequence[float],
    lat: Sequence[float] | None = None,
    lon: Sequence[float] | None = None,
) -> CourseProfile | CourseRefused:
    """Steps 2-5 from a cumulative distance series, with the length refusals checked first."""
    if len(s) < 2:
        return CourseRefused(TOO_FEW_POINTS, f"a course needs at least two points, got {len(s)}")
    length = s[-1]
    if not length > 0.0:
        return CourseRefused(TOO_FEW_POINTS, "the course's points span no distance (length 0 m)")
    too_long = length_refusal(length)
    if too_long is not None:
        return too_long

    raw = resample(s, elevation, lat, lon)
    xs = raw.distance_m
    smoothed = [float(v) for v in centred_mean(raw.elevation_m, ALTITUDE_SMOOTHING_WINDOW)]  # type: ignore[arg-type]
    if not _all_finite(raw.elevation_m, smoothed):
        return _NOT_FINITE
    mids = [(xs[k] + xs[k + 1]) / 2 for k in range(len(xs) - 1)]
    grades = window_grades(xs, smoothed, mids, GRADE_HALF_WIDTH_M)
    if not _all_finite([i for i in grades if i is not None]):
        return _NOT_FINITE

    equivalent_m = 0.0
    clamped_m = 0.0
    for k, i in enumerate(grades):
        if i is None:
            # Unreachable on a grid: a step's own two ends lie within half a step of its midpoint.
            raise ValueError(f"grid step {k} has no grade")
        step = xs[k + 1] - xs[k]
        i_clamped, was_clamped = clamp_grade(i)
        equivalent_m += step * g(i_clamped)
        if was_clamped:
            clamped_m += step

    climb, descent = hysteresis_climb(smoothed)
    hill_ratio = equivalent_m / length
    net = raw.elevation_m[-1] - raw.elevation_m[0]
    if not _all_finite([climb, descent, hill_ratio, net]):
        return _NOT_FINITE
    gap_m = float(INTERPOLATION_GAP_M)
    interpolated_m = sum(b - a for a, b in itertools.pairwise(s) if b - a > gap_m)
    return CourseProfile(
        length_m=length,
        hill_ratio=hill_ratio,
        climb_m=climb,
        descent_m=descent,
        net_elevation_m=net,
        interpolated_fraction=interpolated_m / length,
        clamped_fraction=clamped_m / length,
        grid=CourseGrid(distance_m=xs, elevation_m=smoothed, lat=raw.lat, lon=raw.lon),
    )
