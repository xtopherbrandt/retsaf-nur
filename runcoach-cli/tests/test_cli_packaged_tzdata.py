"""The packaged ``tzdata`` is the only zone database the CLI reads, on every platform.

Importing ``runcoach_cli`` empties ``zoneinfo``'s search path, as importing ``runcoach_api``
does, so a Linux host's system database (``/usr/share/zoneinfo``), which can predate British
Columbia's permanent UTC-7, is never read before the ``tzdata`` package. The test simulates
that host on any platform: a forged database on ``PYTHONTZPATH`` whose ``America/Vancouver``
is fixed UTC-8, read by a fresh interpreter that imports the package first.

Only zone lookups by name are covered. ``astimezone()`` with no zone keeps the computer's
own clock, as the athlete ruled.
"""

from __future__ import annotations

import importlib.resources
import os
import subprocess
import sys
import zoneinfo
from pathlib import Path

import runcoach_cli  # noqa: F401  (the import is what empties the search path)


def test_a_system_zone_database_on_tzpath_is_not_read_by_the_cli(tmp_path: Path) -> None:
    forged = tmp_path / "tz"
    (forged / "America").mkdir(parents=True)
    gmt_plus_8 = importlib.resources.files("tzdata.zoneinfo").joinpath("Etc", "GMT+8").read_bytes()
    (forged / "America" / "Vancouver").write_bytes(gmt_plus_8)
    code = (
        "import runcoach_cli, zoneinfo, datetime\n"
        "z = zoneinfo.ZoneInfo('America/Vancouver')\n"
        "print(repr(zoneinfo.TZPATH))\n"
        "print(datetime.datetime(2026, 11, 15, 12, 0, tzinfo=z).utcoffset())\n"
    )
    env = dict(os.environ, PYTHONTZPATH=os.pathsep.join([str(forged.resolve())]))
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert done.stdout.strip().splitlines() == ["()", "-1 day, 17:00:00"]  # UTC-7, the package's data


def test_importing_the_cli_package_empties_tzpath() -> None:
    assert zoneinfo.TZPATH == ()
