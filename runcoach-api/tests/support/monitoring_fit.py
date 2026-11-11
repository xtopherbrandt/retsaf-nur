"""Write a hand-built all-day (``monitoring_b``) FIT file for a test.

Loaded by tests with ``importlib.util.spec_from_file_location``, as the other
``tests/support`` modules are. Nothing here reads or writes a file: the bytes
are returned.

``monitoring_file(serial, product, time_created, messages, ...)`` writes a
valid file (a 14-byte header with its CRC, definitions, data, the file CRC;
the layout of ``import_archive.minimal_fit``) holding:

- one ``file_id`` message: ``type`` ``monitoring_b``, ``manufacturer`` Garmin,
  ``product`` (the number), ``serial_number`` and ``time_created``. A serial
  or a ``time_created`` of ``None`` is written as the field's invalid value,
  which the decoder reads as ``None``.
- then ``messages``, in the order given, so a reading can come before any
  ``monitoring_info``. Each is a ``MonitoringInfo(timestamp, local_timestamp)``
  (either may be ``None``) or a ``Reading(timestamp, day_bpm, week_avg_bpm)``
  (either figure may be ``None``): ``day_bpm`` is
  ``current_day_resting_heart_rate`` and ``week_avg_bpm`` is
  ``resting_heart_rate``, Garmin's 7-day average.

A stamp is a time-zone-aware ``datetime`` or a raw integer of FIT seconds
(since 1989-12-31T00:00:00Z). A raw integer below ``0x10000000`` is a count
of seconds to the decoder, not a date-time, and decodes as that integer. A
``local_timestamp`` is the watch's wall clock: pass it labelled UTC, as the
decoder returns it.

Options: ``other_at=i`` adds one message of a fourth kind (``monitoring``,
with a ``timestamp`` and a ``heart_rate``) before ``messages[i]``, or after
the last message when ``i == len(messages)``. ``one_local_number=True`` writes
every record under local message number 0, redefining it whenever the kind
changes, as a watch does; by default each kind has its own local number,
defined once at its first use.

Global message numbers come from the decoder library's profile, by name.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from fitdecode import profile
from fitdecode.utils import compute_crc

FILE_TYPE_MONITORING_B = 32
GARMIN = 1

#: Unix seconds of the FIT epoch, 1989-12-31T00:00:00Z.
FIT_EPOCH_S = int(datetime(1989, 12, 31, tzinfo=UTC).timestamp())

INVALID_UINT8 = 0xFF
INVALID_UINT32 = 0xFFFFFFFF
INVALID_UINT32Z = 0

#: The fourth kind's values: made up, and the same in every file.
OTHER_KIND = "monitoring"
OTHER_TIMESTAMP = 1_300_000_000
OTHER_HEART_RATE = 140

Stamp = datetime | int | None


@dataclass(frozen=True)
class MonitoringInfo:
    """A ``monitoring_info`` message: the UTC stamp and the watch's local wall clock."""

    timestamp: Stamp
    local_timestamp: Stamp


@dataclass(frozen=True)
class Reading:
    """A ``monitoring_hr_data`` message: the day's own figure and Garmin's 7-day average."""

    timestamp: datetime | int
    day_bpm: int | None
    week_avg_bpm: int | None


_GLOBAL = {mesg_type.name: global_num for global_num, mesg_type in profile.MESSAGE_TYPES.items()}

# kind -> (local number when each kind has its own, [(field number, size, base type)])
_LAYOUT: dict[str, tuple[int, list[tuple[int, int, int]]]] = {
    # type (enum), manufacturer and product (uint16), serial_number (uint32z), time_created (uint32)
    "file_id": (0, [(0, 1, 0x00), (1, 2, 0x84), (2, 2, 0x84), (3, 4, 0x8C), (4, 4, 0x86)]),
    # timestamp, local_timestamp (uint32)
    "monitoring_info": (1, [(253, 4, 0x86), (0, 4, 0x86)]),
    # timestamp (uint32), resting_heart_rate, current_day_resting_heart_rate (uint8)
    "monitoring_hr_data": (2, [(253, 4, 0x86), (0, 1, 0x02), (1, 1, 0x02)]),
    # timestamp (uint32), heart_rate (uint8)
    OTHER_KIND: (3, [(253, 4, 0x86), (27, 1, 0x02)]),
}


def fit_seconds(stamp: datetime) -> int:
    """A time-zone-aware ``datetime`` as FIT seconds."""
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("a stamp needs a time zone: pass a datetime labelled UTC")
    return int(stamp.timestamp()) - FIT_EPOCH_S


def _stamp(value: Stamp, what: str, *, required: bool = False) -> int:
    if value is None:
        if required:
            raise ValueError(f"{what} is required")
        return INVALID_UINT32
    raw = fit_seconds(value) if isinstance(value, datetime) else value
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw < INVALID_UINT32:
        raise ValueError(f"{what} {raw!r} is not a uint32 FIT stamp")
    return raw


def _bpm(value: int | None, what: str) -> int:
    if value is None:
        return INVALID_UINT8
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < INVALID_UINT8:
        raise ValueError(f"{what} {value!r} is not a uint8 bpm figure")
    return value


def _file_id(serial: int | None, product: int, time_created: Stamp) -> bytes:
    if serial is None:
        serial = INVALID_UINT32Z
    elif isinstance(serial, bool) or not isinstance(serial, int) or not 0 < serial <= 0xFFFFFFFF:
        raise ValueError(f"serial {serial!r} is not a uint32z value (None writes an absent serial)")
    return struct.pack(
        "<BHHII", FILE_TYPE_MONITORING_B, GARMIN, product, serial, _stamp(time_created, "time_created")
    )


def _payload(message: object) -> tuple[str, bytes]:
    if isinstance(message, MonitoringInfo):
        return "monitoring_info", struct.pack(
            "<II",
            _stamp(message.timestamp, "monitoring_info timestamp"),
            _stamp(message.local_timestamp, "monitoring_info local_timestamp"),
        )
    if isinstance(message, Reading):
        return "monitoring_hr_data", struct.pack(
            "<IBB",
            _stamp(message.timestamp, "reading timestamp", required=True),
            _bpm(message.week_avg_bpm, "week_avg_bpm"),
            _bpm(message.day_bpm, "day_bpm"),
        )
    raise TypeError(f"a message is a MonitoringInfo or a Reading, not {type(message).__name__}")


def monitoring_file(
    serial: int | None,
    product: int,
    time_created: Stamp,
    messages: Sequence[MonitoringInfo | Reading],
    *,
    other_at: int | None = None,
    one_local_number: bool = False,
) -> bytes:
    """A ``monitoring_b`` FIT file of one ``file_id`` message and ``messages`` in the order given."""
    if other_at is not None and not 0 <= other_at <= len(messages):
        raise ValueError(f"other_at {other_at} is outside 0..{len(messages)}")
    payloads = [("file_id", _file_id(serial, product, time_created))]
    for index, message in enumerate(messages):
        if index == other_at:
            payloads.append((OTHER_KIND, struct.pack("<IB", OTHER_TIMESTAMP, OTHER_HEART_RATE)))
        payloads.append(_payload(message))
    if other_at == len(messages):
        payloads.append((OTHER_KIND, struct.pack("<IB", OTHER_TIMESTAMP, OTHER_HEART_RATE)))

    body = bytearray()
    defined: dict[int, str] = {}
    for kind, values in payloads:
        own_local, fields = _LAYOUT[kind]
        local = 0 if one_local_number else own_local
        if defined.get(local) != kind:
            body += struct.pack("<BBBHB", 0x40 | local, 0, 0, _GLOBAL[kind], len(fields))
            body += b"".join(struct.pack("<BBB", *field) for field in fields)
            defined[local] = kind
        body += bytes([local]) + values

    header = bytearray(struct.pack("<BBHI4sH", 14, 0x20, 2132, len(body), b".FIT", 0))
    struct.pack_into("<H", header, 12, compute_crc(header, start=0, end=12))
    data = bytes(header) + bytes(body)
    return data + struct.pack("<H", compute_crc(data))
