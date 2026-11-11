"""Trim a watch's all-day (monitoring) FIT file to the three kinds of message a daily resting-HR reading needs.

    uv run --package runcoach-api python -I runcoach-api/tests/support/trim_fit_monitoring.py SRC DST

Writes DST from SRC. This is how a monitoring fixture is made from one of the
athlete's own files: the original stays outside the repository, because an
all-day file holds minute-by-minute health data no test needs.

**What is kept.** The file header and every definition and data record whose
global message is ``file_id``, ``monitoring_info`` or ``monitoring_hr_data``
(``KEPT_NAMES``; the global numbers are looked up by name in the decoder
library's profile). Every other record is dropped, definition and data alike.

**How.** A byte-level walk, not a re-encode: a kept record's bytes are the
source's own, in the source's order. The walk keeps the current definition
for each local message number, because the files redefine local numbers
repeatedly: a data record belongs to whatever definition its local number
has at that point of the file. The header's data size is rewritten for the
shorter data, the trailing file CRC is recomputed with
``fitdecode.utils.compute_crc``, and so is the CRC of a 14-byte header that
carries one (a header CRC of zero means "none" and stays zero). Nothing else
moves, so a file that already holds only the three kinds comes back byte for
byte.

The walk refuses (``TrimError``; exit 2 from the command line, naming the
reason) what it cannot check: a source whose file CRC or header CRC does not
match (so a corrupted original is never laundered into a CRC-valid copy), a
compressed-timestamp record header, a definition with developer fields, a
data size that disagrees with the header, a data record whose local number
has no definition, and a record that runs past the data.

``first_reading_end`` gives the byte offset just past the first
``monitoring_hr_data`` data record, under the same checks: ``data[:offset]``
is the file truncated after its first resting-HR message.

The command line also refuses (exit 2) a destination that already exists
(the source included) and one it cannot create; a file it did not create is
never removed. It resolves the shipped strict decoder
(``runcoach_api.ingestion.fit_parser.decode``) before it writes, so a
decoder that cannot be imported stops it with nothing written. After
writing, it decodes the destination with that decoder and checks that only
the three kinds remain, in the counts the walk kept.

A copy that did not pass that check is not left on disk, whatever stopped
it: a copy the decoder rejects, a copy whose decoded messages are not the
kept records, and any other exception while the copy is written or checked
are each a refusal (exit 2) that names the exception's type and not its
message, after the copy is removed. An interrupt removes the copy and
carries on up. A removal that itself fails is not caught: that error
surfaces as a traceback, and the copy is still there.

It prints record counts and byte sizes only, never a field value, and never
the source file's name, because an export entry's name can carry an account
name: the source is "the source file", and a destination that has the
source's own file name (in any letter case) is "the destination". An error
it does not catch (a decoder that cannot be imported, a removal that fails)
is printed by Python as a traceback, which can show the destination's path
as it was given.
"""

from __future__ import annotations

import struct
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from fitdecode import profile
from fitdecode.utils import compute_crc

#: The kinds of message a trimmed copy keeps.
KEPT_NAMES: tuple[str, ...] = ("file_id", "monitoring_info", "monitoring_hr_data")
READING_NAME = "monitoring_hr_data"


class TrimError(Exception):
    """The file holds a shape this walk cannot check."""


def kept_globals() -> dict[int, str]:
    """Global message number -> name, for the kinds kept, from the decoder library's profile."""
    by_name = {mesg_type.name: global_num for global_num, mesg_type in profile.MESSAGE_TYPES.items()}
    missing = [name for name in KEPT_NAMES if name not in by_name]
    if missing:
        raise TrimError(f"the decoder's profile does not name {', '.join(missing)}")
    return {by_name[name]: name for name in KEPT_NAMES}


@dataclass(frozen=True)
class _Record:
    start: int
    stop: int
    is_definition: bool
    global_num: int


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

    # local number -> (global number, data size in bytes)
    definitions: dict[int, tuple[int, int]] = {}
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
            size = sum(data[pos + 3 * i + 1] for i in range(n_fields))
            pos += 3 * n_fields
            definitions[local] = (global_num, size)
            yield _Record(start, pos, True, global_num)
            continue
        if local not in definitions:
            raise TrimError(f"data record at offset {start} has no definition for local number {local}")
        global_num, size = definitions[local]
        need(pos, size, "data record")
        pos += size
        yield _Record(start, pos, False, global_num)


@dataclass(frozen=True)
class _Trimmed:
    data: bytes
    #: data records kept, by kind name
    kept: Counter
    dropped_data_records: int
    dropped_kinds: int
    dropped_definitions: int


def _trim(data: bytes) -> _Trimmed:
    kept_by_global = kept_globals()
    header_size, end = _checked_header(data)
    body = bytearray()
    kept: Counter = Counter()
    dropped_globals: set[int] = set()
    dropped_data = dropped_definitions = 0
    for record in _walk(data, header_size, end):
        name = kept_by_global.get(record.global_num)
        if name is not None:
            body += data[record.start : record.stop]
            if not record.is_definition:
                kept[name] += 1
        elif record.is_definition:
            dropped_definitions += 1
        else:
            dropped_data += 1
            dropped_globals.add(record.global_num)

    header = bytearray(data[:header_size])
    struct.pack_into("<I", header, 4, len(body))
    if header_size == 14 and struct.unpack_from("<H", header, 12)[0]:
        struct.pack_into("<H", header, 12, compute_crc(header, start=0, end=12))
    out = bytes(header) + bytes(body)
    out += struct.pack("<H", compute_crc(out))
    return _Trimmed(out, kept, dropped_data, len(dropped_globals), dropped_definitions)


def trim_monitoring(data: bytes) -> bytes:
    """The file with every record but the three kinds' removed, its size and CRCs rewritten."""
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
        names = Counter(frame.name for frame in fit_parser.decode(dst.read_bytes()))
        if set(names) - set(KEPT_NAMES) or names != trimmed.kept:
            refusal = "the copy's decoded messages are not the kept records"
        else:
            refusal = None
    except (fit_parser.NotAFitFileError, fit_parser.FitParseFailure, fit_parser.TooManyRecordsError) as exc:
        refusal = f"the copy does not decode strictly ({type(exc).__name__})"
    except Exception as exc:  # noqa: BLE001 -- any error while writing or checking refuses the copy
        # Only the type is printed: an exception's message can quote a field value.
        refusal = f"the copy could not be written and checked ({type(exc).__name__})"
    finally:
        # Also reached by an interrupt, which is not caught above: the copy goes and the interrupt carries on.
        if refusal is not None:
            dst.unlink(missing_ok=True)
    if refusal is not None:
        return _refuse(f"{refusal}; it was removed")

    counts = ", ".join(f"{name} {trimmed.kept[name]}" for name in KEPT_NAMES)
    print(
        f"{named}: kept {sum(trimmed.kept.values())} data records ({counts}); "
        f"dropped {trimmed.dropped_data_records} data records of {trimmed.dropped_kinds} other kinds "
        f"and {trimmed.dropped_definitions} definitions; "
        f"{len(source)} bytes -> {len(trimmed.data)} bytes"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
