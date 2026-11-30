"""The grade, climb and smoothing helpers over plain distance/elevation lists.

``grade.window_grades``, ``descriptors.hysteresis_climb`` and
``profile.centred_mean`` are the list-level cores that ``segment_grades``,
``ascent_descent`` and the gate's altitude smoothing are built on, so a course
profile (which has no ``TimeBase``) can reuse the same rules.

The equality tests run every FIT fixture through the ingestion gates and the
time base, then grade and climb it twice: once through the time-base entry
point and once through the helper on the filtered lists. They compare with
``==``, not a tolerance: the helper must perform the same float operations in
the same order.

Because the time-base entry points now call the helpers, each equality test
also compares the helper against the entry point's loop as it stood before the
extraction, written out in this file.

The smoothing oracle below (``_gate_mean``) is the gate's pre-extraction loop
written out here, not imported, so the moved mean is compared against what the
gate did before it moved.
"""

from __future__ import annotations

import dataclasses
import random
from pathlib import Path

import pytest
from runcoach_api.ingestion import fit_parser, mapping, quality_gates
from runcoach_api.metrics import descriptors, grade, profile
from runcoach_api.metrics import segments as S

FIXTURES = Path(__file__).parent / "fixtures"
FIT_FIXTURES = sorted(p.name for p in FIXTURES.glob("*.fit"))


def _fixture_time_base(filename: str) -> S.TimeBase:
    session, records = mapping.to_canonical(fit_parser.decode((FIXTURES / filename).read_bytes()))
    quality_gates.apply(session, records)
    return S.build_time_base(S.screen(dataclasses.asdict(r) for r in records))


def _present(tb: S.TimeBase) -> tuple[list[float], list[float]]:
    pairs = [(tb.s[j], r.altitude) for j, r in enumerate(tb.records) if r.altitude is not None]
    return [p[0] for p in pairs], [p[1] for p in pairs]


def test_fixture_corpus_is_present():
    assert len(FIT_FIXTURES) >= 6, FIT_FIXTURES


@pytest.mark.parametrize("filename", FIT_FIXTURES)
def test_window_grades_match_segment_grades_on_every_fixture(filename):
    tb = _fixture_time_base(filename)
    expected = grade.segment_grades(tb)

    s, alt = _present(tb)
    counted = [seg for seg in tb.segments if seg.counted]
    mids = [(tb.s[seg.k] + tb.s[seg.k + 1]) / 2 for seg in counted]
    helper = iter(grade.window_grades(s, alt, mids))
    got = [next(helper) if seg.counted else None for seg in tb.segments]

    graded = sum(g is not None for g in expected)
    print(f"{filename}: segments={len(tb.segments)} graded={graded} present={len(s)}")
    assert got == expected
    # ``segment_grades`` now calls the helper, so also compare against its sweep as it was before.
    assert got == _segment_grades_before_extraction(tb)


def _segment_grades_before_extraction(tb: S.TimeBase, w: float = 25.0) -> list[float | None]:
    """``grade.segment_grades`` as it stood before the helper was pulled out, written out here."""
    s = tb.s
    present = [(s[j], rec.altitude) for j, rec in enumerate(tb.records) if rec.altitude is not None]
    n = len(present)
    first = end = 0
    grades: list[float | None] = []
    for seg in tb.segments:
        if not seg.counted:
            grades.append(None)
            continue
        m = (s[seg.k] + s[seg.k + 1]) / 2
        low, high = m - w, m + w
        while first < n and present[first][0] < low:
            first += 1
        while end < n and present[end][0] <= high:
            end += 1
        if end - first < 2:
            grades.append(None)
            continue
        ds = present[end - 1][0] - present[first][0]
        grades.append(None if ds <= 0.0 else (present[end - 1][1] - present[first][1]) / ds)
    return grades


def test_window_is_inclusive_at_both_ends():
    w = grade.GRADE_HALF_WIDTH_M
    # Both end points sit exactly at m - w and m + w: both are inside the window.
    assert grade.window_grades([0.0, w, 2 * w], [0.0, 1.0, 3.0], [w]) == [3.0 / (2 * w)]
    # Nudge the last point past m + w: the window ends at the middle point.
    beyond = 2 * w + 1e-9
    assert grade.window_grades([0.0, w, beyond], [0.0, 1.0, 3.0], [w]) == [1.0 / w]
    # Nudge the first point below m - w: the window starts at the middle point.
    assert grade.window_grades([-1e-9, w, 2 * w], [0.0, 1.0, 3.0], [w]) == [2.0 / w]
    # Clipped one-sided at the ends: a midpoint near the start uses what lies after it.
    assert grade.window_grades([0.0, 10.0, 20.0, 100.0], [0.0, 1.0, 2.0, 9.0], [5.0]) == [2.0 / 20.0]
    # Fewer than two points, or no distance spanned, is no grade.
    assert grade.window_grades([0.0, 100.0], [0.0, 5.0], [50.0]) == [None]
    assert grade.window_grades([10.0, 10.0], [0.0, 5.0], [10.0]) == [None]
    assert grade.window_grades([], [], [0.0]) == [None]


def test_window_grades_rejects_a_bad_half_width():
    with pytest.raises(ValueError):
        grade.window_grades([0.0, 1.0], [0.0, 1.0], [0.5], half_width_m=0.0)
    with pytest.raises(ValueError):
        grade.window_grades([0.0, 1.0], [0.0, 1.0], [0.5], half_width_m=float("nan"))


@pytest.mark.parametrize("filename", FIT_FIXTURES)
def test_hysteresis_climb_matches_ascent_descent_on_every_fixture(filename):
    tb = _fixture_time_base(filename)
    asc, desc = descriptors.ascent_descent(tb)
    _, alt = _present(tb)
    print(f"{filename}: ascent={asc.value} descent={desc.value} present={len(alt)}")
    if len(alt) < 2:
        assert asc == desc == S.Feature(None, "no_altitude")
        return
    assert descriptors.hysteresis_climb(alt) == (asc.value, desc.value)
    assert asc.unavailable is None and desc.unavailable is None
    # ``ascent_descent`` now calls the helper, so also compare against the loop as it was before.
    ascent = descent = 0.0
    ref = alt[0]
    for a in alt[1:]:
        if a - ref >= 1.0:
            ascent += a - ref
            ref = a
        elif ref - a >= 1.0:
            descent += ref - a
            ref = a
    assert descriptors.hysteresis_climb(alt) == (ascent, descent)


def test_hysteresis_climb_ignores_sub_threshold_moves():
    assert descriptors.HYSTERESIS_M == 1.0
    assert descriptors.hysteresis_climb([0.0, 0.9, 0.0, 0.9]) == (0.0, 0.0)
    assert descriptors.hysteresis_climb([0.0, 1.0, 0.5, 2.0, 0.5]) == (2.0, 1.5)
    assert descriptors.hysteresis_climb([5.0]) == (0.0, 0.0)


def test_smoothing_window_is_the_gates_value():
    assert profile.ALTITUDE_SMOOTHING_WINDOW == 3
    assert quality_gates._ALTITUDE_SMOOTHING_WINDOW is profile.ALTITUDE_SMOOTHING_WINDOW


def _gate_mean(values: list[float | None], window: int) -> list[float | None]:
    """The gate's centred mean before it moved: None stays None and is skipped as a neighbour."""
    half = window // 2
    n = len(values)
    out: list[float | None] = []
    for i, v in enumerate(values):
        if v is None:
            out.append(None)
            continue
        lo = max(0, i - half)
        hi = min(n, i + half + 1)
        window_values = [x for x in values[lo:hi] if x is not None]
        out.append(sum(window_values) / len(window_values))
    return out


def test_centred_mean_is_one_sided_at_the_ends():
    assert profile.centred_mean([1.0, 2.0, 4.0, 8.0], 3) == [1.5, 7.0 / 3.0, 14.0 / 3.0, 6.0]
    assert profile.centred_mean([1.0, 2.0, 4.0, 8.0, 16.0], 5) == [
        7.0 / 3.0,
        15.0 / 4.0,
        31.0 / 5.0,
        30.0 / 4.0,
        28.0 / 3.0,
    ]
    assert profile.centred_mean([3.0], 3) == [3.0]
    assert profile.centred_mean([], 3) == []
    # Absent values stay absent and do not feed their neighbours.
    assert profile.centred_mean([1.0, None, 4.0], 3) == [1.0, None, 4.0]


def test_centred_mean_matches_the_gate_loop_on_random_streams():
    rng = random.Random(20261129)
    for _ in range(300):
        n = rng.randint(0, 40)
        values = [None if rng.random() < 0.15 else round(rng.uniform(-10.0, 400.0), 1) for _ in range(n)]
        window = rng.choice([1, 3, 5, 7])
        assert profile.centred_mean(values, window) == _gate_mean(values, window)


def test_centred_mean_rejects_an_even_or_empty_window():
    for bad in (0, 2, -1):
        with pytest.raises(ValueError):
            profile.centred_mean([1.0, 2.0], bad)


def test_metrics_helpers_import_nothing_from_ingestion():
    for module in (grade, descriptors, profile):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "runcoach_api.ingestion" not in source, module.__name__
