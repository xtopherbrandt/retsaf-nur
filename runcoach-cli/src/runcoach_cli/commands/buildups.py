"""``runcoach buildups [--since DATE] [--until DATE]`` -- print each training build-up (F041,
reference section 8).

The command calls ``GET /metrics/buildups`` with ``--since`` as ``from`` and ``--until`` as ``to``,
as typed (the API owns their validation), and prints what the route serves; it computes nothing.

- **Once at the top:** ``RUNNING_ONLY_LINE``; then ``no episodes recorded`` when the store holds no
  episode, and ``no resting HR rows`` when it holds no resting heart rate row.
- **One block per build-up, oldest first**, a blank line before each:

  - ``Build-up <start> to peak <peak>: <weeks> weeks``; an ongoing build-up adds
    ``, ongoing through <today>`` after the peak. Weeks are printed with one decimal.
  - ``CTL <start> -> <peak>`` with one decimal, and ``(today <CTL>)`` for an ongoing build-up.
  - ``steepest week: +6.2`` (the largest 7-day CTL rise), or ``none (under 7 days)``.
  - ``runs without load: N``.
  - ``cost of work at 4:45-5:15/km: HR a -> b, EF c -> d (N weeks with a value, K at each end)``,
    HR to 0.1 and EF to 0.001, then ``first: weeks of <Monday>..<Monday>`` and ``last: weeks of
    <Monday>..<Monday>``, each end's first and last Monday as served; or ``unavailable, <reason> (N
    weeks with a value)``.
  - ``resting HR: a -> b`` to 0.1, each end ``too few days (N days)`` when unavailable, or
    ``resting HR: no rows`` when the store holds none.
  - An ongoing build-up's last windows end at its CTL peak, not today: its last weeks print as
    ``last, to the peak <peak>: weeks of ...`` and its resting HR line ends ``, last to the peak
    <peak>``.
  - ``races: none``, or ``races:`` then one line per race: date, name, distance in km, time,
    average HR and effort, ``-`` for a value the store does not hold.
  - ``cut at episode N`` when a rebuild moved the start; ``rebuild end not recorded`` when a
    rebuild with no back-to-normal day comes before the peak.
  - ``during:`` and ``ended by:`` name the episodes (id, first day, cause, body site), or
    ``none``; ``ended by`` with none prints ``no episode``, or ``ongoing`` for an ongoing build-up.

- **No build-up:** ``No build-ups in this range``, and the provisional line when the whole history
  lies in the load chart's first 42 days.

A 422 prints the API's reason and exits 1, as any other unexpected status does; a 404 means the API
is older than the route, and the command says to update it. Output goes through
``sessions._write_utf8``.
"""

from __future__ import annotations

import json
import math
from datetime import date
from typing import Any

import typer

from runcoach_cli import config
from runcoach_cli.api_client import get_buildups
from runcoach_cli.commands.profile import _detail, _fail, _send
from runcoach_cli.commands.sessions import _write_utf8

RUNNING_ONLY_LINE = "Load counts running only: rides, swims and other sports are not in these numbers"
NO_EPISODES_LINE = "no episodes recorded"
NO_RESTING_HR_LINE = "no resting HR rows"
NO_BUILDUPS_LINE = "No build-ups in this range"
PROVISIONAL_LINE = "The whole history lies in the load chart's first 42 days, which are provisional"
NO_ROUTE = "the API does not serve build-ups: update it and restart the API"
NULL = "-"

#: The cost-of-work reasons the route serves, in words; ``no_strap_weeks`` in ``runcoach response``'s
#: words for a week with no 1 s chest-strap run (the athlete's ruling of 2026-11-20).
COST_REASONS = {
    "not_saved": "not saved: run runcoach response fill",
    "no_strap_weeks": "none with a chest strap at 1 s",
    "too_few_weeks": "too few weeks",
}
RESTING_HR_REASONS = ("too_few_days", "no_rows")
EFFORTS = ("real", "below", "unknown")


def _number(value: Any, what: str) -> float:
    """``value`` when it is a finite number (``true`` and ``false`` are not), else ``TypeError``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise TypeError(f"{what} is not a finite number")
    return float(value)


def _optional_number(value: Any, what: str) -> float | None:
    return None if value is None else _number(value, what)


def _whole(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} is not a whole number")
    return value


def _day(value: Any, what: str) -> str:
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError(f"{what} is not a YYYY-MM-DD date")
    return value


def _object(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"{what} is not a JSON object")
    return value


def _list(value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{what} is not a JSON list")
    return value


def _words(code: str) -> str:
    return code.replace("_", " ")


def _episode(value: Any) -> str:
    episode = _object(value, "an episode")
    episode_id = _whole(episode["episode_id"], "episode_id")
    first_day = _day(episode["first_day"], "first_day")
    cause = episode["cause"]
    if not isinstance(cause, str):
        raise TypeError("cause is not a string")
    site = episode["body_site"]
    if site is not None and not isinstance(site, str):
        raise TypeError("body_site is not a string")
    parts = [first_day, _words(cause)] + ([] if site is None else [_words(site)])
    return f"episode {episode_id} ({', '.join(parts)})"


def _episodes(value: Any, what: str) -> list[str]:
    return [_episode(item) for item in _list(value, what)]


def _weeks_of(end: dict[str, Any], what: str) -> str:
    first = _day(end["first_monday"], f"{what}.first_monday")
    last = _day(end["last_monday"], f"{what}.last_monday")
    return f"weeks of {first}..{last}"


def _cost_lines(value: Any, at_peak: str | None) -> list[str]:
    """The cost-of-work line, then each end's Mondays when it has a value; ``at_peak`` is an ongoing
    build-up's peak, where its last weeks end."""
    cost = _object(value, "cost_of_work")
    n = _whole(cost["weeks_with_value"], "weeks_with_value")
    reason = cost["unavailable"]
    first, last = cost["first"], cost["last"]
    if reason is not None:
        if reason not in COST_REASONS:
            raise ValueError(f"cost_of_work.unavailable {reason!r} is not a known reason")
        plural = "week" if n == 1 else "weeks"
        return [f"unavailable, {COST_REASONS[reason]} ({n} {plural} with a value)"]
    first, last = _object(first, "cost_of_work.first"), _object(last, "cost_of_work.last")
    hr = (_number(first["hr_bpm"], "hr_bpm"), _number(last["hr_bpm"], "hr_bpm"))
    ef = (_number(first["ef"], "ef"), _number(last["ef"], "ef"))
    counted = _whole(first["weeks"], "weeks")
    last_label = "last" if at_peak is None else f"last, to the peak {at_peak}"
    return [
        (
            f"HR {hr[0]:.1f} -> {hr[1]:.1f}, EF {ef[0]:.3f} -> {ef[1]:.3f} "
            f"({n} weeks with a value, {counted} at each end)"
        ),
        f"  first: {_weeks_of(first, 'cost_of_work.first')}",
        f"  {last_label}: {_weeks_of(last, 'cost_of_work.last')}",
    ]


def _resting_end(value: Any, what: str) -> str | None:
    """One window's text, or ``None`` when the store holds no resting heart rate row; a window with
    no stored day says so instead of counting zero days."""
    end = _object(value, what)
    days = _whole(end["days"], f"{what}.days")
    reason = end["unavailable"]
    if reason is None:
        return f"{_number(end['bpm'], f'{what}.bpm'):.1f}"
    if reason not in RESTING_HR_REASONS:
        raise ValueError(f"{what}.unavailable {reason!r} is not a known reason")
    if reason == "no_rows":
        return None
    if days == 0:
        return "no resting HR stored for these days"
    return f"too few days ({days} {'day' if days == 1 else 'days'})"


def _resting_line(value: Any, at_peak: str | None) -> str:
    """``at_peak`` is an ongoing build-up's peak, where its last window ends."""
    resting = _object(value, "resting_hr")
    first = _resting_end(resting["first"], "resting_hr.first")
    last = _resting_end(resting["last"], "resting_hr.last")
    if first is None or last is None:
        return "no rows"
    return f"{first} -> {last}" + ("" if at_peak is None else f", last to the peak {at_peak}")


def _duration(seconds: float) -> str:
    whole = round(seconds)
    return f"{whole // 3600}:{whole % 3600 // 60:02d}:{whole % 60:02d}"


def _race_line(value: Any) -> str:
    race = _object(value, "a race")
    day = _day(race["date"], "a race's date")
    name = race["name"]
    if name is not None and not isinstance(name, str):
        raise TypeError("a race's name is not a string")
    distance = _optional_number(race["distance_m"], "distance_m")
    duration = _optional_number(race["duration_s"], "duration_s")
    avg_hr = _optional_number(race["avg_heart_rate"], "avg_heart_rate")
    effort = race["effort"]
    if effort not in EFFORTS:
        raise ValueError(f"effort {effort!r} is not a known effort")
    fields = [
        day,
        NULL if name is None else name,
        NULL if distance is None else f"{distance / 1000:.2f} km",
        NULL if duration is None else _duration(duration),
        NULL if avg_hr is None else f"avg HR {avg_hr:.0f}",
        f"effort {effort}",
    ]
    return "    " + "  ".join(fields)


def _block(value: Any) -> tuple[tuple[str, str], list[str]]:
    """One build-up's sort key (start, peak) and its lines, or raise on a malformed row."""
    row = _object(value, "a build-up")
    start = _day(row["start"], "start")
    peak = _day(row["peak"], "peak")
    ongoing = row["ongoing"]
    if not isinstance(ongoing, bool):
        raise TypeError("ongoing is not true or false")
    weeks = _number(row["weeks"], "weeks")
    ctl = f"CTL {_number(row['ctl_start'], 'ctl_start'):.1f} -> {_number(row['ctl_peak'], 'ctl_peak'):.1f}"
    header = f"Build-up {start} to peak {peak}"
    if ongoing:
        header += f", ongoing through {_day(row['through'], 'through')}"
        ctl += f" (today {_number(row['ctl_today'], 'ctl_today'):.1f})"
    steepest = _optional_number(row["steepest_week"], "steepest_week")
    at_peak = peak if ongoing else None
    cost, *cost_ends = _cost_lines(row["cost_of_work"], at_peak)
    lines = [
        f"{header}: {weeks:.1f} weeks",
        f"  {ctl}",
        "  steepest week: " + ("none (under 7 days)" if steepest is None else f"{steepest:+.1f}"),
        f"  runs without load: {_whole(row['runs_without_load'], 'runs_without_load')}",
        f"  cost of work at 4:45-5:15/km: {cost}",
        *(f"  {line}" for line in cost_ends),
        f"  resting HR: {_resting_line(row['resting_hr'], at_peak)}",
    ]
    races = [_race_line(race) for race in _list(row["races"], "races")]
    lines.extend(["  races:", *races] if races else ["  races: none"])
    cut_by = row["cut_by"]
    if cut_by is not None:
        lines.append(f"  cut at episode {_whole(cut_by, 'cut_by')}")
    rebuild = row["rebuild_end_not_recorded"]
    if not isinstance(rebuild, bool):
        raise TypeError("rebuild_end_not_recorded is not true or false")
    if rebuild:
        lines.append("  rebuild end not recorded")
    during = _episodes(row["during"], "during")
    lines.append("  during: " + (", ".join(during) if during else "none"))
    ended_by = _episodes(row["ended_by"], "ended_by")
    lines.append("  ended by: " + (", ".join(ended_by) if ended_by else ("ongoing" if ongoing else "no episode")))
    return (start, peak), lines


def _report(body: Any) -> list[str]:
    """Every line of the report, or raise ``KeyError``/``TypeError``/``ValueError`` on a malformed body."""
    body = _object(body, "the response")
    rows = _list(body["buildups"], "buildups")
    provisional = body["history_provisional"]
    if not isinstance(provisional, bool):
        raise TypeError("history_provisional is not true or false")
    episodes = _whole(body["episodes_recorded"], "episodes_recorded")
    resting_rows = _whole(body["resting_hr_rows"], "resting_hr_rows")
    blocks = sorted((_block(row) for row in rows), key=lambda block: block[0])
    lines = [RUNNING_ONLY_LINE]
    if episodes == 0:
        lines.append(NO_EPISODES_LINE)
    if resting_rows == 0:
        lines.append(NO_RESTING_HR_LINE)
    if not blocks:
        lines.append(NO_BUILDUPS_LINE)
        if provisional:
            lines.append(PROVISIONAL_LINE)
    for _, block in blocks:
        lines.extend(["", *block])
    return lines


def buildups(
    since: str | None = typer.Option(
        None,
        "--since",
        metavar="DATE",
        help="YYYY-MM-DD: build-ups whose peak is on or after it (API default: the earlier of 2019-01-01 "
        "and --until).",
    ),
    until: str | None = typer.Option(
        None, "--until", metavar="DATE", help="YYYY-MM-DD: build-ups whose start is on or before it (default today)."
    ),
) -> None:
    """Print each training build-up from GET /metrics/buildups, oldest first: how far its load rose,
    its cost of work, resting heart rate, races and how it ended."""
    cfg = config.load_config()
    resp = _send(
        cfg.api_url,
        lambda: get_buildups(cfg.api_url, since, until),
        expected=(200, 404),
        describe=_detail,
    )
    if resp.status_code == 404:
        raise _fail(NO_ROUTE)
    try:
        lines = _report(resp.json())
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise _fail(f"the API's response could not be understood: missing or malformed {exc}") from None
    _write_utf8("\n".join(lines))
