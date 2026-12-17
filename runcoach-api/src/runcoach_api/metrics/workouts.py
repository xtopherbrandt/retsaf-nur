"""The two workout shapes a runcoach workout is sent as (F045): ``tempo`` and ``vo2max``.

**Pure**, on the pattern of ``metrics/paces.py``: no store, no configuration, no web layer.
``resolve_shape`` takes the knobs and today's ``Paces`` and returns a frozen ``Shape``.

**Shapes and knob ranges** (spec/05 section 5.3; ruling Q8 for the rep count):

- ``tempo``: warm-up 900 s, work ``work_s`` on row ``tempo`` (tempo 20-40 min: 1200-2400 s
  inclusive, default 1200), cool-down 900 s.
- ``vo2max``: warm-up 600 s, a repeat of ``reps`` (3-8 inclusive, ruling Q8; default 5) holding
  work ``rep_s`` on row ``vo2max_intervals`` (reps 2-5 min: 120-300 s inclusive, default 180) and
  recovery ``recovery_s`` (50-100 % of ``rep_s`` inclusive, default ``round(rep_s * 2 / 3)``),
  cool-down 600 s.

Only work steps carry a pace target, copied unrounded from the row. A row ``unavailable`` makes
the shape ``unavailable`` with that row's reason, and no step carries a target (never a guessed pace).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from runcoach_api.metrics.paces import Paces, Row

SHAPE_ROWS: dict[str, str] = {"tempo": "tempo", "vo2max": "vo2max_intervals"}

TEMPO_WARMUP_S = 900
TEMPO_COOLDOWN_S = 900
TEMPO_WORK_RANGE = (1200, 2400)
TEMPO_WORK_DEFAULT = 1200

VO2_WARMUP_S = 600
VO2_COOLDOWN_S = 600
VO2_REPS_RANGE = (3, 8)
VO2_REPS_DEFAULT = 5
VO2_REP_RANGE = (120, 300)
VO2_REP_DEFAULT = 180


class KnobError(ValueError):
    """A knob that does not belong to the shape, or is out of its range; the message names it."""


@dataclass(frozen=True)
class Knobs:
    work_s: int | None = None
    reps: int | None = None
    rep_s: int | None = None
    recovery_s: int | None = None


@dataclass(frozen=True)
class Step:
    role: str
    seconds: float | None
    repeat: int
    children: tuple[Step, ...]
    row: str | None
    fast_s_per_km: float | None
    slow_s_per_km: float | None


@dataclass(frozen=True)
class Shape:
    name: str
    status: str
    reason: str | None
    knobs: Knobs
    steps: tuple[Step, ...]


def _mmss(seconds: int) -> str:
    minutes, secs = divmod(seconds, 60)
    return f"{minutes}:{secs:02d}"


def _in_range(value: int, low: int, high: int, message: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise KnobError(message)
    return value


def check_knobs(name: str, knobs: Knobs) -> Knobs:
    """Fill defaults; raise ``KnobError`` for a foreign or out-of-range knob, ``KeyError`` for a shape."""
    if name not in SHAPE_ROWS:
        raise KeyError(name)
    if name == "tempo":
        for field, flag in (("reps", "--reps"), ("rep_s", "--rep"), ("recovery_s", "--recovery")):
            if getattr(knobs, field) is not None:
                raise KnobError(f"{flag} does not apply to tempo")
        work = TEMPO_WORK_DEFAULT if knobs.work_s is None else knobs.work_s
        low, high = TEMPO_WORK_RANGE
        _in_range(work, low, high, f"--work must be {_mmss(low)} to {_mmss(high)}")
        return Knobs(work_s=work)
    if knobs.work_s is not None:
        raise KnobError("--work does not apply to vo2max")
    reps = VO2_REPS_DEFAULT if knobs.reps is None else knobs.reps
    _in_range(reps, *VO2_REPS_RANGE, f"--reps must be {VO2_REPS_RANGE[0]} to {VO2_REPS_RANGE[1]}")
    rep = VO2_REP_DEFAULT if knobs.rep_s is None else knobs.rep_s
    low, high = VO2_REP_RANGE
    _in_range(rep, low, high, f"--rep must be {_mmss(low)} to {_mmss(high)}")
    recovery = round(rep * 2 / 3) if knobs.recovery_s is None else knobs.recovery_s
    # 50-100 % of the rep, inclusive: 2 * recovery >= rep avoids a rounded half.
    if (
        isinstance(recovery, bool)
        or not isinstance(recovery, int)
        or not (2 * recovery >= rep and recovery <= rep)
    ):
        raise KnobError(f"--recovery must be 50 to 100 % of the rep ({_mmss((rep + 1) // 2)} to {_mmss(rep)})")
    return Knobs(reps=reps, rep_s=rep, recovery_s=recovery)


def _plain(role: str, seconds: float) -> Step:
    return Step(role, seconds, 1, (), None, None, None)


def _work(seconds: float, row: Row, targeted: bool) -> Step:
    fast = row.fast_s_per_km if targeted else None
    slow = row.slow_s_per_km if targeted else None
    return Step("work", seconds, 1, (), row.type, fast, slow)


def resolve_shape(name: str, knobs: Knobs, paces: Paces) -> Shape:
    """The shape's steps with today's targets from its pace row (see the module docstring)."""
    knobs = check_knobs(name, knobs)
    row_type = SHAPE_ROWS[name]
    row = next(r for r in paces.rows if r.type == row_type)
    available = row.status != "unavailable"
    status = "ok" if available else "unavailable"
    reason = None if available else row.reason
    if name == "tempo":
        assert knobs.work_s is not None
        steps = (
            _plain("warmup", TEMPO_WARMUP_S),
            _work(knobs.work_s, row, available),
            _plain("cooldown", TEMPO_COOLDOWN_S),
        )
    else:
        assert knobs.reps is not None and knobs.rep_s is not None and knobs.recovery_s is not None
        children = (_work(knobs.rep_s, row, available), _plain("recovery", knobs.recovery_s))
        steps = (
            _plain("warmup", VO2_WARMUP_S),
            Step("repeat", None, knobs.reps, children, None, None, None),
            _plain("cooldown", VO2_COOLDOWN_S),
        )
    return Shape(name, status, reason, knobs, steps)


# shortcut: two renderings of one line (this and the CLI's `runcoach paces`); revisit when a third
# reader needs it.
STANDARD_DISTANCES: tuple[tuple[float, str], ...] = (
    (1500.0, "1500 m"),
    (1609.344, "Mile"),
    (3000.0, "3K"),
    (5000.0, "5K"),
    (10000.0, "10K"),
    (15000.0, "15K"),
    (16093.44, "10 mile"),
    (21097.5, "Half"),
    (42195.0, "Marathon"),
)
NAME_TOLERANCE = 0.03


def race_name(distance_m: float) -> str:
    """The nearest standard distance within 3 %, else the distance in km to a tenth."""
    nearest, word = min(STANDARD_DISTANCES, key=lambda item: abs(distance_m - item[0]))
    if abs(distance_m - nearest) <= NAME_TOLERANCE * nearest:
        return word
    return f"{distance_m / 1000:.1f}".removesuffix(".0") + " km"


def _truncated_time(seconds: float) -> str:
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}"


def anchors_line(source: tuple[float, datetime.date, float] | None) -> str:
    """``rests on: <race> <date>, <h:mm:ss>`` for the most recent source race, or ``no race``."""
    if source is None:
        return "rests on: no race"
    distance_m, date, time_s = source
    return f"rests on: {race_name(distance_m)} {date.isoformat()}, {_truncated_time(time_s)}"
