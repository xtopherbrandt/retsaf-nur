"""``runcoach ready [--day YYYY-MM-DD]``: the morning readiness check (F047).

For today: fetch from Garmin as ``runcoach sync`` does (its range, state and summary; no tags read
and no re-send), ask the five feel questions, read today's workout from the Garmin calendar with
the client the fetch opened, judge through ``GET /readiness``, print the four signal lines and the
verdict, and on AMBER or RED offer a write on runcoach's own workout for today: the softened copy
(AMBER) or its removal (RED). Garmin is written only on a ``y`` (project-garmin-writes rules 2 and 7).

A failed fetch is reported with its reason and the day is judged on the stored data, every signal
line dated. The local day is the API's (``athlete_timezone``): the ``day`` of the ``POST /wellness``
reply, or of a ``GET /readiness`` when nothing is posted; never the computer's clock.

``--day`` judges that day only: no fetch, no questions, no calendar read and no offer.

Exit codes: 0 for every verdict and for a write that failed (its line says so); 1 when the API
cannot be reached or answers an error.
"""

from __future__ import annotations

import sys
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import typer

from runcoach_cli import api_client, config, garmin, workouts_record
from runcoach_cli.commands import sync
from runcoach_cli.commands.profile import _fail
from runcoach_cli.commands.sessions import _printable, _write_utf8
from runcoach_cli.commands.workout import _ask
from runcoach_cli.ready_render import advice, signal_lines, verdict_line
from runcoach_cli.ready_write import remove_today, soften_today
from runcoach_cli.soften import soften_knobs, softened_name, workout_is_hard

ITEMS = ("fatigue", "sleep", "soreness", "stress", "mood")
_DETAIL_CHARS = 300


def _ask_item(item: str) -> int | None:
    """AC-1: one item on 1-5 (1 = best); a blank line (or end of input) skips; anything else asks again."""
    while True:
        typer.echo(f"{item} (1-5, 1 = best, Enter skips): ", nl=False)
        answer = sys.stdin.readline().strip()
        typer.echo("")
        if answer == "":
            return None
        if answer in ("1", "2", "3", "4", "5"):
            return int(answer)


def _unreachable(api_url: str) -> typer.Exit:
    return _fail(f"could not reach API at {api_url}. Is it running? Start it with `runcoach-api`.")


def _detail(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    text = detail if isinstance(detail, str) else resp.text
    return _printable(text)[:_DETAIL_CHARS]


def _garmin_message(exc: garmin.GarminError) -> str:
    if isinstance(exc, garmin.LoginNeeded):
        return sync.LOGIN_NEEDED
    return sync._garmin_reason(exc)


def _fetch(api_url: str) -> tuple[garmin.GarminClient | None, str | None]:
    """AC-13: run what ``runcoach sync`` runs, through sync's functions; ``(client, failure)``.

    ``client`` is the client the fetch opened (``None`` when Garmin could not be opened);
    ``failure`` is why the fetch did not finish, ``None`` when it did. A fetch stopped because the
    API cannot be reached ends the command with the CLI's "could not reach API" error (exit 1),
    before any question: the answers could not be stored.
    """
    if sync._library_missing():
        reason = f"the Garmin library is not installed; install it with `{sync.INSTALL_COMMAND}`"
        return None, reason
    end = sync.today()
    previous, state_line = sync.read_state(end)
    results: list[sync.ItemResult] = []
    start: date | None = None
    client: garmin.GarminClient | None = None
    try:
        start, warning = sync.find_range(api_url, None, end)
        start, reason = sync.apply_state(start, previous)
        _write_utf8(f"From {start.isoformat()} to {end.isoformat()}")
        if reason is not None:
            _write_utf8(reason)
        for line in (warning, state_line):
            if line is not None:
                typer.echo(line, err=True)
        try:
            client = sync._adapter().open_client()
        except garmin.GarminError as exc:
            return None, _garmin_message(exc)
        sync.fetch(client, api_url, start, end, results)
    except (sync.SyncStop, garmin.GarminError) as exc:
        if start is not None:
            _write_utf8("\n".join(sync.summary_lines(results, start)))
            stopped_on = getattr(exc, "stopped_on", None) or start
            sync._save_state(sync.next_state(previous, results, start, end, stopped_on))
        if isinstance(exc, sync.SyncStop) and str(exc).startswith(f"could not reach API at {api_url}:"):
            # Sync's own words for an API it could not reach (``sync._api_unreachable``).
            raise _unreachable(api_url) from None
        message = str(exc) if isinstance(exc, sync.SyncStop) else _garmin_message(exc)
        return client, message
    _write_utf8("\n".join(sync.summary_lines(results, start)))
    sync._save_state(sync.next_state(previous, results, start, end, None))
    return client, None


def _post_answers(api_url: str, answers: dict[str, int | None]) -> str:
    """AC-1: store the answers (they replace the day's); the local day the API stored them for."""
    try:
        resp = api_client.post_wellness(api_url, answers)
    except api_client.ApiUnreachableError:
        raise _unreachable(api_url) from None
    if resp.status_code != 200:
        raise _fail(f"the API answered {resp.status_code} to the answers: {_detail(resp)}")
    return str(resp.json()["day"])


def _judge(api_url: str, day: str | None, workout: str) -> dict[str, Any]:
    try:
        resp = api_client.get_readiness(api_url, day, workout)
    except api_client.ApiUnreachableError:
        raise _unreachable(api_url) from None
    if resp.status_code != 200:
        raise _fail(f"the API answered {resp.status_code} to the readiness check: {_detail(resp)}")
    return resp.json()


def _todays_workout(client: garmin.GarminClient, day: date) -> tuple[str, set[int]]:
    """AC-6 (R8): ``(workout kind, workout ids)`` of the calendar's workout items on ``day``.

    Raises ``GarminError`` when the calendar cannot be read.
    """
    items = client.scheduled(day.year, day.month)
    todays = [i for i in items if i.get("itemType") == "workout" and i.get("date") == day.isoformat()]
    ids = {i["workoutId"] for i in todays if isinstance(i.get("workoutId"), int)}
    if not todays:
        return "none", ids
    if any(workout_is_hard(str(i.get("title") or "")) for i in todays):
        return "hard", ids
    return "easy", ids


def _print_judgement(body: dict[str, Any], dated: bool) -> None:
    for line in signal_lines(body, dated):
        _write_utf8(line)
    _write_utf8(verdict_line(body))


def _local_time(at: str, zone: str) -> str:
    return datetime.fromisoformat(at).astimezone(ZoneInfo(zone)).strftime("%H:%M")


def _offer(
    body: dict[str, Any],
    entry: workouts_record.SentEntry | None,
    client: garmin.GarminClient | None,
    api_url: str,
    day: date,
) -> None:
    """AC-7, AC-9 to AC-11: nothing on GREEN; on AMBER or RED a write on runcoach's own workout after
    a ``y``, else the plain advice."""
    verdict = body["verdict"]
    if verdict not in ("AMBER", "RED"):
        return
    if entry is None or client is None:
        _write_utf8(str(advice(verdict)))  # AC-11
        return
    if verdict == "RED":
        # AC-10: softened or not, removal is offered.
        _write_utf8("Run easy or rest today")
        if not _ask("Remove today's workout from Garmin?"):
            _write_utf8("nothing sent")
            return
        try:
            _done, lines = remove_today(client, day)
        except workouts_record.RecordError as exc:
            lines = [str(exc)]
        for line in lines:
            _write_utf8(line)
        return
    at = workouts_record.softened_at(entry)
    if at is not None:
        name = entry.extra.get(workouts_record.SOFTENED_NAME_KEY) or entry.name
        _write_utf8(f"{_printable(str(name))} already softened at {_local_time(at, body['timezone'])}")
        return
    # AC-9: the softened copy, paces unchanged; written only on y.
    new_name = softened_name(entry.shape, soften_knobs(entry.shape, entry.knobs))
    _write_utf8(f"Softened: {entry.name} becomes {new_name}, paces unchanged")
    if not _ask("Send the softened version to Garmin?"):
        _write_utf8("nothing sent")
        return
    _done, lines = soften_today(client, api_url, entry)
    for line in lines:
        _write_utf8(line)


def ready(
    day: str | None = typer.Option(
        None,
        "--day",
        metavar="YYYY-MM-DD",
        help="Judge this day only (no fetch, no questions, no offer); default: today, in full.",
    ),
) -> None:
    """Ask how you feel, read HRV, resting HR and recent hard sessions, and judge today GREEN, AMBER
    or RED; on AMBER or RED, offer to soften or remove today's runcoach workout (written only on y)."""
    cfg = config.load_config()
    api_url = cfg.api_url
    if day is not None:
        # AC-13: another day is judged only. Only YYYY-MM-DD: ``date.fromisoformat`` also reads
        # 20261218 and 2026-W51-5.
        try:
            if sync._SINCE_FORM.fullmatch(day) is None:
                raise ValueError(day)
            judged = date.fromisoformat(day)
        except ValueError:
            raise typer.BadParameter(
                f"the date must be YYYY-MM-DD, not {day!r}", param_hint="'--day'"
            ) from None
        _print_judgement(_judge(api_url, judged.isoformat(), "unknown"), dated=False)
        return

    # AC-13: the morning fetch runs first; a failed fetch is reported and the stored data judged.
    client, failure = _fetch(api_url)
    dated = failure is not None
    if failure is not None:
        _write_utf8(f"Could not fetch from Garmin ({_printable(failure)}); judging on stored data.")

    answers = {item: _ask_item(item) for item in ITEMS}
    if any(value is not None for value in answers.values()):
        today = _post_answers(api_url, answers)
        first: dict[str, Any] | None = None
    else:
        # AC-1 (R10): all five skipped: nothing is posted and the day's answers stay. The judged
        # body's feel signal carries the day only when that day holds an answer.
        first = _judge(api_url, None, "unknown")
        today = str(first["day"])
        kept = first["feel"].get("day") == today
        _write_utf8("kept this morning's answers" if kept else "no answers stored for today")
    local_day = date.fromisoformat(today)

    workout = "unknown"
    entry: workouts_record.SentEntry | None = None
    if client is None:
        _write_utf8(f"today's workout unknown (Garmin: {_printable(failure or 'not opened')})")  # AC-12
    else:
        try:
            workout, ids = _todays_workout(client, local_day)
        except garmin.GarminError as exc:
            _write_utf8(f"today's workout unknown (Garmin: {_printable(str(exc))})")  # AC-12
        else:
            try:
                recorded = workouts_record.on_day(workouts_record.read_record(), local_day)
            except workouts_record.RecordError as exc:
                _write_utf8(f"{exc}; nothing will be offered")
                recorded = None
            if recorded is not None and recorded.workout_id in ids:
                entry = recorded

    body = first if first is not None and workout == "unknown" else _judge(api_url, today, workout)
    _print_judgement(body, dated)
    _offer(body, entry, client if workout != "unknown" else None, api_url, local_day)
