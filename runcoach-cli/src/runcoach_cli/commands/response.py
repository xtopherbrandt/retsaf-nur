"""``runcoach response`` -- the steady-stretch response weeks, and ``runcoach response fill`` to save
the summary of every running session (F037, reference section 8).

``runcoach response [--since DATE] [--until DATE]`` calls ``GET /metrics/response`` with ``from``
and ``to`` as typed (the API owns their validation) and prints:

1. a table of weeks, oldest first: the week's Monday, its band minutes, the median heart rate in
   the 4:45-5:15/km band (0.1 bpm), the median efficiency (0.001) and its runs; a value the API
   serves as null prints ``-``;
2. ``Runs with decoupling:`` and one line per run with a ``decoupling_pct`` (local date, band
   minutes, the value with ``%``), or ``none``;
3. the counts line: ``Computed N, not 1 Hz N, not chest strap N, no segments N, not saved N,
   older rules N``;
4. when ``not saved`` or ``older rules`` is above zero, ``FILL_HINT``, which names
   ``runcoach response fill``.

A 422 prints the API's detail and exits 1, as any other unexpected status does; a 404 means the API
is older than the route, and the command says to update ``runcoach-api`` and exits 1. With a
subcommand the callback returns at once, so ``fill`` makes no listing request; ``--since`` or
``--until`` given before a subcommand is refused (exit 2), since no subcommand reads them.

``fill`` saves the steady-stretch response summary of every running session.

The summary is saved at upload; a session stored before the summary existed, or saved under older
rules, has no current row until it is recomputed. ``fill`` walks the running sessions as
``runcoach loads recompute`` does (``loads._running_ids``: ``GET /sessions`` in pages of 200, newest
first, rows whose ``sport`` is ``running``) and calls ``POST /sessions/{id}/response/recompute`` for
each, with ``api_client.RECOMPUTE_TIMEOUT``. It prints ``Progress: N of TOTAL`` each time the count
of sessions tried passes a multiple of ``PROGRESS_STEP`` (100), then a summary:

    Computed: <rows saved with status computed>
    Not 1 Hz: <rows saved with status not_1hz>
    Not chest strap: <rows saved with status not_chest_strap>
    No segments: <rows saved with status no_segments>
    Failed: <count>
      <session_id>: <why>          (one line per failed session)

A session fails when its recompute answers other than 200 (with the API's ``detail``) or with a body
that is not a row of a known status; the walk goes on past it, and the command exits 1 at the end
if any failed. An unreachable API (a timeout included) exits 1 at once.

A 404 has two readings. On the first call, a 404 whose detail is FastAPI's own ``Not Found`` means
the API has no such route (it predates the response summary): the command says to update
``runcoach-api`` and exits 1 at once. Any other 404 (the route's ``session <id> not found``, a
session deleted mid-walk) is one listed failure.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

import httpx
import typer

from runcoach_cli import config
from runcoach_cli.api_client import ApiUnreachableError, get_response_metrics, recompute_session_response
from runcoach_cli.commands.loads import _running_ids
from runcoach_cli.commands.profile import _detail, _fail, _send
from runcoach_cli.commands.sessions import _printable, _write_utf8

PROGRESS_STEP = 100
# Each saved status and its summary line, in print order (reference section 2).
STATUS_LINES: tuple[tuple[str, str], ...] = (
    ("computed", "Computed"),
    ("not_1hz", "Not 1 Hz"),
    ("not_chest_strap", "Not chest strap"),
    ("no_segments", "No segments"),
)
# FastAPI's body for a path no route matches.
NO_ROUTE_DETAIL = "Not Found"

response_app = typer.Typer(
    invoke_without_command=True,
    help="Show the steady-stretch response weeks, or fill the summaries.",
)

# The listing's layout: each column's header and width, values right-aligned under it.
WEEK_HEADER = f"{'Week of':<10}  {'Band min':>8}  {'HR at 4:45-5:15':>15}  {'EF':>5}  {'Runs':>4}"
NULL = "-"
FILL_HINT = "Some runs have no current summary: run `runcoach response fill` to save them."


class _Week(NamedTuple):
    week_start: str
    band_minutes: int
    hr: float | None
    ef: float | None
    runs: int


class _Run(NamedTuple):
    local_date: str
    band_minutes: int
    decoupling_pct: float


def _whole(value: Any, what: str) -> int:
    """``value`` when it is a whole number (``true`` and ``false`` are not), else ``TypeError``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} is not a whole number")
    return value


def _number(value: Any, what: str) -> float | None:
    """``value`` as a float when it is a number or null, else ``TypeError``."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{what} is not a number")
    return float(value)


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{what} is not a string")
    return value


def _read(body: Any) -> tuple[list[_Week], list[_Run], dict[str, int]]:
    """The weeks, the runs with a decoupling value and the counts of a served body, or raise
    ``KeyError``/``TypeError`` on a malformed one."""
    if not isinstance(body, dict):
        raise TypeError("the response is not a JSON object")
    weeks_in, runs_in, counts_in = body["weeks"], body["runs"], body["counts"]
    if not isinstance(weeks_in, list) or not isinstance(runs_in, list) or not isinstance(counts_in, dict):
        raise TypeError("weeks, runs or counts")
    weeks = [
        _Week(
            week_start=_text(week["week_start"], "week_start"),
            band_minutes=_whole(week["band_minutes"], "band_minutes"),
            hr=_number(week["hr_at_reference_bpm"], "hr_at_reference_bpm"),
            ef=_number(week["ef"], "ef"),
            runs=_whole(week["runs"], "runs"),
        )
        for week in weeks_in
    ]
    runs: list[_Run] = []
    for run in runs_in:
        pct = _number(run["decoupling_pct"], "decoupling_pct")
        if pct is not None:
            runs.append(
                _Run(
                    local_date=_text(run["local_date"], "local_date"),
                    band_minutes=_whole(run["band_minutes"], "band_minutes"),
                    decoupling_pct=pct,
                )
            )
    counts = {name: _whole(counts_in[name], name) for name in COUNT_NAMES}
    return weeks, runs, counts


# Each count's key and its words on the counts line, in print order.
COUNT_LINE: tuple[tuple[str, str], ...] = (
    ("computed", "Computed"),
    ("not_1hz", "not 1 Hz"),
    ("not_chest_strap", "not chest strap"),
    ("no_segments", "no segments"),
    ("not_saved", "not saved"),
    ("older_rules", "older rules"),
)
COUNT_NAMES = tuple(name for name, _ in COUNT_LINE)


def _week_line(week: _Week) -> str:
    hr = NULL if week.hr is None else f"{week.hr:.1f}"
    ef = NULL if week.ef is None else f"{week.ef:.3f}"
    return f"{week.week_start:<10}  {week.band_minutes:>8}  {hr:>15}  {ef:>5}  {week.runs:>4}"


def _run_line(run: _Run) -> str:
    return f"  {run.local_date}  {run.band_minutes:>3} band min  {run.decoupling_pct:>4.1f}%"


def _listing(weeks: list[_Week], runs: list[_Run], counts: dict[str, int]) -> list[str]:
    lines = [WEEK_HEADER, *(_week_line(week) for week in weeks), "", "Runs with decoupling:"]
    lines.extend([_run_line(run) for run in runs] or ["  none"])
    lines.append("")
    lines.append(", ".join(f"{words} {counts[name]}" for name, words in COUNT_LINE))
    if counts["not_saved"] > 0 or counts["older_rules"] > 0:
        lines.append(FILL_HINT)
    return lines


@response_app.callback()
def response(
    ctx: typer.Context,
    since: str | None = typer.Option(
        None, "--since", metavar="DATE", help="YYYY-MM-DD: from the week holding this local date."
    ),
    until: str | None = typer.Option(
        None, "--until", metavar="DATE", help="YYYY-MM-DD: through the week holding this local date."
    ),
) -> None:
    """Show the weekly heart rate and efficiency at 4:45-5:15/km, the runs with a decoupling value
    and the counts (GET /metrics/response). Default: the 26 weeks ending with this week."""
    if ctx.invoked_subcommand is not None:
        given = [name for name, value in (("--since", since), ("--until", until)) if value is not None]
        if given:
            raise typer.BadParameter(
                f"{given[0]} before {ctx.invoked_subcommand} is not read; it applies to `runcoach response` alone",
                param_hint=given[0],
            )
        return
    cfg = config.load_config()
    resp = _send(
        cfg.api_url,
        lambda: get_response_metrics(cfg.api_url, since, until),
        expected=(200, 404),
        describe=_detail,
    )
    if resp.status_code == 404:
        raise _fail(
            f"the API at {cfg.api_url} has no response route (GET /metrics/response answered 404): "
            "update `runcoach-api` and restart it."
        )
    try:
        weeks, runs, counts = _read(resp.json())
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError) as exc:
        raise _fail(f"the API's response could not be understood: missing or malformed {exc}") from None
    _write_utf8("\n".join(_listing(weeks, runs, counts)))


class _Failed(Exception):
    """One recompute whose answer could not be used: non-200, or not a row of a known status."""


class _NoRoute(Exception):
    """The API answered FastAPI's own 404: it has no response recompute route."""


def _recompute(api_url: str, session_id: str, first: bool) -> str:
    """Recompute one session's summary and return its saved ``status``, or raise ``_Failed``
    (``_NoRoute`` for a route-less 404 on the ``first`` call).

    An unreachable API is not caught here: it ends the command.
    """
    resp: httpx.Response = recompute_session_response(api_url, session_id)
    if resp.status_code != 200:
        detail = _detail(resp)
        if first and resp.status_code == 404 and detail == NO_ROUTE_DETAIL:
            raise _NoRoute
        raise _Failed(f"API returned {resp.status_code}: {detail}")
    try:
        body = resp.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise _Failed(f"the API's response could not be understood: {exc}") from None
    status = body.get("status") if isinstance(body, dict) else None
    if not isinstance(status, str) or status not in dict(STATUS_LINES):
        raise _Failed(
            f"the API's response could not be understood: not a response row of a known status ({status!r})"
        )
    return status


@response_app.command(name="fill")
def fill() -> None:
    """Recompute and save the steady-stretch response summary of every running session."""
    cfg = config.load_config()
    ids, _skipped = _running_ids(cfg.api_url)
    total = len(ids)
    counts = {status: 0 for status, _ in STATUS_LINES}
    failed: list[tuple[str, str]] = []
    for tried, session_id in enumerate(ids, start=1):
        try:
            status = _recompute(cfg.api_url, session_id, first=tried == 1)
        except ApiUnreachableError:
            raise _fail(
                f"could not reach API at {cfg.api_url} while recomputing session {_printable(session_id)} "
                f"({sum(counts.values())} saved, {len(failed)} failed before it). Is it running? "
                "Start it with `runcoach-api`."
            ) from None
        except _NoRoute:
            raise _fail(
                f"the API at {cfg.api_url} has no response route (POST /sessions/{{id}}/response/recompute "
                "answered 404 Not Found): update `runcoach-api` and restart it."
            ) from None
        except _Failed as exc:
            failed.append((session_id, str(exc)))
        else:
            counts[status] += 1
        if tried % PROGRESS_STEP == 0:
            _write_utf8(f"Progress: {tried} of {total}")

    for status, label in STATUS_LINES:
        _write_utf8(f"{label}: {counts[status]}")
    _write_utf8(f"Failed: {len(failed)}")
    for session_id, why in failed:
        _write_utf8(f"  {_printable(session_id)}: {_printable(why)}")
    if failed:
        raise _fail(f"{len(failed)} of {total} sessions failed to recompute")
