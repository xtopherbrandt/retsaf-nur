"""``tests/support/episode_fixtures.py``: F035 reference section 6's fixtures A, B and C, written
into a store through the store's own writers.

Loaded by tests with ``importlib.util.spec_from_file_location``, as the other ``tests/support``
modules are. Every helper takes an open connection to an isolated store and commits what it
writes; none reads the clock or the config. The zone is ``America/Vancouver`` and every start time
is 17:00 local, which is the next UTC day in both PDT and PST, so a reader that dated by the UTC day
would put every hit and run one day late.

- Running sessions are written by ``db.persist`` (sport ``running``, no records), then given a
  chosen saved load by ``session_loads.plant_load``: ``RUN_LOAD`` for a run counted in load, or an
  uncounted reason such as ``declared_capture``.
- Strava rows are written by ``db.write_strava_row``, unlinked to any session, with the columns
  an import writes.
- An episode is written by ``db.create_episode``.

The rows are synthetic: they mirror the athlete's real notes and are not evidence about a real run.
"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from collections.abc import Iterable
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from runcoach_api import db
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.models import Session

ZONE_NAME = "America/Vancouver"
ZONE = ZoneInfo(ZONE_NAME)
UTC = ZoneInfo("UTC")
LOCAL_HOUR = 17
RUN_LOAD = 50.0
DEVICE = "fr945"
EPISODE_NOW = "2026-11-08T12:00:00+00:00"


def _load_support(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


session_loads = _load_support("session_loads")


def utc_at(day: str, hour: int = LOCAL_HOUR) -> str:
    """The stored (aware UTC, ISO) start time of ``hour``:00 local on ``day`` in ``ZONE``."""
    local = datetime.combine(date.fromisoformat(day), time(hour), tzinfo=ZONE)
    return local.astimezone(UTC).isoformat()


def add_session(
    conn: sqlite3.Connection,
    day: str,
    *,
    sport: str = "running",
    value: float | None = RUN_LOAD,
    reason: str | None = None,
    device: str = DEVICE,
) -> str:
    """Store one session at 17:00 local on ``day`` and give it a counted ``value`` or an uncounted
    ``reason`` as its saved load; returns its session id."""
    start_time = utc_at(day)
    session = Session(
        session_id=derive_session_id(device, start_time),
        sport=sport,
        source_vendor="garmin",
        start_time=start_time,
        source_device=device,
    )
    db.init_schema(conn)
    db.persist(conn, session, [], [], {})
    session_loads.plant_load(conn, session.session_id, value=None if reason else value, reason=reason)
    return session.session_id


def add_strava(
    conn: sqlite3.Connection,
    activity_id: int,
    day: str | None,
    activity_type: str,
    name: str,
    *,
    description: str | None = None,
    private_note: str | None = None,
    deleted: bool = False,
) -> None:
    """Store one unlinked Strava row at 17:00 local on ``day`` (a null start time when ``day`` is None)."""
    row = {
        "activity_id": activity_id,
        "start_time": None if day is None else utc_at(day),
        "activity_type": activity_type,
        "name": name,
        "description": description,
        "private_note": private_note,
        "filename": None,
        "columns": {"Activity ID": str(activity_id), "Activity Type": activity_type, "Activity Name": name},
        "linked_session_id": None,
        "match": None,
        "outcome": "stored",
        "warnings": [],
        "deleted_in_strava": deleted,
        "import_id": "import-episode-fixtures",
        "updated_at": EPISODE_NOW,
    }
    db.init_schema(conn)
    with conn:
        db.write_strava_row(conn, row)


def add_episode(
    conn: sqlite3.Connection,
    first_day: str,
    *,
    rebuild_start: str | None = None,
    back_to_normal: str | None = None,
    cause: str = "load_injury",
) -> dict:
    """Store one episode; returns its row."""
    db.init_schema(conn)
    values = {"first_day": first_day, "rebuild_start": rebuild_start, "back_to_normal": back_to_normal, "cause": cause}
    return db.create_episode(conn, values, now=EPISODE_NOW)


# --- Fixture A ------------------------------------------------------------------------------------

A_RUN_DAYS = (
    "2021-09-01",
    "2021-09-05",
    "2021-09-09",
    "2021-09-13",
    "2021-09-18",
    "2021-09-22",
    "2021-10-01",
    "2021-11-06",
    "2021-11-13",
    "2021-11-20",
    "2021-11-27",
    "2021-12-04",
)
A_CAPTURE_DAY = "2021-10-20"


def fixture_a(conn: sqlite3.Connection) -> None:
    """Twelve runs counted in load, a ``declared_capture`` running session on 2021-10-20 and the
    nine Strava rows of reference section 6."""
    for day in A_RUN_DAYS:
        add_session(conn, day)
    add_session(conn, A_CAPTURE_DAY, reason="declared_capture")
    add_strava(conn, 101, "2021-08-01", "Virtual Run", "Still getting over the flu")
    add_strava(conn, 102, "2021-09-18", "Run", "Morning Run", description="Cut short by tight calf")
    add_strava(conn, 103, "2021-09-22", "Run", "Morning Run", private_note="Calf still way too tight")
    add_strava(conn, 104, "2021-10-01", "Run", "Calf is still tight and sore")
    add_strava(conn, 105, "2021-10-15", "Alpine Ski", "sore knees")
    add_strava(conn, 106, "2021-11-06", "Run", "Walk Run #2, calf tightened up")
    add_strava(conn, 107, "2021-11-27", "Run", "Calf tightened up half way")
    add_strava(conn, 108, "2021-12-04", "Trail Run", "Callaghan has a sore paw")
    add_strava(conn, 109, "2021-12-30", "Run", "injured", deleted=True)


def fixture_a_episode(conn: sqlite3.Connection) -> dict:
    """Fixture A's episode: 2021-09-18, rebuild 2021-11-06, ``load_injury`` (covered 09-04 to 11-20)."""
    return add_episode(conn, "2021-09-18", rebuild_start="2021-11-06")


# --- Fixture B ------------------------------------------------------------------------------------


def fixture_b_pairs(conn: sqlite3.Connection) -> None:
    """Strava rows only: hits 14 days apart (2022-01-01, 01-15) and 15 days apart (03-01, 03-16)."""
    add_strava(conn, 201, "2022-01-01", "Run", "sore calf")
    add_strava(conn, 202, "2022-01-15", "Run", "calf again")
    add_strava(conn, 203, "2022-03-01", "Run", "knee niggle")
    add_strava(conn, 204, "2022-03-16", "Run", "knee again")


B_EPISODE_FIRST_DAY = "2022-06-01"


def fixture_b_edge(conn: sqlite3.Connection, hit_day: str) -> None:
    """One edge store: an episode with only ``first_day`` 2022-06-01 (covered 05-18 to 06-15) and a
    lone hit on ``hit_day``. The 06-15 and 06-16 hits go in separate stores, since one day apart
    they would group."""
    add_episode(conn, B_EPISODE_FIRST_DAY)
    add_strava(conn, 205, hit_day, "Run", "hamstring tight")


# --- Fixture C ------------------------------------------------------------------------------------

C_RUN_DAYS = ("2026-01-18", "2026-02-18")


def fixture_c(conn: sqlite3.Connection) -> None:
    """Two runs counted in load, 31 days apart, and no Strava row."""
    for day in C_RUN_DAYS:
        add_session(conn, day)


def add_sessions(conn: sqlite3.Connection, days: Iterable[str], **kwargs) -> list[str]:
    """``add_session`` for each of ``days`` with the same options; returns the session ids."""
    return [add_session(conn, day, **kwargs) for day in days]
