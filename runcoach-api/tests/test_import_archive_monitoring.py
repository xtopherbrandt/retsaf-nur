"""``imports.archive.scan(..., hold_monitoring=True)``: monitoring files held for a later decode.

The F036 reference's section 6 ("Another profile's archive", and the first
sentence of "Import"), at reader level: no store is opened and no monitoring
file is decoded here. Every zip is built in the test from
``import_archive.minimal_fit`` and from ``monitoring_fit.monitoring_file``
(hand-built files with made-up serials); no file of the athlete is read.

- **The switch.** Without it a ``monitoring_b`` file is counted under
  ``non_activity`` and nothing is written for it. With it the file is not
  counted: its bytes are written under ``work_dir`` under a generated name from
  the counter the activities use, and it is listed in ``Scan.monitoring`` in
  archive order. It is in ``fit_files_scanned`` and not in
  ``processing_order()``.
- **Another profile's archive.** An inner archive whose parent folder in the
  outer zip is named ``DI-Connect-Uploaded-Files-`` plus a suffix (``-TEST``
  here). Its monitoring files are counted and never held; its other files are
  scanned as without the switch. A loose file and every other archive are read.
- **The predicate table.** The first nine rows of ``_PREDICATE_ROWS`` are the
  table of the planning task, written from the reference before the function
  existed. The rows after them were written alongside the function, during the
  build: they record what the rule as written does with names no export
  carries, and are weaker evidence for that reason.
"""

from __future__ import annotations

import importlib.util
import inspect
import io
import re
import struct
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from runcoach_api.imports import archive
from runcoach_api.ingestion import fit_parser
from runcoach_api.ingestion.exceptions import FitParseFailure


def _support(name: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent / "support" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a dataclass looks its module up by name
    spec.loader.exec_module(module)
    return module


IA = _support("import_archive")
MF = _support("monitoring_fit")

FILE_TYPE_ACTIVITY = 4
FILE_TYPE_MONITORING_B = 32
FILE_TYPE_NIGHT = 68
FIT_EPOCH = datetime(1989, 12, 31, tzinfo=UTC)

# The athlete's own archive folder, and the folder of another profile's archive.
OWN = "DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip"
OWN_2 = "DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part2.zip"
OTHER = "DI_CONNECT/DI-Connect-Uploaded-Files-TEST/UploadedFiles_0-_Part1.zip"

MINIMAL = IA.minimal_fit(FILE_TYPE_MONITORING_B)


def _fit_seconds(year: int) -> int:
    return int((datetime(year, 6, 1, tzinfo=UTC) - FIT_EPOCH).total_seconds())


def _activity(year: int) -> bytes:
    return IA.minimal_fit(FILE_TYPE_ACTIVITY, time_created=_fit_seconds(year))


def _monitoring(n: int, year: int = 2030) -> bytes:
    """A hand-built monitoring file with one reading; ``n`` makes its bytes distinct (a made-up serial)."""
    stamp = datetime(year, 1, 1, 8, tzinfo=UTC)
    return MF.monitoring_file(
        1000 + n,
        1,
        datetime(year, 1, 1, tzinfo=UTC),
        [MF.MonitoringInfo(stamp, datetime(year, 1, 1, tzinfo=UTC)), MF.Reading(stamp, 50 + n, 51)],
    )


def _zip(entries: list[tuple[str, bytes]], **kwargs) -> bytes:
    buffer = io.BytesIO()
    kwargs.setdefault("compression", zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(buffer, "w", **kwargs) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buffer.getvalue()


def _write_zip(path: Path, entries: list[tuple[str, bytes]], **kwargs) -> Path:
    path.write_bytes(_zip(entries, **kwargs))
    return path


def _work(tmp_path: Path, name: str = "work") -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    return _work(tmp_path)


def _held(scan: archive.Scan) -> list[str]:
    return [m.label for m in scan.monitoring]


def test_without_the_switch_a_monitoring_file_is_counted_as_today(tmp_path: Path, work_dir: Path) -> None:
    """The default is off: a monitoring file is ``non_activity`` and nothing is written for it."""
    parameter = inspect.signature(archive.scan).parameters["hold_monitoring"]
    assert parameter.default is False and parameter.kind is inspect.Parameter.KEYWORD_ONLY

    path = _write_zip(
        tmp_path / "a.zip",
        [
            ("loose.fit", MINIMAL),
            (OWN, _zip([("m.fit", _monitoring(1)), ("run.fit", _activity(2020))])),
        ],
    )
    for name, kwargs in (("default", {}), ("off", {"hold_monitoring": False})):
        work = _work(tmp_path, name)
        scan = archive.scan(path, work, **kwargs)
        print(name, scan.non_activity, scan.monitoring, sorted(p.name for p in work.iterdir()))
        assert scan.non_activity == {"monitoring_b": 2}
        assert scan.monitoring == []
        assert [a.label for a in scan.activities] == [f"{OWN}!run.fit"]
        assert scan.fit_files_scanned == 3
        # Only the activity is written (the inner zip's copy took the first generated name).
        assert sorted(p.name for p in work.iterdir()) == ["000002.fit"]


def test_with_the_switch_a_monitoring_file_is_held_and_not_counted(tmp_path: Path, work_dir: Path) -> None:
    path = _write_zip(
        tmp_path / "a.zip",
        [(OWN, _zip([("m.fit", MINIMAL), ("run.fit", _activity(2020)), ("daily.fit", IA.minimal_fit(28))]))],
    )
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(scan.monitoring, scan.non_activity)
    assert _held(scan) == [f"{OWN}!m.fit"]
    held = scan.monitoring[0]
    # Position 0 is the inner zip's own entry.
    assert (held.label, held.position) == (f"{OWN}!m.fit", 1)
    assert held.path.read_bytes() == MINIMAL
    # Not counted: the only non-activity left is the monitoring_daily file.
    assert scan.non_activity == {"monitoring_daily": 1}
    # The activity is found as before, and a held file is not in the processing order.
    assert [a.label for a in scan.activities] == [f"{OWN}!run.fit"]
    assert scan.failed == []
    assert scan.processing_order() == scan.activities
    with pytest.raises(AttributeError):  # frozen
        held.label = "x"  # type: ignore[misc]


def test_a_held_file_is_spilled_under_the_work_dir_with_a_generated_name(tmp_path: Path, work_dir: Path) -> None:
    """One counter names every file written: an activity, a held file and an inner zip's copy each take a number."""
    path = _write_zip(
        tmp_path / "a.zip",
        [
            ("run_a.fit", _activity(2021)),
            ("../../evil.fit", _monitoring(1)),
            (OWN, _zip([("C:\\Users\\x\\m.fit", _monitoring(2)), ("run_b.fit", _activity(2020))])),
            ("after.fit", _monitoring(3)),
        ],
    )
    before = {str(p) for p in tmp_path.rglob("*")}
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    names = [(m.label.replace("\\", "/"), m.path.name) for m in scan.monitoring]
    print(names, sorted(p.name for p in work_dir.iterdir()))

    # 000001 run_a, 000002 the first held file, 000003 the inner zip's copy (deleted), 000004 and
    # 000005 its two files, 000006 the last held file.
    assert names == [
        ("../../evil.fit", "000002.fit"),
        (f"{OWN}!C:/Users/x/m.fit", "000004.fit"),
        ("after.fit", "000006.fit"),
    ]
    assert {a.label: a.path.name for a in scan.activities} == {
        "run_a.fit": "000001.fit",
        f"{OWN}!run_b.fit": "000005.fit",
    }
    for held in scan.monitoring:
        assert held.path.parent == work_dir
        assert re.fullmatch(r"\d{6}\.fit", held.path.name)
    # Nothing but the activities and the held files is left, and nothing is written outside work_dir.
    written = sorted(work_dir.iterdir())
    assert written == sorted([*(a.path for a in scan.activities), *(m.path for m in scan.monitoring)])
    assert {str(p) for p in tmp_path.rglob("*")} - before == {str(p) for p in written}


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_the_held_bytes_equal_the_entry(tmp_path: Path, work_dir: Path, compression: int) -> None:
    files = {
        "loose.fit": MINIMAL,
        f"{OWN}!reading.fit": _monitoring(1),
        f"{OWN}!other_kind.fit": MF.monitoring_file(
            1002, 1, None, [MF.Reading(1_200_000_000, None, 60)], other_at=0, one_local_number=True
        ),
        f"{OWN}!no_serial.fit": MF.monitoring_file(None, 1, None, []),
    }
    inner = _zip([(label.split("!")[1], data) for label, data in files.items() if "!" in label], compression=compression)
    path = _write_zip(tmp_path / "a.zip", [("loose.fit", files["loose.fit"]), (OWN, inner)], compression=compression)
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print([(m.label, m.path.stat().st_size) for m in scan.monitoring])
    assert len(set(files.values())) == len(files)
    assert {m.label: m.path.read_bytes() for m in scan.monitoring} == files
    assert len(scan.monitoring) == len(files)


def test_held_files_keep_archive_order(tmp_path: Path, work_dir: Path) -> None:
    """Archive order, not ``time_created`` and not label order; the activities are still sorted by time."""
    path = _write_zip(
        tmp_path / "a.zip",
        [
            ("z_2031.fit", _monitoring(1, 2031)),
            ("run_2022.fit", _activity(2022)),
            (OWN, _zip([("y_2019.fit", _monitoring(2, 2019)), ("run_2018.fit", _activity(2018))])),
            ("a_2025.fit", _monitoring(3, 2025)),
            (OWN_2, _zip([("m_2012.fit", _monitoring(4, 2012)), ("b_2040.fit", _monitoring(5, 2040))])),
            ("run_2010.fit", _activity(2010)),
        ],
    )
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    held = [(m.label, m.position) for m in scan.monitoring]
    print(held)
    # Positions count every non-directory entry visited; an inner zip's own entry takes one.
    assert held == [
        ("z_2031.fit", 0),
        (f"{OWN}!y_2019.fit", 3),
        ("a_2025.fit", 5),
        (f"{OWN_2}!m_2012.fit", 7),
        (f"{OWN_2}!b_2040.fit", 8),
    ]
    assert [a.label for a in scan.activities] == ["run_2010.fit", f"{OWN}!run_2018.fit", "run_2022.fit"]
    assert scan.processing_order() == scan.activities


def test_fit_files_scanned_counts_held_files(tmp_path: Path) -> None:
    path = _write_zip(
        tmp_path / "a.zip",
        [
            ("m1.fit", _monitoring(1)),
            ("run.fit", _activity(2020)),
            (OWN, _zip([("m2.fit", MINIMAL), ("settings.fit", IA.minimal_fit(2))])),
            (OTHER, _zip([("m3.fit", _monitoring(3))])),
            ("notes.json", b"{}"),
        ],
    )
    results = {}
    for hold in (False, True):
        seen: list[int] = []
        scan = archive.scan(path, _work(tmp_path, f"work_{hold}"), progress=seen.append, hold_monitoring=hold)
        print(hold, scan.fit_files_scanned, seen, _held(scan))
        results[hold] = (scan.fit_files_scanned, seen)
    assert results[True] == (5, [1, 2, 3, 4, 5])
    assert results[False] == results[True]


def test_a_loose_monitoring_file_is_held(tmp_path: Path, work_dir: Path) -> None:
    """A loose FIT file of the outer zip is read wherever it sits: the folder rule is about inner archives."""
    entries = [
        ("root.fit", _monitoring(1)),
        ("DI_CONNECT/DI-Connect-Uploaded-Files/loose.FIT", _monitoring(2)),
        ("DI_CONNECT/DI-Connect-Uploaded-Files-TEST/loose.fit", _monitoring(3)),
    ]
    path = _write_zip(tmp_path / "a.zip", entries)
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.non_activity)
    assert _held(scan) == [name for name, _ in entries]
    assert [m.path.read_bytes() for m in scan.monitoring] == [data for _, data in entries]
    assert scan.non_activity == {}


def test_an_archive_under_a_suffixed_folder_is_another_profiles(tmp_path: Path, work_dir: Path) -> None:
    """The answer is per inner archive: it does not reach the archive after it, a loose file, or a path inside one."""
    # Written with a placeholder and patched in the raw zip, so the name holds backslashes on Windows too
    # (zipfile turns the platform's separator into "/" as it writes a name).
    backslashed = "DI_CONNECT\\DI-Connect-Uploaded-Files-TEST\\Part9.zip"
    placeholder = backslashed.replace("\\", "^")
    raw = _zip(
        [
            (OWN, _zip([("a.fit", _monitoring(1))])),
            (OTHER, _zip([("b.fit", _monitoring(2))])),
            (OWN_2, _zip([("DI-Connect-Uploaded-Files-TEST/c.fit", _monitoring(3))])),
            (placeholder, _zip([("d.fit", _monitoring(4))])),
            ("DI-Connect-Uploaded-Files-TEST/sub/x.zip", _zip([("e.fit", _monitoring(5))])),
            ("DI-Connect-Uploaded-Files-TEST/x.zip", _zip([("f.fit", _monitoring(6))])),
            ("after.fit", _monitoring(7)),
        ]
    )
    assert raw.count(placeholder.encode()) == 2  # the local header and the central directory
    path = tmp_path / "a.zip"
    path.write_bytes(raw.replace(placeholder.encode(), backslashed.encode()))

    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.non_activity, scan.unreadable_archives)
    assert _held(scan) == [
        f"{OWN}!a.fit",
        f"{OWN_2}!DI-Connect-Uploaded-Files-TEST/c.fit",
        "DI-Connect-Uploaded-Files-TEST/sub/x.zip!e.fit",
        "after.fit",
    ]
    # b (the suffixed folder), d (the same folder, written with backslashes) and f (no folder above it).
    assert scan.non_activity == {"monitoring_b": 3}
    assert scan.fit_files_scanned == 7 and scan.unreadable_archives == []


def test_another_profiles_monitoring_files_are_counted_and_not_held(tmp_path: Path, work_dir: Path) -> None:
    path = _write_zip(
        tmp_path / "a.zip",
        [(OTHER, _zip([("empty.fit", MINIMAL), ("reading.fit", _monitoring(1)), ("sub/reading.FIT", _monitoring(2))]))],
    )
    seen: list[int] = []
    scan = archive.scan(path, work_dir, progress=seen.append, hold_monitoring=True)
    print(scan.non_activity, scan.monitoring, list(work_dir.iterdir()))
    assert scan.non_activity == {"monitoring_b": 3}
    assert scan.monitoring == []
    assert scan.fit_files_scanned == 3 and seen == [1, 2, 3]
    # Nothing of the archive is left on disk: no held file, and its copy is deleted.
    assert list(work_dir.iterdir()) == []


def _summary(scan: archive.Scan) -> dict:
    return {
        "activities": [(a.label, a.kind, a.time_created, a.position, a.path.name) for a in scan.activities],
        "bytes": [a.path.read_bytes() for a in scan.activities],
        "failed": [(f.label, f.status, f.detail, f.position) for f in scan.failed],
        "non_activity": scan.non_activity,
        "not_fit": scan.not_fit,
        "unreadable": [(u.label, u.reason) for u in scan.unreadable_archives],
        "scanned": scan.fit_files_scanned,
        "order": [item.label for item in scan.processing_order()],
    }


def test_another_profiles_other_files_are_scanned_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Activities, nights, other types and failures of another profile's archive: the switch changes nothing."""
    monkeypatch.setattr(archive, "FIT_ENTRY_CAP", 200)
    night = IA.minimal_fit(FILE_TYPE_NIGHT, time_created=_fit_seconds(2024))
    inner = _zip(
        [
            ("run_2021.fit", _activity(2021)),
            ("monitoring.fit", _monitoring(1)),
            ("night.fit", night),
            ("run_2019.fit", _activity(2019)),
            ("daily.fit", IA.minimal_fit(28)),
            ("private.fit", IA.minimal_fit(44)),
            ("garbage.fit", b"not a fit file"),
            ("big.fit", MINIMAL + b"\x00" * 200),
            ("notes.json", b"{}"),
            ("nested.zip", _zip([("in.fit", _activity(2000))])),
        ]
    )
    path = _write_zip(tmp_path / "a.zip", [(OTHER, inner)])
    on = archive.scan(path, _work(tmp_path, "on"), hold_monitoring=True)
    off = archive.scan(path, _work(tmp_path, "off"))
    summary = _summary(on)
    print(summary)

    assert on.monitoring == [] and off.monitoring == []
    assert summary == _summary(off)
    assert [(label.split("!")[1], kind) for label, kind, *_ in summary["activities"]] == [
        ("run_2019.fit", "activity"),
        ("run_2021.fit", "activity"),
        ("night.fit", "night"),
    ]
    assert summary["bytes"] == [_activity(2019), _activity(2021), night]
    assert summary["non_activity"] == {"monitoring_b": 1, "monitoring_daily": 1, "44": 1}
    assert summary["not_fit"] == {"json": 1, "zip": 1}
    assert [(label.split("!")[1], status) for label, status, *_ in summary["failed"]] == [
        ("garbage.fit", None),
        ("big.fit", 413),
    ]
    assert summary["scanned"] == 8 and summary["unreadable"] == []


# (the inner archive's name in the outer zip, another profile's)
_PREDICATE_ROWS = [
    # The planning task's table.
    ("DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part4.zip", False),
    ("DI_CONNECT/DI-Connect-Uploaded-Files-TEST/x.zip", True),
    ("DI-Connect-Uploaded-Files-TEST/x.zip", True),
    ("DI_CONNECT\\DI-Connect-Uploaded-Files-TEST\\x.zip", True),
    ("DI-Connect-Uploaded-Files-/x.zip", False),
    ("DI-Connect-Uploaded-Files-TEST/sub/x.zip", False),
    ("x.zip", False),
    ("Other-Folder/x.zip", False),
    ("DI-Connect-Uploaded-Files-TEST.zip", False),
    # Written during the build. One character after the hyphen is a suffix, whatever it is.
    ("DI-Connect-Uploaded-Files-T/x.zip", True),
    ("DI-Connect-Uploaded-Files- /x.zip", True),
    ("DI-Connect-Uploaded-Files--/x.zip", True),
    # Mixed separators, a leading separator, and the athlete's folder above the suffixed one.
    ("DI_CONNECT/DI-Connect-Uploaded-Files-TEST\\x.zip", True),
    ("DI_CONNECT\\DI-Connect-Uploaded-Files-TEST/x.zip", True),
    ("/DI-Connect-Uploaded-Files-TEST/x.zip", True),
    ("DI-Connect-Uploaded-Files/DI-Connect-Uploaded-Files-TEST/x.zip", True),
    # The parent is the athlete's folder, under a suffixed one.
    ("DI-Connect-Uploaded-Files-TEST/DI-Connect-Uploaded-Files/x.zip", False),
    ("DI-Connect-Uploaded-Files-TEST\\sub\\x.zip", False),
    # Compared as written: case, surrounding text and spaces are not folded away.
    ("di-connect-uploaded-files-TEST/x.zip", False),
    ("DI-CONNECT-UPLOADED-FILES-TEST/x.zip", False),
    ("xDI-Connect-Uploaded-Files-TEST/x.zip", False),
    (" DI-Connect-Uploaded-Files-TEST/x.zip", False),
    ("DI-Connect-Uploaded-Files_TEST/x.zip", False),
    ("DI-Connect-Uploaded-FilesTEST/x.zip", False),
    # No path is resolved: an empty, "." or ".." last folder is that folder's name, and matches nothing.
    ("DI-Connect-Uploaded-Files-TEST//x.zip", False),
    ("DI-Connect-Uploaded-Files-TEST/./x.zip", False),
    ("DI-Connect-Uploaded-Files-TEST/sub/../x.zip", False),
    # The suffix sits on the file's own name, or there is no name at all.
    ("DI_CONNECT/DI-Connect-Uploaded-Files-TEST.zip", False),
    ("", False),
]


@pytest.mark.parametrize(("name", "expected"), _PREDICATE_ROWS)
def test_the_predicate_reads_the_parent_folder_name_only(name: str, expected: bool) -> None:
    answer = archive.is_other_profile_archive(name)
    print(repr(name), answer)
    assert answer is expected


def test_a_monitoring_file_over_the_entry_cap_is_failed_as_today(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file at the cap is held; one byte over it is a 413 ``failed`` candidate, held or counted by neither run."""
    cap = len(MINIMAL)
    monkeypatch.setattr(archive, "FIT_ENTRY_CAP", cap)
    over = MINIMAL + b"\x00"
    path = _write_zip(tmp_path / "a.zip", [("over.fit", over), (OWN, _zip([("at.fit", MINIMAL), ("over.fit", over)]))])
    expected_failed = [
        ("over.fit", 413, f"upload exceeds {cap} byte limit", 0),
        (f"{OWN}!over.fit", 413, f"upload exceeds {cap} byte limit", 3),
    ]

    on = archive.scan(path, _work(tmp_path, "on"), hold_monitoring=True)
    print(on.failed, _held(on), on.non_activity)
    assert [(f.label, f.status, f.detail, f.position) for f in on.failed] == expected_failed
    assert _held(on) == [f"{OWN}!at.fit"]
    assert on.non_activity == {}
    assert sorted((tmp_path / "on").iterdir()) == [on.monitoring[0].path]
    assert on.processing_order() == on.failed

    off = archive.scan(path, _work(tmp_path, "off"))
    assert [(f.label, f.status, f.detail, f.position) for f in off.failed] == expected_failed
    assert off.monitoring == [] and off.non_activity == {"monitoring_b": 1}


def _encrypt_flag(data: bytes, name: bytes) -> bytes:
    """Set general-purpose bit 0 (encrypted) on one entry in both headers, as a password-protected zip carries."""
    out = bytearray(data)
    for signature, flag_offset, length_offset, name_offset in ((b"PK\x03\x04", 6, 26, 30), (b"PK\x01\x02", 8, 28, 46)):
        start = 0
        while (at := out.find(signature, start)) >= 0:
            length = struct.unpack_from("<H", out, at + length_offset)[0]
            if bytes(out[at + name_offset : at + name_offset + length]) == name:
                flags = struct.unpack_from("<H", out, at + flag_offset)[0]
                struct.pack_into("<H", out, at + flag_offset, flags | 0x1)
            start = at + 4
    return bytes(out)


def test_an_encrypted_or_unreadable_monitoring_entry_is_failed_as_today(tmp_path: Path, work_dir: Path) -> None:
    """Neither entry's bytes can be read, so neither can be screened: each is ``failed``, with or without the switch."""
    broken = _monitoring(2)
    raw = _zip(
        [("locked.fit", _monitoring(1)), ("broken.fit", broken), ("open.fit", _monitoring(3))],
        compression=zipfile.ZIP_STORED,
    )
    assert raw.count(broken) == 1
    # One stored byte changed: the entry's CRC no longer matches and the read raises.
    raw = raw.replace(broken, broken[:-1] + bytes([broken[-1] ^ 0xFF]))
    path = tmp_path / "a.zip"
    path.write_bytes(_encrypt_flag(raw, b"locked.fit"))

    on = archive.scan(path, work_dir, hold_monitoring=True)
    print(on.failed, _held(on))
    assert [(f.label, f.status) for f in on.failed] == [("locked.fit", None), ("broken.fit", None)]
    assert "encrypted" in on.failed[0].detail and "could not be read" in on.failed[1].detail
    assert _held(on) == ["open.fit"] and on.non_activity == {}

    off = archive.scan(path, _work(tmp_path, "off"))
    assert [(f.label, f.status, f.detail) for f in off.failed] == [(f.label, f.status, f.detail) for f in on.failed]
    assert off.monitoring == [] and off.non_activity == {"monitoring_b": 1}


def test_other_non_activity_types_are_counted_with_or_without_the_switch(tmp_path: Path) -> None:
    """Only ``monitoring_b`` is held: ``monitoring_a``, ``monitoring_daily`` and the rest stay counted."""
    types = {2: "settings", 9: "weight", 15: "monitoring_a", 28: "monitoring_daily", 34: "segment", 44: "44"}
    entries = [(f"type_{number}.fit", IA.minimal_fit(number)) for number in types]
    path = _write_zip(tmp_path / "a.zip", [*entries[:3], (OWN, _zip(entries[3:]))])
    expected = {name: 1 for name in types.values()}
    for hold in (False, True):
        work = _work(tmp_path, f"work_{hold}")
        scan = archive.scan(path, work, hold_monitoring=hold)
        print(hold, scan.non_activity, scan.monitoring)
        assert scan.non_activity == expected
        assert scan.monitoring == []
        assert scan.activities == [] and scan.failed == []
        assert list(work.iterdir()) == []


def test_the_scan_decodes_no_monitoring_file(tmp_path: Path, work_dir: Path) -> None:
    """A monitoring file the strict decoder refuses is held all the same: the scan reads its ``file_id`` only."""
    refused = MINIMAL[:-2] + bytes(byte ^ 0xFF for byte in MINIMAL[-2:])
    with pytest.raises(FitParseFailure) as raised:
        fit_parser.decode(refused)
    print("strict decode:", raised.value)
    assert "CRC" in str(raised.value)
    assert archive.screen_file_id(refused).file_type == "monitoring_b"

    path = _write_zip(tmp_path / "a.zip", [("loose.fit", refused), (OWN, _zip([("inner.fit", refused)]))])
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.failed, scan.non_activity)
    assert _held(scan) == ["loose.fit", f"{OWN}!inner.fit"]
    assert [m.path.read_bytes() for m in scan.monitoring] == [refused, refused]
    assert scan.failed == [] and scan.non_activity == {}
