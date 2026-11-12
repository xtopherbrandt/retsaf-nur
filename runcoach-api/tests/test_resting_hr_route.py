"""``GET /resting-hr``: the stored daily resting heart rate rows (F036 AC9, reference section 5).

The route serves ``{rows: [...]}`` from ``db.list_resting_hr``: one row per local day and watch,
ordered by ``day`` then ``watch_serial``, each with every column of the stored row but
``file_time_created``. ``since`` and ``until`` are ``YYYY-MM-DD`` days, both inclusive. The read
writes nothing, and a store with no ``daily_resting_hr`` table serves no rows and gets no table.

Where the expected values come from:

- **The acceptance criterion.** ``AC9_ROWS`` holds the day and the watch of each row AC9 names,
  typed as literals, in the order AC9 asks for; the requests and the 422 ``loc`` of each refusal
  are AC9's too.
- **The rule's pinned table.** Every other value of a row (the serial, the state, the two
  figures, the reading time and the offset) is read from ``test_daily_resting_hr_rule.py``
  (``FR235``, ``FR945`` and ``EXPECTED``), the one place a value read from a fixture is written.
  That table was written from the fixtures by the reading rule's own tests, before this route
  existed, so it is an oracle the route did not author. No value of a fixture is typed here.
- **Made up.** The hand-built file (``_built_without_7day``) is a made-up watch's: a made-up
  serial, a day in 2031, a made-up figure, offset and times, written by
  ``tests/support/monitoring_fit.py``. They were compared with the rule's pinned table when they
  were chosen, by loading it: the serial, the day, the figure, the offset and the times match no
  value of that table. The watch name is the profile's name for the product number.

The rows are made by posting four fixtures of ``tests/fixtures/monitoring/`` to ``POST /sessions``
on the scratch store of ``conftest.py``, in an order that is not the served order, so a route
that served the rows as stored would fail the order test.

**Adversarial probe table** (rule adversarial-input-probes-are-a-task-deliverable): the inputs the
route reads, each driven through the route.

| request or store | result | test |
|---|---|---|
| ``since=2022-12-25&until=2022-12-25`` | that day's two rows: both bounds inclusive | ``test_since_and_until_on_one_day_serve_that_days_two_rows`` |
| ``since=2025-05-15&until=2025-05-15``, ``until=2025-05-15``, ``until=2022-12-25`` | one row, three rows, two rows | the same test |
| ``since=2025-05-17``, ``since=2030-01-01``, ``until=2022-12-24``, ``since=2022-12-26&until=2025-05-14`` | 200, ``rows: []`` | ``test_an_empty_range_and_an_empty_table_serve_no_rows`` |
| a store whose table is empty | 200, ``rows: []`` | the same test |
| a store the app never started on (no table at all) | 200, ``rows: []``, and no table is made | ``test_a_store_with_no_table_serves_no_rows_and_gets_no_table`` |
| a started store whose read fails with another store error (``database is locked``, ``no such table: sessions``; a stand-in for ``db.list_resting_hr`` raises it) | the bare 500, no ``rows`` body: only this table's absence is served as no rows | ``test_a_store_error_other_than_no_table_is_not_served_as_no_rows`` |
| a started store with ``daily_resting_hr`` dropped | 200, ``rows: []``, the table still absent, the file's bytes unchanged | ``test_the_read_writes_nothing`` |
| AC9's three values, each on the parameter AC9 names it on (``since=2022-12-5``, ``until=20221225``, ``until=2022-02-30``) | 422 on that parameter | ``test_the_values_ac9_names_are_refused`` |
| ``since`` or ``until`` not zero-padded (``2022-12-5``), with no dashes (``20221225``), a date-time, with a space or a line feed around it, in digits that are not ASCII | 422 on that parameter | ``test_a_malformed_since_is_422_on_since``, ``test_a_malformed_or_unreal_until_is_422_on_until`` |
| ``since=`` or ``until=`` (empty) | 422 on that parameter: an empty value is not read as absent | the same two tests |
| well-formed, not a real date (``2022-02-30``, ``0000-01-01``, month 13) | 422 on that parameter | the same two tests |
| ``since`` and ``until`` both malformed | one 422 entry, on ``since`` (read first) | ``test_a_malformed_since_is_422_on_since`` |
| ``since=2023-01-02&until=2023-01-01`` | 422 on ``since`` | ``test_since_after_until_is_422_on_since`` |
| ``since`` after ``until`` in a range the store has rows on | 422 on ``since``, not an empty 200 | the same test |
| ``since`` equal to ``until`` | 200 | the same test |
| ``since`` given twice | the last value is read (FastAPI's rule for a single-valued parameter) | ``test_a_parameter_given_twice_is_read_by_its_last_value`` |
| a row whose 7-day figure is null (hand-built file) | ``garmin_7day_avg_bpm: null``, key present | ``test_a_row_without_a_7day_figure_serves_null_with_the_key_present`` |
| a parameter the route does not name (``limit=1``) | ignored: every row | ``test_all_rows_ordered_by_day_then_serial`` |
"""

from __future__ import annotations

import hashlib
import importlib.util
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api.main import app

TESTS = Path(__file__).parent
MONITORING = TESTS / "fixtures" / "monitoring"
SUPPORT = TESTS / "support"
PATH = "/resting-hr"
TABLE = "daily_resting_hr"


def _load(name: str, path: Path | None = None):
    """``tests/`` is not a package (importlib mode), so a sibling module loads from its path."""
    spec = importlib.util.spec_from_file_location(name, path or SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


built = _load("monitoring_fit")
# The rule's test module, for its pinned table only; none of its tests is collected from here.
rule_pins = _load("daily_resting_hr_rule_pins", TESTS / "test_daily_resting_hr_rule.py")

#: watch name -> serial, from the rule's pinned table.
SERIAL: dict[str, int] = dict([rule_pins.FR235, rule_pins.FR945])

#: The fixtures posted, in an order that is not the served one: the 2025 days first, and on
#: 2022-12-25 the watch with the larger serial first.
POSTED = ("rhr_two_closings_first", "rhr_two_closings_second", "rhr_two_watches_fr235", "rhr_two_watches_fr945")

#: AC9's four rows in served order: (fixture, index among its pinned readings, day, watch). The
#: second closing file's reading of 2025-05-15 replaced the first file's when it was posted.
AC9_ROWS = (
    ("rhr_two_watches_fr945", 0, "2022-12-25", "fr945_lte"),
    ("rhr_two_watches_fr235", 0, "2022-12-25", "fr235"),
    ("rhr_two_closings_second", 0, "2025-05-15", "fr945_lte"),
    ("rhr_two_closings_second", 1, "2025-05-16", "fr945_lte"),
)

#: The served keys of a row, in the stored row's column order (reference section 3) less the last.
ROW_KEYS = [
    "day",
    "watch_serial",
    "watch",
    "state",
    "garmin_day_bpm",
    "garmin_7day_avg_bpm",
    "reading_time",
    "utc_offset_s",
]

# The hand-built file: a made-up watch (the profile's number for the name "fr235"), day and figure.
BUILT_SERIAL = 1234567
BUILT_PRODUCT = 2431
BUILT_WATCH = "fr235"
BUILT_OFFSET_S = -18000
BUILT_OFFSET = timedelta(seconds=BUILT_OFFSET_S)
BUILT_DAY = "2031-03-04"
BUILT_DAY_BPM = 47
#: The made-up watch's wall-clock times, labelled UTC as the decoder returns a ``local_timestamp``.
LOCAL_NOON_4TH = datetime(2031, 3, 4, 12, 0, 0, tzinfo=UTC)
LOCAL_MIDNIGHT_5TH = datetime(2031, 3, 5, 0, 0, 0, tzinfo=UTC)  # closes 2031-03-04: settled
BUILT_CREATED = datetime(2031, 3, 5, 8, 0, 0, tzinfo=UTC)

#: Values that are not a ``YYYY-MM-DD`` calendar date, by a label that is plain ASCII.
NOT_A_DATE = {
    "not-zero-padded": "2022-12-5",
    "no-dashes": "20221225",
    "february-30": "2022-02-30",
    "month-13": "2022-13-01",
    "year-0": "0000-01-01",
    "date-time": "2022-12-25T00:00:00",
    "empty": "",
    "leading-space": " 2022-12-25",
    "trailing-space": "2022-12-25 ",
    "trailing-line-feed": "2022-12-25\n",
    "fullwidth-digits": "２０２２-１２-２５",
    "slashes": "2022/12/25",
    "a-word": "today",
}
#: The ones the pattern refuses: ``_query_since``'s own sentence is the whole message. The rest
#: have the pattern's shape and are refused by ``datetime.date.fromisoformat``, in its words.
OFF_PATTERN = {
    "not-zero-padded",
    "no-dashes",
    "date-time",
    "empty",
    "leading-space",
    "trailing-space",
    "trailing-line-feed",
    "slashes",
    "a-word",
}

#: The store's words when ``daily_resting_hr`` is absent: the one error the route serves as no rows.
NO_TABLE = f"no such table: {TABLE}"
#: SQLite's words for two store errors that are not that one: a locked store, and another table
#: absent. Both were read from ``sqlite3`` on a scratch file when they were typed here.
OTHER_STORE_ERRORS = ("database is locked", "no such table: sessions")


def _fixture(name: str) -> bytes:
    return (MONITORING / f"{name}.fit").read_bytes()


def _built_without_7day() -> bytes:
    """One settled reading of the made-up watch for 2031-03-04 with no 7-day figure."""
    return built.monitoring_file(
        BUILT_SERIAL,
        BUILT_PRODUCT,
        BUILT_CREATED,
        [
            built.MonitoringInfo(LOCAL_NOON_4TH - BUILT_OFFSET, LOCAL_NOON_4TH),
            built.Reading(LOCAL_MIDNIGHT_5TH - BUILT_OFFSET, BUILT_DAY_BPM, None),
        ],
    )


def _served_time(stamp: datetime) -> str:
    """A UTC date-time as the route serves it: ISO 8601 with ``Z``."""
    assert stamp.utcoffset() == timedelta(0), stamp
    return stamp.isoformat().replace("+00:00", "Z")


def _expected(fixture: str, index: int, day: str, watch: str) -> dict:
    """The served row of one pinned reading: every stored column but ``file_time_created``."""
    pinned = rule_pins.EXPECTED[fixture][index]
    # The pinned reading is the one AC9 names: its day and watch are the typed ones.
    assert (pinned.day.isoformat(), pinned.watch, pinned.watch_serial) == (day, watch, SERIAL[watch])
    return {
        "day": day,
        "watch_serial": SERIAL[watch],
        "watch": watch,
        "state": pinned.state,
        "garmin_day_bpm": pinned.garmin_day_bpm,
        "garmin_7day_avg_bpm": pinned.garmin_7day_avg_bpm,
        "reading_time": _served_time(pinned.reading_time),
        "utc_offset_s": pinned.utc_offset_s,
    }


ROWS = [_expected(*row) for row in AC9_ROWS]


def _post_all(client: TestClient, *names: str) -> None:
    for name in names or POSTED:
        response = client.post("/sessions", files={"file": ("upload.fit", _fixture(name))})
        assert response.status_code == 200, (name, response.text)
        assert response.json()["resting_hr"] is True, name


def _get(client: TestClient, **params: str) -> dict:
    response = client.get(PATH, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _keys(body: dict) -> list[tuple[str, int]]:
    """What a body's rows are, without their figures: the slice a failed comparison should show."""
    return [(row["day"], row["watch_serial"] == SERIAL.get(row["watch"])) for row in body["rows"]]


def _tables(name: str | None = None) -> int:
    """How many tables the store has, or how many are named ``name``. Opens the store as the app does."""
    conn = db.get_connection()
    try:
        if name is None:
            return conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]
        return conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = ?", (name,)).fetchone()[0]
    finally:
        conn.close()


def _store_state(data_dir: Path) -> tuple[str, list[tuple[str, int]]]:
    """The store file's SHA-256 and the data dir's listing (name and size of every entry)."""
    digest = hashlib.sha256((data_dir / db.DB_FILENAME).read_bytes()).hexdigest()
    return digest, sorted((entry.name, entry.stat().st_size) for entry in data_dir.iterdir())


def _refusal(response, name: str, value: str) -> dict:
    """The one entry of a 422 on the query parameter ``name``, which echoes ``value``."""
    assert response.status_code == 422, response.text
    body = response.json()
    assert set(body) == {"detail"}, body
    assert len(body["detail"]) == 1, body
    [entry] = body["detail"]
    assert set(entry) == {"type", "loc", "msg", "input"}, entry
    assert (entry["type"], entry["loc"], entry["input"]) == ("value_error", ["query", name], value), entry
    assert entry["msg"].startswith("Value error, "), entry
    return entry


def test_the_expected_rows_are_the_four_ac9_names() -> None:
    """The guard on ``ROWS``: four rows on three days, two watches on the first day, and the
    serials in an order the watch names do not give, so "by serial" is not "by name"."""
    assert [(row["day"], row["watch"]) for row in ROWS] == [(day, watch) for _f, _i, day, watch in AC9_ROWS]
    assert len({(row["day"], row["watch_serial"]) for row in ROWS}) == 4
    assert sorted(SERIAL, key=SERIAL.get) == ["fr945_lte", "fr235"] and sorted(SERIAL) == ["fr235", "fr945_lte"]
    assert ROWS == sorted(ROWS, key=lambda row: (row["day"], row["watch_serial"]))
    assert ROWS != sorted(ROWS, key=lambda row: (row["watch_serial"], row["day"]))
    assert ROWS != sorted(ROWS, key=lambda row: (row["day"], row["watch"]))
    # Each state is served, and no AC9 row has a null 7-day figure: the hand-built file has that one.
    assert {row["state"] for row in ROWS} == {"settled", "not_final"}
    assert all(row["garmin_7day_avg_bpm"] is not None for row in ROWS)


def test_all_rows_ordered_by_day_then_serial() -> None:
    """AC9: every stored row, by ``day`` then ``watch_serial`` ascending, whatever order the files
    arrived in. On 2022-12-25 the ``fr945_lte`` row comes first: its serial is the smaller."""
    with TestClient(app) as client:
        _post_all(client)
        body = _get(client)
        with_an_unknown_parameter = _get(client, limit="1", offset="2")

    print(f"  served: {_keys(body)}")
    assert set(body) == {"rows"}
    assert [(row["day"], row["watch"]) for row in body["rows"]] == [
        ("2022-12-25", "fr945_lte"),
        ("2022-12-25", "fr235"),
        ("2025-05-15", "fr945_lte"),
        ("2025-05-16", "fr945_lte"),
    ]
    assert body == {"rows": ROWS}
    # The store holds them in the order they were posted, which is not the served order.
    conn = db.get_connection()
    try:
        as_stored = [tuple(row) for row in conn.execute(f"SELECT day, watch FROM {TABLE} ORDER BY rowid")]
    finally:
        conn.close()
    print(f"  stored, by rowid: {as_stored}")
    assert as_stored != [(row["day"], row["watch"]) for row in ROWS]
    assert sorted(as_stored) == sorted((row["day"], row["watch"]) for row in ROWS)
    # No pagination: a parameter the route does not name changes nothing.
    assert with_an_unknown_parameter == body


def test_a_row_has_every_column_but_file_time_created() -> None:
    """AC9: a served row has the stored row's columns in their order, less ``file_time_created``,
    which every stored row here holds a value for and no byte of the reply carries."""
    with TestClient(app) as client:
        _post_all(client)
        response = client.get(PATH)
    assert response.status_code == 200, response.text
    rows = response.json()["rows"]
    conn = db.get_connection()
    try:
        stored = db.list_resting_hr(conn)
    finally:
        conn.close()

    print(f"  served keys: {[list(row) for row in rows]}")
    assert len(rows) == len(stored) == 4
    # The column is absent by its key and by the exact key list below. Its value is not searched
    # for in the reply: a file made at the instant of its last reading has a creation time equal
    # to a served reading time, so a value search would find a time the reply rightly carries.
    served_times = {datetime.fromisoformat(row["reading_time"]) for row in rows}
    apart = [datetime.fromisoformat(row["file_time_created"]) not in served_times for row in stored]
    carried = [
        row["file_time_created"].replace("+00:00", "Z") in response.text
        for row, is_apart in zip(stored, apart, strict=True)
        if is_apart
    ]
    print(f"  file times that are no served reading time: {sum(apart)} of 4; carried in the reply: {sum(carried)}")
    assert sum(apart) >= 1 and not any(carried)
    for served, kept in zip(rows, stored, strict=True):
        assert list(served) == ROW_KEYS
        assert list(kept) == [*ROW_KEYS, "file_time_created"]
        # The column is dropped by the route, not empty in the store.
        assert kept["file_time_created"] is not None
        # The other columns are served as stored, the reading time as the same instant.
        assert {key: served[key] for key in ROW_KEYS if key != "reading_time"} == {
            key: kept[key] for key in ROW_KEYS if key != "reading_time"
        }
        assert datetime.fromisoformat(served["reading_time"]) == datetime.fromisoformat(kept["reading_time"])
        assert served["reading_time"].endswith("Z")
    assert "file_time_created" not in response.text
    # The types the contract names: integers, a day and a UTC date-time as text, the state's two words.
    for row in rows:
        assert [type(row[key]) for key in ROW_KEYS] == [str, int, str, str, int, int, str, int], row["day"]
        assert row["state"] in ("settled", "not_final")


def test_a_row_without_a_7day_figure_serves_null_with_the_key_present() -> None:
    """A reading whose message has no 7-day figure is served with ``garmin_7day_avg_bpm: null``:
    the key is there, the value is null, and the row is whole."""
    with TestClient(app) as client:
        posted = client.post("/sessions", files={"file": ("upload.fit", _built_without_7day())})
        assert posted.status_code == 200, posted.text
        response = client.get(PATH)
    assert response.status_code == 200, response.text
    assert '"garmin_7day_avg_bpm":null' in response.text
    assert response.json() == {
        "rows": [
            {
                "day": BUILT_DAY,
                "watch_serial": BUILT_SERIAL,
                "watch": BUILT_WATCH,
                "state": "settled",
                "garmin_day_bpm": BUILT_DAY_BPM,
                "garmin_7day_avg_bpm": None,
                "reading_time": _served_time(LOCAL_MIDNIGHT_5TH - BUILT_OFFSET),
                "utc_offset_s": BUILT_OFFSET_S,
            }
        ]
    }
    assert list(response.json()["rows"][0]) == ROW_KEYS


def test_since_and_until_on_one_day_serve_that_days_two_rows() -> None:
    """AC9: ``since`` and ``until`` are both inclusive, so one day given as both serves that
    day's rows: two watches on 2022-12-25, one on 2025-05-15."""
    with TestClient(app) as client:
        _post_all(client)
        one_day = _get(client, since="2022-12-25", until="2022-12-25")
        a_later_day = _get(client, since="2025-05-15", until="2025-05-15")
        until_alone = _get(client, until="2022-12-25")
        until_the_15th = _get(client, until="2025-05-15")
        the_whole_span = _get(client, since="2022-12-25", until="2025-05-16")
        inside_the_span = _get(client, since="2022-12-26", until="2025-05-15")

    print(f"  one day: {_keys(one_day)}; a later day: {_keys(a_later_day)}; until alone: {_keys(until_alone)}")
    assert one_day == {"rows": ROWS[:2]}
    assert a_later_day == {"rows": ROWS[2:3]}
    assert until_alone == {"rows": ROWS[:2]}
    assert until_the_15th == {"rows": ROWS[:3]}
    assert the_whole_span == {"rows": ROWS}
    assert inside_the_span == {"rows": ROWS[2:3]}


def test_since_alone_serves_the_rows_from_that_day() -> None:
    """AC9: ``since=2025-05-16`` serves the one row of that day; ``since`` alone leaves the later
    side open and includes its own day."""
    with TestClient(app) as client:
        _post_all(client)
        last_day = _get(client, since="2025-05-16")
        from_the_15th = _get(client, since="2025-05-15")
        from_the_first_day = _get(client, since="2022-12-25")
        from_the_day_after = _get(client, since="2022-12-26")

    print(f"  since 2025-05-16: {_keys(last_day)}; since 2025-05-15: {_keys(from_the_15th)}")
    assert last_day == {"rows": ROWS[3:]}
    assert from_the_15th == {"rows": ROWS[2:]}
    assert from_the_first_day == {"rows": ROWS}
    assert from_the_day_after == {"rows": ROWS[2:]}


def test_an_empty_range_and_an_empty_table_serve_no_rows() -> None:
    """AC9: a range no row falls in, a table with no row and a store with no table are each a 200
    with ``rows: []``. The read does not make the table on a store that has none."""
    empty = {"rows": []}
    with TestClient(app) as client:
        # The app's start-up step made the table and nothing is posted yet: an empty table.
        assert _tables(TABLE) == 1
        assert _get(client) == empty
        assert _get(client, since="2022-12-25", until="2025-05-16") == empty
        assert _tables(TABLE) == 1
        # A range with no row, on a store that has rows.
        _post_all(client)
        served = len(_get(client)["rows"])
        print(f"  rows with no range: {served}")
        assert served == 4
        assert _get(client, since="2030-01-01") == empty
        assert _get(client, since="2025-05-17") == empty
        assert _get(client, until="2022-12-24") == empty
        assert _get(client, since="2022-12-26", until="2025-05-14") == empty


def test_a_store_with_no_table_serves_no_rows_and_gets_no_table() -> None:
    """No ``with``: the app's start-up step does not run, so the store has no table at all. The
    read serves ``rows: []`` and leaves the store without one; a refused read does too."""
    client = TestClient(app)
    assert _tables() == 0
    assert _get(client) == {"rows": []}
    assert _get(client, since="2022-12-25", until="2025-05-16") == {"rows": []}
    assert client.get(PATH, params={"since": "2022-12-5"}).status_code == 422
    print(f"  tables after three reads of a never-started store: {_tables()}")
    assert _tables() == 0


@pytest.mark.parametrize("message", OTHER_STORE_ERRORS)
def test_a_store_error_other_than_no_table_is_not_served_as_no_rows(
    monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    """Only a store that has no ``daily_resting_hr`` table yet is served as no rows. Any other
    store error, a locked store or another table's absence among them, is the bare 500 every
    route gives: a store that could not be read is never answered as a store with no data. The
    error is a stand-in's: ``db.list_resting_hr``, as the route reads it, is replaced by a
    function that raises it, on a started store that has the table."""
    assert NO_TABLE not in message
    calls: list[tuple] = []

    def refuse(conn: sqlite3.Connection, since=None, until=None) -> list[dict]:
        calls.append((since, until))
        raise sqlite3.OperationalError(message)

    with TestClient(app, raise_server_exceptions=False) as client:
        assert _tables(TABLE) == 1
        assert _get(client) == {"rows": []}
        monkeypatch.setattr(db, "list_resting_hr", refuse)
        response = client.get(PATH)

    print(f"  {message!r}: status {response.status_code}, stand-in calls {len(calls)}")
    assert response.status_code == 500, response.status_code
    assert "rows" not in response.text
    assert response.text == "Internal Server Error"
    assert calls == [(None, None)]


@pytest.mark.parametrize("label", list(NOT_A_DATE))
def test_a_malformed_since_is_422_on_since(label: str) -> None:
    """AC9: a ``since`` that is not a ``YYYY-MM-DD`` calendar date is a 422 ``value_error`` on
    ``["query", "since"]``, alone or beside a good ``until``, and beside a bad ``until`` too:
    ``since`` is read first and one entry is served."""
    value = NOT_A_DATE[label]
    with TestClient(app) as client:
        _post_all(client, "rhr_two_watches_fr945")
        alone = client.get(PATH, params={"since": value})
        beside_until = client.get(PATH, params={"since": value, "until": "2025-05-16"})
        both_bad = client.get(PATH, params={"since": value, "until": "2022-02-30"})

    entry = _refusal(alone, "since", value)
    print(f"  since {value!a}: {entry['msg']!a}")
    if label in OFF_PATTERN:
        assert entry["msg"] == f"Value error, {value!r} is not a YYYY-MM-DD date"
    assert _refusal(beside_until, "since", value) == entry
    assert _refusal(both_bad, "since", value) == entry


def test_the_values_ac9_names_are_refused() -> None:
    """AC9's own three values, each sent alone on the parameter AC9 names it on, typed as AC9
    writes them: ``since=2022-12-5`` is a 422 ``value_error`` on ``["query", "since"]``, and
    ``until=20221225`` and ``until=2022-02-30`` are each one on ``["query", "until"]``. The
    table above holds each of the three, so the two tests that walk it send them too."""
    assert NOT_A_DATE["not-zero-padded"] == "2022-12-5"
    assert NOT_A_DATE["no-dashes"] == "20221225"
    assert NOT_A_DATE["february-30"] == "2022-02-30"
    assert set(NOT_A_DATE) > OFF_PATTERN
    with TestClient(app) as client:
        _post_all(client, "rhr_two_watches_fr945")
        # The store has a row a 200 would serve, so a refusal is not an empty read.
        served = len(_get(client)["rows"])
        assert served >= 1
        not_zero_padded = client.get(PATH, params={"since": "2022-12-5"})
        no_dashes = client.get(PATH, params={"until": "20221225"})
        february_30 = client.get(PATH, params={"until": "2022-02-30"})

    entries = [
        _refusal(not_zero_padded, "since", "2022-12-5"),
        _refusal(no_dashes, "until", "20221225"),
        _refusal(february_30, "until", "2022-02-30"),
    ]
    print(f"  rows a 200 would serve: {served}")
    for entry in entries:
        print(f"  {entry['loc']} {entry['input']!a}: {entry['msg']!a}")
    # The first two are off the pattern; the third has its shape and is no day of the calendar.
    assert entries[0]["msg"] == "Value error, '2022-12-5' is not a YYYY-MM-DD date"
    assert entries[1]["msg"] == "Value error, '20221225' is not a YYYY-MM-DD date"


@pytest.mark.parametrize("label", list(NOT_A_DATE))
def test_a_malformed_or_unreal_until_is_422_on_until(label: str) -> None:
    """AC9: ``until=20221225`` and ``until=2022-02-30`` (a well-formed day the calendar does not
    have) are each a 422 ``value_error`` on ``["query", "until"]``, alone or beside a good
    ``since``; so is every other value that is not a calendar date."""
    value = NOT_A_DATE[label]
    with TestClient(app) as client:
        _post_all(client, "rhr_two_watches_fr945")
        alone = client.get(PATH, params={"until": value})
        beside_since = client.get(PATH, params={"since": "2022-12-25", "until": value})

    entry = _refusal(alone, "until", value)
    print(f"  until {value!a}: {entry['msg']!a}")
    if label in OFF_PATTERN:
        assert entry["msg"] == f"Value error, {value!r} is not a YYYY-MM-DD date"
    assert _refusal(beside_since, "until", value) == entry


def test_since_after_until_is_422_on_since() -> None:
    """AC9: ``since`` after ``until`` is a 422 ``value_error`` on ``["query", "since"]``, not an
    empty 200, also when the store has rows on both days; equal days are a 200."""
    with TestClient(app) as client:
        _post_all(client)
        ac9 = client.get(PATH, params={"since": "2023-01-02", "until": "2023-01-01"})
        over_rows = client.get(PATH, params={"since": "2025-05-16", "until": "2025-05-15"})
        years_apart = client.get(PATH, params={"since": "2025-05-16", "until": "2022-12-25"})
        equal = client.get(PATH, params={"since": "2023-01-01", "until": "2023-01-01"})
        one_day_on = client.get(PATH, params={"since": "2023-01-01", "until": "2023-01-02"})

    entry = _refusal(ac9, "since", "2023-01-02")
    print(f"  {entry}")
    assert entry["msg"] == "Value error, since 2023-01-02 is after until 2023-01-01"
    assert _refusal(over_rows, "since", "2025-05-16")["msg"] == "Value error, since 2025-05-16 is after until 2025-05-15"
    _refusal(years_apart, "since", "2025-05-16")
    assert (equal.status_code, equal.json()) == (200, {"rows": []})
    assert (one_day_on.status_code, one_day_on.json()) == (200, {"rows": []})


def test_a_parameter_given_twice_is_read_by_its_last_value() -> None:
    """``since`` twice in one query: the last value is the one read, a refused one included."""
    with TestClient(app) as client:
        _post_all(client)
        good_last = client.get(f"{PATH}?since=2022-12-5&since=2025-05-16")
        bad_last = client.get(f"{PATH}?since=2025-05-16&since=2022-12-5")
    assert (good_last.status_code, good_last.json()) == (200, {"rows": ROWS[3:]})
    _refusal(bad_last, "since", "2022-12-5")


def test_the_read_writes_nothing(isolated_data_dir: Path) -> None:
    """Three reads, one of them refused, leave the store file's bytes and the data dir's listing
    as they were; so do three reads of a started store whose ``daily_resting_hr`` table was
    dropped, which is still without the table afterwards."""
    with TestClient(app) as client:
        _post_all(client)
        before = _store_state(isolated_data_dir)
        everything = client.get(PATH)
        ranged = client.get(PATH, params={"since": "2022-12-25", "until": "2025-05-15"})
        refused = client.get(PATH, params={"since": "2023-01-02", "until": "2023-01-01"})
        after = _store_state(isolated_data_dir)

    print(f"  before: {before[0][:12]} {before[1]}")
    print(f"  after:  {after[0][:12]} {after[1]}")
    assert (everything.status_code, ranged.status_code, refused.status_code) == (200, 200, 422)
    assert (len(everything.json()["rows"]), len(ranged.json()["rows"])) == (4, 3)
    assert before[1] and before[1][0][1] > 0
    assert after == before

    # The same store with the table dropped: the read finds no table and makes none.
    conn = db.get_connection()
    try:
        conn.execute(f"DROP TABLE {TABLE}")
        conn.commit()
    finally:
        conn.close()
    assert _tables(TABLE) == 0 and _tables() > 0
    without_the_table = _store_state(isolated_data_dir)
    assert without_the_table[0] != before[0]
    client = TestClient(app)
    replies = [
        client.get(PATH),
        client.get(PATH, params={"since": "2022-12-25", "until": "2025-05-15"}),
        client.get(PATH, params={"until": "2022-02-30"}),
    ]
    assert [reply.status_code for reply in replies] == [200, 200, 422]
    assert [reply.json() for reply in replies[:2]] == [{"rows": []}, {"rows": []}]
    print(f"  no table, after: {_store_state(isolated_data_dir)[0][:12]}, tables named {TABLE}: {_tables(TABLE)}")
    assert _store_state(isolated_data_dir) == without_the_table
    assert _tables(TABLE) == 0
