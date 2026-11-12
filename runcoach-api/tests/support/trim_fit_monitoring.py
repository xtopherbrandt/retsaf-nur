"""Trim a watch's all-day (monitoring) FIT file to what a daily resting-HR reading reads.

    uv run --package runcoach-api python -I runcoach-api/tests/support/trim_fit_monitoring.py SRC DST

Writes DST from SRC. This is how a monitoring fixture is made from one of the
athlete's own files: the original stays outside the repository, because an
all-day file holds minute-by-minute health data no test needs.

**Which records are kept.** The file header and every definition and data
record whose global message is ``file_id``, ``monitoring_info`` or
``monitoring_hr_data`` (``KEPT_NAMES``; the global numbers are looked up by
name in the decoder library's profile). Every other record is dropped,
definition and data alike.

**What a kept record holds.** A value only in the fields the feature reads
(``READ_FIELDS``, by kind and field name; the field definition numbers are
looked up by name in the decoder library's profile, as the global numbers
are). In a kept data record every other field is blanked: its bytes are
overwritten in place with the no-value marker of its base type
(``NO_VALUE``), once per element of an array field, in the byte order of the
record's definition. Blanking is the default: a field the profile does not
name is blanked like any other field outside the read fields. A kept
definition record is the source's own bytes, and so are a kept data record's
header byte and its read fields.

**How.** A byte-level walk, not a re-encode: the kept records stay in the
source's order and no byte of a kept record moves, so a copy is as long as
the same records would be unblanked. The walk keeps the current definition
for each local message number, because the files redefine local numbers
repeatedly: a data record belongs to, and is blanked by, whatever definition
its local number has at that point of the file. The header's data size is
rewritten for the shorter data, the trailing file CRC is recomputed with
``fitdecode.utils.compute_crc``, and so is the CRC of a 14-byte header that
carries one (a header CRC of zero means "none" and stays zero). Nothing else
changes, so a file that holds only the three kinds and no value outside the
read fields comes back byte for byte, and trimming a trimmed copy changes
nothing.

The walk refuses (``TrimError``; exit 2 from the command line, naming the
reason) what it cannot check: a source whose file CRC or header CRC does not
match (so a corrupted original is never laundered into a CRC-valid copy), a
compressed-timestamp record header, a definition with developer fields, a
data size that disagrees with the header, a data record whose local number
has no definition, and a record that runs past the data.

The trim also refuses (``TrimError``) a definition of a kept kind it cannot
blank by: one that names a field definition number twice, and one with a
field outside the read fields whose base type byte has no marker in
``NO_VALUE`` or whose size is not a whole number of elements of its base
type. These are checked when the definition is read, whether or not a data
record follows it. A read field's size and base type are not checked: its
bytes are kept as the source has them. A dropped kind's fields are not
checked.

``first_reading_end`` gives the byte offset just past the first
``monitoring_hr_data`` data record, under the walk's checks and not the
trim's: ``data[:offset]`` is the file truncated after its first resting-HR
message.

The command line also refuses (exit 2) a destination that already exists
(the source included) and one it cannot create; a file it did not create is
never removed. It resolves the shipped strict decoder
(``runcoach_api.ingestion.fit_parser.decode``) before it writes, so a
decoder that cannot be imported stops it with nothing written. After
writing, it reads the destination back from disk, decodes it with that
decoder and checks that only the three kinds remain, in the counts the walk
kept, and that no field outside the read fields holds a value
(``holds_a_value``: a field holds none when its raw value and its decoded
value are each ``None`` or an array of nothing but ``None``).

A copy that did not pass that check is not left on disk, whatever exception
stopped it. Each of these is a refusal (exit 2), printed after the copy is
removed. A copy the decoder rejects, and any other ``Exception`` while the
copy is written or checked, name the exception's type and not its message. A
copy whose decoded messages are not the kept records, and a copy that holds
a value outside the read fields, each print a fixed phrase. An interrupt, or
any other exception that is not an ``Exception`` (a ``SystemExit``), removes
the copy and carries on up. A removal that itself fails is not caught: that
error surfaces as a traceback, and the copy is still there.

On success it prints counts of records and of blanked fields, and byte
sizes. A refusal names its reason, which can hold a byte offset, a size, a
local message number, a field definition number or a base type byte. Neither
prints a field's value, and neither prints the source file's name, because
an export entry's name can carry an account name: the source is "the source
file", and a destination that has the source's own file name (in any letter
case) is "the destination". An error it does not catch (a decoder that
cannot be imported, a removal that fails) is printed by Python as a
traceback, which can show the destination's path as it was given.
"""

from __future__ import annotations

import struct
import sys
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from fitdecode import profile
from fitdecode.utils import compute_crc

#: The fields a daily resting-HR reading reads, by kind of message. A kept message holds a
#: value in these fields and in no other.
READ_FIELDS: dict[str, tuple[str, ...]] = {
    "file_id": ("type", "manufacturer", "product", "serial_number", "time_created"),
    "monitoring_info": ("timestamp", "local_timestamp"),
    "monitoring_hr_data": ("timestamp", "resting_heart_rate", "current_day_resting_heart_rate"),
}
#: The kinds of message a trimmed copy keeps.
KEPT_NAMES: tuple[str, ...] = tuple(READ_FIELDS)
READING_NAME = "monitoring_hr_data"

#: FIT base type byte -> (bytes in one element, the element's no-value marker as an unsigned
#: integer). The marker is what the FIT protocol calls the type's invalid value; the decoder
#: reads it as ``None``.
NO_VALUE: dict[int, tuple[int, int]] = {
    0x00: (1, 0xFF),  # enum
    0x01: (1, 0x7F),  # sint8
    0x02: (1, 0xFF),  # uint8
    0x83: (2, 0x7FFF),  # sint16
    0x84: (2, 0xFFFF),  # uint16
    0x85: (4, 0x7FFFFFFF),  # sint32
    0x86: (4, 0xFFFFFFFF),  # uint32
    0x07: (1, 0x00),  # string: all NUL is the empty string
    0x88: (4, 0xFFFFFFFF),  # float32: a NaN
    0x89: (8, 0xFFFFFFFFFFFFFFFF),  # float64: a NaN
    0x0A: (1, 0x00),  # uint8z
    0x8B: (2, 0x0000),  # uint16z
    0x8C: (4, 0x00000000),  # uint32z
    0x0D: (1, 0xFF),  # byte: no value when every byte of the field is the marker
    0x8E: (8, 0x7FFFFFFFFFFFFFFF),  # sint64
    0x8F: (8, 0xFFFFFFFFFFFFFFFF),  # uint64
    0x90: (8, 0x0000000000000000),  # uint64z
}


class TrimError(Exception):
    """The file holds a shape this walk cannot check or this trim cannot blank."""


def kept_globals() -> dict[int, str]:
    """Global message number -> name, for the kinds kept, from the decoder library's profile."""
    by_name = {mesg_type.name: global_num for global_num, mesg_type in profile.MESSAGE_TYPES.items()}
    missing = [name for name in KEPT_NAMES if name not in by_name]
    if missing:
        raise TrimError(f"the decoder's profile does not name {', '.join(missing)}")
    return {by_name[name]: name for name in KEPT_NAMES}


def read_field_numbers() -> dict[str, frozenset[int]]:
    """Kind name -> the field definition numbers of its read fields, from the decoder library's profile."""
    by_name = {mesg_type.name: mesg_type for mesg_type in profile.MESSAGE_TYPES.values()}
    numbers: dict[str, frozenset[int]] = {}
    for kind, field_names in READ_FIELDS.items():
        if kind not in by_name:
            raise TrimError(f"the decoder's profile does not name {kind}")
        by_field_name = {field.name: field.def_num for field in by_name[kind].fields.values()}
        missing = [name for name in field_names if name not in by_field_name]
        if missing:
            raise TrimError(f"the decoder's profile does not name {kind} field {', '.join(missing)}")
        numbers[kind] = frozenset(by_field_name[name] for name in field_names)
    return numbers


def _no_value(item: object) -> bool:
    return item is None or (isinstance(item, tuple | list) and all(_no_value(element) for element in item))


def holds_a_value(field: object) -> bool:
    """Whether a decoded field holds a value.

    It holds none when its raw value and its decoded value are each ``None`` or an array of
    nothing but ``None``, which is how the decoder presents a field, or every element of an
    array field, written as its base type's no-value marker. Anything else is a value: a
    zero, an empty string, an array with one element that is not ``None``.
    """
    return not (_no_value(field.raw_value) and _no_value(field.value))  # type: ignore[attr-defined]


def values_outside_read_fields(frames: Iterable, read: Mapping[str, frozenset[int]]) -> int:
    """How many fields of the decoded messages hold a value and are not a read field of their kind."""
    return sum(
        1
        for frame in frames
        for field in frame.fields
        if field.def_num not in read.get(frame.name, frozenset()) and holds_a_value(field)
    )


@dataclass(frozen=True)
class _Field:
    number: int
    size: int
    base_type: int


@dataclass(frozen=True)
class _Definition:
    global_num: int
    big_endian: bool
    fields: tuple[_Field, ...]

    @property
    def size(self) -> int:
        """The bytes of one data record after its header byte."""
        return sum(field.size for field in self.fields)


@dataclass(frozen=True)
class _Record:
    start: int
    stop: int
    is_definition: bool
    global_num: int
    #: the definition this record is, or the one its local number has at this point of the file
    definition: _Definition


def _checked_header(data: bytes) -> tuple[int, int]:
    """``(header size, data end)`` of a file whose sizes and CRCs agree."""
    if len(data) < 12:
        raise TrimError(f"file length {len(data)} is shorter than a FIT header")
    header_size = data[0]
    if header_size not in (12, 14):
        raise TrimError(f"header size {header_size}")
    if data[8:12] != b".FIT":
        raise TrimError("no .FIT signature")
    data_size = struct.unpack_from("<I", data, 4)[0]
    end = header_size + data_size
    if end + 2 != len(data):
        raise TrimError(f"data size {data_size} + header {header_size} + 2 != file length {len(data)}")
    if header_size == 14:
        header_crc = struct.unpack_from("<H", data, 12)[0]
        if header_crc and header_crc != compute_crc(data, start=0, end=12):
            raise TrimError("source header CRC mismatch")
    if struct.unpack_from("<H", data, end)[0] != compute_crc(data, start=0, end=end):
        raise TrimError("source CRC mismatch")
    return header_size, end


def _walk(data: bytes, header_size: int, end: int) -> Iterator[_Record]:
    """Every record between the header and the file CRC, in file order."""

    def need(start: int, length: int, what: str) -> None:
        if start + length > end:
            raise TrimError(f"{what} at offset {start} runs past the data end {end}")

    # local number -> its definition at this point of the file
    definitions: dict[int, _Definition] = {}
    pos = header_size
    while pos < end:
        start = pos
        record_header = data[pos]
        pos += 1
        if record_header & 0x80:
            raise TrimError(f"compressed-timestamp header at offset {start}")
        local = record_header & 0x0F
        if record_header & 0x40:
            if record_header & 0x20:
                raise TrimError(f"developer-data definition at offset {start}")
            need(pos, 5, "definition")
            big_endian = data[pos + 1] == 1
            global_num = struct.unpack_from(">H" if big_endian else "<H", data, pos + 2)[0]
            n_fields = data[pos + 4]
            pos += 5
            need(pos, 3 * n_fields, "field definitions")
            fields = tuple(_Field(*data[pos + 3 * i : pos + 3 * i + 3]) for i in range(n_fields))
            pos += 3 * n_fields
            definition = _Definition(global_num, big_endian, fields)
            definitions[local] = definition
            yield _Record(start, pos, True, global_num, definition)
            continue
        if local not in definitions:
            raise TrimError(f"data record at offset {start} has no definition for local number {local}")
        definition = definitions[local]
        need(pos, definition.size, "data record")
        pos += definition.size
        yield _Record(start, pos, False, definition.global_num, definition)


def _check_blankable(kind: str, definition: _Definition, read: frozenset[int], offset: int) -> None:
    """Refuse a kept kind's definition whose fields outside the read fields cannot be blanked."""
    where = f"the {kind} definition at offset {offset}"
    seen: set[int] = set()
    for field in definition.fields:
        if field.number in seen:
            raise TrimError(f"{where} names field {field.number} twice")
        seen.add(field.number)
        if field.number in read:
            continue
        if field.base_type not in NO_VALUE:
            raise TrimError(
                f"{where} gives field {field.number} base type {field.base_type:#04x}, "
                "which has no no-value marker here"
            )
        element_size = NO_VALUE[field.base_type][0]
        if field.size % element_size:
            raise TrimError(
                f"{where} gives field {field.number} a size of {field.size}, "
                f"not a whole number of {element_size}-byte elements"
            )


def _blank(record: bytearray, definition: _Definition, read: frozenset[int]) -> int:
    """Overwrite every field of a data record that is not a read field; the count of fields changed."""
    byte_order = "big" if definition.big_endian else "little"
    changed = 0
    pos = 1  # after the record header byte
    for field in definition.fields:
        if field.number not in read:
            element_size, marker = NO_VALUE[field.base_type]
            blank = marker.to_bytes(element_size, byte_order) * (field.size // element_size)
            if record[pos : pos + field.size] != blank:
                record[pos : pos + field.size] = blank
                changed += 1
        pos += field.size
    return changed


@dataclass(frozen=True)
class _Trimmed:
    data: bytes
    #: data records kept, by kind name
    kept: Counter
    dropped_data_records: int
    dropped_kinds: int
    dropped_definitions: int
    #: fields outside the read fields whose bytes were not already their marker
    blanked_fields: int = 0
    #: kept data records with at least one such field
    blanked_records: int = 0


def _trim(data: bytes) -> _Trimmed:
    kept_by_global = kept_globals()
    read = read_field_numbers()
    header_size, end = _checked_header(data)
    body = bytearray()
    kept: Counter = Counter()
    dropped_globals: set[int] = set()
    dropped_data = dropped_definitions = 0
    blanked_fields = blanked_records = 0
    for record in _walk(data, header_size, end):
        name = kept_by_global.get(record.global_num)
        if name is None:
            if record.is_definition:
                dropped_definitions += 1
            else:
                dropped_data += 1
                dropped_globals.add(record.global_num)
        elif record.is_definition:
            _check_blankable(name, record.definition, read[name], record.start)
            body += data[record.start : record.stop]
        else:
            kept_record = bytearray(data[record.start : record.stop])
            changed = _blank(kept_record, record.definition, read[name])
            body += kept_record
            kept[name] += 1
            blanked_fields += changed
            blanked_records += 1 if changed else 0

    header = bytearray(data[:header_size])
    struct.pack_into("<I", header, 4, len(body))
    if header_size == 14 and struct.unpack_from("<H", header, 12)[0]:
        struct.pack_into("<H", header, 12, compute_crc(header, start=0, end=12))
    out = bytes(header) + bytes(body)
    out += struct.pack("<H", compute_crc(out))
    return _Trimmed(
        out, kept, dropped_data, len(dropped_globals), dropped_definitions, blanked_fields, blanked_records
    )


def trim_monitoring(data: bytes) -> bytes:
    """The file with only the three kinds' records, a value only in their read fields, its size and CRCs rewritten."""
    return _trim(data).data


def first_reading_end(data: bytes) -> int:
    """The byte offset just past the first ``monitoring_hr_data`` data record."""
    reading = next(global_num for global_num, name in kept_globals().items() if name == READING_NAME)
    header_size, end = _checked_header(data)
    # The whole file is walked first, so a shape the walk refuses is refused wherever it sits.
    for record in list(_walk(data, header_size, end)):
        if record.global_num == reading and not record.is_definition:
            return record.stop
    raise TrimError(f"no {READING_NAME} data record")


def _refuse(reason: str) -> int:
    print(f"refused: {reason}", file=sys.stderr)
    return 2


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: trim_fit_monitoring.py SRC DST", file=sys.stderr)
        return 2
    src, dst = Path(argv[1]), Path(argv[2])
    # The source's file name is never printed: an export entry's name can carry an account
    # name. A destination under that same name is not named either.
    has_source_name = dst.name.casefold() == src.name.casefold()
    named = "the destination" if has_source_name else dst.name
    destination = "the destination" if has_source_name else f"destination {dst.name}"
    if dst.exists():
        return _refuse(f"{destination} already exists; remove it or choose a new file")
    try:
        source = src.read_bytes()
    except OSError as exc:
        return _refuse(f"the source file cannot be read ({type(exc).__name__})")
    try:
        trimmed = _trim(source)
        read = read_field_numbers()
    except TrimError as exc:
        return _refuse(str(exc))

    # The copy is judged by the decoder the application ships, not by this walk. It is
    # resolved before the destination is written, so a missing decoder leaves no unchecked copy.
    from runcoach_api.ingestion import fit_parser

    try:
        handle = dst.open("xb")
    except OSError as exc:
        # Nothing was created by this call, so nothing is removed.
        return _refuse(f"{destination} cannot be created ({type(exc).__name__})")
    # From here the destination is this call's own file, and it stays only when the check passes.
    refusal: str | None = "the copy was not checked"
    try:
        with handle:
            handle.write(trimmed.data)
        # The copy is judged as it is on disk, not as it was in memory.
        frames = list(fit_parser.decode(dst.read_bytes()))
        names = Counter(frame.name for frame in frames)
        if set(names) - set(KEPT_NAMES) or names != trimmed.kept:
            refusal = "the copy's decoded messages are not the kept records"
        elif values_outside_read_fields(frames, read):
            # A fixed phrase: neither the field nor its value is printed.
            refusal = "the copy holds a value outside the read fields"
        else:
            refusal = None
    except (fit_parser.NotAFitFileError, fit_parser.FitParseFailure, fit_parser.TooManyRecordsError) as exc:
        refusal = f"the copy does not decode strictly ({type(exc).__name__})"
    except Exception as exc:  # noqa: BLE001 -- any error while writing or checking refuses the copy
        # Only the type is printed: an exception's message can quote a field value.
        refusal = f"the copy could not be written and checked ({type(exc).__name__})"
    finally:
        # Also reached by an interrupt or a SystemExit, which are not caught above: the copy
        # goes and the exception carries on.
        if refusal is not None:
            dst.unlink(missing_ok=True)
    if refusal is not None:
        return _refuse(f"{refusal}; it was removed")

    counts = ", ".join(f"{name} {trimmed.kept[name]}" for name in KEPT_NAMES)
    print(
        f"{named}: kept {sum(trimmed.kept.values())} data records ({counts}); "
        f"blanked {trimmed.blanked_fields} fields outside the read fields "
        f"in {trimmed.blanked_records} of those records; "
        f"dropped {trimmed.dropped_data_records} data records of {trimmed.dropped_kinds} other kinds "
        f"and {trimmed.dropped_definitions} definitions; "
        f"{len(source)} bytes -> {len(trimmed.data)} bytes"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
