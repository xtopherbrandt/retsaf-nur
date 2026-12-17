"""``runcoach paces`` and ``GET /paces`` against the served app: the race the paces rest on and Garmin
Coach's latest target beside each type (F044 AC-8 and AC-9).

The CLI runs through Typer's ``CliRunner`` on the harness in ``tests/support/against_app.py``:
``runcoach_cli.api_client.client`` is a ``TestClient(app)``, so ``runcoach paces`` is answered by
the real route on the isolated store (the autouse ``isolated_data_dir``), seeded by
``support/paces_seed.py``: the half of 2026-11-29 (20 786.39 m in 5496.5 s, so 1:31:36 truncated)
and the Garmin Coach sessions of AC-9, a Tempo Run stored at 2026-11-13T00:59Z (the local day
2026-11-12 in America/Vancouver) whose first active step is 4:05-4:18/km and a Speed Repeats of
2026-10-16 whose active steps are 3:47-3:59 then 3:09-3:22, with no hill workout. Garmin values are
compared with ``1000 / target`` typed in from F044's Technical Notes (the fast end is
``1000 / high``); the CLI's lines are matched with the demo's patterns, the type first and the
Garmin column last.
"""

from __future__ import annotations

import importlib.util
import re
import socket
import sys
from pathlib import Path
from typing import Any

import pytest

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
seed = _load_by_path("paces_seed", HERE / "support" / "paces_seed.py")

cli_against_app = against_app.cli_against_app
_run = against_app._run
TOL = 0.001
REST_LINE = "rests on: Half 2026-11-29, 1:31:36"
TEMPO_LINE = re.compile(r"^ *tempo .*4:05-4:18 Tempo Run 2026-11-12 *$")
SPEED_LINE = re.compile(r"^ *speed .*3:09-3:22 Speed Repeats 2026-10-16 *$")
HILL_LINE = re.compile(r"^ *hill_repeats .* - *$")
TEMPO_EMPTY_LINE = re.compile(r"^ *tempo .* - *$")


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


@pytest.fixture
def client(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch, cli_against_app):
    seed.install(isolated_data_dir, monkeypatch)
    seed.garmin_workouts()
    seed.races(cli_against_app, seed.HALF)
    return cli_against_app


def _lines(*args: str) -> list[str]:
    result = _run(*args)
    assert result.exit_code == 0, result.output
    return result.output.splitlines()


def _row_line(lines: list[str], row_type: str) -> str:
    found = [line for line in lines if re.match(rf"^ *{row_type} ", line)]
    assert len(found) == 1, (row_type, lines)
    return found[0]


def _garmin(row: dict, target: tuple[float, float], day: str, name: str) -> None:
    garmin = row["garmin"]
    assert garmin is not None, row
    assert abs(garmin["low_s_per_km"] - 1000.0 / target[1]) <= TOL, garmin
    assert abs(garmin["high_s_per_km"] - 1000.0 / target[0]) <= TOL, garmin
    assert garmin["date"] == day and garmin["workout_name"] == name, garmin


def test_ac8_source_race_shown(client) -> None:
    # AC-8: each anchor names its source race (date, distance, time) and label; the CLI prints
    # "rests on: Half 2026-11-29, 1:31:36" above the table.
    body = seed.paces(client)
    anchors = seed.anchors(body)
    for name, label in (("threshold_pace", "medium"), ("race_line", "low")):
        anchor = anchors[name]
        print(anchor)
        assert anchor["confidence"] == label, anchor
        source = anchor["source_race"]
        assert source is not None and source["date"] == "2026-11-29", anchor
        assert abs(source["distance_m"] - seed.HALF_M) <= 0.5, anchor
        assert abs(source["time_s"] - seed.HALF_S) <= 0.01, anchor
    lines = _lines("paces")
    assert REST_LINE in lines, lines
    rest_at = lines.index(REST_LINE)
    first_row = min(lines.index(_row_line(lines, t)) for t in seed.oracle.TYPES)
    assert rest_at < first_row, lines


def test_ac8_rests_on_line_with_a_target_time_goal(client) -> None:
    # AC-8: with a target-time goal set, the goal anchor names no race and the CLI still prints
    # the race line's half as the race the paces rest on.
    seed.put_goal(client, 10000.0, "2027-04-11", 2400.0)
    assert seed.anchors(seed.paces(client))["goal_race_pace"]["source_race"] is None
    lines = _lines("paces")
    assert lines.count(REST_LINE) == 1, lines


def test_ac9_garmin_beside_display_only(client) -> None:
    # AC-9: the tempo row carries the latest Tempo Run's first active step, dated by the local day;
    # the hill row none; every computed field is identical with every Garmin target removed.
    body = seed.paces(client)
    by_type = seed.rows(body)
    print(by_type["tempo"]["garmin"], by_type["hill_repeats"]["garmin"])
    _garmin(by_type["tempo"], seed.TEMPO_FIRST, "2026-11-12", "Tempo Run")
    assert by_type["hill_repeats"]["garmin"] is None
    lines = _lines("paces")
    assert TEMPO_LINE.match(_row_line(lines, "tempo")), lines
    assert HILL_LINE.match(_row_line(lines, "hill_repeats")), lines

    assert seed.delete_workout_steps() > 0
    bare = seed.paces(client)
    assert all(row["garmin"] is None for row in bare["types"]), bare["types"]

    def computed(response: dict) -> dict:
        return {
            **response,
            "types": [{k: v for k, v in row.items() if k != "garmin"} for row in response["types"]],
        }

    assert computed(bare) == computed(body), "AC-9 a computed field moved with the Garmin targets"
    lines = _lines("paces")
    assert TEMPO_EMPTY_LINE.match(_row_line(lines, "tempo")), lines


def test_ac9_speed_garmin_fastest_step(client) -> None:
    # AC-9 (ruling 2): the speed row shows the Speed Repeats' FASTEST active step, 3:09-3:22.
    row = seed.rows(seed.paces(client))["speed"]
    print(row["garmin"])
    _garmin(row, seed.SPEED_FASTEST, "2026-10-16", "Speed Repeats")
    lines = _lines("paces")
    assert SPEED_LINE.match(_row_line(lines, "speed")), lines
