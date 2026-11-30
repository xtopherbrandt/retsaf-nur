"""A course-profile oracle outside the code: the F042 reference's rules, restated, nothing else.

A port of the discuss-time ``f042_oracle.py`` (the F042 reference section 6's worked examples were
computed with it). It imports nothing from ``runcoach``: its own haversine (R = 6371008.8 m), its
own 5 m grid (``k * 5.0``, a product), its own linear interpolation (a zero-length source step takes
the earlier point), its own centred 3-sample mean, its own inclusive +-25 m grade window, its own
Minetti polynomial ``C`` and its own clamp at +-0.45, its own 1 m hysteresis. The import walk in
``test_course_profile.py`` pins that, so the expected values cannot share code with
``metrics/course.py``.

Profiles are laid out as the reference says: points along longitude 0 at ``lat = s / 111195.0797``
degrees, written with 9 decimals, so the oracle reads distance from coordinates, not only from the
distance series.
"""

from __future__ import annotations

import itertools
import math

R = 6371008.8
HALF_D = 21097.5
METRES_PER_DEGREE = 111195.0797


def C(i: float) -> float:
    """Minetti's energy cost of running at grade ``i``, J/(kg m)."""
    return 155.4 * i**5 - 30.4 * i**4 - 43.3 * i**3 + 46.3 * i**2 + 19.5 * i + 3.6


def g(i: float) -> float:
    return C(i) / 3.6


def clamp(i: float) -> tuple[float, bool]:
    return max(-0.45, min(0.45, i)), abs(i) > 0.45


def hav(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """Great-circle distance between two ``(lat, lon, ...)`` points, metres."""
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h))


def distances(points: list[tuple[float, float, float]]) -> list[float]:
    """Cumulative haversine distance along ``points``."""
    s = [0.0]
    for a, b in itertools.pairwise(points):
        s.append(s[-1] + hav(a, b))
    return s


def profile(s: list[float], e: list[float], grid: float = 5.0) -> dict[str, float]:
    """The reference section 2.2 steps 2-5 over a distance series ``s`` and elevations ``e``."""
    L = s[-1]
    n = math.floor(L / grid)
    xs = [k * grid for k in range(n + 1)]
    if L - xs[-1] > 1e-9:
        xs.append(L)
    ev = []
    j = 0
    for x in xs:
        while j + 1 < len(s) - 1 and s[j + 1] < x:
            j += 1
        f = 0.0 if s[j + 1] == s[j] else (x - s[j]) / (s[j + 1] - s[j])
        ev.append(e[j] + f * (e[j + 1] - e[j]))
    es = []
    for k in range(len(ev)):
        w = ev[max(0, k - 1) : k + 2]
        es.append(sum(w) / len(w))
    deq = 0.0
    cl_m = 0.0
    lo = 0
    for k in range(len(xs) - 1):
        m = (xs[k] + xs[k + 1]) / 2
        while xs[lo] < m - 25.0:
            lo += 1
        hi = lo
        while hi + 1 < len(xs) and xs[hi + 1] <= m + 25.0:
            hi += 1
        i = (es[hi] - es[lo]) / (xs[hi] - xs[lo])
        i, c = clamp(i)
        step = xs[k + 1] - xs[k]
        deq += step * g(i)
        cl_m += step if c else 0.0
    asc = des = 0.0
    ref = es[0]
    for a in es[1:]:
        if a - ref >= 1.0:
            asc += a - ref
            ref = a
        elif ref - a >= 1.0:
            des += ref - a
            ref = a
    interp = sum(b - a for a, b in itertools.pairwise(s) if b - a > 50.0) / L
    return {
        "r": deq / L,
        "L": L,
        "climb": asc,
        "descent": des,
        "net": ev[-1] - ev[0],
        "interp": interp,
        "clamped": cl_m / L,
    }


def hill(L: float, step: float = 5.0) -> tuple[list[float], list[float]]:
    """Course "one hill" at length ``L``: 4 % up from 8000 to 9000 m, 4 % down to 10000 m (scaled)."""
    s = []
    xx = 0.0
    while xx < L - 1e-9:
        s.append(xx)
        xx += step
    s.append(L)
    a = 8000 * L / HALF_D
    m = 9000 * L / HALF_D
    z = 10000 * L / HALF_D
    top = 0.04 * (m - a)
    e = [
        0.0 if (v <= a or v >= z) else (top * (v - a) / (m - a) if v <= m else top * (z - v) / (z - m))
        for v in s
    ]
    return s, e


def five_metre_series() -> list[float]:
    """C8's and C9's source distances: every 5 m along a half, then its end."""
    return [k * 5.0 for k in range(int(HALF_D // 5) + 1)] + [HALF_D]


def wall() -> tuple[list[float], list[float]]:
    """C8: flat, then +30 m over 50 m (60 %) from 10000 m, flat at +30 after."""
    s = five_metre_series()
    e = [0.0 if v <= 10000 else (30.0 if v >= 10050 else 30.0 * (v - 10000) / 50) for v in s]
    return s, e


def net_downhill() -> tuple[list[float], list[float]]:
    """C9: point to point, 200 m falling linearly to 0 over a half."""
    s = five_metre_series()
    return s, [200.0 * (1 - v / HALF_D) for v in s]


def points(s: list[float], e: list[float]) -> list[tuple[float, float, float]]:
    """A profile laid out along longitude 0 at ``lat = s / 111195.0797`` degrees, 9 decimals."""
    return [(round(v / METRES_PER_DEGREE, 9), 0.0, z) for v, z in zip(s, e)]


def from_points(pts: list[tuple[float, float, float]], grid: float = 5.0) -> dict[str, float]:
    """The oracle's profile of ``(lat, lon, ele)`` points: distance by its own haversine first."""
    return profile(distances(pts), [p[2] for p in pts], grid)
