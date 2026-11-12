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
- **Another profile's folder.** A folder named ``DI-Connect-Uploaded-Files-``
  plus a suffix (``-TEST`` here), at any depth of a path. Every monitoring
  file in or below one is counted and never held: in an inner archive whose
  name in the outer zip has such a folder, under such a folder inside an inner
  archive, or loose under one in the outer zip. Every folder of each name is
  read as written (``\\`` as ``/``), no path is resolved, and letter case
  counts. The other files there are scanned as without the switch, and a
  monitoring file outside every such folder is held.
- **The predicate table.** The first nine rows of ``_PREDICATE_ROWS`` are the
  table of the planning task, written from the reference before the function
  existed, with one row changed by the athlete's ruling ("Skip everything
  below it"). Every row after them was answered from the text of the ruled
  rule at the fix that built it, before the function was changed: some were
  first written alongside the first function and were answered again then,
  the rest are new. They record what the rule does with names no export
  carries.
- **No decode.** The scan reads a held file's ``file_id`` and nothing after
  it: the strict decoder is not called, and no reader is asked for a frame
  past ``file_id``.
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

import fitdecode
import pytest
from fitdecode.utils import compute_crc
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
# Another profile's folder by its name alone, to be put anywhere in a path.
SUFFIXED = "DI-Connect-Uploaded-Files-TEST"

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


def _caret(name: str) -> str:
    """A backslashed entry name with ``^`` for each backslash, to write it under and patch afterwards."""
    return name.replace("\\", "^")


def _with_backslashes(raw: bytes, name: str) -> bytes:
    """``raw`` with the entry written as ``_caret(name)`` renamed to ``name``, backslashes and all.

    ``zipfile`` turns the platform's separator into ``/`` as it writes a name, so on Windows a
    backslash reaches the bytes of an entry name only by patching the raw zip: the local header
    and the central directory each hold the name once, and its length does not change. Where the
    separator is ``/`` the scan then reads the name with its backslashes.
    """
    placeholder = _caret(name).encode()
    assert raw.count(placeholder) == 2
    return raw.replace(placeholder, name.encode())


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
    """A loose FIT file of the outer zip is held at the root and under any folder that is not another profile's.

    The last name carries the suffixed name on the file itself, under no such folder.
    """
    entries = [
        ("root.fit", _monitoring(1)),
        ("DI_CONNECT/DI-Connect-Uploaded-Files/loose.FIT", _monitoring(2)),
        ("DI_CONNECT/Other-Folder/sub/loose.fit", _monitoring(3)),
        (f"DI_CONNECT/{SUFFIXED}.fit", _monitoring(4)),
    ]
    path = _write_zip(tmp_path / "a.zip", entries)
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.non_activity)
    assert _held(scan) == [name for name, _ in entries]
    assert [m.path.read_bytes() for m in scan.monitoring] == [data for _, data in entries]
    assert scan.non_activity == {}


def test_an_archive_under_a_suffixed_folder_is_another_profiles(tmp_path: Path, work_dir: Path) -> None:
    """An archive directly in such a folder is another profile's; the answer reaches no archive or file after it."""
    backslashed = f"DI_CONNECT\\{SUFFIXED}\\Part9.zip"
    raw = _zip(
        [
            (OWN, _zip([("a.fit", _monitoring(1))])),
            (OTHER, _zip([("b.fit", _monitoring(2))])),
            (OWN_2, _zip([("c.fit", _monitoring(3))])),
            (_caret(backslashed), _zip([("d.fit", _monitoring(4))])),
            ("Other-Folder/sub/x.zip", _zip([("e.fit", _monitoring(5))])),
            (f"{SUFFIXED}/x.zip", _zip([("f.fit", _monitoring(6))])),
            ("after.fit", _monitoring(7)),
        ]
    )
    path = tmp_path / "a.zip"
    path.write_bytes(_with_backslashes(raw, backslashed))

    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.non_activity, scan.unreadable_archives)
    # c sits in the athlete's own archive right after another profile's, and is held.
    assert _held(scan) == [f"{OWN}!a.fit", f"{OWN_2}!c.fit", "Other-Folder/sub/x.zip!e.fit", "after.fit"]
    # b (the suffixed folder), d (the same folder, written with backslashes) and f (no folder above it).
    assert scan.non_activity == {"monitoring_b": 3}
    assert scan.fit_files_scanned == 7 and scan.unreadable_archives == []


def test_an_archive_deeper_below_another_profiles_folder_is_another_profiles(tmp_path: Path, work_dir: Path) -> None:
    """One folder deeper, two folders deeper, and with the athlete's own folder name between: all another profile's."""
    path = _write_zip(
        tmp_path / "a.zip",
        [
            (f"DI_CONNECT/{SUFFIXED}/sub/x.zip", _zip([("m.fit", _monitoring(1))])),
            (f"{SUFFIXED}/a/b/x.zip", _zip([("m.fit", _monitoring(2)), ("run.fit", _activity(2020))])),
            (f"{SUFFIXED}/DI-Connect-Uploaded-Files/x.zip", _zip([("m.fit", _monitoring(3))])),
            # As deep, below no such folder: held, so the test cannot pass by holding nothing.
            ("DI_CONNECT/DI-Connect-Uploaded-Files/a/b/x.zip", _zip([("m.fit", _monitoring(4))])),
        ],
    )
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.non_activity, [a.label for a in scan.activities])
    assert _held(scan) == ["DI_CONNECT/DI-Connect-Uploaded-Files/a/b/x.zip!m.fit"]
    assert scan.monitoring[0].path.read_bytes() == _monitoring(4)
    assert scan.non_activity == {"monitoring_b": 3}
    # The activity beside a skipped monitoring file is found as in any archive.
    assert [a.label for a in scan.activities] == [f"{SUFFIXED}/a/b/x.zip!run.fit"]
    assert scan.fit_files_scanned == 5 and scan.failed == [] and scan.unreadable_archives == []
    assert sorted(work_dir.iterdir()) == sorted([scan.monitoring[0].path, scan.activities[0].path])


def test_a_loose_monitoring_file_below_another_profiles_folder_is_counted_and_not_held(
    tmp_path: Path, work_dir: Path
) -> None:
    """A loose file needs no archive around it to be another profile's: the folders of its own name decide."""
    backslashed = f"DI_CONNECT\\{SUFFIXED}\\m.fit"
    raw = _zip(
        [
            (f"{SUFFIXED}/m.fit", _monitoring(1)),
            (f"{SUFFIXED}/sub/m.fit", _monitoring(2)),
            (f"DI_CONNECT/{SUFFIXED}/a/b/m.FIT", _monitoring(3)),
            (_caret(backslashed), _monitoring(4)),
            (f"{SUFFIXED}/run.fit", _activity(2020)),
            # Outside every such folder: held.
            ("outside.fit", _monitoring(5)),
            ("DI_CONNECT/DI-Connect-Uploaded-Files/sub/m.fit", _monitoring(6)),
        ]
    )
    path = tmp_path / "a.zip"
    path.write_bytes(_with_backslashes(raw, backslashed))

    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.non_activity, [a.label for a in scan.activities])
    assert _held(scan) == ["outside.fit", "DI_CONNECT/DI-Connect-Uploaded-Files/sub/m.fit"]
    assert [m.path.read_bytes() for m in scan.monitoring] == [_monitoring(5), _monitoring(6)]
    assert scan.non_activity == {"monitoring_b": 4}
    # A loose activity below the folder is an activity as before.
    assert [a.label for a in scan.activities] == [f"{SUFFIXED}/run.fit"]
    assert scan.fit_files_scanned == 7 and scan.failed == []
    assert len(list(work_dir.iterdir())) == 3

    off = archive.scan(path, _work(tmp_path, "off"))
    assert off.monitoring == [] and off.non_activity == {"monitoring_b": 6}


def test_a_file_below_such_a_folder_inside_an_inner_archive_is_counted_and_not_held(
    tmp_path: Path, work_dir: Path
) -> None:
    """Inside the athlete's own archive the folders of a file's own name decide, file by file.

    The two names of a label are read apart: an archive whose own file name carries the suffixed
    name is no folder, so a file in a plain folder inside it is held.
    """
    backslashed = f"sub\\{SUFFIXED}\\m.fit"
    inner = _with_backslashes(
        _zip(
            [
                (f"{SUFFIXED}/m.fit", _monitoring(1)),
                ("m.fit", _monitoring(2)),
                (f"a/{SUFFIXED}/b/m.fit", _monitoring(3)),
                (_caret(backslashed), _monitoring(4)),
                ("sub/m.fit", _monitoring(5)),
                (f"{SUFFIXED}/run.fit", _activity(2020)),
            ]
        ),
        backslashed,
    )
    named_like_it = f"DI_CONNECT/{SUFFIXED}.zip"
    path = _write_zip(
        tmp_path / "a.zip",
        [
            (OWN, inner),
            (named_like_it, _zip([("sub/m.fit", _monitoring(6))])),
            (OWN_2, _zip([("m.fit", _monitoring(7))])),
        ],
    )

    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.non_activity, [a.label for a in scan.activities])
    assert _held(scan) == [f"{OWN}!m.fit", f"{OWN}!sub/m.fit", f"{named_like_it}!sub/m.fit", f"{OWN_2}!m.fit"]
    assert [m.path.read_bytes() for m in scan.monitoring] == [_monitoring(n) for n in (2, 5, 6, 7)]
    assert scan.non_activity == {"monitoring_b": 3}
    assert [a.label for a in scan.activities] == [f"{OWN}!{SUFFIXED}/run.fit"]
    assert scan.fit_files_scanned == 8 and scan.failed == [] and scan.unreadable_archives == []


# Names Python's ``ZipFile.writestr`` stores as written: nothing collapses "//", "/./" or "/sub/../".
_ODD_SPELLINGS = [f"{SUFFIXED}//x.zip", f"{SUFFIXED}/./x.zip", f"{SUFFIXED}/sub/../x.zip", f"{SUFFIXED}/../x.zip"]


def test_an_oddly_written_path_below_another_profiles_folder_is_counted_and_not_held(
    tmp_path: Path, work_dir: Path
) -> None:
    """No path is resolved: an archive written ``//``, ``/./``, ``/sub/../`` or ``/../`` after the folder is skipped.

    The last spelling climbs back out of the folder; the rule reads the folder's name in the path
    and errs to not reading. The same spellings on a loose file and on a file inside the athlete's
    own archive are skipped too.
    """
    loose = [name.replace("x.zip", "m.fit") for name in _ODD_SPELLINGS]
    entries = [
        *((name, _zip([("m.fit", _monitoring(n))])) for n, name in enumerate(_ODD_SPELLINGS)),
        *((name, _monitoring(10 + n)) for n, name in enumerate(loose)),
        (OWN, _zip([*((name, _monitoring(20 + n)) for n, name in enumerate(loose)), ("m.fit", _monitoring(30))])),
        # The same spellings below no such folder: held.
        ("Other-Folder//x.zip", _zip([("./m.fit", _monitoring(31))])),
        ("Other-Folder/sub/../m.fit", _monitoring(32)),
    ]
    raw = _zip(entries)
    # The premise: the names come back as written, from the outer zip and from the inner one.
    with zipfile.ZipFile(io.BytesIO(raw)) as outer:
        names = outer.namelist()
        inner_names = zipfile.ZipFile(io.BytesIO(outer.read(OWN))).namelist()
    print(names, inner_names)
    assert names == [name for name, _ in entries]
    assert inner_names == [*loose, "m.fit"]

    path = tmp_path / "a.zip"
    path.write_bytes(raw)
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.non_activity)
    assert _held(scan) == [f"{OWN}!m.fit", "Other-Folder//x.zip!./m.fit", "Other-Folder/sub/../m.fit"]
    assert [m.path.read_bytes() for m in scan.monitoring] == [_monitoring(n) for n in (30, 31, 32)]
    assert scan.non_activity == {"monitoring_b": 12}
    assert scan.fit_files_scanned == 15 and scan.failed == [] and scan.unreadable_archives == []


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


# (an entry's name in its zip, in or below another profile's folder)
_PREDICATE_ROWS = [
    # The planning task's table. The ruling changed one row: an archive one folder deeper (the sixth).
    ("DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part4.zip", False),
    ("DI_CONNECT/DI-Connect-Uploaded-Files-TEST/x.zip", True),
    ("DI-Connect-Uploaded-Files-TEST/x.zip", True),
    ("DI_CONNECT\\DI-Connect-Uploaded-Files-TEST\\x.zip", True),
    ("DI-Connect-Uploaded-Files-/x.zip", False),
    ("DI-Connect-Uploaded-Files-TEST/sub/x.zip", True),
    ("x.zip", False),
    ("Other-Folder/x.zip", False),
    ("DI-Connect-Uploaded-Files-TEST.zip", False),
    # Answered from the rule text at the fix. One character after the hyphen is a suffix, whatever it is.
    ("DI-Connect-Uploaded-Files-T/x.zip", True),
    ("DI-Connect-Uploaded-Files- /x.zip", True),
    ("DI-Connect-Uploaded-Files--/x.zip", True),
    # Mixed separators, a leading separator, and the athlete's folder above the suffixed one.
    ("DI_CONNECT/DI-Connect-Uploaded-Files-TEST\\x.zip", True),
    ("DI_CONNECT\\DI-Connect-Uploaded-Files-TEST/x.zip", True),
    ("/DI-Connect-Uploaded-Files-TEST/x.zip", True),
    ("DI-Connect-Uploaded-Files/DI-Connect-Uploaded-Files-TEST/x.zip", True),
    # Any folder of the name, not the last one only: the athlete's folder name below a suffixed one,
    # backslashes, a suffixed folder three levels up, one in the middle, one below a drive letter.
    ("DI-Connect-Uploaded-Files-TEST/DI-Connect-Uploaded-Files/x.zip", True),
    ("DI-Connect-Uploaded-Files-TEST\\sub\\x.zip", True),
    ("DI-Connect-Uploaded-Files-TEST/a/b/c/x.zip", True),
    ("DI_CONNECT/a/DI-Connect-Uploaded-Files-TEST/b/x.zip", True),
    ("C:\\DI-Connect-Uploaded-Files-TEST\\sub\\m.fit", True),
    ("a/b/c/x.zip", False),
    # A folder is a folder whatever its name ends in.
    ("sub/DI-Connect-Uploaded-Files-TEST.zip/x.zip", True),
    # The rule is the same for a FIT file's name as for an archive's.
    ("DI-Connect-Uploaded-Files-TEST/m.fit", True),
    ("DI-Connect-Uploaded-Files-TEST/sub/m.fit", True),
    ("DI-Connect-Uploaded-Files/sub/m.fit", False),
    # Compared as written: case, surrounding text and spaces are not folded away, at any depth.
    ("di-connect-uploaded-files-TEST/x.zip", False),
    ("DI-CONNECT-UPLOADED-FILES-TEST/x.zip", False),
    ("di-connect-uploaded-files-test/sub/x.zip", False),
    ("xDI-Connect-Uploaded-Files-TEST/x.zip", False),
    (" DI-Connect-Uploaded-Files-TEST/x.zip", False),
    ("DI-Connect-Uploaded-Files_TEST/x.zip", False),
    ("DI-Connect-Uploaded-FilesTEST/x.zip", False),
    # One folder in another letter case does not hide the folder below it that matches.
    ("di-connect-uploaded-files-test/DI-Connect-Uploaded-Files-TEST/x.zip", True),
    # No path is resolved. An empty, "." or ".." folder matches nothing itself, and the suffixed
    # folder before it still counts: a name that climbs back out with ".." is below the folder too.
    ("DI-Connect-Uploaded-Files-TEST//x.zip", True),
    ("DI-Connect-Uploaded-Files-TEST/./x.zip", True),
    ("DI-Connect-Uploaded-Files-TEST/sub/../x.zip", True),
    ("DI-Connect-Uploaded-Files-TEST/../x.zip", True),
    ("../DI-Connect-Uploaded-Files-TEST/x.zip", True),
    ("//x.zip", False),
    ("./x.zip", False),
    ("../x.zip", False),
    ("Other-Folder/sub/../x.zip", False),
    # The prefix alone is the athlete's own folder name with a hyphen, wherever it sits.
    ("a/DI-Connect-Uploaded-Files-/b/x.zip", False),
    ("DI-Connect-Uploaded-Files-/DI-Connect-Uploaded-Files/x.zip", False),
    # The last component is the file's own name, never a folder: the only match sits on it.
    ("DI_CONNECT/DI-Connect-Uploaded-Files-TEST.zip", False),
    ("sub/DI-Connect-Uploaded-Files-TEST", False),
    ("a/b/DI-Connect-Uploaded-Files-TEST.fit", False),
    # A name that ends in a separator has an empty last component, and the folder before it counts.
    ("DI-Connect-Uploaded-Files-TEST/", True),
    ("DI-Connect-Uploaded-Files-TEST\\", True),
    ("DI-Connect-Uploaded-Files/", False),
    ("", False),
]


@pytest.mark.parametrize(("name", "expected"), _PREDICATE_ROWS)
def test_the_predicate_reads_every_folder_of_the_name(name: str, expected: bool) -> None:
    """The first nine rows are the planning table, one changed by the ruling; the rest were answered at the fix.

    Each later row's answer follows from the ruled rule's text (a name is below another profile's
    folder when any folder of it, read as written with a backslash as a slash, is the prefix plus
    at least one character), and was written down before the function was changed.
    """
    answer = archive.is_below_other_profile_folder(name)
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


def test_the_scan_calls_the_strict_decoder_no_times(
    tmp_path: Path, work_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A counter on ``fit_parser.decode`` reads 0 after a scan that holds four files the decoder accepts."""
    strict_decode = fit_parser.decode
    calls: list[int] = []

    def counting(raw: bytes):
        calls.append(len(raw))
        return strict_decode(raw)

    monkeypatch.setattr(fit_parser, "decode", counting)
    # The counter counts: the decoder accepts each of these files, so a call would not be refused unseen.
    for n in range(1, 5):
        fit_parser.decode(_monitoring(n))
    assert len(calls) == 4
    calls.clear()

    path = _write_zip(
        tmp_path / "a.zip",
        [
            ("loose.fit", _monitoring(1)),
            (OWN, _zip([("a.fit", _monitoring(2)), ("run.fit", _activity(2020)), ("b.fit", _monitoring(3))])),
            (OTHER, _zip([("theirs.fit", _monitoring(5))])),
            (OWN_2, _zip([("c.fit", _monitoring(4))])),
        ],
    )
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.non_activity, calls)
    assert _held(scan) == ["loose.fit", f"{OWN}!a.fit", f"{OWN}!b.fit", f"{OWN_2}!c.fit"]
    assert scan.non_activity == {"monitoring_b": 1} and len(scan.activities) == 1
    assert calls == []
    # Nor does the module keep the decoder under a name of its own, where the counter would not see a call.
    assert not any(value is strict_decode or value is fit_parser for value in vars(archive).values())


def _with_tail(tail: bytes) -> bytes:
    """``MINIMAL`` with ``tail`` after its ``file_id`` message; the header's size and both CRCs are written again."""
    body = MINIMAL[14:-2] + tail
    header = bytearray(MINIMAL[:14])
    struct.pack_into("<I", header, 4, len(body))
    struct.pack_into("<H", header, 12, compute_crc(header, start=0, end=12))
    data = bytes(header) + body
    return data + struct.pack("<H", compute_crc(data))


_ASKED_FOR_MORE = "(asked for the next frame)"


def _recording_reader(log: list[list[str]]) -> type[fitdecode.FitReader]:
    """A ``FitReader`` that appends, per reader, each frame it yields and each time the caller asks for another."""

    class RecordingReader(fitdecode.FitReader):
        def __iter__(self):
            events: list[str] = []
            log.append(events)
            for frame in super().__iter__():
                events.append(frame.name if isinstance(frame, fitdecode.FitDataMessage) else type(frame).__name__)
                yield frame
                events.append(_ASKED_FOR_MORE)

    return RecordingReader


def test_the_scan_reads_no_record_past_file_id(
    tmp_path: Path, work_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file no reader can walk past its ``file_id`` is held, and no reader is asked for a frame after ``file_id``.

    Two such files, each with its CRCs right so a CRC check is not what refuses it: one carries a
    data record for a local message number nothing defined, the other a ``file_id`` record cut
    short. A third file reads to its end, so a read past ``file_id`` that is swallowed shows too.
    """
    undefined = _with_tail(b"\x05\x00\x00\x00\x00")
    cut_short = _with_tail(b"\x00\x20")
    walkable = _monitoring(1)
    for label, data in (("undefined", undefined), ("cut short", cut_short)):
        assert compute_crc(data) == 0  # a file's CRC over the file with its CRC is 0 when the CRC is right
        with pytest.raises(fitdecode.FitError) as plain, fitdecode.FitReader(io.BytesIO(data)) as reader:
            for _ in reader:
                pass
        with pytest.raises(FitParseFailure) as strict:
            fit_parser.decode(data)
        print(label, "| plain read:", repr(plain.value), "| strict decode:", strict.value)
        assert not isinstance(plain.value, fitdecode.FitCRCError)
        assert "CRC" not in str(plain.value) and "CRC" not in str(strict.value)
        assert archive.screen_file_id(data).file_type == "monitoring_b"
    assert len(fit_parser.decode(walkable)) > 1

    log: list[list[str]] = []
    monkeypatch.setattr(fitdecode, "FitReader", _recording_reader(log))
    path = _write_zip(
        tmp_path / "a.zip",
        [
            ("undefined.fit", undefined),
            ("walkable.fit", walkable),
            (OWN, _zip([("cut_short.fit", cut_short), ("run.fit", _activity(2020))])),
        ],
    )
    scan = archive.scan(path, work_dir, hold_monitoring=True)
    print(_held(scan), scan.failed, scan.non_activity, log)
    assert _held(scan) == ["undefined.fit", "walkable.fit", f"{OWN}!cut_short.fit"]
    assert [m.path.read_bytes() for m in scan.monitoring] == [undefined, walkable, cut_short]
    assert scan.failed == [] and scan.non_activity == {}
    # One reader per FIT file, and each stopped at file_id: the last event is file_id itself, not a
    # request after it and not a later frame.
    assert len(log) == scan.fit_files_scanned == 4
    assert [events[-1] for events in log] == ["file_id"] * 4
    assert all(events.count("file_id") == 1 for events in log)


def test_with_the_switch_off_and_a_progress_callback_no_file_is_held(tmp_path: Path) -> None:
    """A progress callback is not the switch: with it and without ``hold_monitoring`` the scan holds nothing."""
    path = _write_zip(
        tmp_path / "a.zip",
        [("loose.fit", _monitoring(1)), (OWN, _zip([("m.fit", MINIMAL), ("run.fit", _activity(2020))]))],
    )
    for name, kwargs in (("default", {}), ("off", {"hold_monitoring": False})):
        work = _work(tmp_path, name)
        seen: list[int] = []
        scan = archive.scan(path, work, progress=seen.append, **kwargs)
        print(name, scan.monitoring, scan.non_activity, seen, sorted(p.name for p in work.iterdir()))
        assert scan.monitoring == []
        assert scan.non_activity == {"monitoring_b": 2}
        assert seen == [1, 2, 3] and scan.fit_files_scanned == 3
        # Only the activity is written (the inner zip's copy took the first generated name).
        assert sorted(p.name for p in work.iterdir()) == ["000002.fit"]
