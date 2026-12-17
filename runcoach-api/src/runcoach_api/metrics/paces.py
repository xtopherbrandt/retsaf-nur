"""Today's training paces (F044): the three zones and one row per workout type, from the anchors.

**Pure, by design**, on the pattern of ``metrics/pace_target.py`` and ``metrics/riegel_b.py``: no
store, no configuration, no web layer and no pydantic; ``resolve`` takes the anchors as frozen
dataclasses and returns a frozen ``Paces`` the route maps onto its response models. Every pace is in
seconds per kilometre; a smaller number is faster.

**Zones** from threshold pace ``T`` (F044 Q1, zone 1 ceiling at 84 % of threshold speed): zone 1 is
slower than ``T / ZONE1_SPEED_FRACTION``, zone 2 runs from there to ``T``, zone 3 is faster than
``T``. Each zone is ``(zone, slow_s_per_km, fast_s_per_km)``, ``None`` on an open end.
The band rule and the zone 1 edge are research/00 REG-36; the VO2max and speed rows' race line
anchors, with the clamp, are REG-37.

**Bands** (F044 Q2): a band of ``p`` per cent is applied in speed, ``fast = pace / (1 + p)`` and
``slow = pace / (1 - p)``, ``p`` from ``BAND_PCT`` by the anchor's confidence label (REG-36).

**Rows**, in ``TYPES`` order:

- ``recovery``, ``easy``, ``long_run``: anchor ``threshold_pace``, ``relative`` 0.84, fast end
  ``T / 0.84``, no slow end, no band; ``recovery`` carries RPE "2-3" (spec/05 section 5.3).
- ``tempo``: anchor ``threshold_pace``, ``relative`` 1.00, ``band(T, T.confidence)``.
- ``vo2max_intervals`` (athlete ruling 1, 2026-12-16): anchor ``race_line``, the race line at 3 km
  widened fast and at 5 km widened slow by the race line's label, then clamped: ``fast =
  max(k3 / (1 + p), mile)``, ``slow = min(k5 / (1 - p), tempo's fast end)`` while threshold is
  served, else ``k5 / (1 - p)``; ``relative`` null. A clamp that inverts (the fast end's number above
  the slow end's) is ``unavailable`` ``anchors_disagree``. Critical speed is not a parameter: the row
  cannot move with it. REG-37 (the race line from 3 to 5 km, widened under REG-36, then clamped).
- ``speed``: anchor ``race_line``, ``faster_than`` the mile race line, RPE "9", no range, the race
  line's label, no band, ``relative`` null (REG-37: the mile race line or faster, no slow end).
- ``hill_repeats``: anchor ``rpe``, RPE "8-9", every pace field, ``relative``, the label and the
  band null. ASSUMED (sprint-034 build, not ruled; spec/05 section 5.3 says only "uphill hard"):
  the RPE string "8-9" — reversible: yes.
- ``race_pace``: the goal ``Anchor`` widened by its own label, anchor ``goal_race_pace``,
  ``relative`` 1.00; without one, ``unavailable`` with the caller's ``goal_reason`` (``no_goal``
  by default).

**Missing anchors** are never guessed: without threshold the zones are empty and the four
threshold rows are ``unavailable`` ``no_threshold``; without a race line ``vo2max_intervals`` and
``speed`` are ``unavailable`` ``no_race_line``. An anchor whose figure is not a finite positive
number, or whose label is not in ``BAND_PCT``, is treated as absent (``resolve`` screens it; it does
not raise), so a 0, negative, infinite or nan pace reads as the anchor missing.

**Garmin** (rulings of 2026-12-16): ``garmin`` maps a stored workout name to its target. Each type
gets, among the names ``GARMIN_TYPES`` maps to it, the entry with the latest ``date`` (a tie: the
earlier name in ``GARMIN_TYPES``). It is copied beside its row, unavailable rows included, and no
figure reads it (F036 rule: a Garmin figure is display only). Which step a target is taken from
(the fastest for ``FASTEST_STEP_TYPES``, else the first active one) is the caller's reading of the
store; this module only names the set.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from runcoach_api.metrics.finite import finite

ZONE1_SPEED_FRACTION = 0.84
"""Zone 1's ceiling as a fraction of threshold speed (F044 Q1, REG-36): its pace edge is ``T / 0.84``."""

BAND_PCT: MappingProxyType[str, int] = MappingProxyType({"high": 2, "medium": 3, "low": 5})
"""The band half-width in per cent of speed, by the anchor's confidence label (F044 Q2)."""

GARMIN_TYPES: MappingProxyType[str, str] = MappingProxyType(
    {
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
)
"""Stored Garmin Coach workout name -> the row it sits beside (athlete ruling, 2026-12-16).
``hill_repeats`` has none; the order breaks a tie between two names of one row on the same date."""

FASTEST_STEP_TYPES: frozenset[str] = frozenset({"speed", "vo2max_intervals"})
"""Rows whose Garmin target is the fastest active step (athlete ruling 2); others take the first."""

TYPES: tuple[str, ...] = (
    "recovery",
    "easy",
    "long_run",
    "tempo",
    "vo2max_intervals",
    "speed",
    "hill_repeats",
    "race_pace",
)

RECOVERY_RPE = "2-3"
SPEED_RPE = "9"
HILL_RPE = "8-9"

NO_THRESHOLD = "no_threshold"
NO_RACE_LINE = "no_race_line"
NO_GOAL = "no_goal"
ANCHORS_DISAGREE = "anchors_disagree"


@dataclass(frozen=True)
class Anchor:
    """A pace anchor: its name, its pace in s/km, its confidence label and the session it rests on."""

    name: str
    value_s_per_km: float
    confidence: str
    source_session_id: str | None


@dataclass(frozen=True)
class RaceLine:
    """The race line at the mile, 3 km and 5 km, in s/km, with the served ``riegel_exponent`` label."""

    mile_s_per_km: float
    k3_s_per_km: float
    k5_s_per_km: float
    confidence: str


@dataclass(frozen=True)
class Garmin:
    """A Garmin Coach target: ``low_s_per_km`` the fast end, its local date and workout name."""

    low_s_per_km: float
    high_s_per_km: float
    date: datetime.date
    workout_name: str


@dataclass(frozen=True)
class Row:
    """One workout type's row, the fields of the response's ``PaceTypeRow``."""

    type: str
    anchor_type: str | None
    relative: float | None
    fast_s_per_km: float | None
    slow_s_per_km: float | None
    faster_than_s_per_km: float | None
    rpe: str | None
    confidence: str | None
    band_pct: int | None
    status: str
    reason: str | None
    garmin: Garmin | None


@dataclass(frozen=True)
class Paces:
    """The zones as ``(zone, slow_s_per_km, fast_s_per_km)`` and the rows in ``TYPES`` order."""

    zones: tuple[tuple[int, float | None, float | None], ...]
    rows: tuple[Row, ...]


def band(pace_s_per_km: float, confidence: str) -> tuple[float, float]:
    """``(fast, slow)``: ``pace`` widened in speed by ``BAND_PCT[confidence]`` per cent (REG-36).

    Raises ``ValueError`` on a label outside ``BAND_PCT``."""
    if confidence not in BAND_PCT:
        raise ValueError(f"unknown confidence label: {confidence!r}")
    p = BAND_PCT[confidence] / 100
    return pace_s_per_km / (1 + p), pace_s_per_km / (1 - p)


def _positive(value: object) -> bool:
    number = finite(value)
    return number is not None and number > 0


def _usable_anchor(anchor: Anchor | None) -> Anchor | None:
    if anchor is None or not _positive(anchor.value_s_per_km) or anchor.confidence not in BAND_PCT:
        return None
    return anchor


def _usable_race_line(line: RaceLine | None) -> RaceLine | None:
    if line is None or line.confidence not in BAND_PCT:
        return None
    if not all(_positive(v) for v in (line.mile_s_per_km, line.k3_s_per_km, line.k5_s_per_km)):
        return None
    return line


def _garmin_by_type(garmin: Mapping[str, Garmin]) -> dict[str, Garmin]:
    chosen: dict[str, Garmin] = {}
    for name, row_type in GARMIN_TYPES.items():
        entry = garmin.get(name)
        if entry is None:
            continue
        current = chosen.get(row_type)
        if current is None or entry.date > current.date:
            chosen[row_type] = entry
    return chosen


def _row(
    row_type: str,
    anchor_type: str | None,
    garmin: Garmin | None,
    *,
    relative: float | None = None,
    fast: float | None = None,
    slow: float | None = None,
    faster_than: float | None = None,
    rpe: str | None = None,
    confidence: str | None = None,
    band_pct: int | None = None,
) -> Row:
    return Row(
        row_type,
        anchor_type,
        relative,
        fast,
        slow,
        faster_than,
        rpe,
        confidence,
        band_pct,
        "ok",
        None,
        garmin,
    )


def _unavailable(row_type: str, anchor_type: str | None, reason: str, garmin: Garmin | None) -> Row:
    return Row(row_type, anchor_type, None, None, None, None, None, None, None, "unavailable", reason, garmin)


def resolve(
    threshold: Anchor | None,
    race_line: RaceLine | None,
    goal: Anchor | None,
    garmin: Mapping[str, Garmin],
    goal_reason: Literal["no_goal", "no_race_line"] = "no_goal",
) -> Paces:
    """The zones and every type row from the anchors (module docstring)."""
    threshold = _usable_anchor(threshold)
    race_line = _usable_race_line(race_line)
    goal = _usable_anchor(goal)
    beside = _garmin_by_type(garmin)
    rows: list[Row] = []

    zones: tuple[tuple[int, float | None, float | None], ...] = ()
    tempo_fast: float | None = None
    if threshold is None:
        for row_type in ("recovery", "easy", "long_run", "tempo"):
            rows.append(_unavailable(row_type, "threshold_pace", NO_THRESHOLD, beside.get(row_type)))
    else:
        t = threshold.value_s_per_km
        edge = t / ZONE1_SPEED_FRACTION
        zones = ((1, None, edge), (2, edge, t), (3, t, None))
        for row_type in ("recovery", "easy", "long_run"):
            rows.append(
                _row(
                    row_type,
                    "threshold_pace",
                    beside.get(row_type),
                    relative=ZONE1_SPEED_FRACTION,
                    fast=edge,
                    rpe=RECOVERY_RPE if row_type == "recovery" else None,
                    confidence=threshold.confidence,
                )
            )
        tempo_fast, tempo_slow = band(t, threshold.confidence)
        rows.append(
            _row(
                "tempo",
                "threshold_pace",
                beside.get("tempo"),
                relative=1.0,
                fast=tempo_fast,
                slow=tempo_slow,
                confidence=threshold.confidence,
                band_pct=BAND_PCT[threshold.confidence],
            )
        )

    if race_line is None:
        rows.append(
            _unavailable("vo2max_intervals", "race_line", NO_RACE_LINE, beside.get("vo2max_intervals"))
        )
        rows.append(_unavailable("speed", "race_line", NO_RACE_LINE, beside.get("speed")))
    else:
        label = race_line.confidence
        # REG-37: VO2max reps from the 3 km and 5 km race line widened under REG-36, clamped by the
        # mile race line (fast end) and tempo's fast end (slow end); speed reps the mile or faster.
        fast = max(band(race_line.k3_s_per_km, label)[0], race_line.mile_s_per_km)
        slow = band(race_line.k5_s_per_km, label)[1]
        if tempo_fast is not None:
            slow = min(slow, tempo_fast)
        if fast > slow:
            rows.append(
                _unavailable(
                    "vo2max_intervals", "race_line", ANCHORS_DISAGREE, beside.get("vo2max_intervals")
                )
            )
        else:
            rows.append(
                _row(
                    "vo2max_intervals",
                    "race_line",
                    beside.get("vo2max_intervals"),
                    fast=fast,
                    slow=slow,
                    confidence=label,
                    band_pct=BAND_PCT[label],
                )
            )
        rows.append(
            _row(
                "speed",
                "race_line",
                beside.get("speed"),
                faster_than=race_line.mile_s_per_km,
                rpe=SPEED_RPE,
                confidence=label,
            )
        )

    rows.append(_row("hill_repeats", "rpe", beside.get("hill_repeats"), rpe=HILL_RPE))

    if goal is None:
        rows.append(_unavailable("race_pace", "goal_race_pace", goal_reason, beside.get("race_pace")))
    else:
        goal_fast, goal_slow = band(goal.value_s_per_km, goal.confidence)
        rows.append(
            _row(
                "race_pace",
                "goal_race_pace",
                beside.get("race_pace"),
                relative=1.0,
                fast=goal_fast,
                slow=goal_slow,
                confidence=goal.confidence,
                band_pct=BAND_PCT[goal.confidence],
            )
        )

    return Paces(zones, tuple(rows))
