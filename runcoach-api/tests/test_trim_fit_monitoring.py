"""``tests/support/trim_fit_monitoring.py`` and ``tests/support/monitoring_fit.py``.

The trim script is how a monitoring fixture is made from one of the athlete's
own all-day files, which stay outside the repository, so its own behaviour is
the only evidence of how such a copy is written. These tests run it on files the
builder writes, in memory or in ``tmp_path``; no committed fixture is read or
written.

- **The trim.** A built file with a fourth kind of message trims to
  ``file_id``, ``monitoring_info`` and ``monitoring_hr_data``; on a source
  with no field outside the read fields the kept messages equal the source's
  field by field and the record bytes kept are the source's own (located by
  this file's walk, not the script's); a local message number that is
  redefined is followed; the copy decodes with the shipped strict decoder
  under a 14-byte and a 12-byte header; a second trim changes nothing.
- **Blanking.** On a source whose three kinds carry more fields than the
  feature reads, every read field decodes to the source's value and every
  other field holds no value: a field the profile names, one it does not, an
  array, a signed field, in either byte order, of every base type the decoder
  knows, and after a local number is redefined. The copy is compared byte for
  byte with one blanked by this file's own walk, read-field table and marker
  table. Those two tables are typed here from the FIT profile and protocol,
  alongside the script's and not before it; what is independent is that they
  are literals and the script's numbers are looked up by name.
- **Refusals.** A file CRC that does not match, a compressed-timestamp record
  header, a definition with developer fields, a size that disagrees with the
  header, a data record with no definition and a truncated record are each a
  ``TrimError``, never a bare ``struct.error`` or ``IndexError``. So is a kept
  kind's definition with a field outside the read fields that cannot be
  blanked, or with one field number twice.
- **The command line.** It prints counts and sizes and no field value, under
  ``python -I`` as well, and refuses a destination that exists or cannot be
  created. Its check after writing is driven down each failing branch: a copy
  that still holds a fourth kind, one whose counts differ, one that holds a
  value outside the read fields (in the first message of its kind, and in
  one message of three only), one the strict decoder rejects, a copy that
  is one thing in memory and another on disk, and a check or a write that
  ends in any other exception each leave no destination on disk. A decoder
  that cannot be imported stops it before anything is written. No path prints
  the source file's name.
- **The builder.** It writes what it was asked, in the order asked, extra
  fields included; a call with no extra field writes the bytes it wrote before
  it could write one; an absent serial, ``time_created``, stamp or figure
  decodes as ``None``; a raw stamp below ``0x10000000`` decodes as an integer.
- **The cut.** ``first_reading_end`` is the offset just past the first
  resting-HR data record: the file cut there no longer decodes.

Every serial, stamp, figure and extra field value here is made up for the test.
"""

from __future__ import annotations

import importlib.util
import re
import struct
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fitdecode import profile
from fitdecode import types as fit_types
from fitdecode.utils import compute_crc
from runcoach_api.ingestion import fit_parser

SUPPORT = Path(__file__).parent / "support"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


trim = _load("trim_fit_monitoring")
built = _load("monitoring_fit")

TrimError = trim.TrimError
Info = built.MonitoringInfo
Reading = built.Reading
Extra = built.Extra

KEPT = ("file_id", "monitoring_info", "monitoring_hr_data")
GLOBAL = {m.name: g for g, m in profile.MESSAGE_TYPES.items()}

#: The read fields by field definition number, typed here from the FIT profile: the script
#: looks its numbers up by name, so this table does not come from that look-up.
READ_NUMBERS: dict[str, frozenset[int]] = {
    "file_id": frozenset({0, 1, 2, 3, 4}),
    "monitoring_info": frozenset({253, 0}),
    "monitoring_hr_data": frozenset({253, 0, 1}),
}

#: FIT base type byte -> one element's no-value marker as little-endian bytes, typed here
#: from the FIT protocol's table of invalid values.
MARKER_LE: dict[int, bytes] = {
    0x00: b"\xff",
    0x01: b"\x7f",
    0x02: b"\xff",
    0x83: b"\xff\x7f",
    0x84: b"\xff\xff",
    0x85: b"\xff\xff\xff\x7f",
    0x86: b"\xff\xff\xff\xff",
    0x07: b"\x00",
    0x88: b"\xff\xff\xff\xff",
    0x89: b"\xff\xff\xff\xff\xff\xff\xff\xff",
    0x0A: b"\x00",
    0x8B: b"\x00\x00",
    0x8C: b"\x00\x00\x00\x00",
    0x0D: b"\xff",
    0x8E: b"\xff\xff\xff\xff\xff\xff\xff\x7f",
    0x8F: b"\xff\xff\xff\xff\xff\xff\xff\xff",
    0x90: b"\x00\x00\x00\x00\x00\x00\x00\x00",
}

# Made-up values. The figures and the serial are chosen so that none can
# appear in a record count or a byte size the command line prints.
SERIAL = 2718281828
PRODUCT = 2431
CREATED = datetime(2031, 3, 4, 5, 6, 7, tzinfo=UTC)
INFO_UTC = datetime(2031, 3, 4, 9, 0, 0, tzinfo=UTC)
INFO_LOCAL = datetime(2031, 3, 4, 2, 0, 0, tzinfo=UTC)
DAYTIME = datetime(2031, 3, 4, 21, 30, 0, tzinfo=UTC)
CLOSING = datetime(2031, 3, 5, 7, 0, 0, tzinfo=UTC)
DAY_BPM, WEEK_BPM, CLOSING_BPM, CLOSING_WEEK_BPM = 213, 197, 211, 199


def _messages() -> list:
    return [
        Info(INFO_UTC, INFO_LOCAL),
        Reading(DAYTIME, DAY_BPM, WEEK_BPM),
        Reading(CLOSING, CLOSING_BPM, CLOSING_WEEK_BPM),
    ]


def _file(**options) -> bytes:
    return built.monitoring_file(SERIAL, PRODUCT, CREATED, _messages(), **options)


# Fields the feature does not read, with made-up values. Between them: a field the profile
# names (scalar), an array of two or more elements, a field number the profile does not
# name, and a signed field of more than one byte. Some sit before the kind's own fields.
FILE_ID_EXTRAS = (
    Extra(6, 0x85, (-1357924680,), first=True),  # unnamed, sint32
    Extra(5, 0x84, (43981,)),  # number, uint16
    Extra(8, 0x07, b"plover-watch\x00"),  # product_name, string
    Extra(7, 0x8C, (305419896, 2596069104)),  # unnamed, an array of uint32z
)
INFO_EXTRAS = (
    Extra(1, 0x00, (238, 239, 241)),  # activity_type, an array of enum
    Extra(3, 0x84, (40321, 50123, 61234)),  # cycles_to_distance, an array of uint16
    Extra(4, 0x84, (12321, 23432, 34543)),  # cycles_to_calories, an array of uint16
    Extra(5, 0x84, (1789,)),  # resting_metabolic_rate, uint16
    Extra(7, 0x02, (173,)),  # unnamed, uint8
)
READING_EXTRAS = (
    Extra(2, 0x83, (-12345,), first=True),  # unnamed, sint16
    Extra(9, 0x85, (-246813579, 135792468)),  # unnamed, an array of sint32
    Extra(10, 0x0D, (181, 191, 201)),  # unnamed, bytes
)
ALL_EXTRAS = FILE_ID_EXTRAS + INFO_EXTRAS + READING_EXTRAS
#: Every extra number, as it would print in decimal (a negative one without its sign).
EXTRA_NUMBERS = frozenset(
    abs(value) for extra in ALL_EXTRAS if not isinstance(extra.values, bytes) for value in extra.values
)
EXTRA_TEXT = "plover"


def _extras_file(**options) -> bytes:
    """A file whose three kinds each carry fields the feature does not read; one reading carries none."""
    return built.monitoring_file(
        SERIAL,
        PRODUCT,
        CREATED,
        [
            Info(INFO_UTC, INFO_LOCAL, extras=INFO_EXTRAS),
            Reading(DAYTIME, DAY_BPM, WEEK_BPM, extras=READING_EXTRAS),
            Reading(CLOSING, CLOSING_BPM, CLOSING_WEEK_BPM),
        ],
        file_id_extras=FILE_ID_EXTRAS,
        **options,
    )


def _wrap(body: bytes, *, header_size: int = 14) -> bytes:
    """A FIT file around ``body``: this file's own header and CRC writer."""
    header = bytearray(struct.pack("<BBHI4s", header_size, 0x20, 2132, len(body), b".FIT"))
    if header_size == 14:
        header += struct.pack("<H", compute_crc(header))
    data = bytes(header) + body
    return data + struct.pack("<H", compute_crc(data))


def _body(data: bytes) -> bytes:
    return data[data[0] : -2]


def _records(data: bytes) -> list[tuple[bool, int, int, bytes]]:
    """``(is_definition, local, global, bytes)`` per record: this file's own walk.

    It shares nothing with the script's and handles only what the builder and
    ``_hand_record`` write (no developer fields, no compressed timestamp).
    """
    end = data[0] + struct.unpack_from("<I", data, 4)[0]
    pos = data[0]
    definitions: dict[int, tuple[int, int]] = {}
    out = []
    while pos < end:
        head = data[pos]
        local = head & 0x0F
        if head & 0x40:
            global_num = struct.unpack_from(">H" if data[pos + 2] else "<H", data, pos + 3)[0]
            n_fields = data[pos + 5]
            length = 6 + 3 * n_fields
            size = sum(data[pos + 6 + 3 * i + 1] for i in range(n_fields))
            definitions[local] = (global_num, size)
            out.append((True, local, global_num, data[pos : pos + length]))
        else:
            global_num, size = definitions[local]
            length = 1 + size
            out.append((False, local, global_num, data[pos : pos + length]))
        pos += length
    assert pos == end
    return out


def _field_windows(data: bytes) -> list[tuple[int, int, int, bool, int, int]]:
    """``(global, field number, base type, big-endian, start, stop)`` per field of every data record.

    This file's own walk again: ``data[start:stop]`` is one field's bytes in one data record.
    """
    end = data[0] + struct.unpack_from("<I", data, 4)[0]
    pos = data[0]
    definitions: dict[int, tuple[int, bool, list[tuple[int, int, int]]]] = {}
    out = []
    while pos < end:
        head = data[pos]
        local = head & 0x0F
        if head & 0x40:
            big_endian = bool(data[pos + 2])
            global_num = struct.unpack_from(">H" if big_endian else "<H", data, pos + 3)[0]
            n_fields = data[pos + 5]
            fields = [tuple(data[pos + 6 + 3 * i : pos + 9 + 3 * i]) for i in range(n_fields)]
            definitions[local] = (global_num, big_endian, fields)
            pos += 6 + 3 * n_fields
        else:
            global_num, big_endian, fields = definitions[local]
            pos += 1
            for number, size, base_type in fields:
                out.append((global_num, number, base_type, big_endian, pos, pos + size))
                pos += size
    assert pos == end
    return out


def _hand_record(
    local: int, kind: str, fields: list[tuple[int, int, bytes]], *, big_endian: bool = False
) -> tuple[bytes, bytes]:
    """A definition and one data record of ``kind``, written here: ``fields`` is ``(number, base type, bytes)``."""
    order = ">" if big_endian else "<"
    definition = struct.pack(order + "BBBHB", 0x40 | local, 0, 1 if big_endian else 0, GLOBAL[kind], len(fields))
    definition += b"".join(bytes([number, len(raw), base_type]) for number, base_type, raw in fields)
    return definition, bytes([local]) + b"".join(raw for _, _, raw in fields)


def _kept_by_hand(source: bytes) -> bytes:
    """The three kinds' records of ``source``, unblanked, found by this file's walk (a 14-byte header)."""
    kept_globals = {GLOBAL[name] for name in KEPT}
    return _wrap(b"".join(raw for _, _, g, raw in _records(source) if g in kept_globals))


def _blanked_by_hand(unblanked: bytes) -> bytes:
    """``unblanked`` with every field outside ``READ_NUMBERS`` overwritten from ``MARKER_LE``."""
    kind = {GLOBAL[name]: name for name in KEPT}
    out = bytearray(unblanked)
    for global_num, number, base_type, big_endian, start, stop in _field_windows(unblanked):
        if number in READ_NUMBERS[kind[global_num]]:
            continue
        marker = MARKER_LE[base_type][::-1] if big_endian else MARKER_LE[base_type]
        elements, rest = divmod(stop - start, len(marker))
        assert rest == 0
        out[start:stop] = marker * elements
    return _wrap(_body(bytes(out)))


def _by_number(data: bytes) -> list[tuple[str, dict[int, object]]]:
    """Every message the strict decoder reads, as ``(name, {field definition number: decoded field})``."""
    out = []
    for frame in fit_parser.decode(data):
        fields = {field.def_num: field for field in frame.fields}
        assert len(fields) == len(frame.fields)
        out.append((frame.name, fields))
    return out


def _values_outside_the_read_fields(data: bytes) -> list[tuple[str, int]]:
    """``(kind, field number)`` of every decoded field outside ``READ_NUMBERS`` that holds a value."""
    return [
        (name, number)
        for name, fields in _by_number(data)
        for number, field in fields.items()
        if number not in READ_NUMBERS[name] and trim.holds_a_value(field)
    ]


def _fields(data: bytes) -> list[tuple[str, list[tuple]]]:
    """Every message the strict decoder reads, as ``(name, [(field name, number, raw, value)])``."""
    return [
        (frame.name, [(f.name, f.def_num, f.raw_value, f.value) for f in frame.fields])
        for frame in fit_parser.decode(data)
    ]


def _names(data: bytes) -> list[str]:
    return [frame.name for frame in fit_parser.decode(data)]


def _absent(text: str, number: int) -> bool:
    return re.search(rf"(?<!\d){number}(?!\d)", text) is None


def _window(data: bytes, kind: str, number: int, *, nth: int = 0) -> tuple[int, int]:
    """Where field ``number`` sits in the ``nth`` data record of ``kind`` that carries it."""
    windows = [(start, stop) for g, n, _, _, start, stop in _field_windows(data) if (g, n) == (GLOBAL[kind], number)]
    return windows[nth]


def _with_file_crc(data: bytes | bytearray) -> bytes:
    """``data`` with its last two bytes rewritten as the CRC of what comes before them."""
    return bytes(data[:-2]) + struct.pack("<H", compute_crc(bytes(data[:-2])))


def _as_decoded(extra) -> object:
    """An extra field's value as the strict decoder presents its raw value."""
    if isinstance(extra.values, bytes):
        return extra.values.rstrip(b"\x00").decode("ascii")
    return extra.values[0] if len(extra.values) == 1 else tuple(extra.values)


EXTRAS_OF = {"file_id": FILE_ID_EXTRAS, "monitoring_info": INFO_EXTRAS, "monitoring_hr_data": READING_EXTRAS}


# ---------------------------------------------------------------- the trim


def test_a_built_file_trims_to_the_three_kinds():
    source = _file(other_at=1)
    assert _names(source) == ["file_id", "monitoring_info", "monitoring", "monitoring_hr_data", "monitoring_hr_data"]

    trimmed = trim.trim_monitoring(source)

    assert _names(trimmed) == ["file_id", "monitoring_info", "monitoring_hr_data", "monitoring_hr_data"]
    assert len(trimmed) < len(source)
    # The header's size and both CRCs are rewritten for the shorter data.
    assert trimmed[0] == source[0] == 14
    assert struct.unpack_from("<I", trimmed, 4)[0] == len(trimmed) - 14 - 2
    assert struct.unpack_from("<H", trimmed, 12)[0] == compute_crc(trimmed, start=0, end=12)
    assert struct.unpack_from("<H", trimmed, len(trimmed) - 2)[0] == compute_crc(trimmed, start=0, end=len(trimmed) - 2)
    # Nothing but the size moves in the first 12 header bytes.
    assert trimmed[:4] == source[:4] and trimmed[8:12] == source[8:12]
    # This source holds no field outside the read fields, so the records kept are the
    # source's own bytes, in the source's order.
    kept_globals = {GLOBAL[name] for name in KEPT}
    assert _body(trimmed) == b"".join(raw for _, _, g, raw in _records(source) if g in kept_globals)
    dropped = [g for _, _, g, _ in _records(source) if g not in kept_globals]
    assert dropped == [GLOBAL["monitoring"]] * 2, "the fourth kind's definition and its data record"


def test_the_kept_messages_equal_the_sources_field_by_field():
    """On a source whose kept messages hold read fields and no other: nothing in them is blanked.

    A source with more fields is ``test_a_field_the_feature_does_not_read_is_blanked``.
    """
    source = _file(other_at=2)
    kept_in_source = [message for message in _fields(source) if message[0] in KEPT]
    assert len(kept_in_source) == 4 and len(_fields(source)) == 5
    for name, fields in kept_in_source:
        assert {number for _, number, _, _ in fields} == READ_NUMBERS[name]

    assert _fields(trim.trim_monitoring(source)) == kept_in_source


def test_the_read_fields_are_the_ones_typed_here():
    """The script's look-up by name gives the numbers, and its marker table the bytes, typed in this file."""
    assert trim.READ_FIELDS == {
        "file_id": ("type", "manufacturer", "product", "serial_number", "time_created"),
        "monitoring_info": ("timestamp", "local_timestamp"),
        "monitoring_hr_data": ("timestamp", "resting_heart_rate", "current_day_resting_heart_rate"),
    }
    assert trim.KEPT_NAMES == tuple(trim.READ_FIELDS) == KEPT
    assert trim.read_field_numbers() == READ_NUMBERS
    # A marker for every base type the decoder knows, and for no other.
    assert set(trim.NO_VALUE) == set(MARKER_LE) == set(fit_types.BASE_TYPES)
    for base_type, (element_size, marker) in trim.NO_VALUE.items():
        assert element_size == fit_types.BASE_TYPES[base_type].size == len(MARKER_LE[base_type])
        assert marker.to_bytes(element_size, "little") == MARKER_LE[base_type]


def test_a_name_the_profile_does_not_have_is_refused(tmp_path, capsys, monkeypatch):
    source = _file(other_at=1)
    monkeypatch.setitem(trim.READ_FIELDS, "monitoring_info", ("timestamp", "no_such_field"))
    with pytest.raises(TrimError, match="does not name monitoring_info field no_such_field"):
        trim.read_field_numbers()
    with pytest.raises(TrimError, match="no_such_field"):
        trim.trim_monitoring(source)
    # The command line refuses before it writes anything.
    src, dst = tmp_path / "source.fit", tmp_path / "copy.fit"
    src.write_bytes(source)
    assert trim.main(["trim_fit_monitoring.py", str(src), str(dst)]) == 2
    assert not dst.exists() and "no_such_field" in capsys.readouterr().err

    monkeypatch.setattr(trim, "READ_FIELDS", {"no_such_kind": ("timestamp",)})
    with pytest.raises(TrimError, match="does not name no_such_kind"):
        trim.read_field_numbers()


# ---------------------------------------------------------------- blanking


def test_a_field_the_feature_does_not_read_is_blanked():
    source = _extras_file(other_at=1)
    in_source = [message for message in _by_number(source) if message[0] in KEPT]
    assert [name for name, _ in in_source] == ["file_id", "monitoring_info", "monitoring_hr_data", "monitoring_hr_data"]
    # The source: each of the three kinds carries extra fields, and each decodes to the value it was built with.
    carriers = dict(reversed(in_source))  # the first message of each kind
    shapes = set()
    for kind, extras in EXTRAS_OF.items():
        assert extras
        for extra in extras:
            assert extra.number not in READ_NUMBERS[kind]
            field = carriers[kind][extra.number]
            assert field.raw_value == _as_decoded(extra)
            assert trim.holds_a_value(field)
            named = not field.name.startswith("unknown_")
            elements = len(extra.packed()) // len(MARKER_LE[extra.base_type])
            shapes.add("named scalar" if named and elements == 1 else None)
            shapes.add("array" if elements >= 2 and extra.base_type != 0x07 else None)
            shapes.add(None if named else "unnamed")
            shapes.add("signed multi-byte" if extra.base_type in (0x83, 0x85) else None)
    assert shapes == {"named scalar", "array", "unnamed", "signed multi-byte", None}
    assert len(_values_outside_the_read_fields(_kept_by_hand(source))) == len(ALL_EXTRAS)

    trimmed = trim.trim_monitoring(source)

    after = _by_number(trimmed)
    assert [name for name, _ in after] == [name for name, _ in in_source]
    for (name, before_fields), (_, after_fields) in zip(in_source, after, strict=True):
        assert list(after_fields) == list(before_fields), "no field is added, removed or moved"
        for number, field in after_fields.items():
            before = before_fields[number]
            if number in READ_NUMBERS[name]:
                # Every read field decodes to the source's value.
                assert (field.name, field.raw_value, field.value) == (before.name, before.raw_value, before.value)
                assert trim.holds_a_value(field)
            else:
                assert not trim.holds_a_value(field), f"{name} field {number} still holds a value"
    assert _values_outside_the_read_fields(trimmed) == []
    # The read fields' values are the ones the file was built with, not only the source's decoding of them.
    file_id, info, reading, closing = fit_parser.decode(trimmed)
    assert file_id.get_value("type") == "monitoring_b" and file_id.get_value("manufacturer") == "garmin"
    assert (file_id.get_raw_value("product"), file_id.get_value("serial_number")) == (PRODUCT, SERIAL)
    assert file_id.get_value("time_created") == CREATED
    assert (info.get_value("timestamp"), info.get_value("local_timestamp")) == (INFO_UTC, INFO_LOCAL)
    assert reading.get_value("timestamp") == DAYTIME and closing.get_value("timestamp") == CLOSING
    assert (reading.get_value("current_day_resting_heart_rate"), reading.get_value("resting_heart_rate")) == (
        DAY_BPM,
        WEEK_BPM,
    )
    assert (closing.get_value("current_day_resting_heart_rate"), closing.get_value("resting_heart_rate")) == (
        CLOSING_BPM,
        CLOSING_WEEK_BPM,
    )

    # The file is as long as the same trim without blanking; no definition changes and no byte moves.
    unblanked = _kept_by_hand(source)
    assert len(trimmed) == len(unblanked) and trimmed != unblanked
    assert trimmed[:14] == unblanked[:14]
    for (is_definition, local, global_num, raw), theirs in zip(_records(trimmed), _records(unblanked), strict=True):
        assert (is_definition, local, global_num, len(raw)) == (theirs[0], theirs[1], theirs[2], len(theirs[3]))
        assert not is_definition or raw == theirs[3]
    blankable = {
        offset
        for global_num, number, _, _, start, stop in _field_windows(unblanked)
        if number not in READ_NUMBERS[{GLOBAL[name]: name for name in KEPT}[global_num]]
        for offset in range(start, stop)
    }
    changed = {offset for offset in range(len(trimmed) - 2) if trimmed[offset] != unblanked[offset]}
    assert changed and changed <= blankable
    # Byte for byte, the copy is the one this file's own walk and tables blank.
    assert trimmed == _blanked_by_hand(unblanked)

    # The marker bytes themselves, little-endian: sint16 0x7FFF, sint32 0x7FFFFFFF, once per element.
    def written(data: bytes, kind: str, number: int) -> bytes:
        start, stop = _window(data, kind, number)
        return data[start:stop]

    assert written(unblanked, "monitoring_hr_data", 2) == struct.pack("<h", -12345)
    assert written(trimmed, "monitoring_hr_data", 2) == b"\xff\x7f"
    assert written(trimmed, "monitoring_hr_data", 9) == b"\xff\xff\xff\x7f" * 2
    assert written(trimmed, "file_id", 6) == b"\xff\xff\xff\x7f"
    assert written(trimmed, "monitoring_info", 3) == b"\xff\xff" * 3
    assert written(trimmed, "monitoring_info", 1) == b"\xff" * 3
    assert written(trimmed, "file_id", 7) == b"\x00" * 8
    assert written(trimmed, "file_id", 8) == b"\x00" * 13

    # And big-endian: the same markers with their bytes the other way round.
    stamp = struct.pack(">I", built.fit_seconds(CLOSING))
    definition, record = _hand_record(
        5,
        "monitoring_hr_data",
        [
            (253, 0x86, stamp),
            (2, 0x83, struct.pack(">h", -2345)),
            (1, 0x02, bytes([CLOSING_BPM])),
            (9, 0x85, struct.pack(">ii", -19283746, 91827364)),
            (0, 0x02, bytes([CLOSING_WEEK_BPM])),
        ],
        big_endian=True,
    )
    big_endian_source = _wrap(_body(source) + definition + record)
    last = fit_parser.decode(big_endian_source)[-1]
    assert [field.raw_value for field in last.fields if field.def_num in (2, 9)] == [-2345, (-19283746, 91827364)]

    big_endian_trimmed = trim.trim_monitoring(big_endian_source)

    blanked_record = bytes([5]) + stamp + b"\x7f\xff" + bytes([CLOSING_BPM]) + b"\x7f\xff\xff\xff" * 2
    blanked_record += bytes([CLOSING_WEEK_BPM])
    assert _body(big_endian_trimmed) == _body(trimmed) + definition + blanked_record
    assert big_endian_trimmed == _blanked_by_hand(_kept_by_hand(big_endian_source))
    last = fit_parser.decode(big_endian_trimmed)[-1]
    assert last.get_value("timestamp") == CLOSING
    assert (last.get_value("current_day_resting_heart_rate"), last.get_value("resting_heart_rate")) == (
        CLOSING_BPM,
        CLOSING_WEEK_BPM,
    )
    assert _values_outside_the_read_fields(big_endian_trimmed) == []


@pytest.mark.parametrize("big_endian", [False, True], ids=["little-endian", "big-endian"])
@pytest.mark.parametrize("base_type", sorted(fit_types.BASE_TYPES), ids=lambda base_type: f"{base_type:#04x}")
@pytest.mark.parametrize("kind", ["monitoring_info", "monitoring_hr_data", "file_id"])
def test_a_field_of_every_base_type_is_blanked_in_either_byte_order(kind, base_type, big_endian):
    """Field 40, which the profile names for none of the three kinds, between two read fields of its kind."""
    order = ">" if big_endian else "<"
    element = len(MARKER_LE[base_type])
    raw = (
        b"plover\x00" if base_type == 0x07 else bytes(range(0x11, 0x11 + element)) + bytes(range(0x21, 0x21 + element))
    )
    before, after = {
        "monitoring_info": (
            (253, 0x86, struct.pack(order + "I", 1100000000)),
            (0, 0x86, struct.pack(order + "I", 1100003600)),
        ),
        "monitoring_hr_data": ((253, 0x86, struct.pack(order + "I", 1100000000)), (1, 0x02, bytes([DAY_BPM]))),
        "file_id": ((0, 0x00, bytes([32])), (3, 0x8C, struct.pack(order + "I", SERIAL))),
    }[kind]
    definition, record = _hand_record(5, kind, [before, (40, base_type, raw), after], big_endian=big_endian)
    source = _wrap(_body(_file()) + definition + record)
    in_source = _by_number(source)[-1][1]
    assert trim.holds_a_value(in_source[40])

    trimmed = trim.trim_monitoring(source)

    marker = MARKER_LE[base_type][::-1] if big_endian else MARKER_LE[base_type]
    assert trimmed[-2 - len(record) : -2] == bytes([5]) + before[2] + marker * (len(raw) // element) + after[2]
    assert (
        len(trimmed) == len(source)
        and trimmed[: -2 - len(raw) - len(after[2])] == source[: -2 - len(raw) - len(after[2])]
    )
    name, fields = _by_number(trimmed)[-1]
    assert name == kind and list(fields) == [before[0], 40, after[0]]
    assert not trim.holds_a_value(fields[40])
    for number in (before[0], after[0]):
        assert (fields[number].raw_value, fields[number].value) == (
            in_source[number].raw_value,
            in_source[number].value,
        )
        assert trim.holds_a_value(fields[number])
    assert trimmed == _blanked_by_hand(source)


def test_a_field_is_blanked_by_the_definition_its_local_number_has_at_that_point():
    # Under one local number: the kinds' definitions follow one another, and the reading's
    # is written twice, once with its extra fields and once without.
    for other_at in (1, 2, 3):
        source = _extras_file(other_at=other_at, one_local_number=True)
        assert {local for _, local, _, _ in _records(source)} == {0}
        reading_definitions = [
            raw for is_def, _, g, raw in _records(source) if is_def and g == GLOBAL["monitoring_hr_data"]
        ]
        assert len(reading_definitions) == len(set(reading_definitions)) == 2

        trimmed = trim.trim_monitoring(source)

        assert trimmed == _blanked_by_hand(_kept_by_hand(source))
        assert _values_outside_the_read_fields(trimmed) == []
        closing = fit_parser.decode(trimmed)[-1]
        assert (closing.get_value("current_day_resting_heart_rate"), closing.get_value("resting_heart_rate")) == (
            CLOSING_BPM,
            CLOSING_WEEK_BPM,
        )

    # One kind, one local number, two layouts of the same fields and the same record size:
    # only the definition in force says which bytes of a record are the extra field's.
    stamp = struct.pack("<I", built.fit_seconds(DAYTIME))
    extra = struct.pack("<h", -12345)
    first_definition, first_record = _hand_record(
        5,
        "monitoring_hr_data",
        [(253, 0x86, stamp), (2, 0x83, extra), (1, 0x02, bytes([DAY_BPM])), (0, 0x02, bytes([WEEK_BPM]))],
    )
    second_definition, second_record = _hand_record(
        5,
        "monitoring_hr_data",
        [(253, 0x86, stamp), (0, 0x02, bytes([CLOSING_WEEK_BPM])), (1, 0x02, bytes([CLOSING_BPM])), (2, 0x83, extra)],
    )
    assert len(first_record) == len(second_record) and first_definition != second_definition
    source = _wrap(_body(_file()) + first_definition + first_record + second_definition + second_record + second_record)

    trimmed = trim.trim_monitoring(source)

    blank = b"\xff\x7f"
    assert _body(trimmed) == (
        _body(_file())
        + first_definition
        + bytes([5]) + stamp + blank + bytes([DAY_BPM, WEEK_BPM])
        + second_definition
        + (bytes([5]) + stamp + bytes([CLOSING_WEEK_BPM, CLOSING_BPM]) + blank) * 2
    )  # fmt: skip
    assert trimmed == _blanked_by_hand(source)
    first, second, third = fit_parser.decode(trimmed)[-3:]
    assert (first.get_value("current_day_resting_heart_rate"), first.get_value("resting_heart_rate")) == (
        DAY_BPM,
        WEEK_BPM,
    )
    for later in (second, third):
        assert (later.get_value("current_day_resting_heart_rate"), later.get_value("resting_heart_rate")) == (
            CLOSING_BPM,
            CLOSING_WEEK_BPM,
        )
    assert _values_outside_the_read_fields(trimmed) == []


@pytest.mark.parametrize(
    ("raw_value", "value", "holds"),
    [
        (None, None, False),
        ((None, None), (None, None), False),
        ((None, None), None, False),
        ([None], [None], False),
        ((), (), False),
        (0, 0, True),
        (0.0, 0.0, True),
        ("", "", True),
        (False, False, True),
        ((None, 0), (None, 0), True),
        ((None, 7, None), (None, 7, None), True),
        (None, 7, True),
        (7, None, True),
        ((None, None), (None, 7), True),
        (b"\xff", b"\xff", True),
    ],
)
def test_what_holding_a_value_means(raw_value, value, holds):
    """``None``, or an array of nothing but ``None``, is no value; anything else is one, a zero included."""
    assert trim.holds_a_value(SimpleNamespace(raw_value=raw_value, value=value)) is holds


def test_the_decoder_presents_a_marker_as_none():
    """What the definition above rests on: how the shipped decoder presents a blanked field and array."""
    definition, record = _hand_record(
        5,
        "monitoring_info",
        [
            (253, 0x86, struct.pack("<I", 1100000000)),
            (5, 0x84, b"\xff\xff"),
            (3, 0x84, b"\xff\xff" * 3),
            (4, 0x84, b"\xff\xff\x07\x00"),
        ],
    )
    info = fit_parser.decode(_wrap(_body(_file()) + definition + record))[-1]
    by_number = {field.def_num: field for field in info.fields}

    assert (by_number[5].raw_value, by_number[5].value) == (None, None)
    assert by_number[3].raw_value == (None, None, None)
    assert not trim.holds_a_value(by_number[5]) and not trim.holds_a_value(by_number[3])
    # One element that is not the marker is a value.
    assert by_number[4].raw_value == (None, 7)
    assert trim.holds_a_value(by_number[4])
    assert trim.values_outside_read_fields([info], READ_NUMBERS) == 1
    # A kind the table does not know has no read field: every value in it counts.
    assert trim.values_outside_read_fields([info], {}) == 2


def test_a_redefined_local_number_is_followed():
    source = _file(other_at=1, one_local_number=True)
    definitions = [(local, g) for is_def, local, g, _ in _records(source) if is_def]
    # Local number 0 is a kept kind, a kept kind, the dropped kind, then a kept kind again.
    assert definitions == [
        (0, GLOBAL["file_id"]),
        (0, GLOBAL["monitoring_info"]),
        (0, GLOBAL["monitoring"]),
        (0, GLOBAL["monitoring_hr_data"]),
    ]
    data_records = [(local, g) for is_def, local, g, _ in _records(source) if not is_def]
    assert [local for local, _ in data_records] == [0] * 5
    assert [g for _, g in data_records].count(GLOBAL["monitoring"]) == 1

    trimmed = trim.trim_monitoring(source)

    assert _fields(trimmed) == [message for message in _fields(source) if message[0] in KEPT]
    assert [(is_def, g) for is_def, _, g, _ in _records(trimmed)] == [
        (True, GLOBAL["file_id"]),
        (False, GLOBAL["file_id"]),
        (True, GLOBAL["monitoring_info"]),
        (False, GLOBAL["monitoring_info"]),
        (True, GLOBAL["monitoring_hr_data"]),
        (False, GLOBAL["monitoring_hr_data"]),
        (False, GLOBAL["monitoring_hr_data"]),
    ]


def test_a_dropped_kind_between_two_records_of_one_kept_definition_is_followed():
    """Local 0 is a reading, then the dropped kind, then a reading again: both readings stay."""
    source = built.monitoring_file(
        SERIAL,
        PRODUCT,
        CREATED,
        [Info(INFO_UTC, INFO_LOCAL), Reading(DAYTIME, DAY_BPM, WEEK_BPM), Reading(CLOSING, CLOSING_BPM, None)],
        other_at=2,
        one_local_number=True,
    )
    assert [g for is_def, _, g, _ in _records(source) if is_def] == [
        GLOBAL["file_id"],
        GLOBAL["monitoring_info"],
        GLOBAL["monitoring_hr_data"],
        GLOBAL["monitoring"],
        GLOBAL["monitoring_hr_data"],
    ]

    trimmed = trim.trim_monitoring(source)

    assert _fields(trimmed) == [message for message in _fields(source) if message[0] in KEPT]
    assert _names(trimmed).count("monitoring_hr_data") == 2


@pytest.mark.parametrize("header_size", [14, 12])
def test_the_trimmed_file_decodes_strictly(header_size):
    source = _wrap(_body(_file(other_at=0)), header_size=header_size)
    assert "monitoring" in _names(source)

    trimmed = trim.trim_monitoring(source)

    assert trimmed[0] == header_size
    assert set(_names(trimmed)) == set(KEPT)
    assert struct.unpack_from("<I", trimmed, 4)[0] == len(trimmed) - header_size - 2


def test_a_header_crc_of_zero_stays_zero():
    """A 14-byte header may carry no CRC of its own (zero): the copy keeps it that way."""
    source = bytearray(_file(other_at=1))
    source[12:14] = b"\x00\x00"
    struct.pack_into("<H", source, len(source) - 2, compute_crc(source, start=0, end=len(source) - 2))

    trimmed = trim.trim_monitoring(bytes(source))

    assert trimmed[12:14] == b"\x00\x00"
    assert set(_names(trimmed)) == set(KEPT)


def test_a_big_endian_definition_is_read():
    """A dropped kind defined big-endian is still recognised by its global number."""
    big_endian_other = (
        struct.pack(">BBBHB", 0x43, 0, 1, GLOBAL["monitoring"], 1) + bytes([27, 1, 0x02]) + bytes([0x03, 140])
    )
    big_endian_reading = (
        struct.pack(">BBBHB", 0x44, 0, 1, GLOBAL["monitoring_hr_data"], 1) + bytes([1, 1, 0x02]) + bytes([0x04, 201])
    )
    plain = _file()
    source = _wrap(_body(plain) + big_endian_other + big_endian_reading)

    trimmed = trim.trim_monitoring(source)

    assert _body(trimmed) == _body(plain) + big_endian_reading
    assert _names(trimmed).count("monitoring_hr_data") == 3


def test_trimming_a_trimmed_file_changes_nothing():
    once = trim.trim_monitoring(_file(other_at=1))
    assert trim.trim_monitoring(once) == once
    # A file that holds only the three kinds, and in them only read fields, comes back byte for byte.
    plain = _file()
    assert trim.trim_monitoring(plain) == plain
    assert once == plain

    # A file with more fields: the first trim blanks them, the second finds nothing to blank or drop.
    for options in ({"other_at": 1}, {"other_at": 2, "one_local_number": True}):
        source = _extras_file(**options)
        first = trim._trim(source)
        assert (first.blanked_fields, first.blanked_records) == (len(ALL_EXTRAS), 3)
        assert first.data != _kept_by_hand(source)
        second = trim._trim(first.data)
        assert second.data == first.data
        assert (second.blanked_fields, second.blanked_records) == (0, 0)
        assert (second.dropped_data_records, second.dropped_kinds, second.dropped_definitions) == (0, 0, 0)
        assert second.kept == first.kept == Counter(file_id=1, monitoring_info=1, monitoring_hr_data=2)


# ---------------------------------------------------------------- refusals


def test_a_crc_mismatch_is_refused():
    source = bytearray(_file(other_at=1))
    source[-1] ^= 0x01
    with pytest.raises(TrimError, match="CRC"):
        trim.trim_monitoring(bytes(source))
    # A flipped data byte under the old CRC is refused too.
    source = bytearray(_file(other_at=1))
    source[20] ^= 0x01
    with pytest.raises(TrimError, match="CRC"):
        trim.trim_monitoring(bytes(source))


def test_a_header_crc_mismatch_is_refused():
    source = bytearray(_file(other_at=1))
    source[12] ^= 0x01
    struct.pack_into("<H", source, len(source) - 2, compute_crc(source, start=0, end=len(source) - 2))
    with pytest.raises(TrimError, match="header CRC"):
        trim.trim_monitoring(bytes(source))


def test_a_compressed_timestamp_header_is_refused():
    # Local number 2 (the reading's) with a 5-bit time offset: a valid record, CRC and all.
    source = _wrap(_body(_file()) + bytes([0x80 | (2 << 5) | 3]) + struct.pack("<IBB", 1, 60, 61))
    with pytest.raises(TrimError, match="compressed-timestamp"):
        trim.trim_monitoring(source)
    with pytest.raises(TrimError, match="compressed-timestamp"):
        trim.first_reading_end(source)


def test_a_developer_field_is_refused():
    definition = struct.pack("<BBBHB", 0x40 | 0x20 | 5, 0, 0, GLOBAL["monitoring_hr_data"], 1)
    definition += bytes([1, 1, 0x02]) + bytes([1]) + bytes([0, 1, 0])
    source = _wrap(_body(_file()) + definition + bytes([5, 60, 9]))
    with pytest.raises(TrimError, match="developer"):
        trim.trim_monitoring(source)


def test_a_size_that_disagrees_with_the_header_is_refused():
    whole = _file(other_at=1)
    with pytest.raises(TrimError, match="size"):
        trim.trim_monitoring(whole + b"\x00")
    with pytest.raises(TrimError, match="size"):
        trim.trim_monitoring(whole[:-1])
    # The header says one byte more than the file holds, with a header CRC that agrees.
    longer = bytearray(whole)
    struct.pack_into("<I", longer, 4, len(whole) - 14 - 2 + 1)
    struct.pack_into("<H", longer, 12, compute_crc(longer, start=0, end=12))
    with pytest.raises(TrimError, match="size"):
        trim.trim_monitoring(bytes(longer))
    # The file cut after its first reading is such a file.
    with pytest.raises(TrimError, match="size"):
        trim.trim_monitoring(whole[: trim.first_reading_end(whole)])


def test_a_data_record_with_no_definition_is_refused():
    source = _wrap(_body(_file()) + bytes([0x09, 1, 2, 3]))
    with pytest.raises(TrimError, match="no definition"):
        trim.trim_monitoring(source)


@pytest.mark.parametrize(
    "tail",
    [
        pytest.param(bytes([0x45]), id="definition-header-alone"),
        pytest.param(bytes([0x45, 0, 0, 211, 0, 4, 253, 4, 0x86]), id="field-definitions-cut"),
        pytest.param(bytes([0x02, 1, 2]), id="data-record-cut"),
    ],
)
def test_a_truncated_record_is_refused(tail):
    """The data ends inside a record, under a size and a CRC that agree with the file."""
    source = _wrap(_body(_file()) + tail)
    with pytest.raises(TrimError, match="runs past"):
        trim.trim_monitoring(source)


# A kept kind's definition that the trim cannot blank safely. Each is a definition and one
# data record written by hand after a plain built file, under a size and a CRC that agree.
_UNBLANKABLE = {
    "a-size-that-is-no-whole-number-of-elements": (
        [(40, 0x84, b"\x11\x12\x13")],
        "field 40 a size of 3, not a whole number of 2-byte",
    ),
    "a-wide-size-that-is-no-whole-number-of-elements": (
        [(40, 0x8E, b"\x11" * 12)],
        "field 40 a size of 12, not a whole number of 8-byte",
    ),
    "a-base-type-with-no-marker": ([(40, 0x03, b"\x11")], "field 40 base type 0x03, which has no no-value marker"),
    "a-base-type-without-its-endian-bit": (
        [(40, 0x04, b"\x11\x12")],
        "field 40 base type 0x04, which has no no-value marker",
    ),
    "a-field-number-twice": ([(40, 0x02, b"\x11"), (40, 0x02, b"\x12")], "names field 40 twice"),
    "a-read-field-number-twice": ([(253, 0x86, b"\x11\x12\x13\x14")], "names field 253 twice"),
}


def _unblankable(kind: str, shape: str, *, data_record: bool = True, big_endian: bool = False) -> bytes:
    order = ">" if big_endian else "<"
    fields = [(253, 0x86, struct.pack(order + "I", 1100000000)), *_UNBLANKABLE[shape][0]]
    definition, record = _hand_record(5, kind, fields, big_endian=big_endian)
    return _wrap(_body(_file()) + definition + (record if data_record else b""))


@pytest.mark.parametrize("big_endian", [False, True], ids=["little-endian", "big-endian"])
@pytest.mark.parametrize("data_record", [True, False], ids=["with-a-data-record", "the-definition-alone"])
@pytest.mark.parametrize("shape", list(_UNBLANKABLE))
@pytest.mark.parametrize("kind", ["monitoring_info", "monitoring_hr_data"])
def test_a_field_that_cannot_be_blanked_is_refused(kind, shape, data_record, big_endian):
    source = _unblankable(kind, shape, data_record=data_record, big_endian=big_endian)

    with pytest.raises(TrimError, match=re.escape(_UNBLANKABLE[shape][1])) as refusal:
        trim.trim_monitoring(source)

    assert f"the {kind} definition at offset {len(_file()) - 2}" in str(refusal.value)
    # The cut is made under the walk's checks alone: it does not blank, so it does not refuse these.
    assert trim.first_reading_end(source) == trim.first_reading_end(_file())


@pytest.mark.parametrize("shape", list(_UNBLANKABLE))
def test_a_field_that_cannot_be_blanked_is_refused_in_file_id_too(shape):
    fields = [(0, 0x00, bytes([32])), *_UNBLANKABLE[shape][0]]
    if shape == "a-read-field-number-twice":
        fields = [(253, 0x86, b"\x11\x12\x13\x14"), (253, 0x86, b"\x11\x12\x13\x14")]
    definition, record = _hand_record(5, "file_id", fields)
    with pytest.raises(TrimError, match=re.escape(_UNBLANKABLE[shape][1])):
        trim.trim_monitoring(_wrap(_body(_file()) + definition + record))


@pytest.mark.parametrize("shape", list(_UNBLANKABLE))
def test_a_dropped_kind_is_never_asked_whether_it_can_be_blanked(shape):
    """The same shapes in the fourth kind, which the copy does not keep: the trim is the plain file."""
    source = _unblankable("monitoring", shape)
    assert [g for _, _, g, _ in _records(source)][-2:] == [GLOBAL["monitoring"]] * 2

    assert trim.trim_monitoring(source) == _file()


def test_a_read_field_is_kept_whatever_its_definition_says(tmp_path, capsys):
    """The size and base-type refusals are for a field that would be blanked.

    A read field is the strict decoder's to judge.
    """
    plain = _file()
    # A reading whose week figure is declared with a base type byte the protocol does not define.
    definition, record = _hand_record(
        5, "monitoring_hr_data", [(253, 0x86, struct.pack("<I", 1100000000)), (0, 0x03, bytes([WEEK_BPM]))]
    )
    source = _wrap(_body(plain) + definition + record)
    assert trim.trim_monitoring(source) == source
    # The decoder reads a base type it does not know as bytes: the figure is there, as written.
    assert fit_parser.decode(source)[-1].get_raw_value("resting_heart_rate") == (WEEK_BPM,)

    # A reading whose stamp is three bytes of a four-byte type: the trim keeps the bytes, the
    # strict decoder refuses the copy, and the command line removes it.
    definition, record = _hand_record(
        5, "monitoring_hr_data", [(253, 0x86, b"\x11\x12\x13"), (0, 0x02, bytes([WEEK_BPM]))]
    )
    odd = _wrap(_body(plain) + definition + record)
    assert trim.trim_monitoring(odd) == odd
    # A field outside the read fields with no bytes at all has nothing to blank.
    definition, record = _hand_record(
        5, "monitoring_hr_data", [(253, 0x86, struct.pack("<I", 1100000000)), (40, 0x84, b"")]
    )
    empty = _wrap(_body(plain) + definition + record)
    assert trim.trim_monitoring(empty) == empty
    for number, refused_source in enumerate((odd, empty)):
        with pytest.raises(fit_parser.FitParseFailure):
            fit_parser.decode(refused_source)
        src, dst = tmp_path / f"source-{number}.fit", tmp_path / f"copy-{number}.fit"
        src.write_bytes(refused_source)
        assert trim.main(["trim_fit_monitoring.py", str(src), str(dst)]) == 2
        assert not dst.exists()
        _refused(capsys, "does not decode strictly", "(FitParseFailure)", "it was removed")


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"\x0e\x20", id="two-bytes"),
        pytest.param(b"\x0d" + b"\x00" * 30, id="header-size-13"),
        pytest.param(b"\x0e\x20\x54\x08\x00\x00\x00\x00.FOT\x00\x00\x00\x00", id="no-signature"),
    ],
)
def test_what_is_not_a_fit_file_is_refused(data):
    with pytest.raises(TrimError):
        trim.trim_monitoring(data)
    with pytest.raises(TrimError):
        trim.first_reading_end(data)


# ---------------------------------------------------------------- the command line


def _values_absent(text: str, *, counts_and_sizes: frozenset[int] = frozenset()) -> None:
    # Every number printed is a record count or a byte size, so a value in any decimal
    # form (a field, a byte of one) fails; and nothing printed looks like a hex dump.
    printed_numbers = {int(run) for run in re.findall(r"\d+", text)}
    assert printed_numbers <= counts_and_sizes, "a number is printed that is no record count or byte size"
    assert re.search(r"(?i)\b(0x)?[0-9a-f]{6,}\b", text) is None, "a run of hex digits is printed"
    for number in (SERIAL, PRODUCT, DAY_BPM, WEEK_BPM, CLOSING_BPM, CLOSING_WEEK_BPM):
        assert _absent(text, number), f"a field value is printed: {number}"
    # The fields the feature does not read: as written, as the unsigned number of the same
    # bytes, and the text of the string one.
    for extra in ALL_EXTRAS:
        if isinstance(extra.values, bytes):
            continue
        bits = 8 * len(MARKER_LE[extra.base_type])
        for value in extra.values:
            assert _absent(text, abs(value)) and _absent(text, value % (1 << bits)), "an extra field's value is printed"
    assert EXTRA_TEXT not in text.lower(), "an extra field's text is printed"
    for stamp in (CREATED, INFO_UTC, INFO_LOCAL, DAYTIME, CLOSING):
        raw = built.fit_seconds(stamp)
        assert _absent(text, raw), "a raw stamp is printed"
        assert _absent(text, int(stamp.timestamp())), "a stamp is printed as Unix seconds"
        for rendering in (stamp.isoformat(), str(stamp), stamp.strftime("%Y-%m-%d"), stamp.strftime("%H:%M:%S")):
            assert rendering not in text, "a stamp is printed"
    assert "2031" not in text


def test_main_prints_no_field_value(tmp_path, capsys):
    # The source's three kinds carry fields the feature does not read; their values must not be printed either.
    source = _extras_file(other_at=1)
    assert len(_values_outside_the_read_fields(_kept_by_hand(source))) == len(ALL_EXTRAS) == 12
    src, dst = tmp_path / "source.fit", tmp_path / "copy.fit"
    src.write_bytes(source)

    assert trim.main(["trim_fit_monitoring.py", str(src), str(dst)]) == 0

    assert dst.read_bytes() == trim.trim_monitoring(source)
    assert _values_outside_the_read_fields(dst.read_bytes()) == []
    assert src.read_bytes() == source
    captured = capsys.readouterr()
    printed = captured.out + captured.err
    # Counts and sizes are printed: 4 data records kept, 12 fields blanked in 3 of them, 1 dropped, both byte sizes.
    assert _absent(printed, len(source)) is False and _absent(printed, len(dst.read_bytes())) is False
    assert "monitoring_hr_data 2" in printed
    assert "blanked 12 fields outside the read fields in 3 of those records" in printed
    # 4 data records kept (1, 1, 2); 12 fields blanked in 3 records; 1 data record of 1 other
    # kind and 1 definition dropped.
    allowed = frozenset({4, 1, 2, 12, 3, len(source), len(dst.read_bytes())})
    # No number that may be printed is a value the file holds, so a printed value cannot hide among them.
    values = {SERIAL, PRODUCT, DAY_BPM, WEEK_BPM, CLOSING_BPM, CLOSING_WEEK_BPM} | EXTRA_NUMBERS
    assert not allowed & values
    _values_absent(printed, counts_and_sizes=allowed)

    # A source with nothing to blank says so with two zeros.
    plain_src, plain_dst = tmp_path / "plain.fit", tmp_path / "plain_copy.fit"
    plain_src.write_bytes(_file(other_at=1))
    assert trim.main(["trim_fit_monitoring.py", str(plain_src), str(plain_dst)]) == 0
    captured = capsys.readouterr()
    assert "blanked 0 fields outside the read fields in 0 of those records" in captured.out
    plain_sizes = {len(_file(other_at=1)), len(plain_dst.read_bytes())}
    assert not plain_sizes & values
    _values_absent(captured.out + captured.err, counts_and_sizes=frozenset({4, 1, 2, 0}) | plain_sizes)

    # A refused source prints its reason, no value, and writes nothing.
    damaged = bytearray(source)
    damaged[-1] ^= 0x01
    bad, bad_dst = tmp_path / "damaged.fit", tmp_path / "damaged_copy.fit"
    bad.write_bytes(bytes(damaged))
    assert trim.main(["trim_fit_monitoring.py", str(bad), str(bad_dst)]) == 2
    captured = capsys.readouterr()
    assert "refused" in captured.err and "CRC" in captured.err
    assert not bad_dst.exists()
    _values_absent(captured.out + captured.err)

    # The documented call, in an isolated interpreter, prints the same and no value.
    isolated = tmp_path / "isolated.fit"
    result = subprocess.run(
        [sys.executable, "-I", str(SUPPORT / "trim_fit_monitoring.py"), str(src), str(isolated)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert isolated.read_bytes() == dst.read_bytes()
    assert "monitoring_hr_data 2" in result.stdout
    _values_absent(result.stdout + result.stderr, counts_and_sizes=allowed)


def test_main_refuses_an_existing_destination(tmp_path, capsys):
    source = _file(other_at=1)
    src, dst = tmp_path / "source.fit", tmp_path / "copy.fit"
    src.write_bytes(source)
    dst.write_bytes(b"already here")

    assert trim.main(["trim_fit_monitoring.py", str(src), str(dst)]) == 2

    assert dst.read_bytes() == b"already here"
    assert "already exists" in capsys.readouterr().err
    # The source is an existing destination too.
    assert trim.main(["trim_fit_monitoring.py", str(src), str(src)]) == 2
    assert src.read_bytes() == source
    assert "refused" in capsys.readouterr().err
    # A wrong number of arguments is a usage error.
    assert trim.main(["trim_fit_monitoring.py", str(src)]) == 2
    assert "usage" in capsys.readouterr().err


#: A made-up source file name, standing for an export entry whose name carries an account name.
SOURCE_NAME = "made-up-account-export-entry.fit"


def _run_main(src: Path, dst: Path) -> int:
    return trim.main(["trim_fit_monitoring.py", str(src), str(dst)])


def _source_name_absent(text: str) -> None:
    assert "made-up-account" not in text.lower(), "the source file's name is printed"


def _refused(capsys, *phrases: str) -> str:
    """The refusal on stderr, with nothing on stdout, no value and no source name in it."""
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("refused: ")
    for phrase in phrases:
        assert phrase in captured.err
    assert "Traceback" not in captured.err
    _source_name_absent(captured.err)
    _values_absent(captured.err)
    return captured.err


@pytest.mark.parametrize("source", ["absent", "a-folder"])
def test_main_refuses_a_missing_source(source, tmp_path, capsys):
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    if source == "a-folder":
        src.mkdir()

    assert _run_main(src, dst) == 2

    assert not dst.exists()
    # The source is named by a fixed phrase, never by its file name.
    _refused(capsys, "the source file cannot be read", "Error)")


def test_main_never_prints_the_source_files_name(tmp_path, capsys):
    """Every way out of the command line, with a source whose name stands for an account's."""
    source = _file(other_at=1)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)

    def printed() -> str:
        captured = capsys.readouterr()
        text = captured.out + captured.err
        _source_name_absent(text)
        return text

    # A copy written: the destination is named, the source is not.
    assert _run_main(src, dst) == 0
    assert "copy.fit: kept 4 data records" in printed()
    # A destination that exists is named.
    assert _run_main(src, dst) == 2
    assert "destination copy.fit already exists" in printed()
    # The source given as the destination: its name is the source's, so it is not printed either.
    assert _run_main(src, src) == 2
    assert "refused: the destination" in printed() and src.read_bytes() == source
    # A source the walk refuses.
    damaged = bytearray(source)
    damaged[-1] ^= 0x01
    src.write_bytes(bytes(damaged))
    assert _run_main(src, tmp_path / "damaged_copy.fit") == 2
    assert "CRC" in printed() and not (tmp_path / "damaged_copy.fit").exists()
    src.write_bytes(source)
    # A destination in another folder under the source's own name, in any letter case.
    for folder, name in (("same-name", SOURCE_NAME), ("upper-case", SOURCE_NAME.upper())):
        (tmp_path / folder).mkdir()
        elsewhere = tmp_path / folder / name
        assert _run_main(src, elsewhere) == 0
        assert elsewhere.read_bytes() == trim.trim_monitoring(source)
        assert "the destination: kept 4 data records" in printed()
        assert _run_main(src, elsewhere) == 2
        assert "already exists" in printed()
    # A destination that cannot be created is a refusal, not a traceback.
    assert _run_main(src, tmp_path / "no-such-folder" / "copy.fit") == 2
    text = printed()
    assert "destination copy.fit cannot be created" in text and "Traceback" not in text
    assert not (tmp_path / "no-such-folder").exists()

    # The documented call, in an isolated interpreter, on a source that is not there.
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SUPPORT / "trim_fit_monitoring.py"),
            str(tmp_path / "absent" / SOURCE_NAME),
            str(tmp_path / "isolated.fit"),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 2
    assert result.stdout == "" and result.stderr.startswith("refused: the source file cannot be read")
    _source_name_absent(result.stderr)


# ---------------------------------------------------------------- the check after writing
#
# ``main`` judges the copy it wrote, as it reads back from disk, with the
# shipped strict decoder. A real trim of a file the builder writes never fails
# that check, so each test below makes the trim step hand ``main`` something
# else (the builder's bytes, never a mock of the decoder's verdict), makes the
# walk leave a value in place, makes the disk hold other bytes than the ones
# written, or makes the decoder raise, and asserts the copy is gone.


def _hand_main(monkeypatch, handed) -> None:
    """Make the trim step give ``main`` ``handed`` in place of its own result."""
    monkeypatch.setattr(trim, "_trim", lambda _source: handed)


def test_main_keeps_a_copy_that_passes_the_check(tmp_path, capsys, monkeypatch):
    """The control for the tests below: the same harness, handing back the real trim, writes the copy."""
    source = _file(other_at=1)
    real = trim._trim(source)
    _hand_main(monkeypatch, real)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)

    assert _run_main(src, dst) == 0

    assert dst.read_bytes() == real.data
    assert Counter(_names(real.data)) == real.kept
    captured = capsys.readouterr()
    assert captured.err == "" and "copy.fit: kept 4 data records" in captured.out


@pytest.mark.parametrize("case", ["a-fourth-kind", "a-fourth-kind-counted-as-kept", "a-reading-too-few"])
def test_main_removes_a_copy_whose_decoded_messages_are_not_the_kept_records(
    case, tmp_path, capsys, monkeypatch
):
    source = _file(other_at=1)
    real = trim._trim(source)
    if case == "a-fourth-kind":
        # The whole source is written under a real trim's counts: a fourth kind is still there.
        handed = replace(real, data=source)
        assert set(_names(handed.data)) - set(KEPT) == {"monitoring"}
    elif case == "a-fourth-kind-counted-as-kept":
        # The whole source again, and the counts name its fourth kind: the counts agree, the kinds do not.
        handed = replace(real, data=source, kept=real.kept + Counter({"monitoring": 1}))
        assert Counter(_names(handed.data)) == handed.kept
    else:
        # Only the three kinds, with one reading fewer than the counts say.
        handed = replace(real, data=built.monitoring_file(SERIAL, PRODUCT, CREATED, _messages()[:2]))
        assert set(_names(handed.data)) == set(KEPT)
        assert Counter(_names(handed.data)) != handed.kept
    _hand_main(monkeypatch, handed)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)

    assert _run_main(src, dst) == 2

    assert not dst.exists()
    assert list(tmp_path.iterdir()) == [src]
    _refused(capsys, "not the kept records", "it was removed")


def _leave_in_place(monkeypatch, kind: str, number: int) -> None:
    """Make the walk's blanking step skip field ``number`` of ``kind``; nothing else changes."""
    real_blank = trim._blank

    def blank(record, definition, read):
        if definition.global_num == GLOBAL[kind]:
            read = read | {number}
        return real_blank(record, definition, read)

    monkeypatch.setattr(trim, "_blank", blank)


@pytest.mark.parametrize(
    ("kind", "number"),
    [(kind, extra.number) for kind, extras in EXTRAS_OF.items() for extra in extras],
    ids=lambda item: str(item),
)
def test_main_removes_a_copy_that_holds_a_value_outside_the_read_fields(kind, number, tmp_path, capsys, monkeypatch):
    """Each extra field in turn, of every kind and shape, is the one value the walk leaves in place."""
    source = _extras_file(other_at=1)
    clean = trim.trim_monitoring(source)
    _leave_in_place(monkeypatch, kind, number)
    left = trim.trim_monitoring(source)
    # One field of one message differs from the clean copy, and the decoder reads a value in it.
    start, stop = _window(left, kind, number)
    assert left[:start] == clean[:start] and left[stop:-2] == clean[stop:-2] and left[start:stop] != clean[start:stop]
    assert _values_outside_the_read_fields(left) == [(kind, number)]
    assert _names(left) == _names(clean)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)

    assert _run_main(src, dst) == 2

    assert not dst.exists()
    assert list(tmp_path.iterdir()) == [src]
    # A fixed phrase: neither the field nor its value is on stdout or stderr.
    refusal = _refused(capsys, "the copy holds a value outside the read fields", "it was removed")
    assert not re.search(r"\d", refusal)


def _three_of_each_file(**options) -> bytes:
    """Three ``monitoring_info`` messages and three readings in turn, each carrying its kind's extra fields."""
    messages: list = []
    for day in range(3):
        later = timedelta(days=day)
        messages.append(Info(INFO_UTC + later, INFO_LOCAL + later, extras=INFO_EXTRAS))
        messages.append(Reading(DAYTIME + later, DAY_BPM, WEEK_BPM, extras=READING_EXTRAS))
    return built.monitoring_file(SERIAL, PRODUCT, CREATED, messages, file_id_extras=FILE_ID_EXTRAS, **options)


def _leave_in_place_in_one_record(monkeypatch, kind: str, number: int, nth: int) -> None:
    """Make the walk's blanking step skip field ``number`` in the ``nth`` data record of ``kind``
    (from 0) of each file it trims, and in no other record; nothing else changes."""
    real_trim, real_blank = trim._trim, trim._blank
    met = Counter()  # data records of ``kind`` met so far in the file being trimmed

    def trim_(data):
        met.clear()
        return real_trim(data)

    def blank(record, definition, read):
        if definition.global_num == GLOBAL[kind]:
            if met[kind] == nth:
                read = read | {number}
            met[kind] += 1
        return real_blank(record, definition, read)

    monkeypatch.setattr(trim, "_trim", trim_)
    monkeypatch.setattr(trim, "_blank", blank)


@pytest.mark.parametrize("nth", [1, 2, 0], ids=["the-second-of-three", "the-third-of-three", "the-first-of-three"])
@pytest.mark.parametrize(
    ("kind", "number"),
    [(kind, extra.number) for kind in ("monitoring_info", "monitoring_hr_data") for extra in EXTRAS_OF[kind]],
    ids=lambda item: str(item),
)
def test_main_removes_a_copy_that_holds_a_value_in_one_message_of_a_kind_only(
    kind, number, nth, tmp_path, capsys, monkeypatch
):
    """The one value the walk leaves in place sits in one message of three of its kind: a later one
    while the first is clean, then the first while the later ones are clean. A check that judged
    one message of each kind would keep the copy."""
    source = _three_of_each_file(other_at=1)
    clean = trim.trim_monitoring(source)
    assert _values_outside_the_read_fields(clean) == []
    _leave_in_place_in_one_record(monkeypatch, kind, number, nth)
    left = trim.trim_monitoring(source)
    # One field of one message differs from the clean copy: the nth of its kind.
    start, stop = _window(left, kind, number, nth=nth)
    assert left[:start] == clean[:start] and left[stop:-2] == clean[stop:-2] and left[start:stop] != clean[start:stop]
    # The premise, decoded from what the walk left: each of the three messages of the kind still
    # defines the field, the nth holds a value in it and in no other field outside the read
    # fields, and the other two hold no value outside the read fields at all.
    of_the_kind = [fields for name, fields in _by_number(left) if name == kind]
    assert len(of_the_kind) == 3 and all(number in fields for fields in of_the_kind)
    holding = [
        sorted(n for n, field in fields.items() if n not in READ_NUMBERS[kind] and trim.holds_a_value(field))
        for fields in of_the_kind
    ]
    assert holding == [[number] if at == nth else [] for at in range(3)]
    assert _values_outside_the_read_fields(left) == [(kind, number)]
    assert _names(left) == _names(clean)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)

    assert _run_main(src, dst) == 2

    assert not dst.exists()
    assert list(tmp_path.iterdir()) == [src]
    # A fixed phrase: neither the field nor its value is on stdout or stderr.
    refusal = _refused(capsys, "the copy holds a value outside the read fields", "it was removed")
    assert not re.search(r"\d", refusal)
    # Printed after the command line's own output was read and judged: field numbers, no value.
    print(f"[slice compared] {kind}: field numbers outside the read fields with a value, by message: {holding}")


def test_main_removes_a_copy_that_holds_one_element_of_an_array_outside_the_read_fields(tmp_path, capsys, monkeypatch):
    source = _extras_file(other_at=1)
    real = trim._trim(source)
    # The middle element of a three-element array is put back; the other two stay blanked.
    start, _ = _window(real.data, "monitoring_info", 3)
    left = bytearray(real.data)
    left[start + 2 : start + 4] = struct.pack("<H", 50123)
    left = _with_file_crc(left)
    info = fit_parser.decode(left)[1]
    assert [field.raw_value for field in info.fields if field.def_num == 3] == [(None, 50123, None)]
    assert _values_outside_the_read_fields(left) == [("monitoring_info", 3)]
    _hand_main(monkeypatch, replace(real, data=left))
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)

    assert _run_main(src, dst) == 2

    assert not dst.exists()
    _refused(capsys, "the copy holds a value outside the read fields", "it was removed")


class _WritesOtherBytes:
    """A file handle that puts ``data`` on disk whatever it is asked to write."""

    def __init__(self, handle, data: bytes) -> None:
        self._handle, self._data = handle, data

    def __enter__(self):
        self._handle.__enter__()
        return self

    def __exit__(self, *exc_info):
        return self._handle.__exit__(*exc_info)

    def write(self, _data: bytes) -> int:
        return self._handle.write(self._data)


@pytest.mark.parametrize(
    ("on_disk", "phrases"),
    [
        ("the-trim", None),
        ("the-whole-source", ("not the kept records",)),
        ("the-trim-with-nothing-blanked", ("the copy holds a value outside the read fields",)),
        ("the-trim-with-one-value-left", ("the copy holds a value outside the read fields",)),
        ("the-trim-with-one-crc-byte-flipped", ("does not decode strictly", "(FitParseFailure)")),
        ("no-fit-file", ("does not decode strictly", "(NotAFitFileError)")),
    ],
)
def test_main_judges_the_copy_on_disk_not_the_one_in_memory(on_disk, phrases, tmp_path, capsys, monkeypatch):
    """The trim in memory is a good one each time; what the destination holds after the write is not."""
    source = _extras_file(other_at=1)
    good = trim.trim_monitoring(source)
    start, stop = _window(good, "monitoring_hr_data", 2)
    stored = {
        "the-trim": good,
        "the-whole-source": source,
        "the-trim-with-nothing-blanked": _kept_by_hand(source),
        "the-trim-with-one-value-left": _with_file_crc(good[:start] + struct.pack("<h", -12345) + good[stop:]),
        "the-trim-with-one-crc-byte-flipped": good[:-1] + bytes([good[-1] ^ 0x01]),
        "no-fit-file": b"no FIT header here",
    }[on_disk]
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)
    real_open = Path.open
    written = []

    def open_(self, mode="r", *args, **kwargs):
        handle = real_open(self, mode, *args, **kwargs)
        if self == dst and mode == "xb":
            written.append(mode)
            return _WritesOtherBytes(handle, stored)
        return handle

    monkeypatch.setattr(Path, "open", open_)

    status = _run_main(src, dst)

    assert written == ["xb"], "the destination was not written through the handle this test swaps"
    if phrases is None:
        # The control: the same harness storing the trim itself leaves the copy.
        assert status == 0 and dst.read_bytes() == good
        return
    assert status == 2
    assert not dst.exists()
    assert list(tmp_path.iterdir()) == [src]
    _refused(capsys, *phrases, "it was removed")


@pytest.mark.parametrize(
    ("damage", "raised"),
    [("a-flipped-crc-byte", "FitParseFailure"), ("not-a-fit-file", "NotAFitFileError")],
)
def test_main_removes_a_copy_the_strict_decoder_rejects(damage, raised, tmp_path, capsys, monkeypatch):
    source = _file(other_at=1)
    real = trim._trim(source)
    if damage == "a-flipped-crc-byte":
        broken = bytearray(real.data)
        broken[-1] ^= 0x01
    else:
        broken = bytearray(b"no FIT header here")
    # The real decoder's own verdict on these bytes, before main is asked.
    with pytest.raises(getattr(fit_parser, raised)):
        fit_parser.decode(bytes(broken))
    _hand_main(monkeypatch, replace(real, data=bytes(broken)))
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)

    assert _run_main(src, dst) == 2

    assert not dst.exists()
    assert list(tmp_path.iterdir()) == [src]
    _refused(capsys, "does not decode strictly", f"({raised})", "it was removed")


def _decoder_raising(monkeypatch, exc: BaseException) -> None:
    def decode(_raw: bytes):
        raise exc

    monkeypatch.setattr(fit_parser, "decode", decode)


@pytest.mark.parametrize("raised", ["NotAFitFileError", "FitParseFailure", "TooManyRecordsError"])
def test_main_names_each_strict_decoder_refusal_by_its_type_alone(raised, tmp_path, capsys, monkeypatch):
    """The decoder's message can quote a field value, so only the exception's type is printed."""
    source = _file(other_at=1)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)
    if raised == "TooManyRecordsError":
        # Built as the decoder builds it; its message holds two numbers.
        exc = fit_parser.TooManyRecordsError(
            count=fit_parser.MAX_DATA_MESSAGES + 1, limit=fit_parser.MAX_DATA_MESSAGES, unit="data messages"
        )
    else:
        exc = getattr(fit_parser, raised)(f"the decoder refused a field value: {SERIAL}")
    assert re.search(r"\d", str(exc))
    _decoder_raising(monkeypatch, exc)

    assert _run_main(src, dst) == 2

    assert not dst.exists()
    _refused(capsys, "does not decode strictly", f"({raised})", "it was removed")


def test_main_removes_a_copy_when_the_check_ends_in_any_other_exception(tmp_path, capsys, monkeypatch):
    """An exception the decoder does not name is still a copy nobody verified: it is not left on disk."""
    source = _file(other_at=1)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)
    _decoder_raising(monkeypatch, RuntimeError(f"bpm {DAY_BPM} of serial {SERIAL}"))

    assert _run_main(src, dst) == 2

    assert not dst.exists()
    assert list(tmp_path.iterdir()) == [src]
    # The type is named; the message, which could hold a value, is not printed.
    _refused(capsys, "could not be written and checked", "(RuntimeError)", "it was removed")


def test_main_removes_a_copy_when_the_check_is_interrupted(tmp_path, capsys, monkeypatch):
    source = _file(other_at=1)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)
    _decoder_raising(monkeypatch, KeyboardInterrupt())

    with pytest.raises(KeyboardInterrupt):
        _run_main(src, dst)

    assert not dst.exists()
    captured = capsys.readouterr()
    assert captured.out == ""
    _source_name_absent(captured.err)


@pytest.mark.parametrize("code", [0, 3, "a message"])
def test_main_removes_a_copy_when_the_check_ends_in_a_system_exit(code, tmp_path, capsys, monkeypatch):
    """A ``SystemExit`` is no ``Exception``: the copy still goes, and the exit carries on with its code."""
    source = _file(other_at=1)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)
    _decoder_raising(monkeypatch, SystemExit(code))

    with pytest.raises(SystemExit) as raised:
        _run_main(src, dst)

    assert raised.value.code == code
    assert not dst.exists()
    assert list(tmp_path.iterdir()) == [src]
    captured = capsys.readouterr()
    assert captured.out == ""
    _source_name_absent(captured.err)


def test_main_removes_a_copy_it_could_not_finish_writing(tmp_path, capsys, monkeypatch):
    source = _file(other_at=1)
    real = trim._trim(source)
    # Text where bytes belong: the file is created, then the write raises TypeError.
    _hand_main(monkeypatch, replace(real, data="not bytes"))
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)

    assert _run_main(src, dst) == 2

    assert not dst.exists()
    _refused(capsys, "could not be written and checked", "(TypeError)", "it was removed")


def test_main_never_removes_a_destination_it_did_not_create(tmp_path, capsys, monkeypatch):
    """A file that appears at the destination after the first check is another writer's: it is left alone."""
    source = _file(other_at=1)
    real = trim._trim(source)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)

    def trim_while_another_writer_arrives(_source: bytes):
        dst.write_bytes(b"someone else's file")
        return real

    monkeypatch.setattr(trim, "_trim", trim_while_another_writer_arrives)

    assert _run_main(src, dst) == 2

    assert dst.read_bytes() == b"someone else's file"
    _refused(capsys, "destination copy.fit cannot be created", "(FileExistsError)")


def test_main_writes_nothing_when_the_strict_decoder_cannot_be_imported(tmp_path, capsys, monkeypatch):
    """The decoder is resolved before the destination is written: a missing one leaves no unchecked copy."""
    from runcoach_api import ingestion

    source = _file(other_at=1)
    src, dst = tmp_path / SOURCE_NAME, tmp_path / "copy.fit"
    src.write_bytes(source)
    monkeypatch.delattr(ingestion, "fit_parser")
    monkeypatch.setitem(sys.modules, "runcoach_api.ingestion.fit_parser", None)

    with pytest.raises(ImportError, match="fit_parser"):
        _run_main(src, dst)

    assert not dst.exists()
    assert list(tmp_path.iterdir()) == [src]
    captured = capsys.readouterr()
    assert captured.out == ""
    _source_name_absent(captured.err)


# ---------------------------------------------------------------- the builder


def test_the_builder_writes_what_it_was_asked():
    raw_stamp = 0x0FFFFFFF
    data = built.monitoring_file(
        SERIAL,
        PRODUCT,
        CREATED,
        [
            Reading(DAYTIME, DAY_BPM, WEEK_BPM),
            Info(INFO_UTC, INFO_LOCAL),
            Reading(raw_stamp, CLOSING_BPM, CLOSING_WEEK_BPM),
            Info(CLOSING, None),
            Reading(CLOSING, 1, 2),
        ],
    )

    frames = fit_parser.decode(data)

    # The list order is the file order: a reading can come before any monitoring_info.
    assert [frame.name for frame in frames] == [
        "file_id",
        "monitoring_hr_data",
        "monitoring_info",
        "monitoring_hr_data",
        "monitoring_info",
        "monitoring_hr_data",
    ]
    file_id = frames[0]
    assert file_id.get_value("type") == "monitoring_b"
    assert file_id.get_value("manufacturer") == "garmin"
    assert file_id.get_raw_value("product") == PRODUCT
    assert file_id.get_value("serial_number") == SERIAL
    assert file_id.get_value("time_created") == CREATED

    first, info, second, half_info, third = frames[1:]
    assert first.get_value("timestamp") == DAYTIME
    assert first.get_value("current_day_resting_heart_rate") == DAY_BPM
    assert first.get_value("resting_heart_rate") == WEEK_BPM
    assert info.get_value("timestamp") == INFO_UTC
    # fitdecode labels the watch's local wall clock UTC.
    assert info.get_value("local_timestamp") == INFO_LOCAL
    assert info.get_value("local_timestamp").utcoffset().total_seconds() == 0
    # A raw stamp below 0x10000000 is a count of seconds, not a date-time.
    assert second.get_value("timestamp") == raw_stamp and isinstance(second.get_value("timestamp"), int)
    assert second.get_value("current_day_resting_heart_rate") == CLOSING_BPM
    assert second.get_value("resting_heart_rate") == CLOSING_WEEK_BPM
    assert half_info.get_value("timestamp") == CLOSING
    assert half_info.get_value("local_timestamp") is None
    assert (third.get_value("current_day_resting_heart_rate"), third.get_value("resting_heart_rate")) == (1, 2)

    # A product the decoder names is served by that name; the header and CRCs are whole.
    assert data[0] == 14 and data[8:12] == b".FIT"
    assert struct.unpack_from("<I", data, 4)[0] == len(data) - 16
    assert struct.unpack_from("<H", data, 12)[0] == compute_crc(data, start=0, end=12)
    assert struct.unpack_from("<H", data, len(data) - 2)[0] == compute_crc(data, start=0, end=len(data) - 2)

    # The fourth kind is one message, at the place asked.
    with_other = built.monitoring_file(SERIAL, PRODUCT, CREATED, _messages(), other_at=3)
    assert _names(with_other) == ["file_id", "monitoring_info", "monitoring_hr_data", "monitoring_hr_data", "monitoring"]
    assert _names(built.monitoring_file(SERIAL, PRODUCT, CREATED, [])) == ["file_id"]


#: ``monitoring_file(SERIAL, PRODUCT, CREATED, _messages(), other_at=1)`` as the builder wrote
#: it before it could write an extra field, in hex.
_BEFORE_EXTRAS = (
    "0e205408670000002e464954fe1f"
    "40000000000500010001028402028403048c040486002001007f0964b005a2bfc4714d"
    "410000670002fd04860004860190fb714d2099714d"
    "430000370002fd04861b010203006d7c4d8c"
    "420000d30003fd04860001020101020258ab724dc5d502f030734dc7d3"
    "9a86"
)


def test_a_call_with_no_extra_field_writes_what_it_wrote_before():
    data = built.monitoring_file(SERIAL, PRODUCT, CREATED, _messages(), other_at=1)
    assert data.hex() == _BEFORE_EXTRAS
    # Naming no extra and naming none are the same call.
    assert data == built.monitoring_file(
        SERIAL,
        PRODUCT,
        CREATED,
        [
            Info(INFO_UTC, INFO_LOCAL, extras=()),
            Reading(DAYTIME, DAY_BPM, WEEK_BPM, extras=()),
            Reading(CLOSING, CLOSING_BPM, CLOSING_WEEK_BPM, extras=()),
        ],
        other_at=1,
        file_id_extras=(),
    )


def test_the_builder_writes_the_extra_fields_it_was_asked():
    data = _extras_file()
    file_id, info, reading, closing = _by_number(data)

    # Every extra decodes to what was asked, under the field number asked.
    for (name, fields), extras in zip((file_id, info, reading), EXTRAS_OF.values(), strict=True):
        assert name in EXTRAS_OF and EXTRAS_OF[name] is extras
        for extra in extras:
            assert fields[extra.number].raw_value == _as_decoded(extra)
    # An extra is after the message's own fields, or before them when asked, in the order given.
    assert list(file_id[1]) == [6, 0, 1, 2, 3, 4, 5, 8, 7]
    assert list(info[1]) == [253, 0, 1, 3, 4, 5, 7]
    assert list(reading[1]) == [2, 253, 0, 1, 9, 10]
    assert list(closing[1]) == [253, 0, 1]
    # The profile names some of them and not the others.
    assert file_id[1][5].name == "number" and file_id[1][8].name == "product_name"
    assert [info[1][number].name for number in (1, 3, 4, 5)] == [
        "activity_type",
        "cycles_to_distance",
        "cycles_to_calories",
        "resting_metabolic_rate",
    ]
    for fields, number in (
        (file_id[1], 6),
        (file_id[1], 7),
        (info[1], 7),
        (reading[1], 2),
        (reading[1], 9),
        (reading[1], 10),
    ):
        assert fields[number].name == f"unknown_{number}"
    # The message's own fields are what they are without extras.
    plain = _by_number(_file())
    for (name, fields), (plain_name, plain_fields) in zip((file_id, info, reading, closing), plain, strict=True):
        assert name == plain_name
        for number, field in plain_fields.items():
            assert (fields[number].raw_value, fields[number].value) == (field.raw_value, field.value)
    # A reading with extras and one without are two definitions; two with the same extras are one.
    definitions = [g for is_def, _, g, _ in _records(data) if is_def]
    assert definitions.count(GLOBAL["monitoring_hr_data"]) == 2
    twice = built.monitoring_file(
        SERIAL,
        PRODUCT,
        CREATED,
        [
            Reading(DAYTIME, DAY_BPM, WEEK_BPM, extras=READING_EXTRAS),
            Reading(CLOSING, CLOSING_BPM, None, extras=READING_EXTRAS),
        ],
    )
    assert [g for is_def, _, g, _ in _records(twice) if is_def].count(GLOBAL["monitoring_hr_data"]) == 1
    # The field's bytes are the values packed little-endian, one element each; bytes are written as given.
    start, stop = _window(data, "monitoring_hr_data", 9)
    assert data[start:stop] == struct.pack("<ii", -246813579, 135792468)
    assert Extra(40, 0x84, b"\x11\x12\x13").packed() == b"\x11\x12\x13"
    assert Extra(40, 0x03, b"\x11").packed() == b"\x11"


def test_the_builder_refuses_an_extra_field_it_cannot_write():
    def with_extras(*extras, on="monitoring_info"):
        if on == "file_id":
            return built.monitoring_file(SERIAL, PRODUCT, CREATED, [], file_id_extras=extras)
        message = (
            Info(INFO_UTC, INFO_LOCAL, extras=extras)
            if on == "monitoring_info"
            else Reading(DAYTIME, 50, 50, extras=extras)
        )
        return built.monitoring_file(SERIAL, PRODUCT, CREATED, [message])

    # A number the kind's own fields already have, or one given twice.
    for on, own in (("file_id", 3), ("monitoring_info", 253), ("monitoring_info", 0), ("monitoring_hr_data", 1)):
        with pytest.raises(ValueError, match=str(own)):
            with_extras(Extra(own, 0x02, (1,)), on=on)
    with pytest.raises(ValueError, match="40"):
        with_extras(Extra(40, 0x02, (1,)), Extra(40, 0x84, (2,)))
    # A number or a base type that is no single byte; 255 is the protocol's own "no field".
    for number in (-1, 255, 256):
        with pytest.raises(ValueError):
            with_extras(Extra(number, 0x02, (1,)))
    for base_type in (-1, 256):
        with pytest.raises(ValueError):
            with_extras(Extra(40, base_type, b"\x01"))
    # An integer that does not fit its element, a base type that packs no integer, no bytes, too many.
    with pytest.raises(ValueError, match="extra field 40"):
        with_extras(Extra(40, 0x84, (65536,)))
    with pytest.raises(ValueError, match="packs no integer"):
        with_extras(Extra(40, 0x07, (1,)))
    with pytest.raises(ValueError, match="packs no integer"):
        with_extras(Extra(40, 0x88, (1,)))
    with pytest.raises(ValueError, match="0 bytes"):
        with_extras(Extra(40, 0x84, ()))
    with pytest.raises(ValueError, match="256 bytes"):
        with_extras(Extra(40, 0x0D, b"\x01" * 256))
    with pytest.raises(TypeError):
        with_extras((40, 0x02, (1,)))
    # The widest field there is, is written.
    assert _by_number(with_extras(Extra(40, 0x0D, b"\x01" * 255)))[-1][1][40].raw_value == (1,) * 255


def test_the_builder_refuses_what_it_cannot_write():
    with pytest.raises(ValueError, match="time zone"):
        built.monitoring_file(SERIAL, PRODUCT, datetime(2031, 3, 4, 5, 6, 7), [])  # noqa: DTZ001
    with pytest.raises(ValueError, match="other_at"):
        built.monitoring_file(SERIAL, PRODUCT, CREATED, _messages(), other_at=4)
    with pytest.raises(ValueError, match="timestamp"):
        built.monitoring_file(SERIAL, PRODUCT, CREATED, [Reading(None, 50, 50)])
    with pytest.raises(ValueError, match="bpm"):
        built.monitoring_file(SERIAL, PRODUCT, CREATED, [Reading(DAYTIME, 255, 50)])
    with pytest.raises(ValueError, match="serial"):
        built.monitoring_file(0, PRODUCT, CREATED, [])
    with pytest.raises(TypeError):
        built.monitoring_file(SERIAL, PRODUCT, CREATED, ["monitoring_info"])


def test_an_absent_serial_time_created_and_average_decode_as_none():
    data = built.monitoring_file(
        None,
        PRODUCT,
        None,
        [Info(None, INFO_LOCAL), Reading(DAYTIME, DAY_BPM, None), Reading(CLOSING, None, WEEK_BPM)],
    )

    file_id, info, no_average, no_day_figure = fit_parser.decode(data)

    assert file_id.get_value("serial_number") is None
    assert file_id.get_value("time_created") is None
    assert file_id.get_value("type") == "monitoring_b"
    assert info.get_value("timestamp") is None
    assert info.get_value("local_timestamp") == INFO_LOCAL
    assert no_average.get_value("resting_heart_rate") is None
    assert no_average.get_value("current_day_resting_heart_rate") == DAY_BPM
    assert no_day_figure.get_value("current_day_resting_heart_rate") is None
    assert no_day_figure.get_value("resting_heart_rate") == WEEK_BPM
    # The trim keeps the absences as written.
    assert trim.trim_monitoring(data) == data


# ---------------------------------------------------------------- the cut


def test_first_reading_end_cuts_inside_the_file():
    whole = _file(other_at=1)
    # The same file built to stop at its first reading: an oracle the script has no part in.
    stops_there = built.monitoring_file(SERIAL, PRODUCT, CREATED, _messages()[:2], other_at=1)

    offset = trim.first_reading_end(whole)

    assert offset == len(stops_there) - 2
    assert 14 < offset < len(whole) - 2
    assert whole[14:offset] == stops_there[14:-2]
    cut = whole[:offset]
    with pytest.raises(fit_parser.FitParseFailure):
        fit_parser.decode(cut)
    # The cut file ends with the first reading's record.
    last = _records(stops_there)[-1]
    assert last[2] == GLOBAL["monitoring_hr_data"] and cut.endswith(last[3])

    # Under one local number the offset is the same record's end.
    one_local = _file(other_at=1, one_local_number=True)
    one_local_stops = built.monitoring_file(
        SERIAL, PRODUCT, CREATED, _messages()[:2], other_at=1, one_local_number=True
    )
    assert trim.first_reading_end(one_local) == len(one_local_stops) - 2

    # A file with no reading has no such offset.
    with pytest.raises(TrimError, match="no monitoring_hr_data"):
        trim.first_reading_end(built.monitoring_file(SERIAL, PRODUCT, CREATED, [Info(INFO_UTC, INFO_LOCAL)]))
    damaged = bytearray(whole)
    damaged[-1] ^= 0x01
    with pytest.raises(TrimError, match="CRC"):
        trim.first_reading_end(bytes(damaged))
