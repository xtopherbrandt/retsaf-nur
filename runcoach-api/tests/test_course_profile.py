"""The course profile and hill ratio (F042 AC2's numerics; F042 reference sections 1, 2.2 and 6).

Every expected figure comes from two places outside ``metrics/course.py``: the literals of the
reference section 6 worked examples, typed in here, and ``support/course_oracle.py``, a port of the
discuss-time oracle that imports nothing from runcoach (pinned below by an import walk).

Profiles are laid out as GPX points along longitude 0 at ``lat = s / 111195.0797`` degrees, 9
decimals, so ``course.profile`` reads distance from coordinates. The coordinates are exact only to
about 1e-4 m per point, and the 1 m hysteresis count is a knife edge on the "one hill" course (a
5 m grid step rises 0.2 m, so five steps reach exactly 1.0 m): through coordinates C1's climb reads
39.8 m in both the code and the oracle. The section 6 climb and descent literals were computed on
the exact distance series, so they are checked through ``profile_from_distances``; every other
literal is checked through the coordinates as well.

The perturbation tests break one named rule at a time and assert C1's (C8's for the clamp)
figures move past tolerance, so each rule is shown to be read.
"""

from __future__ import annotations

import ast
import importlib.util
import itertools
import math
import sys
from pathlib import Path

import pytest
from runcoach_api.metrics import course, gap

SUPPORT = Path(__file__).parent / "support"
ORACLE_PATH = SUPPORT / "course_oracle.py"


def _load_support(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


oracle = _load_support("course_oracle")

LENGTH_TOL = 1e-3
FRACTION_TOL = 1e-6
D = oracle.HALF_D


def _profile(s: list[float], e: list[float]) -> course.CourseProfile:
    result = course.profile(oracle.points(s, e))
    assert isinstance(result, course.CourseProfile), result
    return result


def _series_profile(s: list[float], e: list[float]) -> course.CourseProfile:
    result = course.profile_from_distances(s, e)
    assert isinstance(result, course.CourseProfile), result
    return result


def _assert_matches_oracle(got: course.CourseProfile, want: dict[str, float]) -> None:
    assert abs(got.length_m - want["L"]) <= LENGTH_TOL, (got.length_m, want["L"])
    assert abs(got.hill_ratio - want["r"]) <= FRACTION_TOL, (got.hill_ratio, want["r"])
    assert abs(got.climb_m - want["climb"]) <= LENGTH_TOL, (got.climb_m, want["climb"])
    assert abs(got.descent_m - want["descent"]) <= LENGTH_TOL, (got.descent_m, want["descent"])
    assert abs(got.net_elevation_m - want["net"]) <= LENGTH_TOL, (got.net_elevation_m, want["net"])
    assert abs(got.interpolated_fraction - want["interp"]) <= FRACTION_TOL
    assert abs(got.clamped_fraction - want["clamped"]) <= FRACTION_TOL


def _close(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol


def test_the_oracle_imports_nothing_from_runcoach() -> None:
    tree = ast.parse(ORACLE_PATH.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            names.add(module)
            names.update(f"{module}.{alias.name}" for alias in node.names)
    assert names, "the walk saw no imports"
    assert not {n for n in names if n.split(".")[0].startswith("runcoach") or n.startswith(".")}, names
    assert not any(n.split(".")[0] in {"numpy", "scipy"} for n in names), names
    docstring = ast.get_docstring(tree) or ""
    assert "imports nothing from ``runcoach``" in docstring


def test_c1_figures() -> None:
    s, e = oracle.hill(D)
    got = _profile(s, e)
    _assert_matches_oracle(got, oracle.from_points(oracle.points(s, e)))
    # Reference section 6, C1: L 21097.5, r 1.001903, interpolated 0, clamped 0.
    assert _close(got.length_m, 21097.5, LENGTH_TOL)
    assert _close(got.hill_ratio, 1.001903, FRACTION_TOL)
    assert got.interpolated_fraction == 0.0
    assert got.clamped_fraction == 0.0
    # The literals on the exact distance series: climb 39.000, descent 39.000, net 0.
    exact = _series_profile(s, e)
    _assert_matches_oracle(exact, oracle.profile(s, e))
    assert _close(exact.length_m, 21097.5, LENGTH_TOL)
    assert _close(exact.hill_ratio, 1.001903, FRACTION_TOL)
    assert _close(exact.climb_m, 39.0, LENGTH_TOL)
    assert _close(exact.descent_m, 39.0, LENGTH_TOL)
    assert _close(exact.net_elevation_m, 0.0, LENGTH_TOL)
    # The stored grid: every 5 m, a product, smoothed elevation, positions interpolated.
    grid = got.grid
    assert len(grid.distance_m) == math.floor(got.length_m / 5) + 2
    assert grid.distance_m[1000] == 1000 * 5.0
    assert grid.distance_m[-1] == got.length_m
    assert grid.lat is not None and grid.lon is not None
    assert len(grid.lat) == len(grid.lon) == len(grid.elevation_m) == len(grid.distance_m)
    assert all(v == 0.0 for v in grid.lon)
    assert _close(grid.lat[1000], 5000.0 / oracle.METRES_PER_DEGREE, 1e-8)


def test_c2_figures() -> None:
    s, e = oracle.hill(20850.0)
    got = _profile(s, e)
    _assert_matches_oracle(got, oracle.from_points(oracle.points(s, e)))
    # Reference section 6, C2: L 20850.000, r 1.001902.
    assert _close(got.length_m, 20850.0, LENGTH_TOL)
    assert _close(got.hill_ratio, 1.001902, FRACTION_TOL)
    exact = _series_profile(s, e)
    _assert_matches_oracle(exact, oracle.profile(s, e))


def test_c3_interpolated() -> None:
    s, e = oracle.hill(D, step=100.0)
    got = _profile(s, e)
    _assert_matches_oracle(got, oracle.from_points(oracle.points(s, e)))
    # Reference section 6, C3: C1's figures, interpolated 1.000000.
    assert _close(got.length_m, 21097.5, LENGTH_TOL)
    assert _close(got.hill_ratio, 1.001903, FRACTION_TOL)
    assert _close(got.interpolated_fraction, 1.0, FRACTION_TOL)
    exact = _series_profile(s, e)
    assert _close(exact.climb_m, 39.0, LENGTH_TOL)
    assert _close(exact.descent_m, 39.0, LENGTH_TOL)
    c1 = _series_profile(*oracle.hill(D))
    assert _close(exact.hill_ratio, c1.hill_ratio, FRACTION_TOL)


def test_c7_flat_two_points() -> None:
    s, e = [0.0, D], [0.0, 0.0]
    got = _profile(s, e)
    _assert_matches_oracle(got, oracle.from_points(oracle.points(s, e)))
    # Reference section 6, C7: L 21097.500, r 1, interpolated 1.
    assert _close(got.length_m, 21097.5, LENGTH_TOL)
    assert got.hill_ratio == pytest.approx(1.0, abs=1e-12)
    assert _close(got.interpolated_fraction, 1.0, FRACTION_TOL)
    assert got.climb_m == got.descent_m == got.net_elevation_m == 0.0


def test_c8_wall_clamped() -> None:
    s, e = oracle.wall()
    got = _profile(s, e)
    _assert_matches_oracle(got, oracle.from_points(oracle.points(s, e)))
    # Reference section 6, C8: r 1.011775, climb 30.000, clamped 0.001422.
    assert _close(got.hill_ratio, 1.011775, FRACTION_TOL)
    assert _close(got.climb_m, 30.0, LENGTH_TOL)
    assert _close(got.clamped_fraction, 0.001422, FRACTION_TOL)
    assert _close(got.net_elevation_m, 30.0, LENGTH_TOL)
    exact = _series_profile(s, e)
    _assert_matches_oracle(exact, oracle.profile(s, e))
    assert _close(exact.climb_m, 30.0, LENGTH_TOL)


def test_c9_net_downhill() -> None:
    s, e = oracle.net_downhill()
    got = _profile(s, e)
    _assert_matches_oracle(got, oracle.from_points(oracle.points(s, e)))
    # Reference section 6, C9: r 0.949824, descent 199.147, net -200.
    assert _close(got.hill_ratio, 0.949824, FRACTION_TOL)
    assert _close(got.descent_m, 199.147, LENGTH_TOL)
    assert _close(got.net_elevation_m, -200.0, LENGTH_TOL)
    assert got.climb_m == 0.0
    exact = _series_profile(s, e)
    _assert_matches_oracle(exact, oracle.profile(s, e))


def test_haversine_101_points() -> None:
    pts = [(round(k * 0.001, 9), 0.0, 0.0) for k in range(101)]
    s = course.cumulative_distance(pts)
    # Reference section 6: L 11119.508023 m, the same as the two endpoints alone.
    assert _close(s[-1], 11119.508023, LENGTH_TOL)
    assert _close(s[-1], oracle.distances(pts)[-1], 1e-6)
    assert _close(s[-1], course.haversine_m((0.0, 0.0), (0.1, 0.0)), 1e-6)
    got = course.profile(pts)
    assert isinstance(got, course.CourseProfile)
    assert _close(got.length_m, 11119.508023, LENGTH_TOL)
    assert got.hill_ratio == pytest.approx(1.0, abs=1e-12)


def test_length_over_250_km_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_grid(*args, **kwargs):
        raise AssertionError("a grid was built before the length check")

    monkeypatch.setattr(course, "grid_distances", no_grid)
    monkeypatch.setattr(course, "resample", no_grid)
    # A stray point 3 degrees up the meridian: about 333.6 km.
    pts = [(0.0, 0.0, 0.0), (0.001, 0.0, 0.0), (3.0, 0.0, 0.0)]
    got = course.profile(pts)
    assert isinstance(got, course.CourseRefused)
    assert got.code == "course_too_long"
    assert "333585" in got.detail and "250000" in got.detail
    assert course.MAX_COURSE_LENGTH_M == 250000
    # Exactly at the limit is accepted (the refusal is strictly over it).
    monkeypatch.undo()
    at_limit = course.profile_from_distances([0.0, 250000.0], [0.0, 0.0])
    assert isinstance(at_limit, course.CourseProfile)
    over = course.profile_from_distances([0.0, 250000.001], [0.0, 0.0])
    assert isinstance(over, course.CourseRefused) and over.code == "course_too_long"


def test_zero_length_refused() -> None:
    same = [(49.1, -123.0, 10.0)] * 4
    got = course.profile(same)
    assert isinstance(got, course.CourseRefused)
    assert got.code == "course_too_few_points"
    one = course.profile([(49.1, -123.0, 10.0)])
    assert isinstance(one, course.CourseRefused) and one.code == "course_too_few_points"
    empty = course.profile([])
    assert isinstance(empty, course.CourseRefused) and empty.code == "course_too_few_points"


def test_the_course_end_joins_the_grid_past_1e_9_m() -> None:
    """Reference section 2.2 step 2: ``L`` joins the grid when ``L - x_last > 1e-9``. A flat course
    1000.4 m long has 1000.4 as its last grid point and is priced over all of it (``r == 1``); an end
    within 1e-9 m of the last product adds no point."""
    assert course.grid_distances(1000.4) == [k * 5.0 for k in range(201)] + [1000.4]
    flat = course.profile_from_distances([0.0, 1000.4], [0.0, 0.0])
    assert isinstance(flat, course.CourseProfile)
    print(f"  r {flat.hill_ratio!r}, last grid point {flat.grid.distance_m[-1]!r}")
    assert flat.grid.distance_m[-1] == 1000.4
    assert flat.hill_ratio == 1.0
    assert course.grid_distances(1000.0 + 1e-10) == [k * 5.0 for k in range(201)]


@pytest.mark.parametrize(
    "elevation",
    [[6e307] * 10, [1e308] * 10, [1e308 if k % 2 == 0 else -1e308 for k in range(10)]],
    ids=["constant_6e307", "constant_1e308", "alternating_1e308"],
)
def test_a_non_finite_profile_value_is_refused(elevation: list[float]) -> None:
    """Finite elevations whose profile arithmetic overflows return a ``CourseRefused`` with the
    ``course_not_gpx`` code instead of raising."""
    got = course.profile_from_distances([k * 11.0 for k in range(10)], elevation)
    assert isinstance(got, course.CourseRefused), got
    assert got.code == "course_not_gpx"
    assert got.detail == "the elevations are too large to read"


def _early_stages_finite(s: list[float], e: list[float]) -> bool:
    """Every resampled and smoothed elevation and every window grade is finite."""
    raw = course.resample(s, e)
    smoothed = [float(v) for v in course.centred_mean(raw.elevation_m, course.ALTITUDE_SMOOTHING_WINDOW)]
    xs = raw.distance_m
    mids = [(xs[k] + xs[k + 1]) / 2 for k in range(len(xs) - 1)]
    grades = [g for g in course.window_grades(xs, smoothed, mids, course.GRADE_HALF_WIDTH_M) if g is not None]
    return all(math.isfinite(v) for v in raw.elevation_m + smoothed + grades)


@pytest.mark.parametrize(
    ("s", "elevation"),
    [
        ([k * 11.0 for k in range(400)], [1e307 if k % 2 == 0 else -1e307 for k in range(400)]),
        ([k * 5.0 for k in range(21)], [-8.99e307] + [0.0] * 19 + [8.99e307]),
    ],
    ids=["climb_alternating_1e307", "net_ends_8.99e307"],
)
def test_an_overflowing_climb_or_net_is_refused(s: list[float], elevation: list[float]) -> None:
    """Each input reaches only the last non-finite check of ``profile_from_distances``: its
    elevations, smoothed values and grades are all finite, so the earlier checks pass it.

    - 400 points 11 m apart alternating +-1e307: the hysteresis climb and descent sum to inf.
    - ends at -8.99e307 and +8.99e307 with a flat middle: the climb and descent are finite, but
      last minus first (``net_elevation_m``) is inf.

    Either must be refused, never profiled with ``climb_m`` or ``net_elevation_m`` inf. The inputs of
    ``test_a_non_finite_profile_value_is_refused`` trip the earlier checks too, so they cannot see the
    last check, or any one of its terms, deleted."""
    assert _early_stages_finite(s, elevation)
    got = course.profile_from_distances(s, elevation)
    print(f"  got {got!r}"[:220])
    assert isinstance(got, course.CourseRefused), got
    assert got.code == "course_not_gpx"
    assert got.detail == "the elevations are too large to read"


def test_named_constants_and_zero_length_step() -> None:
    from runcoach_api import main

    # The mismatch constant is the one the goal routes read: main keeps no copy of its own.
    assert course.MAX_LENGTH_MISMATCH == 0.05
    assert main.course_profile is course
    assert "MAX_LENGTH_MISMATCH" not in vars(main)
    assert course.COURSE_GRID_M == 5
    assert course.INTERPOLATION_GAP_M == 50
    assert course.EARTH_RADIUS_M == 6371008.8
    # A zero-length source step takes the earlier point's elevation.
    grid = course.resample([0.0, 5.0, 5.0, 10.0], [0.0, 1.0, 7.0, 8.0])
    assert grid.distance_m == [0.0, 5.0, 10.0]
    assert grid.elevation_m == [0.0, 1.0, 8.0]
    assert grid.lat is None and grid.lon is None
    # The grid ends at L past the last product, and not when L is on the grid.
    assert course.grid_distances(12.5) == [0.0, 5.0, 10.0, 12.5]
    assert course.grid_distances(10.0) == [0.0, 5.0, 10.0]


# --- The interpolation gap: reference section 2.2 counts source steps longer than 50 m. ---


def _interpolated(s: list[float]) -> float:
    got = course.profile_from_distances(s, [0.0] * len(s))
    assert isinstance(got, course.CourseProfile), got
    return got.interpolated_fraction


def test_a_step_of_exactly_50_m_is_not_interpolated() -> None:
    # One source step of exactly 50.0 m (60.0 - 10.0, exact in binary): not longer than 50 m.
    assert _interpolated([0.0, 10.0, 60.0, 70.0]) == 0.0


def test_a_step_just_over_50_m_is_interpolated() -> None:
    # One 50.5 m step on a 70.5 m course: 50.5 / 70.5 of the length is interpolated.
    assert _interpolated([0.0, 10.0, 60.5, 70.5]) == pytest.approx(50.5 / 70.5, abs=1e-12)


def test_a_55_m_step_is_interpolated() -> None:
    # One 55 m step on a 75 m course: 55 / 75 of the length is interpolated.
    assert _interpolated([0.0, 10.0, 65.0, 75.0]) == pytest.approx(55.0 / 75.0, abs=1e-12)


# --- Perturbations: each named rule broken alone moves C1's (C8's) figures past tolerance. ---


def _c1() -> course.CourseProfile:
    return _profile(*oracle.hill(D))


def _moved(base: course.CourseProfile, got: course.CourseProfile) -> list[str]:
    moved = []
    for name, tol in (
        ("length_m", LENGTH_TOL),
        ("hill_ratio", FRACTION_TOL),
        ("climb_m", LENGTH_TOL),
        ("descent_m", LENGTH_TOL),
        ("clamped_fraction", FRACTION_TOL),
    ):
        if abs(getattr(base, name) - getattr(got, name)) > tol:
            moved.append(name)
    return moved


def test_skipping_smoothing_goes_red(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _c1()
    monkeypatch.setattr(course, "centred_mean", lambda values, window: list(values))
    got = _c1()
    assert "hill_ratio" in _moved(base, got), (base, got)


def _point_to_point(s, alt, mids, half_width_m=25.0):
    return [(alt[k + 1] - alt[k]) / (s[k + 1] - s[k]) for k in range(len(mids))]


def test_point_to_point_grade_goes_red(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _c1()
    monkeypatch.setattr(course, "window_grades", _point_to_point)
    got = _c1()
    assert "hill_ratio" in _moved(base, got), (base, got)


def _exclusive_window(s, alt, mids, half_width_m=25.0):
    """The window with both bounds exclusive: ``m - w < s < m + w``."""
    out = []
    first = end = 0
    for m in mids:
        while s[first] <= m - half_width_m:
            first += 1
        while end < len(s) and s[end] < m + half_width_m:
            end += 1
        out.append((alt[end - 1] - alt[first]) / (s[end - 1] - s[first]))
    return out


def test_exclusive_window_goes_red(monkeypatch: pytest.MonkeyPatch) -> None:
    """An exclusive bound is read only where a window bound lands on a grid point.

    A 5 m step's midpoint sits 2.5 m off the grid, so ``m +- 25`` falls on a grid point only at
    the course's end, when ``L`` is 2.5 m past a grid point. C1 then reads alike under both
    bounds (its last 25 m are flat), so the rule is shown on a course built for it: 1002.5 m on
    the exact distance series, flat to 990 m and rising at 20 % after, where the window of the step
    [975, 980] reaches ``L`` exactly.
    """
    s = [k * 5.0 for k in range(201)] + [1002.5]
    e = [0.0 if v <= 990.0 else 0.2 * (v - 990.0) for v in s]
    base = _series_profile(s, e)
    c1 = _c1()
    monkeypatch.setattr(course, "window_grades", _exclusive_window)
    got = _series_profile(s, e)
    assert "hill_ratio" in _moved(base, got), (base.hill_ratio, got.hill_ratio)
    # On C1 the exclusive bound changes nothing (no bound lands on a grid point there).
    assert _moved(c1, _c1()) == []


def test_clamp_off_goes_red(monkeypatch: pytest.MonkeyPatch) -> None:
    s, e = oracle.wall()
    base = _profile(s, e)
    monkeypatch.setattr(course, "clamp_grade", lambda i: (i, False))
    monkeypatch.setattr(course, "g", lambda i: gap.C(i) / gap.C(0.0))
    got = _profile(s, e)
    moved = _moved(base, got)
    assert "hill_ratio" in moved and "clamped_fraction" in moved, (base, got)


def test_10_m_grid_goes_red(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _c1()
    monkeypatch.setattr(course, "COURSE_GRID_M", 10)
    got = _c1()
    assert len(got.grid.distance_m) < len(base.grid.distance_m)
    assert "hill_ratio" in _moved(base, got), (base, got)


def _climb_without_hysteresis(alt):
    up = sum(max(0.0, b - a) for a, b in itertools.pairwise(alt))
    down = sum(max(0.0, a - b) for a, b in itertools.pairwise(alt))
    return up, down


def test_climb_without_hysteresis_goes_red(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _c1()
    monkeypatch.setattr(course, "hysteresis_climb", _climb_without_hysteresis)
    got = _c1()
    moved = _moved(base, got)
    assert "climb_m" in moved and "descent_m" in moved, (base, got)


def test_radius_in_km_goes_red(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _c1()
    monkeypatch.setattr(course, "EARTH_RADIUS_M", 6371.0088)
    got = _c1()
    assert "length_m" in _moved(base, got), (base, got)
