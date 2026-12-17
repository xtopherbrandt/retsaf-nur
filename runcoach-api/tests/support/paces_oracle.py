"""Today's training paces, restated outside the code: F044's formulas and the athlete's rulings.

Derived from the spec independently, written before the implementation was read: every rule here
is typed in from F044's acceptance criteria, its Decision Log (the 2026-12-15 and 2026-12-16
rulings) and research/00's REG-36 and REG-37, and nothing is imported from ``runcoach_api``
(``.claude/rules/learnings/contract-tables-need-an-independent-oracle.md``), so an expected value
cannot share code with ``metrics/paces.py``, the module it checks.

- **Band** (AC-2, ruling Q2): a range of p % is applied in speed, the fast end ``pace / (1 + p)``
  and the slow end ``pace / (1 - p)``; p is 2 % at ``high``, 3 % at ``medium``, 5 % at ``low``,
  the anchor's own label.
- **Zones** (AC-1, ruling Q1): the zone 1 ceiling is 84 % of threshold speed,
  ``threshold / 0.84``; zone 1 is slower, zone 2 runs from there to threshold, zone 3 is faster.
- **Easy, long run and recovery** (AC-3): that ceiling and slower, never faster.
- **Tempo** (AC-2): the threshold pace widened by its label's band.
- **The race line** (AC-4, F029/F032's projection on the closest race): ``T (D / D_race)^b``
  over ``D``, in s/km; the label is the endurance exponent's served label.
- **VO2max** (AC-4, ruling 1): the race line at 3 km widened to the fast end and at 5 km to the
  slow end, by the race line's band, clamped between the mile race line (the fast end may not be
  faster) and tempo's fast end (the slow end may not be slower; only while threshold is served).
  A clamp whose ends cross reads ``unavailable`` ``anchors_disagree``.
- **Speed** (AC-5): the mile race line or faster, RPE 9, no slow end and no band.
- **Hill repeats** (AC-6): RPE only, every pace field null.
- **Race pace** (AC-7, ruling 3): the active goal's target time over its distance, else the
  projected finish pace, widened by the projection's label; no goal or a completed goal reads
  ``unavailable`` ``no_goal``.
- **Threshold** (F043 reference section 2 item 2, for seeding only): a race of pace ``p`` held for
  ``d`` seconds converts to the 60-minute pace ``p (3600 / d)^(1 - 1 / b)``.
"""

from __future__ import annotations

from dataclasses import dataclass

BAND = {"high": 0.02, "medium": 0.03, "low": 0.05}
BAND_PCT = {"high": 2, "medium": 3, "low": 5}
ZONE1_SPEED = 0.84
MILE_M = 1609.344
VO2_FAST_M = 3000.0
VO2_SLOW_M = 5000.0
THRESHOLD_TYPES = ("recovery", "easy", "long_run", "tempo")
RACE_LINE_TYPES = ("vo2max_intervals", "speed")
TYPES = ("recovery", "easy", "long_run", "tempo", "vo2max_intervals", "speed", "hill_repeats", "race_pace")


def band(pace_s_per_km: float, label: str) -> tuple[float, float]:
    """``(fast, slow)`` s/km: ``pace / (1 + p)`` and ``pace / (1 - p)``, p by ``label``."""
    p = BAND[label]
    return pace_s_per_km / (1.0 + p), pace_s_per_km / (1.0 - p)


def held(pace_s_per_km: float, duration_s: float, b: float) -> float:
    """F043's 60-minute conversion: ``p (3600 / d)^(1 - 1 / b)``."""
    return pace_s_per_km * (3600.0 / duration_s) ** (1.0 - 1.0 / b)


def riegel_pace(race_m: float, race_s: float, distance_m: float, b: float) -> float:
    """The race line at ``distance_m`` in s/km: ``race_s (distance_m / race_m)^b / distance_m``."""
    return race_s * (distance_m / race_m) ** b / distance_m * 1000.0


def zone1_ceiling(threshold_s_per_km: float) -> float:
    """84 % of threshold speed, as a pace: ``threshold / 0.84``."""
    return threshold_s_per_km / ZONE1_SPEED


@dataclass(frozen=True)
class Threshold:
    value: float
    label: str


@dataclass(frozen=True)
class RaceLine:
    """One race (distance m, time s) and the exponent b with its served label."""

    race_m: float
    race_s: float
    b: float
    label: str

    def at(self, distance_m: float) -> float:
        return riegel_pace(self.race_m, self.race_s, distance_m, self.b)


def zones(threshold: Threshold | None) -> list[dict]:
    """The three zones as ``(zone, slow, fast)`` dicts; empty without a threshold."""
    if threshold is None:
        return []
    edge = zone1_ceiling(threshold.value)
    return [
        {"zone": 1, "slow_s_per_km": None, "fast_s_per_km": edge},
        {"zone": 2, "slow_s_per_km": edge, "fast_s_per_km": threshold.value},
        {"zone": 3, "slow_s_per_km": threshold.value, "fast_s_per_km": None},
    ]


def tempo(threshold: Threshold) -> tuple[float, float]:
    return band(threshold.value, threshold.label)


def vo2max(line: RaceLine, threshold: Threshold | None) -> tuple[float, float] | None:
    """``(fast, slow)`` after the clamp, or ``None`` when the clamp's ends cross."""
    fast = line.at(VO2_FAST_M) / (1.0 + BAND[line.label])
    slow = line.at(VO2_SLOW_M) / (1.0 - BAND[line.label])
    fast = max(fast, line.at(MILE_M))
    if threshold is not None:
        slow = min(slow, tempo(threshold)[0])
    if fast > slow:
        return None
    return fast, slow


def race_pace(goal_pace_s_per_km: float, label: str) -> tuple[float, float]:
    """The goal's pace (target time / distance, else the projection) widened by ``label``."""
    return band(goal_pace_s_per_km, label)
