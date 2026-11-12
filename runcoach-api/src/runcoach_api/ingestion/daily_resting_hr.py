"""The reading rule of the daily resting heart rate: one decoded all-day file -> its day readings.

A watch's all-day (``monitoring_b``) file carries ``monitoring_hr_data`` messages, each with the
day's own resting heart rate as the watch wrote it (``current_day_resting_heart_rate``) and
Garmin's 7-day average beside it (``resting_heart_rate``). ``day_readings`` turns the messages
``fit_parser.decode`` returns into the file's best reading for each local day; ``rank_key`` and
``outranks`` say which of two readings of one (day, watch serial) stands. The rule is the F036
reference's section 2, and the ``watch`` name its section 3. Nothing here stores, serves or
decides anything: the figures are Garmin's, kept as written (F036 rulings R5 and R6), and this
module is a pure function of the messages it is given.

**A usable reading** is a ``monitoring_hr_data`` message for which all of these hold:

- the file's ``file_id`` names the type ``monitoring_b`` and has a ``serial_number`` (a whole
  number, 1 or more, within the store's integer range). The first ``file_id`` is the file's;
- its ``timestamp`` is a date-time. The decoder leaves a bare count of seconds (a value below
  ``0x10000000``) an integer, and that is no date-time;
- its ``current_day_resting_heart_rate`` is a whole number, 1 or more. A message with a 7-day
  figure and no day's-own figure is not usable. No plausibility band is applied;
- a ``monitoring_info`` whose ``timestamp`` and ``local_timestamp`` are both date-times comes
  before it in file order.

**The local day.** The offset is ``local_timestamp`` minus ``timestamp`` of the nearest such
``monitoring_info`` before the reading in file order, in whole seconds, with no bound. The
reading's local time is its ``timestamp`` plus that offset, by date-time arithmetic alone: the
watch's own clock is the only clock, and no configured zone is read. A reading at exactly
00:00:00 local is the closing reading of the local day before (``settled``, ``day`` is that date
less one); any other reading is ``not_final`` on its own local date. A local time the calendar
cannot hold is not usable.

**The rank** of two readings of one (day, serial) has seven steps, in order: ``settled`` over
``not_final``; the later ``reading_time``; the later ``file_time_created`` (absent lowest); the
larger day figure; the larger 7-day figure (absent lowest); the larger ``utc_offset_s``; the
``watch`` name later in string order. The seven steps read every column of a reading but its
key, so two readings of one (day, serial) that tie are equal column for column, and a writer
that replaces a stored reading only when ``outranks`` says so ends with the same readings
whatever order the files arrive in.

A value the rule reads is the first field of that name in its message. A value of another shape
(an array, a string where a number belongs, a number that is not whole) is treated as absent.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from runcoach_api.ingestion.mapping import _UNKNOWN_SOURCE_DEVICE, storable

MONITORING_FILE_TYPE = "monitoring_b"
SETTLED = "settled"
NOT_FINAL = "not_final"

#: ``file_id`` field 2. The decoder presents it under a name that depends on the manufacturer
#: (``garmin_product`` in a Garmin file, ``product`` in another), so it is read by number.
_PRODUCT_FIELD = 2

_ONE_SECOND = timedelta(seconds=1)
_ONE_DAY = timedelta(days=1)
_MIDNIGHT = time(0, 0, 0)


@dataclass(frozen=True)
class DayReading:
    """One watch's reading of one local day, with every column the store keeps for it."""

    #: the local day the reading belongs to, by the watch's own clock
    day: date
    watch_serial: int
    #: the decoder's name for the ``file_id`` product, or the product number as a string
    watch: str
    #: ``settled`` (the day's closing reading) or ``not_final``
    state: str
    #: ``current_day_resting_heart_rate``, as written
    garmin_day_bpm: int
    #: ``resting_heart_rate``, Garmin's 7-day average, or ``None`` when the message has none
    garmin_7day_avg_bpm: int | None
    #: the reading's ``timestamp``, UTC
    reading_time: datetime
    #: the watch's clock less UTC, in seconds
    utc_offset_s: int
    #: ``file_id.time_created``, UTC, or ``None`` when the file has none
    file_time_created: datetime | None


def rank_key(reading: DayReading) -> tuple:
    """The seven rank steps of ``reading``, in order: the higher key is the better reading."""
    created = reading.file_time_created
    week_avg = reading.garmin_7day_avg_bpm
    return (
        reading.state == SETTLED,
        reading.reading_time,
        (created is not None, created if created is not None else reading.reading_time),
        reading.garmin_day_bpm,
        (week_avg is not None, week_avg if week_avg is not None else 0),
        reading.utc_offset_s,
        reading.watch,
    )


def outranks(new: DayReading, stored: DayReading) -> bool:
    """True only when ``new`` ranks strictly higher than ``stored``: an equal reading does not."""
    return rank_key(new) > rank_key(stored)


def _value(message: Any, field: str | int) -> Any:
    return message.get_value(field, fallback=None)


def _date_time(value: Any) -> datetime | None:
    """``value`` when it is a date-time (the decoder labels every one UTC), else ``None``."""
    return value if isinstance(value, datetime) else None


def _whole_number(value: Any) -> int | None:
    """``value`` when it is a whole number the store can hold, else ``None``."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if storable(value) is not None else None


def _watch(file_id: Any) -> str:
    product = _value(file_id, _PRODUCT_FIELD)
    if isinstance(product, str):
        return product
    number = _whole_number(product)
    return _UNKNOWN_SOURCE_DEVICE if number is None else str(number)


def _offset_s(monitoring_info: Any) -> int | None:
    """The watch's clock less UTC in whole seconds, or ``None`` without both stamps as date-times."""
    utc = _date_time(_value(monitoring_info, "timestamp"))
    local = _date_time(_value(monitoring_info, "local_timestamp"))
    if utc is None or local is None:
        return None
    return (local - utc) // _ONE_SECOND


def _local_day(reading_time: datetime, utc_offset_s: int) -> tuple[date, str] | None:
    """The reading's local day and state, or ``None`` when the calendar cannot hold its local time."""
    try:
        local = reading_time + timedelta(seconds=utc_offset_s)
        if local.time() == _MIDNIGHT:
            return local.date() - _ONE_DAY, SETTLED
        return local.date(), NOT_FINAL
    except OverflowError:
        return None


def day_readings(messages: Sequence[Any]) -> list[DayReading]:
    """The file's best reading for each local day, ordered by day; ``[]`` when none is usable.

    ``messages`` is the list ``fit_parser.decode`` returns for one file. Never raises on a
    decoded file, whatever messages it holds or lacks.
    """
    file_id = next((message for message in messages if message.name == "file_id"), None)
    if file_id is None or _value(file_id, "type") != MONITORING_FILE_TYPE:
        return []
    serial = _whole_number(_value(file_id, "serial_number"))
    if serial is None or serial < 1:
        return []
    watch = _watch(file_id)
    created = _date_time(_value(file_id, "time_created"))

    offset_s: int | None = None
    best: dict[date, DayReading] = {}
    for message in messages:
        if message.name == "monitoring_info":
            found = _offset_s(message)
            if found is not None:
                offset_s = found
            continue
        if message.name != "monitoring_hr_data" or offset_s is None:
            continue
        reading_time = _date_time(_value(message, "timestamp"))
        day_bpm = _whole_number(_value(message, "current_day_resting_heart_rate"))
        if reading_time is None or day_bpm is None or day_bpm < 1:
            continue
        placed = _local_day(reading_time, offset_s)
        if placed is None:
            continue
        day, state = placed
        reading = DayReading(
            day=day,
            watch_serial=serial,
            watch=watch,
            state=state,
            garmin_day_bpm=day_bpm,
            garmin_7day_avg_bpm=_whole_number(_value(message, "resting_heart_rate")),
            reading_time=reading_time,
            utc_offset_s=offset_s,
            file_time_created=created,
        )
        stored = best.get(day)
        if stored is None or outranks(reading, stored):
            best[day] = reading
    return [best[day] for day in sorted(best)]
