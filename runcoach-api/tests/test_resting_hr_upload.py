"""``POST /sessions`` with a watch's all-day (``monitoring_b``) file: F036 AC1 to AC7 and the repeat half of AC8.

Every upload is screened by ``imports.archive.screen_file_id``. A ``monitoring_b`` file is decoded
to its end with ``fit_parser.decode`` and read with ``daily_resting_hr.day_readings``, with or
without ``runs_and_captures_only``. Its readings are written by ``db.persist_resting_hr`` and the
reply is a 200 ``IngestRestingHr``; a file with no usable reading keeps the reply it had before the
route read such files; a file the decoder refuses is refused whole.

Where the expected values come from:

- **The acceptance criteria.** ``AC`` below holds, for each fixture a test posts, the day, state
  and two figures the feature's AC1 to AC5 write, typed as literals, and so are the offsets and
  the one reading time those criteria write. The watch of each file is the fixtures README's.
- **The rule's pinned table.** The two watch serials, and the reading time and creation time of
  each stored row, are taken from ``test_daily_resting_hr_rule.py`` (``FR235``, ``FR945`` and
  ``EXPECTED``), which is the one place a value read from a fixture is written. That module is
  loaded from its path, as the support modules are, so no serial is typed here.
- **The replies of before.** ``BEFORE_*`` are the status and body ``POST /sessions`` gave at commit
  ``8639fdf``, the last one before the route read ``monitoring_b`` files. Each was measured by
  posting the same bytes to the app of that commit in process, on a scratch store, and is typed
  here as a literal.
- **Made up.** The hand-built file of ``test_an_absent_7day_figure_is_served_as_null`` has a
  made-up serial, day and figure; ``tests/support/monitoring_fit.py`` writes it.

Every reply body is asserted whole, so a reply that gains, loses or renames a key goes red here,
and the rows are read with ``db.list_resting_hr`` and compared with every column.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api.ingestion import fit_parser
from runcoach_api.ingestion.daily_resting_hr import day_readings
from runcoach_api.main import app

TESTS = Path(__file__).parent
FIXTURES = TESTS / "fixtures"
MONITORING = FIXTURES / "monitoring"
SUPPORT = TESTS / "support"


def _load(name: str, path: Path | None = None):
    """``tests/`` is not a package (importlib mode), so a sibling module loads from its path."""
    spec = importlib.util.spec_from_file_location(name, path or SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


built = _load("monitoring_fit")
trim = _load("trim_fit_monitoring")
import_archive = _load("import_archive")
# The rule's test module, for its pinned table only; none of its tests is collected from here.
rule_pins = _load("daily_resting_hr_rule_pins", TESTS / "test_daily_resting_hr_rule.py")

#: watch name -> serial, from the rule's pinned table.
SERIAL: dict[str, int] = dict([rule_pins.FR235, rule_pins.FR945])

SWITCH = {"runs_and_captures_only": "true"}
CAPTURE = {"resting_capture": "true"}
BOTH = {**SWITCH, **CAPTURE}
ROUTES: dict[str, dict | None] = {"plain": None, "switch": SWITCH}

#: fixture -> (day, watch, state, day's-own figure, 7-day figure) of each reading, as AC1 to AC5
#: write them, in ``day`` order.
AC: dict[str, list[tuple[str, str, str, int, int]]] = {
    "rhr_fr235_settled": [("2021-06-14", "fr235", "settled", 51, 51)],
    "rhr_fr235_daytime": [("2021-06-14", "fr235", "not_final", 53, 51)],
    "rhr_two_watches_fr945": [("2022-12-25", "fr945_lte", "settled", 56, 59)],
    "rhr_two_watches_fr235": [("2022-12-25", "fr235", "settled", 66, 60)],
    "rhr_two_closings_first": [("2025-05-15", "fr945_lte", "settled", 52, 49)],
    "rhr_two_closings_second": [
        ("2025-05-15", "fr945_lte", "settled", 50, 49),
        ("2025-05-16", "fr945_lte", "not_final", 53, 49),
    ],
    "rhr_zone_change": [("2021-08-20", "fr235", "settled", 63, 55)],
    "rhr_odd_clock": [("2019-03-07", "fr235", "settled", 44, 50)],
}

# Measured at 8639fdf: a ``monitoring_b`` file sent without the switch reached the activity
# pipeline, which found no session in it. With ``resting_capture`` alone the reply was the same.
BEFORE_NO_SESSION = (
    400,
    {"detail": "sport could not be determined: no session or sport message found -- cannot determine sport"},
)
# With the switch (8639fdf): the file was skipped on its ``file_id`` alone.
SKIPPED_NON_ACTIVITY = {
    "skipped": True,
    "reason": "non_activity",
    "file_type": "monitoring_b",
    "filter_applied": True,
}
# Both flags (8639fdf, and unchanged): the check on the two flags comes before the file is read.
BOTH_FLAGS_422 = {
    "detail": [
        {
            "type": "value_error",
            "loc": ["body", "runs_and_captures_only"],
            "msg": "Value error, runs_and_captures_only cannot be combined with resting_capture",
            "input": True,
        }
    ]
}
RESTING_CAPTURE_422 = {
    "detail": [
        {
            "type": "value_error",
            "loc": ["body", "resting_capture"],
            "msg": "Value error, resting_capture cannot be declared for a monitoring file with a resting heart rate reading",
            "input": True,
        }
    ]
}
# ``rhr_fr235_settled`` cut just past its first reading: the decoder's reason for the committed
# fixture. At 8639fdf the pipeline gave this 400 without the switch; with it the file was skipped.
TRUNCATED_DETAIL = "file could not be parsed: expected 1 bytes, got 0 @ 141"
# Measured at 8639fdf, the bytes of each reply.
BEFORE_ACTIVITY = {
    "plain": b'{"session_id":"c5f50427f21507dcfa21adf0d041b150","quality_flags":[]}',
    "switch": b'{"session_id":"c5f50427f21507dcfa21adf0d041b150","quality_flags":[],"filter_applied":true}',
}
BEFORE_NIGHT = {
    "plain": b'{"session_id":"f866f4fe46b0a62f032a1a0f1c3fd435","quality_flags":[]}',
    "switch": b'{"session_id":"f866f4fe46b0a62f032a1a0f1c3fd435","quality_flags":[],"filter_applied":true}',
}

# The hand-built file: a made-up watch (the profile's number for the name "fr235"), day and figure.
BUILT_SERIAL = 1234567
BUILT_PRODUCT = 2431
BUILT_WATCH = "fr235"
BUILT_OFFSET_S = -25200
BUILT_CREATED = datetime(2031, 3, 5, 8, 0, 0, tzinfo=UTC)
BUILT_DAY_BPM = 47


def _fixture(name: str) -> bytes:
    return (MONITORING / f"{name}.fit").read_bytes()


def _truncated() -> bytes:
    """``rhr_fr235_settled`` cut just past its first resting-HR message."""
    data = _fixture("rhr_fr235_settled")
    cut = trim.first_reading_end(data)
    assert 0 < cut < len(data)
    return data[:cut]


def _built_without_7day() -> bytes:
    """One settled reading for 2031-03-04 with a day's-own figure and no 7-day figure."""
    offset = timedelta(seconds=BUILT_OFFSET_S)
    noon = datetime(2031, 3, 4, 19, 0, 0, tzinfo=UTC)
    local_midnight = datetime(2031, 3, 5, 0, 0, 0, tzinfo=UTC)
    return built.monitoring_file(
        BUILT_SERIAL,
        BUILT_PRODUCT,
        BUILT_CREATED,
        [
            built.MonitoringInfo(noon, noon + offset),
            built.Reading(local_midnight - offset, BUILT_DAY_BPM, None),
        ],
    )


NO_READING_FILES = {
    "rhr_no_day_value": lambda: _fixture("rhr_no_day_value"),
    "rhr_strap_no_reading": lambda: _fixture("rhr_strap_no_reading"),
    "minimal_fit(32)": lambda: import_archive.minimal_fit(32),
}


def _post(client: TestClient, raw: bytes, data: dict | None = None):
    return client.post("/sessions", files={"file": ("upload.fit", raw)}, data=data)


def _entry(fixture: str, change: str, index: int = 0) -> dict:
    """One ``days`` entry of the reply to ``fixture``: the file's reading and what was done."""
    day, watch, state, day_bpm, week_avg_bpm = AC[fixture][index]
    return {
        "day": day,
        "watch": watch,
        "watch_serial": SERIAL[watch],
        "state": state,
        "garmin_day_bpm": day_bpm,
        "garmin_7day_avg_bpm": week_avg_bpm,
        "change": change,
    }


def _reply(filter_applied: bool, *entries: dict) -> dict:
    return {
        "resting_hr": True,
        "file_type": "monitoring_b",
        "filter_applied": filter_applied,
        "days": list(entries),
    }


def _row(fixture: str, index: int = 0) -> dict:
    """The stored row ``fixture``'s reading writes, every column, as ``db.list_resting_hr`` gives it."""
    day, watch, state, day_bpm, week_avg_bpm = AC[fixture][index]
    pinned = rule_pins.EXPECTED[fixture][index]
    return {
        "day": day,
        "watch_serial": SERIAL[watch],
        "watch": watch,
        "state": state,
        "garmin_day_bpm": day_bpm,
        "garmin_7day_avg_bpm": week_avg_bpm,
        "reading_time": pinned.reading_time.isoformat(),
        "utc_offset_s": pinned.utc_offset_s,
        "file_time_created": pinned.file_time_created.isoformat(),
    }


def _rows() -> list[dict]:
    conn = db.get_connection()
    try:
        db.init_schema(conn)
        return db.list_resting_hr(conn)
    finally:
        conn.close()


def _sessions() -> int:
    conn = db.get_connection()
    try:
        db.init_schema(conn)
        return conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    finally:
        conn.close()


def test_every_fixture_this_module_posts_has_the_readings_its_table_names() -> None:
    """The guard on ``AC``: each fixture gives as many readings as its entry lists, and each
    no-reading file gives none, so a test below never reads a row of the pinned table that is
    not there."""
    for fixture, readings in AC.items():
        assert len(day_readings(fit_parser.decode(_fixture(fixture)))) == len(readings), fixture
    for name, make in NO_READING_FILES.items():
        assert day_readings(fit_parser.decode(make())) == [], name


# ---------------------------------------------------------------------------
# AC1: a settled day
# ---------------------------------------------------------------------------


def test_a_settled_day_with_the_switch() -> None:
    with TestClient(app) as client:
        response = _post(client, _fixture("rhr_fr235_settled"), SWITCH)
    assert response.status_code == 200, response.text
    assert response.json() == _reply(True, _entry("rhr_fr235_settled", "stored"))
    rows = _rows()
    assert rows == [_row("rhr_fr235_settled")]
    # AC1 writes these two: the reading is the closing one, on the watch's own clock.
    assert rows[0]["reading_time"] == "2021-06-15T07:00:00+00:00"
    assert rows[0]["utc_offset_s"] == -25200
    assert _sessions() == 0


def test_the_same_file_without_the_switch_has_filter_applied_false() -> None:
    with TestClient(app) as client:
        response = _post(client, _fixture("rhr_fr235_settled"))
    assert response.status_code == 200, response.text
    assert response.json() == _reply(False, _entry("rhr_fr235_settled", "stored"))
    assert _rows() == [_row("rhr_fr235_settled")]
    assert _sessions() == 0


# ---------------------------------------------------------------------------
# AC2: not final, then settled, in either order
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_daytime_then_closing_updates_the_day(route: str) -> None:
    applied = route == "switch"
    with TestClient(app) as client:
        first = _post(client, _fixture("rhr_fr235_daytime"), ROUTES[route])
        assert first.status_code == 200, first.text
        assert first.json() == _reply(applied, _entry("rhr_fr235_daytime", "stored"))
        assert _rows() == [_row("rhr_fr235_daytime")]
        second = _post(client, _fixture("rhr_fr235_settled"), ROUTES[route])
    assert second.status_code == 200, second.text
    assert second.json() == _reply(applied, _entry("rhr_fr235_settled", "updated"))
    assert _rows() == [_row("rhr_fr235_settled")]


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_closing_then_daytime_is_unchanged_and_shows_the_files_reading(route: str) -> None:
    applied = route == "switch"
    with TestClient(app) as client:
        first = _post(client, _fixture("rhr_fr235_settled"), ROUTES[route])
        assert first.status_code == 200, first.text
        second = _post(client, _fixture("rhr_fr235_daytime"), ROUTES[route])
    assert second.status_code == 200, second.text
    # The entry is the daytime file's own reading (not final, its own figure); the row is the
    # closing file's, which stands.
    shown = _entry("rhr_fr235_daytime", "unchanged")
    assert (shown["state"], shown["garmin_day_bpm"], shown["garmin_7day_avg_bpm"]) == ("not_final", 53, 51)
    assert second.json() == _reply(applied, shown)
    (row,) = _rows()
    assert row == _row("rhr_fr235_settled")
    assert (row["state"], row["garmin_day_bpm"], row["garmin_7day_avg_bpm"]) == ("settled", 51, 51)


# ---------------------------------------------------------------------------
# AC3: two watches
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("order", [("fr945", "fr235"), ("fr235", "fr945")], ids=["fr945 first", "fr235 first"])
def test_two_watches_keep_two_rows(order: tuple[str, str]) -> None:
    with TestClient(app) as client:
        for watch in order:
            fixture = f"rhr_two_watches_{watch}"
            response = _post(client, _fixture(fixture), SWITCH)
            assert response.status_code == 200, response.text
            assert response.json() == _reply(True, _entry(fixture, "stored"))
    rows = _rows()
    # One day, two rows, the lower serial first whichever file came first.
    assert rows == [_row("rhr_two_watches_fr945"), _row("rhr_two_watches_fr235")]
    assert [(row["day"], row["watch"]) for row in rows] == [("2022-12-25", "fr945_lte"), ("2022-12-25", "fr235")]


# ---------------------------------------------------------------------------
# AC4: a later closing reading, and two days in one file
# ---------------------------------------------------------------------------


def test_a_later_closing_reading_and_two_days_in_one_file() -> None:
    with TestClient(app) as client:
        first = _post(client, _fixture("rhr_two_closings_first"), SWITCH)
        assert first.status_code == 200, first.text
        assert first.json() == _reply(True, _entry("rhr_two_closings_first", "stored"))
        assert _rows() == [_row("rhr_two_closings_first")]
        second = _post(client, _fixture("rhr_two_closings_second"), SWITCH)
    assert second.status_code == 200, second.text
    body = second.json()
    assert [entry["day"] for entry in body["days"]] == ["2025-05-15", "2025-05-16"]
    assert body == _reply(
        True,
        _entry("rhr_two_closings_second", "updated", 0),
        _entry("rhr_two_closings_second", "stored", 1),
    )
    assert _rows() == [_row("rhr_two_closings_second", 0), _row("rhr_two_closings_second", 1)]


def test_the_reverse_order_leaves_the_same_rows() -> None:
    with TestClient(app) as client:
        second = _post(client, _fixture("rhr_two_closings_second"))
        assert second.status_code == 200, second.text
        assert second.json() == _reply(
            False,
            _entry("rhr_two_closings_second", "stored", 0),
            _entry("rhr_two_closings_second", "stored", 1),
        )
        first = _post(client, _fixture("rhr_two_closings_first"))
    assert first.status_code == 200, first.text
    assert first.json() == _reply(False, _entry("rhr_two_closings_first", "unchanged"))
    assert _rows() == [_row("rhr_two_closings_second", 0), _row("rhr_two_closings_second", 1)]


# ---------------------------------------------------------------------------
# AC5: the watch's clock
# ---------------------------------------------------------------------------


def test_the_zone_change_file_uses_the_offset_in_force() -> None:
    with TestClient(app) as client:
        response = _post(client, _fixture("rhr_zone_change"), SWITCH)
    assert response.status_code == 200, response.text
    assert response.json() == _reply(True, _entry("rhr_zone_change", "stored"))
    (row,) = _rows()
    assert row == _row("rhr_zone_change")
    assert (row["day"], row["state"], row["utc_offset_s"]) == ("2021-08-20", "settled", -14400)


def test_the_odd_clock_file_is_taken_as_written() -> None:
    with TestClient(app) as client:
        response = _post(client, _fixture("rhr_odd_clock"), SWITCH)
    assert response.status_code == 200, response.text
    assert response.json() == _reply(True, _entry("rhr_odd_clock", "stored"))
    (row,) = _rows()
    assert row == _row("rhr_odd_clock")
    assert (row["day"], row["state"], row["utc_offset_s"]) == ("2019-03-07", "settled", 39240)


def test_an_absent_7day_figure_is_served_as_null() -> None:
    """A reading with no 7-day figure keeps the key, as null, in the reply and in the row."""
    with TestClient(app) as client:
        response = _post(client, _built_without_7day(), SWITCH)
    assert response.status_code == 200, response.text
    assert response.json() == _reply(
        True,
        {
            "day": "2031-03-04",
            "watch": BUILT_WATCH,
            "watch_serial": BUILT_SERIAL,
            "state": "settled",
            "garmin_day_bpm": BUILT_DAY_BPM,
            "garmin_7day_avg_bpm": None,
            "change": "stored",
        },
    )
    assert _rows() == [
        {
            "day": "2031-03-04",
            "watch_serial": BUILT_SERIAL,
            "watch": BUILT_WATCH,
            "state": "settled",
            "garmin_day_bpm": BUILT_DAY_BPM,
            "garmin_7day_avg_bpm": None,
            "reading_time": "2031-03-05T07:00:00+00:00",
            "utc_offset_s": BUILT_OFFSET_S,
            "file_time_created": "2031-03-05T08:00:00+00:00",
        }
    ]


# ---------------------------------------------------------------------------
# AC6: no usable reading
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(NO_READING_FILES))
def test_no_usable_reading_is_non_activity_with_the_switch(name: str) -> None:
    with TestClient(app) as client:
        stored = _post(client, _fixture("rhr_fr235_settled"), SWITCH)
        assert stored.status_code == 200, stored.text
        before = _rows()
        response = _post(client, NO_READING_FILES[name](), SWITCH)
    assert response.status_code == 200, response.text
    assert response.json() == SKIPPED_NON_ACTIVITY
    assert _rows() == before == [_row("rhr_fr235_settled")]
    assert _sessions() == 0


@pytest.mark.parametrize("name", sorted(NO_READING_FILES))
def test_no_usable_reading_without_the_switch_replies_as_before(name: str) -> None:
    with TestClient(app) as client:
        stored = _post(client, _fixture("rhr_fr235_settled"))
        assert stored.status_code == 200, stored.text
        before = _rows()
        response = _post(client, NO_READING_FILES[name]())
    assert (response.status_code, response.json()) == BEFORE_NO_SESSION
    assert _rows() == before == [_row("rhr_fr235_settled")]
    assert _sessions() == 0


@pytest.mark.parametrize("name", sorted(NO_READING_FILES))
def test_resting_capture_with_no_reading_replies_as_before(name: str) -> None:
    """With no reading there is nothing the declaration contradicts: the reply of before, not the 422."""
    with TestClient(app) as client:
        response = _post(client, NO_READING_FILES[name](), CAPTURE)
    assert (response.status_code, response.json()) == BEFORE_NO_SESSION
    assert _rows() == []
    assert _sessions() == 0


# ---------------------------------------------------------------------------
# AC7: refusals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("data", [None, SWITCH, CAPTURE], ids=["plain", "switch", "resting_capture"])
def test_a_truncated_file_is_400_with_or_without_the_switch(data: dict | None) -> None:
    """The cut is past the file's first reading and the file is still refused whole. With
    ``resting_capture`` the decode fault comes first: the reading is never known."""
    with TestClient(app) as client:
        response = _post(client, _truncated(), data)
    assert response.status_code == 400, response.text
    assert response.json() == {"detail": TRUNCATED_DETAIL}
    assert _rows() == []
    assert _sessions() == 0


@pytest.mark.parametrize("data", [None, SWITCH, CAPTURE], ids=["plain", "switch", "resting_capture"])
@pytest.mark.parametrize("byte", [-1, -2], ids=["last byte", "byte before last"])
def test_a_file_whose_crc_does_not_match_is_400_and_writes_no_row(byte: int, data: dict | None) -> None:
    """Every message of the file reads, its reading included, and the file is still refused whole:
    the footer's CRC is checked when the decoder reaches the file's end."""
    raw = bytearray(_fixture("rhr_fr235_settled"))
    raw[byte] ^= 0xFF
    with TestClient(app) as client:
        response = _post(client, bytes(raw), data)
    assert response.status_code == 400, response.text
    assert response.json()["detail"].startswith("file could not be parsed: mismatching CRC in FIT footer")
    assert _rows() == []
    assert _sessions() == 0


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_a_file_over_a_decode_ceiling_is_413_and_writes_no_row(route: str, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _fixture("rhr_fr235_settled")
    count = len(fit_parser.decode(raw))
    assert count > 1
    # The decoder reads the ceiling when it runs, so one below the file's count refuses the file.
    monkeypatch.setattr(fit_parser, "MAX_DATA_MESSAGES", count - 1)
    with TestClient(app) as client:
        response = _post(client, raw, ROUTES[route])
    assert response.status_code == 413, response.text
    assert response.json() == {
        "detail": f"upload exceeds the limit of {count - 1} data messages (reached {count})"
    }
    assert _rows() == []
    assert _sessions() == 0


def test_resting_capture_with_a_reading_is_422_and_writes_nothing() -> None:
    with TestClient(app) as client:
        response = _post(client, _fixture("rhr_fr235_settled"), CAPTURE)
    assert response.status_code == 422, response.text
    assert response.json() == RESTING_CAPTURE_422
    assert _rows() == []
    assert _sessions() == 0


BOTH_FLAGS_FILES = {
    "reading": lambda: _fixture("rhr_fr235_settled"),
    "truncated": _truncated,
    "no reading": lambda: import_archive.minimal_fit(32),
}


@pytest.mark.parametrize("name", sorted(BOTH_FLAGS_FILES))
def test_both_flags_is_the_422_on_the_switch(name: str) -> None:
    """The check on the two flags comes before the file is read, whatever the file holds."""
    with TestClient(app) as client:
        response = _post(client, BOTH_FLAGS_FILES[name](), BOTH)
    assert response.status_code == 422, response.text
    assert response.json() == BOTH_FLAGS_422
    assert _rows() == []
    assert _sessions() == 0


# ---------------------------------------------------------------------------
# AC8: a repeat
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_a_repeat_is_200_unchanged_never_409(route: str) -> None:
    applied = route == "switch"
    raw = _fixture("rhr_two_closings_second")
    unchanged = _reply(
        applied,
        _entry("rhr_two_closings_second", "unchanged", 0),
        _entry("rhr_two_closings_second", "unchanged", 1),
    )
    with TestClient(app) as client:
        first = _post(client, raw, ROUTES[route])
        assert first.status_code == 200, first.text
        stored = _rows()
        assert stored == [_row("rhr_two_closings_second", 0), _row("rhr_two_closings_second", 1)]
        for _ in range(2):
            again = _post(client, raw, ROUTES[route])
            assert again.status_code == 200, again.text
            assert again.json() == unchanged
            assert _rows() == stored


def test_a_failed_write_leaves_no_row_of_the_file() -> None:
    """All rows of one file are written in one transaction: when the store refuses the second
    day, the first is not kept. The refusal is the store's own (a trigger on the scratch store),
    so the route and ``db.persist_resting_hr`` run as shipped."""
    raw = _fixture("rhr_two_closings_second")
    second_day = AC["rhr_two_closings_second"][1][0]
    with TestClient(app, raise_server_exceptions=False) as client:
        conn = db.get_connection()
        try:
            conn.execute(
                "CREATE TRIGGER refuse_second_day BEFORE INSERT ON daily_resting_hr"
                f" WHEN NEW.day = '{second_day}'"
                " BEGIN SELECT RAISE(ABORT, 'refused by the test'); END"
            )
            conn.commit()
        finally:
            conn.close()
        refused = _post(client, raw, SWITCH)
        assert refused.status_code == 500, refused.text
        assert _rows() == []

        # Without the trigger the same bytes store both days: the refusal was the trigger's.
        conn = db.get_connection()
        try:
            conn.execute("DROP TRIGGER refuse_second_day")
            conn.commit()
        finally:
            conn.close()
        stored = _post(client, raw, SWITCH)
    assert stored.status_code == 200, stored.text
    assert [entry["change"] for entry in stored.json()["days"]] == ["stored", "stored"]
    assert _rows() == [_row("rhr_two_closings_second", 0), _row("rhr_two_closings_second", 1)]


# ---------------------------------------------------------------------------
# Other files reply as before
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_an_activity_and_a_night_reply_as_before(route: str) -> None:
    with TestClient(app) as client:
        activity = _post(client, (FIXTURES / "sample_run.fit").read_bytes(), ROUTES[route])
        night = _post(client, (FIXTURES / "nights" / "night_recent.fit").read_bytes(), ROUTES[route])
    assert (activity.status_code, activity.content) == (201, BEFORE_ACTIVITY[route])
    assert (night.status_code, night.content) == (201, BEFORE_NIGHT[route])
    assert _rows() == []
    assert _sessions() == 2


TAILS = {"sixteen 0xFF": b"\xff" * 16, "seven letters": b"garbage", "one zero": b"\x00"}


@pytest.mark.parametrize("tail", sorted(TAILS))
@pytest.mark.parametrize("route", sorted(ROUTES))
def test_bytes_after_the_crc_are_answered_as_for_an_activity(route: str, tail: str) -> None:
    """A file with bytes after its CRC: the decoder's header error for the tail is one the route
    maps to no status, for an activity and for a monitoring file alike. Measured at 8639fdf: an
    activity with such a tail escaped as a 500 with and without the switch, and so did a
    monitoring file without it. A monitoring file is now decoded to its end with the switch too,
    so it gets the same answer there, and nothing is written. The route adds no mapping."""
    with TestClient(app, raise_server_exceptions=False) as client:
        activity = _post(client, (FIXTURES / "sample_run.fit").read_bytes() + TAILS[tail], ROUTES[route])
        monitoring = _post(client, _fixture("rhr_fr235_settled") + TAILS[tail], ROUTES[route])
    assert (activity.status_code, activity.text) == (500, "Internal Server Error")
    assert (monitoring.status_code, monitoring.text) == (500, "Internal Server Error")
    assert _rows() == []
    assert _sessions() == 0
