"""The reading rule of the daily resting heart rate (``ingestion.daily_resting_hr``).

``day_readings(messages)`` turns one decoded all-day (``monitoring_b``) file into its best
reading for each local day, and ``rank_key`` / ``outranks`` say which of two readings of one
(day, watch serial) stands. The rule is the F036 reference's section 2, and the ``watch`` name
its section 3.

How the tests are built:

- **The fixtures.** ``EXPECTED`` pins every column of every reading the fourteen trimmed
  fixtures under ``tests/fixtures/monitoring/`` give. The days, states, figures, reading times
  and offsets are typed from the planning table of the rule (the trimmed bytes through the
  rule, measured before this module existed); the seconds of the reading times and the files'
  creation times were read from the fixtures once. It is the one place a value read from a
  fixture is written. Every other value in this file is made up or comes from the rule's texts
  and the decoder's profile; three kinds of them also occur in a fixture: the product names,
  the three named offsets (``WEST``, ``EAST``, ``ODD``) and single heart-rate figures. No
  made-up pair of a day's-own and a 7-day figure is a fixture's (checked by hand against
  ``EXPECTED``), and the 7-day figure the hand-built readings carry unless a test names
  another is no fixture's at all (``test_no_made_up_pair_of_figures_is_a_fixtures``).
- **Hand-built files.** ``tests/support/monitoring_fit.py`` writes a file from a serial, a
  product, a creation time, ``monitoring_info`` stamps and readings; each test decodes it with
  the shipped strict decoder (``fit_parser.decode``) and reads it with the rule, so a test
  drives the decoder's own values, not a model of them.
- **Raw files.** That writer always writes the three kinds with their own fields at their own
  base types, a ``monitoring_b`` type and Garmin as the manufacturer. ``raw_file`` below writes
  the shapes it cannot: a field left out of a definition, a field under another base type or as
  an array, a field twice, another file type or manufacturer, no ``file_id`` or two.
- **Stand-in messages.** One guard, the one for a local time beyond the calendar, cannot be
  reached through the decoder on Windows: the platform refuses the far date-time that reaches
  it and the decoder refuses the file. ``_Message`` stands in for a decoded message there
  (``test_a_local_time_beyond_the_calendar_is_not_usable``). The same guard is driven through
  the decoder on a platform that decodes such a stamp (Linux), in a test that asserts which of
  the two happened and on which platform
  (``test_a_far_stamp_the_decoder_accepts_never_raises``).

The rank tests take the seven steps from the reference's rank row. ``RANK_STEPS`` lists, for
each step, the column it reads and a lower and a higher value; nothing in it is read from the
module.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import itertools
import struct
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fitdecode import profile
from fitdecode.utils import compute_crc
from runcoach_api.ingestion import fit_parser
from runcoach_api.ingestion.daily_resting_hr import DayReading, day_readings, outranks, rank_key
from runcoach_api.ingestion.exceptions import FitParseFailure

TESTS = Path(__file__).parent
FIXTURES = TESTS / "fixtures"
MONITORING = FIXTURES / "monitoring"
SUPPORT = TESTS / "support"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


built = _load("monitoring_fit")

# --- the fixtures -------------------------------------------------------------------------

#: (the decoder's name for the product, the serial) of the athlete's two watches that give a
#: reading. The serials are public by the athlete's ruling on the fixtures (F036 ruling R8).
FR235 = ("fr235", 3979553051)
FR945 = ("fr945_lte", 3408655245)


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def _row(
    watch: tuple[str, int],
    day: str,
    state: str,
    day_bpm: int,
    week_avg_bpm: int,
    reading_time: str,
    utc_offset_s: int,
    created: str,
) -> DayReading:
    name, serial = watch
    return DayReading(
        day=date.fromisoformat(day),
        watch_serial=serial,
        watch=name,
        state=state,
        garmin_day_bpm=day_bpm,
        garmin_7day_avg_bpm=week_avg_bpm,
        reading_time=_utc(reading_time),
        utc_offset_s=utc_offset_s,
        file_time_created=_utc(created),
    )


#: fixture -> the readings the rule gives for it, in the order it gives them.
EXPECTED: dict[str, list[DayReading]] = {
    "rhr_fr235_settled": [
        _row(FR235, "2021-06-14", "settled", 51, 51, "2021-06-15T07:00:00", -25200, "2021-06-15T06:25:00"),
    ],
    "rhr_fr235_daytime": [
        _row(FR235, "2021-06-14", "not_final", 53, 51, "2021-06-14T16:19:00", -25200, "2021-06-14T12:19:00"),
    ],
    "rhr_fr945_settled": [
        _row(FR945, "2026-10-09", "settled", 50, 48, "2026-10-10T07:00:00", -25200, "2026-10-10T02:06:00"),
    ],
    "rhr_two_watches_fr945": [
        _row(FR945, "2022-12-25", "settled", 56, 59, "2022-12-26T08:00:00", -28800, "2022-12-26T05:58:00"),
    ],
    "rhr_two_watches_fr235": [
        _row(FR235, "2022-12-25", "settled", 66, 60, "2022-12-26T08:00:00", -28800, "2022-12-26T05:59:00"),
    ],
    "rhr_fr235_daytime_only": [
        _row(FR235, "2023-01-02", "not_final", 60, 60, "2023-01-03T02:46:00", -28800, "2023-01-03T02:45:00"),
    ],
    "rhr_fr945_same_day_settled": [
        _row(FR945, "2023-01-02", "settled", 49, 53, "2023-01-03T08:00:00", -28800, "2023-01-03T05:17:00"),
    ],
    "rhr_two_closings_first": [
        _row(FR945, "2025-05-15", "settled", 52, 49, "2025-05-15T16:00:00", 28800, "2025-05-15T13:07:00"),
    ],
    "rhr_two_closings_second": [
        _row(FR945, "2025-05-15", "settled", 50, 49, "2025-05-16T07:00:00", -25200, "2025-05-15T22:17:00"),
        _row(FR945, "2025-05-16", "not_final", 53, 49, "2025-05-15T22:17:00", 28800, "2025-05-15T22:17:00"),
    ],
    "rhr_zone_change": [
        _row(FR235, "2021-08-20", "settled", 63, 55, "2021-08-21T04:00:00", -14400, "2021-08-20T23:52:00"),
    ],
    "rhr_odd_clock": [
        _row(FR235, "2019-03-07", "settled", 44, 50, "2019-03-07T13:06:00", 39240, "2019-03-07T06:47:00"),
    ],
    "rhr_last_day_not_final": [
        _row(FR945, "2026-10-10", "not_final", 52, 48, "2026-10-10T11:42:00", -25200, "2026-10-10T10:06:00"),
    ],
    # The watch wrote a 7-day figure and no day's-own figure; the strap wrote no such message.
    "rhr_no_day_value": [],
    "rhr_strap_no_reading": [],
}


def test_every_fixture_has_its_expected_readings_pinned():
    assert sorted(path.stem for path in MONITORING.glob("*.fit")) == sorted(EXPECTED)


@pytest.mark.parametrize("fixture", sorted(EXPECTED))
def test_each_fixture_gives_its_readings(fixture):
    messages = fit_parser.decode((MONITORING / f"{fixture}.fit").read_bytes())
    assert day_readings(messages) == EXPECTED[fixture]


def _assert_both_date_times_are_utc(got: DayReading) -> None:
    """Both date-time columns of ``got`` are in UTC itself, not only aware.

    ``==`` on two aware date-times compares the instant, whatever zone each is labelled with, so
    an equality with an expected reading cannot tell UTC from another zone.
    """
    assert got.reading_time.utcoffset() == timedelta(0)
    assert got.file_time_created is not None
    assert got.file_time_created.utcoffset() == timedelta(0)


@pytest.mark.parametrize("fixture", sorted(name for name, rows in EXPECTED.items() if rows))
def test_each_fixture_reading_has_both_date_times_in_utc(fixture):
    got = day_readings(fit_parser.decode((MONITORING / f"{fixture}.fit").read_bytes()))
    assert len(got) == len(EXPECTED[fixture]) > 0
    for one in got:
        _assert_both_date_times_are_utc(one)


# --- hand-built files: no value below is read from a fixture (see the header) ---------------

SERIAL = 2718281828
PRODUCT = 2431  # the profile's number for the name "fr235"
WATCH = "fr235"
UNNAMED_PRODUCT = 65000
CREATED = datetime(2031, 3, 4, 5, 6, 7, tzinfo=UTC)
WEST = -25200
EAST = 28800
ODD = 39240
SETTLED = "settled"
NOT_FINAL = "not_final"


def at(day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    """A moment of March 2031, labelled UTC as the decoder labels both kinds of stamp."""
    return datetime(2031, 3, day, hour, minute, second, tzinfo=UTC)


def info(utc: datetime, offset_s: int):
    """A ``monitoring_info`` written at ``utc`` by a watch whose clock is ``offset_s`` ahead of UTC."""
    return built.MonitoringInfo(utc, utc + timedelta(seconds=offset_s))


def reading(local: datetime, offset_s: int, day_bpm: int | None = 50, week_avg_bpm: int | None = 46):
    """A reading whose stamp is ``local`` on the clock of a watch ``offset_s`` ahead of UTC."""
    return built.Reading(local - timedelta(seconds=offset_s), day_bpm, week_avg_bpm)


def read(messages, *, serial=SERIAL, product=PRODUCT, created=CREATED, **options) -> list[DayReading]:
    """The rule's readings of a hand-built file, decoded by the shipped decoder."""
    raw = built.monitoring_file(serial, product, created, messages, **options)
    return day_readings(fit_parser.decode(raw))


def a_reading(**changes) -> DayReading:
    """A whole ``DayReading`` of the hand-built watch, with ``changes`` over its made-up columns."""
    base = DayReading(
        day=date(2031, 3, 4),
        watch_serial=SERIAL,
        watch=WATCH,
        state=NOT_FINAL,
        garmin_day_bpm=50,
        garmin_7day_avg_bpm=46,
        reading_time=at(4, 19),
        utc_offset_s=WEST,
        file_time_created=CREATED,
    )
    return dataclasses.replace(base, **changes)


def test_no_made_up_pair_of_figures_is_a_fixtures():
    held = {(row.garmin_day_bpm, row.garmin_7day_avg_bpm) for rows in EXPECTED.values() for row in rows}
    made_up = a_reading()
    assert (made_up.garmin_day_bpm, made_up.garmin_7day_avg_bpm) not in held
    # The 7-day figure the hand-built readings carry, and the one above it that the rank steps
    # use, are no fixture's 7-day figure: no pair built on either is a fixture's pair.
    week_avg = made_up.garmin_7day_avg_bpm
    assert week_avg == reading(at(5), WEST).week_avg_bpm
    assert not {week_avg, week_avg + 1} & {held_week_avg for _, held_week_avg in held}


@pytest.mark.parametrize("offset_s", [ODD, WEST, EAST, 0], ids=["ODD", "WEST", "EAST", "zero"])
def test_both_date_times_of_a_hand_built_reading_are_utc(offset_s):
    # A closing reading and a daytime one, at an offset that is not zero and at zero: the
    # columns are in UTC whatever the watch's clock reads.
    got = read([info(at(4, 1), offset_s), reading(at(5), offset_s), reading(at(5, 12), offset_s)])
    assert [one.state for one in got] == [SETTLED, NOT_FINAL]
    for one in got:
        _assert_both_date_times_are_utc(one)
        assert one.utc_offset_s == offset_s


@pytest.mark.parametrize("offset_s", [ODD, WEST, EAST, 0, 50400, -43200, 1, -1])
def test_a_reading_at_local_midnight_settles_the_day_before(offset_s):
    midnight = at(5)
    got = read([info(at(4, 1), offset_s), reading(midnight, offset_s)])
    assert got == [
        a_reading(
            day=date(2031, 3, 4),
            state=SETTLED,
            reading_time=midnight - timedelta(seconds=offset_s),
            utc_offset_s=offset_s,
        )
    ]


@pytest.mark.parametrize("offset_s", [ODD, WEST, EAST, 0])
@pytest.mark.parametrize(
    ("local", "day"),
    [
        (at(5, 0, 0, 1), date(2031, 3, 5)),
        (at(5, 0, 0, 59), date(2031, 3, 5)),
        (at(5, 0, 1, 0), date(2031, 3, 5)),
        (at(5, 1, 0, 0), date(2031, 3, 5)),
        (at(5, 12, 0, 0), date(2031, 3, 5)),
        (at(4, 23, 59, 59), date(2031, 3, 4)),
    ],
    ids=["one second past", "59 s past", "one minute past", "one hour past", "noon", "one second before"],
)
def test_one_second_past_midnight_is_not_final_on_its_own_day(local, day, offset_s):
    got = read([info(at(4, 1), offset_s), reading(local, offset_s)])
    assert got == [
        a_reading(
            day=day,
            state=NOT_FINAL,
            reading_time=local - timedelta(seconds=offset_s),
            utc_offset_s=offset_s,
        )
    ]


def test_the_first_day_of_a_month_settles_the_last_day_of_the_month_before():
    midnight = datetime(2032, 3, 1, tzinfo=UTC)
    (got,) = read([info(at(4, 1), WEST), reading(midnight, WEST)])
    assert (got.day, got.state) == (date(2032, 2, 29), SETTLED)


def _days_states_offsets(readings: list[DayReading]) -> list[tuple[date, str, int]]:
    return [(got.day, got.state, got.utc_offset_s) for got in readings]


def test_the_offset_is_the_nearest_monitoring_info_before_the_reading():
    first, second = info(at(4, 1), WEST), info(at(6, 1), EAST)
    # 02:00 UTC on the 5th is 19:00 on the 4th at the first offset and 10:00 on the 5th at the second.
    between = built.Reading(at(5, 2), 50, 46)
    # 02:00 UTC on the 7th is 19:00 on the 6th at the first offset and 10:00 on the 7th at the second.
    after = built.Reading(at(7, 2), 52, 46)

    assert _days_states_offsets(read([first, between, second])) == [(date(2031, 3, 4), NOT_FINAL, WEST)]
    assert _days_states_offsets(read([first, second, after])) == [(date(2031, 3, 7), NOT_FINAL, EAST)]
    assert _days_states_offsets(read([first, between, second, after])) == [
        (date(2031, 3, 4), NOT_FINAL, WEST),
        (date(2031, 3, 7), NOT_FINAL, EAST),
    ]


def test_the_offset_follows_file_order_not_the_stamps():
    # The later-stamped monitoring_info comes first in the file: the one nearest before the
    # reading in file order is the earlier-stamped one, and its offset is the reading's.
    later, earlier = info(at(6, 1), EAST), info(at(4, 1), WEST)
    got = read([later, earlier, built.Reading(at(5, 2), 50, 46)])
    assert _days_states_offsets(got) == [(date(2031, 3, 4), NOT_FINAL, WEST)]


def test_a_reading_before_any_monitoring_info_is_not_usable():
    early = built.Reading(at(5, 2), 50, 46)
    assert read([early]) == []
    assert read([early, info(at(4, 1), WEST)]) == []
    # The file is not refused whole: a reading after the monitoring_info is still the file's.
    late = built.Reading(at(7, 2), 52, 46)
    got = read([early, info(at(4, 1), WEST), late])
    assert [(r.day, r.garmin_day_bpm) for r in got] == [(date(2031, 3, 6), 52)]


#: A ``monitoring_info`` that does not have both stamps as date-times: one stamp absent, or the
#: ``timestamp`` a bare count of seconds, which the decoder leaves an integer.
ONE_STAMP = {
    "timestamp only": built.MonitoringInfo(at(6, 1), None),
    "local_timestamp only": built.MonitoringInfo(None, at(6, 9)),
    "neither": built.MonitoringInfo(None, None),
    "timestamp a bare count": built.MonitoringInfo(0x0FFFFFFF, at(6, 9)),
}


@pytest.mark.parametrize("one_stamp", ONE_STAMP.values(), ids=ONE_STAMP.keys())
def test_a_monitoring_info_with_one_stamp_gives_no_offset(one_stamp):
    late = built.Reading(at(7, 2), 50, 46)
    assert read([one_stamp, late]) == []
    # After one with both stamps, the earlier one's offset is still the reading's.
    got = read([info(at(4, 1), WEST), one_stamp, late])
    assert _days_states_offsets(got) == [(date(2031, 3, 6), NOT_FINAL, WEST)]


def test_a_file_with_no_serial_gives_no_reading():
    messages = [info(at(4, 1), WEST), reading(at(5), WEST), reading(at(5, 12), WEST)]
    assert len(read(messages)) == 2
    assert read(messages, serial=None) == []


def test_a_message_without_a_day_value_is_not_usable():
    assert read([info(at(4, 1), WEST), reading(at(5), WEST, day_bpm=None, week_avg_bpm=55)]) == []
    # Beside a usable reading, it is the usable one alone that is read.
    got = read(
        [
            info(at(4, 1), WEST),
            reading(at(5), WEST, day_bpm=None, week_avg_bpm=55),
            reading(at(5, 12), WEST, day_bpm=51, week_avg_bpm=55),
        ]
    )
    assert [(r.day, r.garmin_day_bpm) for r in got] == [(date(2031, 3, 5), 51)]


def test_a_day_value_of_zero_is_not_usable():
    assert read([info(at(4, 1), WEST), reading(at(5), WEST, day_bpm=0, week_avg_bpm=55)]) == []
    (one,) = read([info(at(4, 1), WEST), reading(at(5), WEST, day_bpm=1, week_avg_bpm=55)])
    assert one.garmin_day_bpm == 1


@pytest.mark.parametrize("figure", [1, 29, 254])
def test_a_figure_is_stored_as_written_with_no_band(figure):
    (got,) = read([info(at(4, 1), WEST), reading(at(5), WEST, day_bpm=figure, week_avg_bpm=figure)])
    assert (got.garmin_day_bpm, got.garmin_7day_avg_bpm) == (figure, figure)


@pytest.mark.parametrize("raw_stamp", [0, 1000, 0x0FFFFFFF])
def test_a_raw_integer_timestamp_is_not_usable(raw_stamp):
    assert read([info(at(4, 1), WEST), built.Reading(raw_stamp, 50, 46)]) == []


def test_the_first_stamp_the_decoder_reads_as_a_date_time_is_usable():
    # 0x10000000 FIT seconds is the first value the decoder turns into a date-time.
    (got,) = read([info(at(4, 1), WEST), built.Reading(0x10000000, 50, 46)])
    assert got.reading_time == datetime(1989, 12, 31, tzinfo=UTC) + timedelta(seconds=0x10000000)
    assert got.utc_offset_s == WEST


def test_an_absent_7day_value_is_none():
    (got,) = read([info(at(4, 1), WEST), reading(at(5), WEST, day_bpm=50, week_avg_bpm=None)])
    assert got == a_reading(state=SETTLED, garmin_7day_avg_bpm=None, reading_time=at(5) - timedelta(seconds=WEST))


def test_a_7day_value_of_zero_is_stored_as_written():
    (got,) = read([info(at(4, 1), WEST), reading(at(5), WEST, day_bpm=50, week_avg_bpm=0)])
    assert got.garmin_7day_avg_bpm == 0


def test_a_product_without_a_name_is_its_number():
    messages = [info(at(4, 1), WEST), reading(at(5), WEST)]
    (named,) = read(messages)
    (unnamed,) = read(messages, product=UNNAMED_PRODUCT)
    assert named.watch == WATCH
    assert unnamed.watch == str(UNNAMED_PRODUCT)
    assert dataclasses.replace(unnamed, watch=WATCH) == named


def test_a_file_with_no_product_value_is_named_unknown():
    # 0xFFFF is the product field's no-value marker; the reading is still usable.
    (got,) = read([info(at(4, 1), WEST), reading(at(5), WEST)], product=0xFFFF)
    assert got.watch == "unknown"


@pytest.mark.parametrize("created", [None, 1000], ids=["absent", "a bare count"])
def test_a_file_with_no_creation_date_time_has_none(created):
    (got,) = read([info(at(4, 1), WEST), reading(at(5), WEST)], created=created)
    assert got == a_reading(
        state=SETTLED, reading_time=at(5) - timedelta(seconds=WEST), file_time_created=None
    )


def _closing_then_daytime():
    """A day's closing reading, then a daytime reading of that day later in file order."""
    closing = reading(at(5), WEST, day_bpm=50)
    daytime = reading(at(4, 15), WEST, day_bpm=53)
    return [info(at(4, 1), WEST), closing, daytime], (SETTLED, 50)


def _daytime_then_closing():
    messages, expected = _closing_then_daytime()
    return [messages[0], messages[2], messages[1]], expected


def _later_daytime_first():
    """Two daytime readings of one day, the later-stamped one first in file order."""
    return [info(at(4, 1), WEST), reading(at(4, 15), WEST, day_bpm=53), reading(at(4, 9), WEST, day_bpm=55)], (
        NOT_FINAL,
        53,
    )


def _later_daytime_last():
    messages, expected = _later_daytime_first()
    return [messages[0], messages[2], messages[1]], expected


def _same_stamp_larger_first():
    """One stamp twice with two day figures: the larger one stands, whichever comes first."""
    return [info(at(4, 1), WEST), reading(at(4, 15), WEST, day_bpm=53), reading(at(4, 15), WEST, day_bpm=52)], (
        NOT_FINAL,
        53,
    )


def _same_stamp_larger_last():
    messages, expected = _same_stamp_larger_first()
    return [messages[0], messages[2], messages[1]], expected


def _two_closings_of_one_day():
    """A day closed at one offset, then closed again later at another: the later closing stands."""
    return [
        info(at(4, 1), EAST),
        reading(at(5), EAST, day_bpm=52),
        info(at(4, 20), WEST),
        reading(at(5), WEST, day_bpm=50),
    ], (SETTLED, 50)


@pytest.mark.parametrize(
    "case",
    [
        _closing_then_daytime,
        _daytime_then_closing,
        _later_daytime_first,
        _later_daytime_last,
        _same_stamp_larger_first,
        _same_stamp_larger_last,
        _two_closings_of_one_day,
    ],
    ids=lambda case: case.__name__.strip("_"),
)
def test_the_best_reading_per_day_is_kept_and_days_are_ordered(case):
    messages, (state, day_bpm) = case()
    assert [(r.day, r.state, r.garmin_day_bpm) for r in read(messages)] == [(date(2031, 3, 4), state, day_bpm)]

    # With readings of a later and an earlier day around them, in neither day order, each day
    # keeps its own best and the days come out in order. Noon UTC is the same local date at
    # either offset a case uses.
    later_day = built.Reading(at(9, 12), 61, 46)
    earlier_day = built.Reading(at(2, 12), 47, 46)
    got = read([messages[0], later_day, *messages[1:], earlier_day])
    assert [(r.day, r.state, r.garmin_day_bpm) for r in got] == [
        (date(2031, 3, 2), NOT_FINAL, 47),
        (date(2031, 3, 4), state, day_bpm),
        (date(2031, 3, 9), NOT_FINAL, 61),
    ]


@pytest.mark.parametrize("options", [{"other_at": 0}, {"other_at": 1}, {"other_at": 3}, {"one_local_number": True}])
def test_another_kind_of_message_and_the_record_layout_change_nothing(options):
    messages = [info(at(4, 1), WEST), reading(at(5), WEST), reading(at(5, 12), WEST, day_bpm=53)]
    plain = read(messages)
    assert len(plain) == 2
    assert read(messages, **options) == plain


# --- the rank ---------------------------------------------------------------------------------

#: The seven steps of the reference's rank row, in order: (step, column, a lower value, a higher).
RANK_STEPS = [
    ("settled over not_final", "state", NOT_FINAL, SETTLED),
    ("the later reading time", "reading_time", at(4, 19), at(4, 19, 0, 1)),
    ("the later creation time", "file_time_created", CREATED, CREATED + timedelta(seconds=1)),
    ("the larger day figure", "garmin_day_bpm", 50, 51),
    ("the larger 7-day figure", "garmin_7day_avg_bpm", 46, 47),
    ("the larger offset", "utc_offset_s", WEST, WEST + 1),
    ("the later watch name", "watch", "fr235", "fr945_lte"),
]
STEP_IDS = [step for step, *_ in RANK_STEPS]


def _assert_higher(higher: DayReading, lower: DayReading) -> None:
    assert outranks(higher, lower) is True
    assert outranks(lower, higher) is False
    assert rank_key(higher) > rank_key(lower)


@pytest.mark.parametrize(("step", "column", "low", "high"), RANK_STEPS, ids=STEP_IDS)
def test_each_rank_step_decides_alone(step, column, low, high):
    _assert_higher(a_reading(**{column: high}), a_reading(**{column: low}))


@pytest.mark.parametrize(
    ("column", "present"),
    [
        ("file_time_created", CREATED),
        ("garmin_7day_avg_bpm", 46),
        ("garmin_7day_avg_bpm", 0),
        ("garmin_7day_avg_bpm", -3),
    ],
    ids=["creation time", "7-day figure", "7-day figure of zero", "7-day figure below zero"],
)
def test_an_absent_value_ranks_lowest(column, present):
    _assert_higher(a_reading(**{column: present}), a_reading(**{column: None}))
    assert outranks(a_reading(**{column: None}), a_reading(**{column: None})) is False


@pytest.mark.parametrize("index", range(len(RANK_STEPS) - 1), ids=STEP_IDS[:-1])
def test_an_earlier_rank_step_beats_every_later_one(index):
    # Higher on this step and lower on every later one, against the reverse: this step decides.
    _, column, low, high = RANK_STEPS[index]
    later = RANK_STEPS[index + 1 :]
    winner = a_reading(**{column: high}, **{c: lo for _, c, lo, _ in later})
    loser = a_reading(**{column: low}, **{c: hi for _, c, _, hi in later})
    _assert_higher(winner, loser)
    # And against a reading that is higher on the very next step alone.
    _, next_column, next_low, next_high = RANK_STEPS[index + 1]
    _assert_higher(
        a_reading(**{column: high, next_column: next_low}), a_reading(**{column: low, next_column: next_high})
    )


#: garmin product name -> its number in the decoder's profile.
_PRODUCT_NUMBER = {name: number for number, name in profile.FIELD_TYPES["garmin_product"].enum.items()}


@pytest.mark.parametrize(("capital", "lower"), [("OHR", "fr235"), ("Edge_130", "edge1000")])
def test_the_watch_name_step_is_plain_string_order(capital, lower):
    # "The watch name later in string order", worked by hand: string order goes by code point,
    # and every capital letter comes before every lower-case one ("O" is U+004F and "f" U+0066;
    # "E" is U+0045 and "e" U+0065). So the lower-case name is the later one, and its reading
    # stands. Compared without regard to case the capital name would be the later one ("ohr"
    # after "fr235"; "edge_130" after "edge1000", "_" being after "1"), which is why the pair
    # tells the two orders apart.
    assert capital[0].isupper() and lower == lower.lower()
    assert capital.casefold() > lower.casefold()

    # Both are names the decoder gives a file: two files that differ in the product alone.
    messages = [info(at(4, 1), WEST), reading(at(5), WEST)]
    (of_capital,) = read(messages, product=_PRODUCT_NUMBER[capital])
    (of_lower,) = read(messages, product=_PRODUCT_NUMBER[lower])
    assert (of_capital.watch, of_lower.watch) == (capital, lower)
    assert dataclasses.replace(of_capital, watch=lower) == of_lower

    _assert_higher(of_lower, of_capital)
    _assert_higher(a_reading(watch=lower), a_reading(watch=capital))


def test_outranks_is_strict():
    one = a_reading()
    assert outranks(one, one) is False
    assert outranks(one, a_reading()) is False
    assert outranks(a_reading(), one) is False
    assert rank_key(one) == rank_key(a_reading())


def test_two_readings_of_one_day_and_serial_that_tie_have_every_column_equal():
    # The rank reads every stored column but the row's key, so a tie leaves nothing to differ.
    other = {
        "watch": "fr945_lte",
        "state": SETTLED,
        "garmin_day_bpm": 51,
        "garmin_7day_avg_bpm": None,
        "reading_time": at(4, 19, 0, 1),
        "utc_offset_s": EAST,
        "file_time_created": None,
    }
    key = {"day", "watch_serial"}
    assert set(other) == {f.name for f in dataclasses.fields(DayReading)} - key
    for column, value in other.items():
        changed = a_reading(**{column: value})
        assert rank_key(changed) != rank_key(a_reading()), column
        assert outranks(changed, a_reading()) != outranks(a_reading(), changed), column


def test_any_order_of_the_same_readings_leaves_the_same_one_standing():
    readings = [
        a_reading(),
        a_reading(),
        a_reading(garmin_7day_avg_bpm=None),
        a_reading(file_time_created=None, garmin_day_bpm=60),
        a_reading(reading_time=at(4, 20), garmin_day_bpm=41),
        a_reading(state=SETTLED, reading_time=at(4, 7), garmin_day_bpm=40, watch="a"),
    ]
    standing = set()
    for order in itertools.permutations(readings):
        stored = order[0]
        for new in order[1:]:
            if outranks(new, stored):
                stored = new
        standing.add(stored)
    assert standing == {readings[-1]}


def test_a_day_reading_cannot_be_changed_in_place():
    with pytest.raises(dataclasses.FrozenInstanceError):
        a_reading().garmin_day_bpm = 1  # type: ignore[misc]


# --- raw files: the shapes the hand-built writer cannot write ----------------------------------

_GLOBAL = {mesg_type.name: number for number, mesg_type in profile.MESSAGE_TYPES.items()}
#: FIT base type byte -> ``struct`` code of one element.
_CODE = {0x00: "B", 0x01: "b", 0x02: "B", 0x84: "H", 0x85: "i", 0x86: "I", 0x8C: "I", 0x8F: "Q"}

ENUM, SINT8, UINT8, UINT16, SINT32, UINT32, STRING, FLOAT32, UINT32Z, UINT64 = (
    0x00,
    0x01,
    0x02,
    0x84,
    0x85,
    0x86,
    0x07,
    0x88,
    0x8C,
    0x8F,
)


def raw_file(*records) -> bytes:
    """A valid FIT file of ``records``, each ``(kind, [(field number, base type, value), ...])``.

    A value is an integer, packed little-endian as one element of the base type, or the field's
    bytes as they are written. Every record is written under local message number 0 with its
    own definition before it. The header and the file carry their CRCs.
    """
    body = bytearray()
    for kind, fields in records:
        packed = [v if isinstance(v, bytes) else struct.pack("<" + _CODE[base], v) for _, base, v in fields]
        body += struct.pack("<BBBHB", 0x40, 0, 0, _GLOBAL[kind], len(fields))
        body += b"".join(struct.pack("<BBB", number, len(raw), base) for (number, base, _), raw in zip(fields, packed))
        body += b"\x00" + b"".join(packed)
    header = bytearray(struct.pack("<BBHI4sH", 14, 0x20, 2132, len(body), b".FIT", 0))
    struct.pack_into("<H", header, 12, compute_crc(header, start=0, end=12))
    data = bytes(header) + bytes(body)
    return data + struct.pack("<H", compute_crc(data))


MONITORING_B, ACTIVITY, GARMIN = 32, 4, 1
#: file type name -> its number in the decoder's profile.
_FILE_TYPE_NUMBER = {name: number for number, name in profile.FIELD_TYPES["file"].enum.items()}
#: The two other file types the profile names "monitoring": neither is an all-day file the rule reads.
OTHER_MONITORING_TYPES = ["monitoring_a", "monitoring_daily"]
INFO_AT = built.fit_seconds(at(4, 1))
#: 12:00 on the 5th on the clock of a watch ``WEST`` of UTC: a daytime reading of the 5th.
NOON = built.fit_seconds(at(5, 12)) - WEST

TYPE = (0, ENUM, MONITORING_B)
MANUFACTURER = (1, UINT16, GARMIN)
PRODUCT_FIELD = (2, UINT16, PRODUCT)
SERIAL_FIELD = (3, UINT32Z, SERIAL)
CREATED_FIELD = (4, UINT32, built.fit_seconds(CREATED))
STAMP = (253, UINT32, NOON)
WEEK = (0, UINT8, 46)
DAY = (1, UINT8, 50)

FILE_ID = ("file_id", [TYPE, MANUFACTURER, PRODUCT_FIELD, SERIAL_FIELD, CREATED_FIELD])
INFO = ("monitoring_info", [(253, UINT32, INFO_AT), (0, UINT32, INFO_AT + WEST)])
READING = ("monitoring_hr_data", [STAMP, WEEK, DAY])
#: Another kind of message that has a ``serial_number`` of its own (its field 3).
DEVICE_INFO = ("device_info", [(253, UINT32, INFO_AT), (3, UINT32Z, SERIAL)])


def file_id(*fields):
    return ("file_id", list(fields))


def hr_data(*fields):
    return ("monitoring_hr_data", list(fields))


def read_raw(*records) -> list[DayReading]:
    return day_readings(fit_parser.decode(raw_file(*records)))


#: What the plain raw file gives: the reading every usable shape below is compared with.
PLAIN = a_reading(day=date(2031, 3, 5), reading_time=at(5, 12) - timedelta(seconds=WEST))


def test_the_plain_raw_file_gives_its_reading():
    assert read_raw(FILE_ID, INFO, READING) == [PLAIN]


#: Shapes that give no reading: each is the plain file with one thing changed.
NOT_USABLE = {
    "no day's-own field in the definition": (FILE_ID, INFO, hr_data(STAMP, (0, UINT8, 55))),
    "the day's-own field an array": (FILE_ID, INFO, hr_data(STAMP, WEEK, (1, UINT8, bytes([50, 51])))),
    "the day's-own field a string": (FILE_ID, INFO, hr_data(STAMP, WEEK, (1, STRING, b"50\x00"))),
    "the day's-own field a float": (FILE_ID, INFO, hr_data(STAMP, WEEK, (1, FLOAT32, struct.pack("<f", 50.0)))),
    "the day's-own field negative": (FILE_ID, INFO, hr_data(STAMP, WEEK, (1, SINT8, -3))),
    "the day's-own field beyond the store's integers": (FILE_ID, INFO, hr_data(STAMP, WEEK, (1, UINT64, 2**63))),
    "the day's-own field twice, the first without a value": (
        FILE_ID,
        INFO,
        hr_data(STAMP, WEEK, (1, UINT8, 0xFF), DAY),
    ),
    "no timestamp field in the reading": (FILE_ID, INFO, hr_data(WEEK, DAY)),
    "the reading's timestamp a negative count": (FILE_ID, INFO, hr_data((253, SINT32, -5), WEEK, DAY)),
    "the monitoring_info's timestamp a negative count": (
        FILE_ID,
        ("monitoring_info", [(253, SINT32, -5), (0, UINT32, INFO_AT + WEST)]),
        READING,
    ),
    "no local_timestamp field in the monitoring_info": (
        FILE_ID,
        ("monitoring_info", [(253, UINT32, INFO_AT)]),
        READING,
    ),
    "no serial field in the file_id": (file_id(TYPE, MANUFACTURER, PRODUCT_FIELD, CREATED_FIELD), INFO, READING),
    # The serial is the file_id's alone: another kind's serial does not stand in for it.
    "no serial field in the file_id, a serial in a device_info": (
        file_id(TYPE, MANUFACTURER, PRODUCT_FIELD, CREATED_FIELD),
        DEVICE_INFO,
        INFO,
        READING,
    ),
    "the serial a string": (file_id(TYPE, MANUFACTURER, PRODUCT_FIELD, (3, STRING, b"12\x00\x00")), INFO, READING),
    "the serial zero under a type that keeps zero": (
        file_id(TYPE, MANUFACTURER, PRODUCT_FIELD, (3, UINT32, 0)),
        INFO,
        READING,
    ),
    "the serial negative": (file_id(TYPE, MANUFACTURER, PRODUCT_FIELD, (3, SINT32, -7)), INFO, READING),
    "the serial beyond the store's integers": (
        file_id(TYPE, MANUFACTURER, PRODUCT_FIELD, (3, UINT64, 2**63)),
        INFO,
        READING,
    ),
    "no file_id": (INFO, READING),
    "two file_id, the first without a serial": (
        file_id(TYPE, MANUFACTURER, PRODUCT_FIELD, CREATED_FIELD),
        FILE_ID,
        INFO,
        READING,
    ),
    "the file type another one": (
        file_id((0, ENUM, ACTIVITY), MANUFACTURER, PRODUCT_FIELD, SERIAL_FIELD, CREATED_FIELD),
        INFO,
        READING,
    ),
    "the file type a number the profile does not name": (
        file_id((0, ENUM, 200), MANUFACTURER, PRODUCT_FIELD, SERIAL_FIELD, CREATED_FIELD),
        INFO,
        READING,
    ),
    "no file type field": (file_id(MANUFACTURER, PRODUCT_FIELD, SERIAL_FIELD, CREATED_FIELD), INFO, READING),
    **{
        f"the file type {name}": (
            file_id((0, ENUM, _FILE_TYPE_NUMBER[name]), MANUFACTURER, PRODUCT_FIELD, SERIAL_FIELD, CREATED_FIELD),
            INFO,
            READING,
        )
        for name in OTHER_MONITORING_TYPES
    },
}


@pytest.mark.parametrize("records", NOT_USABLE.values(), ids=NOT_USABLE.keys())
def test_a_shape_the_rule_does_not_read_gives_no_reading(records):
    assert read_raw(*records) == []


def test_the_serial_of_another_kind_is_decoded_and_still_not_the_files():
    # The premise of that not-usable case: the decoder does give the device_info its serial,
    # and the file_id none. The rule reads the file_id's alone.
    messages = fit_parser.decode(raw_file(*NOT_USABLE["no serial field in the file_id, a serial in a device_info"]))
    serials = {message.name: message.get_value("serial_number", fallback=None) for message in messages}
    assert serials == {"file_id": None, "device_info": SERIAL, "monitoring_info": None, "monitoring_hr_data": None}
    assert day_readings(messages) == []


@pytest.mark.parametrize("name", OTHER_MONITORING_TYPES)
def test_another_monitoring_file_type_decodes_to_its_name_and_gives_no_reading(name):
    # The premise of those two not-usable cases: the decoder names the type, so the file is
    # refused as that named type and not as a number the profile does not name.
    assert _FILE_TYPE_NUMBER["monitoring_b"] == MONITORING_B != _FILE_TYPE_NUMBER[name]
    messages = fit_parser.decode(raw_file(*NOT_USABLE[f"the file type {name}"]))
    assert (messages[0].name, messages[0].get_value("type")) == ("file_id", name)
    assert day_readings(messages) == []


#: Shapes that still give a reading: (the records, the columns that differ from ``PLAIN``).
USABLE = {
    "a day's-own figure wider than a byte": (
        (FILE_ID, INFO, hr_data(STAMP, WEEK, (1, UINT16, 300))),
        {"garmin_day_bpm": 300},
    ),
    "no 7-day field in the definition": ((FILE_ID, INFO, hr_data(STAMP, DAY)), {"garmin_7day_avg_bpm": None}),
    "the 7-day field an array": (
        (FILE_ID, INFO, hr_data(STAMP, (0, UINT8, bytes([46, 47])), DAY)),
        {"garmin_7day_avg_bpm": None},
    ),
    "the 7-day field a string": (
        (FILE_ID, INFO, hr_data(STAMP, (0, STRING, b"46\x00"), DAY)),
        {"garmin_7day_avg_bpm": None},
    ),
    "the 7-day field beyond the store's integers": (
        (FILE_ID, INFO, hr_data(STAMP, (0, UINT64, 2**63), DAY)),
        {"garmin_7day_avg_bpm": None},
    ),
    # Stored as written: the day's-own figure has a floor of 1, the 7-day figure has none.
    "the 7-day field a negative number under a signed type": (
        (FILE_ID, INFO, hr_data(STAMP, (0, SINT8, -3), DAY)),
        {"garmin_7day_avg_bpm": -3},
    ),
    "another manufacturer's product number": (
        (file_id(TYPE, (1, UINT16, 255), PRODUCT_FIELD, SERIAL_FIELD, CREATED_FIELD), INFO, READING),
        {"watch": str(PRODUCT)},
    ),
    "no product field in the file_id": (
        (file_id(TYPE, MANUFACTURER, SERIAL_FIELD, CREATED_FIELD), INFO, READING),
        {"watch": "unknown"},
    ),
    "the product field an array": (
        (file_id(TYPE, MANUFACTURER, (2, UINT16, struct.pack("<2H", 1, 2)), SERIAL_FIELD, CREATED_FIELD), INFO, READING),
        {"watch": "unknown"},
    ),
    "no creation time field in the file_id": (
        (file_id(TYPE, MANUFACTURER, PRODUCT_FIELD, SERIAL_FIELD), INFO, READING),
        {"file_time_created": None},
    ),
    "two file_id, the first with the serial": (
        (FILE_ID, file_id(TYPE, MANUFACTURER, PRODUCT_FIELD, CREATED_FIELD), INFO, READING),
        {},
    ),
    "the monitoring_info before the file_id": ((INFO, FILE_ID, READING), {}),
    "a local_timestamp that is a small count": (
        (FILE_ID, ("monitoring_info", [(253, UINT32, INFO_AT), (0, UINT32, 1000)]), READING),
        # The decoder reads a local_timestamp of any size as a date-time, and no bound is applied
        # to the offset: the watch's clock reads 1000 s past the FIT epoch, 41 years behind UTC.
        {"utc_offset_s": 1000 - INFO_AT, "day": date(1990, 1, 1)},
    ),
}


@pytest.mark.parametrize(("records", "differs"), USABLE.values(), ids=USABLE.keys())
def test_a_shape_the_rule_reads_gives_its_reading(records, differs):
    assert read_raw(*records) == [dataclasses.replace(PLAIN, **differs)]


# --- a decoded file without the messages -------------------------------------------------------

WITHOUT_THE_MESSAGES = [
    "sample_run.fit",
    "sample_health_snapshot.fit",
    "strap_hrv_capture.fit",
    "wrist_ppg_hrv_snapshot.fit",
    "nights/night_recent.fit",
]


@pytest.mark.parametrize("fixture", WITHOUT_THE_MESSAGES)
def test_the_rule_never_raises_on_a_decoded_file_without_the_messages(fixture):
    messages = fit_parser.decode((FIXTURES / fixture).read_bytes())
    assert not {"monitoring_info", "monitoring_hr_data"} & {message.name for message in messages}
    assert day_readings(messages) == []


def test_a_file_of_a_file_id_alone_and_no_message_at_all_give_no_reading():
    assert read([]) == []
    assert read([info(at(4, 1), WEST)]) == []
    assert day_readings([]) == []


# --- a local time the calendar cannot hold ------------------------------------------------------


class _Message:
    """A stand-in for a decoded message: a name, and values by field name or number."""

    def __init__(self, name: str, values: dict):
        self.name = name
        self._values = values

    def get_value(self, field, *, fallback=None, **_):
        return self._values.get(field, fallback)


def _stand_ins(info_utc: datetime, info_local: datetime, reading_utc: datetime) -> list[_Message]:
    return [
        _Message("file_id", {"type": "monitoring_b", "serial_number": SERIAL, 2: WATCH, "time_created": CREATED}),
        _Message("monitoring_info", {"timestamp": info_utc, "local_timestamp": info_local}),
        _Message(
            "monitoring_hr_data",
            {"timestamp": reading_utc, "current_day_resting_heart_rate": 50, "resting_heart_rate": 46},
        ),
    ]


def test_the_stand_in_messages_read_as_the_decoded_ones_do():
    got = day_readings(_stand_ins(at(4, 1), at(4, 1) + timedelta(seconds=WEST), at(4, 19)))
    assert got == [a_reading(day=date(2031, 3, 4), reading_time=at(4, 19))]


@pytest.mark.parametrize(
    ("kind", "field"),
    [("monitoring_hr_data", "current_day_resting_heart_rate"), ("file_id", "serial_number")],
)
def test_a_true_or_false_value_is_not_a_whole_number(kind, field):
    messages = _stand_ins(at(4, 1), at(4, 1) + timedelta(seconds=WEST), at(4, 19))
    for message in messages:
        if message.name == kind:
            message._values[field] = True
    assert day_readings(messages) == []


def test_a_true_or_false_7day_value_is_none():
    messages = _stand_ins(at(4, 1), at(4, 1) + timedelta(seconds=WEST), at(4, 19))
    messages[2]._values["resting_heart_rate"] = True
    assert day_readings(messages) == [
        a_reading(day=date(2031, 3, 4), reading_time=at(4, 19), garmin_7day_avg_bpm=None)
    ]


FIRST_MOMENT = datetime(1, 1, 1, tzinfo=UTC)
LAST_DAY = datetime(9999, 12, 31, tzinfo=UTC)


@pytest.mark.parametrize(
    ("info_local", "reading_utc"),
    [
        (LAST_DAY, at(6, 1)),  # two days after the info: past the last year
        (FIRST_MOMENT, at(3, 1)),  # one day before the info: before the first year
        (FIRST_MOMENT, at(4, 1)),  # midnight of the first day: the day before it does not exist
    ],
    ids=["past the last year", "before the first year", "the day before the first day"],
)
def test_a_local_time_beyond_the_calendar_is_not_usable(info_local, reading_utc):
    assert day_readings(_stand_ins(at(4, 1), info_local, reading_utc)) == []


def test_a_far_stamp_the_decoder_accepts_never_raises():
    # A monitoring_info whose timestamp is the first date-time the decoder reads (1998) and
    # whose local_timestamp is written under a 64-bit base type.
    def with_local_timestamp(fit_seconds: int) -> bytes:
        stamps = [(253, UINT32, 0x10000000), (0, UINT64, fit_seconds)]
        return raw_file(FILE_ID, ("monitoring_info", stamps), READING)

    # With a near local_timestamp the file is read on every platform: the decoder turns the
    # 64-bit field into a date-time, and the reading takes the offset the two stamps give.
    (near,) = day_readings(fit_parser.decode(with_local_timestamp(INFO_AT + WEST)))
    assert near.utc_offset_s == INFO_AT + WEST - 0x10000000

    # With a local_timestamp near the end of year 9997 there are two outcomes, by platform.
    try:
        messages = fit_parser.decode(with_local_timestamp(252_700_000_000))
    except FitParseFailure as refusal:
        # Windows: the platform's clock function refuses the far stamp, the decoder refuses the
        # file, and no message reaches the rule. Nowhere else is a refusal expected.
        assert sys.platform == "win32"
        assert isinstance(refusal.__cause__, OSError)
        return

    # Elsewhere (Linux): the file decodes, both stamps of the monitoring_info are date-times,
    # so the reading has an offset, and its local time is past the last year the calendar holds.
    assert [message.name for message in messages] == ["file_id", "monitoring_info", "monitoring_hr_data"]
    utc = messages[1].get_value("timestamp")
    local = messages[1].get_value("local_timestamp")
    assert isinstance(utc, datetime) and isinstance(local, datetime)
    assert local.year == 9997
    reading_time = messages[2].get_value("timestamp")
    assert isinstance(reading_time, datetime)
    with pytest.raises(OverflowError):
        reading_time + (local - utc)
    assert day_readings(messages) == []
