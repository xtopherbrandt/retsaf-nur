"""F035 AC4, the order and future-date rows: an episode whose dates are out of order or after today.

After the schema checks and before any write, ``POST /episodes`` and ``PUT /episodes/{episode_id}``
refuse (F035 reference section 2, in the table's order):

- ``rebuild_start`` before ``first_day``, on ``["body", "rebuild_start"]``;
- ``back_to_normal`` before ``rebuild_start``, or before ``first_day`` when ``rebuild_start`` is
  null, on ``["body", "back_to_normal"]``;
- any date after today, on that field (``first_day``, then ``rebuild_start``, then
  ``back_to_normal``).

When several apply, only the first in that order is served. Equal dates and today are accepted.
Today is the athlete's local date: ``main._utcnow`` read in ``athlete_timezone``.

Every test enters the app lifespan (``with TestClient(app)``) against the isolated store and
freezes the clock through ``main._utcnow`` at 2026-11-08 12:00 UTC (the autouse store fixture
sets ``athlete_timezone`` to UTC).
"""

from __future__ import annotations

import datetime
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api import main as main_module
from runcoach_api.config import AppConfig
from runcoach_api.main import app

NOW = datetime.datetime(2026, 11, 8, 12, 0, 0, tzinfo=datetime.UTC)
COLLECTION = "/episodes"
ITEM = "/episodes/{episode_id}"
STORED_BODY = {
    "first_day": "2021-09-18",
    "rebuild_start": "2021-11-06",
    "cause": "load_injury",
    "body_site": "calf_achilles",
    "onset": "stopped",
    "dates_from": "notes",
    "note": "calf",
}

# (id, body, loc): one row per order or future-date refusal of reference section 2.
_REFUSALS = [
    (
        "rebuild_before_first",
        {"first_day": "2021-09-18", "rebuild_start": "2021-09-17", "cause": "load_injury"},
        ["body", "rebuild_start"],
    ),
    (
        "back_before_rebuild",
        {"first_day": "2021-09-18", "rebuild_start": "2021-11-06", "back_to_normal": "2021-11-01", "cause": "load_injury"},
        ["body", "back_to_normal"],
    ),
    (
        "back_before_first_no_rebuild",
        {"first_day": "2021-09-18", "rebuild_start": None, "back_to_normal": "2021-09-17", "cause": "load_injury"},
        ["body", "back_to_normal"],
    ),
    (
        "first_day_tomorrow",
        {"first_day": "2026-11-09", "cause": "load_injury"},
        ["body", "first_day"],
    ),
    (
        "rebuild_tomorrow",
        {"first_day": "2026-11-01", "rebuild_start": "2026-11-09", "cause": "load_injury"},
        ["body", "rebuild_start"],
    ),
    (
        "back_tomorrow",
        {"first_day": "2026-11-01", "rebuild_start": "2026-11-05", "back_to_normal": "2026-11-09", "cause": "load_injury"},
        ["body", "back_to_normal"],
    ),
]


class _Clock:
    """A settable stand-in for ``main._utcnow``."""

    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime.datetime:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    frozen = _Clock()
    monkeypatch.setattr(main_module, "_utcnow", frozen)
    return frozen


@pytest.fixture
def client(clock: _Clock) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def configure(isolated_data_dir, monkeypatch):
    """``configure(zone)``: re-install the isolated ``AppConfig`` with a different
    ``athlete_timezone`` and clear ``db._load_config_cached``; without the clear the route keeps
    reading the cached config and the zone is a silent no-op."""

    def _configure(zone: str) -> AppConfig:
        config = AppConfig(
            host="127.0.0.1",
            port=8000,
            data_dir=isolated_data_dir,
            resting_hrv_profile_names=[],
            threshold_workout_names=[],
            athlete_timezone=zone,
        )
        monkeypatch.setattr(db_module.config_module, "load_config", lambda *a, **k: config)
        db_module._load_config_cached.cache_clear()
        return config

    return _configure


@contextmanager
def _connection() -> Iterator[sqlite3.Connection]:
    conn = db_module.get_connection()
    try:
        yield conn
    finally:
        conn.close()


def _table() -> tuple:
    """Every stored episode row and the table's AUTOINCREMENT counter, as plain tuples."""
    with _connection() as conn:
        rows = tuple(tuple(row) for row in conn.execute("SELECT * FROM episodes ORDER BY episode_id"))
        seq = tuple(tuple(row) for row in conn.execute("SELECT name, seq FROM sqlite_sequence WHERE name = 'episodes'"))
    return rows, seq


def _row_count() -> int:
    with _connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]


def _post(client: TestClient, body: dict) -> dict:
    response = client.post(COLLECTION, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _locs(response) -> list:
    detail = response.json().get("detail")
    return [entry["loc"] for entry in detail] if isinstance(detail, list) else detail


@pytest.mark.parametrize(("body", "loc"), [pytest.param(body, loc, id=name) for name, body, loc in _REFUSALS])
def test_each_refusal_row_is_422_with_its_loc_and_changes_nothing(client: TestClient, body: dict, loc: list) -> None:
    """Each row, posted and put over a stored episode, is a 422 whose one error is that row's
    ``loc``; the table's row count, its rows and its id counter are unchanged."""
    stored = _post(client, STORED_BODY)
    url = ITEM.format(episode_id=stored["episode_id"])
    before = _table()
    assert _row_count() == 1
    for method in ("post", "put"):
        response = client.post(COLLECTION, json=body) if method == "post" else client.put(url, json=body)
        print(f"  {method} {body}: {response.status_code} {_locs(response)}")
        assert response.status_code == 422, (method, response.text)
        assert _locs(response) == [loc], method
        assert _row_count() == 1, method
        assert _table() == before, method
    assert client.get(url).json() == stored


def test_equal_dates_and_today_are_accepted(client: TestClient) -> None:
    """``rebuild_start`` equal to ``first_day``, ``back_to_normal`` equal to ``rebuild_start`` (or to
    ``first_day`` with no rebuild), and every date equal to today are stored, by post and by put."""
    accepted = [
        {"first_day": "2021-09-18", "rebuild_start": "2021-09-18", "back_to_normal": "2021-09-18", "cause": "load_injury"},
        {"first_day": "2021-09-18", "back_to_normal": "2021-09-18", "cause": "load_injury"},
        {"first_day": "2021-09-18", "rebuild_start": "2021-11-06", "back_to_normal": "2021-11-06", "cause": "load_injury"},
        {"first_day": "2026-11-08", "rebuild_start": "2026-11-08", "back_to_normal": "2026-11-08", "cause": "illness"},
        {"first_day": "2026-11-08", "cause": "illness"},
    ]
    stored = _post(client, STORED_BODY)
    url = ITEM.format(episode_id=stored["episode_id"])
    for body in accepted:
        created = _post(client, body)
        for field in ("first_day", "rebuild_start", "back_to_normal"):
            assert created[field] == body.get(field), (body, field)
        replaced = client.put(url, json=body)
        assert replaced.status_code == 200, (body, replaced.text)
        for field in ("first_day", "rebuild_start", "back_to_normal"):
            assert replaced.json()[field] == body.get(field), (body, field)
    assert _row_count() == 1 + len(accepted)


def test_put_refusals_leave_the_stored_episode_unchanged(client: TestClient, clock: _Clock) -> None:
    """A refused put, a second later, leaves every field of the stored episode as it was:
    ``updated_at`` included."""
    stored = _post(client, STORED_BODY)
    url = ITEM.format(episode_id=stored["episode_id"])
    clock.now = NOW + datetime.timedelta(seconds=1)
    for name, body, loc in _REFUSALS:
        response = client.put(url, json=body)
        assert response.status_code == 422, name
        assert _locs(response) == [loc], name
        served = client.get(url).json()
        assert served == stored, name
    assert client.get(COLLECTION).json()["episodes"] == [stored]


def test_put_to_an_unknown_id_with_refused_dates_is_422_before_404(client: TestClient) -> None:
    """A put to an episode_id no row has, with dates out of order or after today, is the 422 (as a
    schema-refused body is: the body is judged before the id is looked up), and changes nothing; the
    same id with a valid body is the 404."""
    stored = _post(client, STORED_BODY)
    unknown = ITEM.format(episode_id=stored["episode_id"] + 1)
    before = _table()
    for name, body, loc in _REFUSALS:
        response = client.put(unknown, json=body)
        assert response.status_code == 422, name
        assert _locs(response) == [loc], name
    assert client.put(unknown, json=STORED_BODY).status_code == 404
    assert _table() == before


def test_the_first_refusal_in_table_order_is_served(client: TestClient) -> None:
    """When several order or future-date refusals apply, only the first in reference section 2's
    order is served: order rows before future-date rows, and among future dates ``first_day``,
    ``rebuild_start``, then ``back_to_normal``."""
    cases = [
        # both order rows: rebuild_start before first_day and back_to_normal before rebuild_start
        ({"first_day": "2021-09-18", "rebuild_start": "2021-09-10", "back_to_normal": "2021-09-01"}, "rebuild_start"),
        # an order row before a future first_day
        ({"first_day": "2026-11-20", "rebuild_start": "2026-11-09"}, "rebuild_start"),
        # back_to_normal's order row before a future rebuild_start
        ({"first_day": "2026-11-01", "rebuild_start": "2026-11-12", "back_to_normal": "2026-11-10"}, "back_to_normal"),
        # back_to_normal's order row (no rebuild) before a future first_day
        ({"first_day": "2026-11-12", "back_to_normal": "2026-11-10"}, "back_to_normal"),
        # every date in the future and in order: first_day first
        ({"first_day": "2026-11-09", "rebuild_start": "2026-11-10", "back_to_normal": "2026-11-11"}, "first_day"),
        # rebuild_start and back_to_normal in the future: rebuild_start before back_to_normal
        ({"first_day": "2026-11-01", "rebuild_start": "2026-11-09", "back_to_normal": "2026-11-10"}, "rebuild_start"),
    ]
    stored = _post(client, STORED_BODY)
    url = ITEM.format(episode_id=stored["episode_id"])
    before = _table()
    for dates, field in cases:
        body = {**dates, "cause": "load_injury"}
        for method in ("post", "put"):
            response = client.post(COLLECTION, json=body) if method == "post" else client.put(url, json=body)
            print(f"  {method} {dates}: {response.status_code} {_locs(response)}")
            assert response.status_code == 422, (method, dates)
            assert _locs(response) == [["body", field]], (method, dates)
    assert _table() == before


def test_today_is_the_local_date_in_the_athlete_timezone(configure, monkeypatch: pytest.MonkeyPatch) -> None:
    """At 2026-11-09 05:00 UTC it is still 2026-11-08 (21:00) in America/Vancouver: a first_day of
    2026-11-09 is after today there and refused, 2026-11-08 is today and stored. Read in UTC the
    same instant would accept 2026-11-09."""
    configure("America/Vancouver")
    instant = datetime.datetime(2026, 11, 9, 5, 0, 0, tzinfo=datetime.UTC)
    assert instant.date() == datetime.date(2026, 11, 9)
    monkeypatch.setattr(main_module, "_utcnow", lambda: instant)
    with TestClient(app) as client:
        refused = client.post(COLLECTION, json={"first_day": "2026-11-09", "cause": "illness"})
        assert refused.status_code == 422, refused.text
        assert _locs(refused) == [["body", "first_day"]]
        assert _row_count() == 0
        stored = _post(client, {"first_day": "2026-11-08", "cause": "illness"})
        url = ITEM.format(episode_id=stored["episode_id"])
        replaced = client.put(url, json={"first_day": "2026-11-08", "back_to_normal": "2026-11-09", "cause": "illness"})
        assert replaced.status_code == 422, replaced.text
        assert _locs(replaced) == [["body", "back_to_normal"]]
        assert client.get(url).json() == stored
