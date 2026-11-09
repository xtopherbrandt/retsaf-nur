"""F035 AC1, AC2, AC3, AC5 and the schema rows of AC4: breakdown episodes through ``/episodes``.

An episode is the athlete's record of one breakdown (F035 reference section 1): ``first_day``, an
optional ``rebuild_start`` and ``back_to_normal``, a ``cause``, an optional ``body_site``, ``onset``
and ``dates_from``, and a ``note`` ("" when none is given). ``POST /episodes`` stores one (201),
``GET /episodes/{episode_id}`` serves it, ``GET /episodes`` lists every one by ``first_day`` then
``episode_id``, ``PUT`` replaces every field and keeps ``created_at``, ``DELETE`` removes one (204).
Ids come from ``INTEGER PRIMARY KEY AUTOINCREMENT``, so a deleted id is never handed out again. An
unknown id, an id past the 64-bit range included, is a 404 that changes nothing. A body the schema
refuses (an enum value outside its list, a date that is not a ``YYYY-MM-DD`` calendar date, a note
over 2000 characters, an unknown field) is a 422 on that field and stores nothing.

Every test enters the app lifespan (``with TestClient(app)``), which runs ``db.init_schema`` against
the isolated store, and freezes the clock through ``main._utcnow``.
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
from runcoach_api.main import app

NOW = datetime.datetime(2026, 11, 8, 12, 0, 0, tzinfo=datetime.UTC)
COLLECTION = "/episodes"
ITEM = "/episodes/{episode_id}"
EPISODE_KEYS = {
    "episode_id",
    "first_day",
    "rebuild_start",
    "back_to_normal",
    "cause",
    "body_site",
    "onset",
    "dates_from",
    "note",
    "created_at",
    "updated_at",
}
AC1_BODY = {
    "first_day": "2021-09-18",
    "rebuild_start": "2021-11-06",
    "cause": "load_injury",
    "body_site": "calf_achilles",
    "onset": "stopped",
    "dates_from": "notes",
    "note": "calf",
}
AC2_BODY = {"first_day": "2021-09-18", "back_to_normal": "2021-12-19", "cause": "existing_condition"}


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


def _instant(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text)


def _post(client: TestClient, body: dict) -> dict:
    response = client.post(COLLECTION, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_create_serves_every_field_and_get_serves_the_same(client: TestClient) -> None:
    """AC1: 201 serves every posted field, a new id, ``back_to_normal`` null and both timestamps at
    the frozen clock; ``GET /episodes/{id}`` serves the same body."""
    assert client.get(COLLECTION).json() == {"episodes": []}
    response = client.post(COLLECTION, json=AC1_BODY)
    assert response.status_code == 201, response.text
    served = response.json()
    print(f"  created: {served}")
    assert set(served) == EPISODE_KEYS
    assert isinstance(served["episode_id"], int)
    for key, value in AC1_BODY.items():
        assert served[key] == value, key
    assert served["back_to_normal"] is None
    assert _instant(served["created_at"]) == NOW
    assert _instant(served["updated_at"]) == NOW
    got = client.get(ITEM.format(episode_id=served["episode_id"]))
    assert got.status_code == 200
    assert got.json() == served
    stored = _table()[0]
    assert len(stored) == 1
    assert stored[0][1:9] == ("2021-09-18", "2021-11-06", None, "load_injury", "calf_achilles", "stopped", "notes", "calf")


def test_list_orders_by_first_day_then_episode_id(client: TestClient) -> None:
    """AC1: an episode whose ``first_day`` is 2019-09-21 lists before the 2021-09-18 one posted
    earlier; two episodes on one day list by ``episode_id``."""
    first = _post(client, AC1_BODY)
    earlier = _post(client, {"first_day": "2019-09-21", "cause": "load_injury"})
    same_day = _post(client, {"first_day": "2021-09-18", "cause": "illness"})
    listed = client.get(COLLECTION)
    assert listed.status_code == 200
    episodes = listed.json()["episodes"]
    print(f"  listed: {[(e['episode_id'], e['first_day']) for e in episodes]}")
    assert [e["episode_id"] for e in episodes] == [earlier["episode_id"], first["episode_id"], same_day["episode_id"]]
    assert episodes == [earlier, first, same_day]
    assert first["episode_id"] < same_day["episode_id"]


def test_put_replaces_every_field_and_keeps_created_at(client: TestClient, clock: _Clock) -> None:
    """AC2: a put one second later serves the changes, every omitted optional field null and
    ``note`` "", ``created_at`` unchanged and ``updated_at`` at the new clock."""
    created = _post(client, AC1_BODY)
    clock.now = NOW + datetime.timedelta(seconds=1)
    url = ITEM.format(episode_id=created["episode_id"])
    response = client.put(url, json=AC2_BODY)
    assert response.status_code == 200, response.text
    served = response.json()
    print(f"  replaced: {served}")
    assert served == {
        "episode_id": created["episode_id"],
        "first_day": "2021-09-18",
        "rebuild_start": None,
        "back_to_normal": "2021-12-19",
        "cause": "existing_condition",
        "body_site": None,
        "onset": None,
        "dates_from": None,
        "note": "",
        "created_at": created["created_at"],
        "updated_at": served["updated_at"],
    }
    assert _instant(served["created_at"]) == NOW
    assert _instant(served["updated_at"]) == NOW + datetime.timedelta(seconds=1)
    assert client.get(url).json() == served
    assert client.get(COLLECTION).json() == {"episodes": [served]}
    # null is the same as absent: every optional field is stored null and the note ""
    # A second put, one second later again, still keeps the first post's created_at: the earlier
    # put's updated_at (NOW + 1 s) never moves into created_at.
    clock.now = NOW + datetime.timedelta(seconds=2)
    nulls = {**AC1_BODY, "rebuild_start": None, "body_site": None, "onset": None, "dates_from": None, "note": None}
    again = client.put(url, json=nulls).json()
    assert [again[k] for k in ("rebuild_start", "body_site", "onset", "dates_from", "note")] == [None] * 4 + [""]
    assert again["created_at"] == created["created_at"]
    assert _instant(again["created_at"]) == NOW
    assert _instant(again["updated_at"]) == NOW + datetime.timedelta(seconds=2)
    assert client.get(url).json() == again


def test_delete_empties_the_list_and_ids_are_never_reused(client: TestClient) -> None:
    """AC3: deleting the only episode is a 204 with no body and empties the list; the next episode
    gets a higher id than the deleted one."""
    created = _post(client, AC1_BODY)
    url = ITEM.format(episode_id=created["episode_id"])
    deleted = client.delete(url)
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get(COLLECTION).json() == {"episodes": []}
    assert client.get(url).status_code == 404
    following = _post(client, AC1_BODY)
    print(f"  deleted id {created['episode_id']}, next id {following['episode_id']}")
    assert following["episode_id"] > created["episode_id"]


@pytest.mark.parametrize("span", ["int64", "past_int64"])
def test_unknown_episode_id_is_404_and_changes_nothing(client: TestClient, span: str) -> None:
    """AC3: ``GET``, ``PUT`` (with a valid body) and ``DELETE`` of an id no row has are 404 and leave
    the table as it was; an id at or past 2**63, or below -2**63, is a 404 too, never a 500."""
    created = _post(client, AC1_BODY)
    before = _table()
    in_range = [created["episode_id"] + 1, 0, -1, -(2**63), 2**63 - 1]
    ids = in_range if span == "int64" else [2**63, 2**63 + 5, -(2**63) - 1, 10**30]
    for episode_id in ids:
        url = ITEM.format(episode_id=episode_id)
        answers = (client.get(url), client.put(url, json=AC2_BODY), client.delete(url))
        print(f"  id {episode_id}: {[a.status_code for a in answers]}")
        assert [a.status_code for a in answers] == [404, 404, 404]
        assert _table() == before
    assert client.get(ITEM.format(episode_id=created["episode_id"])).json() == created


def test_overlapping_episodes_are_all_stored(client: TestClient) -> None:
    """AC5: an episode inside or after another's span is stored beside it, each with its own cause."""
    long_one = _post(client, {"first_day": "2025-06-05", "back_to_normal": "2025-11-02", "cause": "existing_condition"})
    after = _post(client, {"first_day": "2025-11-20", "back_to_normal": "2025-11-28", "cause": "illness"})
    inside = _post(client, {"first_day": "2025-10-20", "cause": "illness"})
    episodes = client.get(COLLECTION).json()["episodes"]
    print(f"  listed: {[(e['first_day'], e['back_to_normal'], e['cause']) for e in episodes]}")
    assert episodes == [long_one, inside, after]
    assert len(_table()[0]) == 3


def test_episodes_table_ids_are_autoincrement(client: TestClient) -> None:
    """The table is created at startup with an AUTOINCREMENT id and the reference's columns, and
    carries no ``session_id``, so deleting a session never sweeps an episode."""
    with _connection() as conn:
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'episodes'").fetchone()[0]
        columns = [row[1] for row in conn.execute("PRAGMA table_info(episodes)")]
    print(f"  columns: {columns}")
    assert "AUTOINCREMENT" in sql.upper()
    assert columns == [
        "episode_id",
        "first_day",
        "rebuild_start",
        "back_to_normal",
        "cause",
        "body_site",
        "onset",
        "dates_from",
        "note",
        "created_at",
        "updated_at",
    ]
    assert "episodes" not in db_module._child_tables()
    # the last row deleted, the counter still moves on
    ids = [_post(client, AC1_BODY)["episode_id"] for _ in range(3)]
    assert client.delete(ITEM.format(episode_id=ids[-1])).status_code == 204
    assert _post(client, AC1_BODY)["episode_id"] == ids[-1] + 1
    assert _table()[1] == (("episodes", ids[-1] + 1),)


_REFUSALS = [
    ({"cause": "overuse"}, ["body", "cause"]),
    ({"body_site": "foot"}, ["body", "body_site"]),
    ({"onset": "gradual"}, ["body", "onset"]),
    ({"dates_from": "guess"}, ["body", "dates_from"]),
    ({"first_day": "2021-9-18"}, ["body", "first_day"]),
    ({"first_day": "2021-09-18T00:00:00"}, ["body", "first_day"]),
    ({"first_day": "2021-02-30"}, ["body", "first_day"]),
    ({"first_day": "20210918"}, ["body", "first_day"]),
    ({"first_day": 20210918}, ["body", "first_day"]),
    ({"rebuild_start": "2021-02-30"}, ["body", "rebuild_start"]),
    ({"rebuild_start": 20211106}, ["body", "rebuild_start"]),
    ({"back_to_normal": "2021-12-19T00:00:00"}, ["body", "back_to_normal"]),
    ({"back_to_normal": "2021-13-01"}, ["body", "back_to_normal"]),
    ({"note": "x" * 2001}, ["body", "note"]),
    ({"severity": "high"}, ["body", "severity"]),
]


def test_schema_refusals_store_nothing(client: TestClient) -> None:
    """AC4, the schema rows: each refused body, posted and put, is a 422 whose one error names that
    row's ``loc``, and the table is unchanged; a 2000-character note is accepted."""
    created = _post(client, AC1_BODY)
    url = ITEM.format(episode_id=created["episode_id"])
    before = _table()
    for change, loc in _REFUSALS:
        body = {**AC1_BODY, **change}
        for method in ("post", "put"):
            response = client.post(COLLECTION, json=body) if method == "post" else client.put(url, json=body)
            detail = response.json().get("detail")
            locs = [entry["loc"] for entry in detail] if isinstance(detail, list) else detail
            print(f"  {method} {str(change)[:60]}: {response.status_code} {locs}")
            assert response.status_code == 422, (method, change)
            assert locs == [loc], (method, change)
            assert _table() == before, (method, change)
    # a required field absent is refused on that field too
    for missing in ("first_day", "cause"):
        body = {k: v for k, v in AC1_BODY.items() if k != missing}
        response = client.post(COLLECTION, json=body)
        assert response.status_code == 422
        assert [entry["loc"] for entry in response.json()["detail"]] == [["body", missing]]
    assert _table() == before
    longest = client.post(COLLECTION, json={**AC1_BODY, "note": "x" * 2000})
    assert longest.status_code == 201
    assert len(longest.json()["note"]) == 2000
