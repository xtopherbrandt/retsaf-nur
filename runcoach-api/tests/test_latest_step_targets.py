"""F044 T592: ``db.read_latest_step_targets``, the latest stored Garmin step target per workout name.

A rule with many input values (which step and which session a name resolves to), proved as one
table on a temp store built row by row. The store is the per-test one ``conftest.isolated_data_dir``
names; the athlete's store is never opened. The end-to-end proof of the Garmin column (AC-9) and of
nothing being written (AC-11) is the route's; this test pins the query those rest on.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api.main import app

NAMES = ("Tempo Run", "Speed Repeats", "Easy Run", "Recovery", "VO2 Max", "Goal Pace Run")
FASTEST = ("Speed Repeats", "VO2 Max")


def _session(conn, session_id: str, start_time: str, sport: str = "running") -> None:
    conn.execute(
        "INSERT INTO sessions (session_id, start_time, sport, source_vendor, source_device) VALUES (?, ?, ?, ?, ?)",
        (session_id, start_time, sport, "garmin", session_id),
    )


def _step(conn, session_id, seq, name, low, high, intensity="active", target_type="speed") -> None:
    conn.execute(
        "INSERT INTO workout_steps (session_id, seq, workout_name, intensity, target_type, target_low, target_high) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (session_id, seq, name, intensity, target_type, low, high),
    )


@pytest.fixture
def store(isolated_data_dir):
    conn = db.get_connection(isolated_data_dir)
    db.init_schema(conn)
    with conn:
        # Tempo Run: an older session, then the latest (AC-9's 2026-11-13T00:59Z) whose first active
        # speed step is not its first step: a faster warm-up, a heart-rate step and a step with no high
        # target come first and are skipped; a faster active step later is not taken (not in fastest).
        _session(conn, "tempo-old", "2026-10-01T01:00:00+00:00")
        _step(conn, "tempo-old", 0, "Tempo Run", 3.5, 3.7)
        _session(conn, "tempo-new", "2026-11-13T00:59:00+00:00")
        _step(conn, "tempo-new", 0, "Tempo Run", 5.0, 5.5, intensity="warmup")
        _step(conn, "tempo-new", 1, "Tempo Run", 140.0, 150.0, target_type="heart_rate")
        _step(conn, "tempo-new", 2, "Tempo Run", 4.5, None)
        _step(conn, "tempo-new", 3, "Tempo Run", 3.88, 4.076)
        _step(conn, "tempo-new", 4, "Tempo Run", 4.3, 4.6)
        # A later Tempo Run holding only a pace-less step does not hide the latest one that has a target.
        _session(conn, "tempo-untargeted", "2026-12-01T01:00:00+00:00")
        _step(conn, "tempo-untargeted", 0, "Tempo Run", None, None, target_type="open")
        # A later non-running session with the name is not read.
        _session(conn, "tempo-bike", "2026-12-02T01:00:00+00:00", sport="cycling")
        _step(conn, "tempo-bike", 0, "Tempo Run", 9.0, 9.5)
        # An unmapped look-alike name is not matched.
        _session(conn, "tempo-lookalike", "2026-12-03T01:00:00+00:00")
        _step(conn, "tempo-lookalike", 0, "Tempo", 2.0, 2.2)

        # Speed Repeats (fastest): AC-9's steps 4.182-4.412 then 4.955-5.28; the fastest is returned.
        _session(conn, "speed", "2026-10-17T02:17:32+00:00")
        _step(conn, "speed", 0, "Speed Repeats", 4.182, 4.412)
        _step(conn, "speed", 1, "Speed Repeats", 3.0, 3.2, intensity="recovery")
        _step(conn, "speed", 2, "Speed Repeats", 4.955, 5.28)
        _step(conn, "speed", 3, "Speed Repeats", 6.0, 7.0, intensity="cooldown")

        # VO2 Max (fastest): two steps tie on target_high; the lower seq wins.
        _session(conn, "vo2", "2026-09-01T12:00:00+00:00")
        _step(conn, "vo2", 0, "VO2 Max", 4.0, 4.2)
        _step(conn, "vo2", 1, "VO2 Max", 4.5, 4.9)
        _step(conn, "vo2", 2, "VO2 Max", 4.6, 4.9)

        # Easy Run: the start times carry two offsets. String order puts "easy-utc" last; parsed,
        # "easy-pacific" (2026-11-12T20:00-08:00 = 2026-11-13T04:00Z) is the later run.
        _session(conn, "easy-utc", "2026-11-13T01:00:00+00:00")
        _step(conn, "easy-utc", 0, "Easy Run", 2.9, 3.1)
        _session(conn, "easy-pacific", "2026-11-12T20:00:00-08:00")
        _step(conn, "easy-pacific", 0, "Easy Run", 3.0, 3.2)

        # Recovery: only a heart-rate target, so absent.
        _session(conn, "recovery", "2026-11-20T01:00:00+00:00")
        _step(conn, "recovery", 0, "Recovery", 120.0, 135.0, target_type="heart_rate")
    yield conn
    conn.close()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        # AC-9: the tempo row's dated range is the latest Tempo Run's first active speed step.
        ("Tempo Run", ("tempo-new", "2026-11-13T00:59:00+00:00", 3.88, 4.076)),
        # AC-9 (ruling 2): the speed row is the Speed Repeats' FASTEST active step.
        ("Speed Repeats", ("speed", "2026-10-17T02:17:32+00:00", 4.955, 5.28)),
        ("VO2 Max", ("vo2", "2026-09-01T12:00:00+00:00", 4.5, 4.9)),
        ("Easy Run", ("easy-pacific", "2026-11-12T20:00:00-08:00", 3.0, 3.2)),
        ("Recovery", None),
        ("Goal Pace Run", None),
    ],
)
def test_latest_step_target_per_name(store, name, expected):  # AC-9
    before = store.total_changes
    result = db.read_latest_step_targets(store, NAMES, fastest=FASTEST)
    print(name, "->", result.get(name))
    assert result.get(name) == expected
    assert set(result) == {"Tempo Run", "Speed Repeats", "VO2 Max", "Easy Run"}
    # AC-11: the read writes nothing and leaves no transaction open.
    assert store.total_changes == before
    assert not store.in_transaction


def test_without_fastest_every_name_takes_its_first_active_step(store):
    result = db.read_latest_step_targets(store, ["Speed Repeats"])
    assert result == {"Speed Repeats": ("speed", "2026-10-17T02:17:32+00:00", 4.182, 4.412)}


def _load_seed():
    """``support/paces_seed.py``, loaded by path as the route tests load it."""
    if "paces_seed" in sys.modules:
        return sys.modules["paces_seed"]
    spec = importlib.util.spec_from_file_location("paces_seed", Path(__file__).parent / "support" / "paces_seed.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["paces_seed"] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def test_zero_end_step_is_skipped_and_paces_answers_200(isolated_data_dir, monkeypatch):  # AC-9
    # A Garmin end of 0 m/s has no pace (1000 / 0). The latest Tempo Run's first active step has a
    # zero end, so its next step is served; the only Speed Repeats step has a zero end, so the speed
    # row has none. GET /paces still answers 200: the Garmin column is display only.
    seed = _load_seed()
    seed.install(isolated_data_dir, monkeypatch)
    seed.garmin_session(seed.TEMPO_LATEST_START, "Tempo Run", [(0.0, 4.2), seed.TEMPO_FIRST])
    seed.garmin_session(seed.SPEED_START, "Speed Repeats", [(4.955, 0.0)])
    conn = db.get_connection()
    try:
        result = db.read_latest_step_targets(conn, NAMES, fastest=FASTEST)
    finally:
        conn.close()
    print(result)
    assert set(result) == {"Tempo Run"}, result
    assert result["Tempo Run"][2:] == seed.TEMPO_FIRST, result
    with TestClient(app) as client:
        by_type = seed.rows(seed.paces(client))
    print(by_type["tempo"]["garmin"], by_type["speed"]["garmin"])
    garmin = by_type["tempo"]["garmin"]
    assert garmin is not None and garmin["date"] == "2026-11-12", garmin
    assert abs(garmin["low_s_per_km"] - 1000.0 / seed.TEMPO_FIRST[1]) <= 1e-9, garmin
    assert abs(garmin["high_s_per_km"] - 1000.0 / seed.TEMPO_FIRST[0]) <= 1e-9, garmin
    assert by_type["speed"]["garmin"] is None, by_type["speed"]


def test_reversed_pair_is_served_in_order(isolated_data_dir, monkeypatch):  # AC-9
    # A pair stored low > high is read in order (slow end, fast end). For a fastest-step name the
    # order decides the pick too: the reversed step (5.28, 4.3) reaches 3:09/km, faster than the
    # first step's 3:47, though its stored high (4.3) is below the first step's (4.412).
    seed = _load_seed()
    seed.install(isolated_data_dir, monkeypatch)
    seed.garmin_session(seed.TEMPO_LATEST_START, "Tempo Run", [(4.082, 3.876)])
    seed.garmin_session(seed.SPEED_START, "Speed Repeats", [seed.SPEED_FIRST, (5.28, 4.3)])
    conn = db.get_connection()
    try:
        result = db.read_latest_step_targets(conn, NAMES, fastest=FASTEST)
    finally:
        conn.close()
    print(result)
    assert result["Tempo Run"][2:] == (3.876, 4.082), result
    assert result["Speed Repeats"][2:] == (4.3, 5.28), result
    with TestClient(app) as client:
        by_type = seed.rows(seed.paces(client))
    for row_type, (slow_mps, fast_mps) in (("tempo", (3.876, 4.082)), ("speed", (4.3, 5.28))):
        garmin = by_type[row_type]["garmin"]
        print(row_type, garmin)
        assert garmin is not None, by_type[row_type]
        assert abs(garmin["low_s_per_km"] - 1000.0 / fast_mps) <= 1e-9, garmin
        assert abs(garmin["high_s_per_km"] - 1000.0 / slow_mps) <= 1e-9, garmin
        assert garmin["low_s_per_km"] < garmin["high_s_per_km"], garmin
