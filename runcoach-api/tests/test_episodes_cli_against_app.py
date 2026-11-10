"""``runcoach episodes add|list|edit|delete|suggest`` against the served app (F035 AC8 and AC9, the
against-the-app half).

The commands run through Typer's ``CliRunner`` on the harness in ``tests/support/against_app.py``:
``runcoach_cli.api_client.client`` is a ``TestClient(app)``, so the ``/episodes`` routes answer on
the isolated store (the autouse ``isolated_data_dir``). The harness fixes only the CLI's today; the
API's clock is frozen separately through ``main._utcnow``, at 2026-11-08 in the test zone (UTC). The
autouse ``_no_network`` refuses every socket connection off the loopback. What each command prints
is compared with the episode read back from ``GET /episodes/{id}`` after it ran.
"""

from __future__ import annotations

import importlib.util
import socket
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from runcoach_api import db
from runcoach_api import main as main_module
from runcoach_api.config import AppConfig

HERE = Path(__file__).parent


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


against_app = _load_by_path("against_app", HERE / "support" / "against_app.py")

cli_against_app = against_app.cli_against_app
_run = against_app._run

NOW = datetime(2026, 11, 8, 12, 0, 0, tzinfo=UTC)

# AC9's command line, verbatim.
AC9_ADD = [
    "episodes",
    "add",
    "--first-day",
    "2021-09-18",
    "--rebuild-start",
    "2021-11-06",
    "--cause",
    "load_injury",
    "--site",
    "calf_achilles",
    "--onset",
    "stopped",
    "--dates-from",
    "notes",
    "--note",
    "calf",
]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Refuse every socket connection to an address off the loopback."""
    seen: list[Any] = []
    real_connect = socket.socket.connect
    loopback = {"127.0.0.1", "::1", "localhost"}

    def connect(self: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else address
        if host not in loopback:
            seen.append(address)
            raise OSError(f"network blocked in tests: {address!r}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    return seen


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "_utcnow", lambda: NOW)


def _served(client, episode_id: int) -> dict[str, Any]:
    resp = client.get(f"/episodes/{episode_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_add_list_edit_clear_delete_against_the_app(cli_against_app) -> None:
    client = cli_against_app

    added = _run(*AC9_ADD)
    assert added.exit_code == 0, added.output
    [episode] = client.get("/episodes").json()["episodes"]
    episode_id = episode["episode_id"]
    assert {k: episode[k] for k in ("first_day", "rebuild_start", "back_to_normal", "cause", "body_site", "onset", "dates_from", "note")} == {
        "first_day": "2021-09-18",
        "rebuild_start": "2021-11-06",
        "back_to_normal": None,
        "cause": "load_injury",
        "body_site": "calf_achilles",
        "onset": "stopped",
        "dates_from": "notes",
        "note": "calf",
    }
    line = (
        f"{episode_id}: 2021-09-18 to open; rebuild 2021-11-06; load_injury; site calf_achilles; "
        'onset stopped; dates from notes; note "calf"'
    )
    assert added.output.strip() == f"Added episode {line}"

    listed = _run("episodes", "list")
    assert listed.exit_code == 0, listed.output
    assert listed.output.splitlines() == [line]

    edited = _run("episodes", "edit", str(episode_id), "--back-to-normal", "2021-12-19")
    assert edited.exit_code == 0, edited.output
    after_edit = _served(client, episode_id)
    assert after_edit["back_to_normal"] == "2021-12-19"
    assert {k: after_edit[k] for k in episode if k not in ("back_to_normal", "updated_at")} == {
        k: episode[k] for k in episode if k not in ("back_to_normal", "updated_at")
    }
    assert edited.output.splitlines() == [
        f"Updated episode {episode_id}: back_to_normal open -> 2021-12-19",
        line.replace("to open", "to 2021-12-19"),
    ]

    cleared = _run("episodes", "edit", str(episode_id), "--clear-rebuild-start")
    assert cleared.exit_code == 0, cleared.output
    after_clear = _served(client, episode_id)
    assert after_clear["rebuild_start"] is None
    assert after_clear["back_to_normal"] == "2021-12-19"
    assert after_clear["note"] == "calf"
    assert cleared.output.splitlines()[0] == f"Updated episode {episode_id}: rebuild_start 2021-11-06 -> none"

    note_cleared = _run("episodes", "edit", str(episode_id), "--clear-note")
    assert note_cleared.exit_code == 0, note_cleared.output
    assert _served(client, episode_id)["note"] == ""

    before_both = _served(client, episode_id)
    both = _run("episodes", "edit", str(episode_id), "--site", "knee", "--clear-site")
    assert both.exit_code == 2, both.output
    assert _served(client, episode_id) == before_both
    assert before_both["body_site"] == "calf_achilles"

    refused = _run("episodes", "edit", str(episode_id), "--back-to-normal", "2021-11-01", "--rebuild-start", "2021-11-06")
    assert refused.exit_code == 1, refused.output
    assert "API returned 422" in refused.output
    assert "body.back_to_normal: Value error, back_to_normal 2021-11-01 is before rebuild_start 2021-11-06" in refused.output
    assert _served(client, episode_id)["back_to_normal"] == "2021-12-19"

    future = _run("episodes", "add", "--first-day", "2026-11-09", "--cause", "illness")
    assert future.exit_code == 1, future.output
    assert "body.first_day: Value error, first_day 2026-11-09 is after today 2026-11-08 in UTC" in future.output
    assert len(client.get("/episodes").json()["episodes"]) == 1

    removed = _run("episodes", "delete", str(episode_id))
    assert removed.exit_code == 0, removed.output
    assert removed.output.strip().startswith(f"Removed episode {episode_id}: 2021-09-18 to 2021-12-19; rebuild none;")
    assert client.get("/episodes").json()["episodes"] == []

    gone = _run("episodes", "delete", str(episode_id))
    assert gone.exit_code == 1, gone.output
    assert f"episode {episode_id} not found" in gone.output

    empty = _run("episodes", "list")
    assert empty.exit_code == 0, empty.output
    assert empty.output.strip() == "No episodes."


# --- suggest: reference section 6's fixtures, seeded through ``tests/support/episode_fixtures.py``

episode_fixtures = _load_by_path("episode_fixtures", HERE / "support" / "episode_fixtures.py")

IMPORT_LINE = (
    "Run notes not read: no Strava rows are stored. Run notes come from `runcoach import` "
    "of the Strava export."
)


@pytest.fixture
def fixture_zone(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The isolated store's config with the fixtures' ``athlete_timezone`` (America/Vancouver):
    every fixture start is 17:00 local, the next UTC day, so a UTC zone would date each one late."""
    zoned = AppConfig(
        host="127.0.0.1",
        port=8000,
        data_dir=isolated_data_dir,
        resting_hrv_profile_names=[],
        threshold_workout_names=[],
        athlete_timezone=episode_fixtures.ZONE_NAME,
    )
    monkeypatch.setattr(db.config_module, "load_config", lambda *a, **k: zoned)
    db._load_config_cached.cache_clear()


def _seed(seeder) -> None:
    conn = db.get_connection()
    try:
        seeder(conn)
    finally:
        conn.close()


def test_suggest_since_2021_01_01_against_the_app(fixture_zone, cli_against_app) -> None:
    """AC9's ``suggest --since 2021-01-01`` on fixture A: the three candidates of AC6 with their
    hits, matched words, excerpts and the 36-day run gap, and no import line (9 Strava rows)."""
    _seed(episode_fixtures.fixture_a)

    result = _run("episodes", "suggest", "--since", "2021-01-01")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Candidate 2021-08-01 to 2021-08-01",
        '  note 2021-08-01 (activity 101): flu; "Still getting over the flu |  | "',
        "Candidate 2021-09-18 to 2021-11-06",
        '  note 2021-09-18 (activity 102): calf; "Morning Run | Cut short by tight calf | "',
        '  note 2021-09-22 (activity 103): calf; "Morning Run |  | Calf still way too tight"',
        '  note 2021-10-01 (activity 104): calf, sore; "Calf is still tight and sore |  | "',
        '  note 2021-11-06 (activity 106): calf; "Walk Run #2, calf tightened up |  | "',
        "  run gap 2021-10-01 to 2021-11-06: 36 days",
        "Candidate 2021-11-27 to 2021-12-04",
        '  note 2021-11-27 (activity 107): calf; "Calf tightened up half way |  | "',
        '  note 2021-12-04 (activity 108): sore; "Callaghan has a sore paw |  | "',
    ]

    later = _run("episodes", "suggest", "--since", "2021-12-05")
    assert later.exit_code == 0, later.output
    assert later.output.strip() == "No suggested episodes."

    refused = _run("episodes", "suggest", "--since", "2021-9-1")
    assert refused.exit_code == 1, refused.output
    assert "API returned 422: query.since: " in refused.output
    assert "Candidate" not in refused.output


def test_suggest_against_the_app_with_no_strava_rows(fixture_zone, cli_against_app) -> None:
    """AC8 on fixture C: one candidate with the 31-day run gap, and exactly one line saying run
    notes come from ``runcoach import`` of the Strava export."""
    _seed(episode_fixtures.fixture_c)
    served = cli_against_app.get("/episodes/suggestions").json()
    assert (served["strava_rows"], served["notes_read"]) == (0, False)

    result = _run("episodes", "suggest")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines == [
        IMPORT_LINE,
        "Candidate 2026-01-18 to 2026-02-18",
        "  run gap 2026-01-18 to 2026-02-18: 31 days",
    ]
    assert sum("runcoach import" in line for line in lines) == 1
