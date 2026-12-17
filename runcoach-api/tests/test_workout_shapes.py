"""``GET /workouts/shapes/{name}`` end to end (F045 AC-1, AC-2, AC-3, AC-12).

Each test seeds the autouse isolated store through ``support/paces_seed.py`` (the half both anchors
rest on, 20 786.39 m in 5496.5 s on 2026-11-29, stored, tagged Race and loaded), freezes the clock
through ``main._utcnow`` at 2026-12-17 12:00 in Vancouver and reads the real route through
``TestClient``. A work step's target must be the ``GET /paces`` row's floats exactly, read from the
same store in the same test, never a rounded copy. The tempo shape must also equal the CLI's shape
fixture (``runcoach-cli/tests/fixtures/workout_shapes/``), so the bodies the CLI tests send stay
what this route serves.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import runcoach_api
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api.main import app

HERE = Path(__file__).parent
CLI_SHAPES = HERE.parent.parent / "runcoach-cli" / "tests" / "fixtures" / "workout_shapes"
NOW = datetime(2026, 12, 17, 20, 0, tzinfo=UTC)  # 12:00 in Vancouver, the local day 2026-12-17
ANCHORS_LINE = "rests on: Half 2026-11-29, 1:31:36"


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


seed = _load_by_path("paces_seed", HERE / "support" / "paces_seed.py")


@pytest.fixture
def client(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    seed.install(isolated_data_dir, monkeypatch, now=NOW)
    with TestClient(app) as test_client:
        seed.races(test_client, seed.HALF)
        yield test_client


def _shape(client: TestClient, name: str, **params: object) -> dict:
    response = client.get(f"/workouts/shapes/{name}", params=params)
    assert response.status_code == 200, (
        f"GET /workouts/shapes/{name} {params} -> {response.status_code}: {response.text[:300]}"
    )
    return response.json()


def _row_target(client: TestClient, row_type: str) -> dict:
    row = seed.rows(seed.paces(client))[row_type]
    assert row["status"] == "ok", row
    return {"fast_s_per_km": row["fast_s_per_km"], "slow_s_per_km": row["slow_s_per_km"]}


def _leaf(step: dict) -> tuple:
    """A leaf step as ``(role, seconds, row or None, target or None)``."""
    assert step["repeat"] == 1 and step["children"] == [], step
    intensity = step["intensity"]
    if intensity is None:
        return (step["role"], step["quantity"]["value"], None, None)
    return (step["role"], step["quantity"]["value"], intensity["row"], intensity["resolved_target"])


def test_ac1_tempo_shape_resolves(client: TestClient) -> None:
    # AC-1: warm-up 900 s no target, work 1200 s at the served tempo range, cool-down 900 s no
    # target, the anchors line, status ok.
    tempo = _row_target(client, "tempo")
    body = _shape(client, "tempo")
    print("tempo shape", json.dumps(body))
    assert body["name"] == "tempo" and body["status"] == "ok" and body["reason"] is None, body
    assert body["anchors_line"] == ANCHORS_LINE
    assert body["today"] == "2026-12-17" and body["date"] is None, body
    assert body["knobs"] == {"work_s": 1200, "reps": None, "rep_s": None, "recovery_s": None}, body["knobs"]
    assert [_leaf(step) for step in body["steps"]] == [
        ("warmup", 900, None, None),
        ("work", 1200, "tempo", tempo),
        ("cooldown", 900, None, None),
    ]
    assert body["steps"][1]["intensity"]["anchor_type"] == "threshold_pace"
    fixture = json.loads((CLI_SHAPES / "tempo.json").read_text(encoding="utf-8"))
    assert body == fixture, "the CLI's tempo fixture is what the route serves on this store"


def test_ac2_vo2max_shape_has_its_repeat(client: TestClient) -> None:
    # AC-2: warm-up 600 s, a repeat of 5 x (work 180 s at the served VO2max range, recovery 120 s
    # no target), cool-down 600 s.
    vo2 = _row_target(client, "vo2max_intervals")
    body = _shape(client, "vo2max")
    print("vo2max shape", json.dumps(body))
    assert body["name"] == "vo2max" and body["status"] == "ok" and body["reason"] is None, body
    assert body["anchors_line"] == ANCHORS_LINE
    assert body["knobs"] == {"work_s": None, "reps": 5, "rep_s": 180, "recovery_s": 120}, body["knobs"]
    warmup, repeat, cooldown = body["steps"]
    assert _leaf(warmup) == ("warmup", 600, None, None)
    assert _leaf(cooldown) == ("cooldown", 600, None, None)
    assert repeat["repeat"] == 5 and repeat["intensity"] is None, repeat
    assert [_leaf(child) for child in repeat["children"]] == [
        ("work", 180, "vo2max_intervals", vo2),
        ("recovery", 120, None, None),
    ]
    assert repeat["children"][0]["intensity"]["anchor_type"] == "race_line"
    fixture = json.loads((CLI_SHAPES / "vo2max.json").read_text(encoding="utf-8"))
    assert [_leaf(child) for child in fixture["steps"][1]["children"]] == [
        _leaf(c) for c in repeat["children"]
    ], "the CLI's vo2max fixture carries what the route serves on this store"


def test_ac3_knob_ends_and_outside(client: TestClient) -> None:
    # AC-3: outside each range (and a past date) -> 422 naming the range; each end accepted; with
    # only the rep given, recovery defaults to two-thirds of it.
    refused = [
        ("tempo", {"work_s": 1199}, "20:00 to 40:00"),
        ("tempo", {"work_s": 2401}, "20:00 to 40:00"),
        ("vo2max", {"rep_s": 119}, "2:00 to 5:00"),
        ("vo2max", {"rep_s": 301}, "2:00 to 5:00"),
        ("vo2max", {"rep_s": 180, "recovery_s": 89}, "50 to 100 %"),
        ("vo2max", {"rep_s": 180, "recovery_s": 181}, "50 to 100 %"),
        ("vo2max", {"reps": 2}, "3 to 8"),
        ("vo2max", {"reps": 9}, "3 to 8"),
        ("tempo", {"date": "2026-12-16"}, "before today"),
        ("vo2max", {"date": "2026-12-16"}, "before today"),
    ]
    outcomes = []
    for name, params, words in refused:
        response = client.get(f"/workouts/shapes/{name}", params=params)
        outcomes.append((name, params, response.status_code, response.text[:200]))
        assert response.status_code == 422, (name, params, response.status_code, response.text[:300])
        assert words in json.dumps(response.json()["detail"]), (name, params, response.json())
    print("refused", outcomes)
    accepted = [
        ("tempo", {"work_s": 1200}, {"work_s": 1200}),
        ("tempo", {"work_s": 2400}, {"work_s": 2400}),
        ("vo2max", {"rep_s": 120}, {"rep_s": 120, "recovery_s": 80}),
        ("vo2max", {"rep_s": 300}, {"rep_s": 300, "recovery_s": 200}),
        ("vo2max", {"reps": 3}, {"reps": 3}),
        ("vo2max", {"reps": 8}, {"reps": 8}),
        ("vo2max", {"rep_s": 180, "recovery_s": 90}, {"recovery_s": 90}),
        ("vo2max", {"rep_s": 180, "recovery_s": 180}, {"recovery_s": 180}),
        ("vo2max", {"rep_s": 180}, {"recovery_s": 120}),
        ("vo2max", {"rep_s": 270}, {"recovery_s": 180}),
        ("tempo", {"date": "2026-12-17"}, {}),
        ("tempo", {"date": "2026-12-19"}, {}),
    ]
    for name, params, knobs in accepted:
        body = _shape(client, name, **params)
        for key, value in knobs.items():
            assert body["knobs"][key] == value, (name, params, body["knobs"])
        if "date" in params:
            assert body["date"] == params["date"], body
    tempo_40 = _shape(client, "tempo", work_s=2400)
    assert tempo_40["steps"][1]["quantity"]["value"] == 2400, tempo_40["steps"]
    vo2_270 = _shape(client, "vo2max", rep_s=270)
    assert [c["quantity"]["value"] for c in vo2_270["steps"][1]["children"]] == [270, 180], vo2_270["steps"]


def _store_state(held: sqlite3.Connection, db_path: Path) -> dict:
    """The sha256 of the db file and its ``-wal`` (absent reads as empty), ``PRAGMA data_version``
    on the held connection, the schema and every table's row count."""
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


def test_ac12_shape_reads_write_nothing(client: TestClient) -> None:
    # AC-12: 100 reads of each shape route leave the store's bytes, schema and row counts unchanged.
    db_path = Path(db_module._load_config_cached().data_dir) / db_module.DB_FILENAME
    held = sqlite3.connect(db_path)
    try:
        before = _store_state(held, db_path)
        statuses = [client.get("/workouts/shapes/tempo").status_code for _ in range(100)]
        statuses += [client.get("/workouts/shapes/vo2max").status_code for _ in range(100)]
        after = _store_state(held, db_path)
    finally:
        held.close()
    print({k: v for k, v in before.items() if k != "schema"})
    print({k: v for k, v in after.items() if k != "schema"})
    assert statuses == [200] * 200, sorted(set(statuses))
    assert before["counts"]["sessions"] >= 1, before["counts"]
    for key in before:
        assert after[key] == before[key], f"AC-12 {key} changed over 200 shape reads"


# The CLI's Garmin modules: the only places a Garmin token is read or used.
_GARMIN_MODULES = ("garminconnect", "runcoach_cli.garmin", "runcoach_cli.garmin_connect")


def _garmin_imports(path: Path) -> list[str]:
    """Every import in ``path`` of a Garmin module, or of ``token_dir`` from anywhere."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(_GARMIN_MODULES):
                    found.append(f"{path.name}:{node.lineno} import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = [alias.name for alias in node.names]
            if (
                module.startswith(_GARMIN_MODULES)
                or "token_dir" in names
                or (module == "runcoach_cli" and {"garmin", "garmin_connect"} & set(names))
            ):
                found.append(f"{path.name}:{node.lineno} from {module} import {', '.join(names)}")
    return found


def test_ac12_api_holds_no_garmin_token(tmp_path: Path) -> None:
    # AC-12: the API holds no Garmin token: no runcoach_api module imports garminconnect or the CLI's
    # garmin modules or token_dir, and importing the app loads no garminconnect.
    package = Path(runcoach_api.__file__).parent
    sources = sorted(package.rglob("*.py"))
    found = [hit for path in sources for hit in _garmin_imports(path)]
    print(f"walked {len(sources)} runcoach_api files; garmin imports: {found}")
    assert len(sources) > 20 and (package / "main.py") in sources, sources[:5]
    assert found == []
    env = dict(os.environ, RUNCOACH_DATA_DIR=str(tmp_path / "data"))
    probe = "import sys; import runcoach_api.main; print(sorted(m for m in sys.modules if m.split('.')[0] == 'garminconnect'))"
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, env=env, timeout=120, check=False
    )
    print("after the app import:", result.stdout.strip(), result.stderr[-300:])
    assert result.returncode == 0, result.stderr[-1000:]
    assert result.stdout.strip() == "[]"
