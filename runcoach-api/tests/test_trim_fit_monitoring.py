"""``tests/support/trim_fit_monitoring.py`` and ``tests/support/monitoring_fit.py``.

The trim script is how a monitoring fixture is made from one of the athlete's
own all-day files, which stay outside the repository, so its own behaviour is
the only evidence of how such a copy is written. These tests run it on files the
builder writes, in memory or in ``tmp_path``; no committed fixture is read or
written.

- **The trim.** A built file with a fourth kind of message trims to
  ``file_id``, ``monitoring_info`` and ``monitoring_hr_data``; the kept
  messages equal the source's field by field; the record bytes kept are the
  source's own (located by this file's walk, not the script's); a local
  message number that is redefined is followed; the copy decodes with the
  shipped strict decoder under a 14-byte and a 12-byte header; a second trim
  changes nothing.
- **Refusals.** A file CRC that does not match, a compressed-timestamp record
  header, a definition with developer fields, a size that disagrees with the
  header, a data record with no definition and a truncated record are each a
  ``TrimError``, never a bare ``struct.error`` or ``IndexError``.
- **The command line.** It prints counts and sizes and no field value, under
  ``python -I`` as well, and refuses a destination that exists or cannot be
  created. Its check after writing is driven down each failing branch: a copy
  that still holds a fourth kind, one whose counts differ, one the strict
  decoder rejects, and a check or a write that ends in any other exception
  each leave no destination on disk. A decoder that cannot be imported stops
  it before anything is written. No path prints the source file's name.
- **The builder.** It writes what it was asked, in the order asked; an absent
  serial, ``time_created``, stamp or figure decodes as ``None``; a raw stamp
  below ``0x10000000`` decodes as an integer.
- **The cut.** ``first_reading_end`` is the offset just past the first
  resting-HR data record: the file cut there no longer decodes.

Every serial, stamp and figure here is made up for the test.
"""

from __future__ import annotations

import importlib.util
import re
import struct
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fitdecode import profile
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

KEPT = ("file_id", "monitoring_info", "monitoring_hr_data")
GLOBAL = {m.name: g for g, m in profile.MESSAGE_TYPES.items()}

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

    It shares nothing with the script's and handles only what the builder
    writes (little-endian definitions, no developer fields).
    """
    end = data[0] + struct.unpack_from("<I", data, 4)[0]
    pos = data[0]
    definitions: dict[int, tuple[int, int]] = {}
    out = []
    while pos < end:
        head = data[pos]
        local = head & 0x0F
        if head & 0x40:
            global_num = struct.unpack_from("<H", data, pos + 3)[0]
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
    # The records kept are the source's own bytes, in the source's order.
    kept_globals = {GLOBAL[name] for name in KEPT}
    assert _body(trimmed) == b"".join(raw for _, _, g, raw in _records(source) if g in kept_globals)
    dropped = [g for _, _, g, _ in _records(source) if g not in kept_globals]
    assert dropped == [GLOBAL["monitoring"]] * 2, "the fourth kind's definition and its data record"


def test_the_kept_messages_equal_the_sources_field_by_field():
    source = _file(other_at=2)
    kept_in_source = [message for message in _fields(source) if message[0] in KEPT]
    assert len(kept_in_source) == 4 and len(_fields(source)) == 5

    assert _fields(trim.trim_monitoring(source)) == kept_in_source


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
    # A file that holds only the three kinds comes back byte for byte.
    plain = _file()
    assert trim.trim_monitoring(plain) == plain
    assert once == plain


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
    for stamp in (CREATED, INFO_UTC, INFO_LOCAL, DAYTIME, CLOSING):
        raw = built.fit_seconds(stamp)
        assert _absent(text, raw), "a raw stamp is printed"
        assert _absent(text, int(stamp.timestamp())), "a stamp is printed as Unix seconds"
        for rendering in (stamp.isoformat(), str(stamp), stamp.strftime("%Y-%m-%d"), stamp.strftime("%H:%M:%S")):
            assert rendering not in text, "a stamp is printed"
    assert "2031" not in text


def test_main_prints_no_field_value(tmp_path, capsys):
    source = _file(other_at=1)
    src, dst = tmp_path / "source.fit", tmp_path / "copy.fit"
    src.write_bytes(source)

    assert trim.main(["trim_fit_monitoring.py", str(src), str(dst)]) == 0

    assert dst.read_bytes() == trim.trim_monitoring(source)
    assert src.read_bytes() == source
    captured = capsys.readouterr()
    printed = captured.out + captured.err
    # Counts and sizes are printed: 4 data records kept, 1 dropped, both byte sizes.
    assert _absent(printed, len(source)) is False and _absent(printed, len(dst.read_bytes())) is False
    assert "monitoring_hr_data 2" in printed
    # 4 data records kept (1, 1, 2); 1 data record of 1 other kind and 1 definition dropped.
    allowed = frozenset({4, 1, 2, len(source), len(dst.read_bytes())})
    _values_absent(printed, counts_and_sizes=allowed)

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
# ``main`` judges the copy it wrote with the shipped strict decoder. A real
# trim never fails that check, so each test below makes the trim step hand
# ``main`` something else (the builder's bytes, never a mock of the decoder's
# verdict) or makes the decoder raise, and asserts the copy is gone.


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
