"""F035 AC11: entering episodes changes no other body.

Nothing reads episodes yet. A store is seeded with ``support/goal_seed.py``'s helpers: reference
F032 section 8's four September 2026 races (E2), stored as running sessions with flat 1 Hz records,
tagged through ``PUT /race-tags`` and given a saved load each, and a goal set through ``PUT /goal``.
The first race's planted load is a stand-in ``GET /sessions/{session_id}/load`` cannot read (a 409),
so it is replaced through ``POST /sessions/{session_id}/load/recompute`` before the first read.
With the clock frozen through ``main._utcnow`` at ``goal_seed.NOW``, ``GET /state``,
``GET /metrics/load``, ``GET /sessions/{session_id}/load`` (the first race) and ``GET /goal`` are
read, the F035 AC5 episodes are entered (2025-06-05 to 2025-11-02 ``existing_condition``,
2025-11-20 to 2025-11-28 ``illness`` and 2025-10-20 ``illness``) with one ``load_injury`` episode
from 2026-09-01 to 2026-10-01 that covers every seeded race, and each body is read again: it must
be the same bytes. Each test prints the status, length and sha256 of both bodies it compares.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import main as main_module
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


seed = _load_by_path("goal_seed", HERE / "support" / "goal_seed.py")

EPISODES = (
    {"first_day": "2025-06-05", "back_to_normal": "2025-11-02", "cause": "existing_condition"},
    {"first_day": "2025-11-20", "back_to_normal": "2025-11-28", "cause": "illness"},
    {"first_day": "2025-10-20", "cause": "illness"},
    {
        "first_day": "2026-09-01",
        "rebuild_start": "2026-09-10",
        "back_to_normal": "2026-10-01",
        "cause": "load_injury",
        "body_site": "calf_achilles",
        "onset": "stopped",
        "dates_from": "memory",
        "note": "covers every seeded race",
    },
)
READS = {
    "state": lambda ids: "/state",
    "metrics_load": lambda ids: "/metrics/load",
    "session_load": lambda ids: f"/sessions/{ids[0]}/load",
    "goal": lambda ids: "/goal",
}


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "_utcnow", lambda: seed.NOW)


def _witness(label: str, response) -> str:
    digest = hashlib.sha256(response.content).hexdigest()
    print(f"  {label}: {response.status_code}, {len(response.content)} bytes, sha256 {digest}")
    return digest


@pytest.mark.parametrize("read", list(READS), ids=list(READS))
def test_entering_episodes_changes_no_other_body(read: str) -> None:
    with TestClient(app) as client:
        ids = seed._races(client, *seed.E2)
        goal = client.put("/goal", json=seed._goal(seed.HALF_M, race_date=seed.TODAY, target_time_s=5400.0))
        assert goal.status_code == 200, goal.text
        recomputed = client.post(f"/sessions/{ids[0]}/load/recompute")
        assert recomputed.status_code == 200, recomputed.text
        path = READS[read](ids)
        before = client.get(path)
        assert before.status_code == 200, before.text
        _witness(f"{path} before", before)
        assert client.get("/episodes").json() == {"episodes": []}
        for body in EPISODES:
            created = client.post("/episodes", json=body)
            assert created.status_code == 201, created.text
        listed = client.get("/episodes").json()["episodes"]
        print(f"  episodes entered: {[(e['first_day'], e['cause']) for e in listed]}")
        assert len(listed) == len(EPISODES)
        after = client.get(path)
        assert after.status_code == 200, after.text
        _witness(f"{path} after", after)
    assert after.content == before.content
