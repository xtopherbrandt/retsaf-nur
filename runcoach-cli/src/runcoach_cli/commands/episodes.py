"""``runcoach episodes add|list|edit|delete|suggest`` -- enter, list, change and remove breakdown
episodes, and print the spans the run notes and run gaps suggest.

An episode is one breakdown: the day it happened, the day the rebuild began, the day training was
normal again, its cause, body site and onset, and where the dates came from (``/episodes``).

- ``add`` posts the options given (``POST /episodes``) and prints the stored episode.
- ``list`` prints one line per episode in the API's order (by first day); a back-to-normal day the
  athlete has not entered is shown as ``open``.
- ``edit <id>`` reads the episode (``GET``), changes only the options given, and puts it back
  (``PUT``, a full replace) with only the eight input fields; the untouched ones are sent as read.
  Each ``--clear-*`` flag sends null for its field. A value given with its own ``--clear-*`` flag,
  or no option at all, is refused before any call (exit 2). It prints each changed field as
  ``old -> new``, then the stored episode.
- ``delete <id>`` reads the episode, deletes it (``DELETE``) and prints what was removed.
- ``suggest [--since YYYY-MM-DD]`` reads ``GET /episodes/suggestions`` and prints one block per
  candidate span: its first and last day, then each run-note hit (date, activity, matched words,
  excerpt) and each run gap (first day, last day, days). When no Strava row is stored
  (``notes_read`` false) it first prints one line saying run notes come from ``runcoach import`` of
  the Strava export; with no candidate it prints ``No suggested episodes.``

The API owns validation: values go as given, and a refused input (422) or an unknown id (404)
prints the API's ``detail`` and exits 1, as any other non-2xx does.

Output goes through ``sessions._write_utf8``, as UTF-8 bytes whatever the stream's encoding, so a
non-ASCII note or excerpt prints on a redirected Windows stdout instead of raising.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import typer

from runcoach_cli import config
from runcoach_cli.api_client import (
    create_episode,
    delete_episode,
    get_episode,
    list_episodes,
    replace_episode,
    suggest_episodes,
)
from runcoach_cli.commands.profile import _detail, _fail, _send
from runcoach_cli.commands.sessions import _write_utf8

episodes_app = typer.Typer(no_args_is_help=True, help="Add, list, edit, delete or suggest breakdown episodes.")

# The fields ``POST`` and ``PUT /episodes`` accept; a put sends exactly these.
INPUT_FIELDS: tuple[str, ...] = (
    "first_day",
    "rebuild_start",
    "back_to_normal",
    "cause",
    "body_site",
    "onset",
    "dates_from",
    "note",
)

_CAUSES = "load_injury, existing_condition, illness or accident"
_SITES = "calf_achilles, plantar_foot, hamstring, knee, hip_pelvis, back_nerve, ankle or other"


def _shown(field: str, value: Any) -> str:
    """One field's value as printed: an empty back-to-normal is ``open``, another null or an empty
    note ``none``, and a note in quotes."""
    if field == "back_to_normal" and value is None:
        return "open"
    if value is None or (field == "note" and value == ""):
        return "none"
    if field == "note":
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _episode_line(episode: Any) -> str:
    """One episode as ``<id>: <first day> to <back to normal>; rebuild ...; <cause>; site ...;
    onset ...; dates from ...; note ...``, or raise ``KeyError``/``TypeError``."""
    if not isinstance(episode, dict):
        raise TypeError("an episode is not a JSON object")
    s = {field: _shown(field, episode[field]) for field in INPUT_FIELDS}
    return (
        f"{episode['episode_id']}: {s['first_day']} to {s['back_to_normal']}; rebuild {s['rebuild_start']}; "
        f"{s['cause']}; site {s['body_site']}; onset {s['onset']}; dates from {s['dates_from']}; "
        f"note {s['note']}"
    )


def _unparseable(exc: Exception) -> typer.Exit:
    return _fail(f"the API's response could not be understood: missing or malformed {exc}")


def _episode_body(resp: httpx.Response) -> dict[str, Any]:
    """The response's episode, checked to carry its id and every input field."""
    try:
        episode = resp.json()
        _episode_line(episode)
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise _unparseable(exc) from None
    return episode


def add(
    first_day: str = typer.Option(..., "--first-day", help="The day it broke down, YYYY-MM-DD."),
    cause: str = typer.Option(..., "--cause", help=f"One of {_CAUSES}."),
    rebuild_start: str | None = typer.Option(None, "--rebuild-start", help="The first walk-run or reduced run, YYYY-MM-DD."),
    back_to_normal: str | None = typer.Option(None, "--back-to-normal", help="The day normal training resumed, YYYY-MM-DD."),
    site: str | None = typer.Option(None, "--site", help=f"The body site: {_SITES}."),
    onset: str | None = typer.Option(None, "--onset", help="stopped or cut_back."),
    dates_from: str | None = typer.Option(None, "--dates-from", help="notes or memory."),
    note: str | None = typer.Option(None, "--note", help="Free text, at most 2000 characters."),
) -> None:
    """Add a breakdown episode via POST /episodes and print it."""
    given = {
        "first_day": first_day,
        "rebuild_start": rebuild_start,
        "back_to_normal": back_to_normal,
        "cause": cause,
        "body_site": site,
        "onset": onset,
        "dates_from": dates_from,
        "note": note,
    }
    body = {field: value for field, value in given.items() if value is not None}
    cfg = config.load_config()
    resp = _send(cfg.api_url, lambda: create_episode(cfg.api_url, body), expected=(201,), describe=_detail)
    _write_utf8(f"Added episode {_episode_line(_episode_body(resp))}")


def list_() -> None:
    """List every episode from GET /episodes, by first day; an empty back-to-normal day is `open`."""
    cfg = config.load_config()
    resp = _send(cfg.api_url, lambda: list_episodes(cfg.api_url), describe=_detail)
    try:
        body = resp.json()
        episodes = body["episodes"]
        if not isinstance(episodes, list):
            raise TypeError("the episodes are not a JSON list")
        lines = [_episode_line(episode) for episode in episodes]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise _unparseable(exc) from None
    _write_utf8("\n".join(lines) if lines else "No episodes.")


def edit(
    episode_id: int = typer.Argument(..., help="The episode id `runcoach episodes list` shows."),
    first_day: str | None = typer.Option(None, "--first-day", help="The day it broke down, YYYY-MM-DD."),
    rebuild_start: str | None = typer.Option(None, "--rebuild-start", help="The first walk-run or reduced run, YYYY-MM-DD."),
    back_to_normal: str | None = typer.Option(None, "--back-to-normal", help="The day normal training resumed, YYYY-MM-DD."),
    cause: str | None = typer.Option(None, "--cause", help=f"One of {_CAUSES}."),
    site: str | None = typer.Option(None, "--site", help=f"The body site: {_SITES}."),
    onset: str | None = typer.Option(None, "--onset", help="stopped or cut_back."),
    dates_from: str | None = typer.Option(None, "--dates-from", help="notes or memory."),
    note: str | None = typer.Option(None, "--note", help="Free text, at most 2000 characters."),
    clear_rebuild_start: bool = typer.Option(False, "--clear-rebuild-start", help="Clear the rebuild start."),
    clear_back_to_normal: bool = typer.Option(False, "--clear-back-to-normal", help="Clear the back-to-normal day (open)."),
    clear_site: bool = typer.Option(False, "--clear-site", help="Clear the body site."),
    clear_onset: bool = typer.Option(False, "--clear-onset", help="Clear the onset."),
    clear_dates_from: bool = typer.Option(False, "--clear-dates-from", help="Clear where the dates came from."),
    clear_note: bool = typer.Option(False, "--clear-note", help="Clear the note."),
) -> None:
    """Change the options given on one episode: GET it, then PUT it back with every input field."""
    changes: dict[str, Any] = {
        field: value
        for field, value in (
            ("first_day", first_day),
            ("rebuild_start", rebuild_start),
            ("back_to_normal", back_to_normal),
            ("cause", cause),
            ("body_site", site),
            ("onset", onset),
            ("dates_from", dates_from),
            ("note", note),
        )
        if value is not None
    }
    clears = (
        ("rebuild_start", "--rebuild-start", "--clear-rebuild-start", clear_rebuild_start),
        ("back_to_normal", "--back-to-normal", "--clear-back-to-normal", clear_back_to_normal),
        ("body_site", "--site", "--clear-site", clear_site),
        ("onset", "--onset", "--clear-onset", clear_onset),
        ("dates_from", "--dates-from", "--clear-dates-from", clear_dates_from),
        ("note", "--note", "--clear-note", clear_note),
    )
    for field, value_flag, clear_flag, cleared in clears:
        if not cleared:
            continue
        if field in changes:
            raise typer.BadParameter(f"{value_flag} and {clear_flag} were both given", param_hint=clear_flag)
        changes[field] = None
    if not changes:
        raise typer.BadParameter("give at least one option to change or clear", param_hint="options")

    cfg = config.load_config()
    read = _episode_body(
        _send(cfg.api_url, lambda: get_episode(cfg.api_url, episode_id), describe=_detail)
    )
    body = {field: read[field] for field in INPUT_FIELDS}
    body.update(changes)
    resp = _send(cfg.api_url, lambda: replace_episode(cfg.api_url, episode_id, body), describe=_detail)
    stored = _episode_body(resp)
    changed = [
        f"{field} {_shown(field, read[field])} -> {_shown(field, stored[field])}"
        for field in INPUT_FIELDS
        if read[field] != stored[field]
    ]
    _write_utf8(f"Updated episode {episode_id}: {'; '.join(changed) if changed else 'no field changed'}")
    _write_utf8(_episode_line(stored))


def delete(
    episode_id: int = typer.Argument(..., help="The episode id `runcoach episodes list` shows."),
) -> None:
    """Delete one episode via DELETE /episodes/{id} and print what was removed."""
    cfg = config.load_config()
    read = _episode_body(
        _send(cfg.api_url, lambda: get_episode(cfg.api_url, episode_id), describe=_detail)
    )
    _send(cfg.api_url, lambda: delete_episode(cfg.api_url, episode_id), expected=(204,), describe=_detail)
    _write_utf8(f"Removed episode {_episode_line(read)}")


NOTES_NOT_READ = (
    "Run notes not read: no Strava rows are stored. Run notes come from `runcoach import` "
    "of the Strava export."
)


def _object(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"{what} is not a JSON object")
    return value


def _list(value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{what} is not a JSON list")
    return value


def _candidate_lines(candidate: Any) -> list[str]:
    """One candidate as its ``Candidate <first> to <last>`` line, then a ``note`` line per hit and
    a ``run gap`` line per gap, or raise ``KeyError``/``TypeError``."""
    candidate = _object(candidate, "a candidate")
    lines = [f"Candidate {candidate['first_day']} to {candidate['last_day']}"]
    for note in _list(candidate["notes"], "a candidate's notes"):
        note = _object(note, "a note hit")
        matched = ", ".join(str(word) for word in _list(note["matched"], "a note's matched words"))
        excerpt = json.dumps(note["excerpt"], ensure_ascii=False)
        lines.append(f"  note {note['date']} (activity {note['activity_id']}): {matched}; {excerpt}")
    for gap in _list(candidate["run_gaps"], "a candidate's run gaps"):
        gap = _object(gap, "a run gap")
        lines.append(f"  run gap {gap['first_day']} to {gap['last_day']}: {gap['days']} days")
    return lines


def suggest(
    since: str | None = typer.Option(
        None, "--since", help="YYYY-MM-DD: only the candidates whose last day is on or after it."
    ),
) -> None:
    """Print the suggested breakdown spans from GET /episodes/suggestions: run-note hits and run gaps."""
    cfg = config.load_config()
    resp = _send(cfg.api_url, lambda: suggest_episodes(cfg.api_url, since), describe=_detail)
    try:
        body = _object(resp.json(), "the response")
        notes_read = body["notes_read"]
        if not isinstance(notes_read, bool):
            raise TypeError("notes_read is not true or false")
        lines = [] if notes_read else [NOTES_NOT_READ]
        candidates = _list(body["candidates"], "the candidates")
        for candidate in candidates:
            lines.extend(_candidate_lines(candidate))
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise _unparseable(exc) from None
    if not candidates:
        lines.append("No suggested episodes.")
    _write_utf8("\n".join(lines))


episodes_app.command(name="add")(add)
episodes_app.command(name="list")(list_)
episodes_app.command(name="edit")(edit)
episodes_app.command(name="delete")(delete)
episodes_app.command(name="suggest")(suggest)
