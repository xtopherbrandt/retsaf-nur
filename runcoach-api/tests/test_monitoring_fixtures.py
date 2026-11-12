"""The trimmed all-day (monitoring) fixtures under ``tests/fixtures/monitoring/``.

Each file is a trimmed copy of one of the athlete's own all-day files, made by
``tests/support/trim_fit_monitoring.py``: it holds only ``file_id``,
``monitoring_info`` and ``monitoring_hr_data`` messages, and inside them a
value only in the ten fields the feature reads (``READ``). Every other field of
a kept message is still defined, and carries its base type's no-value marker.
The originals hold minute-by-minute health data and stay outside the
repository, which is public (F036 ruling R8; the fixture table of the F036
reference, section 8).

This module is the guard on the directory and on its provenance rows, the
table headed ``file | kind | source | watch | shows`` in
``tests/fixtures/README.md``:

- the directory holds the fourteen named files and nothing else;
- every file decodes with the shipped strict decoder
  (``runcoach_api.ingestion.fit_parser.decode``, CRC checked) and holds no
  message but the three kinds, so a file copied untrimmed fails here;
- every file has its pinned counts of the three kinds (``COUNTS``);
- no field of any message holds a value unless it is one of the ten read
  fields, so a copy trimmed to the three kinds with its other fields left as
  the watch wrote them fails here, and the failure names the file, the kind
  and the field's name, never its value;
- every read field still holds a value in every message, but for the one
  field ``NO_VALUE_EXPECTED`` names, so a copy blanked too far fails here;
- every file has exactly one row, of kind ``real all-day file (trimmed)``;
- a row's ``source`` is ``PartN <entry number>`` and equals ``SOURCES``, a
  literal copy of the reference's table kept in this file. An export entry's
  full name carries an account name, so no cell may hold one: this file never
  spells an account name either, it checks the shape (no ``.fit``, no entry
  number after an underscore);
- a row's ``watch`` equals the product the decoded ``file_id`` names.

The planted-file tests copy the directory to ``tmp_path``, write a file there
with the hand-built writer (``tests/support/monitoring_fit.py``) and drive the
same check functions, so a green run shows each check can fire. The two checks
that read every message of a kind are also driven with two messages of a kind,
the fault in the later one only and then in the earlier one only, so a check
that judged one message of each kind would fail here. Every value in a planted
file is made up.

Fields are compared by field definition number, not by name: the decoder
presents ``file_id`` field 2 of a Garmin file under its subfield name
``garmin_product``, and a field number the profile does not name as
``unknown_N``. ``READ`` is typed here from the reference's section 8 and is not
imported from the trim script, so the script and this guard do not share one
list. What "holds a value" means is the script's own ``holds_a_value`` (a raw
and a decoded value that are each ``None`` or an array of nothing but ``None``
is no value; a zero is one), the one name this module takes from it; that
function's cases are pinned in ``tests/test_trim_fit_monitoring.py``.

What each file's readings are is not pinned here: the reading rule's own tests
pin them. A test here prints names, counts and README cells, never a decoded
field value other than the product name.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
import sys
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fitdecode import profile
from runcoach_api.ingestion import fit_parser

TESTS = Path(__file__).parent
FIXTURES = TESTS / "fixtures"
MONITORING = FIXTURES / "monitoring"
README = FIXTURES / "README.md"
SUPPORT = TESTS / "support"

KEPT = ("file_id", "monitoring_info", "monitoring_hr_data")
KIND = "real all-day file (trimmed)"
COLUMNS = ("file", "kind", "source", "watch", "shows")
WATCHES = frozenset({"fr235", "fr945_lte", "vivo_active", "hrm_pro_plus"})
SOURCE_CELL = re.compile(r"Part[4578] [0-9]+")

#: fixture -> (``monitoring_info``, ``monitoring_hr_data``) data messages. Each has one ``file_id``.
COUNTS: dict[str, tuple[int, int]] = {
    "rhr_fr235_settled": (1, 2),
    "rhr_fr235_daytime": (1, 2),
    "rhr_fr945_settled": (1, 2),
    "rhr_two_watches_fr945": (1, 2),
    "rhr_two_watches_fr235": (1, 2),
    "rhr_fr235_daytime_only": (1, 2),
    "rhr_fr945_same_day_settled": (1, 2),
    "rhr_two_closings_first": (1, 2),
    "rhr_two_closings_second": (2, 2),
    "rhr_zone_change": (2, 2),
    "rhr_odd_clock": (1, 1),
    "rhr_no_day_value": (1, 2),
    "rhr_last_day_not_final": (1, 2),
    "rhr_strap_no_reading": (1, 0),
}

#: fixture -> the source cell, copied from the F036 reference section 8 table (Shipyard data
#: dir), never from the README: the upload archive part and the entry's number.
SOURCES: dict[str, str] = {
    "rhr_fr235_settled": "Part5 95657619589",
    "rhr_fr235_daytime": "Part5 95572082669",
    "rhr_fr945_settled": "Part8 492061311906",
    "rhr_two_watches_fr945": "Part5 167470404495",
    "rhr_two_watches_fr235": "Part5 167470428839",
    "rhr_fr235_daytime_only": "Part5 168561307202",
    "rhr_fr945_same_day_settled": "Part5 168601503990",
    "rhr_two_closings_first": "Part7 333556165937",
    "rhr_two_closings_second": "Part7 333710842157",
    "rhr_zone_change": "Part5 103198971126",
    "rhr_odd_clock": "Part4 31305200057",
    "rhr_no_day_value": "Part4 5491076426",
    "rhr_last_day_not_final": "Part8 492115413427",
    "rhr_strap_no_reading": "Part7 364015024560",
}

#: kind -> field definition number -> the profile's name for it: the ten fields the feature
#: reads, typed here from the F036 reference section 8 and not imported from the trim script.
#: A fixture may hold a value in these fields and in no other.
READ: dict[str, dict[int, str]] = {
    "file_id": {0: "type", 1: "manufacturer", 2: "product", 3: "serial_number", 4: "time_created"},
    "monitoring_info": {253: "timestamp", 0: "local_timestamp"},
    "monitoring_hr_data": {253: "timestamp", 0: "resting_heart_rate", 1: "current_day_resting_heart_rate"},
}

#: (fixture, kind, field number) of the read fields that hold no value, in every message of that
#: kind in that file. It is what the fixture is for: the watch wrote no day's-own figure.
NO_VALUE_EXPECTED = frozenset({("rhr_no_day_value", "monitoring_hr_data", 1)})


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


built = _load("monitoring_fit")
#: What "holds a value" means, from the trim script: the one name taken from it.
holds_a_value = _load("trim_fit_monitoring").holds_a_value

# Made-up values for the planted files.
PLANTED_SERIAL = 2718281828
PLANTED_PRODUCT = 2431
PLANTED_CREATED = datetime(2031, 3, 4, 5, 6, 7, tzinfo=UTC)
PLANTED_MESSAGES = (
    built.MonitoringInfo(datetime(2031, 3, 4, 9, 0, 0, tzinfo=UTC), datetime(2031, 3, 4, 2, 0, 0, tzinfo=UTC)),
    built.Reading(datetime(2031, 3, 4, 10, 0, 0, tzinfo=UTC), 47, 46),
)
# A second message of each kind, for a planted file that holds two of a kind.
PLANTED_LATER_MESSAGES = (
    built.MonitoringInfo(datetime(2031, 3, 5, 9, 0, 0, tzinfo=UTC), datetime(2031, 3, 5, 2, 0, 0, tzinfo=UTC)),
    built.Reading(datetime(2031, 3, 5, 10, 0, 0, tzinfo=UTC), 49, 48),
)


# --- the check functions: each takes the directory, so a planted copy can be judged ---


def directory_problems(directory: Path) -> list[str]:
    """Every entry that is not one of the fourteen named files, and every named file that is absent.

    Names are compared exactly, so ``X.FIT`` is named on every platform.
    """
    expected = {f"{stem}.fit" for stem in COUNTS}
    present = {entry.name for entry in directory.iterdir() if entry.is_file()}
    problems = [f"{entry.name}: not a file" for entry in sorted(directory.iterdir()) if not entry.is_file()]
    problems += [f"{name}: not one of the fourteen named fixtures" for name in sorted(present - expected)]
    problems += [f"{name}: missing" for name in sorted(expected - present)]
    return problems


def decoded_names(path: Path) -> Counter:
    """Data messages by kind name, from the shipped strict decoder."""
    return Counter(frame.name for frame in fit_parser.decode(path.read_bytes()))


def kind_problems(directory: Path) -> list[str]:
    """Every file that does not decode strictly, or holds a message outside the three kinds."""
    problems = []
    for path in sorted(entry for entry in directory.iterdir() if entry.is_file()):
        try:
            names = decoded_names(path)
        except (fit_parser.NotAFitFileError, fit_parser.FitParseFailure, fit_parser.TooManyRecordsError) as exc:
            # Only the type is named: a decoder's message can quote a field value.
            problems.append(f"{path.name}: does not decode strictly ({type(exc).__name__})")
            continue
        other = sorted(set(names) - set(KEPT))
        if other:
            problems.append(f"{path.name}: holds {other} beside the three kinds")
    return problems


def count_problems(directory: Path) -> list[str]:
    """Every named file whose counts of the three kinds are not the pinned ones."""
    problems = []
    for stem, (infos, readings) in COUNTS.items():
        names = decoded_names(directory / f"{stem}.fit")
        got = tuple(names[kind] for kind in KEPT)
        if got != (1, infos, readings):
            problems.append(f"{stem}.fit: {dict(zip(KEPT, got))}, pinned {dict(zip(KEPT, (1, infos, readings)))}")
    return problems


_DECODE_REFUSALS = (fit_parser.NotAFitFileError, fit_parser.FitParseFailure, fit_parser.TooManyRecordsError)


def unread_value_problems(directory: Path) -> list[str]:
    """Every field that holds a value and is not a read field of its kind, once per file, kind and field.

    A field is known by its definition number. The problem names the file, the kind and the
    field's name as the decoder gives it (``unknown_N`` for a number the profile does not
    name), never the value. A kind outside ``READ`` has no read field: every value in it counts.
    """
    problems: list[str] = []
    for path in sorted(entry for entry in directory.iterdir() if entry.is_file()):
        try:
            frames = fit_parser.decode(path.read_bytes())
        except _DECODE_REFUSALS as exc:
            problems.append(f"{path.name}: does not decode strictly ({type(exc).__name__})")
            continue
        for frame in frames:
            read = READ.get(frame.name, {})
            for field in frame.fields:
                if field.def_num in read or not holds_a_value(field):
                    continue
                problem = f"{path.name}: {frame.name} holds a value in {field.name}, which the feature does not read"
                if problem not in problems:
                    problems.append(problem)
    return problems


def read_value_problems(directory: Path) -> list[str]:
    """Every read field that is absent from a message or holds no value in it, but for ``NO_VALUE_EXPECTED``,
    and every field ``NO_VALUE_EXPECTED`` names that does hold one. Names only, never a value."""
    problems: list[str] = []
    for stem in COUNTS:
        for frame in fit_parser.decode((directory / f"{stem}.fit").read_bytes()):
            fields = {field.def_num: field for field in frame.fields}
            for number, name in READ.get(frame.name, {}).items():
                holds = number in fields and holds_a_value(fields[number])
                expected = (stem, frame.name, number) not in NO_VALUE_EXPECTED
                if holds and not expected:
                    problem = f"{stem}.fit: {frame.name} holds a value in {name}, pinned as holding none"
                elif expected and not holds:
                    problem = f"{stem}.fit: {frame.name} holds no value in {name}, which the feature reads"
                else:
                    continue
                if problem not in problems:
                    problems.append(problem)
    return problems


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def monitoring_rows(text: str) -> list[dict[str, str]]:
    """The rows of the one README table whose header is ``COLUMNS``, in file order."""
    lines = text.splitlines()
    for at, line in enumerate(lines):
        if line.lstrip().startswith("|") and tuple(_cells(line)) == COLUMNS:
            break
    else:
        raise AssertionError(f"{README.name} has no table with the header {COLUMNS}")
    rows = []
    for line in lines[at + 2:]:
        if not line.lstrip().startswith("|"):
            break
        cells = _cells(line)
        assert len(cells) == len(COLUMNS), f"{README.name}: row has {len(cells)} cells: {line!r}"
        rows.append(dict(zip(COLUMNS, cells)))
    return rows


def _readme_rows() -> list[dict[str, str]]:
    return monitoring_rows(README.read_text(encoding="utf-8"))


def _row_file(stem: str) -> str:
    """A fixture's ``file`` cell: its path under the fixture directory without ``.fit``."""
    return f"{MONITORING.name}/{stem}"


def row_problems(directory: Path, rows: list[dict[str, str]]) -> list[str]:
    """Every file without exactly one row of the trimmed kind, and every row whose file is absent."""
    stems = sorted(entry.name.removesuffix(".fit") for entry in directory.iterdir() if entry.is_file())
    named = Counter(row["file"] for row in rows)
    problems = []
    for stem in stems:
        file = _row_file(stem)
        if named[file] == 0:
            problems.append(f"{file}: no provenance row in {README.name}")
        elif named[file] > 1:
            problems.append(f"{file}: {named[file]} provenance rows in {README.name}")
    for row in rows:
        if row["file"] not in {_row_file(stem) for stem in stems}:
            problems.append(f"{row['file']}: the row's file is missing")
        if row["kind"] != KIND:
            problems.append(f"{row['file']}: kind says {row['kind']!r}, not {KIND!r}")
    return problems


def _rows_by_stem() -> dict[str, dict[str, str]]:
    rows = _readme_rows()
    assert row_problems(MONITORING, rows) == []
    return {stem: next(row for row in rows if row["file"] == _row_file(stem)) for stem in COUNTS}


# --- the committed directory ---


def test_the_directory_holds_exactly_the_fourteen_named_fixtures() -> None:
    assert MONITORING.is_dir(), f"{MONITORING} does not exist"
    entries = sorted(entry.name for entry in MONITORING.iterdir())
    print(f"[slice compared] entries {entries}; named {sorted(f'{stem}.fit' for stem in COUNTS)}")
    assert len(COUNTS) == 14
    problems = directory_problems(MONITORING)
    assert problems == [], problems


def test_each_fixture_decodes_strictly_and_holds_only_the_three_kinds() -> None:
    files = sorted(entry for entry in MONITORING.iterdir() if entry.is_file())
    assert len(files) == 14, [path.name for path in files]
    for path in files:
        print(f"[slice compared] {path.name}: kinds {sorted(decoded_names(path))}; allowed {sorted(KEPT)}")
    problems = kind_problems(MONITORING)
    assert problems == [], problems


def test_each_fixture_has_its_message_counts() -> None:
    for stem, (infos, readings) in COUNTS.items():
        names = decoded_names(MONITORING / f"{stem}.fit")
        print(f"[slice compared] {stem}.fit: {dict(names)}; pinned file_id 1, "
              f"monitoring_info {infos}, monitoring_hr_data {readings}")
    problems = count_problems(MONITORING)
    assert problems == [], problems


def test_the_read_fields_are_ten_and_their_numbers_are_the_profiles() -> None:
    """Each number in ``READ`` is the FIT profile's number for the name beside it."""
    by_name = {message.name: message for message in profile.MESSAGE_TYPES.values()}
    assert tuple(READ) == KEPT
    assert sum(len(fields) for fields in READ.values()) == 10
    for kind, fields in READ.items():
        in_profile = {number: by_name[kind].fields[number].name for number in fields}
        print(f"[slice compared] {kind}: typed {fields}; profile {in_profile}")
        assert in_profile == fields


def test_each_fixture_holds_a_value_only_in_a_field_the_feature_reads() -> None:
    """Every field of every message of every fixture: a value only in one of the ten read fields."""
    files = sorted(entry for entry in MONITORING.iterdir() if entry.is_file())
    assert len(files) == 14, [path.name for path in files]
    compared = 0
    for path in files:
        for frame in fit_parser.decode(path.read_bytes()):
            with_value = [field.name for field in frame.fields if holds_a_value(field)]
            without = [field.name for field in frame.fields if not holds_a_value(field)]
            compared += len(frame.fields)
            print(f"[slice compared] {path.name} {frame.name}: with a value {with_value}; without {without}; "
                  f"read {sorted(READ[frame.name].values())}")
    # Not vacuous: the fixtures do define fields outside the read ones, and those hold no value.
    assert compared > 10 * len(files), compared
    problems = unread_value_problems(MONITORING)
    assert problems == [], problems


def test_each_fixture_still_holds_a_value_in_every_field_the_feature_reads() -> None:
    """Blanking took nothing the feature reads: each read field holds a value in each message,
    but for the day's-own figure of the one file whose watch wrote none."""
    for stem in COUNTS:
        frames = fit_parser.decode((MONITORING / f"{stem}.fit").read_bytes())
        held = sorted({f"{frame.name}.{READ[frame.name][field.def_num]}" for frame in frames
                       for field in frame.fields if field.def_num in READ[frame.name] and holds_a_value(field)})
        print(f"[slice compared] {stem}.fit: read fields with a value {held}")
    assert {stem for stem, _, _ in NO_VALUE_EXPECTED} <= set(COUNTS)
    problems = read_value_problems(MONITORING)
    assert problems == [], problems


def test_each_fixture_has_one_trimmed_all_day_provenance_row() -> None:
    rows = _readme_rows()
    print(f"[slice compared] rows {[(row['file'], row['kind']) for row in rows]}; "
          f"on disk {sorted(entry.name for entry in MONITORING.iterdir())}")
    assert len(rows) == 14, [row["file"] for row in rows]
    problems = row_problems(MONITORING, rows)
    assert problems == [], problems
    assert all(row["shows"] for row in rows), "a row does not say what its file shows"


def test_a_row_names_its_part_and_entry_number_and_no_account() -> None:
    """The source is the part and the entry's number. An entry's full name is never written:
    it carries an account name."""
    rows = _rows_by_stem()
    problems = []
    for stem, row in rows.items():
        source = row["source"]
        print(f"[slice compared] {stem}: source cell {source!r}; reference {SOURCES[stem]!r}")
        if SOURCE_CELL.fullmatch(source) is None:
            problems.append(f"{stem}: source {source!r} is not 'PartN <entry number>'")
            continue
        if source != SOURCES[stem]:
            problems.append(f"{stem}: source says {source!r} but the reference row says {SOURCES[stem]!r}")
        number = source.split(" ")[1]
        for column, cell in row.items():
            if ".fit" in cell.lower() or f"_{number}" in cell:
                problems.append(f"{stem}: the {column} cell holds an entry's file name")
            if column != "source" and number in cell:
                problems.append(f"{stem}: the {column} cell repeats the entry number")
    assert problems == [], problems
    assert len(set(SOURCES.values())) == 14


def test_a_row_watch_equals_the_decoded_product() -> None:
    rows = _rows_by_stem()
    problems = []
    for stem, row in rows.items():
        file_ids = [frame for frame in fit_parser.decode((MONITORING / f"{stem}.fit").read_bytes())
                    if frame.name == "file_id"]
        assert len(file_ids) == 1, f"{stem}.fit: {len(file_ids)} file_id messages"
        product = file_ids[0].get_value("product", fallback=None)
        print(f"[slice compared] {stem}: watch cell {row['watch']!r}; decoded product {product!r}")
        if row["watch"] not in WATCHES:
            problems.append(f"{stem}: watch {row['watch']!r} is not one of {sorted(WATCHES)}")
        if row["watch"] != product:
            problems.append(f"{stem}: watch says {row['watch']!r} but the decoded product is {product!r}")
    assert problems == [], problems


# --- the checks' failing branches, on a copy of the directory with one planted file ---


def _copy_with(tmp_path: Path, name: str, data: bytes) -> Path:
    copy = tmp_path / MONITORING.name
    shutil.copytree(MONITORING, copy)
    (copy / name).write_bytes(data)
    return copy


def test_a_planted_file_with_a_fourth_kind_is_named(tmp_path: Path) -> None:
    """A file that still holds a ``monitoring`` message (an untrimmed copy would) is named."""
    planted = built.monitoring_file(PLANTED_SERIAL, PLANTED_PRODUCT, PLANTED_CREATED, PLANTED_MESSAGES, other_at=1)
    assert Counter(frame.name for frame in fit_parser.decode(planted))[built.OTHER_KIND] == 1
    copy = _copy_with(tmp_path, "planted_fourth_kind.fit", planted)
    problems = kind_problems(copy)
    print(f"[slice compared] kind problems {problems}")
    assert problems == [f"planted_fourth_kind.fit: holds ['{built.OTHER_KIND}'] beside the three kinds"]
    assert "planted_fourth_kind.fit: not one of the fourteen named fixtures" in directory_problems(copy)


def test_a_planted_file_with_a_value_in_another_field_is_named(tmp_path: Path) -> None:
    """A file of the three kinds whose other fields were left with values is named, field by field:
    a field the profile names, an array, an array with one element that is not the marker, and a
    field number the profile does not name. A field that carries only the marker is not named."""
    extra = built.Extra
    info, reading = PLANTED_MESSAGES
    planted = built.monitoring_file(
        PLANTED_SERIAL,
        PLANTED_PRODUCT,
        PLANTED_CREATED,
        (
            built.MonitoringInfo(info.timestamp, info.local_timestamp, extras=(
                extra(5, 0x84, (1650,)),  # resting_metabolic_rate, a field the profile names
                extra(3, 0x84, (40001, 50002, 60003)),  # cycles_to_distance, an array
                extra(7, 0x02, (201,)),  # a number the profile does not name
                extra(4, 0x84, (0xFFFF, 7)),  # cycles_to_calories, one element the marker and one not
                extra(1, 0x00, (0xFF, 0xFF, 0xFF)),  # activity_type, nothing but the marker
            )),
            built.Reading(reading.timestamp, reading.day_bpm, reading.week_avg_bpm, extras=(
                extra(2, 0x83, (-321,)),  # a number the profile does not name
            )),
        ),
        file_id_extras=(extra(5, 0x84, (4321,)),),  # number, a field the profile names
    )
    copy = _copy_with(tmp_path, "planted_unread_values.fit", planted)
    # The three kinds only, so the kinds check alone would pass it.
    assert [problem for problem in kind_problems(copy) if "planted" in problem] == []

    problems = unread_value_problems(copy)
    print(f"[slice compared] unread value problems {problems}")
    assert sorted(problems) == sorted(
        f"planted_unread_values.fit: {kind} holds a value in {name}, which the feature does not read"
        for kind, name in (
            ("file_id", "number"),
            ("monitoring_info", "resting_metabolic_rate"),
            ("monitoring_info", "cycles_to_distance"),
            ("monitoring_info", "unknown_7"),
            ("monitoring_info", "cycles_to_calories"),
            ("monitoring_hr_data", "unknown_2"),
        )
    )
    # No made-up value reaches a problem line.
    for number in ("1650", "40001", "50002", "60003", "201", "4321", "321"):
        assert all(number not in problem for problem in problems)


def _values_by_message(data: bytes) -> list[tuple[str, list[str], list[str]]]:
    """Per message in file order: its kind, the read fields that hold a value in it (``READ``'s
    names) and the other fields that do (the decoder's names). Names only."""
    out = []
    for frame in fit_parser.decode(data):
        read = READ[frame.name]
        held = [field for field in frame.fields if holds_a_value(field)]
        out.append((
            frame.name,
            sorted(read[field.def_num] for field in held if field.def_num in read),
            sorted(field.name for field in held if field.def_num not in read),
        ))
    return out


_ALL_READ = {kind: sorted(fields.values()) for kind, fields in READ.items()}


@pytest.mark.parametrize("holder", [1, 0], ids=["the-later-of-two", "the-earlier-of-two"])
def test_a_planted_file_with_a_value_in_one_message_of_a_kind_only_is_named(holder: int, tmp_path: Path) -> None:
    """Two ``monitoring_info`` messages and two readings, and a value outside the read fields in one
    message of each kind only: the later one, then the earlier one. The other message of the kind
    is clean (the ``monitoring_info`` defines the same fields and carries their markers, the reading
    defines no field beyond the read ones), so a check that judged one message of each kind would
    pass one of the two files. Each field with a value is named, and nothing else is."""
    extra = built.Extra
    info_values = (
        extra(5, 0x84, (1650,)),  # resting_metabolic_rate, a field the profile names
        extra(3, 0x84, (0xFFFF, 50002, 0xFFFF)),  # cycles_to_distance, one element that is not the marker
        extra(7, 0x02, (0xFF,)),  # a number the profile does not name, the marker: never named
    )
    info_markers = (
        extra(5, 0x84, (0xFFFF,)),
        extra(3, 0x84, (0xFFFF, 0xFFFF, 0xFFFF)),
        extra(7, 0x02, (0xFF,)),
    )
    reading_values = (extra(2, 0x83, (-321,)),)  # a number the profile does not name

    def pair(messages: tuple, with_values: bool) -> tuple:
        info, reading = messages
        return (
            replace(info, extras=info_values if with_values else info_markers),
            replace(reading, extras=reading_values if with_values else ()),
        )

    planted = built.monitoring_file(
        PLANTED_SERIAL,
        PLANTED_PRODUCT,
        PLANTED_CREATED,
        pair(PLANTED_MESSAGES, holder == 0) + pair(PLANTED_LATER_MESSAGES, holder == 1),
    )

    # The premise, read back from the planted bytes: only one message of each kind holds a value
    # outside the read fields, and the clean monitoring_info still defines those fields.
    by_message = _values_by_message(planted)
    print(f"[slice compared] values by message {by_message}")
    with_values = [
        ("monitoring_info", _ALL_READ["monitoring_info"], ["cycles_to_distance", "resting_metabolic_rate"]),
        ("monitoring_hr_data", _ALL_READ["monitoring_hr_data"], ["unknown_2"]),
    ]
    clean = [
        ("monitoring_info", _ALL_READ["monitoring_info"], []),
        ("monitoring_hr_data", _ALL_READ["monitoring_hr_data"], []),
    ]
    assert by_message == [("file_id", _ALL_READ["file_id"], [])] + (
        clean + with_values if holder == 1 else with_values + clean
    )
    infos = [frame for frame in fit_parser.decode(planted) if frame.name == "monitoring_info"]
    assert all({3, 5, 7} <= {field.def_num for field in frame.fields} for frame in infos)

    name = "planted_one_message_holds_values.fit"
    copy = _copy_with(tmp_path, name, planted)
    # The three kinds only, so the kinds check alone would pass it.
    assert [problem for problem in kind_problems(copy) if "planted" in problem] == []

    problems = unread_value_problems(copy)
    print(f"[slice compared] unread value problems {problems}")
    assert sorted(problems) == sorted(
        f"{name}: {kind} holds a value in {field}, which the feature does not read"
        for kind, field in (
            ("monitoring_info", "resting_metabolic_rate"),
            ("monitoring_info", "cycles_to_distance"),
            ("monitoring_hr_data", "unknown_2"),
        )
    )
    # No made-up value reaches a problem line.
    for number in ("1650", "50002", "321"):
        assert all(number not in problem for problem in problems)


def test_a_planted_file_with_a_read_field_blanked_is_named(tmp_path: Path) -> None:
    """A fixture's place taken by a file with no serial number and no day's-own figure is named."""
    info, reading = PLANTED_MESSAGES
    planted = built.monitoring_file(
        None, PLANTED_PRODUCT, PLANTED_CREATED, (info, built.Reading(reading.timestamp, None, reading.week_avg_bpm)))
    copy = _copy_with(tmp_path, "rhr_fr235_settled.fit", planted)
    problems = read_value_problems(copy)
    print(f"[slice compared] read value problems {problems}")
    assert problems == [
        "rhr_fr235_settled.fit: file_id holds no value in serial_number, which the feature reads",
        "rhr_fr235_settled.fit: monitoring_hr_data holds no value in current_day_resting_heart_rate, "
        "which the feature reads",
    ]
    # The other way round: the one file pinned as holding no day's-own figure, given one.
    filled = built.monitoring_file(PLANTED_SERIAL, PLANTED_PRODUCT, PLANTED_CREATED, PLANTED_MESSAGES)
    copy = _copy_with(tmp_path / "filled", "rhr_no_day_value.fit", filled)
    assert read_value_problems(copy) == [
        "rhr_no_day_value.fit: monitoring_hr_data holds a value in current_day_resting_heart_rate, "
        "pinned as holding none"
    ]


@pytest.mark.parametrize("blanked", [1, 0], ids=["the-later-of-two", "the-earlier-of-two"])
def test_a_planted_file_with_a_read_field_blanked_in_one_message_of_a_kind_only_is_named(
    blanked: int, tmp_path: Path
) -> None:
    """A fixture's place taken by a file with two ``monitoring_info`` messages and two readings. One
    message of each kind holds a value in every read field; the other ``monitoring_info`` has no
    ``local_timestamp`` and the other reading no day's-own figure. Both are named, whether the
    blanked message is the later or the earlier of its kind, and nothing else is."""
    stem = "rhr_zone_change"
    # The fixture whose place is taken is pinned with two messages of each kind, as the planted file has.
    assert COUNTS[stem] == (2, 2)
    assert not {key for key in NO_VALUE_EXPECTED if key[0] == stem}
    messages: list = []
    for at, (info, reading) in enumerate((PLANTED_MESSAGES, PLANTED_LATER_MESSAGES)):
        if at == blanked:
            info, reading = replace(info, local_timestamp=None), replace(reading, day_bpm=None)
        messages += [info, reading]
    planted = built.monitoring_file(PLANTED_SERIAL, PLANTED_PRODUCT, PLANTED_CREATED, messages)

    # The premise, read back from the planted bytes: one message of each kind holds every read
    # field and the other lacks one, and no message holds a value outside the read fields.
    by_message = _values_by_message(planted)
    print(f"[slice compared] values by message {by_message}")
    full = [
        ("monitoring_info", _ALL_READ["monitoring_info"], []),
        ("monitoring_hr_data", _ALL_READ["monitoring_hr_data"], []),
    ]
    lacking = [
        ("monitoring_info", ["timestamp"], []),
        ("monitoring_hr_data", ["resting_heart_rate", "timestamp"], []),
    ]
    assert by_message == [("file_id", _ALL_READ["file_id"], [])] + (
        full + lacking if blanked == 1 else lacking + full
    )

    copy = _copy_with(tmp_path, f"{stem}.fit", planted)
    # The other checks on a file's messages pass it: the kinds, the counts, no value in another field.
    assert kind_problems(copy) == [] and count_problems(copy) == [] and unread_value_problems(copy) == []

    problems = read_value_problems(copy)
    print(f"[slice compared] read value problems {problems}")
    assert sorted(problems) == sorted([
        f"{stem}.fit: monitoring_info holds no value in local_timestamp, which the feature reads",
        f"{stem}.fit: monitoring_hr_data holds no value in current_day_resting_heart_rate, which the feature reads",
    ])


@pytest.mark.parametrize("filled", [1, 0], ids=["the-later-of-two", "the-earlier-of-two"])
def test_a_planted_file_with_a_value_pinned_as_none_in_one_reading_only_is_named(
    filled: int, tmp_path: Path
) -> None:
    """``NO_VALUE_EXPECTED`` pins no day's-own figure in every reading of one file. Its place taken by
    a file of two readings where one holds none, as pinned, and the other holds one: named as
    holding a value where none is pinned, whether that reading is the later or the earlier, and
    nothing else is."""
    stem = "rhr_no_day_value"
    assert (stem, "monitoring_hr_data", 1) in NO_VALUE_EXPECTED
    assert READ["monitoring_hr_data"][1] == "current_day_resting_heart_rate"
    # The fixture is pinned with two readings, as the planted file has.
    assert COUNTS[stem] == (1, 2)
    info = PLANTED_MESSAGES[0]
    readings = [
        reading if at == filled else replace(reading, day_bpm=None)
        for at, reading in enumerate((PLANTED_MESSAGES[1], PLANTED_LATER_MESSAGES[1]))
    ]
    planted = built.monitoring_file(PLANTED_SERIAL, PLANTED_PRODUCT, PLANTED_CREATED, (info, *readings))

    # The premise, read back from the planted bytes: one reading holds no day's-own figure, as
    # the file is pinned, and the other holds one.
    by_message = _values_by_message(planted)
    print(f"[slice compared] values by message {by_message}")
    as_pinned = ("monitoring_hr_data", ["resting_heart_rate", "timestamp"], [])
    with_a_figure = ("monitoring_hr_data", _ALL_READ["monitoring_hr_data"], [])
    assert by_message == [
        ("file_id", _ALL_READ["file_id"], []),
        ("monitoring_info", _ALL_READ["monitoring_info"], []),
        *((as_pinned, with_a_figure) if filled == 1 else (with_a_figure, as_pinned)),
    ]

    copy = _copy_with(tmp_path, f"{stem}.fit", planted)
    assert kind_problems(copy) == [] and count_problems(copy) == [] and unread_value_problems(copy) == []

    problems = read_value_problems(copy)
    print(f"[slice compared] read value problems {problems}")
    assert problems == [
        f"{stem}.fit: monitoring_hr_data holds a value in current_day_resting_heart_rate, pinned as holding none"
    ]


def test_a_planted_file_without_a_row_is_named(tmp_path: Path) -> None:
    """A file of the three kinds only, added without a README row, is named."""
    planted = built.monitoring_file(PLANTED_SERIAL, PLANTED_PRODUCT, PLANTED_CREATED, PLANTED_MESSAGES)
    copy = _copy_with(tmp_path, "planted_no_row.fit", planted)
    assert kind_problems(copy) == []
    problems = row_problems(copy, _readme_rows())
    print(f"[slice compared] row problems {problems}")
    assert problems == [f"{MONITORING.name}/planted_no_row: no provenance row in {README.name}"]
