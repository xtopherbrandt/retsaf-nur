"""``runcoach resting-hr [--since DATE] [--until DATE]`` -- print the stored daily resting heart
rate rows.

A row is one local day of one watch (``GET /resting-hr``): the day's own resting heart rate and
Garmin's 7-day average, both as the watch wrote them, and whether the reading is the one that
closes the day (``settled``) or an earlier one (``not_final``). The command prints them; it
computes nothing from them.

- **Row lines.** One per row, in the API's order (by day, then by watch serial):
  ``<day>  <watch>  day <day figure>  7-day <7-day average>``, then ``  not final`` on a not-final
  row only. The watch is padded to ``WATCH_WIDTH`` characters, or to the longest watch name printed
  when one is longer, and each figure is right-aligned in ``FIGURE_WIDTH`` characters, so the rows
  of two watches line up. A 7-day average the row does not have is ``-``.
- **The default listing.** With no option the command reads every row and, when they fall on more
  than ``NEWEST_DAYS`` distinct days, prints ``Showing the newest 30 of N days`` and then only the
  rows of the newest ``NEWEST_DAYS`` days that have a row. Days are counted, not rows. With
  ``--since`` or ``--until`` it prints every row the API returns and no such line.
- **The footer.** ``Rows: N (S settled, F not final)`` counts every row of the call, printed or
  not. When a row is not final a second line, ``Not final: ``, names the not-final days, each once
  and newest first, the ``NAMED_NOT_FINAL_DAYS`` newest of them, then ``and K more``: a day a
  sync can still settle comes before an old day no file will close.
- **No rows.** One line saying where the rows come from.

``--since`` and ``--until`` go to the API as typed; the API owns their validation. A refused value
(422) prints the API's reason and exits 1, as any other unexpected status does. A 404 means the API
is older than the route: the command says to update it, and exits 1.

Output goes through ``sessions._write_utf8``, as the other listing commands' does.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any, NamedTuple

import typer

from runcoach_cli import config
from runcoach_cli.api_client import list_resting_hr
from runcoach_cli.commands.profile import _detail, _fail, _send
from runcoach_cli.commands.sessions import _write_utf8

#: With no option, the rows of this many of the newest days are printed.
NEWEST_DAYS = 30
#: The ``Not final:`` line names at most this many days, the newest.
NAMED_NOT_FINAL_DAYS = 10
#: The watch column's least width; a longer watch name widens it.
WATCH_WIDTH = 11
#: The width each figure is right-aligned in.
FIGURE_WIDTH = 3

SETTLED = "settled"
NOT_FINAL = "not_final"
NULL = "-"

NO_ROWS = (
    "No daily resting HR rows: they come from `runcoach import` of the Garmin export and from `runcoach sync`."
)
NO_ROUTE = "the API does not serve daily resting HR: update it and restart the API"


class _Row(NamedTuple):
    """What the command prints of one served row."""

    day: str
    watch: str
    not_final: bool
    day_bpm: int
    week_avg_bpm: int | None


def _whole(value: Any, what: str) -> int:
    """``value`` when it is a whole number (``true`` and ``false`` are not), else ``TypeError``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} is not a whole number")
    return value


def _read_row(row: Any) -> _Row:
    """One served row, or raise ``KeyError``/``TypeError``/``ValueError`` on a malformed one."""
    if not isinstance(row, dict):
        raise TypeError("a row is not a JSON object")
    day = row["day"]
    # The listing is cut and the not-final days are ordered by comparing days as text, which is
    # their order in time only when each is a date written as YYYY-MM-DD.
    if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
        raise ValueError("day is not a YYYY-MM-DD date")
    watch = row["watch"]
    if not isinstance(watch, str):
        raise TypeError("watch is not a string")
    state = row["state"]
    if state not in (SETTLED, NOT_FINAL):
        raise ValueError(f"state is neither {SETTLED} nor {NOT_FINAL}")
    week_avg = row["garmin_7day_avg_bpm"]
    return _Row(
        day=day,
        watch=watch,
        not_final=state == NOT_FINAL,
        day_bpm=_whole(row["garmin_day_bpm"], "garmin_day_bpm"),
        week_avg_bpm=None if week_avg is None else _whole(week_avg, "garmin_7day_avg_bpm"),
    )


def _row_line(row: _Row, watch_width: int) -> str:
    week_avg = NULL if row.week_avg_bpm is None else str(row.week_avg_bpm)
    line = (
        f"{row.day}  {row.watch:<{watch_width}}  "
        f"day {row.day_bpm:>{FIGURE_WIDTH}}  7-day {week_avg:>{FIGURE_WIDTH}}"
    )
    return f"{line}  not final" if row.not_final else line


def _footer_lines(rows: list[_Row]) -> list[str]:
    """The count of every row of the call, then the not-final days when there is one."""
    not_final = [row for row in rows if row.not_final]
    lines = [f"Rows: {len(rows)} ({len(rows) - len(not_final)} settled, {len(not_final)} not final)"]
    if not_final:
        # Newest first, so the days a sync can still settle are named before the old ones.
        days = sorted({row.day for row in not_final}, reverse=True)
        named = ", ".join(days[:NAMED_NOT_FINAL_DAYS])
        more = len(days) - NAMED_NOT_FINAL_DAYS
        lines.append(f"Not final: {named}" + (f" and {more} more" if more > 0 else ""))
    return lines


def _listing(rows: list[_Row], newest_only: bool) -> list[str]:
    """The lines for ``rows``: every row line, or with ``newest_only`` those of the newest
    ``NEWEST_DAYS`` days under a ``Showing`` line when the rows fall on more days than that."""
    lines: list[str] = []
    shown = rows
    days = sorted({row.day for row in rows})
    if newest_only and len(days) > NEWEST_DAYS:
        newest = set(days[-NEWEST_DAYS:])
        shown = [row for row in rows if row.day in newest]
        lines.append(f"Showing the newest {NEWEST_DAYS} of {len(days)} days")
    watch_width = max([WATCH_WIDTH, *(len(row.watch) for row in shown)])
    lines.extend(_row_line(row, watch_width) for row in shown)
    lines.extend(_footer_lines(rows))
    return lines


def resting_hr(
    since: str | None = typer.Option(
        None, "--since", metavar="DATE", help="YYYY-MM-DD: only the rows of that day and later."
    ),
    until: str | None = typer.Option(
        None, "--until", metavar="DATE", help="YYYY-MM-DD: only the rows of that day and earlier."
    ),
) -> None:
    """Print the stored daily resting heart rate rows from GET /resting-hr: the newest 30 days,
    or every row of the range given."""
    cfg = config.load_config()
    resp = _send(
        cfg.api_url,
        lambda: list_resting_hr(cfg.api_url, since, until),
        expected=(200, 404),
        describe=_detail,
    )
    if resp.status_code == 404:
        raise _fail(NO_ROUTE)
    try:
        body = resp.json()
        if not isinstance(body, dict):
            raise TypeError("the response is not a JSON object")
        served = body["rows"]
        if not isinstance(served, list):
            raise TypeError("the rows are not a JSON list")
        rows = [_read_row(row) for row in served]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise _fail(f"the API's response could not be understood: missing or malformed {exc}") from None
    if not rows:
        _write_utf8(NO_ROWS)
        return
    _write_utf8("\n".join(_listing(rows, newest_only=since is None and until is None)))
