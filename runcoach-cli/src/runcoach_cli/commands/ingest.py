"""``runcoach ingest`` -- upload a FIT file to the API and render the result.

Loads config (T008's guard), calls the API client's upload_fit (T018), and
prints the returned session_id / quality_flags as human-readable text (with the
replaced session's id when the API names one), or ``Skipped: <reason>`` when the
API's 200 says the file stored nothing. A 200 for a watch's all-day file whose
daily resting heart rate the API read prints
``Resting HR: N days (stored S, updated U, unchanged C)``: the days of the reply
and what the store did for each, read as ``runcoach sync`` reads the same reply
(``sync._day_changes``); a reply whose days cannot be read prints an error line
and exits 1. The line prints no day and no figure. This
command does no FIT-parsing or format validation itself -- that boundary
belongs to the API (POST /sessions).
"""

from pathlib import Path

import typer

from runcoach_cli import config
from runcoach_cli.api_client import ApiUnreachableError, upload_fit
from runcoach_cli.commands.sessions import _printable
from runcoach_cli.commands.sync import DAY_CHANGES, _day_changes

# The one line of an all-day file whose daily resting heart rate the API read: counts only.
RESTING_HR_LINE = "Resting HR: {days} days (stored {stored}, updated {updated}, unchanged {unchanged})"


def ingest(
    path: Path = typer.Argument(..., exists=True),
    resting_capture: bool = typer.Option(
        False,
        "--resting-capture",
        help=(
            "Declare this file a resting-HRV capture, overriding the "
            "resting_hrv_profile_names config for this upload only. For a "
            "capture recorded on an activity profile that is not configured "
            "-- a one-off, or a historical file. An HRV_STATUS file (an "
            "overnight HRV summary) holds no capture: an HRV_STATUS file sent "
            "with it is refused (422)."
        ),
    ),
) -> None:
    """Upload the FIT file at PATH to the configured API's /sessions endpoint."""
    cfg = config.load_config()  # T008's guard -- exits before this point if config is missing

    try:
        resp = upload_fit(cfg.api_url, path, resting_capture=resting_capture)
    except ApiUnreachableError:
        typer.echo(
            f"Error: could not reach API at {cfg.api_url}. "
            f"Is it running? Start it with `runcoach-api`.",
            err=True,
        )
        raise typer.Exit(code=1) from None

    if resp.status_code not in (200, 201):
        typer.echo(f"Error: API returned {resp.status_code}: {_printable(resp.text)}", err=True)
        raise typer.Exit(code=1)

    body = resp.json()
    if resp.status_code == 200 and body.get("resting_hr") is True:
        # A watch's all-day file whose daily resting heart rate the API read: no session was
        # stored, so the body names none. Its days are read by the rule ``runcoach sync`` reads
        # the same reply by; a reply that rule cannot read is reported, never counted in part.
        changes, problem = _day_changes(body)
        if problem:
            typer.echo(_printable(f"Error: API returned 200 for daily resting HR {problem}"), err=True)
            raise typer.Exit(code=1)
        stored, updated, unchanged = (changes.count(change) for change in DAY_CHANGES)
        typer.echo(
            RESTING_HR_LINE.format(days=len(changes), stored=stored, updated=updated, unchanged=unchanged)
        )
        return
    if body.get("skipped"):
        # A file that stored nothing. Every reason prints the same way, so a reason the
        # CLI does not know by name still prints, with control characters as ?.
        typer.echo(f"Skipped: {_printable(str(body.get('reason', 'unknown')))}")
        return

    flags = _printable(", ".join(body.get("quality_flags", []))) or "none"
    line = f"Ingested as session {_printable(str(body['session_id']))} (quality flags: {flags})"
    replaced = body.get("replaced_session_id")
    if replaced:
        line += f"; replaces {_printable(str(replaced))}"
    typer.echo(line)
