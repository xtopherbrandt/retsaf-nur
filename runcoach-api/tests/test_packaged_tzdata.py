"""The packaged ``tzdata`` is the only zone database the API reads, on every platform.

British Columbia stayed on UTC-7 after 2026-11-01. A Linux host's system database
(``/usr/share/zoneinfo``) can predate that change, and Python's ``zoneinfo`` reads the
directories on ``TZPATH`` before the ``tzdata`` package, so the same code gave UTC-8 on
Linux and UTC-7 on Windows. Importing ``runcoach_api`` empties the search path, which
leaves the package as the only source.

The Windows venv's ``TZPATH`` is already empty, so an in-process offset check is green
there whatever the package does. The first test simulates the Linux case on any host: a
forged database on ``PYTHONTZPATH`` whose ``America/Vancouver`` is fixed UTC-8, read by a
fresh interpreter that imports the package first.
"""

from __future__ import annotations

import importlib.metadata
import importlib.resources
import os
import subprocess
import sys
import tomllib
import zoneinfo
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import runcoach_api
from runcoach_api import config

VANCOUVER = "America/Vancouver"
PACKAGE_ROOT = Path(runcoach_api.__file__).resolve().parents[2]


def _forged_database(root: Path) -> Path:
    """A zone directory whose ``America/Vancouver`` holds the bytes of fixed UTC-8."""
    gmt_plus_8 = importlib.resources.files("tzdata.zoneinfo").joinpath("Etc", "GMT+8").read_bytes()
    (root / "America").mkdir(parents=True)
    (root / "America" / "Vancouver").write_bytes(gmt_plus_8)
    return root


def _offset_in_fresh_interpreter(tzpath: str, package: str) -> tuple[str, str]:
    """Import ``package`` in a new interpreter with ``PYTHONTZPATH`` set; return TZPATH and the offset."""
    code = (
        f"import {package}, zoneinfo, datetime\n"
        "z = zoneinfo.ZoneInfo('America/Vancouver')\n"
        "print(repr(zoneinfo.TZPATH))\n"
        "print(datetime.datetime(2026, 11, 15, 12, 0, tzinfo=z).utcoffset())\n"
    )
    env = dict(os.environ, PYTHONTZPATH=tzpath)
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    tzpath_line, offset_line = done.stdout.strip().splitlines()
    return tzpath_line, offset_line


def _offset(year: int, month: int, day: int) -> timedelta | None:
    return datetime(year, month, day, 12, 0, tzinfo=zoneinfo.ZoneInfo(VANCOUVER)).utcoffset()


def test_a_system_zone_database_on_tzpath_is_not_read(tmp_path: Path) -> None:
    forged = _forged_database(tmp_path / "tz")
    # The forged file is a real UTC-8 zone: without the package's reset it would be read.
    assert zoneinfo.ZoneInfo.no_cache("Etc/GMT+8").utcoffset(datetime(2026, 11, 15)) == timedelta(hours=-8)
    tzpath, offset = _offset_in_fresh_interpreter(os.pathsep.join([str(forged.resolve())]), "runcoach_api")
    assert tzpath == "()"
    assert offset == "-1 day, 17:00:00"  # UTC-7


def test_a_zone_built_from_the_system_database_before_the_import_is_not_reused_after_it(tmp_path: Path) -> None:
    # The import empties the search path and clears the zone cache: a zone built from the forged
    # system database before it must not be what ZoneInfo(key) returns after it.
    forged = _forged_database(tmp_path / "tz")
    code = (
        "import zoneinfo, datetime\n"
        "at = datetime.datetime(2026, 11, 15, 12, 0)\n"
        "before = at.replace(tzinfo=zoneinfo.ZoneInfo('America/Vancouver')).utcoffset()\n"
        "import runcoach_api\n"
        "after = at.replace(tzinfo=zoneinfo.ZoneInfo('America/Vancouver')).utcoffset()\n"
        "print(before.total_seconds(), after.total_seconds())\n"
    )
    env = dict(os.environ, PYTHONTZPATH=str(forged.resolve()))
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    before, after = done.stdout.split()
    print(f"[slice compared] before the import {before}, after it {after}")
    assert float(before) == -8 * 3600, "the forged database was not read before the import"
    assert float(after) == -7 * 3600, "ZoneInfo(key) after the import reused the zone cached before it"


def test_an_empty_pythontzpath_also_reads_the_package(tmp_path: Path) -> None:
    tzpath, offset = _offset_in_fresh_interpreter("", "runcoach_api")
    assert tzpath == "()"
    assert offset == "-1 day, 17:00:00"


def test_importing_the_package_empties_tzpath() -> None:
    assert zoneinfo.TZPATH == ()


def test_vancouver_is_utc_minus_7_after_2026_11_01() -> None:
    assert _offset(2026, 11, 15) == timedelta(hours=-7)
    assert _offset(2027, 1, 15) == timedelta(hours=-7)


def test_vancouver_offsets_through_2026() -> None:
    assert _offset(2026, 1, 15) == timedelta(hours=-8)
    assert _offset(2026, 7, 15) == timedelta(hours=-7)


def _declared_tzdata(pyproject: Path) -> list[str]:
    dependencies = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["dependencies"]
    return [d for d in dependencies if d.startswith("tzdata")]


def test_the_installed_tzdata_meets_the_declared_floor() -> None:
    version = importlib.metadata.version("tzdata")
    assert tuple(int(part) for part in version.split(".")[:2]) >= (2026, 3), version
    for package in ("runcoach-api", "runcoach-cli"):
        assert _declared_tzdata(PACKAGE_ROOT.parent / package / "pyproject.toml") == ["tzdata>=2026.3"], package


def test_every_zone_name_still_validates_from_the_package() -> None:
    names = zoneinfo.available_timezones()
    assert {VANCOUVER, "UTC", "Asia/Tokyo"} <= names
    assert config.validate_zone(VANCOUVER).key == VANCOUVER
    assert config.validate_zone("Asia/Tokyo").key == "Asia/Tokyo"


def test_a_zone_name_outside_the_package_is_refused() -> None:
    with pytest.raises(ValueError, match="not a recognised IANA time zone"):
        config.validate_zone("America/Only_On_This_Host")
