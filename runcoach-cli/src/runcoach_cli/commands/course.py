"""``runcoach course`` -- a goal race's course from a GPX file or a recorded run (F042 reference
section 5).

``runcoach course`` lists every stored course (``GET /courses``, newest first), one line each:
``<id>  <name> (<source>): <length> km, climb <m> m, descent <m> m, net <m> m, hill ratio <r>,
interpolated <x.x> %`` and ``, clamped <x.x> %`` when some of the course is priced at a clamped grade.
``runcoach course add FILE.gpx [--name TEXT]`` posts the file to ``POST /courses``;
``runcoach course add --run DATE|ID [--name TEXT]`` posts a stored run to ``POST /courses/from-run``.
Either prints ``Added course <line>`` (201), or ``Already stored (its first name kept): <line>``
when the same bytes or the same run were added before (200).

``--run`` is resolved here, once, for ``course add``, ``goal course`` and ``goal preview``: a
``YYYY-MM-DD`` is the athlete's local day, read through ``GET /sessions?on=DATE`` (the server
applies ``athlete_timezone``; the CLI sends the date as given and converts nothing), running sessions
only. None prints ``no run on DATE`` and exits 1; two or more print each ID, start time and distance
and exit 1, before any course is stored. The start times print as ``runcoach sessions`` prints
them, ``YYYY-MM-DD HH:MM`` in the computer's local zone (``sessions.LOCAL_ZONE`` when set), applied
per instant, with no zone label. Anything else is a session ID, posted as given.

The course line ``runcoach goal`` and ``goal preview`` print under the head is ``course_line``:
``Course <name> (<source>): <length> km, stretched <+x.x> % to the race distance, climb <m> m,
descent <m> m, net <m> m, interpolated <x.x> %[, clamped <x.x> %], hills add <+M:SS> (<+x.x> %)``,
or ``hills add unavailable`` when the API serves the figure null. Metres are rounded half away from
zero to whole metres, percentages to one decimal as ``runcoach goal`` prints them.

An API from before courses answers 404 ``Not Found`` on ``/courses`` and ``/goal/course``, and
ignores ``on`` (serving sessions from other days): either prints ``this API has no /courses`` and
exits 1. A refusal the API names (``course_not_gpx``, ``course_point_invalid``,
``course_run_not_graded``, ``course_length_mismatch`` and the others) prints its code and message
and exits 1; an unknown session or course, no goal and a goal changed meanwhile each print their
reason and exit 1.
"""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import typer

from runcoach_cli import config
from runcoach_cli.api_client import (
    ApiUnreachableError,
    add_course_from_run,
    list_courses,
    list_sessions_on,
    upload_course,
)
from runcoach_cli.commands import goal as goal_cmd
from runcoach_cli.commands import sessions as sessions_cmd
from runcoach_cli.commands.profile import _fail
from runcoach_cli.commands.sessions import _printable, _write_utf8, format_distance

course_app = typer.Typer(
    invoke_without_command=True,
    help="List the stored courses, or add a goal race's course from a GPX file or a recorded run.",
)

OLDER_API = (
    "this API has no /courses: it is older than courses (or ignores GET /sessions?on=); "
    "update runcoach-api and restart it"
)
NO_COURSES_LINE = "No courses. Add one with runcoach course add FILE.gpx or --run DATE|ID."
GOAL_CHANGED_WORDS = "the goal changed while this ran; nothing was stored, run it again"
RUN_HELP = "A run as the course: its local date YYYY-MM-DD (the API applies the athlete's timezone) or its session ID."
NAME_HELP = "The course's name; absent, the file's, or for a run its local date and name."

# One day's sessions fit one page; a page of 200 is the API's largest.
PAGE_SIZE = 200
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RUNNING = "running"


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _metres(value: Any, what: str) -> str:
    """Whole metres, rounded half away from zero; never ``-0``."""
    number = goal_cmd._number(value, what)
    whole = int(math.copysign(math.floor(abs(number) + 0.5), number))
    return str(whole if whole != 0 else 0)


def _shares(course: dict) -> str:
    """``interpolated <x.x> %``, and ``, clamped <x.x> %`` when it does not round to zero."""
    words = f"interpolated {goal_cmd._percent(course['interpolated_fraction'], 'interpolated_fraction', signed=False)}"
    clamped = goal_cmd._percent(course["clamped_fraction"], "clamped_fraction", signed=False)
    if clamped != "0.0 %":
        words += f", clamped {clamped}"
    return words


def _who(course: dict) -> str:
    source = course["source"]
    if source not in ("gpx", "run"):
        raise ValueError("source is not gpx or run")
    return f"{goal_cmd._string(course['name'], 'name')} ({source})"


def _length(course: dict) -> str:
    return f"{goal_cmd._number(course['length_m'], 'length_m') / 1000:.2f} km"


def _elevation(course: dict) -> str:
    return (
        f"climb {_metres(course['climb_m'], 'climb_m')} m, descent {_metres(course['descent_m'], 'descent_m')} m, "
        f"net {_metres(course['net_elevation_m'], 'net_elevation_m')} m"
    )


def course_summary(course: Any) -> str:
    """One stored ``Course``'s line, or raise ``KeyError``/``TypeError``/``ValueError``."""
    if not isinstance(course, dict):
        raise ValueError("a course is not an object")
    return (
        f"{goal_cmd._string(course['id'], 'id')}  {_who(course)}: {_length(course)}, {_elevation(course)}, "
        f"hill ratio {goal_cmd._number(course['hill_ratio'], 'hill_ratio'):.4f}, {_shares(course)}"
    )


def _signed_mss(seconds: float) -> str:
    """``+M:SS`` or ``-M:SS``, whole seconds rounded half away from zero; ``0:00`` for zero."""
    total = math.floor(abs(seconds) + 0.5)
    if total == 0:
        return "0:00"
    minutes, secs = divmod(total, 60)
    return f"{'-' if seconds < 0 else '+'}{minutes}:{secs:02d}"


def course_line(course: Any) -> str:
    """The course line of a ``PaceTarget``'s ``course``, or raise ``KeyError``/``TypeError``/``ValueError``."""
    if not isinstance(course, dict):
        raise ValueError("course is not an object")
    stretch = goal_cmd._percent(course["stretch"], "stretch", signed=True)
    hills_s = goal_cmd._optional(course["hills_add_s"], "hills_add_s")
    hills_fraction = goal_cmd._optional(course["hills_add_fraction"], "hills_add_fraction")
    if hills_s is None or hills_fraction is None:
        hills = "hills add unavailable"
    else:
        hills = f"hills add {_signed_mss(hills_s)} ({goal_cmd._percent(hills_fraction, 'hills_add_fraction', signed=True)})"
    return (
        f"Course {_who(course)}: {_length(course)}, stretched {stretch} to the race distance, "
        f"{_elevation(course)}, {_shares(course)}, {hills}"
    )


# ---------------------------------------------------------------------------
# Requests and refusals
# ---------------------------------------------------------------------------


def _request(cfg: config.Config, request) -> httpx.Response:
    try:
        return request()
    except ApiUnreachableError:
        raise _fail(f"could not reach API at {cfg.api_url}. Is it running? Start it with `runcoach-api`.") from None


def _detail(resp: httpx.Response) -> Any:
    try:
        body = resp.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return body.get("detail") if isinstance(body, dict) else None


def _course_id_forbidden(detail: object) -> bool:
    """A request-validation detail refusing ``course_id`` as an extra field: an API from before
    courses, whose preview body forbids fields it does not know."""
    return isinstance(detail, list) and any(
        isinstance(item, dict) and item.get("type") == "extra_forbidden" and item.get("loc") == ["body", "course_id"]
        for item in detail
    )


def refusal_message(
    resp: httpx.Response,
    *,
    course_id: str | None = None,
    session_id: str | None = None,
    older_api: bool = False,
) -> str:
    """The words for a non-success response: the reason the API names, else (``older_api``, on a
    route courses brought) the older-API message for a bare 404 or a 422 refusing ``course_id`` as
    an extra field, else the status and the body cut to
    200 characters and made printable, as ``runcoach goal`` prints any other status."""
    detail = _detail(resp)
    status = resp.status_code
    if status == 404 and detail == goal_cmd.NO_GOAL_DETAIL:
        return goal_cmd.NO_GOAL_LINE
    if status == 404 and detail == "course_not_found":
        return f"no course {_printable(str(course_id))}"
    if status == 404 and detail == "session_not_found":
        return f"no session {_printable(str(session_id))}"
    if status == 404 and older_api:
        return OLDER_API
    if status == 422 and older_api and _course_id_forbidden(detail):
        return OLDER_API
    if status == 409 and detail == "goal_changed":
        return GOAL_CHANGED_WORDS
    if (
        status == 422
        and isinstance(detail, dict)
        and isinstance(detail.get("code"), str)
        and isinstance(detail.get("message"), str)
    ):
        return f"{_printable(detail['code'])}: {_printable(detail['message'])}"
    return f"API returned {status}: {_printable(resp.text[: goal_cmd.ERROR_TEXT_CHARS])}"


def _understood(resp: httpx.Response, read):
    """``read(body)`` of a response's JSON, or exit 1 saying the body could not be understood."""
    try:
        return read(resp.json())
    except (json.JSONDecodeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise _fail(f"the API's response could not be understood: {_printable(str(exc))}") from None


# ---------------------------------------------------------------------------
# The --run resolver
# ---------------------------------------------------------------------------


def _utc(start_time: Any) -> datetime:
    when = datetime.fromisoformat(goal_cmd._string(start_time, "start_time"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC)


def _runs_on(cfg: config.Config, day: str) -> list[dict]:
    """The running sessions ``GET /sessions?on=day`` serves, every page. A session more than a day
    from ``day`` in UTC cannot start on that local day in any zone, so a page holding one comes from
    an API that ignores ``on``: the older-API message, exit 1."""
    try:
        named = date.fromisoformat(day)
    except ValueError:
        named = None
    sessions: list[dict] = []
    since = None
    while True:
        resp = _request(cfg, lambda: list_sessions_on(cfg.api_url, day, since, PAGE_SIZE))
        if resp.status_code != 200:
            raise _fail(refusal_message(resp))

        def read(body: Any) -> tuple[list[dict], Any]:
            items = body["items"]
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                raise ValueError("items is not a list of objects")
            for item in items:
                _utc(item["start_time"])
                missing = {"sport", "session_id"} - item.keys()
                if missing:
                    raise KeyError(", ".join(sorted(missing)))
            return items, body["next_cursor"]

        items, cursor = _understood(resp, read)
        if named is not None and any(abs((_utc(i["start_time"]).date() - named).days) > 1 for i in items):
            raise _fail(OLDER_API)
        sessions += items
        if cursor is None or cursor == since:
            break
        since = cursor
    return [s for s in sessions if s["sport"] == RUNNING]


def resolve_run(cfg: config.Config, value: str) -> str:
    """The session ID ``--run value`` names: a ``YYYY-MM-DD`` read as the athlete's local day (one
    run that day, else exit 1, several listed on stdout first), anything else as given."""
    if not _DAY.match(value):
        return value
    runs = _runs_on(cfg, value)
    if not runs:
        raise _fail(f"no run on {value}")
    if len(runs) > 1:
        _write_utf8(f"{len(runs)} runs on {value}; give one ID with --run:")
        for run in runs:
            distance = run.get("distance_m")
            km = "-" if distance is None else f"{format_distance(distance)} km"
            name = run.get("name")
            stamp = sessions_cmd._local_stamp(run["start_time"], sessions_cmd.LOCAL_ZONE)
            line = f"  {_printable(str(run['session_id']))}  {stamp}  {km}"
            if name is not None:
                line += f"  {_printable(str(name))}"
            _write_utf8(line)
        raise typer.Exit(code=1)
    return runs[0]["session_id"]


# ---------------------------------------------------------------------------
# Adding a course
# ---------------------------------------------------------------------------


def add(cfg: config.Config, file: Path | None, run: str | None, name: str | None) -> dict:
    """Add a course from ``file`` or ``run`` (one of them), print it, and return the served
    ``Course``; a refusal exits 1, nothing stored."""
    session_id = None
    if file is not None:
        resp = _request(cfg, lambda: upload_course(cfg.api_url, file, name))
    else:
        session_id = resolve_run(cfg, run)  # type: ignore[arg-type]
        resp = _request(cfg, lambda: add_course_from_run(cfg.api_url, session_id, name))
    if resp.status_code not in (200, 201):
        raise _fail(refusal_message(resp, session_id=session_id, older_api=True))

    def read(body: Any) -> tuple[dict, str]:
        return body, course_summary(body)

    course, line = _understood(resp, read)
    word = "Added course" if resp.status_code == 201 else "Already stored (its first name kept):"
    _write_utf8(f"{word} {line}")
    return course


def _one_source(given: dict[str, object], allow_none: bool) -> None:
    """Exit 2 (before any request) unless exactly one of ``given`` is set, or none when allowed."""
    named = [flag for flag, value in given.items() if value not in (None, False)]
    if len(named) > 1 or (not named and not allow_none):
        raise typer.BadParameter(f"give exactly one of {', '.join(given)}" + (f" (given: {', '.join(named)})" if named else ""))


def course_id_for(cfg: config.Config, file: Path | None, run: str | None, course_id: str | None) -> str | None:
    """The course a goal command reads: ``course_id`` as given, else a course added from ``file`` or
    ``run`` (printed), else None."""
    if course_id is not None:
        return course_id
    if file is None and run is None:
        return None
    # ``add`` has read the body through ``course_summary``, so ``id`` is a string.
    return add(cfg, file, run, None)["id"]


# ---------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------


@course_app.callback()
def courses(ctx: typer.Context) -> None:
    """List every stored course, newest first (GET /courses)."""
    if ctx.invoked_subcommand is not None:
        return
    cfg = config.load_config()
    resp = _request(cfg, lambda: list_courses(cfg.api_url))
    if resp.status_code != 200:
        raise _fail(refusal_message(resp, older_api=True))

    def read(body: Any) -> list[str]:
        if not isinstance(body, list):
            raise ValueError("the body is not a list")
        return [course_summary(course) for course in body]

    lines = _understood(resp, read)
    for line in lines or [NO_COURSES_LINE]:
        _write_utf8(line)


@course_app.command(name="add")
def add_command(
    file: Path | None = typer.Argument(None, exists=True, dir_okay=False, readable=True, help="A GPX file (1.1, 1.0 or no namespace)."),
    run: str | None = typer.Option(None, "--run", help=RUN_HELP),
    name: str | None = typer.Option(None, "--name", help=NAME_HELP),
) -> None:
    """Add a course from a GPX file (POST /courses) or a recorded run (POST /courses/from-run)."""
    _one_source({"FILE": file, "--run": run}, allow_none=False)
    cfg = config.load_config()
    add(cfg, file, run, name)
