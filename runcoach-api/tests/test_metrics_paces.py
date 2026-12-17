"""``metrics/paces.py`` on its own (F044): the pure resolver of zones and type rows.

The served figures are proved end to end through ``GET /paces`` by the F044 test step
(``test_paces*.py``); this file pins what that route cannot stage on a seeded store: the inverted
clamp, the Garmin tie, and the adversarial inputs (0, negative, inf, nan, an unknown label). The
expected numbers are written from F044's formulas, not read back from the module: a band of p %
in speed is ``pace / (1 + p)`` fast and ``pace / (1 - p)`` slow, zone 1's edge is ``T / 0.84``.
"""

from __future__ import annotations

import math
from datetime import date

import pytest
from runcoach_api.metrics import paces
from runcoach_api.metrics.paces import Anchor, Garmin, RaceLine

T = 258.17
MILE, K3, K5 = 226.80, 235.43, 242.76


def _threshold(value: float = T, confidence: str = "medium") -> Anchor:
    return Anchor("threshold_pace", value, confidence, "half-2026-11-29")


def _race_line(mile: float = MILE, k3: float = K3, k5: float = K5, label: str = "low") -> RaceLine:
    return RaceLine(mile, k3, k5, label)


def _rows(result: paces.Paces) -> dict[str, paces.Row]:
    return {row.type: row for row in result.rows}


def test_today_anchors_resolve_every_row() -> None:
    result = paces.resolve(_threshold(), _race_line(), None, {})
    rows = _rows(result)
    edge = T / 0.84

    # AC-1: three zones from threshold at 84 %.
    assert result.zones == ((1, None, pytest.approx(edge)), (2, pytest.approx(edge), T), (3, T, None))
    assert round(edge, 1) == 307.3

    assert [row.type for row in result.rows] == [
        "recovery",
        "easy",
        "long_run",
        "tempo",
        "vo2max_intervals",
        "speed",
        "hill_repeats",
        "race_pace",
    ]

    # AC-3: zone 1 rows, no fast end faster than the edge, recovery RPE 2-3.
    for name in ("recovery", "easy", "long_run"):
        row = rows[name]
        assert (row.status, row.anchor_type, row.relative) == ("ok", "threshold_pace", 0.84)
        assert row.fast_s_per_km == pytest.approx(edge) and row.slow_s_per_km is None
        assert row.confidence == "medium" and row.band_pct is None
    assert rows["recovery"].rpe == "2-3" and rows["easy"].rpe is None

    # AC-2 at medium: 250.7-266.2.
    tempo = rows["tempo"]
    assert (tempo.anchor_type, tempo.relative, tempo.band_pct, tempo.confidence) == (
        "threshold_pace",
        1.0,
        3,
        "medium",
    )
    assert tempo.fast_s_per_km == pytest.approx(T / 1.03) and tempo.slow_s_per_km == pytest.approx(T / 0.97)
    assert (round(tempo.fast_s_per_km, 1), round(tempo.slow_s_per_km, 1)) == (250.7, 266.2)

    # AC-4: race line 3-5 km at 5 %, clamped to mile (fast) and tempo's fast end (slow).
    vo2 = rows["vo2max_intervals"]
    assert (vo2.status, vo2.anchor_type, vo2.relative, vo2.band_pct, vo2.confidence) == (
        "ok",
        "race_line",
        None,
        5,
        "low",
    )
    assert vo2.fast_s_per_km == MILE and vo2.slow_s_per_km == pytest.approx(T / 1.03)
    assert (round(vo2.fast_s_per_km, 1), round(vo2.slow_s_per_km, 2)) == (226.8, 250.65)

    # AC-5: speed is the mile line or faster, RPE 9.
    speed = rows["speed"]
    assert (speed.faster_than_s_per_km, speed.rpe, speed.fast_s_per_km, speed.slow_s_per_km) == (
        MILE,
        "9",
        None,
        None,
    )
    assert (speed.anchor_type, speed.confidence, speed.band_pct, speed.relative) == (
        "race_line",
        "low",
        None,
        None,
    )

    # AC-6: hills carry RPE only.
    hill = rows["hill_repeats"]
    assert (hill.anchor_type, hill.rpe, hill.status) == ("rpe", "8-9", "ok")
    assert (
        hill.fast_s_per_km,
        hill.slow_s_per_km,
        hill.faster_than_s_per_km,
        hill.relative,
        hill.confidence,
        hill.band_pct,
    ) == (None,) * 6

    # AC-7: no goal.
    assert (rows["race_pace"].status, rows["race_pace"].reason) == ("unavailable", "no_goal")


def test_bands_by_label_and_order_holds() -> None:
    # AC-2 and AC-13: 2/3/5 %, and speed <= VO2max fast <= VO2max slow <= tempo fast <= tempo slow <= easy.
    assert dict(paces.BAND_PCT) == {"high": 2, "medium": 3, "low": 5}
    for label, pct in (("high", 2), ("medium", 3), ("low", 5)):
        rows = _rows(paces.resolve(_threshold(confidence=label), _race_line(), None, {}))
        assert rows["tempo"].band_pct == pct
        assert rows["tempo"].fast_s_per_km == pytest.approx(T / (1 + pct / 100))
        assert (
            rows["speed"].faster_than_s_per_km
            <= rows["vo2max_intervals"].fast_s_per_km
            <= rows["vo2max_intervals"].slow_s_per_km
            <= rows["tempo"].fast_s_per_km
            <= rows["tempo"].slow_s_per_km
            <= rows["easy"].fast_s_per_km
        )


def test_goal_race_pace_widened_by_its_label() -> None:
    goal = Anchor("goal_race_pace", 240.0, "high", None)
    row = _rows(paces.resolve(_threshold(), _race_line(), goal, {}))["race_pace"]
    assert (row.status, row.anchor_type, row.relative, row.band_pct, row.confidence) == (
        "ok",
        "goal_race_pace",
        1.0,
        2,
        "high",
    )
    assert row.fast_s_per_km == pytest.approx(240 / 1.02) and row.slow_s_per_km == pytest.approx(240 / 0.98)
    missing = _rows(paces.resolve(_threshold(), None, None, {}, goal_reason="no_race_line"))["race_pace"]
    assert (missing.status, missing.reason) == ("unavailable", "no_race_line")


def test_missing_anchors_make_rows_unavailable() -> None:
    # AC-10: no threshold; VO2max slow end unclamped.
    result = paces.resolve(None, _race_line(), None, {})
    rows = _rows(result)
    assert result.zones == ()
    for name in ("recovery", "easy", "long_run", "tempo"):
        assert (rows[name].status, rows[name].reason, rows[name].fast_s_per_km, rows[name].slow_s_per_km) == (
            "unavailable",
            "no_threshold",
            None,
            None,
        )
    assert rows["vo2max_intervals"].status == "ok"
    assert rows["vo2max_intervals"].slow_s_per_km == pytest.approx(K5 / 0.95)
    assert rows["speed"].faster_than_s_per_km == MILE

    # No race line: VO2max and speed unavailable, threshold rows served.
    rows = _rows(paces.resolve(_threshold(), None, None, {}))
    for name in ("vo2max_intervals", "speed"):
        assert (rows[name].status, rows[name].reason, rows[name].faster_than_s_per_km) == (
            "unavailable",
            "no_race_line",
            None,
        )
    assert rows["tempo"].status == "ok"

    # Mile line slower than tempo's fast end: the clamp inverts.
    vo2 = _rows(paces.resolve(_threshold(), _race_line(mile=252.0), None, {}))["vo2max_intervals"]
    assert (vo2.status, vo2.reason, vo2.fast_s_per_km, vo2.slow_s_per_km) == (
        "unavailable",
        "anchors_disagree",
        None,
        None,
    )


def test_race_line_3k_end_slower_than_tempo_alone_is_anchors_disagree() -> None:
    # The mile (230) is faster than tempo's fast end (240 / 1.02 = 235.29), yet the race line's
    # widened 3 km pace (250 / 1.03 = 242.72) is slower: no VO2max range is left.
    threshold = Anchor("threshold_pace", 240.0, "high", None)
    line = RaceLine(230.0, 250.0, 258.0, "medium")
    rows = _rows(paces.resolve(threshold, line, None, {}))
    tempo_fast = rows["tempo"].fast_s_per_km
    assert tempo_fast == pytest.approx(240.0 / 1.02)
    assert line.mile_s_per_km < tempo_fast < paces.band(line.k3_s_per_km, "medium")[0]
    vo2 = rows["vo2max_intervals"]
    assert (vo2.status, vo2.reason, vo2.fast_s_per_km, vo2.slow_s_per_km) == (
        "unavailable",
        "anchors_disagree",
        None,
        None,
    )


def test_garmin_latest_entry_beside_each_type_and_never_read() -> None:
    # AC-9: latest date per type, a tie goes to GARMIN_TYPES order, unavailable rows included.
    tempo_g = Garmin(245.0, 258.0, date(2026, 11, 12), "Tempo Run")
    speed_old = Garmin(189.0, 202.0, date(2026, 10, 16), "Speed Repeats")
    strides_new = Garmin(180.0, 190.0, date(2026, 10, 20), "Stride Repeats")
    goal_a = Garmin(240.0, 250.0, date(2026, 9, 1), "Goal Pace Run")
    goal_b = Garmin(230.0, 235.0, date(2026, 9, 1), "Race pace intervals")
    garmin = {g.workout_name: g for g in (tempo_g, speed_old, strides_new, goal_a, goal_b)}
    with_g = paces.resolve(None, _race_line(), None, garmin)
    rows = _rows(with_g)
    assert rows["tempo"].garmin == tempo_g and rows["tempo"].status == "unavailable"
    assert rows["speed"].garmin == strides_new
    assert rows["race_pace"].garmin == goal_a
    assert rows["hill_repeats"].garmin is None and rows["easy"].garmin is None

    without = paces.resolve(None, _race_line(), None, {})
    strip = lambda result: [{**row.__dict__, "garmin": None} for row in result.rows]
    assert strip(with_g) == strip(without) and with_g.zones == without.zones

    assert dict(paces.GARMIN_TYPES) == {
        "Tempo Run": "tempo",
        "Easy Run": "easy",
        "Long Easy Run": "long_run",
        "Recovery": "recovery",
        "Speed Repeats": "speed",
        "Stride Repeats": "speed",
        "VO2 Max": "vo2max_intervals",
        "Goal Pace Run": "race_pace",
        "Race pace intervals": "race_pace",
    }
    assert paces.FASTEST_STEP_TYPES == frozenset({"speed", "vo2max_intervals"})


@pytest.mark.parametrize("bad", [0.0, -258.17, math.inf, -math.inf, math.nan])
def test_degenerate_anchor_values_are_missing(bad: float) -> None:
    # Adversarial table: a non-finite or non-positive figure is treated as the anchor absent.
    rows = _rows(paces.resolve(_threshold(bad), _race_line(), None, {}))
    assert rows["tempo"].reason == "no_threshold"
    for field in ("mile", "k3", "k5"):
        rows = _rows(paces.resolve(_threshold(), _race_line(**{field: bad}), None, {}))
        assert rows["speed"].reason == "no_race_line" and rows["vo2max_intervals"].reason == "no_race_line"
    rows = _rows(paces.resolve(_threshold(), _race_line(), Anchor("goal_race_pace", bad, "low", None), {}))
    assert rows["race_pace"].reason == "no_goal"


def test_unknown_label_is_missing_and_band_refuses_it() -> None:
    rows = _rows(paces.resolve(_threshold(confidence="very_high"), _race_line(label="?"), None, {}))
    assert rows["tempo"].reason == "no_threshold" and rows["speed"].reason == "no_race_line"
    with pytest.raises(ValueError):
        paces.band(T, "very_high")
    assert paces.band(T, "low") == (pytest.approx(T / 1.05), pytest.approx(T / 0.95))
