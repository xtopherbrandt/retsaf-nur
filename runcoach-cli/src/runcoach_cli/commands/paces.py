"""``runcoach paces`` -- today's training paces from the current anchors (F044).

Reads ``GET /paces`` and prints, first, the race the paces rest on::

    rests on: Half 2026-11-29, 1:31:36

the most recent source race behind the served anchors, named by the nearest standard distance within
3 % (1500 m, Mile, 3K, 5K, 10K, 15K, 10 mile, Half, Marathon), else its distance in km, with its
local date and its time truncated to the second. Then one row per served type, in the served order:
the type name first (``tempo``, ``hill_repeats``, ...), its range in ``m:ss.s`` (``5:07.3 and
slower`` on a row with no slow end, ``3:46.8 or faster`` on speed), the RPE when set, the label, the
band, an unavailable row's reason, and LAST Garmin Coach's latest target for the type: ``low-high``
in ``m:ss`` rounded to the second, the workout name and its local date (``4:05-4:18 Tempo Run
2026-11-12``), or ``-``. The Garmin column is display only (F036 rule); nothing here reads it.

Paces are seconds per km. An unreachable API is the CLI's usual "could not reach API" error, exit 1;
any other status or a body this cannot read exits 1 with the reason.
"""

from __future__ import annotations

import json
import math
from typing import Any

import httpx

from runcoach_cli import config
from runcoach_cli.api_client import ApiUnreachableError, get_paces
from runcoach_cli.commands.profile import _fail
from runcoach_cli.commands.sessions import _half_up_seconds, _printable, _write_utf8

# A non-200 body is printed cut to this many characters, as ``runcoach state`` cuts one.
ERROR_TEXT_CHARS = 200

# The standard race distances a source race is named by (F044 planning ruling), in metres.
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
# A race is named by a standard distance when within this fraction of it.
NAME_TOLERANCE = 0.03

LABELS = ("low", "medium", "high")
REASON_WORDS = {
    "no_threshold": "unavailable: no threshold pace",
    "no_race_line": "unavailable: no race line",
    "no_goal": "unavailable: no active goal",
    "anchors_disagree": (
        "unavailable: no VO2max range is left (the race line's widened 3 km pace or its mile pace is slower "
        "than tempo's fast end or its widened 5 km pace)"
    ),
}
NONE = "-"


def _number(value: Any, what: str) -> float:
    """``value`` as a finite float; a bool, a string, a null or a non-finite number is malformed."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} is not a number")
    return float(value)


def _string(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{what} is not a string")
    return _printable(value)


def _tenths(value: Any, what: str) -> str:
    """A pace as ``m:ss.s``, rounded half up to a tenth of a second."""
    pace = _number(value, what)
    if pace < 0 or pace >= 1e9:
        raise ValueError(f"{what} is out of range")
    minutes, tenths = divmod(math.floor(pace * 10 + 0.5), 600)
    return f"{minutes}:{tenths // 10:02d}.{tenths % 10}"


def _mss(value: Any, what: str) -> str:
    """A pace as ``m:ss``, rounded half up to the second."""
    pace = _number(value, what)
    if pace < 0 or pace >= 1e9:
        raise ValueError(f"{what} is out of range")
    minutes, secs = divmod(_half_up_seconds(pace), 60)
    return f"{minutes}:{secs:02d}"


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


def _anchors_line(anchors: Any) -> str:  # AC-8
    """``rests on: <race> <date>, <h:mm:ss>`` for the most recent source race behind the anchors."""
    if not isinstance(anchors, list):
        raise TypeError("anchors is not a list")
    races = []
    for anchor in anchors:
        race = anchor["source_race"]
        if race is None:
            continue
        date = _string(race["date"], "source_race.date")
        distance = _number(race["distance_m"], "source_race.distance_m")
        time_s = _number(race["time_s"], "source_race.time_s")
        if distance <= 0 or time_s < 0:
            raise ValueError("source_race is out of range")
        races.append((date, distance, time_s))
    if not races:
        return "rests on: no race"
    date, distance, time_s = max(races, key=lambda race: race[0])
    return f"rests on: {race_name(distance)} {date}, {_truncated_time(time_s)}"


def _range(row: dict) -> str:
    fast, slow, faster_than = row["fast_s_per_km"], row["slow_s_per_km"], row["faster_than_s_per_km"]
    if faster_than is not None:
        return f"{_tenths(faster_than, 'faster_than_s_per_km')} or faster"
    if fast is not None and slow is not None:
        return f"{_tenths(fast, 'fast_s_per_km')}-{_tenths(slow, 'slow_s_per_km')}"
    if fast is not None:
        return f"{_tenths(fast, 'fast_s_per_km')} and slower"
    if slow is not None:
        return f"{_tenths(slow, 'slow_s_per_km')} and faster"
    return NONE


def _garmin(garmin: Any) -> str:  # AC-9: display only, the last column
    if garmin is None:
        return NONE
    low = _mss(garmin["low_s_per_km"], "garmin.low_s_per_km")
    high = _mss(garmin["high_s_per_km"], "garmin.high_s_per_km")
    name = _string(garmin["workout_name"], "garmin.workout_name")
    date = _string(garmin["date"], "garmin.date")
    return f"{low}-{high} {name} {date}"


def _cells(row: Any) -> list[str]:
    """The columns of one type row: type, range, RPE, label, band, reason, Garmin (last)."""
    if not isinstance(row, dict):
        raise TypeError("a type row is not an object")
    status = row["status"]
    if status not in ("ok", "unavailable"):
        raise ValueError("status is not ok or unavailable")
    label = row["confidence"]
    if label is not None and label not in LABELS:
        raise ValueError("confidence is not low, medium or high")
    band = row["band_pct"]
    rpe = row["rpe"]
    reason = ""
    if status == "unavailable":
        code = row["reason"]
        reason = REASON_WORDS[code] if code in REASON_WORDS else "unavailable: " + _string(code, "reason")
    return [
        _string(row["type"], "type"),
        _range(row),
        NONE if rpe is None else f"RPE {_string(rpe, 'rpe')}",
        NONE if label is None else label,
        NONE if band is None else f"±{_number(band, 'band_pct'):g} %",
        reason,
        _garmin(row["garmin"]),
    ]


def render(body: dict) -> list[str]:
    """The lines for a ``PacesResponse`` body: the anchors line, then one aligned row per type with the
    Garmin column last. Raise ``KeyError``, ``TypeError`` or ``ValueError`` on a body it cannot read."""
    if not isinstance(body, dict):
        raise TypeError("the body is not an object")
    types = body["types"]
    if not isinstance(types, list):
        raise TypeError("types is not a list")
    rows = [_cells(row) for row in types]
    lines = [_anchors_line(body["anchors"])]
    if rows:
        # Every column but the last (Garmin) is padded, so that column stays last with no trailing space.
        widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]) - 1)]
        for row in rows:
            head = [cell.ljust(width) for cell, width in zip(row[:-1], widths, strict=True) if width]
            lines.append("  " + "  ".join(head + [row[-1]]))
    return lines


def paces() -> None:
    """Show today's training paces: the three zones' workouts and each workout type, from the current
    threshold pace and race line.

    The first line names the race the paces rest on (its distance, local date and time). Then one row
    per workout type: its pace range in min:sec per km, the effort (RPE) where set, the anchor's
    confidence label and the band applied to it, why a row is unavailable, and last Garmin Coach's
    latest target for that type with its workout name and date, or - without one. The Garmin target
    is shown for comparison only; nothing computed reads it.
    """
    cfg = config.load_config()
    try:
        resp: httpx.Response = get_paces(cfg.api_url)
    except ApiUnreachableError:
        raise _fail(
            f"could not reach API at {cfg.api_url}. Is it running? Start it with `runcoach-api`."
        ) from None
    if resp.status_code != 200:
        raise _fail(f"API returned {resp.status_code}: {_printable(resp.text[:ERROR_TEXT_CHARS])}")
    try:
        lines = render(resp.json())
    except (json.JSONDecodeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise _fail(f"the API's response could not be understood: {_printable(str(exc))}") from None
    for line in lines:
        _write_utf8(line)
