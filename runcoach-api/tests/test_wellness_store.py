"""F047 AC-1 (the store half): the morning's five answers through ``POST /wellness``.

A POST stores one row per local day in ``wellness_answers``: a second POST for the same day replaces
the first's answers, an item the body leaves out (skipped) is stored as no answer (NULL), and ``day``
defaults to the athlete's local today in ``athlete_timezone``, read through the ``_utcnow`` seam,
never the machine's day. An answer outside 1-5 is a 422 and nothing is written. A store made before
the table existed gains it on start and keeps its rows.

Every test enters the app lifespan (``with TestClient(app)``), which runs ``db.init_schema`` against
the isolated store (``RUNCOACH_DATA_DIR``'s place is taken by the autouse ``isolated_data_dir``
fixture, set before the first request), as uvicorn does at startup.
"""

from __future__ import annotations

import datetime
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api import main as main_module
from runcoach_api.config import AppConfig
from runcoach_api.main import app

ITEMS = ("fatigue", "sleep", "soreness", "stress", "mood")


@contextmanager
def _connection() -> Iterator[sqlite3.Connection]:
    conn = db_module.get_connection()
    try:
        yield conn
    finally:
        conn.close()


def _rows() -> list[tuple]:
    """Every ``wellness_answers`` row as ``(day, fatigue, sleep, soreness, stress, mood)``, read outside the app."""
    with _connection() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                "SELECT day, fatigue, sleep, soreness, stress, mood FROM wellness_answers ORDER BY day"
            )
        ]


def _zone(monkeypatch: pytest.MonkeyPatch, data_dir: Path, name: str) -> None:
    """Install an ``AppConfig`` whose ``athlete_timezone`` is ``name``, on the isolated store."""
    zoned = AppConfig(
        host="127.0.0.1",
        port=8000,
        data_dir=data_dir,
        resting_hrv_profile_names=[],
        threshold_workout_names=[],
        athlete_timezone=name,
    )
    monkeypatch.setattr(db_module.config_module, "load_config", lambda *a, **k: zoned)
    db_module._load_config_cached.cache_clear()


def _clock(monkeypatch: pytest.MonkeyPatch, instant: datetime.datetime) -> None:
    monkeypatch.setattr(main_module, "_utcnow", lambda: instant)


def test_rerun_replaces_the_days_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    # AC-1: running it again that day replaces that day's answers.
    _clock(monkeypatch, datetime.datetime(2026, 12, 18, 7, 0, tzinfo=datetime.UTC))
    with TestClient(app) as client:
        first = client.post("/wellness", json={"fatigue": 2, "sleep": 3, "soreness": 1, "stress": 4, "mood": 2})
        second = client.post("/wellness", json={"fatigue": 5, "sleep": 1, "soreness": 2, "stress": 3, "mood": 4})
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    print(f"  rows={_rows()}")
    assert _rows() == [("2026-12-18", 5, 1, 2, 3, 4)], "one row for the day, holding the second answers"
    assert second.json() == {
        "day": "2026-12-18",
        "fatigue": 5,
        "sleep": 1,
        "soreness": 2,
        "stress": 3,
        "mood": 4,
        "answered_at": "2026-12-18T07:00:00+00:00",
    }


def test_skipped_item_is_stored_as_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    # AC-1: Enter skips an item; a rerun that leaves an item out stores it as no answer.
    _clock(monkeypatch, datetime.datetime(2026, 12, 18, 7, 0, tzinfo=datetime.UTC))
    with TestClient(app) as client:
        client.post("/wellness", json={"fatigue": 2, "sleep": 3, "soreness": 1, "stress": 4, "mood": 2})
        response = client.post("/wellness", json={"fatigue": 3, "sleep": None, "stress": 2})
    assert response.status_code == 200, response.text
    body = response.json()
    print(f"  rows={_rows()} body={body}")
    assert _rows() == [("2026-12-18", 3, None, None, 2, None)]
    assert {item: body[item] for item in ITEMS} == {
        "fatigue": 3,
        "sleep": None,
        "soreness": None,
        "stress": 2,
        "mood": None,
    }


def test_day_is_the_athletes_local_day(monkeypatch: pytest.MonkeyPatch, isolated_data_dir: Path) -> None:
    # AC-1: the answers are stored for the athlete's local day, not the machine's or UTC's.
    _zone(monkeypatch, isolated_data_dir, "Pacific/Auckland")
    _clock(monkeypatch, datetime.datetime(2026, 12, 18, 13, 0, tzinfo=datetime.UTC))
    with TestClient(app) as client:
        defaulted = client.post("/wellness", json={"fatigue": 1})
        given = client.post("/wellness", json={"day": "2026-12-17", "mood": 5})
    assert defaulted.status_code == 200, defaulted.text
    assert given.status_code == 200, given.text
    print(f"  rows={_rows()} defaulted={defaulted.json()}")
    # 13:00Z on the 18th is 02:00 on the 19th in Auckland (UTC+13 in December).
    assert defaulted.json()["day"] == "2026-12-19"
    assert defaulted.json()["answered_at"] == "2026-12-19T02:00:00+13:00"
    assert given.json()["day"] == "2026-12-17"
    assert _rows() == [("2026-12-17", None, None, None, None, 5), ("2026-12-19", 1, None, None, None, None)]


def test_existing_store_gains_the_table_and_keeps_its_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    # AC-1: a store last opened before the table existed gains it on start; nothing else changes.
    _clock(monkeypatch, datetime.datetime(2026, 12, 18, 7, 0, tzinfo=datetime.UTC))
    with TestClient(app) as client:
        made = client.post(
            "/me/hr-history", json={"field": "resting_hr_bpm", "value": 48, "effective_from": "2026-12-01"}
        )
    assert made.status_code == 201, made.text
    with _connection() as conn:
        conn.execute("DROP TABLE wellness_answers")
        conn.commit()
        before = {
            name: sorted(tuple(r) for r in conn.execute(f"SELECT * FROM {name}"))
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
    with TestClient(app) as client:
        response = client.post("/wellness", json={"fatigue": 2})
    assert response.status_code == 200, response.text
    with _connection() as conn:
        after = {
            name: sorted(tuple(r) for r in conn.execute(f"SELECT * FROM {name}"))
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
    print(f"  gained={sorted(set(after) - set(before))} hr_history={after['hr_history']}")
    assert set(after) - set(before) == {"wellness_answers"}
    assert {name: rows for name, rows in after.items() if name != "wellness_answers"} == before
    assert after["hr_history"], "the earlier hr_history row is kept"
    assert _rows() == [("2026-12-18", 2, None, None, None, None)]


@pytest.mark.parametrize("body", [{"fatigue": 6}, {"mood": 0}, {"sleep": 3, "stress": -1}])
def test_out_of_range_answer_is_422_and_stores_nothing(monkeypatch: pytest.MonkeyPatch, body: dict) -> None:
    # AC-1: answers are on a 1-5 scale; anything else is refused before a write.
    _clock(monkeypatch, datetime.datetime(2026, 12, 18, 7, 0, tzinfo=datetime.UTC))
    with TestClient(app) as client:
        response = client.post("/wellness", json=body)
    print(f"  body={body} status={response.status_code}")
    assert response.status_code == 422, response.text
    assert _rows() == []
