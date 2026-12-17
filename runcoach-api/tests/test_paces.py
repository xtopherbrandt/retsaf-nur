"""``GET /paces`` end to end: today's zones and each workout type's pace (F044 AC-1 to AC-7, AC-10,
AC-11, AC-13 and the Paths without a race line or without either anchor).

Each test seeds the autouse isolated store through ``support/paces_seed.py`` (the half both
anchors rest on today, 20 786.39 m in 5496.5 s on 2026-11-29, stored, tagged and loaded as the
goal and threshold route tests store races), freezes the clock at 2026-12-16 12:00 in Vancouver
and reads the real route through ``TestClient``. Expected numbers come from
``support/paces_oracle.py``, F044's formulas typed in independently of ``metrics/paces.py``; the
labels the oracle widens by are the ones ``GET /state`` serves for the same store, F044's "the
anchor's served label". Served paces are compared with the oracle to ``TOL`` and with the spec's
printed literals to ``LITERAL_TOL``: a literal printed to 0.1 s/km from a value itself rounded
(250.65 printed 250.7) sits up to 0.06 from the exact figure.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
import sys
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api.main import app

HERE = Path(__file__).parent


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


oracle = _load_by_path("paces_oracle", HERE / "support" / "paces_oracle.py")
seed = _load_by_path("paces_seed", HERE / "support" / "paces_seed.py")
against_app = _load_by_path("against_app", HERE / "support" / "against_app.py")
cli_against_app = against_app.cli_against_app

TOL = 0.001
LITERAL_TOL = 0.06
PACE_FIELDS = ("fast_s_per_km", "slow_s_per_km", "faster_than_s_per_km")


def _near(served: float | None, expected: float, tol: float, what: str) -> None:
    assert served is not None and abs(served - expected) <= tol, (
        f"{what}: served {served}, expected {expected}"
    )


def _threshold(client: TestClient) -> oracle.Threshold:
    """The oracle's threshold for the seeded half, at the label ``GET /state`` serves."""
    estimate, _riegel = seed.served_labels(client)
    assert estimate is not None
    _near(estimate["value"], seed.THRESHOLD_S, TOL, "GET /state threshold vs the F043 formula")
    return oracle.Threshold(seed.THRESHOLD_S, estimate["confidence"])


def _line(client: TestClient, race: oracle.RaceLine) -> oracle.RaceLine:
    _estimate, riegel = seed.served_labels(client)
    assert riegel is not None and abs(riegel["value"] - race.b) <= 1e-9, riegel
    return oracle.RaceLine(race.race_m, race.race_s, race.b, riegel["confidence"])


@pytest.fixture
def clock(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    return seed.install(isolated_data_dir, monkeypatch)


def test_ac1_three_zones_from_threshold(clock) -> None:
    # AC-1: zone 1 slower than threshold / 0.84 (307.3), zone 2 to threshold, zone 3 faster.
    with TestClient(app) as client:
        seed.races(client, seed.HALF)
        threshold = _threshold(client)
        assert threshold.label == "medium"
        body = seed.paces(client)
    print("zones", body["zones"])
    expected = oracle.zones(threshold)
    assert [z["zone"] for z in body["zones"]] == [1, 2, 3]
    for zone, want in zip(body["zones"], expected, strict=True):
        for key in ("slow_s_per_km", "fast_s_per_km"):
            if want[key] is None:
                assert zone[key] is None, (zone, key)
            else:
                _near(zone[key], want[key], TOL, f"AC-1 zone {zone['zone']} {key}")
    _near(body["zones"][0]["fast_s_per_km"], 307.3, LITERAL_TOL, "AC-1 zone 1 edge literal")
    _near(body["zones"][2]["slow_s_per_km"], 258.17, LITERAL_TOL, "AC-1 threshold literal")
    threshold_anchor = seed.anchors(body)["threshold_pace"]
    _near(threshold_anchor["value_s_per_km"], threshold.value, TOL, "AC-1 threshold anchor")
    assert threshold_anchor["confidence"] == "medium"


def test_ac2_band_steps_with_label(clock, monkeypatch: pytest.MonkeyPatch) -> None:
    # AC-2: tempo band_pct 2, 3, 5 at high, medium, low; at medium 250.7-266.2.
    for label in ("high", "medium", "low"):
        seed.threshold_label(monkeypatch, label)
        with TestClient(app) as client:
            if label == "high":
                seed.races(client, seed.HALF)
            threshold = _threshold(client)
            assert threshold.label == label, "the label seam reached GET /state"
            tempo = seed.rows(seed.paces(client))["tempo"]
        print(label, tempo)
        fast, slow = oracle.tempo(threshold)
        assert tempo["status"] == "ok" and tempo["reason"] is None, tempo
        assert tempo["anchor_type"] == "threshold_pace" and tempo["relative"] == 1.0, tempo
        assert tempo["band_pct"] == oracle.BAND_PCT[label] and tempo["confidence"] == label, tempo
        _near(tempo["fast_s_per_km"], fast, TOL, f"AC-2 tempo fast at {label}")
        _near(tempo["slow_s_per_km"], slow, TOL, f"AC-2 tempo slow at {label}")
        if label == "medium":
            _near(tempo["fast_s_per_km"], 250.7, LITERAL_TOL, "AC-2 tempo fast literal")
            _near(tempo["slow_s_per_km"], 266.2, LITERAL_TOL, "AC-2 tempo slow literal")


def test_ac3_easy_long_recovery_zone1(clock) -> None:
    # AC-3: easy, long run and recovery read 307.3 and slower, never faster; recovery adds RPE 2-3.
    with TestClient(app) as client:
        seed.races(client, seed.HALF)
        threshold = _threshold(client)
        by_type = seed.rows(seed.paces(client))
    edge = oracle.zone1_ceiling(threshold.value)
    for row_type in ("easy", "long_run", "recovery"):
        row = by_type[row_type]
        print(row)
        assert row["status"] == "ok" and row["anchor_type"] == "threshold_pace", row
        assert row["relative"] == 0.84 and row["confidence"] == "medium", row
        _near(row["fast_s_per_km"], edge, TOL, f"AC-3 {row_type} fast end")
        assert row["fast_s_per_km"] >= edge - 1e-9, f"AC-3 {row_type} fast end faster than the ceiling"
        _near(row["fast_s_per_km"], 307.3, LITERAL_TOL, f"AC-3 {row_type} literal")
        assert row["slow_s_per_km"] is None or row["slow_s_per_km"] > row["fast_s_per_km"], row
        assert row["faster_than_s_per_km"] is None, row
    assert by_type["recovery"]["rpe"] == "2-3", by_type["recovery"]


def test_ac4_vo2max_from_race_line_not_cs(clock, monkeypatch: pytest.MonkeyPatch) -> None:
    # AC-4: VO2max is the race line at 3-5 km widened by 5 %, clamped between the mile line and
    # tempo's fast end: 226.8-250.65; critical speed is never read.
    with TestClient(app) as client:
        seed.races(client, seed.HALF)
        threshold = _threshold(client)
        line = _line(client, seed.HALF_LINE)
        before = seed.rows(seed.paces(client))
        seed.critical_speed_raises(monkeypatch)
    with TestClient(app, raise_server_exceptions=False) as client:
        state = client.get("/state")
        assert state.status_code == 500, "the critical-speed seam is armed: GET /state reads it"
        after = seed.rows(seed.paces(client))
    vo2 = after["vo2max_intervals"]
    print("vo2max", vo2)
    expected = oracle.vo2max(line, threshold)
    assert expected is not None
    assert vo2["status"] == "ok" and vo2["reason"] is None, vo2
    assert vo2["anchor_type"] == "race_line" and vo2["band_pct"] == 5 and vo2["confidence"] == "low", vo2
    _near(vo2["fast_s_per_km"], expected[0], TOL, "AC-4 vo2max fast (the mile line)")
    _near(vo2["slow_s_per_km"], expected[1], TOL, "AC-4 vo2max slow (tempo's fast end)")
    _near(vo2["fast_s_per_km"], 226.8, LITERAL_TOL, "AC-4 vo2max fast literal")
    _near(vo2["slow_s_per_km"], 250.65, LITERAL_TOL, "AC-4 vo2max slow literal")
    assert vo2 == before["vo2max_intervals"], "AC-4 the row moved when critical speed changed"
    assert after["speed"] == before["speed"], "AC-4 the speed row moved when critical speed changed"


def test_ac5_speed_mile_or_faster(clock) -> None:
    # AC-5: speed reads faster_than the mile race line (226.8), RPE 9, no slow end.
    with TestClient(app) as client:
        seed.races(client, seed.HALF)
        line = _line(client, seed.HALF_LINE)
        speed = seed.rows(seed.paces(client))["speed"]
    print("speed", speed)
    assert speed["status"] == "ok" and speed["anchor_type"] == "race_line", speed
    _near(speed["faster_than_s_per_km"], line.at(oracle.MILE_M), TOL, "AC-5 the mile race line")
    _near(speed["faster_than_s_per_km"], 226.8, LITERAL_TOL, "AC-5 literal")
    assert speed["rpe"] == "9", speed
    assert speed["slow_s_per_km"] is None and speed["fast_s_per_km"] is None, speed
    assert speed["band_pct"] is None and speed["relative"] is None, speed
    assert speed["confidence"] == line.label, speed


def test_ac6_hills_rpe_only(clock) -> None:
    # AC-6: with any anchors the hill-repeat row carries RPE only, its pace fields null.
    with TestClient(app) as client:
        empty = seed.rows(seed.paces(client))["hill_repeats"]
        seed.races(client, seed.HALF)
        full = seed.rows(seed.paces(client))["hill_repeats"]
    for row in (empty, full):
        print("hill_repeats", row)
        assert row["rpe"], row
        for key in PACE_FIELDS:
            assert row[key] is None, (key, row)
        assert row["relative"] is None and row["band_pct"] is None, row


def test_ac7_race_pace_needs_active_goal(clock) -> None:
    # AC-7: no goal, or a completed goal (even one with a target time): race pace no_goal.
    with TestClient(app) as client:
        seed.races(client, seed.HALF)
        none_set = seed.rows(seed.paces(client))
        clock.now = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
        seed.put_goal(client, 10000.0, "2026-12-10", 2400.0)
        clock.now = seed.NOW
        assert seed.get_goal(client)["status"] == "completed"
        completed = seed.rows(seed.paces(client))
    for case, by_type in (("no goal", none_set), ("completed goal", completed)):
        row = by_type["race_pace"]
        print(case, row)
        assert row["status"] == "unavailable" and row["reason"] == "no_goal", (case, row)
        for key in PACE_FIELDS:
            assert row[key] is None, (case, key, row)
        assert by_type["tempo"]["status"] == "ok" and by_type["vo2max_intervals"]["status"] == "ok", case


def test_ac7_race_pace_target_time_else_projection(clock) -> None:
    # AC-7: an active goal with a target time reads target / distance, without one the projected
    # finish pace, each widened by the projection's label.
    with TestClient(app) as client:
        seed.races(client, seed.HALF)
        seed.put_goal(client, 10000.0, "2027-04-11", 2400.0)
        goal = seed.get_goal(client)
        with_target = seed.paces(client)
        seed.put_goal(client, 10000.0, "2027-04-11", None)
        projected_goal = seed.get_goal(client)
        without_target = seed.paces(client)
    projection = seed.HALF_LINE.at(10000.0)
    _near(projected_goal["target"]["avg_pace_s_per_km"]["value"], projection, TOL, "GET /goal projection")
    for case, body, pace, served_goal in (
        ("target time", with_target, 2400.0 / 10.0, goal),
        ("projection", without_target, projection, projected_goal),
    ):
        assert served_goal["status"] == "active"
        label = served_goal["target"]["confidence"]["label"]
        row = seed.rows(body)["race_pace"]
        print(case, label, row)
        fast, slow = oracle.race_pace(pace, label)
        assert row["status"] == "ok" and row["reason"] is None, (case, row)
        assert row["anchor_type"] == "goal_race_pace" and row["relative"] == 1.0, (case, row)
        assert row["band_pct"] == oracle.BAND_PCT[label] and row["confidence"] == label, (case, row)
        _near(row["fast_s_per_km"], fast, TOL, f"AC-7 {case} fast")
        _near(row["slow_s_per_km"], slow, TOL, f"AC-7 {case} slow")
        _near(seed.anchors(body)["goal_race_pace"]["value_s_per_km"], pace, TOL, f"AC-7 {case} anchor")


def test_goal_anchor_source_race_is_null_on_the_target_time_branch(clock) -> None:
    # AC-8: a goal anchor read from the goal's target time (2400 s over 10 000 m, 240.0 s/km)
    # rests on no race, so it names none; only its label comes from the projection. The race
    # line anchor still names the seeded half.
    with TestClient(app) as client:
        seed.races(client, seed.HALF)
        seed.put_goal(client, 10000.0, "2027-04-11", 2400.0)
        served_goal = seed.get_goal(client)
        anchors = seed.anchors(seed.paces(client))
    goal, line = anchors["goal_race_pace"], anchors["race_line"]
    print(goal, line)
    _near(goal["value_s_per_km"], 240.0, TOL, "AC-8 target-time goal anchor")
    assert goal["confidence"] == served_goal["target"]["confidence"]["label"], (goal, served_goal)
    assert goal["source_race"] is None, goal
    source = line["source_race"]
    assert source is not None and source["date"] == "2026-11-29", line
    assert abs(source["distance_m"] - seed.HALF_M) <= 0.5, line
    assert abs(source["time_s"] - seed.HALF_S) <= 0.01, line


def test_goal_anchor_source_race_is_the_race_lines_on_the_projection_branch(clock) -> None:
    # AC-8: a goal with no target time reads the projected finish pace, which rests on the race
    # line's races, so the goal anchor names the race line's race.
    with TestClient(app) as client:
        seed.races(client, seed.HALF)
        seed.put_goal(client, 10000.0, "2027-04-11", None)
        anchors = seed.anchors(seed.paces(client))
    goal, line = anchors["goal_race_pace"], anchors["race_line"]
    print(goal, line)
    assert line["source_race"] is not None, line
    assert goal["source_race"] == line["source_race"], (goal, line)


def test_goal_with_target_time_and_no_race_reads_low(clock) -> None:
    # AC-7: no tagged race, so no projection and no label; an active goal with a target time still
    # reads target time / distance (2400 s over 10 000 m, 240.0 s/km), labelled low, band 5 %.
    with TestClient(app) as client:
        seed.put_goal(client, 10000.0, "2027-04-11", 2400.0)
        assert seed.get_goal(client)["status"] == "active"
        body = seed.paces(client)
    row = seed.rows(body)["race_pace"]
    anchor = seed.anchors(body)["goal_race_pace"]
    print(row, anchor, sep="\n")
    fast, slow = oracle.race_pace(240.0, "low")
    assert row["status"] == "ok" and row["reason"] is None, row
    assert row["anchor_type"] == "goal_race_pace" and row["relative"] == 1.0, row
    assert row["confidence"] == "low" and row["band_pct"] == 5, row
    _near(row["fast_s_per_km"], fast, TOL, "AC-7 no-race target-time fast")
    _near(row["slow_s_per_km"], slow, TOL, "AC-7 no-race target-time slow")
    _near(anchor["value_s_per_km"], 240.0, TOL, "AC-7 no-race target-time anchor")
    assert anchor["confidence"] == "low" and anchor["source_race"] is None, anchor
    assert body["zones"] == [], "no race, no threshold"


def test_goal_without_target_time_and_no_race_is_no_race_line(clock) -> None:
    # AC-7: an active goal with no target time and no race line has no projected finish pace:
    # race pace is unavailable with reason no_race_line, not no_goal (the goal is set).
    with TestClient(app) as client:
        seed.put_goal(client, 10000.0, "2027-04-11", None)
        assert seed.get_goal(client)["status"] == "active"
        body = seed.paces(client)
    row = seed.rows(body)["race_pace"]
    print(row)
    assert row["status"] == "unavailable" and row["reason"] == "no_race_line", row
    for key in PACE_FIELDS:
        assert row[key] is None, (key, row)
    anchor = seed.anchors(body)["goal_race_pace"]
    assert anchor["value_s_per_km"] is None and anchor["source_race"] is None, anchor


LATER_HALF = (datetime(2026, 12, 6, 16, 0, tzinfo=UTC), seed.HALF_M, 5400.0)  # 08:00 local, 2026-12-06


def test_anchors_rest_on_the_later_race(
    isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch, cli_against_app
) -> None:
    # AC-8: each anchor names the most recent effort behind it. A second, later and faster half
    # (2026-12-06, 1:30:00) moves the threshold and race-line anchors' source race to it, the CLI's
    # "rests on:" line with them, and the tempo and VO2max rows get faster.
    seed.install(isolated_data_dir, monkeypatch)
    client = cli_against_app
    seed.races(client, seed.HALF)
    before = seed.paces(client)
    first_lines = against_app._run("paces").output.splitlines()
    seed.races(client, LATER_HALF)
    after = seed.paces(client)
    lines = against_app._run("paces").output.splitlines()
    for body, day, time_s in ((before, "2026-11-29", seed.HALF_S), (after, "2026-12-06", LATER_HALF[2])):
        anchors = seed.anchors(body)
        for name in ("threshold_pace", "race_line"):
            source = anchors[name]["source_race"]
            print(day, name, source)
            assert source is not None and source["date"] == day, (day, anchors[name])
            assert abs(source["distance_m"] - seed.HALF_M) <= 0.5, anchors[name]
            assert abs(source["time_s"] - time_s) <= 0.01, anchors[name]
    assert "rests on: Half 2026-11-29, 1:31:36" in first_lines, first_lines
    assert "rests on: Half 2026-12-06, 1:30:00" in lines, lines
    old, new = seed.rows(before), seed.rows(after)
    for row_type in ("tempo", "vo2max_intervals"):
        print(row_type, old[row_type], new[row_type], sep="\n")
        assert new[row_type]["status"] == "ok" and old[row_type]["status"] == "ok", (old[row_type], new[row_type])
        for key in ("fast_s_per_km", "slow_s_per_km"):
            assert new[row_type][key] < old[row_type][key] - 1.0, (row_type, key, old[row_type], new[row_type])


def test_ac10_missing_threshold_unavailable(clock) -> None:
    # AC-10: no threshold but a race line: zones empty, threshold rows no_threshold, VO2max and
    # speed from the race line, VO2max's slow end unclamped.
    with TestClient(app) as client:
        seed.races(client, seed.MARATHON)
        threshold, riegel = seed.served_labels(client)
        assert threshold is None and riegel is not None, "the marathon serves a race line only"
        line = _line(client, seed.MARATHON_LINE)
        body = seed.paces(client)
    by_type = seed.rows(body)
    print("zones", body["zones"])
    assert body["zones"] == []
    for row_type in oracle.THRESHOLD_TYPES:
        row = by_type[row_type]
        print(row)
        assert row["status"] == "unavailable" and row["reason"] == "no_threshold", row
        for key in PACE_FIELDS:
            assert row[key] is None, (key, row)
    vo2, speed = by_type["vo2max_intervals"], by_type["speed"]
    print(vo2, speed, sep="\n")
    expected = oracle.vo2max(line, None)
    assert expected is not None
    assert vo2["status"] == "ok" and speed["status"] == "ok", (vo2, speed)
    _near(vo2["fast_s_per_km"], expected[0], TOL, "AC-10 vo2max fast")
    _near(vo2["slow_s_per_km"], line.at(oracle.VO2_SLOW_M) / 0.95, TOL, "AC-10 vo2max slow, unclamped")
    _near(speed["faster_than_s_per_km"], line.at(oracle.MILE_M), TOL, "AC-10 speed")
    threshold_anchor = seed.anchors(body)["threshold_pace"]
    assert threshold_anchor["value_s_per_km"] is None and threshold_anchor["confidence"] is None, (
        threshold_anchor
    )


def _store_state(held: sqlite3.Connection, db_path: Path) -> dict:
    """The sha256 of the db file and of its ``-wal`` (absent reads as empty), ``PRAGMA
    data_version`` on the held connection, the schema and every table's row count."""
    wal = Path(f"{db_path}-wal")
    tables = [n for (n,) in held.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    return {
        "db_sha256": hashlib.sha256(db_path.read_bytes()).hexdigest(),
        "wal_sha256": hashlib.sha256(wal.read_bytes() if wal.exists() else b"").hexdigest(),
        "data_version": held.execute("PRAGMA data_version").fetchone()[0],
        "schema": held.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall(),
        "counts": {t: held.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables},
    }


def test_ac11_nothing_stored(clock) -> None:
    # AC-11: 100 reads of GET /paces leave the db, its -wal, data_version, schema and counts as they were.
    with TestClient(app) as client:
        seed.garmin_workouts()
        seed.races(client, seed.HALF)
        seed.put_goal(client, 10000.0, "2027-04-11", 2400.0)
        db_path = Path(db_module._load_config_cached().data_dir) / db_module.DB_FILENAME
        held = sqlite3.connect(db_path)
        try:
            before = _store_state(held, db_path)
            statuses = [client.get("/paces").status_code for _ in range(100)]
            after = _store_state(held, db_path)
        finally:
            held.close()
    print({k: v for k, v in before.items() if k != "schema"})
    print({k: v for k, v in after.items() if k != "schema"})
    assert statuses == [200] * 100, sorted(set(statuses))
    assert before["counts"]["sessions"] == 4 and before["counts"]["workout_steps"] > 0, before["counts"]
    for key in before:
        assert after[key] == before[key], f"AC-11 {key} changed over 100 reads"


def test_ac13_rows_never_overlap(clock, monkeypatch: pytest.MonkeyPatch) -> None:
    # AC-13: at each threshold label, speed's fast mark <= VO2max fast <= VO2max slow <= tempo fast
    # <= tempo slow <= the easy ceiling.
    for label in ("high", "medium", "low"):
        seed.threshold_label(monkeypatch, label)
        with TestClient(app) as client:
            if label == "high":
                seed.races(client, seed.HALF)
            threshold = _threshold(client)
            assert threshold.label == label
            line = _line(client, seed.HALF_LINE)
            by_type = seed.rows(seed.paces(client))
        chain = [
            ("speed fast mark", by_type["speed"]["faster_than_s_per_km"]),
            ("vo2max fast", by_type["vo2max_intervals"]["fast_s_per_km"]),
            ("vo2max slow", by_type["vo2max_intervals"]["slow_s_per_km"]),
            ("tempo fast", by_type["tempo"]["fast_s_per_km"]),
            ("tempo slow", by_type["tempo"]["slow_s_per_km"]),
            ("easy ceiling", by_type["easy"]["fast_s_per_km"]),
        ]
        print(label, chain)
        for (name_a, a), (name_b, b) in pairwise(chain):
            assert a is not None and b is not None and a <= b + 1e-9, (
                f"AC-13 at {label}: {name_a} {a} > {name_b} {b}"
            )
        expected = oracle.vo2max(line, threshold)
        assert expected is not None
        _near(by_type["vo2max_intervals"]["slow_s_per_km"], expected[1], TOL, f"AC-13 vo2max slow at {label}")


def test_path_no_race_line_unavailable(clock) -> None:
    # Path: no race line (the only race outside its window): VO2max and speed no_race_line, the rest served.
    with TestClient(app) as client:
        seed.races(client, seed.OLD_HALF)
        threshold = _threshold(client)
        body = seed.paces(client)
    by_type = seed.rows(body)
    for row_type in oracle.RACE_LINE_TYPES:
        row = by_type[row_type]
        print(row)
        assert row["status"] == "unavailable" and row["reason"] == "no_race_line", row
        for key in PACE_FIELDS:
            assert row[key] is None, (key, row)
    assert len(body["zones"]) == 3
    _near(body["zones"][0]["fast_s_per_km"], oracle.zone1_ceiling(threshold.value), TOL, "zone 1 edge")
    for row_type in oracle.THRESHOLD_TYPES:
        assert by_type[row_type]["status"] == "ok", by_type[row_type]
    fast, slow = oracle.tempo(threshold)
    _near(by_type["tempo"]["fast_s_per_km"], fast, TOL, "tempo fast")
    _near(by_type["tempo"]["slow_s_per_km"], slow, TOL, "tempo slow")
    assert by_type["hill_repeats"]["rpe"], by_type["hill_repeats"]
    line_anchor = seed.anchors(body)["race_line"]
    assert line_anchor["value_s_per_km"] is None and line_anchor["confidence"] is None, line_anchor


def test_path_no_anchors_200_zones_empty(clock) -> None:
    # Path: neither anchor: 200, zones [], every pace row unavailable with its reason.
    with TestClient(app) as client:
        body = seed.paces(client)
    by_type = seed.rows(body)
    print(body)
    assert body["zones"] == []
    reasons = {row_type: "no_threshold" for row_type in oracle.THRESHOLD_TYPES}
    reasons.update({row_type: "no_race_line" for row_type in oracle.RACE_LINE_TYPES})
    reasons["race_pace"] = "no_goal"
    for row_type, reason in reasons.items():
        row = by_type[row_type]
        assert row["status"] == "unavailable" and row["reason"] == reason, row
        for key in PACE_FIELDS:
            assert row[key] is None, (key, row)
        assert row["confidence"] is None, row
    assert by_type["hill_repeats"]["rpe"], by_type["hill_repeats"]
    for anchor in body["anchors"]:
        assert anchor["value_s_per_km"] is None, anchor
