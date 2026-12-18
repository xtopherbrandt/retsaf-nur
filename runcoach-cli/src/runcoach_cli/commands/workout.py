"""``runcoach workout send|list|remove``: put a tempo or VO2max workout on the Garmin calendar.

``send`` reads the shape from ``GET /workouts/shapes/{name}`` (today's paces), prints its steps and
the race the paces rest on, and writes to Garmin only after the athlete types ``y``: upload once,
read back, schedule on the day, record in ``workouts-sent.json``. ``--dry-run`` stops after the
print. ``list`` shows each recorded workout with the range sent and today's range per work step.
``remove`` takes runcoach's own workout off one day, after a ``y``.

Garmin is reached through the unofficial garminconnect route ``runcoach sync`` uses, with its login
and its messages. Writes follow the project rule ``project-garmin-writes``: only workouts in the send
record are changed or deleted, nothing is retried, and an upload error is followed by a look for
what landed, never a second upload.

Exit codes: 0 sent, declined, dry run, listed or removed; 2 a knob or date the CLI or the API
refuses, or a day that already holds a runcoach workout; 1 anything else that stopped the command.
"""

from __future__ import annotations

import re
import sys
from datetime import UTC, datetime
from datetime import date as Date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx
import typer

from runcoach_cli import api_client, config, garmin, workouts_record
from runcoach_cli.commands import sync
from runcoach_cli.commands.profile import _fail
from runcoach_cli.commands.sessions import _printable, _write_utf8
from runcoach_cli.garmin_workout import to_garmin, workout_name
from runcoach_cli.workout_landed import recover_upload
from runcoach_cli.workout_remove import _label as day_label
from runcoach_cli.workout_remove import changed_line
from runcoach_cli.workout_remove import remove as remove_workout
from runcoach_cli.workout_send import SendResult, clash_note, finish
from runcoach_cli.workout_send import send as send_workout

HELP = (
    "Send a tempo or VO2max workout with today's paces to the Garmin calendar, list what runcoach "
    "sent, or remove one.\n\n"
    "Garmin is reached through the unofficial garminconnect route `runcoach sync` uses (log in with "
    "`runcoach sync login`). Nothing is written to Garmin until you answer y."
)

workout_app = typer.Typer(no_args_is_help=True, help=HELP)

SHAPES = ("tempo", "vo2max")
REASONS = {
    "no_threshold": "no threshold pace",
    "no_race_line": "no race line",
    "anchors_disagree": "the anchors disagree",
}
ROLE_WORDS = {"warmup": "warm-up", "work": "work", "recovery": "recovery", "cooldown": "cool-down"}
_MSS = re.compile(r"([0-9]{1,3}):([0-5][0-9])")
_DAY_FORM = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# A 422 detail is printed cut to this many characters.
_DETAIL_CHARS = 300


def _refuse(message: str) -> typer.Exit:
    """Print ``message`` as an error and give exit 2 (a value the command cannot use)."""
    typer.echo(f"Error: {message}", err=True)
    return typer.Exit(code=2)


def _seconds(value: str | None, option: str) -> int | None:
    """``M:SS`` as whole seconds; ``None`` when the option was not given; other text exits 2."""
    if value is None:
        return None
    match = _MSS.fullmatch(value.strip())
    if match is None:
        raise _refuse(f"{option} must be minutes and seconds as M:SS, not {value!r}")
    return int(match.group(1)) * 60 + int(match.group(2))


def _day(value: str) -> Date:
    """A ``YYYY-MM-DD`` day; other text exits 2."""
    try:
        if _DAY_FORM.fullmatch(value) is None:
            raise ValueError(value)
        return Date.fromisoformat(value)
    except ValueError:
        raise _refuse(f"the date must be YYYY-MM-DD, not {value!r}") from None


def _tenths(s_per_km: float) -> str:
    """A pace as ``m:ss.s``, half up to the tenth of a second (the ``runcoach paces`` form)."""
    tenths = int((Decimal(repr(float(s_per_km))) * 10).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    minutes, rest = divmod(tenths, 600)
    return f"{minutes}:{rest // 10:02d}.{rest % 10}"


def _mss(seconds: float) -> str:
    whole = round(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


def _detail(resp: httpx.Response) -> str:
    """The API's ``detail`` (a sentence, or FastAPI's list of field errors) as one printable line."""
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, list):
        detail = "; ".join(
            str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail
        )
    text = detail if isinstance(detail, str) else resp.text
    return _printable(text)[:_DETAIL_CHARS]


def _read_shape(api_url: str, shape: str, params: dict[str, str | int]) -> httpx.Response:
    try:
        return api_client.get_workout_shape(api_url, shape, params)
    except api_client.ApiUnreachableError:
        raise _fail(
            f"could not reach API at {api_url}. Is it running? Start it with `runcoach-api`."
        ) from None


def _read_record() -> dict[int, workouts_record.SentEntry]:
    try:
        return workouts_record.read_record()
    except workouts_record.RecordError as exc:
        raise _fail(str(exc)) from None


def _work_targets(body: dict[str, Any]) -> list[dict[str, Any] | None]:
    """Each work step's ``resolved_target`` in step order (a repeat's work step once)."""
    targets: list[dict[str, Any] | None] = []

    def walk(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            children = node.get("children") or []
            if node.get("role") == "work" and not children:
                targets.append((node.get("intensity") or {}).get("resolved_target"))
            walk(children)

    walk(body.get("steps") or [])
    return targets


def _range(fast: float, slow: float) -> str:
    return f"{_tenths(fast)}-{_tenths(slow)} /km"


def _step_text(node: dict[str, Any]) -> str:
    role = ROLE_WORDS.get(str(node.get("role")), str(node.get("role")))
    length = _mss(float(node["quantity"]["value"]))
    intensity = node.get("intensity") or {}
    target = intensity.get("resolved_target")
    if target is None:
        return f"{role} {length}, no target"
    return f"{role} {length} at {_range(target['fast_s_per_km'], target['slow_s_per_km'])} ({intensity.get('row')})"


def _steps_lines(body: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for node in body["steps"]:
        children = node.get("children") or []
        if children:
            inner = ", ".join(_step_text(child) for child in children)
            lines.append(f"  {node.get('repeat')} x ({inner})")
        else:
            lines.append(f"  {_step_text(node)}")
    return lines


def _ask(question: str) -> bool:
    """Print ``question`` and read one line; only ``y`` or ``Y`` is yes."""
    typer.echo(f"{question} [y/N] ", nl=False)
    answer = sys.stdin.readline()
    typer.echo("")
    return answer.strip() in ("y", "Y")


def _open_garmin() -> garmin.GarminWorkoutClient:
    """The Garmin client, opened as ``runcoach sync`` opens it; its stop messages, exit 1."""
    sync._require_library()
    try:
        return sync._adapter().open_client()
    except garmin.GarminError as exc:
        raise _fail(_garmin_message(exc)) from None


def _garmin_message(exc: garmin.GarminError) -> str:
    if isinstance(exc, garmin.LoginNeeded):
        return sync.LOGIN_NEEDED
    return sync._garmin_reason(exc)


def _print(lines: list[str]) -> None:
    for line in lines:
        _write_utf8(line)


@workout_app.command(name="send")
def send(
    shape: str = typer.Argument(..., help="tempo or vo2max."),
    date: str = typer.Option(..., "--date", help="The day to put it on, YYYY-MM-DD (today or later)."),
    work: str | None = typer.Option(None, "--work", help="Tempo work time, M:SS (20:00 to 40:00)."),
    reps: int | None = typer.Option(None, "--reps", help="VO2max repeats (3 to 8)."),
    rep: str | None = typer.Option(None, "--rep", help="VO2max repeat time, M:SS (2:00 to 5:00)."),
    recovery: str | None = typer.Option(
        None, "--recovery", help="VO2max recovery, M:SS (50 % to 100 % of the rep; default two-thirds)."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the workout and stop; nothing is sent."),
) -> None:
    """Show the workout with today's paces, then send it to the Garmin calendar after a y."""
    if shape not in SHAPES:
        raise _refuse(f"the shape must be one of {', '.join(SHAPES)}, not {shape!r}")
    day = _day(date)
    params: dict[str, str | int] = {"date": day.isoformat()}
    knobs = {
        "work_s": _seconds(work, "--work"),
        "reps": reps,
        "rep_s": _seconds(rep, "--rep"),
        "recovery_s": _seconds(recovery, "--recovery"),
    }
    params.update({key: value for key, value in knobs.items() if value is not None})

    cfg = config.load_config()
    resp = _read_shape(cfg.api_url, shape, params)
    if resp.status_code == 422:
        # AC-3: the API names the range; nothing is sent.
        raise _refuse(_detail(resp))
    if resp.status_code != 200:
        raise _fail(f"the API answered {resp.status_code}: {_detail(resp)}")
    body = resp.json()
    if body.get("status") != "ok":
        # AC-4: an unavailable pace makes the workout unsendable; Garmin is never opened.
        reason = REASONS.get(str(body.get("reason")), str(body.get("reason")))
        raise _fail(f"{shape} unavailable: {reason}")

    entries = _read_record()
    already = workouts_record.on_day(entries, day)
    if already is not None:
        # AC-3: one runcoach workout per day.
        raise _refuse(
            f"{already.name} is already on {day_label(day)}: remove it first "
            f"(runcoach workout remove {day.isoformat()})"
        )

    # AC-5: the steps and their paces print before anything is asked or written.
    _print(
        [f"{workout_name(body)} on {day_label(day)}", *_steps_lines(body), _printable(body["anchors_line"])]
    )
    if dry_run:
        _write_utf8("Dry run: nothing was sent.")
        return
    if not _ask("Send to Garmin?"):
        _write_utf8("Not sent.")
        return

    client = _open_garmin()
    # AC-9: a left_alone workout (renamed in Connect) is not runcoach's, so the clash note names it
    # and the upload recovery may consider it like any workout runcoach did not send.
    recorded = {workout_id for workout_id, entry in entries.items() if entry.state != "left_alone"}
    try:
        note = clash_note(client, day, recorded)
    except garmin.GarminError as exc:
        raise _fail(f"the Garmin calendar could not be read ({_garmin_message(exc)}); not sent") from None
    if note is not None:
        _write_utf8(note)  # AC-9

    started_at = datetime.now(UTC)
    try:
        result: SendResult = send_workout(client, body, day, started_at)  # AC-6, AC-7, AC-13
    except garmin.GarminError as exc:
        # AC-8: never upload again; look for what landed and keep it only when it reads back right.
        result = _after_upload_error(client, exc, body, day, recorded, started_at)
    _print(result.lines)
    if not result.ok:
        raise typer.Exit(code=1)


def _after_upload_error(
    client: garmin.GarminWorkoutClient,
    exc: garmin.GarminError,
    body: dict[str, Any],
    day: Date,
    recorded: set[int],
    started_at: datetime,
) -> SendResult:
    failed = f"The upload failed ({_garmin_message(exc)})"
    try:
        kept = recover_upload(client, exc, body, recorded, started_at)
    except garmin.GarminError as check:
        line = (
            f"{failed}, and the check for a copy that landed failed ({_garmin_message(check)}): "
            "not sent as far as runcoach knows; look in Connect's workout list before sending again."
        )
        return SendResult(False, [line], None, None)
    if kept is None:
        return SendResult(False, [f"{failed}: not sent."], None, None)
    return finish(client, to_garmin(body), kept, day, body)


@workout_app.command(name="list")
def list_sent() -> None:
    """List the workouts runcoach sent: the day, the name, and per work step the range sent and
    today's range."""
    entries = _read_record()
    if not entries:
        _write_utf8("No runcoach workouts sent.")
        return
    cfg = config.load_config()
    for entry in sorted(entries.values(), key=lambda e: (e.day, e.workout_id)):
        state = "" if entry.state == "sent" else f" ({entry.state.replace('_', ' ')})"
        lines = [f"{entry.day.isoformat()} {day_label(entry.day)}  {entry.name}{state}"]
        today, why = _today_targets(cfg.api_url, entry)
        for index, (slower, faster) in enumerate(entry.targets_mps):
            row = entry.rows[index] if index < len(entry.rows) else "work"
            sent = _range(1000 / faster, 1000 / slower)
            if today is not None and index < len(today) and today[index] is not None:
                target = today[index]
                now = _range(target["fast_s_per_km"], target["slow_s_per_km"])  # type: ignore[index]
            else:
                now = f"unavailable ({why or 'no work step'})"
            # AC-10: the range sent and today's range for each work step.
            lines.append(f"  {row}: sent {sent}; today {now}")
        _print(lines)


def _today_targets(
    api_url: str, entry: workouts_record.SentEntry
) -> tuple[list[dict[str, Any] | None] | None, str | None]:
    """Today's work-step targets for ``entry``'s shape and knobs, or ``(None, why)``."""
    resp = _read_shape(api_url, entry.shape, dict(entry.knobs))
    if resp.status_code != 200:
        return None, f"the API answered {resp.status_code}: {_detail(resp)}"
    body = resp.json()
    if body.get("status") != "ok":
        return None, REASONS.get(str(body.get("reason")), str(body.get("reason")))
    return _work_targets(body), None


@workout_app.command(name="remove")
def remove(date: str = typer.Argument(..., help="The day, YYYY-MM-DD.")) -> None:
    """Remove runcoach's workout on a day from the Garmin calendar and library, after a y. Nothing
    else on that day is touched."""
    day = _day(date)
    entries = _read_record()
    entry = workouts_record.on_day(entries, day)
    if entry is None:
        # AC-11: a day with no recorded runcoach workout; Garmin is not opened.
        raise _fail(f"No runcoach workout on {day_label(day)}.")
    _write_utf8(f"{entry.day.isoformat()} {day_label(day)}  {entry.name} (Garmin workout {entry.workout_id})")
    if not _ask("Remove from Garmin?"):
        _write_utf8("Nothing removed.")
        return
    # The prompt may have waited a long time: another runcoach command (a sync's re-send, say) may
    # have changed or dropped the entry meanwhile, so it is read again before Garmin is opened.
    if workouts_record.on_day(_read_record(), day) != entry:
        raise _fail(changed_line(entry, day))
    client = _open_garmin()
    try:
        done, lines = remove_workout(client, day)  # AC-11, AC-13
    except workouts_record.RecordError as exc:
        raise _fail(str(exc)) from None
    _print(lines)
    if not done:
        raise typer.Exit(code=1)
