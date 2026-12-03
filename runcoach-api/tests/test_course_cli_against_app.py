"""``runcoach course`` and the course forms of ``runcoach goal`` against the served app (F042 AC7,
the against-the-app half).

The commands run through Typer's ``CliRunner`` on the harness in ``tests/support/against_app.py``:
``runcoach_cli.api_client.client`` is a ``TestClient(app)``, so ``GET /sessions?on=``,
``POST /courses/from-run``, ``GET /courses``, ``PUT /goal``, ``PUT``/``DELETE /goal/course`` and
``GET /goal`` are answered by the real routes on the isolated store (the autouse
``isolated_data_dir``). The store is served under ``athlete_timezone`` America/Vancouver
(``goal_seed._install_zone``), where a run at 23:30 local is the next day in UTC, so a local-day
lookup and a UTC-day lookup find different runs. Runs are ``goal_seed._store``'s flat constant-speed
sessions (fully graded); the races are reference section 8's E2, tagged and loaded by
``goal_seed._races``. The clock is frozen through ``main._utcnow``; ``_no_network`` refuses every
socket connection off the loopback. The course line is compared with one formatted here from the
served body with the ``decimal`` module's half-up rounding, not with the CLI's helpers.
"""

from __future__ import annotations

import importlib.util
import socket
import sys
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from runcoach_api import main as main_module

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
seed = _load_by_path("goal_seed", HERE / "support" / "goal_seed.py")

cli_against_app = against_app.cli_against_app
_run = against_app._run
NOW: datetime = seed.NOW
HALF_M: float = seed.HALF_M

ZONE = "America/Vancouver"
RACE_DATE = "2027-04-11"
# 23:30 on 2026-06-06 in Vancouver (PDT, UTC-7) is 06:30 on 2026-06-07 in UTC.
LATE_RUN = datetime(2026, 6, 7, 6, 30, tzinfo=UTC)
# 08:00 on 2026-06-07 in Vancouver.
MORNING_RUN = datetime(2026, 6, 7, 15, 0, tzinfo=UTC)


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


def _whole(value: float) -> int:
    return int(Decimal(repr(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _pct(fraction: float, signed: bool = True) -> str:
    tenths = int(Decimal(repr(abs(fraction) * 1000)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if tenths == 0:
        return "0.0 %"
    sign = "-" if fraction < 0 else "+"
    return f"{sign if signed else ''}{tenths / 10:.1f} %"


def _signed_mss(seconds: float) -> str:
    total = _whole(abs(seconds))
    if total == 0:
        return "0:00"
    return f"{'-' if seconds < 0 else '+'}{total // 60}:{total % 60:02d}"


def _course_line(course: dict[str, Any]) -> str:
    """Reference section 5's course line, formatted from the served ``target.course``."""
    clamped = "" if _pct(course["clamped_fraction"], signed=False) == "0.0 %" else f", clamped {_pct(course['clamped_fraction'], signed=False)}"
    return (
        f"Course {course['name']} ({course['source']}): {course['length_m'] / 1000:.2f} km, "
        f"stretched {_pct(course['stretch'])} to the race distance, climb {_whole(course['climb_m'])} m, "
        f"descent {_whole(course['descent_m'])} m, net {_whole(course['net_elevation_m'])} m, "
        f"interpolated {_pct(course['interpolated_fraction'], signed=False)}{clamped}, "
        f"hills add {_signed_mss(course['hills_add_s'])} ({_pct(course['hills_add_fraction'])})"
    )


def _seed(client: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """The Vancouver zone, the late and the morning run (untagged, stored first so the races' load
    planting gives them a load too), then E2's four races."""
    seed._install_zone(isolated_data_dir, monkeypatch, ZONE)
    late = seed._store(LATE_RUN, 21000.0, 5600.0, name="Late half")
    morning = seed._store(MORNING_RUN, 21200.0, 5650.0, name="Morning half")
    seed._races(client, *seed.E2)
    return late, morning


def test_course_add_run_late_evening_against_app(
    cli_against_app: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch, _no_network: list[Any]
) -> None:
    """A run at 23:30 Vancouver time, the next day in UTC, is found by ``course add --run`` on its
    local date by the route and by the CLI; the morning run of the next local day is found on that
    date alone (a UTC-day lookup would find both there and none on the first). A day with no run
    prints "no run on DATE" and stores nothing; ``runcoach course`` lists both, newest first."""
    client = cli_against_app
    late, morning = _seed(client, isolated_data_dir, monkeypatch)

    on_day = client.get("/sessions", params={"on": "2026-06-06"}).json()["items"]
    assert [row["session_id"] for row in on_day] == [late], on_day

    result = _run("course", "add", "--run", "2026-06-06")
    assert result.exit_code == 0, result.output
    [stored] = client.get("/courses").json()
    print(f"  served course {stored}")
    assert stored["source"] == "run" and stored["source_session_id"] == late and stored["name"] == "2026-06-06 Late half"
    assert result.stdout.splitlines()[0].startswith(f"Added course {stored['id']}  2026-06-06 Late half (run): 21.00 km, ")

    # A minute later, so "newest first" is decided by created_at and not by the random id that
    # breaks a tie.
    monkeypatch.setattr(main_module, "_utcnow", lambda: NOW + timedelta(minutes=1))
    result = _run("course", "add", "--run", "2026-06-07", "--name", "Morning")
    assert result.exit_code == 0, result.output
    courses = client.get("/courses").json()
    assert [c["source_session_id"] for c in courses] == [morning, late], courses
    assert courses[0]["name"] == "Morning"

    result = _run("course", "add", "--run", "2026-06-08")
    assert result.exit_code == 1, result.output
    assert "no run on 2026-06-08" in result.stderr
    assert len(client.get("/courses").json()) == 2

    listed = _run("course")
    assert listed.exit_code == 0, listed.output
    assert [line.split("  ")[0] for line in listed.stdout.splitlines()] == [c["id"] for c in courses]
    # The run course added with no name lists under the run's local date (2026-06-06, not the UTC
    # day 2026-06-07) and its name; the named one under the name given.
    assert listed.stdout.splitlines()[1].startswith(f"{stored['id']}  2026-06-06 Late half (run): 21.00 km, ")
    assert listed.stdout.splitlines()[0].startswith(f"{courses[0]['id']}  Morning (run): ")
    assert _no_network == []


def test_goal_course_kept_and_dropped_against_app(
    cli_against_app: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch, _no_network: list[Any]
) -> None:
    """``goal course --run DATE`` adds the run course and attaches it; ``runcoach goal`` prints the
    served course line; a re-set with only the time changed says "course kept", one with a new date
    "course dropped" and the goal is flat again; ``goal course --clear`` detaches."""
    client = cli_against_app
    late, _morning = _seed(client, isolated_data_dir, monkeypatch)

    result = _run("goal", "set", "half", "--date", RACE_DATE, "--time", "1:31:40")
    assert result.exit_code == 0, result.output
    result = _run("goal", "course", "--run", "2026-06-06")
    assert result.exit_code == 0, result.output
    body = client.get("/goal").json()
    course = body["target"]["course"]
    print(f"  served course {course}")
    assert course is not None and course["name"] == "2026-06-06 Late half"
    assert body["target"]["assumptions"][0] == "hills_by_grade_only"
    shown = _run("goal")
    assert shown.exit_code == 0, shown.output
    assert shown.stdout.splitlines()[1] == _course_line(course)

    kept = _run("goal", "set", "half", "--date", RACE_DATE, "--time", "1:32:00")
    assert kept.exit_code == 0, kept.output
    assert kept.stdout.splitlines()[-1] == "course kept: 2026-06-06 Late half"
    assert client.get("/goal").json()["target"]["course"]["course_id"] == course["course_id"]

    dropped = _run("goal", "set", "half", "--date", "2027-05-02", "--time", "1:32:00")
    assert dropped.exit_code == 0, dropped.output
    assert dropped.stdout.splitlines()[-1] == "course dropped: 2026-06-06 Late half (a different race)"
    assert client.get("/goal").json()["target"]["course"] is None

    attached = _run("goal", "course", "--course-id", course["course_id"])
    assert attached.exit_code == 0, attached.output
    assert attached.stdout.splitlines()[1].startswith("Course 2026-06-06 Late half (run): ")
    cleared = _run("goal", "course", "--clear")
    assert cleared.exit_code == 0, cleared.output
    assert not cleared.stdout.splitlines()[1].startswith("Course ")
    assert client.get("/goal").json()["target"]["course"] is None
    assert late in {c["source_session_id"] for c in client.get("/courses").json()}
    assert _no_network == []


def test_goal_set_prints_the_dated_course_name(
    cli_against_app: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch, _no_network: list[Any]
) -> None:
    """A run course attached with ``goal course --run DATE`` and no name carries the run's local
    date; a ``goal set`` re-set of the same race date and distance names it so on its last line."""
    client = cli_against_app
    _seed(client, isolated_data_dir, monkeypatch)

    result = _run("goal", "set", "half", "--date", RACE_DATE, "--time", "1:31:40")
    assert result.exit_code == 0, result.output
    result = _run("goal", "course", "--run", "2026-06-06")
    assert result.exit_code == 0, result.output
    assert client.get("/goal").json()["target"]["course"]["name"] == "2026-06-06 Late half"

    kept = _run("goal", "set", "half", "--date", RACE_DATE, "--time", "1:32:00")
    print(f"  {kept.stdout.splitlines()[-1]!r}")
    assert kept.exit_code == 0, kept.output
    assert kept.stdout.splitlines()[-1] == "course kept: 2026-06-06 Late half"
    assert _no_network == []
