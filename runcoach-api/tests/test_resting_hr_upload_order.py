"""Any order of the same all-day files ends in one identical table: the order test of F036 AC8.

The F036 reference's section 2 says a reading replaces the stored row of its (day, watch serial)
only when it ranks strictly higher, "so upload order never changes the rows". This module posts
one fixed set of ``monitoring_b`` files through ``POST /sessions`` in each of a fixed list of
orders, every order to a temporary store of its own, and compares the tables: the rows
``db.list_resting_hr`` gives, in key order, with every column (``file_time_created`` included).

**The set.** The twelve committed fixtures of ``fixtures/monitoring/`` that carry a reading (the
fixtures README names them), eighteen hand-built files in nine pairs, and three hand-built files
with no usable reading. The real fixtures reach the first two rank steps only, and no real pair
differs on one step alone. Each hand-built pair shares one (day, serial) of its own and is decided
on the step it is named for; every pair but the ``state`` one differs in that one column and in no
other (two readings cannot differ in their state alone: the state follows from the reading's time
and the watch's clock offset).

**The orders** are made by a fixed rule from the set's written order (``_fixed_orders``): turns of
the list, each also backwards, and two regroupings, each also backwards. Nothing is drawn by
chance, so a failure names an order that can be posted again.

**The check** is ``check``, one helper with three parts, each reporting the (day, serial) keys it
finds wrong:

- *the tables*: a key whose row is not the same in the table of every order;
- *the built winner*: a key of a hand-built pair whose standing row is not the reading of the
  file the pair was built to rank higher. The test wrote both files, so it knows which: the
  expectation is the pair's own ``higher`` file, not a ranking worked out here;
- *the repeat*: in one fixed order every file is posted a second time after the first pass. A
  key some second reply names with a change other than ``unchanged``, or whose row is not the
  same before and after, is reported.

The real test asserts the check finds nothing. The planted tests replace the rule the store
writes by, post the first order (with its repeat) and its reverse, and assert on what the same
helper returns. A comparison of tables across orders cannot see every wrong rule, which is why
the check has the other two parts. A rule that lets an equal reading replace writes the same row
again (two readings that tie are equal column for column), so every order still ends in one
table: the repeat sees it. A key without its ``state`` step still ranks any two different
readings one way (the state follows from the reading's time and the clock offset, which later
steps read), so the table is wrong but the same in every order: the built winner sees it.

**The name that is replaced.** ``db`` binds the rule at import, as
``from ...daily_resting_hr import outranks as _outranks``, and ``persist_resting_hr`` calls that
name. So a planted rule replaces ``db._outranks``; replacing ``daily_resting_hr.outranks`` would
leave the store on the real rule. Each stand-in counts its calls and each planted test asserts the
count, so a planted rule that is never called cannot pass. ``day_readings`` keeps the real rule
for a file's own best reading of a day: the planted rule is the store's only.

**Where the values come from.** No value of a fixture is typed here: the real files' readings
are read at run time and tables are compared with each other. The hand-built files are a made-up
watch's: made-up serials, product numbers the decoder's profile gives no name, days in 2033 and
made-up figures. ``test_no_made_up_value_is_a_real_fixtures`` compares them with the real
fixtures' readings. ``tests/support/monitoring_fit.py`` writes the files.

Every file is posted with ``runs_and_captures_only``, as the sync posts, so a file with no usable
reading is answered 200 ``IngestSkipped`` and every post of every order can be asserted 200.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from fitdecode import profile
from runcoach_api import db
from runcoach_api.config import AppConfig
from runcoach_api.ingestion import daily_resting_hr, fit_parser
from runcoach_api.ingestion.daily_resting_hr import DayReading, day_readings
from runcoach_api.main import app

TESTS = Path(__file__).parent
MONITORING = TESTS / "fixtures" / "monitoring"
SUPPORT = TESTS / "support"


def _load(name: str):
    """``tests/`` is not a package (importlib mode), so a support module loads from its path."""
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


built = _load("monitoring_fit")

SWITCH = {"runs_and_captures_only": "true"}
SKIPPED_NON_ACTIVITY = {
    "skipped": True,
    "reason": "non_activity",
    "file_type": "monitoring_b",
    "filter_applied": True,
}
#: The table's columns, in the order of the reference's section 3.
COLUMNS = (
    "day",
    "watch_serial",
    "watch",
    "state",
    "garmin_day_bpm",
    "garmin_7day_avg_bpm",
    "reading_time",
    "utc_offset_s",
    "file_time_created",
)

#: The fixtures README's twelve files that carry a reading.
REAL_FIXTURES = (
    "rhr_fr235_daytime",
    "rhr_fr235_daytime_only",
    "rhr_fr235_settled",
    "rhr_fr945_same_day_settled",
    "rhr_fr945_settled",
    "rhr_last_day_not_final",
    "rhr_odd_clock",
    "rhr_two_closings_first",
    "rhr_two_closings_second",
    "rhr_two_watches_fr235",
    "rhr_two_watches_fr945",
    "rhr_zone_change",
)

# ---------------------------------------------------------------------------
# The seven rank steps, written here from the reference's section 2
# ---------------------------------------------------------------------------

_BEFORE_ANY = datetime.min.replace(tzinfo=UTC)

#: step name -> the reading's value on that step; the larger value ranks higher. An absent
#: creation time and an absent 7-day figure rank lowest.
STEPS: dict[str, Callable[[DayReading], Any]] = {
    "state": lambda reading: reading.state == "settled",
    "reading_time": lambda reading: reading.reading_time,
    "file_time_created": lambda reading: (
        reading.file_time_created is not None,
        reading.file_time_created or _BEFORE_ANY,
    ),
    "garmin_day_bpm": lambda reading: reading.garmin_day_bpm,
    "garmin_7day_avg_bpm": lambda reading: (
        reading.garmin_7day_avg_bpm is not None,
        reading.garmin_7day_avg_bpm or 0,
    ),
    "utc_offset_s": lambda reading: reading.utc_offset_s,
    "watch": lambda reading: reading.watch,
}
STEP_NAMES = tuple(STEPS)


def _key(reading: DayReading, without: str | None = None) -> tuple:
    """The reading's rank by the seven steps in order, or by the six left when one is removed."""
    return tuple(value(reading) for step, value in STEPS.items() if step != without)


# ---------------------------------------------------------------------------
# The hand-built files: a made-up watch, days in May 2033
# ---------------------------------------------------------------------------

SERIAL = 1618033
#: The serial of the two unusable files that have one: no row may carry it.
UNUSABLE_SERIAL = 1414213
#: Product numbers the decoder's profile gives no name, so the watch is named by the number.
PRODUCT = 64990
OTHER_PRODUCT = 64991
OFFSET_S = -10800
CREATED = datetime(2033, 6, 1, 4, 0, 0, tzinfo=UTC)
DAY_BPM = 91
WEEK_AVG_BPM = 83
_ONE_HOUR = timedelta(hours=1)


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    """A UTC time of May 2033."""
    return datetime(2033, 5, day, hour, minute, 0, tzinfo=UTC)


def _file(
    reading_utc: datetime,
    *,
    offset_s: int = OFFSET_S,
    created: datetime | None = CREATED,
    day_bpm: int = DAY_BPM,
    week_avg_bpm: int | None = WEEK_AVG_BPM,
    product: int = PRODUCT,
    serial: int | None = SERIAL,
) -> bytes:
    """A file of one clock message, stamped an hour before the reading, and the one reading.

    The watch's wall clock is UTC plus ``offset_s``: with the default, three hours behind.
    """
    info_utc = reading_utc - _ONE_HOUR
    info = built.MonitoringInfo(info_utc, info_utc + timedelta(seconds=offset_s))
    reading = built.Reading(reading_utc, day_bpm, week_avg_bpm)
    return built.monitoring_file(serial, product, created, [info, reading])


@dataclass(frozen=True)
class BuiltPair:
    """Two hand-built files with one reading each for one (day, serial) of their own."""

    #: the rank step the pair is decided on
    step: str
    what: str
    lower: bytes
    higher: bytes

    @property
    def labels(self) -> tuple[str, str]:
        return (f"built, {self.what}: lower", f"built, {self.what}: higher")


#: Every pair has a day of its own (the local day of both its readings).
BUILT_PAIRS = (
    # Day 2. The closing reading is written at local midnight on a clock two hours ahead (22:00
    # UTC on the 2nd). The other is written an hour later, at 22:00 on a clock an hour behind
    # (23:00 UTC on the 2nd): not final. The state step and the reading-time step point opposite
    # ways, and the settled one stands.
    BuiltPair(
        "state",
        "a not-final reading later than the closing one",
        lower=_file(_at(2, 23), offset_s=-3600),
        higher=_file(_at(2, 22), offset_s=7200),
    ),
    # Day 4: 10:00 and 15:00 local, both not final.
    BuiltPair("reading_time", "a later reading", lower=_file(_at(4, 13)), higher=_file(_at(4, 18))),
    BuiltPair(
        "file_time_created",
        "a later creation time",
        lower=_file(_at(6, 15)),
        higher=_file(_at(6, 15), created=CREATED + _ONE_HOUR),
    ),
    BuiltPair(
        "file_time_created",
        "no creation time against one",
        lower=_file(_at(8, 15), created=None),
        higher=_file(_at(8, 15)),
    ),
    BuiltPair(
        "garmin_day_bpm",
        "a larger day figure",
        lower=_file(_at(10, 15)),
        higher=_file(_at(10, 15), day_bpm=DAY_BPM + 3),
    ),
    BuiltPair(
        "garmin_7day_avg_bpm",
        "a larger 7-day figure",
        lower=_file(_at(12, 15)),
        higher=_file(_at(12, 15), week_avg_bpm=WEEK_AVG_BPM + 3),
    ),
    BuiltPair(
        "garmin_7day_avg_bpm",
        "no 7-day figure against one",
        lower=_file(_at(14, 15), week_avg_bpm=None),
        higher=_file(_at(14, 15)),
    ),
    # Day 16: one reading time, 12:00 UTC, on two clocks: 11:00 local and 13:30 local.
    BuiltPair(
        "utc_offset_s",
        "a larger clock offset",
        lower=_file(_at(16, 12), offset_s=-3600),
        higher=_file(_at(16, 12), offset_s=5400),
    ),
    BuiltPair(
        "watch",
        "another product number",
        lower=_file(_at(18, 15)),
        higher=_file(_at(18, 15), product=OTHER_PRODUCT),
    ),
)

#: The local days of the three unusable files (22, 24 and 26 May): no row may fall on one.
UNUSABLE_DAYS = ("2033-05-22", "2033-05-24", "2033-05-26")
_INFO_22 = built.MonitoringInfo(_at(22, 14), _at(22, 14) + timedelta(seconds=OFFSET_S))
_READING_22 = built.Reading(_at(22, 15), DAY_BPM, WEEK_AVG_BPM)
_READING_24 = built.Reading(_at(24, 15), DAY_BPM, WEEK_AVG_BPM)

#: label -> (the unusable file, the same file with its one fault mended).
UNUSABLE: dict[str, tuple[bytes, bytes]] = {
    "built, unusable: the reading before any clock message": (
        built.monitoring_file(UNUSABLE_SERIAL, PRODUCT, CREATED, [_READING_22, _INFO_22]),
        built.monitoring_file(UNUSABLE_SERIAL, PRODUCT, CREATED, [_INFO_22, _READING_22]),
    ),
    "built, unusable: a clock message with one stamp": (
        built.monitoring_file(
            UNUSABLE_SERIAL, PRODUCT, CREATED, [built.MonitoringInfo(_at(24, 14), None), _READING_24]
        ),
        _file(_at(24, 15), serial=UNUSABLE_SERIAL),
    ),
    "built, unusable: no serial": (_file(_at(26, 15), serial=None), _file(_at(26, 15), serial=UNUSABLE_SERIAL)),
}


def _files() -> dict[str, bytes]:
    """label -> bytes of every file of the set, in its written order."""
    files = {name: (MONITORING / f"{name}.fit").read_bytes() for name in REAL_FIXTURES}
    for pair in BUILT_PAIRS:
        lower, higher = pair.labels
        files[lower] = pair.lower
        files[higher] = pair.higher
    for label, (unusable, _mended) in UNUSABLE.items():
        files[label] = unusable
    return files


FILES = _files()
#: label -> the file's readings by the real rule: its best reading of each local day.
READINGS: dict[str, list[DayReading]] = {
    label: day_readings(fit_parser.decode(raw)) for label, raw in FILES.items()
}


def _sharing() -> dict[tuple, list[tuple[str, DayReading]]]:
    """(day, serial) -> the files with a reading for it, for every key two or more files share."""
    by_key: dict[tuple, list[tuple[str, DayReading]]] = {}
    for label, readings in READINGS.items():
        for reading in readings:
            by_key.setdefault((reading.day.isoformat(), reading.watch_serial), []).append((label, reading))
    return {key: members for key, members in by_key.items() if len(members) > 1}


SHARING = _sharing()
#: Every two files of the set that share a (day, serial), with their readings for it.
SHARING_PAIRS = [
    (key, first, second) for key, members in SHARING.items() for first, second in combinations(members, 2)
]


def _pair_key(pair: BuiltPair) -> tuple[str, int]:
    (reading,) = READINGS[pair.labels[0]]
    return (reading.day.isoformat(), reading.watch_serial)


def _row_of(reading: DayReading) -> dict:
    """The row a reading is stored as, every column, as ``db.list_resting_hr`` gives it."""
    created = reading.file_time_created
    return {
        "day": reading.day.isoformat(),
        "watch_serial": reading.watch_serial,
        "watch": reading.watch,
        "state": reading.state,
        "garmin_day_bpm": reading.garmin_day_bpm,
        "garmin_7day_avg_bpm": reading.garmin_7day_avg_bpm,
        "reading_time": reading.reading_time.isoformat(),
        "utc_offset_s": reading.utc_offset_s,
        "file_time_created": None if created is None else created.isoformat(),
    }


def _built_winners() -> dict[tuple[str, int], dict]:
    """(day, serial) of each hand-built pair -> the row of the file it was built to rank higher.

    Which file that is, is the pair's own ``higher``: nothing here ranks the two readings."""
    winners: dict[tuple[str, int], dict] = {}
    for pair in BUILT_PAIRS:
        (reading,) = READINGS[pair.labels[1]]
        winners[_pair_key(pair)] = _row_of(reading)
    return winners


BUILT_WINNERS = _built_winners()
#: The change a second post of a stored file must be answered with, for every entry.
UNCHANGED = "unchanged"


# ---------------------------------------------------------------------------
# The fixed orders
# ---------------------------------------------------------------------------


def _fixed_orders(labels: Sequence[str]) -> dict[str, tuple[str, ...]]:
    """The orders the set is posted in, each made from ``labels`` by a rule and named for it.

    Eleven turns of the list (it starts three files further on each time), the list with each
    file and its neighbour changing places, and the list's every second file followed by the
    rest; each of the thirteen also backwards.
    """
    labels = tuple(labels)
    forwards: dict[str, tuple[str, ...]] = {}
    for start in range(0, len(labels), 3):
        forwards[f"starting at file {start}"] = labels[start:] + labels[:start]
    swapped = list(labels)
    for index in range(0, len(swapped) - 1, 2):
        swapped[index], swapped[index + 1] = swapped[index + 1], swapped[index]
    forwards["neighbours changing places"] = tuple(swapped)
    forwards["every second file, then the rest"] = labels[::2] + labels[1::2]
    orders: dict[str, tuple[str, ...]] = {}
    for name, order in forwards.items():
        orders[name] = order
        orders[f"{name}, backwards"] = order[::-1]
    return orders


ORDERS = _fixed_orders(list(FILES))
#: The two orders a planted rule is posted in: the written order and its reverse, which between
#: them put every two files of the set in both orders.
PLANTED_ORDERS = ("starting at file 0", "starting at file 0, backwards")
#: The fixed order in which every file is posted a second time after the first pass.
REPEAT_ORDER = PLANTED_ORDERS[0]


# ---------------------------------------------------------------------------
# Posting one order to a store of its own, and the check
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Run:
    """One order posted to one temporary store."""

    #: the rows of ``db.list_resting_hr`` after every file was posted once: key order, every column
    table: list[dict]
    #: file label -> the reply's body
    replies: dict[str, dict]
    #: file label -> the reply to its second post; None when the order was posted once
    repeat_replies: dict[str, dict] | None = None
    #: the rows after every file was posted a second time; None when the order was posted once
    table_after_repeat: list[dict] | None = None


def _post_all(client: TestClient, order: Sequence[str]) -> dict[str, dict]:
    replies: dict[str, dict] = {}
    for label in order:
        response = client.post("/sessions", files={"file": ("upload.fit", FILES[label])}, data=SWITCH)
        assert response.status_code == 200, (label, response.text)
        replies[label] = response.json()
    return replies


def _table(data_dir: Path) -> list[dict]:
    conn = db.get_connection(data_dir)
    try:
        return db.list_resting_hr(conn)
    finally:
        conn.close()


def _run(order: Sequence[str], data_dir: Path, *, repeat: bool = False) -> Run:
    """Post the files in ``order`` through one app on the store under ``data_dir``; read the table.

    With ``repeat``, the same app is then posted every file a second time, in the same order,
    and the table is read again."""
    config = AppConfig(
        host="127.0.0.1",
        port=8000,
        data_dir=data_dir,
        resting_hrv_profile_names=[],
        threshold_workout_names=[],
        athlete_timezone="UTC",
    )
    repeat_replies: dict[str, dict] | None = None
    table_after_repeat: list[dict] | None = None
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(db.config_module, "load_config", lambda *a, **k: config)
        db._load_config_cached.cache_clear()
        try:
            # The store is the temporary one before the first request is sent.
            assert db._load_config_cached().data_dir == data_dir
            assert not data_dir.exists(), f"{data_dir} is not a fresh store"
            with TestClient(app) as client:
                replies = _post_all(client, order)
                table = _table(data_dir)
                if repeat:
                    repeat_replies = _post_all(client, order)
                    table_after_repeat = _table(data_dir)
        finally:
            db._load_config_cached.cache_clear()
    return Run(table=table, replies=replies, repeat_replies=repeat_replies, table_after_repeat=table_after_repeat)


#: The three parts of the check, as a difference names the one that found it.
TABLES = "the tables"
BUILT_WINNER = "the built winner"
REPEAT = "the repeat"


@dataclass(frozen=True)
class Difference:
    """A (day, serial) one part of the check found wrong."""

    #: ``TABLES``, ``BUILT_WINNER`` or ``REPEAT``
    part: str
    day: str
    watch_serial: int | None
    #: what was compared, by label: a table's row of the key (None where it has no such row),
    #: the row a pair was built to leave standing, or a second reply's entry
    seen: dict[str, dict | None]

    @property
    def key(self) -> tuple[str, int | None]:
        return (self.day, self.watch_serial)

    def __str__(self) -> str:
        return f"{self.part}: ({self.day}, {self.watch_serial}): {self.seen}"


def _key_order(key: tuple) -> tuple:
    return (key[0], key[1] is not None, key[1] or 0)


def _row_differences(tables: Mapping[str, list[dict]], part: str) -> list[Difference]:
    """Every (day, serial) whose row is not the same in every one of ``tables``, in key order.

    A row is compared whole, every column; a key one table has and another lacks is a
    difference. An empty list means the tables hold the same rows.
    """
    keyed: dict[str, dict[tuple, dict]] = {}
    for label, table in tables.items():
        keyed[label] = {(row["day"], row["watch_serial"]): row for row in table}
        assert len(keyed[label]) == len(table), f"{label}: two rows of one (day, serial)"
    differences: list[Difference] = []
    for key in sorted(set().union(*keyed.values()), key=_key_order):
        rows = {label: keyed[label].get(key) for label in tables}
        first = next(iter(rows.values()))
        if any(row != first for row in rows.values()):
            differences.append(Difference(part=part, day=key[0], watch_serial=key[1], seen=rows))
    return differences


def check(runs: Mapping[str, Run]) -> list[Difference]:
    """Every (day, serial) the check finds wrong in ``runs`` (order label -> its run), by part.

    - ``TABLES``: the key's row is not the same in the table of every order.
    - ``BUILT_WINNER``: the key is a hand-built pair's and, in some order, its standing row is
      not the row of the file the pair was built to rank higher (``BUILT_WINNERS``).
    - ``REPEAT``: in an order posted a second time, some second reply names the key with a
      change other than ``unchanged``, or the key's row is not the same before and after.

    At least one run must carry a repeat. An empty list means the runs pass the whole check.
    """
    differences = _row_differences({label: run.table for label, run in runs.items()}, TABLES)

    for key, built in BUILT_WINNERS.items():
        seen: dict[str, dict | None] = {}
        for label, run in runs.items():
            standing = next((row for row in run.table if (row["day"], row["watch_serial"]) == key), None)
            if standing != built:
                seen[label] = standing
        if seen:
            differences.append(
                Difference(part=BUILT_WINNER, day=key[0], watch_serial=key[1], seen={"built to stand": built, **seen})
            )

    repeated = {label: run for label, run in runs.items() if run.repeat_replies is not None}
    assert repeated, "no order of the check posts its files a second time"
    for label, run in repeated.items():
        assert run.table_after_repeat is not None and run.repeat_replies is not None
        assert set(run.repeat_replies) == set(FILES), label
        found: dict[tuple, dict[str, dict | None]] = {}
        for file_label, reply in run.repeat_replies.items():
            entries = reply.get("days", [])
            # A second reply is read whole: one entry for each reading of the file.
            assert len(entries) == len(READINGS[file_label]), (label, file_label)
            for entry in entries:
                if entry["change"] != UNCHANGED:
                    key = (entry["day"], entry["watch_serial"])
                    found.setdefault(key, {})[f"{label}: the second reply to {file_label}"] = entry
        moved = _row_differences(
            {f"{label}: before the repeat": run.table, f"{label}: after the repeat": run.table_after_repeat}, REPEAT
        )
        for difference in moved:
            found.setdefault(difference.key, {}).update(difference.seen)
        differences.extend(
            Difference(part=REPEAT, day=key[0], watch_serial=key[1], seen=found[key])
            for key in sorted(found, key=_key_order)
        )
    return differences


def _keys(differences: Sequence[Difference], part: str) -> set[tuple]:
    """The (day, serial) keys ``part`` of the check reported."""
    return {difference.key for difference in differences if difference.part == part}


@pytest.fixture(scope="module")
def real_rule_runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Run]:
    """Every fixed order posted under the real rule, each to a store of its own; the files of
    ``REPEAT_ORDER`` are posted a second time."""
    base = tmp_path_factory.mktemp("orders")
    return {
        label: _run(order, base / f"order-{index:02d}" / "data", repeat=label == REPEAT_ORDER)
        for index, (label, order) in enumerate(ORDERS.items())
    }


def _planted(
    rule: Callable[[DayReading, DayReading], bool], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[Difference], int]:
    """Post the two planted orders with ``rule`` as the store's rule, the first with its repeat.

    Returns what ``check`` finds in the two runs and how many times the store called the
    stand-in. The stand-in replaces ``db._outranks``, the name ``persist_resting_hr`` reads.
    """
    calls: list[tuple[DayReading, DayReading]] = []

    def stand_in(new: DayReading, stored: DayReading) -> bool:
        calls.append((new, stored))
        return rule(new, stored)

    assert db._outranks is daily_resting_hr.outranks, "the store's rule is no longer the rule module's"
    monkeypatch.setattr(db, "_outranks", stand_in)
    runs = {
        label: _run(ORDERS[label], tmp_path / f"planted-{index}" / "data", repeat=label == REPEAT_ORDER)
        for index, label in enumerate(PLANTED_ORDERS)
    }
    differences = check(runs)
    reported = {part: len(_keys(differences, part)) for part in (TABLES, BUILT_WINNER, REPEAT)}
    print(f"the stand-in was called {len(calls)} times; keys reported by part: {reported}")
    return differences, len(calls)


#: Every (day, serial) the set's readings name.
ALL_KEYS = {
    (reading.day.isoformat(), reading.watch_serial) for readings in READINGS.values() for reading in readings
}
#: The calls a stand-in gets over the planted orders. In each order's first pass, every file
#: after the first to bring a reading for a (day, serial) is compared with the stored row once;
#: in the repeat, every reading of every file meets a stored row.
EXPECTED_CALLS = len(PLANTED_ORDERS) * sum(len(members) - 1 for members in SHARING.values()) + sum(
    len(readings) for readings in READINGS.values()
)


# ---------------------------------------------------------------------------
# Guards on the set
# ---------------------------------------------------------------------------


def test_the_set_is_the_twelve_reading_fixtures_and_the_hand_built_files() -> None:
    carrying = sorted(
        path.stem for path in MONITORING.glob("*.fit") if day_readings(fit_parser.decode(path.read_bytes()))
    )
    assert carrying == sorted(REAL_FIXTURES)
    assert len(REAL_FIXTURES) == 12
    assert len(FILES) == 12 + 2 * len(BUILT_PAIRS) + len(UNUSABLE) == 33
    # No two files of the set are the same bytes.
    assert len(set(FILES.values())) == len(FILES)


def test_each_hand_built_pair_is_decided_on_the_step_it_is_named_for() -> None:
    """Both files of a pair give one reading for one (day, serial) of the pair's own; the pair
    is equal on every step before its own and differs on it, and the real rule ranks the file
    labelled higher above the other. Every pair but the ``state`` one differs on no other step."""
    keys = [_pair_key(pair) for pair in BUILT_PAIRS]
    assert len(set(keys)) == len(BUILT_PAIRS)
    for pair, key in zip(BUILT_PAIRS, keys, strict=True):
        (lower,) = READINGS[pair.labels[0]]
        (higher,) = READINGS[pair.labels[1]]
        assert (higher.day.isoformat(), higher.watch_serial) == key, pair.what
        assert [label for label, _ in SHARING[key]] == list(pair.labels), pair.what
        differing = [step for step in STEP_NAMES if STEPS[step](lower) != STEPS[step](higher)]
        assert differing[0] == pair.step, pair.what
        assert STEPS[pair.step](higher) > STEPS[pair.step](lower), pair.what
        assert daily_resting_hr.outranks(higher, lower) and not daily_resting_hr.outranks(lower, higher)
        if pair.step == "state":
            # Here the steps after the first prefer the reading the first step ranks lower.
            assert _key(lower, without="state") > _key(higher, without="state")
        else:
            assert differing == [pair.step], pair.what
    assert {pair.step for pair in BUILT_PAIRS} == set(STEP_NAMES)


def test_the_seven_steps_written_here_rank_the_sets_readings_as_the_rule_does() -> None:
    """The planted rules are built from ``STEPS``, so "the real key less one step" is true of
    them only if all seven of ``STEPS`` rank as the real rule does on this set."""
    assert len(SHARING_PAIRS) >= len(BUILT_PAIRS) + 2
    for _key_, (_, first), (_, second) in SHARING_PAIRS:
        for new, stored in ((first, second), (second, first)):
            assert (_key(new) > _key(stored)) == daily_resting_hr.outranks(new, stored)
            assert (_key(new) == _key(stored)) == (new == stored)


def test_no_made_up_value_is_a_real_fixtures() -> None:
    """No hand-built reading shares a serial, a day, a figure, a reading time or a creation time
    with a reading of a real fixture, and no hand-built watch is named as a real one is."""
    real = [reading for name in REAL_FIXTURES for reading in READINGS[name]]
    made_up = [reading for label in FILES if label not in REAL_FIXTURES for reading in READINGS[label]]
    assert len(real) >= len(REAL_FIXTURES) and len(made_up) == 2 * len(BUILT_PAIRS)
    names = profile.FIELD_TYPES["garmin_product"].enum
    assert PRODUCT not in names and OTHER_PRODUCT not in names
    real_figures = {reading.garmin_day_bpm for reading in real} | {reading.garmin_7day_avg_bpm for reading in real}
    real_times = {reading.reading_time for reading in real} | {reading.file_time_created for reading in real}
    for reading in made_up:
        assert reading.day.year == 2033
        assert reading.watch_serial == SERIAL
        assert reading.watch in (str(PRODUCT), str(OTHER_PRODUCT))
        assert reading.garmin_day_bpm not in real_figures
        assert reading.garmin_7day_avg_bpm is None or reading.garmin_7day_avg_bpm not in real_figures
        assert reading.reading_time not in real_times
        assert reading.file_time_created is None or reading.file_time_created not in real_times
    assert {SERIAL, UNUSABLE_SERIAL}.isdisjoint(reading.watch_serial for reading in real)
    assert {str(PRODUCT), str(OTHER_PRODUCT)}.isdisjoint(reading.watch for reading in real)
    assert all(reading.day.year < 2031 for reading in real)


# ---------------------------------------------------------------------------
# The orders
# ---------------------------------------------------------------------------


def test_there_are_at_least_24_fixed_orders() -> None:
    assert len(ORDERS) >= 24
    assert len(set(ORDERS.values())) == len(ORDERS), "two orders are the same"
    for label, order in ORDERS.items():
        assert sorted(order) == sorted(FILES), label
    assert set(PLANTED_ORDERS) <= set(ORDERS)
    assert ORDERS[PLANTED_ORDERS[1]] == ORDERS[PLANTED_ORDERS[0]][::-1]


def test_every_pair_sharing_a_day_and_serial_is_posted_in_both_orders() -> None:
    """From the files' own readings: every two files with a reading for one (day, serial) are
    posted one before the other in some order and the other way round in another."""
    assert len(SHARING_PAIRS) >= len(BUILT_PAIRS) + 2
    built_labels = {frozenset(pair.labels) for pair in BUILT_PAIRS}
    assert built_labels <= {frozenset((first, second)) for _, (first, _), (second, _) in SHARING_PAIRS}
    for key, (first, _), (second, _) in SHARING_PAIRS:
        first_before = [label for label, order in ORDERS.items() if order.index(first) < order.index(second)]
        assert first_before, f"{first} is never posted before {second} ({key})"
        assert len(first_before) < len(ORDERS), f"{second} is never posted before {first} ({key})"
    # The two planted orders alone do the same.
    for _, (first, _), (second, _) in SHARING_PAIRS:
        sides = {ORDERS[label].index(first) < ORDERS[label].index(second) for label in PLANTED_ORDERS}
        assert sides == {True, False}


def test_every_rank_step_is_reached_by_a_pair_of_the_set() -> None:
    """For each of the seven steps, two files of the set whose readings for one (day, serial)
    are equal on every step before it and differ on it. A set that no longer reaches a step
    fails here."""
    reached: dict[str, list[tuple[str, str]]] = {step: [] for step in STEP_NAMES}
    for _, (first_label, first), (second_label, second) in SHARING_PAIRS:
        for step in STEP_NAMES:
            if STEPS[step](first) != STEPS[step](second):
                reached[step].append((first_label, second_label))
                break
    for step, pairs in reached.items():
        print(f"{step}: {pairs}")
    assert all(reached.values()), {step: len(pairs) for step, pairs in reached.items()}
    # The real fixtures alone stop at the second step.
    real_only = {
        step for step, pairs in reached.items() for pair in pairs if set(pair) <= set(REAL_FIXTURES)
    }
    assert real_only == set(STEP_NAMES[:2])


# ---------------------------------------------------------------------------
# One identical table
# ---------------------------------------------------------------------------


def test_every_fixed_order_ends_in_one_identical_table(real_rule_runs: dict[str, Run]) -> None:
    """The whole check under the real rule: one table in every order, the built winner standing
    at every hand-built pair's key, and a second post of every file changing nothing."""
    tables = {label: run.table for label, run in real_rule_runs.items()}
    assert list(tables) == list(ORDERS)
    differences = check(real_rule_runs)
    assert differences == [], "\n".join(str(difference) for difference in differences)
    first = tables[PLANTED_ORDERS[0]]
    for label, table in tables.items():
        assert table == first, label
    # The one table: a row for every (day, serial) the set's readings name, every column served.
    assert [(row["day"], row["watch_serial"]) for row in first] == sorted(ALL_KEYS)
    assert len(first) >= 11 + len(BUILT_PAIRS)
    assert all(tuple(row) == COLUMNS for row in first)
    # What the other two parts read was there to read: a built winner for each pair, each at a
    # key of the table, and one order posted twice with an entry for every reading of the set.
    assert len(BUILT_WINNERS) == len(BUILT_PAIRS) and set(BUILT_WINNERS) <= ALL_KEYS
    assert [label for label, run in real_rule_runs.items() if run.repeat_replies is not None] == [REPEAT_ORDER]
    repeated = real_rule_runs[REPEAT_ORDER]
    assert repeated.repeat_replies is not None and list(repeated.repeat_replies) == list(ORDERS[REPEAT_ORDER])
    second_entries = [entry for reply in repeated.repeat_replies.values() for entry in reply.get("days", [])]
    assert len(second_entries) == sum(len(readings) for readings in READINGS.values()) > len(ALL_KEYS)
    assert {(entry["day"], entry["watch_serial"]) for entry in second_entries} == ALL_KEYS
    assert {entry["change"] for entry in second_entries} == {UNCHANGED}
    assert repeated.table_after_repeat == repeated.table
    # Every file with a reading was answered as one, in every order.
    for label, run in real_rule_runs.items():
        for name, readings in READINGS.items():
            assert (run.replies[name].get("resting_hr") is True) == bool(readings), (label, name)


def test_the_unusable_hand_built_files_write_no_row_in_any_order(real_rule_runs: dict[str, Run]) -> None:
    """A reading before any clock message, a clock message with one stamp and a file with no
    serial: each is one fault away from a file that gives a reading, and none writes a row."""
    for label, (unusable, mended) in UNUSABLE.items():
        assert READINGS[label] == [], label
        (reading,) = day_readings(fit_parser.decode(mended))
        assert reading.day.isoformat() in UNUSABLE_DAYS, label
        assert reading.watch_serial == UNUSABLE_SERIAL, label
        assert unusable != mended
    assert len(UNUSABLE) == len(UNUSABLE_DAYS) == 3
    for order, run in real_rule_runs.items():
        for label in UNUSABLE:
            assert run.replies[label] == SKIPPED_NON_ACTIVITY, (order, label)
        for row in run.table:
            assert row["day"] not in UNUSABLE_DAYS, order
            assert row["watch_serial"] not in (UNUSABLE_SERIAL, None, 0), order
            assert row["day"] < "2033-05-20" or row["watch_serial"] != SERIAL, order


# ---------------------------------------------------------------------------
# The planted rules: what the check finds when the store's rule is another
# ---------------------------------------------------------------------------


def test_the_real_rule_through_a_counting_stand_in_ends_in_one_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control of the planted tests: the stand-in is on the name the store reads (it is
    called once for every reading that meets a stored row) and changes nothing by itself."""
    differences, calls = _planted(daily_resting_hr.outranks, tmp_path, monkeypatch)
    assert calls == EXPECTED_CALLS > 0
    assert differences == []


def test_a_rule_that_lets_an_equal_reading_replace_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two readings that tie on all seven steps are equal column for column, so the row is the
    same whichever replaces and every order ends in one right table. The repeat reports it: the
    second post of the file whose reading stands is answered with a change, at every key."""
    differences, calls = _planted(lambda new, stored: _key(new) >= _key(stored), tmp_path, monkeypatch)
    assert calls == EXPECTED_CALLS > 0
    assert differences, "the check found nothing under a rule that lets an equal reading replace"
    assert _keys(differences, REPEAT) == ALL_KEYS
    assert _keys(differences, TABLES) == set()
    assert _keys(differences, BUILT_WINNER) == set()


def test_a_rule_that_lets_a_lower_reading_replace_is_caught(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under a rule that always replaces, the last file posted stands, so every (day, serial)
    two files share ends with a different row in the two orders."""
    differences, calls = _planted(lambda new, stored: True, tmp_path, monkeypatch)
    assert calls == EXPECTED_CALLS > 0
    assert differences
    assert _keys(differences, TABLES) == set(SHARING)
    # The other two parts see it too: in one of the two orders the file built to rank lower is
    # the last of its pair, and every second post replaces the row it meets.
    assert _keys(differences, BUILT_WINNER) == set(BUILT_WINNERS)
    assert _keys(differences, REPEAT) == ALL_KEYS


@pytest.mark.parametrize("step", STEP_NAMES)
def test_removing_any_one_rank_step_is_caught(
    step: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a step after the first taken out of the key, the hand-built pairs decided on that
    step tie, the first of the two posted stands, and their (day, serial) ends with a different
    row in the two orders: the tables report it.

    With the ``state`` step taken out, the later steps still rank the pair one way (the
    not-final reading is the later), so the same wrong row stands in both orders and the tables
    are equal: the built winner reports it."""
    differences, calls = _planted(
        lambda new, stored: _key(new, without=step) > _key(stored, without=step), tmp_path, monkeypatch
    )
    assert calls == EXPECTED_CALLS > 0
    assert differences, f"the check found nothing with the {step} step removed"
    decided_here = {_pair_key(pair) for pair in BUILT_PAIRS if pair.step == step}
    assert decided_here
    assert {difference.key for difference in differences} == decided_here
    assert _keys(differences, BUILT_WINNER) == decided_here
    assert _keys(differences, TABLES) == (set() if step == "state" else decided_here)
    # A reading that ties with the stored row or ranks below it is not written: no repeat change.
    assert _keys(differences, REPEAT) == set()
