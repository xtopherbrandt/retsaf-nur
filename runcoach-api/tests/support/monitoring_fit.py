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
or its fields change, as a watch does; by default each kind has its own local
number, defined at its first use and again whenever its fields change.

**More fields.** A message can carry fields beyond the ones above, each an
``Extra(number, base_type, values)``: ``file_id_extras`` for the ``file_id``
message, ``extras`` on a ``MonitoringInfo`` or a ``Reading``. ``number`` is
the field definition number (one the profile names for that kind, or one it
does not), ``base_type`` the FIT base type byte as a definition carries it
(``0x84`` uint16, ``0x83`` sint16, ...), and ``values`` either a tuple of
integers (one is a scalar field, two or more an array field; each is packed
little-endian as one element of the base type) or ``bytes``, written as given
under that base type byte whatever it is (a string, or a shape no well-formed
file has: a size that is not a whole number of elements, a base type byte the
protocol does not define). An extra is written after the message's own
fields, or before them with ``first=True``, in the order given. Two messages
of one kind with different extras are two definitions. A call with no extra
writes the same bytes as before extras existed.

Global message numbers come from the decoder library's profile, by name.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass, field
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

#: FIT base type byte -> ``struct`` code of one element, for the integer types an ``Extra`` packs.
ELEMENT_CODE: dict[int, str] = {
    0x00: "B",  # enum
    0x01: "b",  # sint8
    0x02: "B",  # uint8
    0x83: "h",  # sint16
    0x84: "H",  # uint16
    0x85: "i",  # sint32
    0x86: "I",  # uint32
    0x0A: "B",  # uint8z
    0x8B: "H",  # uint16z
    0x8C: "I",  # uint32z
    0x0D: "B",  # byte
    0x8E: "q",  # sint64
    0x8F: "Q",  # uint64
    0x90: "Q",  # uint64z
}


@dataclass(frozen=True)
class Extra:
    """One more field of a message: its definition number, its FIT base type byte and its value."""

    number: int
    base_type: int
    #: integers, one per element (packed little-endian), or the field's bytes as they are written
    values: tuple[int, ...] | bytes
    #: written before the message's own fields instead of after them
    first: bool = False

    def packed(self) -> bytes:
        """The field's bytes in a data record."""
        if isinstance(self.values, bytes):
            raw = self.values
        else:
            code = ELEMENT_CODE.get(self.base_type)
            if code is None:
                raise ValueError(f"base type {self.base_type:#04x} packs no integer: pass the field's bytes")
            try:
                raw = struct.pack(f"<{len(self.values)}{code}", *self.values)
            except struct.error as exc:
                raise ValueError(f"extra field {self.number}: {exc}") from exc
        if not 1 <= len(raw) <= 255:
            raise ValueError(f"extra field {self.number} is {len(raw)} bytes; a field is 1 to 255")
        return raw


@dataclass(frozen=True)
class MonitoringInfo:
    """A ``monitoring_info`` message: the UTC stamp and the watch's local wall clock."""

    timestamp: Stamp
    local_timestamp: Stamp
    extras: tuple[Extra, ...] = field(default=(), kw_only=True)


@dataclass(frozen=True)
class Reading:
    """A ``monitoring_hr_data`` message: the day's own figure and Garmin's 7-day average."""

    timestamp: datetime | int
    day_bpm: int | None
    week_avg_bpm: int | None
    extras: tuple[Extra, ...] = field(default=(), kw_only=True)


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


def _payload(message: object) -> tuple[str, bytes, tuple[Extra, ...]]:
    if isinstance(message, MonitoringInfo):
        values = struct.pack(
            "<II",
            _stamp(message.timestamp, "monitoring_info timestamp"),
            _stamp(message.local_timestamp, "monitoring_info local_timestamp"),
        )
        return "monitoring_info", values, tuple(message.extras)
    if isinstance(message, Reading):
        values = struct.pack(
            "<IBB",
            _stamp(message.timestamp, "reading timestamp", required=True),
            _bpm(message.week_avg_bpm, "week_avg_bpm"),
            _bpm(message.day_bpm, "day_bpm"),
        )
        return "monitoring_hr_data", values, tuple(message.extras)
    raise TypeError(f"a message is a MonitoringInfo or a Reading, not {type(message).__name__}")


def _is_byte(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 255


def _with_extras(
    kind: str, own: list[tuple[int, int, int]], values: bytes, extras: tuple[Extra, ...]
) -> tuple[list[tuple[int, int, int]], bytes]:
    """One message's field definitions and data bytes, its extras before and after its own fields."""
    taken = {number for number, _, _ in own}
    before: list[tuple[tuple[int, int, int], bytes]] = []
    after: list[tuple[tuple[int, int, int], bytes]] = []
    for extra in extras:
        if not isinstance(extra, Extra):
            raise TypeError(f"an extra field is an Extra, not {type(extra).__name__}")
        if not _is_byte(extra.number) or extra.number == 255:
            raise ValueError(f"extra field number {extra.number!r} is not 0..254")
        if not _is_byte(extra.base_type):
            raise ValueError(f"extra field {extra.number}: base type {extra.base_type!r} is not one byte")
        if extra.number in taken:
            raise ValueError(f"{kind} already has a field {extra.number}")
        taken.add(extra.number)
        raw = extra.packed()
        (before if extra.first else after).append(((extra.number, len(raw), extra.base_type), raw))
    fields = [definition for definition, _ in before] + own + [definition for definition, _ in after]
    data = b"".join(raw for _, raw in before) + values + b"".join(raw for _, raw in after)
    return fields, data


def monitoring_file(
    serial: int | None,
    product: int,
    time_created: Stamp,
    messages: Sequence[MonitoringInfo | Reading],
    *,
    other_at: int | None = None,
    one_local_number: bool = False,
    file_id_extras: Sequence[Extra] = (),
) -> bytes:
    """A ``monitoring_b`` FIT file of one ``file_id`` message and ``messages`` in the order given."""
    if other_at is not None and not 0 <= other_at <= len(messages):
        raise ValueError(f"other_at {other_at} is outside 0..{len(messages)}")
    other = (OTHER_KIND, struct.pack("<IB", OTHER_TIMESTAMP, OTHER_HEART_RATE), ())
    payloads = [("file_id", _file_id(serial, product, time_created), tuple(file_id_extras))]
    for index, message in enumerate(messages):
        if index == other_at:
            payloads.append(other)
        payloads.append(_payload(message))
    if other_at == len(messages):
        payloads.append(other)

    body = bytearray()
    # local number -> (kind, its field definitions) as last defined
    defined: dict[int, tuple[str, list[tuple[int, int, int]]]] = {}
    for kind, own_values, extras in payloads:
        own_local, own_fields = _LAYOUT[kind]
        fields, values = _with_extras(kind, own_fields, own_values, extras)
        local = 0 if one_local_number else own_local
        if defined.get(local) != (kind, fields):
            body += struct.pack("<BBBHB", 0x40 | local, 0, 0, _GLOBAL[kind], len(fields))
            body += b"".join(struct.pack("<BBB", *definition) for definition in fields)
            defined[local] = (kind, fields)
        body += bytes([local]) + values

    header = bytearray(struct.pack("<BBHI4sH", 14, 0x20, 2132, len(body), b".FIT", 0))
    struct.pack_into("<H", header, 12, compute_crc(header, start=0, end=12))
    data = bytes(header) + bytes(body)
    return data + struct.pack("<H", compute_crc(data))
