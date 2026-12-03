"""``runcoach state`` against the served app, not a hand-written body (F026 AC5 and F027 AC6, the
CLI halves).

``runcoach state`` runs through Typer's ``CliRunner`` on the harness in
``tests/support/against_app.py``: ``runcoach_cli.api_client.client`` is a ``TestClient(app)``, so
``GET /state`` is answered by the real route on the isolated store (the autouse
``isolated_data_dir``). ``state`` never imports the Garmin library and reads no token; the autouse
``_no_network`` below refuses every socket connection off the loopback and every ``curl_cffi`` entry
point anyway. The clock is frozen through ``main._utcnow``.

The file, by its row in ``fixtures/README.md``'s provenance table:

| file | kind | notes | mode | devices | positions | run proof |
|---|---|---|---|---|---|---|
| sample_run | real run | | 1 Hz | FR945 LTE; HRM-Pro Plus | yes | yes |
| hilly_run_8k_fr945 | real run | Smart selected, watch wrote 1 Hz; positions stripped | 1 Hz, 82 s pause | FR945 LTE; HRM-Pro Plus | no | yes |

``sample_run.fit`` is a structured workout: uploaded with ``POST /sessions`` its laps and workout
steps are stored, laps 1-7 name work steps 1 and 2 (one block) and their ``timer_s`` sum to
2100 s, written by hand from the file in ``test_threshold_workout_qualifying.py``. Tagged
``threshold_workout`` through ``PUT /race-tags``, it qualifies; since F043 a workout only confirms
the threshold a race set, so it is read as the estimate's confirmation. Both reps count
because their GAP paces sit at a 1.0992 ratio, inside the 1.10 band by under a percent; this
file pins the served shape, never the band.

Both files' ``workout`` message names the workout ``Easy Run`` (read from the files with
``fitdecode``), so declaring ``threshold_workout_names = ["Easy Run"]`` admits the tagged
``sample_run`` by tag and name and the untagged ``hilly_run_8k_fr945`` by name alone, and
``runcoach state`` shows each admission after the date.

Neither file is tagged a race, so the served ``riegel_exponent`` entry is the population default
with no race used and the endurance exponent block is two lines. ``test_cli_prints_b_from_the_real_app``
stores three synthetic flat races instead (as ``test_riegel_b_route.py`` stores them: ``db.persist``
with 1 Hz records, so F013's GAP pace is the pace run), the F029 reference section 4 set A, B, C
(5,000 m in 1,200 s, 10,000 m in 2,520 s, 21,100 m in 5,600 s), whose b the reference gives as
1.069870 with 80 % 1.068992 to 1.070748.

Every output ends with the critical speed block (F033 reference section 6): with one or two runs
stored it is unavailable for too few stretches and lists them; ``test_state_prints_cs_against_the_app``
stores six flat synthetic runs, one per stretch length, so the served entry has an estimate;
``test_a_held_fit_prints_against_the_app`` tags the 720 s and 1200 s ones Race, so the fit is held
at ``medium`` and the held line of F034 reference section 4 prints.

Then comes the Economy line (F039 reference section 5) and last the Durability line (F040
reference section 5): these stores value none of the last 6 weeks and hold no run of 90 minutes or
more, so every output ends with ``TAIL``; ``test_the_economy_line_against_the_app`` writes saved
response rows for six weeks so the served entry has a level and a check, and
``test_the_durability_line_against_the_app`` writes long runs with saved fades so the durability
entry has a level.
"""

from __future__ import annotations

import importlib.util
import json
import socket
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api import main as main_module
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.metrics import steady_response
from runcoach_api.models import Context, Record, Session

FIXTURES = Path(__file__).parent / "fixtures"
SUPPORT = Path(__file__).parent / "support"

NOW = datetime(2026, 10, 14, 12, 0, tzinfo=UTC)
ACTIVE_S = 2100.0

# F029 reference section 6's lines with no race used (the population default).
RIEGEL_NO_RACES = [
    "Endurance exponent b 1.06 (population default, 80 %: 0.996 to 1.124), low: 0 races in the last 1095 days; "
    "3 are needed",
    "Mark a race as Race in Garmin Connect and run runcoach sync tags --since <its date>",
]

# What every output here but the economy and durability tests' ends with: the Economy line the
# real app serves on these stores, which value none of the last 6 weeks, so the entry is
# too_few_weeks with 0 of 6 weeks (F039 reference section 5), and the Durability line, since they
# hold no run of 90 minutes or more, so the entry is too_few_runs with 0 runs (F040 reference
# section 5). Every assertion on the end of the output compares against it.
TAIL = [
    "Economy: not enough easy-pace running lately (0 of 6 weeks)",
    "Durability: not enough long runs lately (0 in 12 weeks)",
]


def _load_support(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


against_app = _load_support("against_app")
session_loads = _load_support("session_loads")
workouts_read = _load_support("threshold_workouts_read")

# The harness; cli_against_app is a fixture pytest finds here.
cli_against_app = against_app.cli_against_app
_run = against_app._run


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Refuse every socket connection to an address off the loopback (the event loop's own
    socketpair stays allowed) and every ``curl_cffi`` entry point the Garmin library uses."""
    seen: list[Any] = []
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    loopback = {"127.0.0.1", "::1", "localhost"}

    def _host(address: Any) -> Any:
        return address[0] if isinstance(address, tuple) else address

    def connect(self: socket.socket, address: Any) -> Any:
        if _host(address) not in loopback:
            seen.append(address)
            raise OSError(f"network blocked in tests: {address!r}")
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> Any:
        if _host(address) not in loopback:
            seen.append(address)
            raise OSError(f"network blocked in tests: {address!r}")
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    try:
        from curl_cffi import requests as cffi_requests
        from curl_cffi.requests.session import AsyncSession, Session
    except ImportError:
        return seen

    def refuse(*args: object, **kwargs: object) -> None:
        seen.append(kwargs.get("url") or args)
        raise OSError("curl_cffi blocked in tests")

    for name in ("request", "get", "post", "put", "patch", "delete", "head", "options"):
        if hasattr(cffi_requests, name):
            monkeypatch.setattr(cffi_requests, name, refuse)
    monkeypatch.setattr(Session, "request", refuse)
    monkeypatch.setattr(AsyncSession, "request", refuse)
    return seen


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "_utcnow", lambda: NOW)


def _mss(seconds_per_km: float) -> str:
    """``m:ss`` rounded half up, written here rather than taken from the CLI."""
    whole = int(Decimal(repr(seconds_per_km)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return f"{whole // 60}:{whole % 60:02d}"


def _stored(session_id: str) -> tuple[str, dict[str, Any]]:
    conn = sqlite3.connect(Path(db._load_config_cached().data_dir) / db.DB_FILENAME)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT start_time, summary FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    finally:
        conn.close()
    return row["start_time"], json.loads(row["summary"])


def _upload(client: TestClient, name: str) -> tuple[str, datetime, dict[str, Any]]:
    """Upload a fixture; its session id, UTC start and stored summary."""
    uploaded = client.post("/sessions", files={"file": (name, (FIXTURES / name).read_bytes())})
    assert uploaded.status_code == 201, uploaded.text
    session_id = uploaded.json()["session_id"]
    start_time, summary = _stored(session_id)
    return session_id, datetime.fromisoformat(start_time).astimezone(UTC), summary


def _tag_workout(client: TestClient, session_id: str, start: datetime, summary: dict[str, Any]) -> None:
    tagged = client.put(
        "/race-tags",
        json={
            "items": [
                {
                    "connect_activity_id": 24557261242,
                    "start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "distance_m": summary["distance_m"],
                    "duration_s": summary["duration_s"],
                    "tag": "threshold_workout",
                }
            ]
        },
    )
    assert tagged.status_code == 200, tagged.text
    assert [(i["outcome"], i["session_id"]) for i in tagged.json()["items"]] == [("tagged", session_id)]


def _ftp(client: TestClient) -> tuple[dict[str, Any], str]:
    body = client.get("/state").json()
    [det] = [d for d in body["determinants"] if d["name"] == "functional_threshold_pace"]
    print(f"  served timezone {body['timezone']}; efforts {det['efforts']}; excluded {det['excluded']}")
    return det, body["timezone"]


def _cs(client: TestClient) -> dict[str, Any]:
    body = client.get("/state").json()
    [det] = [d for d in body["determinants"] if d["name"] == "critical_speed"]
    print(f"  served critical_speed {det}")
    return det


def test_state_against_the_app_prints_a_workout(cli_against_app: TestClient, _no_network: list[Any]) -> None:
    """With no workout name listed (what ``runcoach-api init`` writes), the tagged ``sample_run`` is
    admitted by its tag alone. Since F043 a workout only confirms the threshold a race set, so a
    tagged race (6,000 m in 30:00, flat, a week before) gives the value: the served entry and the
    printed lines carry the race, and the workout, read after it as the estimate's confirmation,
    keeps its tag admission, counted time and block, and prints no ``Workout used`` line."""
    client = cli_against_app
    workout, start, summary = _upload(client, "sample_run.fit")
    _tag_workout(client, workout, start, summary)
    race_start = (start - timedelta(days=7)).replace(microsecond=0)
    race = _store_race(race_start, 6000.0, 1800)
    tagged = client.put(
        "/race-tags",
        json={
            "items": [
                {
                    "connect_activity_id": 6001,
                    "start_time": race_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "distance_m": 6000.0,
                    "duration_s": 1800.0,
                    "race": True,
                }
            ]
        },
    )
    assert tagged.status_code == 200, tagged.text
    assert [(i["outcome"], i["session_id"]) for i in tagged.json()["items"]] == [("tagged", race)]

    det, zone = _ftp(client)
    [effort] = det["efforts"]
    assert (effort["session_id"], effort["kind"]) == (race, "race") and "active_blocks" not in effort
    assert effort["duration_s"] == 1800.0 and effort["gain"] == 1.0
    assert det["excluded"] == []
    [read] = workouts_read.read(NOW)
    assert (read["session_id"], read["kind"], read["active_blocks"]) == (workout, "threshold_workout", 1)
    assert (read["admitted_by"], read["workout_name"]) == (["tag"], "Easy Run")
    assert read["duration_s"] == pytest.approx(ACTIVE_S, abs=1e-9)
    assert read["gps_degraded_fraction"] == 0.0
    assert read["off_by"] is not None and read["label_before"] is not None
    race_day = race_start.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d")

    result = _run("state")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    print("\n".join(lines))
    assert lines[0].startswith(f"Threshold pace {_mss(det['estimate']['value'])}/km (80 %: ")
    assert lines[0].endswith(f", from 1 race, the last on {race_day}")
    assert lines[1] == (
        f"Race used {race_day}: 0:30:00, GAP {_mss(effort['gap_pace_s_per_km'])}/km, gain 1.00, "
        "degraded GPS 0.0 %, weight 100 %"
    )
    assert lines[2].startswith("Endurance exponent b ")
    assert not any(line.startswith("Workout used") for line in lines)
    assert lines[-len(TAIL):] == TAIL
    assert _no_network == []


def test_runcoach_state_against_the_app_shows_tag_and_name_workouts(
    cli_against_app: TestClient, declared_config, _no_network: list[Any]
) -> None:
    """With ``Easy Run`` listed, the tagged ``sample_run`` is admitted by tag and name and the
    untagged ``hilly_run_8k_fr945`` (2026-09-29) by name alone, its one work rep of 2400 s
    counted. Since F043 workouts set no value: with no race the threshold is unavailable, both
    workouts are read as the estimate's confirmations (none confirms) and no ``Workout used``
    line prints."""
    client = cli_against_app
    declared_config(threshold_workout_names=["Easy Run"])
    workout, start, summary = _upload(client, "sample_run.fit")
    _tag_workout(client, workout, start, summary)
    named, named_start, _summary = _upload(client, "hilly_run_8k_fr945.fit")

    det, zone = _ftp(client)
    assert det["excluded"] == [] and det["efforts"] == []
    assert det["unavailable"] == "no_qualifying_effort"
    [tagged, by_name] = workouts_read.read(NOW)
    assert (tagged["session_id"], tagged["admitted_by"], tagged["workout_name"]) == (workout, ["tag", "name"], "Easy Run")
    assert (by_name["session_id"], by_name["kind"], by_name["admitted_by"], by_name["workout_name"]) == (
        named,
        "threshold_workout",
        ["name"],
        "Easy Run",
    )
    assert (by_name["duration_s"], by_name["active_blocks"], by_name["gps_degraded_fraction"]) == (2400.0, 1, 0.0)
    assert [(w["confirmed"], w["off_by"]) for w in (tagged, by_name)] == [(False, None), (False, None)]
    day = start.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d")
    named_day = named_start.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d")
    # Two runs give two stretches, the longest length taking the faster run at it.
    cs = _cs(client)
    assert cs["unavailable"] == "too_few_stretches"
    assert [(s["length_s"], s["session_id"], s["drop_reason"]) for s in cs["stretches"]] == [
        (720, named, None),
        (1200, workout, None),
    ]
    short, long = cs["stretches"]

    result = _run("state")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0].startswith("Threshold pace unavailable: ")
    assert lines[1:] == [
        *RIEGEL_NO_RACES,
        "Critical speed unavailable: 2 stretches kept; 3 are needed",
        f"Stretch 12:00 at {_mss(short['pace_s_per_km'])}/km, {named_day} Easy Run: kept",
        f"Stretch 20:00 at {_mss(long['pace_s_per_km'])}/km, {day} Easy Run: kept",
    ] + TAIL, result.stdout
    assert _no_network == []


def _store_race(start: datetime, distance_m: float, duration_s: int) -> str:
    """An untagged running session of ``distance_m`` in ``duration_s`` with 1 Hz flat records and a
    saved load of 50."""
    start_time = start.isoformat()
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        sport="running",
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        timer_time_s=float(duration_s),
        quality_flags=[],
        summary={"duration_s": float(duration_s), "distance_m": distance_m},
        context=Context(),
    )
    speed = distance_m / duration_s
    records = [
        Record(t=float(t), distance=t * speed, speed=speed, altitude=100.0, heart_rate=150.0)
        for t in range(duration_s + 1)
    ]
    conn = db.get_connection()
    try:
        db.init_schema(conn)
        db.persist(conn, session, records, [], {})
        session_loads.plant_load(conn, session.session_id, value=50.0)
    finally:
        conn.close()
    return session.session_id


def _whole(value: float) -> str:
    return str(int(Decimal(repr(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP)))


def test_cli_prints_b_from_the_real_app(cli_against_app: TestClient, _no_network: list[Any]) -> None:
    """Three races tagged through ``PUT /race-tags`` at 5, 10 and 21.1 km: the individual b prints
    to three decimals with its interval, then one line per race. The chart starts on the 5K's day,
    so the 5K has no fitness figure and the others no figure 29 days back; the fitness printed is
    the served day-before CTL, rounded half up here."""
    client = cli_against_app
    races = [
        (datetime(2026, 9, 6, 7, 0, tzinfo=UTC), 5000.0, 1200),
        (datetime(2026, 9, 13, 7, 0, tzinfo=UTC), 10000.0, 2520),
        (datetime(2026, 9, 20, 7, 0, tzinfo=UTC), 21100.0, 5600),
    ]
    ids = [_store_race(*race) for race in races]
    tagged = client.put(
        "/race-tags",
        json={
            "items": [
                {
                    "connect_activity_id": 7000 + n,
                    "start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "distance_m": distance,
                    "duration_s": float(duration),
                    "race": True,
                }
                for n, (start, distance, duration) in enumerate(races)
            ]
        },
    )
    assert tagged.status_code == 200, tagged.text
    assert [(i["outcome"], i["session_id"]) for i in tagged.json()["items"]] == [("tagged", s) for s in ids]

    body = client.get("/state").json()
    [riegel] = [d for d in body["determinants"] if d["name"] == "riegel_exponent"]
    print(f"  served riegel_exponent {riegel}")
    assert [e["session_id"] for e in riegel["efforts"]] == ids
    assert riegel["excluded"] == []
    before = [e["fitness_before"] for e in riegel["efforts"]]
    assert before[0] is None and None not in before[1:], before
    assert [e["fitness_drop"] for e in riegel["efforts"]] == [None, None, None]

    result = _run("state")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("Endurance exponent"))
    assert lines[first:] == [
        "Endurance exponent b 1.070 (80 %: 1.069 to 1.071), high, from 3 races in the last 1095 days, 5.0 to 21.1 km",
        "Race in b 2026-09-06: 5.0 km (5.0 km adjusted), 0:20:00, fitness -, weight 1.00, 0.0 % against the line",
        f"Race in b 2026-09-13: 10.0 km (10.0 km adjusted), 0:42:00, fitness {_whole(before[1])} (-), weight 1.00, "
        "0.0 % against the line",
        f"Race in b 2026-09-20: 21.1 km (21.1 km adjusted), 1:33:20, fitness {_whole(before[2])} (-), weight 1.00, "
        "0.0 % against the line",
        # One run per length from the longest down: the 5K at 20:00, the 10K at 12:00, the half at
        # 8:00; flat 1 Hz runs, so each stretch's pace is the run's (240, 252 and 265.4 s/km). The
        # two shorter ones are slower than a longer one, so only the 5K's is kept.
        "Critical speed unavailable: 1 stretch kept; 3 are needed",
        "Stretch 8:00 at 4:25/km, 2026-09-20 unnamed: dropped, a longer stretch was faster (12:00)",
        "Stretch 12:00 at 4:12/km, 2026-09-13 unnamed: dropped, a longer stretch was faster (20:00)",
        "Stretch 20:00 at 4:00/km, 2026-09-06 unnamed: kept",
    ] + TAIL, result.stdout
    assert _no_network == []


def _store_run(start: datetime, distance_m: float, duration_s: int, sport: str = "running", name: str | None = None) -> str:
    """A running (or other) session of ``distance_m`` in ``duration_s`` with 1 Hz flat records, as
    ``_store_race`` stores one, with an optional stored name."""
    start_time = start.isoformat()
    summary: dict[str, Any] = {"duration_s": float(duration_s), "distance_m": distance_m}
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        name=name,
        sport=sport,
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        timer_time_s=float(duration_s),
        quality_flags=[],
        summary=summary,
        context=Context(),
    )
    speed = distance_m / duration_s
    records = [
        Record(t=float(t), distance=t * speed, speed=speed, altitude=100.0, heart_rate=150.0)
        for t in range(duration_s + 1)
    ]
    conn = db.get_connection()
    try:
        db.init_schema(conn)
        db.persist(conn, session, records, [], {})
    finally:
        conn.close()
    return session.session_id


def _away(value: float) -> str:
    """A whole number rounded half away from zero, written here rather than taken from the CLI."""
    return str(int(Decimal(repr(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP)))


def test_state_prints_cs_against_the_app(cli_against_app: TestClient, _no_network: list[Any]) -> None:
    """Six flat 1 Hz runs in the 90 days, each exactly one stretch length long, on the line
    distance = 4.0 m/s * time + 150 m nudged by a few metres (so the interval is not a point): one run
    per length from the longest down takes each run at its own length, every stretch is kept and
    none is tagged, so the served estimate is ``low``. A ride in the window is the one session that
    is not a run. The block prints the served CS, D' and every stretch, in the athlete's zone."""
    lengths_distances = [(120, 635.0), (180, 865.0), (300, 1350.0), (480, 2075.0), (720, 3025.0), (1200, 4950.0)]
    ids = [
        _store_run(datetime(2026, 9, 1 + n, 7, 0, tzinfo=UTC), distance, length, name=f"Effort {length}")
        for n, (length, distance) in enumerate(lengths_distances)
    ]
    ride = _store_run(datetime(2026, 9, 10, 7, 0, tzinfo=UTC), 30000.0, 3600, sport="cycling")

    cs = _cs(cli_against_app)
    assert cs["unavailable"] is None
    assert [(s["length_s"], s["session_id"], s["drop_reason"]) for s in cs["stretches"]] == [
        (length, sid, None) for (length, _d), sid in zip(lengths_distances, ids, strict=True)
    ]
    assert [(e["session_id"], e["reason"]) for e in cs["excluded"]] == [(ride, "not_running")]
    estimate, d_prime = cs["estimate"], cs["d_prime"]
    assert estimate["confidence"] == "low"
    assert cs["d_prime_not_positive"] is False
    zone = ZoneInfo(cli_against_app.get("/state").json()["timezone"])

    result = _run("state")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("Critical speed"))
    stretch_lines = [
        f"Stretch {length // 60}:{length % 60:02d} at {_mss(1000 * length / distance)}/km, "
        f"{datetime(2026, 9, 1 + n, 7, 0, tzinfo=UTC).astimezone(zone):%Y-%m-%d} Effort {length}: kept"
        for n, (length, distance) in enumerate(lengths_distances)
    ]
    assert lines[first:] == [
        (
            f"Critical speed {_mss(estimate['value'])}/km (80 %: {_mss(estimate['interval']['low'])} to "
            f"{_mss(estimate['interval']['high'])}), low"
        ),
        (
            "No short race among the stretches kept: critical speed likely reads slow, as training stretches "
            "are rarely all-out; one short race (30 minutes or less, tagged Race, with its stretch kept) "
            "would raise the label."
        ),
        f"D' {_away(d_prime['value_m'])} m (80 %: {_away(d_prime['low_m'])} to {_away(d_prime['high_m'])} m)",
        *stretch_lines,
        "1 other session in the window is not a run",
    ] + TAIL, result.stdout
    assert _no_network == []


def test_a_held_fit_prints_against_the_app(cli_against_app: TestClient, _no_network: list[Any]) -> None:
    """The six runs of ``test_state_prints_cs_against_the_app`` with the 720 s and 1200 s ones tagged
    Race through ``PUT /race-tags`` (each lasts 30 minutes or less, so each counts as a short race):
    two short races are kept, neither at a stretch of 5 minutes or less, so the app serves ``medium``
    with ``label_held_at_medium`` true, and the command prints F034 reference section 4's line right
    after the CS line. Any slower-than-threshold note and the D' line follow it."""
    lengths_distances = [(120, 635.0), (180, 865.0), (300, 1350.0), (480, 2075.0), (720, 3025.0), (1200, 4950.0)]
    starts = [datetime(2026, 9, 1 + n, 7, 0, tzinfo=UTC) for n in range(len(lengths_distances))]
    ids = [
        _store_run(start, distance, length, name=f"Effort {length}")
        for start, (length, distance) in zip(starts, lengths_distances, strict=True)
    ]
    races = [(starts[n], *lengths_distances[n]) for n in (4, 5)]
    tagged = cli_against_app.put(
        "/race-tags",
        json={
            "items": [
                {
                    "connect_activity_id": 8000 + n,
                    "start_time": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "distance_m": distance,
                    "duration_s": float(length),
                    "race": True,
                }
                for n, (start, length, distance) in enumerate(races)
            ]
        },
    )
    assert tagged.status_code == 200, tagged.text
    assert [(i["outcome"], i["session_id"]) for i in tagged.json()["items"]] == [("tagged", s) for s in ids[4:]]

    body = cli_against_app.get("/state").json()
    [cs] = [d for d in body["determinants"] if d["name"] == "critical_speed"]
    [ftp] = [d for d in body["determinants"] if d["name"] == "functional_threshold_pace"]
    print(f"  served critical_speed {cs}\n  served threshold estimate {ftp['estimate']}")
    assert cs["unavailable"] is None
    assert [(s["length_s"], s["session_id"], s["drop_reason"], s["activity_tag"]) for s in cs["stretches"]] == [
        (length, sid, None, "race" if length in (720, 1200) else None)
        for (length, _d), sid in zip(lengths_distances, ids, strict=True)
    ]
    estimate, d_prime = cs["estimate"], cs["d_prime"]
    assert estimate["confidence"] == "medium"
    assert cs["label_held_at_medium"] is True
    zone = ZoneInfo(body["timezone"])

    # The note, worked here from the served figures: CS slower than threshold pace by 1 s/km or more.
    note = []
    if ftp["estimate"] is not None:
        slower = int(Decimal(repr(estimate["value"] - ftp["estimate"]["value"])).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        if slower >= 1:
            note = [f"Critical speed normally reads a little faster than threshold pace; here it reads {slower} s/km slower."]

    result = _run("state")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("Critical speed"))
    stretch_lines = [
        f"Stretch {length // 60}:{length % 60:02d} at {_mss(1000 * length / distance)}/km, "
        f"{start.astimezone(zone):%Y-%m-%d} Effort {length}: kept"
        for start, (length, distance) in zip(starts, lengths_distances, strict=True)
    ]
    assert lines[first:] == [
        (
            f"Critical speed {_mss(estimate['value'])}/km (80 %: {_mss(estimate['interval']['low'])} to "
            f"{_mss(estimate['interval']['high'])}), medium"
        ),
        (
            "Two or more short races are kept, but none fills a 2-5 minute stretch: held at medium, as a "
            "training short end can read critical speed 1-2 s/km fast; a short race kept at a 2-5 minute "
            "stretch (a mile, 1500 m or 3K race is the likeliest) would lift it."
        ),
        *note,
        f"D' {_away(d_prime['value_m'])} m (80 %: {_away(d_prime['low_m'])} to {_away(d_prime['high_m'])} m)",
        *stretch_lines,
    ] + TAIL, result.stdout
    assert _no_network == []


# W0 holds NOW (Wednesday 2026-10-14, UTC): the week of Monday 2026-10-12.
ECONOMY_W0 = datetime(2026, 10, 12, tzinfo=UTC)


def _store_economy_week(k: int, ef: float) -> str:
    """Week W-k valued at ``ef``: one running session on its Tuesday at 15:00 UTC, persisted with no
    records and its saved response row then written over with ten band minutes at ``ef`` (as
    ``test_running_economy_route.py`` stores one), so the week's EF is ``ef`` exactly."""
    start = (ECONOMY_W0 + timedelta(weeks=-k, days=1)).replace(hour=15)
    session_id = f"s-economy-w{k}"
    session = Session(
        session_id=session_id, sport="running", source_vendor="garmin", start_time=start.isoformat(), source_device="fr945"
    )
    band = [{"minute": 10.0 + i, "gap_pace_s_km": 300.0, "hr": 150.0, "ef": ef} for i in range(10)]
    body = {
        "rules_version": steady_response.RULES_VERSION,
        "status": "computed",
        "steady_minutes": len(band),
        "band_minutes": len(band),
        "band": band,
        "decoupling_pct": None,
        "decoupling_unavailable": "too_few_band_minutes",
    }
    conn = db.get_connection()
    try:
        db.init_schema(conn)
        db.persist(conn, session, [], [], {})
        db._write_session_response(conn, session_id, body)
        conn.commit()
    finally:
        conn.close()
    return session_id


def test_the_economy_line_against_the_app(cli_against_app: TestClient, _no_network: list[Any]) -> None:
    """Weeks W-8, W-7 and W-6 valued at 1.32 and W-2, W-1 and W0 at 1.30, 1.36 and 1.40. Worked by
    hand (F039 reference section 2): the level is the median of W-5 .. W0's three values, 1.36,
    ``low``; its prior window W-11 .. W-6 holds three 1.32s, so the W0 check is +0.04; W-1's prior
    (W-12 .. W-7) and W-2's (W-13 .. W-8) hold two and one valued weeks, so those checks are null and
    the direction ``unknown``. The command prints the Economy line last, from the real app's
    entry."""
    for k, ef in ((8, 1.32), (7, 1.32), (6, 1.32), (2, 1.30), (1, 1.36), (0, 1.40)):
        _store_economy_week(k, ef)

    body = cli_against_app.get("/state").json()
    [economy] = [d for d in body["determinants"] if d["name"] == "running_economy"]
    print(f"  served running_economy {economy}")
    assert economy["unavailable"] is None
    assert (economy["estimate"]["value"], economy["estimate"]["confidence"], economy["weeks_valued"]) == (
        pytest.approx(1.36, abs=1e-9),
        "low",
        3,
    )
    assert economy["trend"]["direction"] == "unknown"
    assert economy["trend"]["checks"][1:] == [None, None]
    assert economy["trend"]["checks"][0] == pytest.approx(0.04, abs=1e-9)

    result = _run("state")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[-2:] == [
        "Economy 1.36 EF at 4:45-5:15/km (low, 3 of 6 weeks), trend unknown (+0.040, n/a, n/a)",
        TAIL[-1],
    ], result.stdout
    assert sum(line.startswith("Economy") for line in lines) == 1, result.stdout
    assert _no_network == []


def _store_long_run(session_id: str, start: datetime, body: dict[str, Any]) -> None:
    """A 100-minute running session at ``start`` whose saved response row is ``body`` (as
    ``test_durability_route.py`` stores one): persisted with no records, a timer and a summary, and
    its row then written over."""
    session = Session(
        session_id=session_id,
        sport="running",
        source_vendor="garmin",
        start_time=start.isoformat(),
        source_device="fr945",
        timer_time_s=6000.0,
        summary={"distance_m": 20000.0, "duration_s": 6000.0},
    )
    conn = db.get_connection()
    try:
        db.init_schema(conn)
        db.persist(conn, session, [], [], {})
        db._write_session_response(conn, session_id, body)
        conn.commit()
    finally:
        conn.close()


def _fade_body(fade_pct: float | None, *, rules_version: int = steady_response.RULES_VERSION) -> dict[str, Any]:
    """A ``computed`` body with no band minutes, carrying ``fade_pct`` on the current rules; on an
    older rules version it carries no fade keys (a row ``runcoach response fill`` refills)."""
    body: dict[str, Any] = {
        "rules_version": rules_version,
        "status": "computed",
        "steady": [],
        "steady_minutes": 0,
        "band_minutes": 0,
        "band": [],
        "decoupling_pct": None,
        "decoupling_unavailable": "too_few_band_minutes",
    }
    if rules_version < steady_response.RULES_VERSION:
        del body["steady"]
        return body
    body["fade"] = {
        "fade_pct": fade_pct,
        "ef_first": 1.40,
        "ef_final": 1.33,
        "minutes_first": 8,
        "minutes_final": 12,
        "minutes_total": 100,
        "median_steady_gap_s_km": 300.0,
    }
    body["fade_unavailable"] = None
    return body


def test_the_durability_line_against_the_app(cli_against_app: TestClient, _no_network: list[Any]) -> None:
    """Four long runs in W-9, W-6, W-3 and W0 with saved fades 2.0, -1.2, 3.0 and 0.4, and a fifth in
    W-2 on the previous rules version. Worked by hand (F040 reference section 3): the level is the
    median of the four fades, (0.4 + 2.0) / 2 = 1.2, from 4 runs with 1 not filled; no run sits in
    the 12 weeks before W-11, so every prior is none, the checks null and the direction ``unknown``.
    The command prints the Durability line last, from the real app's entry."""
    for k, pct in ((9, 2.0), (6, -1.2), (3, 3.0), (0, 0.4)):
        _store_long_run(f"s-durability-w{k}", (ECONOMY_W0 + timedelta(weeks=-k, days=1)).replace(hour=15), _fade_body(pct))
    _store_long_run(
        "s-durability-older",
        (ECONOMY_W0 + timedelta(weeks=-2, days=1)).replace(hour=15),
        _fade_body(None, rules_version=steady_response.RULES_VERSION - 1),
    )

    body = cli_against_app.get("/state").json()
    [durability] = [d for d in body["determinants"] if d["name"] == "durability"]
    print(f"  served durability {durability}")
    assert durability["unavailable"] is None
    assert (durability["estimate"]["value"], durability["runs_counted"], durability["not_filled"]) == (
        pytest.approx(1.2, abs=1e-9),
        4,
        1,
    )
    assert durability["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}

    result = _run("state")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[-1] == (
        "Durability 1.2 % late-run fade (low, emerging, 4 long runs in 12 weeks, 1 not filled), trend unknown "
        "(n/a, n/a, n/a)"
    ), result.stdout
    assert sum(line.startswith("Durability") for line in lines) == 1, result.stdout
    assert _no_network == []
