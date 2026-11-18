"""``runcoach response fill`` -- save the steady-stretch response summary of every running session (F037).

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

import httpx
import typer

from runcoach_cli import config
from runcoach_cli.api_client import ApiUnreachableError, recompute_session_response
from runcoach_cli.commands.loads import _running_ids
from runcoach_cli.commands.profile import _detail, _fail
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

response_app = typer.Typer(no_args_is_help=True, help="Fill the steady-stretch response summaries.")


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
    if status not in dict(STATUS_LINES):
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
