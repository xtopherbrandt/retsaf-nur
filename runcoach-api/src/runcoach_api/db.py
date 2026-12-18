"""SQLite connection factory, schema DDL, and persistence for ingestion.

``AppConfig.data_dir`` (``config.py``) is the single source of truth
for where the SQLite file lives -- no separate config field is added
here. ``get_connection`` creates the directory if needed and returns a
connection with foreign keys enabled; ``init_schema`` is idempotent
DDL for the four canonical-schema tables and F016's three profile
tables -- the athlete's entered values (``profile_entries``), the HR
anchor version log (``anchor_versions``) and the one athlete-settings
row (``athlete_settings``) -- followed by its three startup writes, the
anchor sync (``_sync_anchor_versions``), the settings seed
(``_seed_athlete_settings``) and F017's one-time load fill
(``_fill_session_loads``, the store's one startup data write: a saved
load, and ``timer_time_s`` from the stored summary, for each session
without one), in one transaction; ``persist`` writes one
ingested session (session header, records, RR intervals, quarantined
sidecar values, F017's saved load, ``session_loads``, and F037's
response summary row, ``session_response``) in a single transaction,
the summary row being the one step whose fault does not refuse the
upload (ruling R6: it runs under a savepoint and is left unsaved),
unless the fault is the store's own (a locked, corrupt or full
database), which fails the upload as any store fault does, and
``delete_session`` removes that same row set in one -- children first,
parent last -- which is what makes re-ingesting a file possible after
the ``UNIQUE (source_device, start_time)`` constraint has claimed its
slot.

TEXT-column serialization convention: ``sessions.quality_flags``,
``sessions.summary``, ``sessions.context``, and
``records.sample_quality`` are stored as ``json.dumps(...)`` and read
back via ``json.loads(...)``.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import math
import sqlite3
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from runcoach_api import config as config_module
from runcoach_api import profile as profile_module
from runcoach_api.ingestion.exceptions import DuplicateSessionError
from runcoach_api.models import Record, RRInterval, Session, SessionLap, SessionWorkoutStep

DB_FILENAME = "runcoach.db"


def _json_dump(value):
    """``json.dumps(value)``, passing ``None`` through unchanged."""
    return None if value is None else json.dumps(value)


def _json_load(value, default=None):
    """``json.loads(value)``, returning ``default`` when ``value`` is ``None``."""
    return default if value is None else json.loads(value)


def _bool_to_int(value):
    """Python ``bool``/``None`` -> SQLite ``INTEGER``, preserving ``None``."""
    return None if value is None else int(bool(value))


def _int_to_bool(value):
    """SQLite ``INTEGER``/``None`` -> Python ``bool``, preserving ``None``."""
    return None if value is None else bool(value)


# lru_cache(maxsize=1) below caches the parsed config across calls within a
# process (avoiding a re-read/re-parse of the TOML file on every request).
# Tests get isolation via the autouse `isolated_data_dir` fixture
# (tests/conftest.py), which monkeypatches `config_module.load_config`
# per-test *and* clears this cache before each test -- so a stale
# lru_cache'd config from a previous test's monkeypatch is never seen.
@functools.lru_cache(maxsize=1)
def _load_config_cached() -> config_module.AppConfig:
    return config_module.load_config()


def get_connection(data_dir: Path | None = None, timeout: float = 5.0) -> sqlite3.Connection:
    """Open (creating if needed) the SQLite database under ``data_dir``.

    With no ``data_dir`` the store is the one under ``AppConfig.data_dir``; an
    archive import passes the data dir it captured at job start, so a config
    re-read mid-job never moves its writes. ``timeout`` is the seconds a
    statement waits on another connection's lock before failing with
    "database is locked" (sqlite3's own default, 5.0, unless given)."""
    if data_dir is None:
        data_dir = _load_config_cached().data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(data_dir / DB_FILENAME, timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# The single source of truth for the canonical schema. Both table
# creation and the column reconciliation below are derived from this
# one string, so they cannot drift apart.
_SCHEMA_DDL = """
    CREATE TABLE IF NOT EXISTS sessions (
      session_id TEXT PRIMARY KEY, athlete_id TEXT, start_time TEXT NOT NULL,
      sport TEXT NOT NULL, activity_tag TEXT, source_vendor TEXT NOT NULL,
      source_device TEXT, recording_interval TEXT, hr_source TEXT,
      rr_valid_fraction REAL, quality_flags TEXT, summary TEXT, context TEXT,
      rmssd_precomputed REAL, hrv_source_tier TEXT, rr_source TEXT,
      -- resting_rmssd_ms is the RESOLVED field E003 reads on either tier
      -- (device value on Tier 2, system-computed on Tier 1);
      -- rmssd_precomputed above stays the device-only audit record. Same
      -- nullability and REAL affinity as that column deliberately. Added
      -- 2026-09-06; _reconcile_columns lands it on an existing database
      -- and no backfill fills it (the startup fill, _fill_session_loads,
      -- writes only timer_time_s and session_loads), so pre-amendment
      -- rows stay NULL.
      -- The invariant is scoped to what is written AFTER that amendment
      -- (T077): a non-null hrv_source_tier implies a non-null, strictly
      -- positive resting_rmssd_ms, because the strap and snapshot tiers
      -- write both at the classifier's success point and the overnight
      -- tier at persist_night, each past a non-positive gate. It is NOT
      -- a claim about the table: an upgraded database satisfies
      --   hrv_source_tier IS NOT NULL AND resting_rmssd_ms IS NULL
      -- for every pre-amendment reading row of *either* tier -- there is
      -- no backfill on either, so a pre-amendment Tier-2 reading is
      -- inside the window exactly as a Tier-1 one is -- which is why nothing here
      -- is expressed as a CHECK and why a consumer must guard the read
      -- across the amendment window rather than assume ln() is safe.
      resting_rmssd_ms REAL,
      -- hr_sensor_serial is the own unit serial of the ANT+ heart-rate
      -- sensor CONNECTED when the session was recorded (usually a chest
      -- strap; a watch broadcasting optical HR over ANT+ counts too), not
      -- the recording watch in source_device. It records the pairing, not
      -- the HR provenance: hr_source reads chest_strap for any connected
      -- heart-rate sensor with HR, so three accepted limits read so too:
      -- a strap paired but not worn, an external optical sensor (an
      -- armband, or that broadcasting watch: the device type does not
      -- tell optical from ECG), and a strap that drops out mid-activity,
      -- which marks the whole session. NULL means
      -- unknown, never "no sensor": no ANT+ heart-rate entry, no valid
      -- serial, conflicting serials, or a row stored before F007 (added
      -- 2026-10-03; _reconcile_columns lands it, nothing backfills it (the
      -- startup fill leaves it alone) and no FIT bytes are kept, so such a
      -- row stays NULL until the session is deleted and re-uploaded).
      -- Unread (F007 AC6); not in GET (AC9).
      hr_sensor_serial INTEGER,
      -- F016: the profile settings the session's FIT file carried, as
      -- ingestion.profile_values maps them (NULL = the file had no value).
      -- Written with the row, so they go when the session is deleted.
      -- Added 2026-10-07; _reconcile_columns lands them and nothing
      -- backfills them (no FIT bytes are kept; the startup fill reads them
      -- for a load, never writes them). Not in GET /sessions/{id}.
      sex TEXT, body_mass_kg REAL, height_cm INTEGER, resting_hr_bpm INTEGER,
      max_hr_bpm INTEGER, threshold_hr_bpm INTEGER, garmin_activity_class INTEGER,
      -- upload_order: 1 + the largest stored, assigned inside the insert
      -- transaction; it orders uploads that share a start time. Not rowid,
      -- which VACUUM may renumber. NULL on a row stored before F016.
      upload_order INTEGER,
      -- F017: the FIT session.total_timer_time in seconds (the watch's
      -- running time, pauses excluded; the same value summary.duration_s
      -- holds), so the saved load can report hr_time_fraction. NULL when
      -- the file carried none, and on a row stored before F017 until the
      -- one-time fill copies it from the stored summary. Added 2026-10-09;
      -- _reconcile_columns lands it.
      timer_time_s REAL,
      -- F019: the session name saved at upload: the FIT workout.wkt_name,
      -- else session.sport_profile_name, a blank source falling through
      -- (metrics.session_list.session_name). NULL when the file carried
      -- neither, and on a row stored before the column existed: nothing
      -- backfills it (no FIT bytes are kept), so the list resolves such a
      -- row's name on read from the profile name in its context JSON.
      -- Added 2026-10-10; _reconcile_columns lands it. Not in GET /sessions/{id}.
      name TEXT,
      -- F020: the archive import that stored the session (imports.import_id);
      -- NULL for a POST /sessions upload. Added 2026-10-11; _reconcile_columns
      -- lands it and nothing backfills it. Served by GET /sessions/{id}.
      import_id TEXT,
      -- F025: the UTC instant the session's laps and workout steps were last
      -- read from a file (replace_session_laps, through the laps_read_now
      -- seam). NULL means never read, not "no laps": a file with no lap and
      -- no step message sets it with zero rows. Added 2026-10-16;
      -- _reconcile_columns lands it and nothing backfills it.
      laps_read_at TEXT,
      UNIQUE (source_device, start_time)
    );
    CREATE TABLE IF NOT EXISTS records (
      session_id TEXT NOT NULL REFERENCES sessions(session_id), t REAL NOT NULL,
      lat REAL, lon REAL, distance REAL, speed REAL, heart_rate REAL, cadence REAL,
      altitude REAL, power REAL, power_model TEXT, vertical_oscillation REAL,
      ground_contact_time REAL, gct_balance REAL, step_length REAL, temperature REAL,
      gps_degraded INTEGER, sample_quality TEXT
    );
    CREATE TABLE IF NOT EXISTS rr_intervals (
      session_id TEXT NOT NULL REFERENCES sessions(session_id), seq INTEGER NOT NULL,
      rr_ms REAL NOT NULL, rr_source TEXT, rr_carrier TEXT, is_artefact INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS quarantine_sidecar (
      session_id TEXT NOT NULL REFERENCES sessions(session_id), field_name TEXT NOT NULL,
      value TEXT
    );
    CREATE TABLE IF NOT EXISTS profile_entries (
      -- F016: the athlete's entered profile values, one row per change,
      -- written by write_profile_entries. value is JSON text; NULL is a
      -- clear. entry_id orders the changes (an INTEGER PRIMARY KEY, which
      -- VACUUM keeps). No session_id column, so delete_session never
      -- sweeps an entry.
      entry_id INTEGER PRIMARY KEY, field TEXT NOT NULL, value TEXT,
      set_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS anchor_versions (
      -- F016: per HR anchor (profile.ANCHOR_FIELDS), the last served value
      -- (JSON text) and its version, set by _sync_anchor_versions inside
      -- each write that can change an effective value. source and
      -- source_session_id name what served the value when the version
      -- began. Named source_session_id, with no foreign key, so
      -- _child_tables never lists this table and delete_session never
      -- sweeps the history; it may name a deleted session.
      anchor TEXT PRIMARY KEY, value TEXT NOT NULL, version INTEGER NOT NULL,
      source TEXT NOT NULL, source_session_id TEXT
    );
    CREATE TABLE IF NOT EXISTS athlete_settings (
      -- F016: the one athlete's id, display_name, units (JSON text, the
      -- contract's UnitPrefs) and created_at, as GET /me serves them. One
      -- row, seeded by init_schema (_seed_athlete_settings), never on read.
      id TEXT PRIMARY KEY, display_name TEXT, units TEXT NOT NULL,
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS session_loads (
      -- F017: one session's load body, saved inside the upload's transaction
      -- (_save_session_load) with every value it used; a later anchor, entry
      -- or profile change moves it only through recompute_session_load (F021
      -- AC5; F017 rulings C1-C3). body is the JSON text of the whole body
      -- metrics.session_load.compute_session_load returns; load_value and
      -- load_reason mirror its session_load.value and session_load.unavailable
      -- for a query. HR values live only in the body (2**63 overflows
      -- INTEGER). The column is named session_id so _child_tables lists this
      -- table and delete_session removes the load with the session.
      session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
      load_value REAL, load_reason TEXT, body TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS session_response (
      -- F037: one running session's steady-stretch response summary, saved by
      -- persist under a savepoint (_save_session_response; a fault of the
      -- summary code leaves no row and does not refuse the upload, ruling R6,
      -- but a fault of the store itself fails the upload) and replaced by
      -- recompute_session_response. body is the JSON text of the body
      -- metrics.steady_response.summarize returns; rules_version and status
      -- mirror its fields for a query. Named session_id so _child_tables lists
      -- this table and delete_session removes the row with the session.
      session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
      rules_version INTEGER NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS imports (
      -- F020: one row per archive import job (the Import the API serves,
      -- without its files); counts is JSON text.
      import_id TEXT PRIMARY KEY, archive_name TEXT, archive_bytes INTEGER,
      status TEXT NOT NULL, error TEXT, created_at TEXT NOT NULL,
      started_at TEXT, finished_at TEXT, fit_files_scanned INTEGER,
      activities_total INTEGER, activities_processed INTEGER, counts TEXT,
      -- F030: garmin or strava; NULL on a job stored before the column,
      -- served garmin. load_changes is JSON text, the per-session load
      -- changes a Strava import made. _reconcile_columns lands both.
      source TEXT, load_changes TEXT,
      -- F036: the monitoring files the scan held for a daily resting heart
      -- rate reading, and how many of them the job has read. NULL on a job
      -- stored before the columns, served 0. _reconcile_columns lands both.
      monitoring_files_total INTEGER, monitoring_files_processed INTEGER
    );
    CREATE TABLE IF NOT EXISTS import_files (
      -- F020: one report row per activity file of an import; quality_flags
      -- is JSON text. The session column is named stored_session_id, with no
      -- foreign key, so _child_tables never lists this table: the row
      -- outlives a deleted session.
      import_id TEXT NOT NULL, seq INTEGER NOT NULL, entry TEXT,
      time_created TEXT, outcome TEXT, stored_session_id TEXT, sport TEXT,
      activity_tag TEXT, quality_flags TEXT, status INTEGER, detail TEXT,
      -- F030: the Strava row's Activity ID; NULL on a Garmin row.
      strava_activity_id INTEGER,
      PRIMARY KEY (import_id, seq)
    );
    CREATE TABLE IF NOT EXISTS hr_history (
      -- F021: the athlete's dated HR settings, one row per field and
      -- effective_from (YYYY-MM-DD); a second entry for the same pair
      -- replaces value and set_at in place, keeping entry_id
      -- (write_hr_history_entry). value is JSON text, as profile_entries
      -- keeps it (PATCH /me accepts 10**400). No session_id column.
      entry_id INTEGER PRIMARY KEY, field TEXT NOT NULL, value TEXT NOT NULL,
      effective_from TEXT NOT NULL, set_at TEXT NOT NULL,
      UNIQUE (field, effective_from)
    );
    CREATE TABLE IF NOT EXISTS laps (
      -- F025: one row per FIT lap message of the session, as
      -- mapping.to_laps maps it (F025 reference section 2). lap_index counts
      -- stored laps from 0 in file order; start_t and end_t are signed
      -- seconds from the instant record t is measured from. Written only by
      -- replace_session_laps; the session_id column makes _child_tables list
      -- it, so delete_session sweeps it.
      session_id TEXT NOT NULL REFERENCES sessions(session_id),
      lap_index INTEGER NOT NULL, start_t REAL, end_t REAL, timer_s REAL,
      elapsed_s REAL, distance_m REAL, intensity TEXT, wkt_step_index INTEGER,
      lap_trigger TEXT
    );
    CREATE TABLE IF NOT EXISTS workout_steps (
      -- F025: one row per FIT workout_step message, fitdecode's resolved
      -- values stored as written (their meaning depends on duration_type and
      -- target_type; consumers decode by type). seq is the file order;
      -- step_index is the step's message_index, NULL when invalid.
      session_id TEXT NOT NULL REFERENCES sessions(session_id),
      seq INTEGER NOT NULL, step_index INTEGER, workout_name TEXT,
      step_name TEXT, intensity TEXT, duration_type TEXT, duration_value REAL,
      target_type TEXT, target_value REAL, target_low REAL, target_high REAL
    );
    CREATE TABLE IF NOT EXISTS overnight_hrv_values (
      -- One row per 5-minute rMSSD value of an overnight HRV night (the
      -- watch's HRV_STATUS file), under the night's session row. t is the
      -- value's timestamp as ISO-8601 text; rmssd_ms is NULL where the file
      -- holds its invalid sentinel. The pair is the key, so a file holding
      -- two values at one timestamp cannot be stored. Declares no cascade,
      -- as the other children: the session_id column makes _child_tables
      -- list it, so delete_session sweeps it.
      session_id TEXT NOT NULL REFERENCES sessions(session_id),
      t TEXT NOT NULL, rmssd_ms REAL,
      PRIMARY KEY (session_id, t)
    );
    -- laps (session_id, lap_index) and workout_steps (session_id, seq) are
    -- unique; init_schema creates those indexes (_UNIQUE_CHILD_INDEXES).
    -- F019: the list reads one session's (t, distance) in t order for every
    -- row of a page; without this each read scanned the whole records table.
    CREATE INDEX IF NOT EXISTS records_session_id_t ON records (session_id, t);
    CREATE TABLE IF NOT EXISTS goals (
      -- F032: the athlete's goal race. One row per PUT /goal; the active row
      -- is the one whose superseded_at is NULL, and write_goal sets the
      -- previous active row's superseded_at as it inserts the new one, in one
      -- transaction. created_at and superseded_at are UTC ISO-8601 text the
      -- route passes in. The projection is never stored: it is recomputed on
      -- every read. Nothing deletes a row. course_id (F042) names the
      -- attached course or is NULL; PUT and DELETE /goal/course update it in
      -- place on the active row (set_goal_course), the one column changed
      -- after insert. No session_id, so _child_tables does not list it and
      -- delete_session leaves it alone.
      id INTEGER PRIMARY KEY, name TEXT, race_date TEXT, distance_m REAL,
      target_time_s REAL, created_at TEXT, superseded_at TEXT,
      course_id TEXT NULL
    );
    CREATE TABLE IF NOT EXISTS courses (
      -- F042: a goal race's course, a snapshot stored at add (insert_course).
      -- source is gpx or run. A run course names its run in
      -- source_session_id, never session_id, so _child_tables does not list
      -- this table and deleting the run leaves the course. sha256 is the GPX
      -- file's bytes' hash (NULL for a run). profile is the smoothed 5 m grid
      -- as JSON; created_at UTC ISO-8601 text the route passes in. Nothing
      -- deletes a row.
      id TEXT PRIMARY KEY, name TEXT, source TEXT, source_session_id TEXT,
      sha256 TEXT, length_m REAL, climb_m REAL, descent_m REAL,
      net_elevation_m REAL, hill_ratio REAL, interpolated_fraction REAL,
      clamped_fraction REAL, profile TEXT, created_at TEXT
    );
    -- One course per GPX file's bytes and one per run: unique over the
    -- non-null keys only.
    CREATE UNIQUE INDEX IF NOT EXISTS courses_one_per_sha256
      ON courses(sha256) WHERE sha256 IS NOT NULL;
    CREATE UNIQUE INDEX IF NOT EXISTS courses_one_per_run
      ON courses(source_session_id) WHERE source_session_id IS NOT NULL;
    -- One active goal at a time. A plain UNIQUE index on superseded_at would
    -- admit two NULLs (SQLite treats NULLs as distinct), so the index is over
    -- the expression (superseded_at IS NULL), filtered to the active rows.
    CREATE UNIQUE INDEX IF NOT EXISTS goals_one_active
      ON goals((superseded_at IS NULL)) WHERE superseded_at IS NULL;
    CREATE TABLE IF NOT EXISTS strava_activities (
      -- F030: one row per Activity ID of a Strava archive, kept whatever its
      -- outcome. columns is a JSON object of every cell as text, in header
      -- order; warnings a JSON list. The link is linked_session_id, never
      -- session_id, and carries no foreign key, so _child_tables does not
      -- list this table and the row outlives a deleted session. match is
      -- csv_start, file_start, stored or NULL; outcome the row's last step
      -- outcome. Written by write_strava_row.
      activity_id INTEGER PRIMARY KEY, start_time TEXT, activity_type TEXT,
      name TEXT, description TEXT, private_note TEXT, filename TEXT,
      columns TEXT, linked_session_id TEXT, match TEXT, outcome TEXT,
      warnings TEXT, deleted_in_strava INTEGER NOT NULL DEFAULT 0,
      import_id TEXT, updated_at TEXT
    );
    -- One Strava row per session: unique over the linked rows only.
    CREATE UNIQUE INDEX IF NOT EXISTS strava_one_row_per_session
      ON strava_activities(linked_session_id) WHERE linked_session_id IS NOT NULL;
    CREATE TABLE IF NOT EXISTS strava_athlete (
      -- F030: the Athlete ID of profile.csv that the first Strava import
      -- reading one recorded, as text; at most one row (slot 1). A later
      -- Strava export whose id differs is refused (athlete ruling
      -- 2026-11-06). Written by record_strava_athlete_id.
      slot INTEGER PRIMARY KEY CHECK (slot = 1), athlete_id TEXT NOT NULL,
      import_id TEXT, recorded_at TEXT
    );
    CREATE TABLE IF NOT EXISTS episodes (
      -- F035: the athlete's breakdown episodes, one row each. AUTOINCREMENT,
      -- so a deleted id is never handed out again. Dates are YYYY-MM-DD text
      -- in athlete_timezone; the enums are their strings; note is '' when the
      -- athlete gave none. created_at and updated_at are UTC ISO-8601 text the
      -- route passes in. It names no session, so _child_tables does not list
      -- it and delete_session leaves it alone.
      episode_id INTEGER PRIMARY KEY AUTOINCREMENT, first_day TEXT NOT NULL,
      rebuild_start TEXT, back_to_normal TEXT, cause TEXT NOT NULL,
      body_site TEXT, onset TEXT, dates_from TEXT,
      note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
    -- F036: the resting heart rate a watch wrote for one local day, one row
    -- per day and watch serial, as the watch wrote it, with Garmin's 7-day
    -- average beside it (null when the file gave none). The statement is the
    -- F036 reference's section 3, word for word. day is YYYY-MM-DD text;
    -- reading_time and file_time_created are UTC ISO-8601 text. It names no
    -- session, so _child_tables does not list it and delete_session leaves
    -- it alone. Written by persist_resting_hr, read by list_resting_hr.
    CREATE TABLE IF NOT EXISTS daily_resting_hr (day TEXT, watch_serial INTEGER, watch TEXT, state TEXT,
                      garmin_day_bpm INTEGER, garmin_7day_avg_bpm INTEGER NULL,
                      reading_time TEXT, utc_offset_s INTEGER, file_time_created TEXT NULL,
                      PRIMARY KEY (day, watch_serial));
    -- F047: the morning's five answers, one row per local day (YYYY-MM-DD in
    -- athlete_timezone), each 1-5 or NULL when skipped; answered_at is local
    -- ISO-8601 with the offset. Written by persist_wellness; names no session.
    CREATE TABLE IF NOT EXISTS wellness_answers (day TEXT PRIMARY KEY, fatigue INTEGER,
      sleep INTEGER, soreness INTEGER, stress INTEGER, mood INTEGER, answered_at TEXT NOT NULL);
"""

# The entered-values table's name, for callers and tests that address it.
PROFILE_ENTRIES_TABLE = "profile_entries"

# The anchor version log's name, for callers and tests that address it.
ANCHOR_VERSIONS_TABLE = "anchor_versions"

# The athlete-settings table's name, for callers and tests that address it.
ATHLETE_SETTINGS_TABLE = "athlete_settings"

# The amendment-window predicate F004 publishes for E003, as SQL usable
# directly after ``WHERE``. This is its one code home: F004's Data Model,
# the CHANGELOG's "No backfill" paragraph and the schema comment above all
# describe the same window, and the T076 pin
# (``tests/test_db_schema.py``) establishes in both directions that it
# selects every pre-amendment reading row of either tier and nothing
# written after the 2026-09-06 amendment. F005 excludes what this matches
# from the readiness trend -- ``ln()`` is never evaluated on such a row --
# and cites this constant rather than restating the SQL (IDEA-031,
# IDEA-033: one predicate, one spelling).
PRE_AMENDMENT_WINDOW_PREDICATE = "hrv_source_tier IS NOT NULL AND resting_rmssd_ms IS NULL"


def _expected_schema() -> dict[str, dict[str, str]]:
    """``{table: {column: decl_type}}`` as ``_SCHEMA_DDL`` defines it,
    read back from a throwaway in-memory database.

    Deriving this from the DDL itself (rather than hand-listing the
    columns added over time) is the point: a hand-maintained list only
    ever contains the columns whoever edited it remembered, and the
    first version of this function shipped missing ``sessions.context``
    for exactly that reason.
    """
    probe = sqlite3.connect(":memory:")
    try:
        probe.executescript(_SCHEMA_DDL)
        tables = [row[0] for row in probe.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {
            table: {row[1]: row[2] for row in probe.execute(f"PRAGMA table_info({table})")}
            for table in tables
        }
    finally:
        probe.close()


def _reconcile_columns(conn: sqlite3.Connection) -> None:
    """Additively add any column present in ``_SCHEMA_DDL`` but missing
    from an already-created table.

    ``CREATE TABLE IF NOT EXISTS`` is a no-op against an existing
    table, so a database created before a column was added keeps the
    old layout and every INSERT naming that column fails with "table X
    has no column named Y" -- a 500 on a perfectly valid upload. The
    test suite structurally cannot catch that, because conftest.py
    builds a fresh database per test where the CREATE path always
    includes every column.

    This is not a migration framework, and none is coming: F004 chose a
    documented corpus rebuild over one (see
    ``spec/references/F004-detection-and-quality-rules.md`` §7,
    following the T032 precedent), so the earlier forward reference to
    "the migration framework F003 deferred to F004" no longer describes
    anything that will be built. What this does is add nullable columns
    only -- which is all F004's four new session-level columns need
    (``resting_rmssd_ms`` joined them with the 2026-09-06 amendment). A
    rename or retype still needs a real migration, and will surface here
    as an error rather than being silently papered over.

    **Adding a column is all this does.** It never writes a value into
    one, and the 2026-09-06 Decision Log makes that explicit for
    ``resting_rmssd_ms``: pre-amendment ``resting_hrv_check`` rows keep
    it NULL even though their computed value is sitting in
    ``context.provenance.computed_resting_rmssd_ms``, because those rows
    were produced by the inference predicate that amendment exists to
    discredit. Recovery is re-ingestion under the declaration rule, not
    a backfill. The one startup data write is F017's load fill
    (``_fill_session_loads``, run by ``init_schema`` after this): it
    writes ``timer_time_s`` from the stored summary and a ``session_loads``
    row, for a session without one, and no other column.
    """
    for table, expected in _expected_schema().items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not existing:
            continue  # table was just created with every column
        for column, decl_type in expected.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl_type}")


class DuplicateChildRowsError(RuntimeError):
    """A store holds two ``laps`` rows with one ``(session_id, lap_index)`` or two
    ``workout_steps`` rows with one ``(session_id, seq)``, so the unique index cannot be
    created; the message names the table and the session ids. Raised out of
    ``init_schema`` before anything is written, so startup stops (user ruling, 2026-10-18)."""


# (table, column, the plain index a store created before F027 carries, the unique index).
_UNIQUE_CHILD_INDEXES = (
    ("laps", "lap_index", "laps_session_id", "laps_session_lap_unique"),
    ("workout_steps", "seq", "workout_steps_session_id", "workout_steps_session_seq_unique"),
)


def _ensure_unique_child_indexes(conn: sqlite3.Connection) -> None:
    """Make ``laps (session_id, lap_index)`` and ``workout_steps (session_id, seq)`` unique.

    Both tables are checked for a duplicated pair first; one found raises
    ``DuplicateChildRowsError`` naming the table and its session ids, before any statement
    writes, so the caller's rollback leaves the store as it was. Then each table's plain index
    from before this rule is dropped and the unique one created (both ``IF [NOT] EXISTS``, so a
    store already upgraded costs two no-ops). Index statements rather than a table ``UNIQUE``,
    because a constraint in the DDL never reaches an existing store. Commits nothing itself.
    """
    for table, column, _old, _new in _UNIQUE_CHILD_INDEXES:
        duplicated = [
            row[0]
            for row in conn.execute(
                f"SELECT DISTINCT session_id FROM {table} GROUP BY session_id, {column}"
                f" HAVING COUNT(*) > 1 ORDER BY session_id"
            )
        ]
        if duplicated:
            raise DuplicateChildRowsError(
                f"startup refused: table {table} holds more than one row for the same"
                f" (session_id, {column}) on session(s) {', '.join(duplicated)}; nothing was written"
            )
    for table, column, old_name, new_name in _UNIQUE_CHILD_INDEXES:
        conn.execute(f"DROP INDEX IF EXISTS {old_name}")
        conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {new_name} ON {table} (session_id, {column})")


# The summary's ``series_start``, or NULL when the summary is not JSON. ``sessions_series_start``
# indexes this expression, and a query uses that index only when it compares the same text.
SERIES_START_EXPR = "CASE WHEN json_valid(summary) THEN json_extract(summary, '$.series_start') END"


def _ensure_session_lookup_indexes(conn: sqlite3.Connection) -> None:
    """The sessions indexes the per-upload reads search instead of scanning every session: one on
    ``upload_order`` (``_insert_session``'s ``MAX``); one on ``source_device``, the summary's
    ``series_start`` and ``start_time`` (``_stored_night_at``, which otherwise reads every night of
    the device), whose ``SERIES_START_EXPR`` is NULL for a summary that is not JSON, so neither
    building it nor writing such a summary fails (a store holding the plain ``json_extract`` form
    has it dropped and rebuilt); and,
    per ``profile.FIT_FIELDS`` column, one on ``(start_time, upload_order)`` over the sessions
    carrying it (the latest carrying session, read by ``_run_date_candidates`` and
    ``_resolve_profile_latest``); and one on ``start_time`` (``sessions_at_second``, the Strava
    import's per-row lookup, and ``read_hrv_rows``' range). Created after ``_reconcile_columns``,
    since an older store gains these columns there."""
    conn.execute("CREATE INDEX IF NOT EXISTS sessions_upload_order ON sessions (upload_order)")
    conn.execute("CREATE INDEX IF NOT EXISTS sessions_start_time ON sessions (start_time)")
    existing = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'sessions_series_start'"
    ).fetchone()
    if existing is not None and SERIES_START_EXPR not in existing[0]:
        conn.execute("DROP INDEX sessions_series_start")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS sessions_series_start"
        f" ON sessions (source_device, {SERIES_START_EXPR}, start_time)"
    )
    for field in profile_module.FIT_FIELDS:
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS sessions_latest_{field} ON sessions (start_time, upload_order)"
            f" WHERE {field} IS NOT NULL"
        )


def init_schema(conn: sqlite3.Connection) -> None:
    """Create the canonical-schema tables if they don't already exist,
    then additively reconcile any column added after a database was
    first created (see ``_reconcile_columns``), make the lap and workout step
    rows unique per session (``_ensure_unique_child_indexes``; a store holding a
    duplicate refuses to start, named), index the sessions the per-upload reads
    look up (``_ensure_session_lookup_indexes``), and version the HR anchors
    of a store whose sessions or entries predate the anchor version log
    (``_sync_anchor_versions``; a no-op on a store the write paths kept), seed
    the athlete-settings row when there is none (``_seed_athlete_settings``), and
    fill a saved load for every session without one (``_fill_session_loads``,
    F017 AC8; a no-op on a store whose sessions all have one).

    Everything after the DDL is one ``BEGIN IMMEDIATE`` transaction, so the write lock is
    held from before the anchor sync reads the store until it commits: a write from another
    connection waits, rather than landing between the sync's input read and its log read and
    leaving the log a stale value under a new version. A fault in the fill rolls the whole
    transaction back and propagates, so startup stops with the session named."""
    conn.executescript(_SCHEMA_DDL)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _reconcile_columns(conn)
        _ensure_unique_child_indexes(conn)
        _ensure_session_lookup_indexes(conn)
        resolved = _sync_anchor_versions(conn)
        _seed_athlete_settings(conn)
        _fill_session_loads(conn, resolved=resolved)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def _insert_session(conn: sqlite3.Connection, session: Session) -> None:
    conn.execute(
        """
        INSERT INTO sessions (
            session_id, athlete_id, start_time, sport, activity_tag,
            source_vendor, source_device, recording_interval, hr_source,
            rr_valid_fraction, quality_flags, summary, context,
            rmssd_precomputed, resting_rmssd_ms, hrv_source_tier, rr_source,
            hr_sensor_serial, sex, body_mass_kg, height_cm, resting_hr_bpm,
            max_hr_bpm, threshold_hr_bpm, garmin_activity_class, upload_order,
            timer_time_s, name
        ) VALUES (
            :session_id, :athlete_id, :start_time, :sport, :activity_tag,
            :source_vendor, :source_device, :recording_interval, :hr_source,
            :rr_valid_fraction, :quality_flags, :summary, :context,
            :rmssd_precomputed, :resting_rmssd_ms, :hrv_source_tier, :rr_source,
            :hr_sensor_serial, :sex, :body_mass_kg, :height_cm, :resting_hr_bpm,
            :max_hr_bpm, :threshold_hr_bpm, :garmin_activity_class,
            (SELECT COALESCE(MAX(upload_order), 0) + 1 FROM sessions),
            :timer_time_s, :name
        )
        """,
        {
            "session_id": session.session_id,
            "athlete_id": session.athlete_id,
            "start_time": session.start_time,
            "sport": session.sport,
            "activity_tag": session.activity_tag,
            "source_vendor": session.source_vendor,
            "source_device": session.source_device,
            "recording_interval": session.recording_interval,
            "hr_source": session.hr_source,
            "rr_valid_fraction": session.rr_valid_fraction,
            "rmssd_precomputed": session.rmssd_precomputed,
            # The resolved E003-facing value; rmssd_precomputed above is
            # the device-only audit. See models.Session.
            "resting_rmssd_ms": session.resting_rmssd_ms,
            "hrv_source_tier": session.hrv_source_tier,
            # Session-level (§2.2.3), not the per-beat rr_intervals.rr_source
            # written by _insert_rr_intervals -- see models.Session.
            "rr_source": session.rr_source,
            # The connected ANT+ heart-rate sensor's serial (F007); None
            # when unresolved -- see mapping._resolve_hr_sensor_serial.
            "hr_sensor_serial": session.hr_sensor_serial,
            # The file's profile settings (F016); see models.Session.
            "sex": session.sex,
            "body_mass_kg": session.body_mass_kg,
            "height_cm": session.height_cm,
            "resting_hr_bpm": session.resting_hr_bpm,
            "max_hr_bpm": session.max_hr_bpm,
            "threshold_hr_bpm": session.threshold_hr_bpm,
            "garmin_activity_class": session.garmin_activity_class,
            # The FIT timer time (F017); see models.Session.
            "timer_time_s": session.timer_time_s,
            # The session name (F019); see models.Session.
            "name": session.name,
            "quality_flags": _json_dump(session.quality_flags),
            "summary": _json_dump(session.summary),
            "context": _json_dump(dataclasses.asdict(session.context)) if session.context else None,
        },
    )


def _insert_records(conn: sqlite3.Connection, session_id: str, records: list[Record]) -> None:
    conn.executemany(
        """
        INSERT INTO records (
            session_id, t, lat, lon, distance, speed, heart_rate, cadence,
            altitude, power, power_model, vertical_oscillation,
            ground_contact_time, gct_balance, step_length, temperature,
            gps_degraded, sample_quality
        ) VALUES (
            :session_id, :t, :lat, :lon, :distance, :speed, :heart_rate, :cadence,
            :altitude, :power, :power_model, :vertical_oscillation,
            :ground_contact_time, :gct_balance, :step_length, :temperature,
            :gps_degraded, :sample_quality
        )
        """,
        [
            {
                "session_id": session_id,
                "t": r.t,
                "lat": r.lat,
                "lon": r.lon,
                "distance": r.distance,
                "speed": r.speed,
                "heart_rate": r.heart_rate,
                "cadence": r.cadence,
                "altitude": r.altitude,
                "power": r.power,
                "power_model": r.power_model,
                "vertical_oscillation": r.vertical_oscillation,
                "ground_contact_time": r.ground_contact_time,
                "gct_balance": r.gct_balance,
                "step_length": r.step_length,
                "temperature": r.temperature,
                "gps_degraded": _bool_to_int(r.gps_degraded),
                "sample_quality": _json_dump(r.sample_quality),
            }
            for r in records
        ],
    )


def _insert_rr_intervals(conn: sqlite3.Connection, session_id: str, rr_intervals: list[RRInterval]) -> None:
    conn.executemany(
        """
        INSERT INTO rr_intervals (
            session_id, seq, rr_ms, rr_source, rr_carrier, is_artefact
        )
        VALUES (:session_id, :seq, :rr_ms, :rr_source, :rr_carrier, :is_artefact)
        """,
        [
            {
                "session_id": session_id,
                "seq": rr.seq,
                "rr_ms": rr.rr_ms,
                "rr_source": rr.rr_source,
                "rr_carrier": rr.rr_carrier,
                "is_artefact": _bool_to_int(rr.is_artefact),
            }
            for rr in rr_intervals
        ],
    )


def _insert_quarantine_sidecar(conn: sqlite3.Connection, session_id: str, quarantine_values: dict) -> None:
    conn.executemany(
        """
        INSERT INTO quarantine_sidecar (session_id, field_name, value)
        VALUES (:session_id, :field_name, :value)
        """,
        [
            {"session_id": session_id, "field_name": field_name, "value": _json_dump(value)}
            for field_name, value in quarantine_values.items()
        ],
    )


def persist(
    conn: sqlite3.Connection,
    session: Session,
    records: list[Record],
    rr_intervals: list[RRInterval],
    quarantine_values: dict,
    *,
    after_write: Callable[[sqlite3.Connection], None] | None = None,
    zone: ZoneInfo | None = None,
    laps: tuple[list[SessionLap], list[SessionWorkoutStep]] | None = None,
) -> None:
    """Write one ingested session's rows in a single transaction.

    Relies on the ``UNIQUE (source_device, start_time)`` constraint on
    ``sessions`` as the sole dedup mechanism -- no application-level
    dedup-check-then-insert logic lives here (that would reintroduce a
    TOCTOU race under concurrent uploads). The insert is attempted
    directly; a resulting ``sqlite3.IntegrityError`` is caught here and
    translated into ``DuplicateSessionError``, carrying the
    ``session_id`` of the row that already occupies this
    ``(source_device, start_time)`` slot (looked up *after* the
    failure, never before it).

    The four inserts are split into private helpers (rather than
    inlined) so a mid-transaction failure can be simulated in tests by
    monkeypatching one of them -- ``sqlite3.Connection`` itself can't
    be monkeypatched (it's an immutable C type), so this is the seam
    that makes the chaos test possible without touching real DB
    internals.

    The HR anchor version log is updated next, in the same transaction
    (``_sync_anchor_versions``), so a refused or failed ingest leaves it
    untouched; then the session's load is computed from the rows just
    written and saved (``_save_session_load``, F017 AC8). A fault in that
    step propagates and rolls the whole upload back: the user ruled
    (2026-10-08) that a run is not stored without its load.

    ``after_write(conn)``, when given, runs last inside the same transaction
    (F020: an archive import writes its report row and the session's
    ``import_id`` there), so a fault in it rolls the session back with
    everything above. ``zone``, when given, is handed to
    ``_save_session_load`` as a keyword; when not, that call is made exactly
    as without it.

    ``laps``, when given, is the ``(laps, steps)`` pair ``mapping.to_laps``
    returned for the file (F025): ``replace_session_laps`` stores them and
    sets ``laps_read_at`` from ``laps_read_now()`` in the same transaction,
    before ``after_write``, so every upload path (``POST /sessions``, an F020
    archive import, an F022 sync) stores laps the same way. Two empty lists
    still set ``laps_read_at``. When not given, no lap row is written and
    ``laps_read_at`` stays NULL.

    After the laps and before ``after_write``, a running session's
    steady-stretch response summary is computed from the rows just stored and
    saved as its ``session_response`` row (``_save_session_response``, F037).
    It is the one step here whose ordinary fault does not refuse the upload
    (ruling R6): it runs under ``SAVEPOINT session_response``, and an
    ``Exception`` in it rolls back to the savepoint only and is logged naming
    the session, so the session, records, load and laps are stored with no
    summary row. A fault of the store itself (a locked, corrupt or full
    database) is the exception: it propagates and ``with conn:`` rolls the
    whole upload back, failing it as any store fault does (the athlete's
    ruling of 2026-11-18). ``_is_store_fault`` decides: an error SQLite
    raised is a store fault when its error code is BUSY, LOCKED, NOMEM,
    READONLY, IOERR, CORRUPT, FULL, CANTOPEN, PROTOCOL or NOTADB; an error
    in our own SQL (a missing column or table, a syntax error) carries
    SQLITE_ERROR and is an ordinary fault, so the run is stored; an error
    raised by hand with no code is judged by type (``OperationalError``,
    ``InternalError`` or a bare ``DatabaseError``).
    """
    load_kwargs = {} if zone is None else {"zone": zone}
    try:
        with conn:
            _insert_session(conn, session)
            _insert_records(conn, session.session_id, records)
            _insert_rr_intervals(conn, session.session_id, rr_intervals)
            _insert_quarantine_sidecar(conn, session.session_id, quarantine_values)
            resolved = _sync_anchor_versions(conn)
            _save_session_load(conn, session.session_id, resolved=resolved, **load_kwargs)
            if laps is not None:
                session_laps, session_steps = laps
                replace_session_laps(conn, session.session_id, session_laps, session_steps, laps_read_now())
            _save_session_response(conn, session.session_id)
            if after_write is not None:
                after_write(conn)
    except sqlite3.IntegrityError as exc:
        cur = conn.execute(
            "SELECT session_id FROM sessions WHERE source_device = ? AND start_time = ?",
            (session.source_device, session.start_time),
        )
        row = cur.fetchone()
        if row is None:
            # Not actually the dedup constraint -- e.g. a NOT NULL
            # violation (sessions.sport) blocked the insert before
            # anything committed. Fabricating a DuplicateSessionError
            # here would misattribute a real validation failure as a
            # 409 duplicate-upload response, so let the original
            # IntegrityError propagate instead.
            raise
        raise DuplicateSessionError(row[0]) from exc


def laps_read_now() -> str:
    """The ``laps_read_at`` clock (F025 reference section 2): now in UTC, ``isoformat()``.

    The one clock read for the column, used by ingest (``persist``) and the attach endpoint, so a
    test fixes the stored instant by replacing this function on the module.
    """
    return datetime.now(UTC).isoformat()


def replace_session_laps(
    conn: sqlite3.Connection,
    session_id: str,
    laps: Sequence[SessionLap],
    steps: Sequence[SessionWorkoutStep],
    read_at: str,
) -> None:
    """Replace one session's ``laps`` and ``workout_steps`` rows and set its ``laps_read_at``.

    Deletes both tables' rows for ``session_id``, inserts ``laps`` and ``steps`` in the order given
    (``workout_steps.seq`` numbers the steps from 0), then sets ``sessions.laps_read_at`` to
    ``read_at``. Writes no other table and no other session column. Opens no transaction of its
    own: the caller's (``persist``'s ``with conn:``) holds the write, so a fault rolls it back with
    the rest. Repeating a call with the same arguments leaves the same rows.
    """
    conn.execute("DELETE FROM laps WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM workout_steps WHERE session_id = ?", (session_id,))
    conn.executemany(
        """
        INSERT INTO laps (
            session_id, lap_index, start_t, end_t, timer_s, elapsed_s,
            distance_m, intensity, wkt_step_index, lap_trigger
        ) VALUES (
            :session_id, :lap_index, :start_t, :end_t, :timer_s, :elapsed_s,
            :distance_m, :intensity, :wkt_step_index, :lap_trigger
        )
        """,
        [{"session_id": session_id, **dataclasses.asdict(lap)} for lap in laps],
    )
    conn.executemany(
        """
        INSERT INTO workout_steps (
            session_id, seq, step_index, workout_name, step_name, intensity,
            duration_type, duration_value, target_type, target_value,
            target_low, target_high
        ) VALUES (
            :session_id, :seq, :step_index, :workout_name, :step_name, :intensity,
            :duration_type, :duration_value, :target_type, :target_value,
            :target_low, :target_high
        )
        """,
        [{"session_id": session_id, "seq": seq, **dataclasses.asdict(step)} for seq, step in enumerate(steps)],
    )
    conn.execute("UPDATE sessions SET laps_read_at = ? WHERE session_id = ?", (read_at, session_id))


def session_start_time(conn: sqlite3.Connection, session_id: str) -> str | None:
    """The stored ``start_time`` of ``session_id``, or ``None`` when no session has that id. One SELECT."""
    row = conn.execute("SELECT start_time FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    return None if row is None else row["start_time"]


def attach_session_laps(
    conn: sqlite3.Connection,
    session_id: str,
    laps: Sequence[SessionLap],
    steps: Sequence[SessionWorkoutStep],
) -> bool:
    """Replace a stored session's laps and steps from its file and set ``laps_read_at`` (F025 reference section 4).

    One ``BEGIN IMMEDIATE`` transaction, as ``apply_race_tags`` holds, takes the write lock, checks
    the session still exists and writes through ``replace_session_laps`` with ``laps_read_now()``;
    any fault rolls it back and propagates. Returns ``False``, writing nothing, when no session has
    ``session_id``. The caller has run ``init_schema`` and holds no open transaction.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        if session_start_time(conn, session_id) is None:
            conn.rollback()
            return False
        replace_session_laps(conn, session_id, laps, steps, laps_read_now())
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return True


def _child_tables() -> list[str]:
    """Every table other than ``sessions`` that carries a ``session_id``,
    read out of ``_SCHEMA_DDL`` rather than hand-listed.

    Derived for the same reason ``_expected_schema`` is: a hand-written
    list only ever holds the tables whoever edited it remembered, and a
    forgotten one leaves orphan rows behind a delete -- rows the next
    ingest of the same file cannot displace, which is a *worse* state
    than the 409 the delete route exists to relieve. Adding a table to
    the DDL with a ``session_id`` column is therefore all it takes to
    have ``delete_session`` clean it up.
    """
    return [
        table
        for table, columns in _expected_schema().items()
        if table != "sessions" and "session_id" in columns
    ]


def _delete_child_rows(conn: sqlite3.Connection, session_id: str) -> None:
    """Remove one session's rows from every child table.

    A private helper rather than an inlined loop for the same reason
    ``persist``'s four insert helpers are: it is the seam a test
    monkeypatches to simulate a mid-transaction failure, since
    ``sqlite3.Connection`` is an immutable C type and cannot be patched
    itself.
    """
    for table in _child_tables():
        # Table names come from the DDL, never from a caller; the
        # session_id -- which does -- is bound as a parameter.
        conn.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))


def delete_session(conn: sqlite3.Connection, session_id: str) -> bool:
    """Delete one session and all of its child rows in a single
    transaction. Returns ``True`` when a session row was removed and
    ``False`` when ``session_id`` did not exist, so the caller (the
    ``DELETE /sessions/{id}`` route) can turn that into a 404.

    **Children first, parent last, explicitly.** The DDL declares no
    ``ON DELETE`` action and ``get_connection`` runs
    ``PRAGMA foreign_keys = ON``, so deleting the parent first is not
    merely unsupported -- it raises ``IntegrityError``. Relying on a
    cascade was considered and rejected on those two facts read out of
    the code, not on SQLite's documented default (which is the opposite
    of what this connection does).

    This is a **hard** delete, deliberately. A tombstoned row would keep
    occupying its ``UNIQUE (source_device, start_time)`` slot and go on
    answering a re-upload with a 409 -- the exact problem the route
    exists to solve (F004, 2026-09-06 amendment: an athlete whose
    capture ingested during the upgrade window recovers by deleting the
    session and uploading the file again). Nothing here reclassifies or
    backfills anything; delete-and-re-ingest is the sanctioned recovery.

    ``with conn:`` is the whole atomicity story: SQLite opens an
    implicit transaction on the first DELETE and rolls it back if
    anything raises, so a failure part-way through leaves the session
    fully intact rather than stripped of its beats. The HR anchor version
    log is updated in the same transaction (``_sync_anchor_versions``),
    since the delete can change an effective value.
    """
    with conn:
        _delete_child_rows(conn, session_id)
        cur = conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
        # rowcount on the parent delete, rather than a preceding SELECT:
        # existence and removal are then decided by one statement inside
        # one transaction, so two concurrent deletes cannot both report
        # success (the second finds no row and returns False).
        deleted = cur.rowcount > 0
        if deleted:
            _sync_anchor_versions(conn)
        return deleted


#: The keys of one ``laps`` and one ``workout_steps`` entry of the detail (F025 reference section 2).
_LAP_DETAIL_KEYS = (
    "lap_index", "start_t", "end_t", "timer_s", "elapsed_s", "distance_m", "intensity", "wkt_step_index",
    "lap_trigger",
)
_STEP_DETAIL_KEYS = (
    "step_index", "workout_name", "step_name", "intensity", "duration_type", "duration_value", "target_type",
    "target_value", "target_low", "target_high",
)


def get_session_detail(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """Read one ingested session back in the canonical session/record/RR/context shape.

    Returns ``None`` when ``session_id`` doesn't exist so the caller
    (the ``GET /sessions/{id}`` route) can turn that into a 404. Does
    **not** include the quarantine sidecar -- that table is unrelated
    to the canonical schema (§2.3.6 keeps it deliberately separate).
    """
    cur = conn.execute(
        """
        SELECT session_id, athlete_id, start_time, sport, activity_tag,
               source_vendor, source_device, recording_interval, hr_source,
               rr_valid_fraction, quality_flags, summary, context,
               rmssd_precomputed, resting_rmssd_ms, hrv_source_tier, rr_source,
               import_id, laps_read_at
        FROM sessions WHERE session_id = ?
        """,
        (session_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None

    records_cur = conn.execute(
        """
        SELECT t, lat, lon, distance, speed, heart_rate, cadence, altitude,
               power, power_model, vertical_oscillation, ground_contact_time,
               gct_balance, step_length, temperature, gps_degraded, sample_quality
        FROM records WHERE session_id = ? ORDER BY t
        """,
        (session_id,),
    )
    records = [
        {
            "t": r["t"],
            "lat": r["lat"],
            "lon": r["lon"],
            "distance": r["distance"],
            "speed": r["speed"],
            "heart_rate": r["heart_rate"],
            "cadence": r["cadence"],
            "altitude": r["altitude"],
            "power": r["power"],
            "power_model": r["power_model"],
            "vertical_oscillation": r["vertical_oscillation"],
            "ground_contact_time": r["ground_contact_time"],
            "gct_balance": r["gct_balance"],
            "step_length": r["step_length"],
            "temperature": r["temperature"],
            "gps_degraded": _int_to_bool(r["gps_degraded"]),
            "sample_quality": _json_load(r["sample_quality"], default=[]),
        }
        for r in records_cur.fetchall()
    ]

    rr_cur = conn.execute(
        """
        SELECT seq, rr_ms, rr_source, rr_carrier, is_artefact
        FROM rr_intervals WHERE session_id = ? ORDER BY seq
        """,
        (session_id,),
    )
    rr_intervals = [
        {
            "seq": r["seq"],
            "rr_ms": r["rr_ms"],
            "rr_source": r["rr_source"],
            "rr_carrier": r["rr_carrier"],
            "is_artefact": _int_to_bool(r["is_artefact"]),
        }
        for r in rr_cur.fetchall()
    ]

    # F025: lap order and file order; seq numbers the steps in file order and is not served.
    laps = [
        {key: r[key] for key in _LAP_DETAIL_KEYS}
        for r in conn.execute(
            f"SELECT {', '.join(_LAP_DETAIL_KEYS)} FROM laps WHERE session_id = ? ORDER BY lap_index",
            (session_id,),
        )
    ]
    workout_steps = [
        {key: r[key] for key in _STEP_DETAIL_KEYS}
        for r in conn.execute(
            f"SELECT {', '.join(_STEP_DETAIL_KEYS)} FROM workout_steps WHERE session_id = ? ORDER BY seq",
            (session_id,),
        )
    ]

    return {
        "session_id": row["session_id"],
        "athlete_id": row["athlete_id"],
        "start_time": row["start_time"],
        "sport": row["sport"],
        "activity_tag": row["activity_tag"],
        "source_vendor": row["source_vendor"],
        "source_device": row["source_device"],
        "recording_interval": row["recording_interval"],
        "hr_source": row["hr_source"],
        "rr_valid_fraction": row["rr_valid_fraction"],
        "rmssd_precomputed": row["rmssd_precomputed"],
        # The resolved reading E003 reads regardless of tier. Distinct
        # from rmssd_precomputed above, which stays the device-only
        # audit -- a Tier-1 reading populates this and leaves that null.
        "resting_rmssd_ms": row["resting_rmssd_ms"],
        "hrv_source_tier": row["hrv_source_tier"],
        # Session-level (§2.2.3). The per-beat carrier of the same enum
        # is each entry's own "rr_source" under "rr_intervals" below.
        "rr_source": row["rr_source"],
        "quality_flags": _json_load(row["quality_flags"], default=[]),
        "summary": _json_load(row["summary"]),
        "context": _json_load(row["context"]),
        # F020: the archive import that stored the session; null for a
        # POST /sessions upload and for a row stored before the column.
        "import_id": row["import_id"],
        "records": records,
        "rr_intervals": rr_intervals,
        # F025: null until the session's laps are read from a file, at
        # ingest or by PUT /sessions/{id}/laps; empty lists until then.
        "laps": laps,
        "workout_steps": workout_steps,
        "laps_read_at": row["laps_read_at"],
        # F030: the linked strava_activities row not deleted in Strava, or null.
        "strava": _session_strava(conn, session_id),
    }


def read_latest_step_targets(
    conn: sqlite3.Connection, workout_names: Iterable[str], fastest: Collection[str] = ()
) -> dict[str, tuple[str, str, float, float]]:
    """The latest stored Garmin step target per workout name (F044), read-only.

    For each name, the latest running session (by its parsed ``start_time`` instant) holding a
    ``workout_steps`` row with that exact ``workout_name``, ``intensity = 'active'``,
    ``target_type = 'speed'`` and both ``target_low`` and ``target_high`` above zero (an end of 0 has
    no pace, as ``threshold_pace.workout_targets`` reads the same columns). The value is
    ``(session_id, start_time as stored, slow end m/s, fast end m/s)`` of one such step of that
    session, the pair put in order (a step stored low > high is read swapped): for a name in
    ``fastest``, the step with the highest fast end (a tie goes to the lowest ``seq``); for every
    other name, the first by ``seq``. A name with no such step is absent.

    ``start_time`` is parsed with ``datetime.fromisoformat`` before ordering, so rows stored with
    different UTC offsets order by instant, not by text. One SELECT; writes nothing and opens no
    transaction. The caller owns ``conn``.
    """
    names = list(dict.fromkeys(workout_names))
    if not names:
        return {}
    placeholders = ", ".join("?" for _ in names)
    rows = conn.execute(
        f"""
        SELECT w.workout_name, w.session_id, s.start_time, w.seq, w.target_low, w.target_high
        FROM workout_steps AS w JOIN sessions AS s ON s.session_id = w.session_id
        WHERE w.workout_name IN ({placeholders}) AND s.{_SPORT_IS_RUNNING}
          AND w.intensity = 'active' AND w.target_type = 'speed'
          AND w.target_low > 0 AND w.target_high > 0
        """,
        names,
    ).fetchall()
    fastest_names = set(fastest)
    best: dict[str, tuple] = {}
    for name, session_id, start_time, seq, first, second in rows:
        low, high = min(first, second), max(first, second)
        # Latest session first (session_id breaks an equal instant), then the step rule.
        step_key = (high, -seq) if name in fastest_names else (-seq,)
        key = (datetime.fromisoformat(start_time), session_id, step_key)
        if name not in best or key > best[name][0]:
            best[name] = (key, (session_id, start_time, float(low), float(high)))
    return {name: value for name, (_, value) in best.items()}


def read_hrv_rows(conn: sqlite3.Connection, start_iso: str, end_iso: str) -> list[sqlite3.Row]:
    """Read every session's resting-HRV columns over a UTC ``start_time`` range.

    The read behind F005's trend. Returns the four columns the trend consumes
    -- ``session_id``, ``start_time``, ``resting_rmssd_ms``, ``hrv_source_tier``
    -- as ``sqlite3.Row`` objects (``get_connection`` sets the row factory), so
    the consumer reads them **by key**, never by index. Rows are ordered by
    ``start_time`` ascending.

    **The range is UTC and inclusive at both bounds.** ``sessions.start_time``
    is stored as ``datetime.isoformat()`` on an aware UTC value
    (``mapping.py``), i.e. ``2026-01-01T00:00:00+00:00`` -- so callers build
    ``start_iso`` / ``end_iso`` with ``isoformat()`` on aware UTC datetimes and
    the comparison is a like-for-like string comparison against the stored
    spelling. Never hand a ``Z``-suffixed bound in: it does not compare
    correctly against ``+00:00``.

    **Bucketing into local days happens in Python, not here.** SQLite's
    ``date()``/``datetime()`` know fixed offsets and ``localtime`` but not
    IANA zones with DST, so the caller pads the range by at least +/-26 hours
    (UTC+14 through UTC-12) and buckets each row with ``astimezone(zone)``
    afterwards. This function deliberately does no day arithmetic.

    **No tier filter.** A row inside the range with no reading (``hrv_source_tier``
    and ``resting_rmssd_ms`` both null) or inside the pre-amendment window
    (``PRE_AMENDMENT_WINDOW_PREDICATE``) is returned too: the trend lists such
    rows as *excluded with a reason* rather than never seeing them, because
    ``research/00`` PRIN-12 requires a verdict to be reproducible by hand from
    its response, the unserved inputs being PRIN-12's OPEN exceptions
    (PRIN-24, PRIN-27). Selection is the consumer's decision.

    The ``sessions_start_time`` index (``_ensure_session_lookup_indexes``)
    can serve this range.
    """
    cur = conn.execute(
        """
        SELECT session_id, start_time, resting_rmssd_ms, hrv_source_tier
        FROM sessions
        WHERE start_time >= ? AND start_time <= ?
        ORDER BY start_time
        """,
        (start_iso, end_iso),
    )
    return cur.fetchall()


def earliest_hrv_reading(conn: sqlite3.Connection, tiers: Sequence[str]) -> str | None:
    """The stored ``start_time`` of the earliest *reading* in the store, or
    ``None`` when there is none -- the one scalar F005's trend reads beside
    ``read_hrv_rows`` (T096, review cycle 3 G13).

    Why it exists: the coverage-gap rule must tell "no earlier reading
    exists" (a new athlete's first capture -- not a gap) from "no earlier
    reading was *read*" (a layoff longer than the 126 days the route reads
    back -- a gap), and the rows alone cannot, since the latest pre-layoff
    reading lies before the first row. This answers the question without
    widening the row read: the earliest reading precedes the rows' span
    exactly when a layoff does. ``MIN`` over the ISO ``+00:00`` spelling is
    chronological for the same reason ``read_hrv_rows``'s range compare is.

    **A reading, not a stored row**, screened here as
    ``hrv_trend._exclusion_reason`` screens rows in Python: a tier the enum
    names (``tiers``, the consumer's ``TIER_FIDELITY``, passed in so this
    module does not import the metric), and a value ``ln`` can take -- a
    null value is the pre-amendment window (``PRE_AMENDMENT_WINDOW_PREDICATE``)
    or an ordinary session, ``> 0`` refuses zero and negatives, and
    ``< 1e999`` refuses ``+inf`` (the literal is beyond REAL's range and
    SQLite reads it as infinity; there is no ``isfinite`` in SQL). ``nan``
    never reaches the comparison: SQLite stores it as ``NULL``. Counting a
    stored row here would report a new athlete's first capture as the end
    of a layoff.
    """
    placeholders = ", ".join("?" for _ in tiers)
    cur = conn.execute(
        f"""
        SELECT MIN(start_time)
        FROM sessions
        WHERE hrv_source_tier IN ({placeholders})
          AND resting_rmssd_ms > 0 AND resting_rmssd_ms < 1e999
        """,
        tuple(tiers),
    )
    return cur.fetchone()[0]


def read_session_feature_inputs(conn: sqlite3.Connection, session_id: str) -> tuple[dict, list[dict]] | None:
    """Read what ``metrics.session_features.compute_session_features`` consumes for one session.

    Returns ``None`` when ``session_id`` does not exist, so the features route
    can serve the same 404 as ``GET /sessions/{id}``. Otherwise a pair: the
    session mapping with exactly the keys ``session_id``, ``sport``,
    ``quality_flags`` (JSON-decoded, ``[]`` when null) and ``context``
    (JSON-decoded, ``{}`` when null; the ``env_*`` values live there), and the
    records the transform reads -- ``t``, ``distance``, ``speed``,
    ``altitude``, ``heart_rate``, ``cadence``, ``power``, ``power_model``,
    ``gps_degraded`` and ``sample_quality`` (JSON-decoded) -- ``ORDER BY t,
    rowid``, so records with equal ``t`` keep stored order (F013 reference,
    section 2). Nothing else is selected: no other session column reaches the
    features response through this reader, and ``get_session_detail`` and its
    ordering are untouched. Read-only: no ``init_schema``, no write.
    """
    cur = conn.execute(
        "SELECT session_id, sport, quality_flags, context FROM sessions WHERE session_id = ?",
        (session_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    session = {
        "session_id": row["session_id"],
        "sport": row["sport"],
        "quality_flags": _json_load(row["quality_flags"], default=[]),
        "context": _json_load(row["context"], default={}) or {},
    }

    records_cur = conn.execute(
        """
        SELECT t, distance, speed, altitude, heart_rate, cadence, power, power_model,
               gps_degraded, sample_quality
        FROM records WHERE session_id = ? ORDER BY t, rowid
        """,
        (session_id,),
    )
    rows = [
        {
            "t": r["t"],
            "distance": r["distance"],
            "speed": r["speed"],
            "altitude": r["altitude"],
            "heart_rate": r["heart_rate"],
            "cadence": r["cadence"],
            "power": r["power"],
            "power_model": r["power_model"],
            "gps_degraded": _int_to_bool(r["gps_degraded"]),
            "sample_quality": _json_load(r["sample_quality"], default=[]),
        }
        for r in records_cur.fetchall()
    ]
    return session, rows


def write_profile_entries(
    conn: sqlite3.Connection,
    values: Mapping[str, object],
    set_at: str | None = None,
    *,
    settings: Mapping[str, object] | None = None,
) -> str:
    """Write the athlete's entered profile values, one ``profile_entries`` row per field.

    ``values`` maps a field of ``profile.ENTERED_FIELDS`` to its entered value,
    or to ``None``, which writes a clear (a row whose value is NULL). Every row
    of one call shares ``set_at`` (an ISO timestamp; default: now in UTC,
    ``isoformat()``), which is returned. ``settings`` optionally maps
    ``display_name`` (a string or ``None``) and ``units`` (a ``UnitPrefs``
    mapping) to their new values on the athlete-settings row. A field outside
    ``ENTERED_FIELDS``, or a settings key outside ``SETTINGS_FIELDS``, raises
    ``ValueError`` before anything is written; the rows and the settings change
    of one call are one transaction. An empty ``values`` with no ``settings``
    still runs that transaction but adds no row. Values are not validated here:
    ``PATCH /me`` screens them and calls this. The caller has run
    ``init_schema``, as ``persist``'s callers do. The HR anchor version log is
    updated in the same transaction (``_sync_anchor_versions``).
    """
    unknown = sorted(set(values) - set(profile_module.ENTERED_FIELDS))
    if unknown:
        raise ValueError(f"not an entered profile field: {', '.join(unknown)}")
    settings = dict(settings or {})
    unknown_settings = sorted(set(settings) - set(SETTINGS_FIELDS))
    if unknown_settings:
        raise ValueError(f"not an athlete setting: {', '.join(unknown_settings)}")
    if set_at is None:
        set_at = datetime.now(UTC).isoformat()
    with conn:
        if "display_name" in settings:
            conn.execute(f"UPDATE {ATHLETE_SETTINGS_TABLE} SET display_name = ?", (settings["display_name"],))
        if "units" in settings:
            conn.execute(f"UPDATE {ATHLETE_SETTINGS_TABLE} SET units = ?", (_json_dump(settings["units"]),))
        conn.executemany(
            f"INSERT INTO {PROFILE_ENTRIES_TABLE} (field, value, set_at) VALUES (?, ?, ?)",
            [(field, _json_dump(value), set_at) for field, value in values.items()],
        )
        _sync_anchor_versions(conn)
    return set_at


def read_profile_inputs(conn: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    """Read what ``profile.resolve`` consumes: every stored session's profile columns and
    every entered-value row.

    Returns a pair. The sessions: one mapping per stored session with exactly
    ``session_id``, ``start_time``, ``upload_order``, ``sport`` and the six
    ``profile.FIT_FIELDS`` columns, ``ORDER BY start_time, upload_order``. The
    entries: one mapping per ``profile_entries`` row with ``entry_id``,
    ``field``, ``value`` (JSON-decoded, ``None`` for a clear) and ``set_at``,
    ``ORDER BY entry_id``. Read-only: no ``init_schema``, no write; nothing is
    cached, so the profile is recomputed from whatever is stored when read.
    """
    columns = ("session_id", "start_time", "upload_order", "sport", *profile_module.FIT_FIELDS)
    sessions = [
        {c: r[c] for c in columns}
        for r in conn.execute(
            f"SELECT {', '.join(columns)} FROM sessions ORDER BY start_time, upload_order"
        ).fetchall()
    ]
    return sessions, _read_profile_entries(conn)


def _read_profile_entries(conn: sqlite3.Connection) -> list[dict]:
    """The entries half of ``read_profile_inputs``: every ``profile_entries`` row, ``ORDER BY entry_id``."""
    return [
        {
            "entry_id": r["entry_id"],
            "field": r["field"],
            "value": _json_load(r["value"]),
            "set_at": r["set_at"],
        }
        for r in conn.execute(
            f"SELECT entry_id, field, value, set_at FROM {PROFILE_ENTRIES_TABLE} ORDER BY entry_id"
        ).fetchall()
    ]


def _read_anchor_log(conn: sqlite3.Connection) -> dict[str, tuple[object, int]]:
    """The anchor version log as ``{anchor: (value, version)}``, value JSON-decoded."""
    return {
        r["anchor"]: (_json_load(r["value"]), r["version"])
        for r in conn.execute(f"SELECT anchor, value, version FROM {ANCHOR_VERSIONS_TABLE}")
    }


def _write_anchor_log(
    conn: sqlite3.Connection, changes: Mapping[str, profile_module.AnchorLogChange]
) -> None:
    """Set the version log rows ``profile.next_versions`` returned. A private helper so a
    test can fail the transaction straight after the log write."""
    conn.executemany(
        f"""
        INSERT INTO {ANCHOR_VERSIONS_TABLE} (anchor, value, version, source, source_session_id)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (anchor) DO UPDATE SET
            value = excluded.value, version = excluded.version,
            source = excluded.source, source_session_id = excluded.source_session_id
        """,
        [
            (field, _json_dump(c.value), c.version, c.source, c.source_session_id)
            for field, c in changes.items()
        ],
    )


def _sync_anchor_versions(conn: sqlite3.Connection) -> dict[str, profile_module.FieldValue]:
    """Recompute the four HR anchors from what is stored and move each one's version
    when its served value differs from the value the log holds. Returns the
    resolved profile it read, so ``persist`` can hand it to ``_save_session_load``
    rather than read the profile inputs a second time in the same transaction.

    Called inside the transaction of every write that can change an effective
    value -- ``persist``, ``delete_session`` and ``write_profile_entries`` -- so
    the log sees each change, including one a later write reverses before
    anything reads it, and by ``init_schema`` to repair a store those paths did
    not keep. An unavailable anchor leaves its row untouched, so
    188, unavailable, 188 keeps one version. Commits nothing itself.

    The reads here must share one transaction with the log write: the three
    write paths call it inside theirs, and ``init_schema`` opens ``BEGIN
    IMMEDIATE`` first. Read in autocommit, a write committed by another
    connection between the input read and the log read is logged with the older
    value under a new version.
    """
    sessions, entries = read_profile_inputs(conn)
    resolved = profile_module.resolve(sessions, entries)
    _write_anchor_log(conn, profile_module.next_versions(resolved, _read_anchor_log(conn)))
    return resolved


def read_hr_anchors(conn: sqlite3.Connection) -> dict[str, profile_module.Anchor]:
    """The four HR anchors as ``profile.anchors`` serves them: the effective values under
    the ordering rule, each served one with its version from the log.

    Read-only. Raises ``ValueError`` when the log does not hold a served value,
    which only a write outside ``persist``, ``delete_session`` and
    ``write_profile_entries`` can cause; ``init_schema`` repairs such a store.
    """
    sessions, entries = read_profile_inputs(conn)
    resolved = profile_module.resolve(sessions, entries)
    return profile_module.anchors(resolved, _read_anchor_log(conn))


# The contract's UnitPrefs defaults, which a seeded athlete-settings row carries.
DEFAULT_UNITS: dict[str, str] = {"distance": "km", "pace": "min_per_km", "temperature": "c"}

# The athlete-settings columns ``write_profile_entries`` can change (``id`` and ``created_at`` never change).
SETTINGS_FIELDS: tuple[str, ...] = ("display_name", "units")


def _seed_athlete_settings(conn: sqlite3.Connection) -> None:
    """Insert the one athlete-settings row when the table has none: a new random ``id``,
    ``display_name`` NULL, ``units`` the contract's ``UnitPrefs`` defaults
    (``DEFAULT_UNITS``) and ``created_at`` now in UTC. A store that has the row keeps it, so
    ``id`` and ``created_at`` do not change across restarts. Commits nothing itself."""
    conn.execute(
        f"""
        INSERT INTO {ATHLETE_SETTINGS_TABLE} (id, display_name, units, created_at)
        SELECT ?, NULL, ?, ? WHERE NOT EXISTS (SELECT 1 FROM {ATHLETE_SETTINGS_TABLE})
        """,
        (uuid.uuid4().hex, _json_dump(DEFAULT_UNITS), datetime.now(UTC).isoformat()),
    )


def read_athlete(
    conn: sqlite3.Connection,
) -> tuple[dict, dict[str, profile_module.FieldValue], dict[str, profile_module.Anchor]]:
    """What ``GET /me`` serves, read in one snapshot: the athlete-settings row (``id``,
    ``display_name``, ``units`` JSON-decoded, ``created_at``), every profile field as
    ``profile.resolve`` computes it, and the four HR anchors as ``read_hr_anchors`` serves them.

    Read-only: the reads share one deferred transaction, which is rolled back, so a write
    landing between them cannot pair the fields of one state with the anchors of another.
    Raises ``ValueError`` when there is no settings row or when ``read_hr_anchors`` raises;
    ``init_schema`` seeds the row and repairs the anchor log, so either means a store that
    has not been through it since an out-of-band write.
    """
    conn.execute("BEGIN")
    try:
        row = conn.execute(
            f"SELECT id, display_name, units, created_at FROM {ATHLETE_SETTINGS_TABLE}"
        ).fetchone()
        if row is None:
            raise ValueError(f"no {ATHLETE_SETTINGS_TABLE} row; init_schema seeds it")
        settings = {
            "id": row["id"],
            "display_name": row["display_name"],
            "units": _json_load(row["units"]),
            "created_at": row["created_at"],
        }
        sessions, entries = read_profile_inputs(conn)
        resolved = profile_module.resolve(sessions, entries)
        served = read_hr_anchors(conn)
    finally:
        conn.rollback()
    return settings, resolved, served


# ---------------------------------------------------------------------------
# F017: the saved per-session load
#
# Appended below the earlier readers with its own import, as the features
# reader is, so the lines cited above stay in place.
# ---------------------------------------------------------------------------
from runcoach_api.metrics import session_features
from runcoach_api.metrics.session_load import ANCHOR_FIELDS as _LOAD_FIELDS
from runcoach_api.metrics.session_load import EMPTY_VALUE as _EMPTY_LOAD_VALUE
from runcoach_api.metrics.session_load import compute_session_load
from runcoach_api.metrics.session_load import strava_link_can_exclude as _strava_link_can_exclude

# The saved-load table's name, for callers and tests that address it.
SESSION_LOADS_TABLE = "session_loads"


def _from_session_file(value, session_id: str) -> dict:
    """One ``inputs.<field>`` block: the value the session's own file carried, or no value."""
    if value is None:
        return dict(_EMPTY_LOAD_VALUE)
    return {
        "value": value,
        "source": "session_file",
        "session_id": session_id,
        "anchor_version": None,
        "anchor_unavailable": None,
    }


def read_session_load_inputs(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """Read what ``metrics.session_load.compute_session_load`` consumes for one stored session.

    Returns ``None`` when ``session_id`` does not exist. Otherwise the inputs
    mapping that module documents: ``session_id``, ``sport``, ``activity_tag``,
    ``hr_source``, ``quality_flags`` (JSON-decoded, ``[]`` when null),
    ``timer_time_s``, ``segment_rows`` and ``features`` (F013's
    ``session_features.segment_rows`` and ``compute_session_features`` over
    the records ``read_session_feature_inputs`` returns), and per HR field
    (``resting_hr_bpm``, ``max_hr_bpm``, ``threshold_hr_bpm``, ``sex``) the
    value the session's own file carried as a ``session_file`` block, or an
    empty block when the file carried none, and ``strava``: the
    ``strava_activities`` row linked to the session and not
    ``deleted_in_strava``, as ``{activity_type, activity_id}``, or None (F031;
    every path that builds a load body reads it here, so the upload, the
    recompute and the one-time fill agree). It is None, unread, for a session
    ``session_load.strava_link_can_exclude`` says no link can exclude. Read-only, and it runs inside an
    open transaction when ``persist`` calls it, so it opens none itself and
    sees the uncommitted rows.
    """
    cur = conn.execute(
        f"SELECT session_id, sport, activity_tag, hr_source, quality_flags, timer_time_s, "
        f"{', '.join(_LOAD_FIELDS)} FROM sessions WHERE session_id = ?",
        (session_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    feature_inputs = read_session_feature_inputs(conn, session_id)
    if feature_inputs is None:
        return None
    session, rows = feature_inputs
    inputs = {
        "session_id": row["session_id"],
        "sport": row["sport"],
        "activity_tag": row["activity_tag"],
        "hr_source": row["hr_source"],
        "quality_flags": _json_load(row["quality_flags"], default=[]),
        "timer_time_s": row["timer_time_s"],
        "segment_rows": session_features.segment_rows(session, rows),
        "features": session_features.compute_session_features(session, rows),
    }
    for field_name in _LOAD_FIELDS:
        inputs[field_name] = _from_session_file(row[field_name], row["session_id"])
    # A link cannot change the body of a session the rule never excludes (not running, or a declared
    # capture: a night among them), so its read is skipped and ``strava`` is None.
    strava = None
    if _strava_link_can_exclude(row["sport"], row["activity_tag"]):
        strava = conn.execute(
            "SELECT activity_type, activity_id FROM strava_activities"
            " WHERE linked_session_id = ? AND deleted_in_strava = 0",
            (session_id,),
        ).fetchone()
    inputs["strava"] = None if strava is None else {"activity_type": strava[0], "activity_id": strava[1]}
    return inputs


def _write_session_load(conn: sqlite3.Connection, session_id: str, body: Mapping[str, object]) -> None:
    """Insert one session's load row: ``load_value`` and ``load_reason`` mirror the body's
    ``session_load.value`` and ``session_load.unavailable``; ``body`` is the whole body as JSON.

    A plain INSERT, so a second save for one session fails loudly
    (``sqlite3.IntegrityError`` on the primary key) rather than replacing a
    saved load: only ``recompute_session_load`` replaces one, through its own
    writer (``_replace_session_load``).
    """
    session_load = body.get("session_load") or {}
    conn.execute(
        f"INSERT INTO {SESSION_LOADS_TABLE} (session_id, load_value, load_reason, body) VALUES (?, ?, ?, ?)",
        (
            session_id,
            session_load.get("value"),  # type: ignore[union-attr]
            session_load.get("unavailable"),  # type: ignore[union-attr]
            json.dumps(body),
        ),
    )


def _from_anchor(anchor: profile_module.Anchor) -> dict:
    """One ``inputs.<field>`` block for a field the file lacked: the anchor's value and version,
    or an empty block carrying F016's reason (``missing`` or ``order_conflict``)."""
    if anchor.reason is not None:
        return {**_EMPTY_LOAD_VALUE, "anchor_unavailable": anchor.reason}
    return {
        "value": anchor.value,
        "source": "anchor",
        "session_id": None,
        "anchor_version": anchor.version,
        "anchor_unavailable": None,
    }


def _save_session_load(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    resolved: Mapping[str, profile_module.FieldValue] | None = None,
    zone: ZoneInfo | None = None,
) -> None:
    """Compute and save the stored session's load inside the caller's transaction (F017 AC8).

    Reads the inputs (``read_session_load_inputs``), fills each field the
    session's own file lacked (``_fill_by_run_date``: resting, max and
    threshold HR with the setting in effect on the run's date, F021 AC2 and
    AC4, through ``hr_history.borrow``; ``sex`` from today's anchor, as
    F017's ruling R1 with C1 has it), calls ``compute_session_load`` and
    writes the row (``_write_session_load``). An anchor F016 marks ``missing``
    or ``order_conflict`` is no value, and the block's ``anchor_unavailable``
    carries that reason. ``persist`` calls it right after
    ``_sync_anchor_versions`` inside its ``with conn:`` and passes that sync's
    ``resolved`` profile, so the anchors come from ``profile.anchors(resolved,
    log)`` without a second profile read, and the one-time fill
    (``_fill_session_loads``) passes ``init_schema``'s sync's; a caller without
    one leaves ``resolved`` None and the profile is read here once. Every read
    shares the caller's open transaction, so it sees the rows just written and
    the log the sync just moved. It is the seam a test patches to force a
    fault, which rolls the whole upload, or the whole startup, back. Never
    calls ``read_athlete``, whose ``BEGIN`` fails inside an open transaction.

    ``zone`` is the athlete's zone as a caller captured it (an archive import
    reads the config once per job, not once per file); without it the
    configured ``athlete_timezone`` is read. It sets the run's local date,
    which the dated entries are compared against. A run after every stored
    file, with no entry dated after that file's local date, is saved as F017
    saved it (F021 AC3).
    """
    _write_session_load(conn, session_id, _session_load_body(conn, session_id, resolved=resolved, zone=zone))


def _session_load_body(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    resolved: Mapping[str, profile_module.FieldValue] | None = None,
    zone: ZoneInfo | None = None,
) -> dict:
    """The load body ``_save_session_load`` saves and ``recompute_session_load`` replaces, computed
    as that docstring says; writes nothing. An anchor log that does not hold a served value raises
    ``AnchorLogOutOfStepError`` (a ``ValueError``), which only a write outside the app's write
    paths causes."""
    inputs = read_session_load_inputs(conn, session_id)
    if inputs is None:
        raise ValueError(f"session {session_id} is not stored; nothing to compute a load from")
    if any(inputs[field_name]["value"] is None for field_name in _LOAD_FIELDS):
        if resolved is None:
            resolved = profile_module.resolve(*read_profile_inputs(conn))
        try:
            anchors = profile_module.anchors(resolved, _read_anchor_log(conn))
        except ValueError as exc:
            raise AnchorLogOutOfStepError(str(exc)) from exc
        _fill_by_run_date(conn, session_id, inputs, resolved, anchors, zone)
    return compute_session_load(inputs)


class SessionLoadFillError(RuntimeError):
    """The one-time fill could not compute or save one session's load; the message names the
    session, and the cause is chained. Raised out of ``init_schema``, so startup stops."""


def _fill_session_loads(
    conn: sqlite3.Connection, *, resolved: Mapping[str, profile_module.FieldValue] | None = None
) -> None:
    """Save a load for every stored session that has none, as an upload would (F017 AC8; user
    rulings 2026-10-08 and 2026-10-09): the one-time fill for sessions stored before F017.

    One LEFT JOIN selects the sessions with no ``session_loads`` row, oldest
    first, so a store the write paths kept (every ``persist`` saves a load) costs
    one SELECT and the fill is idempotent by selection: ``init_schema`` runs it
    at every startup, on every upload and in the test seeders. For each such
    session: ``timer_time_s`` is copied from the stored ``summary.duration_s``
    (the FIT timer time its upload saved) when the column is null and the value
    is a finite number, as ``mapping`` reads that field (a bool, a string or a
    list stays null); then ``_save_session_load`` computes the load from the
    stored rows, the session's own file values first and else the setting in
    effect on the run's date (``resolved``, the sync ``init_schema`` just ran,
    supplies today's anchors for the fallback), and saves it.
    No other column is written.

    A fault computing or saving one session's load raises
    ``SessionLoadFillError`` naming that session, from the cause; the caller's
    transaction rolls back, so the timer-time copies go with it and the next
    start meets the same store. Commits nothing itself.
    """
    rows = conn.execute(
        f"""
        SELECT s.session_id, s.timer_time_s, s.summary
        FROM sessions s
        LEFT JOIN {SESSION_LOADS_TABLE} l USING (session_id)
        WHERE l.session_id IS NULL
        ORDER BY s.start_time, s.upload_order, s.session_id
        """
    ).fetchall()
    for row in rows:
        session_id = row["session_id"]
        try:
            if row["timer_time_s"] is None:
                duration = (_json_load(row["summary"]) or {}).get("duration_s")
                if isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(duration):
                    conn.execute(
                        "UPDATE sessions SET timer_time_s = ? WHERE session_id = ?", (float(duration), session_id)
                    )
            _save_session_load(conn, session_id, resolved=resolved)
        except Exception as exc:
            raise SessionLoadFillError(
                f"startup could not fill the saved load of session {session_id}: {exc}"
            ) from exc


def read_session_load_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every stored session with its saved load, for the chart (F018, spec/03 section 3.5).

    One statement, so the rows are one snapshot of the store: ``session_id``,
    ``start_time``, ``load_value`` and ``load_reason`` (the last two as
    ``_write_session_load`` mirrored them from the body), ordered by
    ``start_time`` then ``session_id``, which is the order the chart lists a
    day's sessions in. No ``BEGIN``: a read inside a caller's open
    transaction is fine, and a lone read needs none.

    A LEFT JOIN, deliberately: a session with no saved row comes back with
    both load columns null rather than vanishing. Every persist saves a row
    and startup's fill covers earlier sessions, so after startup that row
    cannot occur; the route turns one into a named 500 instead of a chart
    that silently omits a run, which an inner join would hide.
    """
    return conn.execute(
        f"""
        SELECT s.session_id, s.start_time, l.load_value, l.load_reason
        FROM sessions s
        LEFT JOIN {SESSION_LOADS_TABLE} l USING (session_id)
        ORDER BY s.start_time, s.session_id
        """
    ).fetchall()


def read_session_load_body(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """The body saved for the session (at its upload, or by its last recompute), JSON-decoded, or
    ``None`` when the store holds no load for that id (F017).

    One SELECT on ``SESSION_LOADS_TABLE``; no anchor and no session row is
    read, so the body comes back exactly as it was saved. No ``BEGIN``, as
    with ``read_session_load_rows``.
    """
    row = conn.execute(
        f"SELECT body FROM {SESSION_LOADS_TABLE} WHERE session_id = ?", (session_id,)
    ).fetchone()
    return None if row is None else json.loads(row["body"])


def session_exists(conn: sqlite3.Connection, session_id: str) -> bool:
    """Whether the ``sessions`` table holds ``session_id``: one SELECT, no ``BEGIN``, nothing else read."""
    return conn.execute("SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)).fetchone() is not None


def session_load_row_exists(conn: sqlite3.Connection, session_id: str) -> bool:
    """Whether ``SESSION_LOADS_TABLE`` holds a row for ``session_id``, whatever its body: one SELECT, no
    ``BEGIN``, nothing else read. Tells a saved body of JSON ``null`` (which ``read_session_load_body``
    reads as ``None``) from no saved load at all."""
    return (
        conn.execute(f"SELECT 1 FROM {SESSION_LOADS_TABLE} WHERE session_id = ?", (session_id,)).fetchone()
        is not None
    )


# ---------------------------------------------------------------------------
# F019: the session list
#
# Appended below the earlier readers with its own import, as the load
# readers are, so the lines cited above stay in place.
# ---------------------------------------------------------------------------
from runcoach_api.metrics.segments import TOTALS_COLUMNS as _TOTALS_COLUMNS


class SessionStoreOutOfStepError(ValueError):
    """``sessions`` lacks a column ``read_session_page`` selects: the store has not been through
    ``init_schema`` since the column was added, so a restart repairs it. The message names the
    column. A row whose stored JSON does not decode is not this error."""


def read_session_page(
    conn: sqlite3.Connection,
    *,
    limit: int,
    before: tuple[str, str] | None = None,
    include_nights: bool = False,
    day: tuple[str | None, str | None] | None = None,
) -> list[dict]:
    """Up to ``limit + 1`` session rows for ``GET /sessions``, newest first (F019 AC1, AC3).

    Ordered by ``start_time`` descending then ``session_id`` descending, the
    order the list serves. ``before`` is the last served row's stored
    ``(start_time, session_id)``: only rows after it in that order are
    returned, a keyset rather than an offset, so a session inserted or
    deleted between two pages repeats or skips nothing. The extra row says
    whether a next page exists; ``metrics.session_list.page`` drops it. One
    statement, no ``BEGIN``. Each row carries ``session_id``, ``start_time``,
    ``sport``, ``activity_tag``, ``name``, ``quality_flags`` (JSON-decoded,
    ``[]`` when null) and ``context`` (JSON-decoded, ``{}`` when null).

    Unless ``include_nights`` is true, rows tagged ``overnight_hrv`` are
    left out in the ``WHERE`` (F028 AC6), and a row with no tag is kept, so
    the page is the page of the same store without its nights. A ``before``
    that names a night is still a position in the order: the rows after it
    are returned.

    ``day`` is ``(start, end)`` from ``session_list.local_day_bounds``: only
    rows with ``start <= start_time < end`` are returned, compared as text
    because both bounds and every stored ``start_time`` are spelled
    ``datetime.isoformat()`` of an aware UTC value (``+00:00``). A ``None``
    bound is open. It combines with ``before`` and ``include_nights`` in the
    same ``WHERE``, so the paging is the paging of that day's rows.

    Raises ``SessionStoreOutOfStepError`` naming the column when ``sessions``
    lacks one the select names (a store that has not been through
    ``init_schema`` since the ``name`` column was added), so the route can
    serve the named 500 ``get_me`` serves. Every other
    ``sqlite3.OperationalError`` (a store with no tables), and the
    ``json.JSONDecodeError`` of a row whose ``quality_flags`` or ``context``
    does not decode, passes through as the bare 500 every route gives:
    a restart repairs neither.
    """
    clauses: list[str] = []
    params: dict[str, object] = {"limit": limit + 1}
    if before is not None:
        clauses.append("(start_time < :st OR (start_time = :st AND session_id < :sid))")
        params["st"], params["sid"] = before
    if not include_nights:
        clauses.append("(activity_tag IS NULL OR activity_tag <> :night_tag)")
        params["night_tag"] = OVERNIGHT_TAG
    if day is not None:
        day_start, day_end = day
        if day_start is not None:
            clauses.append("start_time >= :day_start")
            params["day_start"] = day_start
        if day_end is not None:
            clauses.append("start_time < :day_end")
            params["day_end"] = day_end
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    try:
        rows = conn.execute(
            f"""
            SELECT session_id, start_time, sport, activity_tag, name, quality_flags, context
            FROM sessions {where}
            ORDER BY start_time DESC, session_id DESC
            LIMIT :limit
            """,
            params,
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such column" in str(exc):
            raise SessionStoreOutOfStepError(str(exc)) from exc
        raise
    return [
        {
            "session_id": r["session_id"],
            "start_time": r["start_time"],
            "sport": r["sport"],
            "activity_tag": r["activity_tag"],
            "name": r["name"],
            "quality_flags": _json_load(r["quality_flags"], default=[]),
            "context": _json_load(r["context"], default={}) or {},
        }
        for r in rows
    ]


def read_session_totals_rows(conn: sqlite3.Connection, session_id: str) -> list[sqlite3.Row]:
    """The ``segments.TOTALS_COLUMNS`` rows of one session for ``segments.recorded_totals`` (F019 AC6).

    ``ORDER BY t, rowid``, exactly as ``read_session_feature_inputs`` orders the
    records the features route reads, so the two paths see one row order and
    their totals agree. Served by the ``records (session_id, t)`` index. The
    caller skips a session not stored as running; its numbers are null
    without a read. Read-only, no ``BEGIN``.
    """
    columns = ", ".join(_TOTALS_COLUMNS)
    return conn.execute(
        f"SELECT {columns} FROM records WHERE session_id = ? ORDER BY t, rowid", (session_id,)
    ).fetchall()


# ---------------------------------------------------------------------------
# F021: dated HR entries (/me/hr-history)
#
# Appended below the earlier readers, as the list's are, so the lines cited
# by number stay in place. The table is in _SCHEMA_DDL. No writer here moves
# the anchor version log: a dated entry changes neither GET /me nor an anchor.
# ---------------------------------------------------------------------------
from runcoach_api.hr_history import HR_FIELDS as _HR_FIELDS

# The dated-entries table's name, for callers and tests that address it.
HR_HISTORY_TABLE = "hr_history"


def _hr_history_entry(row: sqlite3.Row) -> dict:
    return {
        "entry_id": row["entry_id"],
        "field": row["field"],
        "value": _json_load(row["value"]),
        "effective_from": row["effective_from"],
        "set_at": row["set_at"],
    }


def write_hr_history_entry(
    conn: sqlite3.Connection, field: str, value: object, effective_from: str, set_at: str | None = None
) -> tuple[dict, bool]:
    """Store one dated HR entry and return ``(entry, created)`` (F021 AC1).

    A new ``(field, effective_from)`` pair inserts a row (``created`` true). An existing pair has its
    ``value`` and ``set_at`` replaced in place, keeping its ``entry_id`` (``created`` false), so the
    store never holds two entries for one field and date. The entry is ``entry_id``, ``field``,
    ``value`` (JSON-decoded), ``effective_from`` and ``set_at`` (default: now in UTC,
    ``isoformat()``). A field outside ``hr_history.HR_FIELDS`` raises ``ValueError`` before anything
    is written; values and dates are not validated here: the route screens them. One
    ``BEGIN IMMEDIATE`` transaction takes the write lock before the read of the pair, as
    ``imports.job.create_job`` does, so a second writer of the same pair waits (or, not waiting, is
    refused) rather than inserting between the read and the insert; any fault rolls it back. The
    caller has run ``init_schema`` and holds no open transaction.
    """
    if field not in _HR_FIELDS:
        raise ValueError(f"not a dated HR field: {field}")
    if set_at is None:
        set_at = datetime.now(UTC).isoformat()
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = conn.execute(
            f"SELECT entry_id FROM {HR_HISTORY_TABLE} WHERE field = ? AND effective_from = ?",
            (field, effective_from),
        ).fetchone()
        if existing is None:
            entry_id = conn.execute(
                f"INSERT INTO {HR_HISTORY_TABLE} (field, value, effective_from, set_at) VALUES (?, ?, ?, ?)",
                (field, _json_dump(value), effective_from, set_at),
            ).lastrowid
        else:
            entry_id = existing["entry_id"]
            conn.execute(
                f"UPDATE {HR_HISTORY_TABLE} SET value = ?, set_at = ? WHERE entry_id = ?",
                (_json_dump(value), set_at, entry_id),
            )
        row = conn.execute(f"SELECT * FROM {HR_HISTORY_TABLE} WHERE entry_id = ?", (entry_id,)).fetchone()
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return _hr_history_entry(row), existing is None


def read_hr_history(conn: sqlite3.Connection) -> list[dict]:
    """Every dated HR entry, ordered by ``field`` then ``effective_from`` (both as text, so the
    ``YYYY-MM-DD`` dates sort by date), each as ``write_hr_history_entry`` returns it. Read-only."""
    return [
        _hr_history_entry(r)
        for r in conn.execute(f"SELECT * FROM {HR_HISTORY_TABLE} ORDER BY field, effective_from")
    ]


def delete_hr_history_entry(conn: sqlite3.Connection, entry_id: int) -> bool:
    """Remove one dated HR entry; whether a row with ``entry_id`` existed. One transaction."""
    with conn:
        return conn.execute(f"DELETE FROM {HR_HISTORY_TABLE} WHERE entry_id = ?", (entry_id,)).rowcount > 0


# ---------------------------------------------------------------------------
# F021: the run-date lookup a saved load uses (AC2, AC4)
#
# Appended at the end, as the entries' readers are, so the lines cited above
# stay in place; ``_save_session_load`` calls it.
# ---------------------------------------------------------------------------
from runcoach_api import hr_history as _hr_history
from runcoach_api.metrics.hrv_trend import local_day as _local_day


def _run_date_candidates(
    conn: sqlite3.Connection, field: str, run_start: str, run_date: str
) -> tuple[list[tuple], list[tuple]]:
    """The two candidates ``hr_history.borrow`` chooses between for one HR field, read with two
    SELECTs inside the caller's transaction.

    Files: the latest stored session carrying ``field`` whose ``start_time`` is at or before
    ``run_start`` (max and threshold: sessions stored as ``running`` only, as F016 counts them),
    by ``start_time`` then ``upload_order``; ``start_time`` is stored as ``isoformat()`` of an
    aware UTC instant, so the text order is the time order, as F016's resolver relies on. At most
    one row. Entries: every dated entry for ``field`` whose ``effective_from`` (``YYYY-MM-DD``) is
    on or before ``run_date``, the value JSON-decoded. ``field`` is one of
    ``hr_history.HR_FIELDS``, never caller text.
    """
    if field not in _HR_FIELDS:
        raise ValueError(f"no dated HR lookup for field {field!r}")
    running_only = " AND sport = ?" if field in profile_module.RUNNING_ONLY_FIELDS else ""
    params: tuple = (run_start, profile_module.RUNNING_SPORT) if running_only else (run_start,)
    files = conn.execute(
        f"SELECT session_id, start_time, upload_order, sport, {field} FROM sessions "
        f"WHERE {field} IS NOT NULL AND start_time <= ?{running_only} "
        "ORDER BY start_time DESC, upload_order DESC LIMIT 1",
        params,
    ).fetchall()
    entries = conn.execute(
        f"SELECT entry_id, effective_from, value FROM {HR_HISTORY_TABLE} WHERE field = ? AND effective_from <= ?",
        (field, run_date),
    ).fetchall()
    return (
        [tuple(row) for row in files],
        [(row["entry_id"], row["effective_from"], _json_load(row["value"])) for row in entries],
    )


def _fill_by_run_date(
    conn: sqlite3.Connection,
    session_id: str,
    inputs: dict,
    resolved: Mapping[str, profile_module.FieldValue],
    anchors: Mapping[str, profile_module.Anchor],
    zone: ZoneInfo | None,
) -> None:
    """Fill, in ``inputs``, each value block the session's own file left empty (F021 AC2, AC4).

    Resting, max and threshold HR: ``hr_history.borrow`` over ``_run_date_candidates``, so the
    block is the setting in effect on the run's date (``session_file_dated``, ``history``, or
    F016's anchor with ``out_of_period``). ``sex``: today's anchor (``_from_anchor``),
    as F017 saves it. The run's local date is its stored ``start_time`` in ``zone``, or, when no
    zone is given, in the configured ``athlete_timezone``. Reads no profile input: ``resolved``
    and ``anchors`` are the caller's.
    """
    missing_hr = [f for f in _HR_FIELDS if inputs[f]["value"] is None]
    if missing_hr:
        row = conn.execute("SELECT start_time FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        run_start = row["start_time"]
        if zone is None:
            zone = ZoneInfo(_load_config_cached().athlete_timezone)
        run_date = _local_day(session_id, run_start, zone)[0].isoformat()
        for field_name in missing_hr:
            files, entries = _run_date_candidates(conn, field_name, run_start, run_date)
            inputs[field_name] = _hr_history.borrow(
                field_name, run_start, zone, files, entries, resolved[field_name], anchors[field_name]
            )
    for field_name in _LOAD_FIELDS:
        if field_name not in _HR_FIELDS and inputs[field_name]["value"] is None:
            inputs[field_name] = _from_anchor(anchors[field_name])


# ---------------------------------------------------------------------------
# F021: recompute one session's saved load (AC5)
#
# Appended at the end, as the lookup is, so the lines cited above stay in
# place. ``_session_load_body`` raises the error class below.
# ---------------------------------------------------------------------------


class AnchorLogOutOfStepError(ValueError):
    """The anchor version log does not hold a value the anchors serve, so a load that needs an
    anchor cannot name its version. Only a write outside ``persist``, ``delete_session`` and
    ``write_profile_entries`` causes it; ``init_schema`` repairs it at the next startup."""


def _replace_session_load(conn: sqlite3.Connection, session_id: str, body: Mapping[str, object]) -> None:
    """Insert or replace one session's load row, mirroring ``load_value`` and ``load_reason`` from
    the body as ``_write_session_load`` does. The replacing writer; the upload's save stays the
    insert-only ``_write_session_load``."""
    session_load = body.get("session_load") or {}
    conn.execute(
        f"""
        INSERT INTO {SESSION_LOADS_TABLE} (session_id, load_value, load_reason, body) VALUES (?, ?, ?, ?)
        ON CONFLICT (session_id) DO UPDATE SET
            load_value = excluded.load_value, load_reason = excluded.load_reason, body = excluded.body
        """,
        (
            session_id,
            session_load.get("value"),  # type: ignore[union-attr]
            session_load.get("unavailable"),  # type: ignore[union-attr]
            json.dumps(body),
        ),
    )


def recompute_session_load(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    zone: ZoneInfo | None = None,
    build: Callable[[dict | None, dict], object] | None = None,
) -> tuple[dict | None, dict] | None:
    """Recompute one stored session's load with the current files, dated entries and anchors, and
    replace its saved row (F021 AC5). Returns ``(old_body, new_body)``, ``old_body`` being the body
    saved before (JSON-decoded; None if none or not a JSON object); or ``None`` when
    ``session_id`` is not stored, having written nothing.

    One ``BEGIN IMMEDIATE`` transaction holds the write lock from the existence check to the commit,
    so the body is computed and written from one snapshot. The body comes from
    ``_session_load_body``, the computation the upload's save uses (a non-running session gets
    ``sport_not_running`` as there), and is written by ``_replace_session_load``. It reads the
    profile itself and never calls ``read_athlete``, whose ``BEGIN`` fails inside an open
    transaction; an anchor log out of step raises ``AnchorLogOutOfStepError``. Any fault rolls the
    whole transaction back and propagates, so the saved row is as it was. ``zone`` is as for
    ``_save_session_load``. ``build``, when given, is called as ``build(old_body, new_body)`` after
    the body is computed and before it is written, inside the transaction: the caller builds and
    validates its response there, so a body it cannot serve raises before anything is replaced.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not session_exists(conn, session_id):
            conn.rollback()
            return None
        old_body = _old_session_load_body(conn, session_id)
        new_body = _session_load_body(conn, session_id, zone=zone)
        if build is not None:
            build(old_body, new_body)
        _replace_session_load(conn, session_id, new_body)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return old_body, new_body


# ---------------------------------------------------------------------------
# F023: race tags read from Garmin Connect (AC2, AC3)
#
# Appended at the end so the lines cited above stay in place. The rule lives in
# ``race_tags``; this reads its candidate rows and writes its decisions.
# ---------------------------------------------------------------------------
from runcoach_api import race_tags as _race_tags


def _write_race_tag(conn: sqlite3.Connection, session_id: str, tag: str | None) -> None:
    """Set one session's ``activity_tag``; the only column a race-tag apply writes."""
    conn.execute("UPDATE sessions SET activity_tag = ? WHERE session_id = ?", (tag, session_id))


# What a stored run is, by sport, written once: the race-tag apply, the lap-candidate read, the
# Strava load reconcile (``STRAVA_RECONCILE_SQL``) and ``read_run_loads`` all read it, the last two
# with their table alias prefixed.
_SPORT_IS_RUNNING = "sport = 'running'"


def _running_sessions_at(columns: str, starts: Sequence[str]) -> tuple[str, tuple]:
    """The ``SELECT`` and its parameters for the stored running sessions at any of ``starts``: the
    one prefilter ``apply_race_tag_decisions`` and ``read_lap_candidate_rows`` both read through.

    Sport ``running`` with an ``activity_tag`` that is null or not one of
    ``race_tags.RESTING_CAPTURE_TAGS`` (a bare ``NOT IN`` is null for an untagged row and would
    drop it), at the given start times, already normalised (``Z`` to ``+00:00``) and non-empty.
    ``columns`` is the literal column list to select."""
    capture_tags = tuple(_race_tags.RESTING_CAPTURE_TAGS)
    sql = (
        f"SELECT {columns} FROM sessions"
        f" WHERE {_SPORT_IS_RUNNING}"
        f" AND (activity_tag IS NULL OR activity_tag NOT IN ({', '.join('?' * len(capture_tags))}))"
        f" AND start_time IN ({', '.join('?' * len(starts))})"
    )
    return sql, (*capture_tags, *starts)


def apply_race_tags(conn: sqlite3.Connection, items: Sequence[Mapping]) -> list[dict]:
    """``apply_race_tag_decisions``, each decision as its response dict (``connect_activity_id``,
    ``outcome``, ``session_id``, ``candidates`` as a list of session ids), in request order."""
    return [decision.as_dict() for decision in apply_race_tag_decisions(conn, items)]


def apply_race_tag_decisions(conn: sqlite3.Connection, items: Sequence[Mapping]) -> list[_race_tags.Decision]:
    """Match Connect items to stored runs and write the tags they decide (F023 AC2, AC3; F026
    reference section 2), returning ``race_tags.decide``'s decisions in request order, so the
    caller can count them with ``race_tags.counts``.

    ``items`` are ``race_tags`` items (``connect_activity_id``, ``start_time``, ``distance_m``,
    ``duration_s``, and ``tag`` or ``race``), already validated by the caller.

    Candidates are read with one ``SELECT`` over the items' start times (``Z`` normalised to
    ``+00:00``), through ``_running_sessions_at``: sport ``running`` and an ``activity_tag`` that
    is null or not one of ``race_tags.RESTING_CAPTURE_TAGS``. Only ``sessions.activity_tag`` is
    written, and only for ``tagged``, ``cleared`` and ``retagged``.
    One ``BEGIN IMMEDIATE`` transaction holds the write lock from the read to the commit, so the
    decisions are made and written from one snapshot; any fault rolls every write back and
    propagates. The caller has run ``init_schema`` and holds no open transaction. An empty
    ``items`` reads and writes nothing.
    """
    if not items:
        return []
    starts = sorted({_race_tags.normalise_start_time(item["start_time"]) for item in items})
    sql, params = _running_sessions_at("session_id, start_time, activity_tag, summary", starts)
    conn.execute("BEGIN IMMEDIATE")
    try:
        rows = [
            {
                "session_id": row["session_id"],
                "start_time": row["start_time"],
                "activity_tag": row["activity_tag"],
                "summary": _json_load(row["summary"]),
            }
            for row in conn.execute(sql, params)
        ]
        decisions = _race_tags.decide(items, rows)
        for decision in decisions:
            if decision.write:
                _write_race_tag(conn, decision.session_id, decision.new_tag)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return decisions


# ---------------------------------------------------------------------------
# F024, F026: the tagged races and threshold workouts GET /state reads
#
# Appended at the end so the lines cited above stay in place. The rule lives in
# ``metrics.threshold_pace``; this reads its candidate rows.
# ---------------------------------------------------------------------------
import logging

from runcoach_api.metrics import threshold_pace as _threshold_pace

logger = logging.getLogger(__name__)

#: Why a tagged running race or threshold workout was not handed to the estimator: a stored value
#: it needs does not read (``laps_unreadable`` for a workout only).
SUMMARY_UNREADABLE = "summary_unreadable"
QUALITY_FLAGS_UNREADABLE = "quality_flags_unreadable"
FEATURES_UNAVAILABLE = "features_unavailable"
LAPS_UNREADABLE = "laps_unreadable"

_UNREADABLE = object()


def _decoded(value):
    """``json.loads(value)``, or ``_UNREADABLE`` when it does not decode (``None`` reads as ``None``)."""
    try:
        return _json_load(value)
    except (TypeError, ValueError, RecursionError):  # RecursionError: JSON nested past the decoder's depth
        return _UNREADABLE


#: One session's F013 flags and ``segment_rows`` stream from one record read, or ``None`` when
#: they did not compute; kept by session id for one ``read_state_inputs`` snapshot (F033).
CsBlock = tuple[list, list] | None


def _race_features(
    conn: sqlite3.Connection, session_id: str, blocks: dict[str, CsBlock] | None = None
) -> dict | None:
    """F013's features of one in-band race, or ``None`` when its stored rows do not compute (logged
    with the session id, so a defect in the computation is not silent). Given ``blocks``, the same
    records also give ``segment_rows``, and ``(flags, stream)`` (``None`` when either failed) is
    kept there by session id; the features returned are the same either way."""
    try:
        session, rows = read_session_feature_inputs(conn, session_id)  # type: ignore[misc]
        features = session_features.compute_session_features(session, rows)
    except Exception:  # a race whose records cannot be read is excluded, never a 500
        logger.exception(
            "race %s: its features did not compute; excluded as %s", session_id, FEATURES_UNAVAILABLE
        )
        if blocks is not None:
            blocks.setdefault(session_id, None)
        return None
    if blocks is not None and session_id not in blocks:
        blocks[session_id] = _with_stream(session_id, session, rows, features)
    return features


def _with_stream(session_id: str, session: dict, rows: list[dict], features: dict) -> CsBlock:
    """``(flags, segment_rows)`` over records already read, or ``None`` when the stream does not
    compute (logged with the session id): a stream failure never changes a threshold or Riegel row."""
    try:
        return list(features["flags"]), session_features.segment_rows(session, rows)
    except Exception:
        logger.exception(
            "session %s: its segment stream did not compute; %s for critical speed",
            session_id,
            FEATURES_UNAVAILABLE,
        )
        return None


def read_workout_laps(conn: sqlite3.Connection, session_id: str) -> tuple[list[dict], list[dict]]:
    """One session's stored laps ``ORDER BY lap_index`` and workout steps ``ORDER BY seq``, as the
    mappings ``threshold_pace.active_laps`` reads (``lap_index, start_t, end_t, timer_s,
    intensity, wkt_step_index``; ``step_index, intensity, duration_type, target_type,
    workout_name, target_low, target_high``). Without ``target_type`` every stored step would read
    as no work step (F027 reference section 3); ``workout_name`` is the name admission's input
    (section 2); ``target_low`` and ``target_high`` (m/s for a speed target, as stored) are the
    workout check list's targets (F043 reference section 4). Reps
    and ``active_blocks`` follow the order given, so the order is the lap index's, never the
    insertion order."""
    laps = [
        dict(r)
        for r in conn.execute(
            "SELECT lap_index, start_t, end_t, timer_s, intensity, wkt_step_index FROM laps"
            " WHERE session_id = ? ORDER BY lap_index",
            (session_id,),
        )
    ]
    steps = [
        dict(r)
        for r in conn.execute(
            "SELECT step_index, intensity, duration_type, target_type, workout_name, target_low, target_high"
            " FROM workout_steps"
            " WHERE session_id = ? ORDER BY seq",
            (session_id,),
        )
    ]
    return laps, steps


def _workout_block(
    conn: sqlite3.Connection,
    session_id: str,
    laps: list[dict],
    steps: list[dict],
    blocks: dict[str, CsBlock] | None = None,
) -> tuple[list, _threshold_pace.ActiveBlock] | None:
    """F013's flags and the block of one workout past orders 1 to 5, from one record read:
    ``read_session_feature_inputs`` once, for both ``compute_session_features`` (the flags) and
    ``segment_rows`` (the stream ``active_block`` reads for orders 8 to 11). ``None`` when they
    do not compute (logged with the session id). Given ``blocks``, ``(flags, stream)`` is kept
    there by session id once both computed (``None`` when they did not)."""
    try:
        session, records = read_session_feature_inputs(conn, session_id)  # type: ignore[misc]
        features = session_features.compute_session_features(session, records)
        stream = session_features.segment_rows(session, records)
        if blocks is not None:
            blocks.setdefault(session_id, (list(features["flags"]), stream))
        return list(features["flags"]), _threshold_pace.active_block(laps, steps, stream)
    except Exception:  # a workout whose records cannot be read is excluded, never a 500
        logger.exception(
            "threshold workout %s: its features did not compute; excluded as %s", session_id, FEATURES_UNAVAILABLE
        )
        if blocks is not None:
            blocks.setdefault(session_id, None)
        return None


def read_threshold_effort_rows(
    conn: sqlite3.Connection, workout_names: Sequence[str]
) -> tuple[list[dict], list[dict]]:
    """The running races and threshold workouts ``metrics.threshold_pace.estimate`` reads (F024
    reference section 2; F027 reference sections 2 to 4). Every row carries ``kind`` (``race`` or
    ``threshold_workout``), the reader's decision, beside ``admitted_by`` and ``workout_name``;
    the estimator filters and labels on ``kind`` and never on ``activity_tag``.

    **Admission (F027 reference section 2).** A running session is a workout when its
    ``activity_tag`` is ``threshold_workout``, or when its tag is null, ``race`` or
    ``threshold_workout``, its laps are read, its laps and steps read without raising and one of
    its step rows' ``workout_name`` equals an entry of ``workout_names`` (the config's
    ``threshold_workout_names``), both sides compared by ``threshold_pace.workout_name_admits``
    as Python ``str.strip().casefold()``: never SQL ``TRIM``/``LOWER``, never ``sessions.name``.
    The workouts are read first, so the race read skips a race-tagged session admitted by name
    and it is served exactly once, as a workout. A race-tagged session whose laps are unread or
    whose step read raises cannot be name-checked and stays a race; a session tagged
    ``health_snapshot``, ``resting_hrv_check`` or anything else is never admitted by name. A
    workout row carries ``admitted_by``, the list of ``tag`` and ``name`` (in that order) that
    admitted it (a tagged one whose laps are unread or do not read carries ``["tag"]``, its name
    unseen), and ``workout_name``, the stored value as written on its first step row by ``seq``
    that has one, else ``None``; a race row carries both as ``None``.

    **Threshold workouts.** One ``SELECT`` reads ``session_id, start_time, sport, activity_tag,
    laps_read_at, quality_flags`` for the candidates (sport ``running`` tagged null, ``race`` or
    ``threshold_workout``), ordered by ``start_time`` then ``session_id``. Orders 1 to 5 of F027
    reference section 4 decide before any record read, by the estimator's
    ``workout_lap_reason``: a null ``laps_read_at`` reads no lap (order 1, ``laps_not_read``, a
    tagged workout only); otherwise ``read_workout_laps`` reads the laps (``ORDER BY lap_index``)
    and steps (order 2: a read that raises is ``laps_unreadable`` for a tagged workout) and
    ``threshold_pace.active_laps`` gives ``lap_reason`` (orders 3 to 5: ``lap_times_unreadable``,
    ``no_workout_steps``, ``no_sustained_work``). Every admitted workout past order 5, a short one
    included, reads its records once (``_workout_block``; order 6's ``quality_flags_unreadable``
    and ``features_unavailable`` are decided here), for F013's flags (order 7, the estimator's)
    and ``threshold_pace.active_block``'s result, which its row carries as ``block_reason``
    (orders 8 to 11: ``gap_pace_unavailable`` or ``active_time_below_minimum``, else null), the
    counted ``active_time_s`` and ``active_blocks``, and the GAP pace and window fractions over
    the counted windows as for a race. ``summary_unreadable`` does not arise for a workout: its
    duration comes from its laps.

    **Races.** A second ``SELECT`` reads ``session_id, start_time, sport, activity_tag,
    timer_time_s, summary, quality_flags`` for sport ``running`` tagged ``race`` (F024 reference
    section 2 row 1) in the same order, leaving out the sessions admitted by name. Row 2 is
    applied next, before any record is read: the duration is ``timer_time_s``, else the summary's
    ``duration_s``, judged by the estimator's own rule (a bool, a string or a non-finite value is
    refused), so a half or a marathon costs no record read. Only a race in the band goes through
    ``read_session_feature_inputs`` and ``session_features.compute_session_features``; its row
    carries F013's ``flags`` (the session's and F013's together) as ``quality_flags``, and
    ``gap_avg_pace_s_per_km``, ``gap_coverage`` and ``gps_degraded_fraction``. A stored
    ``distance_regressed`` is never trusted in place of the records: F013 computes it from them.

    Returns ``(rows, unreadable)``. ``unreadable`` holds ``session_id``, ``start_time``,
    ``reason``, ``kind``, ``admitted_by`` and ``workout_name`` for each race or workout a stored
    value it needs does not read: ``summary_unreadable`` (a race whose timer is null and whose
    summary is not a JSON object), ``quality_flags_unreadable`` (not a JSON list),
    ``features_unavailable`` (its feature inputs or records raise) or ``laps_unreadable`` (a
    tagged workout whose lap or step read raises, logged). Those are excluded with that reason,
    so none of them fails the read. A stored ``start_time`` is trusted, as the ingest writes it
    with its offset: a naive or unparseable one, which only a write from outside the API could
    leave, raises in the estimator. Read-only: the reads share one deferred transaction, rolled
    back, so the rows are one snapshot.
    """
    conn.execute("BEGIN")
    try:
        rows, unreadable, _named = _threshold_effort_rows_in(conn, workout_names, {})
    finally:
        conn.rollback()
    return rows, unreadable


def _threshold_effort_rows_in(
    conn: sqlite3.Connection,
    workout_names: Sequence[str],
    features: dict[str, dict | None],
    blocks: dict[str, CsBlock] | None = None,
) -> tuple[list[dict], list[dict], set[str]]:
    """``read_threshold_effort_rows``' reads inside the caller's open transaction (it opens none):
    its ``(rows, unreadable)`` and the session ids admitted by name. Each race's ``_race_features``
    result, ``None`` included, is kept in ``features`` by session id. ``blocks``, when given, is
    handed to ``_workout_block`` and ``_race_features``; the rows are the same either way."""
    rows: list[dict] = []
    unreadable: list[dict] = []
    named = _read_threshold_workouts(conn, workout_names, rows, unreadable, blocks)
    _read_threshold_races(conn, rows, unreadable, named, features, blocks)
    return rows, unreadable, named


def _features_kept(conn: sqlite3.Connection, session_id: str, blocks: dict[str, CsBlock] | None) -> dict | None:
    """``_race_features(conn, session_id)``, handing it ``blocks`` only when there is one, so a read
    without critical-speed rows calls it exactly as before."""
    if blocks is None:
        return _race_features(conn, session_id)
    return _race_features(conn, session_id, blocks)


ADMITTED_BY_TAG = "tag"
ADMITTED_BY_NAME = "name"


def _read_threshold_workouts(
    conn: sqlite3.Connection,
    workout_names: Sequence[str],
    rows: list[dict],
    unreadable: list[dict],
    blocks: dict[str, CsBlock] | None = None,
) -> set[str]:
    """The workout half of ``read_threshold_effort_rows``, appending to its two lists; returns the
    session ids admitted by name, which the race half leaves out."""
    kind = _threshold_pace.THRESHOLD_WORKOUT
    stored = conn.execute(
        "SELECT session_id, start_time, sport, activity_tag, laps_read_at, quality_flags"
        " FROM sessions WHERE sport = ? AND (activity_tag IS NULL OR activity_tag IN (?, ?))"
        " ORDER BY start_time, session_id",
        (_threshold_pace.RUNNING, _threshold_pace.RACE, kind),
    ).fetchall()
    named: set[str] = set()
    for r in stored:
        tagged = r["activity_tag"] == kind
        row = {
            "session_id": r["session_id"],
            "start_time": r["start_time"],
            "sport": r["sport"],
            "activity_tag": r["activity_tag"],
            "kind": kind,
            "admitted_by": [ADMITTED_BY_TAG] if tagged else [],
            "workout_name": None,
            "laps_read_at": r["laps_read_at"],
            "lap_reason": None,
            "block_reason": None,
            "active_time_s": None,
            "active_blocks": None,
        }
        laps: list[dict] = []
        steps: list[dict] = []
        if row["laps_read_at"] is not None:
            try:
                laps, steps = read_workout_laps(conn, row["session_id"])
                decided = _threshold_pace.active_laps(laps, steps)
            except Exception:  # a lap or step row that does not read excludes, never a 500
                if not tagged:
                    logger.exception(
                        "session %s: its laps did not read, so its workout name is unseen; not a threshold workout",
                        row["session_id"],
                    )
                    continue
                logger.exception(
                    "threshold workout %s: its laps did not read; excluded as %s", row["session_id"], LAPS_UNREADABLE
                )
                unreadable.append(_unreadable(row, LAPS_UNREADABLE))
                continue
            step_names = [step["workout_name"] for step in steps]
            if _threshold_pace.workout_name_admits(workout_names, step_names):
                row["admitted_by"].append(ADMITTED_BY_NAME)
                named.add(row["session_id"])
            row["workout_name"] = next((name for name in step_names if name is not None), None)
            row["lap_reason"] = decided.unavailable
        if not row["admitted_by"]:
            continue  # neither tagged nor named: a race stays a race, an untagged run is nothing
        if _threshold_pace.workout_lap_reason(row) is not None:
            rows.append(row)  # the estimator excludes it with that reason (orders 1 to 5)
            continue
        flags = _decoded(r["quality_flags"])
        if flags is not None and not isinstance(flags, list):
            unreadable.append(_unreadable(row, QUALITY_FLAGS_UNREADABLE))
            continue
        computed = (
            _workout_block(conn, row["session_id"], laps, steps)
            if blocks is None
            else _workout_block(conn, row["session_id"], laps, steps, blocks)
        )
        if computed is None:
            unreadable.append(_unreadable(row, FEATURES_UNAVAILABLE))
            continue
        session_flags, block = computed
        rows.append(
            {
                **row,
                "block_reason": block.unavailable,
                "active_time_s": block.active_time_s,
                "active_blocks": block.active_blocks,
                "quality_flags": session_flags,
                "gap_avg_pace_s_per_km": block.gap_pace_s_per_km,
                "gap_coverage": block.gap_coverage,
                "gps_degraded_fraction": block.gps_degraded_fraction,
                "step_targets": _counted_step_targets(steps, block.step_indices),
            }
        )
    return named


def _counted_step_targets(steps: list[dict], step_indices: Sequence[int]) -> list[dict]:
    """The ``target_type``, ``target_low`` and ``target_high`` of each step row (in ``seq`` order)
    whose ``step_index`` is a counted rep's (``ActiveBlock.step_indices``): the workout row's
    ``step_targets``, which ``threshold_pace.workout_targets`` turns into the check list's paces."""
    wanted = set(step_indices)
    return [
        {key: step.get(key) for key in ("target_type", "target_low", "target_high")}
        for step in steps
        if step.get("step_index") in wanted
    ]


def _read_threshold_races(
    conn: sqlite3.Connection,
    rows: list[dict],
    unreadable: list[dict],
    named: set[str],
    features_by_session: dict[str, dict | None],
    blocks: dict[str, CsBlock] | None = None,
) -> None:
    """The race half of ``read_threshold_effort_rows``, appending to its two lists; a race-tagged
    session in ``named`` is already a workout and is left out. Each ``_race_features`` result is
    also kept in ``features_by_session`` by session id (and its stream in ``blocks``, when given)."""
    kind = _threshold_pace.RACE
    stored = conn.execute(
        "SELECT session_id, start_time, sport, activity_tag, timer_time_s, summary, quality_flags"
        " FROM sessions WHERE sport = ? AND activity_tag = ? ORDER BY start_time, session_id",
        (_threshold_pace.RUNNING, kind),
    ).fetchall()
    for r in stored:
        if r["session_id"] in named:
            continue
        row = {
            "session_id": r["session_id"],
            "start_time": r["start_time"],
            "sport": r["sport"],
            "activity_tag": r["activity_tag"],
            "kind": kind,
            "admitted_by": None,
            "workout_name": None,
            "timer_time_s": r["timer_time_s"],
            "duration_s": None,
        }
        if row["timer_time_s"] is None:
            summary = _decoded(r["summary"])
            if summary is not None and not isinstance(summary, dict):
                unreadable.append(_unreadable(row, SUMMARY_UNREADABLE))
                continue
            row["duration_s"] = (summary or {}).get("duration_s")
        duration = _threshold_pace.duration_of(row)
        if not _threshold_pace.in_band(duration):
            rows.append(row)  # the estimator excludes it, outside_threshold_band
            continue
        flags = _decoded(r["quality_flags"])
        if flags is not None and not isinstance(flags, list):
            unreadable.append(_unreadable(row, QUALITY_FLAGS_UNREADABLE))
            continue
        features = _features_kept(conn, row["session_id"], blocks)
        features_by_session[row["session_id"]] = features
        if features is None:
            unreadable.append(_unreadable(row, FEATURES_UNAVAILABLE))
            continue
        rows.append(
            {
                **row,
                "quality_flags": list(features["flags"]),
                "gap_avg_pace_s_per_km": features["features"]["gap_avg_pace_s_per_km"]["value"],
                "gap_coverage": features["gap_coverage"],
                "gps_degraded_fraction": features["gps_degraded_fraction"],
            }
        )


def _unreadable(row: Mapping, reason: str) -> dict:
    """One ``unreadable`` entry: where the row is, why, its ``kind`` and its admission."""
    return {
        "session_id": row["session_id"],
        "start_time": row["start_time"],
        "reason": reason,
        "kind": row["kind"],
        "admitted_by": row["admitted_by"],
        "workout_name": row["workout_name"],
    }


# ---------------------------------------------------------------------------
# F025: the candidate rows POST /laps/candidates reads
#
# Appended at the end so the lines cited above stay in place. The decision
# lives in ``lap_candidates``, with ``race_tags``' start-second lookup.
# ---------------------------------------------------------------------------


def read_lap_candidate_rows(conn: sqlite3.Connection, start_times: Sequence[str]) -> list[dict]:
    """The stored running sessions at any of ``start_times`` (F025 reference section 5 step 2).

    One ``SELECT`` through ``_running_sessions_at`` (the prefilter ``apply_race_tag_decisions``
    reads with) returns ``session_id``, ``start_time`` and ``laps_read_at`` for the running
    sessions at the given start times with ``Z`` normalised to ``+00:00``. Read-only: a deferred
    transaction, rolled back. An empty ``start_times`` reads nothing.
    """
    starts = sorted({_race_tags.normalise_start_time(start) for start in start_times})
    if not starts:
        return []
    sql, params = _running_sessions_at("session_id, start_time, laps_read_at", starts)
    conn.execute("BEGIN")
    try:
        return [dict(row) for row in conn.execute(sql, params)]
    finally:
        conn.rollback()


# ---------------------------------------------------------------------------
# F028: an overnight HRV night (the watch's HRV_STATUS file)
#
# Appended at the end so the lines cited above stay in place. A night is
# ``ingestion.overnight.map_night``'s ``Night``: the ``sessions`` row, its
# 5-minute series (``overnight_hrv_values``) and its quarantined sidecar.
# ---------------------------------------------------------------------------
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from runcoach_api.ingestion.overnight import Night

#: The ``activity_tag`` of a stored night (defined in ``ingestion.overnight``); the replacement rule looks only among these rows.
from runcoach_api.ingestion.overnight import OVERNIGHT_TAG


@dataclasses.dataclass(frozen=True)
class NightWrite:
    """What ``persist_night`` wrote: the stored night's id and, when a re-summary
    of a stored night was written over it, the id of the night it replaced."""

    session_id: str
    replaced_session_id: str | None = None


def _insert_overnight_values(
    conn: sqlite3.Connection, session_id: str, values: Sequence[tuple[str, float | None]]
) -> None:
    """One ``overnight_hrv_values`` row per ``(t, rmssd_ms)``; the chaos seam for the
    night's series, as ``persist``'s insert helpers are for an activity's rows."""
    conn.executemany(
        "INSERT INTO overnight_hrv_values (session_id, t, rmssd_ms) VALUES (?, ?, ?)",
        [(session_id, t, rmssd_ms) for t, rmssd_ms in values],
    )


def _stored_night_at(conn: sqlite3.Connection, source_device: str | None, series_start: str) -> sqlite3.Row | None:
    """The stored night of ``source_device`` whose series starts at ``series_start``:
    the latest such ``(session_id, start_time)`` row, or ``None``."""
    return conn.execute(
        f"""
        SELECT session_id, start_time FROM sessions
        WHERE source_device = ? AND activity_tag = ?
          AND {SERIES_START_EXPR} = ?
        ORDER BY start_time DESC LIMIT 1
        """,
        (source_device, OVERNIGHT_TAG, series_start),
    ).fetchone()


def _resolve_profile_latest(conn: sqlite3.Connection) -> dict[str, profile_module.FieldValue]:
    """``profile.resolve`` over the sessions that can decide it, without reading every session.

    ``resolve`` takes each field's value from the latest session that carries it (for max and
    threshold HR, the latest stored as running), by ``(start_time, upload_order)``; a session
    carrying none of the fields never counts. So the latest carrying session per
    ``profile.FIT_FIELDS`` column, one indexed search each
    (``_ensure_session_lookup_indexes``), and every entry resolve exactly as
    ``read_profile_inputs`` does. Read-only, inside the caller's transaction.
    """
    columns = ("session_id", "start_time", "upload_order", "sport", *profile_module.FIT_FIELDS)
    latest: dict[str, dict] = {}
    for field in profile_module.FIT_FIELDS:
        running_only = field in profile_module.RUNNING_ONLY_FIELDS
        row = conn.execute(
            f"SELECT {', '.join(columns)} FROM sessions WHERE {field} IS NOT NULL"
            f"{' AND sport = ?' if running_only else ''}"
            " ORDER BY start_time DESC, upload_order DESC LIMIT 1",
            (profile_module.RUNNING_SPORT,) if running_only else (),
        ).fetchone()
        if row is not None:
            latest[row["session_id"]] = {c: row[c] for c in columns}
    return profile_module.resolve(latest.values(), _read_profile_entries(conn))


def persist_night(
    conn: sqlite3.Connection,
    night: Night,
    *,
    after_write: Callable[[sqlite3.Connection, NightWrite], None] | None = None,
    zone: ZoneInfo | None = None,
) -> NightWrite:
    """Write one night's rows in a single transaction, replacing a re-summarised one (F028 reference section 4).

    A sibling of ``persist``, not a widening of it: a night has no records, no
    RR intervals and no laps, and its own rule for a second file of the same
    night. One ``BEGIN IMMEDIATE`` transaction, as ``attach_session_laps``
    holds, takes the write lock before the first read, so the checks below and
    the insert cannot interleave with another upload of the same night (the
    check-then-insert race ``persist``'s docstring describes). In order:

    1. **The same night again.** A stored ``session_id`` equal to the night's is
       ``DuplicateSessionError`` naming it, checked before the re-summary rule,
       or a re-upload of one file would replace itself.
    2. **A re-summary.** A stored night of the same ``source_device`` (the
       watch's string with ``overnight.NIGHT_DEVICE_SUFFIX``), tagged
       ``overnight_hrv``, whose ``summary.series_start`` equals the night's
       (never matched when the night has no series) is the same night
       summarised twice. The file with the later summary timestamp
       (``start_time``) wins, whatever its value count (the user's ruling,
       2026-10-21): a stored night with the earlier timestamp is deleted with
       its child rows (``_delete_child_rows`` over ``_child_tables``) and the
       new one written, its id returned as ``replaced_session_id``; a stored
       night with the later timestamp stands, and the write is
       ``DuplicateSessionError`` naming it. A tie (the same moment) is not
       later, so the new night replaces the stored one; a tie cannot arrive
       from a file, since the mapper spells every timestamp in UTC and the
       same moment is then the same id, answered by check 1.
    3. **The insert.** ``_insert_session``, the series
       (``_insert_overnight_values``), the sidecar
       (``_insert_quarantine_sidecar``), the anchor sync and the saved load
       (``_save_session_load``: a night is ``sport_not_running``, which is
       harmless), then ``after_write(conn, write)`` inside the same
       transaction, so an archive import's report row
       can say ``stored`` or ``replaced`` and a fault in it rolls the night
       back with everything above.

    Any exception rolls the whole transaction back and propagates: a failed
    series insert leaves no session row, no sidecar and no deleted
    predecessor. A ``UNIQUE (source_device, start_time)`` violation on the
    insert is translated to ``DuplicateSessionError`` naming the row in the
    slot, as ``persist`` does. A recording the watch starts in the summary's
    second is never that row: its ``source_device`` is the bare watch string,
    the night's carries the ``hrv_status`` label, so the two hold different
    slots and different ids and both are stored. The caller has run ``init_schema`` and holds no
    open transaction.

    The anchor sync is ``_sync_anchor_versions``' log write over
    ``_resolve_profile_latest``'s profile rather than over every session: a
    night carries no profile field, so its insert leaves the profile as the
    stored runs give it, and the sync's cost does not grow with the nights
    stored. ``zone`` is the athlete's zone as the caller captured it (an
    archive import's, read once per job), handed to ``_save_session_load``;
    without it the configured ``athlete_timezone`` dates the night's load.
    """
    session = night.session
    conn.execute("BEGIN IMMEDIATE")
    try:
        if session_exists(conn, session.session_id):
            raise DuplicateSessionError(session.session_id)
        replaced: str | None = None
        series_start = (session.summary or {}).get("series_start")
        if series_start is not None:
            stored = _stored_night_at(conn, session.source_device, series_start)
            if stored is not None:
                if datetime.fromisoformat(stored["start_time"]) > datetime.fromisoformat(session.start_time):
                    raise DuplicateSessionError(stored["session_id"])
                _delete_child_rows(conn, stored["session_id"])
                conn.execute("DELETE FROM sessions WHERE session_id = ?", (stored["session_id"],))
                replaced = stored["session_id"]
        try:
            _insert_session(conn, session)
        except sqlite3.IntegrityError:
            row = conn.execute(
                "SELECT session_id FROM sessions WHERE source_device = ? AND start_time = ?",
                (session.source_device, session.start_time),
            ).fetchone()
            if row is None:
                raise
            raise DuplicateSessionError(row[0]) from None
        _insert_overnight_values(conn, session.session_id, night.values)
        _insert_quarantine_sidecar(conn, session.session_id, night.sidecar)
        resolved = _resolve_profile_latest(conn)
        _write_anchor_log(conn, profile_module.next_versions(resolved, _read_anchor_log(conn)))
        _save_session_load(conn, session.session_id, resolved=resolved, zone=zone)
        write = NightWrite(session_id=session.session_id, replaced_session_id=replaced)
        if after_write is not None:
            after_write(conn, write)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return write


# ---------------------------------------------------------------------------
# F029: one snapshot of what GET /state reads
#
# Appended at the end so the lines cited above stay in place. The saved loads,
# the threshold rows and the Riegel rows come from one deferred transaction,
# and a race's F013 features are computed at most once per read.
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class StateInputs:
    """What ``read_state_inputs`` read: the saved load rows (``read_session_load_rows``), the
    threshold rows and unreadable list exactly as ``read_threshold_effort_rows`` returns them,
    the Riegel rows, the critical-speed rows (``_read_cs_rows``; empty unless asked for) and the
    response rows (``_state_response_rows_in``; empty unless asked for)."""

    load_rows: list[sqlite3.Row]
    threshold_rows: list[dict]
    threshold_unreadable: list[dict]
    riegel_rows: list[dict]
    cs_rows: list[dict] = dataclasses.field(default_factory=list)
    response_rows: list[dict] = dataclasses.field(default_factory=list)


def _riegel_features(features: dict) -> dict:
    """The F013 values a Riegel row carries, taken from ``_race_features``' result as the
    threshold race row takes them."""
    return {
        "flags": list(features["flags"]),
        "gap_avg_pace_s_per_km": features["features"]["gap_avg_pace_s_per_km"]["value"],
        "gap_coverage": features["gap_coverage"],
        "gps_degraded_fraction": features["gps_degraded_fraction"],
    }


def _read_riegel_races(
    conn: sqlite3.Connection,
    named: set[str],
    needs_features: Callable[[dict], bool],
    features_by_session: dict[str, dict | None],
    blocks: dict[str, CsBlock] | None = None,
) -> list[dict]:
    """Every running session tagged ``race``, ordered by ``start_time`` then ``session_id``, as a
    Riegel row (F029 reference section 2), sessions admitted as workouts by name included.

    A row holds ``session_id``, ``start_time``, ``sport``, ``activity_tag``, ``timer_time_s``,
    ``summary`` and ``quality_flags`` (both the stored text, undecoded), ``duration_s`` (the
    summary's, when the summary decodes to an object, else ``None``), ``admitted_as_workout``
    (``True`` when the threshold read admitted it by name), ``unreadable`` and ``features``.
    ``unreadable`` is ``summary_unreadable`` (a null timer and a summary that is not a JSON
    object), else ``quality_flags_unreadable`` (stored flags that are not a JSON list), else
    ``features_unavailable`` (features asked for and not computed), else ``None``.

    ``needs_features(row)`` is called for every row, before ``features`` is set, and a row it
    declines is never read: ``features`` stays ``None``. A row it accepts whose summary and flags
    read takes its features from ``features_by_session`` or computes them once through
    ``_race_features``; ``features`` is then ``_riegel_features``' mapping, or ``None`` with
    ``features_unavailable``. ``blocks``, when given, is handed to ``_race_features``. Opens no
    transaction.
    """
    stored = conn.execute(
        "SELECT session_id, start_time, sport, activity_tag, timer_time_s, summary, quality_flags"
        " FROM sessions WHERE sport = ? AND activity_tag = ? ORDER BY start_time, session_id",
        (_threshold_pace.RUNNING, _threshold_pace.RACE),
    ).fetchall()
    riegel_rows: list[dict] = []
    for r in stored:
        summary = _decoded(r["summary"])
        flags = _decoded(r["quality_flags"])
        unreadable: str | None = None
        if r["timer_time_s"] is None and summary is not None and not isinstance(summary, dict):
            unreadable = SUMMARY_UNREADABLE
        elif flags is not None and not isinstance(flags, list):
            unreadable = QUALITY_FLAGS_UNREADABLE
        row = {
            "session_id": r["session_id"],
            "start_time": r["start_time"],
            "sport": r["sport"],
            "activity_tag": r["activity_tag"],
            "timer_time_s": r["timer_time_s"],
            "duration_s": summary.get("duration_s") if isinstance(summary, dict) else None,
            "summary": r["summary"],
            "quality_flags": r["quality_flags"],
            "admitted_as_workout": r["session_id"] in named,
            "unreadable": unreadable,
            "features": None,
        }
        if needs_features(row) and unreadable is None:
            session_id = row["session_id"]
            if session_id not in features_by_session:
                features_by_session[session_id] = _features_kept(conn, session_id, blocks)
            features = features_by_session[session_id]
            if features is None:
                row["unreadable"] = FEATURES_UNAVAILABLE
            else:
                row["features"] = _riegel_features(features)
        riegel_rows.append(row)
    return riegel_rows


def read_state_inputs(
    conn: sqlite3.Connection,
    workout_names: Sequence[str],
    make_needs_features: Callable[[list[sqlite3.Row]], Callable[[dict], bool]],
    *,
    cs_needs_records: Callable[[dict], bool] | None = None,
    response_window: tuple[str, str] | None = None,
) -> StateInputs:
    """The saved loads, threshold rows and Riegel rows ``GET /state`` reads, as one snapshot.

    One deferred ``BEGIN``, rolled back: ``read_session_load_rows`` first; then
    ``make_needs_features(load_rows)``, the caller's factory, which returns the Riegel predicate
    ``needs_features(row) -> bool`` (the caller builds what the predicate needs, such as the load
    chart, from those rows, so this module imports neither the chart nor the estimator); then the
    threshold rows and unreadable list exactly as ``read_threshold_effort_rows`` reads them; then
    the Riegel rows (``_read_riegel_races``). Each race's F013 features are computed at most once:
    a result the threshold read computed, ``None`` included, is reused for the Riegel row, and a
    Riegel row the predicate declines is never read.

    Riegel's unreadable reasons sit on the Riegel rows only; ``threshold_rows`` and
    ``threshold_unreadable`` are those ``read_threshold_effort_rows`` returns for the same store.
    An exception from the factory or the predicate rolls the transaction back and propagates
    unchanged. The caller holds no open transaction.

    ``cs_needs_records`` (F033) asks for the critical-speed rows: ``None``, the default, reads
    none (``cs_rows`` is empty) and the reads above run exactly as without it. Given, the
    threshold and Riegel reads also keep each session's ``(flags, stream)`` from the records they
    already read, and ``_read_cs_rows`` runs last, reading each accepted session's records at most
    once in the whole snapshot.

    ``response_window`` (F039, F040) asks for the response rows: ``None``, the default, reads none
    (``response_rows`` is empty) and every read above runs exactly as without it. Given as
    ``(first_utc, as_of_utc)``, ``_state_response_rows_in`` runs last in the same transaction and
    returns the running sessions starting in that window, both bounds inclusive, with their saved
    response body, live ``activity_tag``, timer and summary duration; a store without the
    ``session_response`` table reads none. The bounds are compared as stored text, so they are
    ``isoformat()`` of aware UTC datetimes (``+00:00``, never ``Z``), as for
    ``list_session_response_inputs``; the reader converts nothing.
    """
    conn.execute("BEGIN")
    try:
        load_rows = read_session_load_rows(conn)
        needs_features = make_needs_features(load_rows)
        features_by_session: dict[str, dict | None] = {}
        blocks: dict[str, CsBlock] | None = None if cs_needs_records is None else {}
        threshold_rows, threshold_unreadable, named = _threshold_effort_rows_in(
            conn, workout_names, features_by_session, blocks
        )
        riegel_rows = _read_riegel_races(conn, named, needs_features, features_by_session, blocks)
        cs_rows: list[dict] = []
        if cs_needs_records is not None:
            cs_rows = _read_cs_rows(conn, named, cs_needs_records, features_by_session, blocks)
        response_rows: list[dict] = []
        if response_window is not None:
            response_rows = _state_response_rows_in(conn, *response_window)
    finally:
        conn.rollback()
    return StateInputs(load_rows, threshold_rows, threshold_unreadable, riegel_rows, cs_rows, response_rows)


# ---------------------------------------------------------------------------
# F033: the critical-speed rows of the GET /state snapshot
#
# Appended after read_state_inputs so the lines cited above stay in place.
# Every session is listed with its stored values; the estimator's predicate
# decides which are read, and a session's records are read at most once per
# snapshot, shared with the threshold and Riegel reads through ``blocks``.
# ---------------------------------------------------------------------------


def _read_cs_rows(
    conn: sqlite3.Connection,
    named: set[str],
    cs_needs_records: Callable[[dict], bool],
    features_by_session: dict[str, dict | None],
    blocks: dict[str, CsBlock] | None = None,
) -> list[dict]:
    """Every session (any sport), ordered by ``start_time`` then ``session_id``, as a
    critical-speed row (F033 reference section 2).

    A row holds ``session_id``, ``start_time``, ``sport``, ``activity_tag``, ``name``,
    ``timer_time_s``, ``duration_s`` (the summary's, when the summary decodes to an object, else
    ``None``), ``summary`` and ``quality_flags`` (both the stored text), ``admitted_as_workout``
    (``True`` when the threshold read admitted it by name), ``unreadable``, ``flags`` and
    ``segments``. ``unreadable`` is ``quality_flags_unreadable`` when the stored flags are not a
    JSON list, else ``None``: a corrupt summary is not a reason here.

    ``cs_needs_records(row)`` is called for every row before ``flags`` and ``segments`` are set,
    and a row it declines, or one whose flags do not read, reads no record. An accepted row takes
    its ``(flags, stream)`` from ``blocks`` when an earlier read of the snapshot kept them (a kept
    ``None`` is not retried), else reads the records once and computes both; ``flags`` is then
    F013's flags and ``segments`` the ``segment_rows`` stream, or both stay ``None`` with
    ``features_unavailable`` when the read or a computation raises (logged with the session id).
    Opens no transaction.
    """
    if blocks is None:
        blocks = {}
    stored = conn.execute(
        "SELECT session_id, start_time, sport, activity_tag, name, timer_time_s, summary, quality_flags"
        " FROM sessions ORDER BY start_time, session_id"
    ).fetchall()
    cs_rows: list[dict] = []
    for r in stored:
        summary = _decoded(r["summary"])
        flags = _decoded(r["quality_flags"])
        unreadable = QUALITY_FLAGS_UNREADABLE if flags is not None and not isinstance(flags, list) else None
        row = {
            "session_id": r["session_id"],
            "start_time": r["start_time"],
            "sport": r["sport"],
            "activity_tag": r["activity_tag"],
            "name": r["name"],
            "timer_time_s": r["timer_time_s"],
            "duration_s": summary.get("duration_s") if isinstance(summary, dict) else None,
            "summary": r["summary"],
            "quality_flags": r["quality_flags"],
            "admitted_as_workout": r["session_id"] in named,
            "unreadable": unreadable,
            "flags": None,
            "segments": None,
        }
        if cs_needs_records(row) and unreadable is None:
            session_id = row["session_id"]
            if session_id not in blocks:
                blocks[session_id] = _cs_block(conn, session_id, features_by_session)
            block = blocks[session_id]
            if block is None:
                row["unreadable"] = FEATURES_UNAVAILABLE
            else:
                row["flags"], row["segments"] = list(block[0]), block[1]
        cs_rows.append(row)
    return cs_rows


def _cs_block(conn: sqlite3.Connection, session_id: str, features_by_session: dict[str, dict | None]) -> CsBlock:
    """One session's ``(flags, segment_rows)`` from one ``read_session_feature_inputs``; its
    features are kept in ``features_by_session`` as the Riegel read keeps them. ``None`` when the
    read or a computation raises (logged with the session id), never a 500."""
    try:
        session, records = read_session_feature_inputs(conn, session_id)  # type: ignore[misc]
        features = session_features.compute_session_features(session, records)
        stream = session_features.segment_rows(session, records)
    except Exception:  # a run whose records cannot be read is excluded, never a 500
        logger.exception(
            "session %s: its features did not compute; %s for critical speed", session_id, FEATURES_UNAVAILABLE
        )
        features_by_session.setdefault(session_id, None)
        return None
    features_by_session.setdefault(session_id, features)
    return list(features["flags"]), stream


# ---------------------------------------------------------------------------
# F032: the goal race (the goals table)
#
# Appended at the end so the lines cited above stay in place. One active goal
# at a time, held by the goals_one_active expression index; write_goal
# supersedes the active row and inserts the new one in one transaction.
# ---------------------------------------------------------------------------

GOALS_TABLE = "goals"

_GOAL_COLUMNS = (
    "id",
    "name",
    "race_date",
    "distance_m",
    "target_time_s",
    "created_at",
    "superseded_at",
    "course_id",
)


class _Unchecked:
    """The type of ``UNCHECKED``: no expectation about the active goal row."""

    def __repr__(self) -> str:
        return "UNCHECKED"


# ``write_goal``'s default ``expected_active_id``: the caller states no expectation about the active
# row, and the write supersedes whatever is active (F032's behaviour). ``None`` instead means "expect
# no active row".
UNCHECKED = _Unchecked()


class GoalChanged(RuntimeError):
    """The active goal row is not the one the caller read (F042 reference section 5): another write
    superseded it, made one active, or (when the caller states the course it read) changed its
    ``course_id`` in place, between the caller's snapshot and its write. Raised inside the
    write's ``BEGIN IMMEDIATE`` before anything is written; the transaction is rolled back."""

    def __init__(self, expected_active_id: object, actual_active_id: int | None) -> None:
        super().__init__(f"the active goal is {actual_active_id!r}, not the expected {expected_active_id!r}")
        self.expected_active_id = expected_active_id
        self.actual_active_id = actual_active_id


def _goal_row(row: sqlite3.Row) -> dict:
    return {column: row[column] for column in _GOAL_COLUMNS}


def _check_active_goal(
    conn: sqlite3.Connection, expected_active_id: object, expected_course_id: object = UNCHECKED
) -> int | None:
    """Re-read the active row inside the caller's open transaction and raise ``GoalChanged`` unless
    its id is ``expected_active_id`` (``None`` expecting no active row) and, when
    ``expected_course_id`` is given, its ``course_id`` is that value too (an attach or detach in
    place keeps the row id). Returns the id."""
    found = conn.execute(f"SELECT id, course_id FROM {GOALS_TABLE} WHERE superseded_at IS NULL").fetchone()
    actual = None if found is None else found[0]
    if actual != expected_active_id:
        raise GoalChanged(expected_active_id, actual)
    if found is not None and expected_course_id is not UNCHECKED and found[1] != expected_course_id:
        raise GoalChanged(expected_active_id, actual)
    return actual


def write_goal(
    conn: sqlite3.Connection,
    *,
    name: str | None,
    race_date: str,
    distance_m: float,
    target_time_s: float | None,
    now: str,
    expected_active_id: int | None | _Unchecked = UNCHECKED,
    course_id: str | None = None,
    expected_course_id: str | None | _Unchecked = UNCHECKED,
) -> dict:
    """Store a new goal as the active one and return its row (F032 AC1, reference section 2; F042
    reference section 5).

    One ``BEGIN IMMEDIATE`` transaction takes the write lock, sets ``superseded_at = now`` on the
    active row (the one whose ``superseded_at`` is null, if any), inserts the new row with
    ``created_at = now``, ``superseded_at`` null and ``course_id``, and commits: all or nothing. Any
    exception rolls the transaction back and propagates unchanged, so a refused insert leaves the
    previous goal active. ``now`` is the caller's UTC instant as ISO-8601 text (the route's
    ``_utcnow``); this module never reads the clock. Values are not validated here: the route screens
    them, and ``course_id`` is not checked against ``courses``. The row is ``id``, ``name``,
    ``race_date``, ``distance_m``, ``target_time_s``, ``created_at``, ``superseded_at`` (null) and
    ``course_id``. The caller has run ``init_schema`` and holds no open transaction.

    ``expected_active_id`` is the id of the active row the caller's snapshot read, ``None`` when it
    read none; ``expected_course_id`` is the ``course_id`` that snapshot read on it. Inside the
    transaction, before any write, the active row is re-read; when its id is not the expected one, or
    (``expected_course_id`` given) its ``course_id`` is not, ``GoalChanged`` is raised and nothing is
    written. The default ``UNCHECKED`` skips each check.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        if expected_active_id is not UNCHECKED:
            _check_active_goal(conn, expected_active_id, expected_course_id)
        conn.execute(f"UPDATE {GOALS_TABLE} SET superseded_at = ? WHERE superseded_at IS NULL", (now,))
        goal_id = conn.execute(
            f"INSERT INTO {GOALS_TABLE}"
            " (name, race_date, distance_m, target_time_s, created_at, superseded_at, course_id)"
            " VALUES (?, ?, ?, ?, ?, NULL, ?)",
            (name, race_date, distance_m, target_time_s, now, course_id),
        ).lastrowid
        row = conn.execute(f"SELECT * FROM {GOALS_TABLE} WHERE id = ?", (goal_id,)).fetchone()
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return _goal_row(row)


def read_active_goal(conn: sqlite3.Connection) -> dict | None:
    """The active goal (the row whose ``superseded_at`` is null) as ``write_goal`` returns it, or
    None when the store holds no active goal. Read-only."""
    row = conn.execute(f"SELECT * FROM {GOALS_TABLE} WHERE superseded_at IS NULL").fetchone()
    return None if row is None else _goal_row(row)


def set_goal_course(conn: sqlite3.Connection, expected_active_id: int | None, course_id: str | None) -> dict:
    """Attach ``course_id`` to the active goal, or detach with ``None``, and return the updated row
    as ``write_goal`` returns it (F042 reference section 5, ``PUT`` and ``DELETE /goal/course``).

    One ``BEGIN IMMEDIATE`` transaction re-reads the active row and updates its ``course_id`` in
    place: no row is inserted or superseded, and every other column is kept. When the active row's id
    is not ``expected_active_id`` (the row the caller's snapshot read), or there is no active row,
    ``GoalChanged`` is raised and nothing is written. ``course_id`` is not checked against
    ``courses``: the route does. The caller has run ``init_schema`` and holds no open transaction.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        active_id = _check_active_goal(conn, expected_active_id)
        if active_id is None:
            raise GoalChanged(expected_active_id, None)
        conn.execute(f"UPDATE {GOALS_TABLE} SET course_id = ? WHERE id = ?", (course_id, active_id))
        row = conn.execute(f"SELECT * FROM {GOALS_TABLE} WHERE id = ?", (active_id,)).fetchone()
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return _goal_row(row)


# ---------------------------------------------------------------------------
# F042: goal race courses (the courses table)
#
# A course is a snapshot stored at add. The same GPX bytes (sha256) and the same run
# (source_session_id) each have a partial unique index; insert_course answers a conflict with the
# stored winner.
# ---------------------------------------------------------------------------

COURSES_TABLE = "courses"

_COURSE_COLUMNS = (
    "id",
    "name",
    "source",
    "source_session_id",
    "sha256",
    "length_m",
    "climb_m",
    "descent_m",
    "net_elevation_m",
    "hill_ratio",
    "interpolated_fraction",
    "clamped_fraction",
    "profile",
    "created_at",
)


def _course_row(row: sqlite3.Row) -> dict:
    course = {column: row[column] for column in _COURSE_COLUMNS}
    if course["profile"] is not None:
        course["profile"] = json.loads(course["profile"])
    return course


def read_course(conn: sqlite3.Connection, course_id: str) -> dict | None:
    """One course by id, every column with ``profile`` decoded from JSON, or None. Read-only."""
    row = conn.execute(f"SELECT * FROM {COURSES_TABLE} WHERE id = ?", (course_id,)).fetchone()
    return None if row is None else _course_row(row)


def read_course_by_source(
    conn: sqlite3.Connection, *, sha256: str | None = None, source_session_id: str | None = None
) -> dict | None:
    """The course stored for one GPX file's bytes (``sha256``) or one run (``source_session_id``),
    exactly one of the two given, as ``read_course`` returns it, or None. Read-only."""
    if (sha256 is None) == (source_session_id is None):
        raise ValueError("give exactly one of sha256 and source_session_id")
    column, value = ("sha256", sha256) if sha256 is not None else ("source_session_id", source_session_id)
    row = conn.execute(f"SELECT * FROM {COURSES_TABLE} WHERE {column} = ?", (value,)).fetchone()
    return None if row is None else _course_row(row)


def list_courses(conn: sqlite3.Connection) -> list[dict]:
    """Every course, newest ``created_at`` first (ties by id), as ``read_course`` returns them.
    Read-only."""
    rows = conn.execute(f"SELECT * FROM {COURSES_TABLE} ORDER BY created_at DESC, id DESC")
    return [_course_row(row) for row in rows]


def insert_course(conn: sqlite3.Connection, row: Mapping) -> tuple[dict, bool]:
    """Store one course and return ``(course, True)``; when its ``sha256`` or ``source_session_id``
    is already stored, return ``(stored course, False)`` and write nothing (F042 reference sections
    2.1 and 2.2: the first name is kept).

    ``row`` holds the columns of ``_COURSE_COLUMNS``; ``id`` is optional (a new uuid4 hex when
    absent), ``profile`` any JSON-serialisable value, stored as JSON text. ``created_at`` is the
    caller's UTC instant as ISO-8601 text; this module never reads the clock. Values are not
    validated here. One ``BEGIN IMMEDIATE`` transaction inserts without a prior lookup, so a duplicate
    meets the unique index whether it raced or not: the ``IntegrityError`` is rolled back and the
    winner re-read by its key. An integrity error with no stored winner (another constraint)
    propagates. The caller has run ``init_schema`` and holds no open transaction.
    """
    values = {column: row.get(column) for column in _COURSE_COLUMNS}
    if values["id"] is None:
        values["id"] = uuid.uuid4().hex
    if values["profile"] is not None:
        values["profile"] = json.dumps(values["profile"], allow_nan=False)
    columns = ", ".join(_COURSE_COLUMNS)
    placeholders = ", ".join("?" for _ in _COURSE_COLUMNS)
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            f"INSERT INTO {COURSES_TABLE} ({columns}) VALUES ({placeholders})",
            tuple(values[column] for column in _COURSE_COLUMNS),
        )
        stored = conn.execute(f"SELECT * FROM {COURSES_TABLE} WHERE id = ?", (values["id"],)).fetchone()
    except sqlite3.IntegrityError:
        conn.rollback()
        winner = None
        if values["sha256"] is not None:
            winner = read_course_by_source(conn, sha256=values["sha256"])
        if winner is None and values["source_session_id"] is not None:
            winner = read_course_by_source(conn, source_session_id=values["source_session_id"])
        if winner is None:
            raise
        return winner, False
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return _course_row(stored), True


def read_course_run_points(conn: sqlite3.Connection, session_id: str) -> list[dict]:
    """One session's records as a run course's profile reads them (F042 reference section 2.1):
    ``t``, ``distance``, ``altitude``, ``lat`` and ``lon``, ``ORDER BY t, rowid`` as
    ``read_session_feature_inputs`` orders them, so the two readers walk the same records. Any value
    may be null (a file with positions stripped has no ``lat`` or ``lon``); an unknown session reads
    an empty list. Read-only."""
    rows = conn.execute(
        "SELECT t, distance, altitude, lat, lon FROM records WHERE session_id = ? ORDER BY t, rowid",
        (session_id,),
    )
    return [
        {"t": r["t"], "distance": r["distance"], "altitude": r["altitude"], "lat": r["lat"], "lon": r["lon"]}
        for r in rows.fetchall()
    ]


def read_session_names(conn: sqlite3.Connection, session_ids: Sequence[str]) -> dict[str, str | None]:
    """``{session_id: name}`` for every id in ``session_ids`` that names a stored session, the
    session row's ``name`` column as saved at upload (null when the file carried none). An unknown id
    is absent from the result. Read-only."""
    ids = list(dict.fromkeys(session_ids))
    if not ids:
        return {}
    placeholders = ", ".join("?" for _ in ids)
    rows = conn.execute(f"SELECT session_id, name FROM sessions WHERE session_id IN ({placeholders})", ids)
    return {row["session_id"]: row["name"] for row in rows}


def read_session_name_and_start(conn: sqlite3.Connection, session_id: str) -> tuple[str | None, str] | None:
    """``(name, start_time)`` of one stored session, the row's ``name`` as saved at upload (null when
    the file carried none) and its stored aware UTC ``start_time``; ``None`` for an unknown id.
    Read-only."""
    row = conn.execute("SELECT name, start_time FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    return None if row is None else (row["name"], row["start_time"])


# ---------------------------------------------------------------------------
# F030: Strava archive rows (``strava_activities``) and the per-row session lookup.
# ---------------------------------------------------------------------------

STRAVA_ACTIVITIES_TABLE = "strava_activities"
_STRAVA_FIELDS = (
    "activity_id",
    "start_time",
    "activity_type",
    "name",
    "description",
    "private_note",
    "filename",
    "columns",
    "linked_session_id",
    "match",
    "outcome",
    "warnings",
    "deleted_in_strava",
    "import_id",
    "updated_at",
)
_STRAVA_COLUMN_LIST = ", ".join(f'"{name}"' for name in _STRAVA_FIELDS)

# The stored sessions starting on one second, as ``sessions_at_second`` reads them;
# ``sessions_start_time`` serves the lookup.
SESSIONS_AT_SECOND_SQL = (
    "SELECT session_id, sport,"
    " CASE WHEN json_valid(summary) THEN json_extract(summary, '$.distance_m') END AS distance_m"
    " FROM sessions WHERE start_time = ? ORDER BY upload_order, session_id"
)


def _strava_json(value) -> str:
    """The fixed encoding of ``columns`` and ``warnings``: key order kept, no ASCII escaping and no
    spaces, so writing the same row twice writes the same bytes."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _strava_row(row: sqlite3.Row) -> dict:
    out = {name: row[name] for name in _STRAVA_FIELDS}
    out["columns"] = json.loads(row["columns"]) if row["columns"] is not None else None
    out["warnings"] = json.loads(row["warnings"]) if row["warnings"] is not None else []
    out["deleted_in_strava"] = bool(row["deleted_in_strava"])
    return out


def _strava_cursor(conn: sqlite3.Connection) -> sqlite3.Cursor:
    cursor = conn.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor


def read_strava_row(conn: sqlite3.Connection, activity_id: int) -> dict | None:
    """One ``strava_activities`` row as ``write_strava_row`` takes it (``columns`` a dict in header
    order, ``warnings`` a list, ``deleted_in_strava`` a bool), or None. Read-only."""
    row = _strava_cursor(conn).execute(
        f"SELECT {_STRAVA_COLUMN_LIST} FROM {STRAVA_ACTIVITIES_TABLE} WHERE activity_id = ?", (activity_id,)
    ).fetchone()
    return None if row is None else _strava_row(row)


def read_strava_rows(conn: sqlite3.Connection) -> list[dict]:
    """Every ``strava_activities`` row, by ``activity_id``, as ``read_strava_row`` returns one. Read-only."""
    rows = _strava_cursor(conn).execute(
        f"SELECT {_STRAVA_COLUMN_LIST} FROM {STRAVA_ACTIVITIES_TABLE} ORDER BY activity_id"
    )
    return [_strava_row(row) for row in rows]


#: The keys of ``GET /sessions/{id}``'s ``strava`` block (F030 reference section 4).
SESSION_STRAVA_KEYS = ("activity_id", "activity_type", "name", "description", "private_note", "match", "warnings")


def _session_strava(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """The ``strava_activities`` row linked to ``session_id`` and not ``deleted_in_strava``, as
    ``SESSION_STRAVA_KEYS``, or None. ``strava_one_row_per_session`` allows one linked row. Read-only."""
    row = _strava_cursor(conn).execute(
        f"SELECT {_STRAVA_COLUMN_LIST} FROM {STRAVA_ACTIVITIES_TABLE}"
        " WHERE linked_session_id = ? AND deleted_in_strava = 0",
        (session_id,),
    ).fetchone()
    if row is None:
        return None
    full = _strava_row(row)
    return {key: full[key] for key in SESSION_STRAVA_KEYS}


def write_strava_row(conn: sqlite3.Connection, row: Mapping) -> None:
    """Insert one ``strava_activities`` row, or replace every column of the row with its
    ``activity_id``. ``row`` carries every field ``read_strava_row`` returns. Commits nothing: the
    caller's transaction holds it with the row's report row and any session it stores. A link to a
    session another row already links raises ``sqlite3.IntegrityError``
    (``strava_one_row_per_session``)."""
    values = dict(row)
    values["columns"] = None if values["columns"] is None else _strava_json(values["columns"])
    values["warnings"] = _strava_json(list(values["warnings"] or []))
    values["deleted_in_strava"] = int(bool(values["deleted_in_strava"]))
    updates = ", ".join(f'"{name}" = excluded."{name}"' for name in _STRAVA_FIELDS if name != "activity_id")
    conn.execute(
        f"INSERT INTO {STRAVA_ACTIVITIES_TABLE} ({_STRAVA_COLUMN_LIST})"
        f" VALUES ({', '.join('?' for _ in _STRAVA_FIELDS)})"
        f" ON CONFLICT (activity_id) DO UPDATE SET {updates}",
        tuple(values[name] for name in _STRAVA_FIELDS),
    )


STRAVA_ATHLETE_TABLE = "strava_athlete"


def read_strava_athlete_id(conn: sqlite3.Connection) -> str | None:
    """The Strava ``Athlete ID`` recorded by the first Strava import that read one, or None. Read-only."""
    row = conn.execute(f"SELECT athlete_id FROM {STRAVA_ATHLETE_TABLE} WHERE slot = 1").fetchone()
    return None if row is None else row[0]


def record_strava_athlete_id(conn: sqlite3.Connection, athlete_id: str, import_id: str, recorded_at: str) -> None:
    """Record ``athlete_id`` when none is recorded; a recorded id is never replaced. Commits nothing."""
    conn.execute(
        f"INSERT OR IGNORE INTO {STRAVA_ATHLETE_TABLE} (slot, athlete_id, import_id, recorded_at) VALUES (1, ?, ?, ?)",
        (athlete_id, import_id, recorded_at),
    )


def sessions_at_second(conn: sqlite3.Connection, start_time: str) -> list[tuple[str, str, float | None]]:
    """``(session_id, sport, distance_m)`` of every stored session whose ``start_time`` equals
    ``start_time`` (the store's UTC ISO spelling, ``+00:00``), any sport, in upload order.
    ``distance_m`` is the summary's, None when absent or the summary is not JSON. Read-only."""
    rows = conn.execute(SESSIONS_AT_SECOND_SQL, (start_time,)).fetchall()
    return [(row[0], row[1], row[2]) for row in rows]


# ---------------------------------------------------------------------------
# F031: after a Strava import, recompute each saved load that disagrees with the rule
# (user ruling 2026-10-25: recompute on disagreement).
# ---------------------------------------------------------------------------
from runcoach_api.metrics.session_load import STRAVA_NOT_RUNNING as _STRAVA_NOT_RUNNING
from runcoach_api.metrics.session_load import strava_exclusion as _strava_exclusion

# Every running session, and any session whose saved reason is strava_not_running, with its saved
# load and its live Strava link (one row per session: strava_one_row_per_session). A body that is
# not JSON names no row.
STRAVA_RECONCILE_SQL = f"""
    SELECT s.session_id, s.sport, s.activity_tag, s.start_time, l.load_reason,
           CASE WHEN json_valid(l.body) THEN json_extract(l.body, '$.strava_activity_id') END,
           a.activity_id, a.activity_type
    FROM sessions s
    JOIN {SESSION_LOADS_TABLE} l ON l.session_id = s.session_id
    LEFT JOIN {STRAVA_ACTIVITIES_TABLE} a
      ON a.linked_session_id = s.session_id AND a.deleted_in_strava = 0
    WHERE s.{_SPORT_IS_RUNNING} OR l.load_reason = '{_STRAVA_NOT_RUNNING}'
    ORDER BY s.start_time, s.session_id
"""


@dataclasses.dataclass(frozen=True)
class ReconcileResult:
    """What ``reconcile_strava_load`` did: the sessions it recomputed, in start order, and one
    ``changes`` entry (``ImportLoadChange``'s fields) per session whose body moved into
    (``excluded``) or out of (``restored``) ``strava_not_running``."""

    recomputed: tuple[str, ...]
    changes: tuple[dict, ...]

    @property
    def excluded(self) -> int:
        return sum(1 for change in self.changes if change["change"] == "excluded")

    @property
    def restored(self) -> int:
        return sum(1 for change in self.changes if change["change"] == "restored")


def _strava_disagrees(row: sqlite3.Row | tuple) -> bool:
    """Whether a ``STRAVA_RECONCILE_SQL`` row's saved load disagrees with the rule: the saved reason
    is ``strava_not_running`` exactly when ``session_load.strava_exclusion`` says no, or the other
    way round, or the saved excluded body names another row than the live link. Never compares
    whole bodies: a counted body naming a superseded anchor version agrees."""
    _, sport, tag, _, reason, saved_id, link_id, link_type = row
    link = None if link_id is None else {"activity_type": link_type, "activity_id": link_id}
    should = _strava_exclusion(sport, tag, link)
    saved = reason == _STRAVA_NOT_RUNNING
    return saved != should or (saved and saved_id != link_id)


def _reason_of(body: Mapping | None) -> object:
    load = (body or {}).get("session_load") or {}
    return load.get("unavailable") if isinstance(load, Mapping) else None


def reconcile_strava_load(conn_factory: Callable[[], sqlite3.Connection], zone: ZoneInfo) -> ReconcileResult:
    """Recompute every stored session whose saved load disagrees with F031's rule (F031 AC3, AC4).

    One read of ``STRAVA_RECONCILE_SQL`` selects the sessions ``_strava_disagrees`` names: a
    running session linked to a live non-running row whose body is not excluded, an excluded body
    whose link is gone (unlinked, ``deleted_in_strava``, moved to another session) or now running
    family, and an excluded body naming another row than the live link. Each is recomputed through
    ``recompute_session_load``, its own ``BEGIN IMMEDIATE`` transaction, never inside a row's, so
    the reconcile reads committed rows only and an interrupted pass is healed by the next Strava
    import. A recompute whose old body was not ``strava_not_running`` and whose new body is, is an
    ``excluded`` change; the reverse a ``restored`` one; each names the session, its local date in
    ``zone``, the live link's ``Activity Type`` (None when unlinked), the old body's load value and
    the new body's (``new_load``; None on an excluded change).
    A session deleted since the read is skipped. ``conn_factory`` opens one connection, closed
    here; any fault propagates, leaving every earlier recompute committed."""
    conn = conn_factory()
    try:
        rows = [tuple(row) for row in conn.execute(STRAVA_RECONCILE_SQL).fetchall()]
        recomputed: list[str] = []
        changes: list[dict] = []
        for row in rows:
            if not _strava_disagrees(row):
                continue
            session_id, _, _, start_time, reason, _, _, _ = row
            result = recompute_session_load(conn, session_id, zone=zone)
            if result is None:
                continue
            recomputed.append(session_id)
            old_body, new_body = result  # old_body None: the saved body was unreadable; its reason column says
            was = (reason if old_body is None else _reason_of(old_body)) == _STRAVA_NOT_RUNNING
            now = _reason_of(new_body) == _STRAVA_NOT_RUNNING
            if was == now:
                continue
            link = conn.execute(
                f"SELECT activity_type FROM {STRAVA_ACTIVITIES_TABLE}"
                " WHERE linked_session_id = ? AND deleted_in_strava = 0",
                (session_id,),
            ).fetchone()
            old_load = ((old_body or {}).get("session_load") or {}).get("value")
            new_load = None if now else ((new_body or {}).get("session_load") or {}).get("value")
            changes.append({
                "session_id": session_id,
                "local_date": _local_day(session_id, start_time, zone)[0].isoformat(),
                "strava_type": None if link is None else link[0],
                "old_load": old_load,
                "new_load": new_load,
                "change": "excluded" if now else "restored",
            })
        return ReconcileResult(tuple(recomputed), tuple(changes))
    finally:
        conn.close()


def _old_session_load_body(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """``read_session_load_body`` for ``recompute_session_load``: a saved body that is not a JSON
    object (an outside write, a damaged store; text nested past the decoder's recursion limit too)
    reads as ``None``, an unknown old load, so the recompute replaces it with a valid body instead
    of failing on it (and with it a Strava import's reconcile). Appended at the end, lines kept."""
    try:
        body = read_session_load_body(conn, session_id)
    except (ValueError, RecursionError):  # JSONDecodeError is a ValueError; deep nesting recurses
        return None
    return body if isinstance(body, dict) else None


# ---------------------------------------------------------------------------
# F035: breakdown episodes (the episodes table)
#
# Appended at the end so the lines cited above stay in place. Each write is one
# short BEGIN IMMEDIATE transaction; the route passes ``now`` and screens the
# values, and nothing here reads the clock.
# ---------------------------------------------------------------------------

EPISODES_TABLE = "episodes"

# The fields the athlete enters, in the table's column order.
EPISODE_INPUT_FIELDS = (
    "first_day",
    "rebuild_start",
    "back_to_normal",
    "cause",
    "body_site",
    "onset",
    "dates_from",
    "note",
)
_EPISODE_COLUMNS = ("episode_id", *EPISODE_INPUT_FIELDS, "created_at", "updated_at")


def _episode_row(row: sqlite3.Row) -> dict:
    return {column: row[column] for column in _EPISODE_COLUMNS}


def _episode_values(values: Mapping[str, object]) -> tuple:
    """The entered fields in column order; an absent one is null and an absent or null note ""."""
    return tuple(
        (values.get(field) or "") if field == "note" else values.get(field) for field in EPISODE_INPUT_FIELDS
    )


def create_episode(conn: sqlite3.Connection, values: Mapping[str, object], *, now: str) -> dict:
    """Store a new episode and return its row (F035 reference section 1).

    ``values`` maps the entered fields (``EPISODE_INPUT_FIELDS``) to their stored text; an absent
    field is stored null, an absent or null ``note`` as "". ``created_at`` and ``updated_at`` are
    ``now``, the caller's UTC instant as ISO-8601 text. One ``BEGIN IMMEDIATE`` transaction inserts
    and reads the row back; any exception rolls it back and propagates. The id comes from the
    table's AUTOINCREMENT counter, so it is higher than every id ever handed out."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        columns = ", ".join(EPISODE_INPUT_FIELDS)
        episode_id = conn.execute(
            f"INSERT INTO {EPISODES_TABLE} ({columns}, created_at, updated_at)"
            f" VALUES ({', '.join('?' for _ in EPISODE_INPUT_FIELDS)}, ?, ?)",
            (*_episode_values(values), now, now),
        ).lastrowid
        row = conn.execute(f"SELECT * FROM {EPISODES_TABLE} WHERE episode_id = ?", (episode_id,)).fetchone()
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return _episode_row(row)


def read_episode(conn: sqlite3.Connection, episode_id: int) -> dict | None:
    """The episode with ``episode_id`` as ``create_episode`` returns it, or None. Read-only."""
    row = conn.execute(f"SELECT * FROM {EPISODES_TABLE} WHERE episode_id = ?", (episode_id,)).fetchone()
    return None if row is None else _episode_row(row)


def list_episodes(conn: sqlite3.Connection) -> list[dict]:
    """Every episode, by ``first_day``, then ``episode_id``. Read-only."""
    rows = conn.execute(f"SELECT * FROM {EPISODES_TABLE} ORDER BY first_day, episode_id")
    return [_episode_row(row) for row in rows]


def replace_episode(
    conn: sqlite3.Connection, episode_id: int, values: Mapping[str, object], *, now: str
) -> dict | None:
    """Replace every entered field of one episode and return its row, or None when no episode has
    ``episode_id`` (nothing is written then).

    A full replace: an absent field is stored null and an absent or null ``note`` "", as on create.
    ``created_at`` is kept and ``updated_at`` set to ``now``. One ``BEGIN IMMEDIATE`` transaction;
    any exception rolls it back and propagates."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        assignments = ", ".join(f"{field} = ?" for field in EPISODE_INPUT_FIELDS)
        changed = conn.execute(
            f"UPDATE {EPISODES_TABLE} SET {assignments}, updated_at = ? WHERE episode_id = ?",
            (*_episode_values(values), now, episode_id),
        ).rowcount
        row = conn.execute(f"SELECT * FROM {EPISODES_TABLE} WHERE episode_id = ?", (episode_id,)).fetchone()
    except BaseException:
        conn.rollback()
        raise
    if not changed:
        conn.rollback()
        return None
    conn.commit()
    return _episode_row(row)


def delete_episode(conn: sqlite3.Connection, episode_id: int) -> bool:
    """Remove one episode in one ``BEGIN IMMEDIATE`` transaction; False when no episode has
    ``episode_id`` (nothing is written then). The id is never handed out again."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        removed = conn.execute(f"DELETE FROM {EPISODES_TABLE} WHERE episode_id = ?", (episode_id,)).rowcount
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return bool(removed)


@dataclasses.dataclass(frozen=True)
class EpisodeSuggestionInputs:
    """What ``GET /episodes/suggestions`` reads, as one snapshot of the store.

    ``strava_rows``: every ``strava_activities`` row of any type, deleted ones and null start times
    included (the suggestion rule counts them all), with ``activity_id``, ``start_time``,
    ``activity_type``, ``name``, ``description``, ``private_note`` and ``deleted_in_strava``, by
    ``activity_id``. ``run_rows``: every running session with ``session_id``, ``start_time`` and
    its saved ``load_value`` and ``load_reason`` (both null when it has no saved load), by
    ``start_time`` then ``session_id``. ``episodes``: as ``list_episodes`` returns them."""

    strava_rows: list[sqlite3.Row]
    run_rows: list[sqlite3.Row]
    episodes: list[dict]


# The seven Strava columns the suggestion rule reads; never ``columns``, the row's full JSON.
_EPISODE_STRAVA_COLUMNS = (
    "activity_id, start_time, activity_type, name, description, private_note, deleted_in_strava"
)


def read_episode_suggestion_inputs(conn: sqlite3.Connection) -> EpisodeSuggestionInputs:
    """The Strava rows, running sessions and episodes the suggestions are computed from (F035
    reference section 4), read in one ``BEGIN`` ... ``COMMIT`` so the three reads are one snapshot.
    Read-only: nothing is written. A running session is ``sport`` ``running``
    (``_SPORT_IS_RUNNING``); the saved load is a LEFT JOIN, so a session with no saved row is still
    read, with null load columns."""
    conn.execute("BEGIN")
    try:
        strava_rows = _strava_cursor(conn).execute(
            f"SELECT {_EPISODE_STRAVA_COLUMNS} FROM {STRAVA_ACTIVITIES_TABLE} ORDER BY activity_id"
        ).fetchall()
        run_rows = _strava_cursor(conn).execute(
            f"""
            SELECT s.session_id, s.start_time, l.load_value, l.load_reason
            FROM sessions s
            LEFT JOIN {SESSION_LOADS_TABLE} l USING (session_id)
            WHERE s.{_SPORT_IS_RUNNING}
            ORDER BY s.start_time, s.session_id
            """
        ).fetchall()
        episodes = list_episodes(conn)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return EpisodeSuggestionInputs(strava_rows=strava_rows, run_rows=run_rows, episodes=episodes)


# ---------------------------------------------------------------------------
# F036: the daily resting heart rate (the daily_resting_hr table)
#
# Appended at the end so the lines cited above stay in place. A reading is
# ``ingestion.daily_resting_hr.day_readings``' ``DayReading`` and the write
# rule that module's ``outranks``. The rows are stored and listed only: no
# function here reads a session, a load, a trend or the profile.
# ---------------------------------------------------------------------------
from runcoach_api.ingestion.daily_resting_hr import DayReading
from runcoach_api.ingestion.daily_resting_hr import outranks as _outranks

# The table's columns in the order of its create statement, which is ``DayReading``'s field order.
_RESTING_HR_COLUMNS = (
    "day",
    "watch_serial",
    "watch",
    "state",
    "garmin_day_bpm",
    "garmin_7day_avg_bpm",
    "reading_time",
    "utc_offset_s",
    "file_time_created",
)

# What ``persist_resting_hr`` did with one reading.
RESTING_HR_STORED = "stored"
RESTING_HR_UPDATED = "updated"
RESTING_HR_UNCHANGED = "unchanged"


def _utc_text(moment: datetime) -> str:
    """``moment`` as the ISO-8601 text of its UTC value, the form the table's date-times are stored
    in. A value that names no UTC offset is refused with ``ValueError``: stored, it would read back
    as a date-time that cannot be compared with a new file's."""
    if moment.utcoffset() is None:
        raise ValueError(f"a daily resting heart rate date-time names no UTC offset: {moment!r}")
    return moment.astimezone(UTC).isoformat()


def _resting_hr_values(reading: DayReading) -> tuple:
    """``reading`` as the values of its row, in ``_RESTING_HR_COLUMNS`` order: the day as
    ``YYYY-MM-DD`` text, the two date-times as UTC ISO-8601 text, an absent 7-day figure or
    creation time as null, every other figure as given."""
    created = reading.file_time_created
    return (
        reading.day.isoformat(),
        reading.watch_serial,
        reading.watch,
        reading.state,
        reading.garmin_day_bpm,
        reading.garmin_7day_avg_bpm,
        _utc_text(reading.reading_time),
        reading.utc_offset_s,
        None if created is None else _utc_text(created),
    )


def _stored_resting_hr(conn: sqlite3.Connection, day: date, watch_serial: int) -> DayReading | None:
    """The stored row of ``day`` and ``watch_serial`` as the ``DayReading`` that wrote it, or None
    when there is none. The day comes back as a ``date`` and the date-times as aware UTC values;
    a null 7-day figure or creation time comes back as None. Read-only."""
    row = conn.execute(
        f"SELECT {', '.join(_RESTING_HR_COLUMNS)} FROM daily_resting_hr WHERE day = ? AND watch_serial = ?",
        (day.isoformat(), watch_serial),
    ).fetchone()
    if row is None:
        return None
    created = row["file_time_created"]
    return DayReading(
        day=date.fromisoformat(row["day"]),
        watch_serial=row["watch_serial"],
        watch=row["watch"],
        state=row["state"],
        garmin_day_bpm=row["garmin_day_bpm"],
        garmin_7day_avg_bpm=row["garmin_7day_avg_bpm"],
        reading_time=datetime.fromisoformat(row["reading_time"]),
        utc_offset_s=row["utc_offset_s"],
        file_time_created=None if created is None else datetime.fromisoformat(created),
    )


def persist_resting_hr(
    conn: sqlite3.Connection,
    readings: Sequence[DayReading],
    *,
    after_write: Callable[[sqlite3.Connection, list[tuple[DayReading, str]]], None] | None = None,
) -> list[tuple[DayReading, str]]:
    """Store one file's readings and return each with what was done, in ``day`` order (F036
    reference section 2, the ``write`` row).

    ``readings`` is one file's ``day_readings`` result. In ``day`` order, inside one
    ``BEGIN IMMEDIATE`` transaction: a reading whose day and watch serial have no row is written
    (``stored``); one that ``outranks`` the stored row, read back as a ``DayReading``, replaces
    every column of it (``updated``); any other, an equal reading included, writes nothing
    (``unchanged``). The stored row is read inside the write lock, so no other upload can write
    between the comparison and the write. Any exception rolls the whole file back and propagates.

    ``after_write(conn, changes)``, when given, runs once, last inside that transaction: after
    every reading has been judged and written and before the commit, as ``persist_night``'s hook
    does. ``changes`` is the list this call returns. What the hook writes on ``conn`` is committed
    with the file's rows, and no other connection sees either before that. An exception the hook
    raises rolls the readings' rows and the hook's own writes back and propagates unchanged,
    leaving no transaction open. The hook runs when every change is ``unchanged`` too: the
    transaction is open all the same.

    An empty ``readings`` returns ``[]``, runs no statement and does not call the hook. A reading
    whose date-time names no UTC offset raises ``ValueError`` before the transaction opens, so
    nothing of its file is written and the hook is not called.

    The caller has run ``init_schema`` and holds no open transaction. A call made while ``conn``
    holds one raises ``sqlite3.OperationalError`` at the ``BEGIN IMMEDIATE`` and leaves that
    transaction, and what it has written and not yet committed, as it was."""
    ordered = sorted(readings, key=lambda reading: reading.day)
    if not ordered:
        return []
    rows = [_resting_hr_values(reading) for reading in ordered]
    columns = ", ".join(_RESTING_HR_COLUMNS)
    assignments = ", ".join(f"{column} = ?" for column in _RESTING_HR_COLUMNS[2:])
    changes: list[tuple[DayReading, str]] = []
    conn.execute("BEGIN IMMEDIATE")
    try:
        for reading, values in zip(ordered, rows, strict=True):
            stored = _stored_resting_hr(conn, reading.day, reading.watch_serial)
            if stored is None:
                conn.execute(
                    f"INSERT INTO daily_resting_hr ({columns})"
                    f" VALUES ({', '.join('?' for _ in _RESTING_HR_COLUMNS)})",
                    values,
                )
                change = RESTING_HR_STORED
            elif _outranks(reading, stored):
                conn.execute(
                    f"UPDATE daily_resting_hr SET {assignments} WHERE day = ? AND watch_serial = ?",
                    (*values[2:], *values[:2]),
                )
                change = RESTING_HR_UPDATED
            else:
                change = RESTING_HR_UNCHANGED
            changes.append((reading, change))
        if after_write is not None:
            after_write(conn, changes)
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return changes


def list_resting_hr(
    conn: sqlite3.Connection, since: date | None = None, until: date | None = None
) -> list[dict]:
    """The stored rows with every column, by ``day`` then ``watch_serial`` ascending.

    ``since`` and ``until`` bound ``day`` and are both inclusive; None leaves that side open. Each
    row is a dict in the table's column order with the values as stored: ``day`` as ``YYYY-MM-DD``
    text and the two date-times as UTC ISO-8601 text. One SELECT; nothing is written."""
    clauses: list[str] = []
    bounds: list[str] = []
    if since is not None:
        clauses.append("day >= ?")
        bounds.append(since.isoformat())
    if until is not None:
        clauses.append("day <= ?")
        bounds.append(until.isoformat())
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT {', '.join(_RESTING_HR_COLUMNS)} FROM daily_resting_hr{where} ORDER BY day, watch_serial",
        bounds,
    ).fetchall()
    return [{column: row[column] for column in _RESTING_HR_COLUMNS} for row in rows]


# ---------------------------------------------------------------------------
# F037: a running session's steady-stretch response summary (the
# session_response table; reference section 7)
#
# Appended below the earlier readers with its own import, as the load's and
# the daily resting heart rate's are, so the lines cited above stay in place.
# The rules live in ``metrics.steady_response``; this reads its inputs from
# the stored rows and writes the body it returns.
# ---------------------------------------------------------------------------
from runcoach_api.metrics import steady_response as _steady_response

SESSION_RESPONSE_TABLE = "session_response"


class SessionNotRunning(ValueError):
    """The stored session's sport is not running, so it has no response summary to recompute."""


def read_session_response_inputs(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """The session columns the response summary reads: ``session_id``, ``sport``,
    ``recording_interval``, ``hr_source``, ``start_time`` and ``timer_time_s``, as stored (null as
    None), and ``duration_s``, the stored summary's when the summary decodes to an object, else None
    (a summary that is null, not JSON or not an object); or None when ``session_id`` is not stored.
    The long-run fade judges the run long by the timer, falling back to ``duration_s``. One SELECT;
    nothing is written."""
    row = conn.execute(
        "SELECT session_id, sport, recording_interval, hr_source, start_time, timer_time_s, summary"
        " FROM sessions WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    if row is None:
        return None
    out = {
        key: row[key]
        for key in ("session_id", "sport", "recording_interval", "hr_source", "start_time", "timer_time_s")
    }
    summary = _decoded(row["summary"])
    out["duration_s"] = summary.get("duration_s") if isinstance(summary, dict) else None
    return out


def _session_is_running(conn: sqlite3.Connection, session_id: str) -> bool:
    """Whether the stored session's sport is running, by ``_SPORT_IS_RUNNING``: one SELECT."""
    return (
        conn.execute(
            f"SELECT 1 FROM sessions WHERE session_id = ? AND {_SPORT_IS_RUNNING}", (session_id,)
        ).fetchone()
        is not None
    )


def _session_response_body(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """The stored session's summary body, ``steady_response.summarize`` over its stored rows, or
    None for a session that is not a run; writes nothing.

    The segments are read from the **stored** records (``read_session_feature_inputs`` then
    ``session_features.segment_rows``), never from an upload's in-memory records, so an upload, an
    import, a sync and a recompute all read the same rows; the session mapping it is handed
    (``read_session_response_inputs``) carries the stored timer and the summary's ``duration_s``,
    which the long-run fade reads. ``summarize`` calls the reader only for
    a 1 Hz chest-strap run, so a ``not_1hz`` or ``not_chest_strap`` session reads no record. The
    seam a test patches to force a fault. A session that is not stored raises ``ValueError``."""
    session = read_session_response_inputs(conn, session_id)
    if session is None:
        raise ValueError(f"session {session_id} is not stored; nothing to summarise")

    def load_segments() -> list[dict]:
        inputs = read_session_feature_inputs(conn, session_id)
        if inputs is None:
            raise ValueError(f"session {session_id} is not stored; nothing to summarise")
        feature_session, records = inputs
        return session_features.segment_rows(feature_session, records)

    return _steady_response.summarize(session, load_segments)


def _write_session_response(conn: sqlite3.Connection, session_id: str, body: Mapping[str, object]) -> None:
    """Insert or replace one session's row, ``rules_version`` and ``status`` mirrored from the body.
    The body is serialised with ``allow_nan=False``, so a non-finite value raises ``ValueError``
    before anything is written."""
    text = json.dumps(body, allow_nan=False)
    conn.execute(
        f"""
        INSERT INTO {SESSION_RESPONSE_TABLE} (session_id, rules_version, status, body) VALUES (?, ?, ?, ?)
        ON CONFLICT (session_id) DO UPDATE SET
            rules_version = excluded.rules_version, status = excluded.status, body = excluded.body
        """,
        (session_id, body["rules_version"], body["status"], text),
    )


def _computed_body(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """``_session_response_body``, with None for a stored run treated as a fault (``ValueError``):
    only a session that is not a run has no body."""
    body = _session_response_body(conn, session_id)
    if body is None and _session_is_running(conn, session_id):
        raise ValueError(f"session {session_id}: the summary returned no body for a run")
    return body


# SQLite's primary result codes for a fault of the store itself: a busy or locked file, out of
# memory, a read-only file, a disk I/O error, a corrupt file, a full disk, a file that cannot be
# opened, a locking protocol error, a file that is not a database (F037 reference section 7).
_STORE_FAULT_CODES = frozenset(
    {
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_NOMEM,
        sqlite3.SQLITE_READONLY,
        sqlite3.SQLITE_IOERR,
        sqlite3.SQLITE_CORRUPT,
        sqlite3.SQLITE_FULL,
        sqlite3.SQLITE_CANTOPEN,
        sqlite3.SQLITE_PROTOCOL,
        sqlite3.SQLITE_NOTADB,
    }
)


def _is_store_fault(exc: BaseException) -> bool:
    """Whether ``exc`` is a fault of the store itself (the athlete's ruling of 2026-11-18, F037
    reference section 7: "a locked or corrupt file, a full disk").

    An error SQLite raised carries its result code (``sqlite_errorcode``): it is a store fault if
    and only if the primary code (``code & 0xFF``) is BUSY, LOCKED, NOMEM, READONLY, IOERR,
    CORRUPT, FULL, CANTOPEN, PROTOCOL or NOTADB. An error in our own SQL ("no such column", "no
    such table", a syntax error) carries SQLITE_ERROR, so it is an ordinary fault of the summary
    code even though its type is ``OperationalError``, as is any other code.

    An error with no code (raised by hand, not by SQLite) is judged by its type: an
    ``OperationalError``, an ``InternalError``, or an error whose type is exactly ``DatabaseError``
    is a store fault; ``IntegrityError``, ``ProgrammingError``, ``DataError`` and
    ``NotSupportedError`` are ordinary faults."""
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(exc, sqlite3.Error) and code is not None:
        return (code & 0xFF) in _STORE_FAULT_CODES
    if isinstance(exc, (sqlite3.OperationalError, sqlite3.InternalError)):
        return True
    return type(exc) is sqlite3.DatabaseError


def _save_session_response(conn: sqlite3.Connection, session_id: str) -> None:
    """Save the stored session's response summary inside ``persist``'s transaction (F037 AC8).

    Runs under ``SAVEPOINT session_response``: the body is computed (``_session_response_body``)
    and its one row inserted, then the savepoint is released. A session that is not a run gets no
    row. A fault of the store itself (``_is_store_fault``: a locked, corrupt or full database,
    judged by SQLite's error code when the error carries one) is re-raised with the savepoint still open, and ``persist``'s ``with conn:`` rolls the whole upload
    back, as any store fault fails an upload (the athlete's ruling of 2026-11-18). Any other
    ``Exception`` (not ``BaseException``), an error in our own SQL (SQLITE_ERROR) included, rolls back to the savepoint, releases it and is logged
    with ``logger.exception`` naming the session; it is not raised, so the upload is stored
    without its row (ruling R6, unlike the load's roll-back). A seam that returns None for a run,
    and a body that is not JSON (a nan), are such faults."""
    conn.execute("SAVEPOINT session_response")
    try:
        body = _computed_body(conn, session_id)
        if body is not None:
            _write_session_response(conn, session_id, body)
    except Exception as exc:
        if _is_store_fault(exc):
            raise
        conn.execute("ROLLBACK TO session_response")
        conn.execute("RELEASE session_response")
        logger.exception("session %s: response summary not saved", session_id)
        return
    conn.execute("RELEASE session_response")


def recompute_session_response(conn: sqlite3.Connection, session_id: str) -> dict | None:
    """Recompute one stored session's response summary and replace its row, returning the new
    body; or None when ``session_id`` is not stored, having written nothing (the route's 404, as
    ``recompute_session_load`` has it).

    One ``BEGIN IMMEDIATE`` transaction holds the write lock from the existence check to the
    commit. A session that is not a run raises ``SessionNotRunning`` (the route's 422) and writes
    nothing. Otherwise the body is computed as the upload's save computes it and written over any
    saved row (``INSERT ... ON CONFLICT DO UPDATE``). Unlike the upload's save, any fault here rolls
    the whole transaction back and propagates, so the saved row stays as it was."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not session_exists(conn, session_id):
            conn.rollback()
            return None
        if not _session_is_running(conn, session_id):
            raise SessionNotRunning(f"session {session_id} is not a run")
        body = _computed_body(conn, session_id)
        _write_session_response(conn, session_id, body)  # type: ignore[arg-type]
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return body


def list_session_response_inputs(conn: sqlite3.Connection, first_utc: str, last_utc: str) -> list[dict]:
    """The stored running sessions (``_SPORT_IS_RUNNING``) whose ``start_time`` lies in the UTC
    window, both bounds inclusive, each as ``session_id``, ``start_time`` and ``body``: the saved
    summary body (JSON-decoded) or None when no row is saved. Ordered by ``start_time`` then
    ``session_id``. One SELECT; nothing is written.

    The bounds are compared as stored text, so, as for ``read_hrv_rows``, they are ``isoformat()``
    of aware UTC datetimes (``+00:00``, never ``Z``). The caller widens the window by a day each side
    of the local weeks it serves, and ``metrics.response_weeks`` keeps the sessions whose local date
    falls in them."""
    rows = conn.execute(
        f"""
        SELECT s.session_id, s.start_time, r.body
        FROM sessions s LEFT JOIN {SESSION_RESPONSE_TABLE} r ON r.session_id = s.session_id
        WHERE s.{_SPORT_IS_RUNNING} AND s.start_time >= ? AND s.start_time <= ?
        ORDER BY s.start_time, s.session_id
        """,
        (first_utc, last_utc),
    ).fetchall()
    return [
        {"session_id": row["session_id"], "start_time": row["start_time"], "body": _json_load(row["body"])}
        for row in rows
    ]


# SQLite's words for a SELECT on a store last opened before the session_response table existed.
_NO_SESSION_RESPONSE_TABLE = f"no such table: {SESSION_RESPONSE_TABLE}"


def _response_sessions_without_table(conn: sqlite3.Connection, first_utc: str, last_utc: str) -> list[dict]:
    """``list_session_response_inputs`` on a store that has no ``session_response`` table: the
    running sessions in the window, each with no saved body, so every one is counted ``not_saved``.
    One SELECT; no table is made here."""
    rows = conn.execute(
        f"""
        SELECT session_id, start_time FROM sessions
        WHERE {_SPORT_IS_RUNNING} AND start_time >= ? AND start_time <= ?
        ORDER BY start_time, session_id
        """,
        (first_utc, last_utc),
    ).fetchall()
    return [{"session_id": row["session_id"], "start_time": row["start_time"], "body": None} for row in rows]


@dataclasses.dataclass(frozen=True)
class ResponseInputs:
    """What ``read_response_inputs`` read: the running sessions as ``list_session_response_inputs``
    returns them (every ``body`` None on a store without the table), the threshold rows as
    ``read_threshold_effort_rows`` returns them (empty when they could not be read), and
    ``threshold_error``, the message of the ordinary fault that stopped the threshold read, else
    None; then the Riegel rows (``_read_riegel_races``; empty unless asked for, or when they could
    not be read) and ``riegel_error``, the message of the ordinary fault that stopped that read,
    else None."""

    sessions: list[dict]
    threshold_rows: list[dict]
    threshold_error: str | None
    riegel_rows: list[dict] = dataclasses.field(default_factory=list)
    riegel_error: str | None = None


def read_response_inputs(
    conn: sqlite3.Connection,
    first_utc: str,
    last_utc: str,
    workout_names: Sequence[str],
    make_needs_features: Callable[[list[sqlite3.Row]], Callable[[dict], bool]] | None = None,
) -> ResponseInputs:
    """The running sessions in the UTC window and the threshold rows ``GET /metrics/response``
    reads, as one snapshot (F038 reference section 2).

    One deferred ``BEGIN``, always rolled back, so nothing is written and the caller holds no open
    transaction after a return or a raise. The sessions half runs first:
    ``list_session_response_inputs``; on a store last opened before the ``session_response`` table
    existed (SQLite's "no such table: session_response") every running session in the window is
    read with ``body`` None (``_response_sessions_without_table``), and no table is made. Any
    other error in that half propagates. The threshold half runs second, inside the same
    transaction: the rows ``read_threshold_effort_rows`` returns (its unreadable list is not
    kept). A fault of the store itself (``_is_store_fault``) propagates; any other ``Exception``
    is carried as ``threshold_error`` (its message, else its type's name) with no threshold rows.
    A failing SELECT does not end a deferred transaction, so every half reads one snapshot.

    ``make_needs_features`` (F043 reference section 2 item 3) asks for the Riegel half, the b the
    tied band converts races with: ``None``, the default, reads none. Given, and the threshold half
    read, it runs third in the same transaction as ``read_state_inputs`` reads b:
    ``read_session_load_rows``, then the caller's factory on those rows, which returns the Riegel
    predicate, then ``_read_riegel_races``, each race's F013 features computed at most once and
    shared with the threshold half. A store fault propagates; any other ``Exception`` (the factory's
    included) is carried as ``riegel_error`` with no Riegel rows, so the caller falls back to the
    population b."""
    conn.execute("BEGIN")
    try:
        try:
            sessions = list_session_response_inputs(conn, first_utc, last_utc)
        except sqlite3.OperationalError as exc:
            if _NO_SESSION_RESPONSE_TABLE not in str(exc):
                raise
            sessions = _response_sessions_without_table(conn, first_utc, last_utc)
        threshold_rows: list[dict] = []
        threshold_error: str | None = None
        features_by_session: dict[str, dict | None] = {}
        named: set[str] = set()
        try:
            threshold_rows, _unreadable, named = _threshold_effort_rows_in(conn, workout_names, features_by_session)
        except Exception as exc:
            if _is_store_fault(exc):
                raise
            threshold_rows = []
            threshold_error = str(exc) or type(exc).__name__
        riegel_rows: list[dict] = []
        riegel_error: str | None = None
        if make_needs_features is not None and threshold_error is None:
            try:
                needs_features = make_needs_features(read_session_load_rows(conn))
                riegel_rows = _read_riegel_races(conn, named, needs_features, features_by_session)
            except Exception as exc:
                if _is_store_fault(exc):
                    raise
                riegel_rows = []
                riegel_error = str(exc) or type(exc).__name__
    finally:
        conn.rollback()
    return ResponseInputs(sessions, threshold_rows, threshold_error, riegel_rows, riegel_error)


def _response_body_or_text(text: str | None):
    """A saved response body JSON-decoded, None when no row is saved, or the stored text itself
    (a ``str``) when it does not decode, so one corrupt body never fails the ``GET /state``
    snapshot; a reader treats a body that is not a mapping as unreadable."""
    try:
        return _json_load(text)
    except (ValueError, RecursionError):
        return text


def _state_response_rows_in(conn: sqlite3.Connection, first_utc: str, as_of_utc: str) -> list[dict]:
    """The response rows of the ``GET /state`` snapshot (F039 reference section 2, F040 reference
    section 3): the stored running sessions (``_SPORT_IS_RUNNING``) with
    ``first_utc <= start_time <= as_of_utc``, each as ``session_id``, ``start_time``, ``body``
    (the saved response body, JSON-decoded; None when no row is saved; the stored text as a
    ``str`` when it does not decode; a stored ``NaN`` decodes as ``nan``), ``activity_tag`` (as
    stored now), ``timer_time_s`` and ``duration_s`` (the summary's, when the summary decodes to an
    object, else None). Ordered by ``start_time`` then ``session_id``. One SELECT; nothing is
    written; opens no transaction (``read_state_inputs`` calls it inside its own).

    The bounds are compared as stored text, so they are ``isoformat()`` of aware UTC datetimes
    (``+00:00``, never ``Z``): a ``Z`` or ``-07:00`` bound naming the same instant compares wrongly,
    and nothing here converts it. A store last opened before the ``session_response`` table
    existed reads no rows; any other error propagates."""
    try:
        rows = conn.execute(
            f"""
            SELECT s.session_id, s.start_time, s.activity_tag, s.timer_time_s, s.summary, r.body
            FROM sessions s LEFT JOIN {SESSION_RESPONSE_TABLE} r ON r.session_id = s.session_id
            WHERE s.{_SPORT_IS_RUNNING} AND s.start_time >= ? AND s.start_time <= ?
            ORDER BY s.start_time, s.session_id
            """,
            (first_utc, as_of_utc),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _NO_SESSION_RESPONSE_TABLE not in str(exc):
            raise
        return []
    response_rows: list[dict] = []
    for row in rows:
        summary = _decoded(row["summary"])
        response_rows.append(
            {
                "session_id": row["session_id"],
                "start_time": row["start_time"],
                "body": _response_body_or_text(row["body"]),
                "activity_tag": row["activity_tag"],
                "timer_time_s": row["timer_time_s"],
                "duration_s": summary.get("duration_s") if isinstance(summary, dict) else None,
            }
        )
    return response_rows


# ---------------------------------------------------------------------------
# F041: the build-up report's reads (reference section 8, "Reads")
#
# Appended at the end so the lines cited above stay in place. One snapshot of
# the load chart's rows, the saved response bodies, the stored resting-HR
# rows, the episodes and the race rows. The race rows come from the stored
# summary and the saved load body only: nothing here computes a session
# feature or runs a threshold reader.
# ---------------------------------------------------------------------------

# The whole history as the UTC window ``list_session_response_inputs`` takes: its bounds are
# compared as stored text, and every stored ``start_time`` (four-digit year first) sorts between.
_BUILDUP_FIRST_UTC = "0000-01-01T00:00:00+00:00"
_BUILDUP_LAST_UTC = "9999-12-31T23:59:59.999999+00:00"


def _saved_threshold_hr(body_text: str | None):
    """The saved load body's ``inputs.threshold_hr_bpm.value`` as stored, or None when no load row
    is saved, the body does not decode to an object, or any step of that path is missing."""
    body = _decoded(body_text)
    inputs = body.get("inputs") if isinstance(body, dict) else None
    block = inputs.get("threshold_hr_bpm") if isinstance(inputs, dict) else None
    return block.get("value") if isinstance(block, dict) else None


def _buildup_race_rows(conn: sqlite3.Connection) -> list[dict]:
    """Every running session tagged ``race``, by ``start_time`` then ``session_id``, as
    ``session_id``, ``start_time``, ``name`` and ``hr_source`` (the stored columns), the stored
    summary's ``avg_heart_rate``, ``distance_m`` and ``duration_s`` (each None when the summary
    does not decode to an object or lacks it) and ``threshold_hr_bpm`` (``_saved_threshold_hr``
    of the saved load body; a LEFT JOIN, so a race with no saved load is read with None). One
    SELECT; opens no transaction."""
    rows = conn.execute(
        f"""
        SELECT s.session_id, s.start_time, s.name, s.hr_source, s.summary, l.body
        FROM sessions s LEFT JOIN {SESSION_LOADS_TABLE} l USING (session_id)
        WHERE s.sport = ? AND s.activity_tag = ?
        ORDER BY s.start_time, s.session_id
        """,
        (_threshold_pace.RUNNING, _threshold_pace.RACE),
    ).fetchall()
    races: list[dict] = []
    for row in rows:
        summary = _decoded(row["summary"])
        summary = summary if isinstance(summary, dict) else {}
        races.append(
            {
                "session_id": row["session_id"],
                "start_time": row["start_time"],
                "name": row["name"],
                "hr_source": row["hr_source"],
                "avg_heart_rate": summary.get("avg_heart_rate"),
                "distance_m": summary.get("distance_m"),
                "duration_s": summary.get("duration_s"),
                "threshold_hr_bpm": _saved_threshold_hr(row["body"]),
            }
        )
    return races


def read_buildup_inputs(conn: sqlite3.Connection) -> dict:
    """What the build-up report reads, as one snapshot of the store (F041 reference section 8).

    A dict of ``load_rows`` (``read_session_load_rows``, for the load chart),
    ``response_sessions`` (``list_session_response_inputs`` over the whole history; on a store
    last opened before the ``session_response`` table existed, every running session with
    ``body`` None, as ``read_response_inputs`` reads them, and no table is made), ``resting_hr``
    (``list_resting_hr`` with no bounds), ``episodes`` (``list_episodes``) and ``races``
    (``_buildup_race_rows``).

    One deferred ``BEGIN``, always rolled back, so nothing is written and the caller holds no
    open transaction after a return or a raise; a failing SELECT does not end a deferred
    transaction, so the reads are one snapshot. Any error other than the missing response table,
    a fault of the store itself included, propagates. No session feature is computed."""
    conn.execute("BEGIN")
    try:
        load_rows = read_session_load_rows(conn)
        try:
            response_sessions = list_session_response_inputs(conn, _BUILDUP_FIRST_UTC, _BUILDUP_LAST_UTC)
        except sqlite3.OperationalError as exc:
            if _NO_SESSION_RESPONSE_TABLE not in str(exc):
                raise
            response_sessions = _response_sessions_without_table(conn, _BUILDUP_FIRST_UTC, _BUILDUP_LAST_UTC)
        resting_hr = list_resting_hr(conn)
        episodes = list_episodes(conn)
        races = _buildup_race_rows(conn)
    finally:
        conn.rollback()
    return {
        "load_rows": load_rows,
        "response_sessions": response_sessions,
        "resting_hr": resting_hr,
        "episodes": episodes,
        "races": races,
    }


# ---------------------------------------------------------------------------
# F047: the morning wellness answers
#
# Appended below the earlier functions, so the lines cited by number stay in place.
# ---------------------------------------------------------------------------
WELLNESS_ITEMS: tuple[str, ...] = ("fatigue", "sleep", "soreness", "stress", "mood")


def persist_wellness(conn: sqlite3.Connection, day: date, answers: Mapping[str, int | None], at: str) -> None:
    """Store ``day``'s five answers, replacing any row the day already has (F047 AC-1).

    ``answers`` maps each of ``WELLNESS_ITEMS`` to 1-5; an item absent or None was skipped and is
    stored NULL, so a later POST that skips an item clears that item's earlier answer. ``at`` is
    ``answered_at``. Values are not screened here: the route's ``WellnessReport`` does that. The
    caller has run ``init_schema`` and holds no open transaction; a fault rolls the write back."""
    values = [answers.get(item) for item in WELLNESS_ITEMS]
    try:
        conn.execute(
            "INSERT INTO wellness_answers (day, fatigue, sleep, soreness, stress, mood, answered_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(day) DO UPDATE SET fatigue = excluded.fatigue, "
            "sleep = excluded.sleep, soreness = excluded.soreness, stress = excluded.stress, "
            "mood = excluded.mood, answered_at = excluded.answered_at",
            (day.isoformat(), *values, at),
        )
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


# ---------------------------------------------------------------------------
# F047: the readiness readers (appended so the lines cited above stay in place)
# ---------------------------------------------------------------------------
_WELLNESS_COLUMNS: tuple[str, ...] = ("day", *WELLNESS_ITEMS, "answered_at")
_RUN_LOAD_COLUMNS: tuple[str, ...] = ("start_time", "timer_time_s", "load_value")


def read_wellness(conn: sqlite3.Connection, since: date, until: date) -> list[dict]:
    """The ``wellness_answers`` rows with ``day`` in [``since``, ``until``] (both inclusive), by day.

    Each row is a dict of ``day`` (``YYYY-MM-DD``), the five ``WELLNESS_ITEMS`` (1-5 or None when
    skipped) and ``answered_at`` as stored. One SELECT; nothing is written."""
    rows = conn.execute(
        f"SELECT {', '.join(_WELLNESS_COLUMNS)} FROM wellness_answers WHERE day >= ? AND day <= ? ORDER BY day",
        (since.isoformat(), until.isoformat()),
    ).fetchall()
    return [dict(zip(_WELLNESS_COLUMNS, row)) for row in rows]


def read_run_loads(conn: sqlite3.Connection, since_iso: str, until_iso: str) -> list[dict]:
    """Every running session with a saved load whose ``start_time`` is in [``since_iso``, ``until_iso``).

    The bounds are UTC ISO text in the stored form (``2026-12-15T05:00:00+00:00``) and compare as
    text against ``sessions.start_time``; the caller converts local bounds to UTC. Each row is a dict
    of ``start_time``, ``timer_time_s`` and ``load_value`` (None when the load was unavailable), by
    ``start_time``. A session with no ``SESSION_LOADS_TABLE`` row is not returned. One SELECT; nothing
    is written."""
    rows = conn.execute(
        f"""
        SELECT s.start_time, s.timer_time_s, l.load_value
        FROM sessions s JOIN {SESSION_LOADS_TABLE} l USING (session_id)
        WHERE s.{_SPORT_IS_RUNNING} AND s.start_time >= ? AND s.start_time < ?
        ORDER BY s.start_time
        """,
        (since_iso, until_iso),
    ).fetchall()
    return [dict(zip(_RUN_LOAD_COLUMNS, row)) for row in rows]
