"""``tests/support/regen_response_rules.py``: the response summary's output pin and its fill.

The pin, ``tests/data/response-rules.json``, holds what the stored-record path
(``db._session_response_body``: ``read_session_feature_inputs``, then
``session_features.segment_rows``, then ``steady_response.summarize``) returns for three uploaded
fixtures and one constructed record stream (``CONSTRUCTED``), under the key
``str(steady_response.RULES_VERSION)``. Each pinned body is the status, the steady and band minute
counts, and every ``steady`` entry's ``minute``, ``gap_pace_s_km``, ``hr`` and ``ef``.

The constructed stream is a 1 Hz chest-strap run written through ``db.persist`` into the same store
as the uploads. The three fixtures have every segment graded and no moving gap; this stream adds the
paths they miss: a moving gap of ``GAP_S`` seconds over ``GAP_M`` metres (3.25 m/s, a break over
``SEGMENT_MAX_DT_S`` that counts because it moves at ``MOVING_GAP_MIN_SPEED_M_S`` or more), two
minutes with altitude missing (ungraded segments, ``g = 1``) and steady minutes on both sides of
each. It climbs at 1 % throughout, so if the gap stopped counting, the reconstructed distance would
lose ``GAP_M`` under a rising altitude and the grade windows across it would steepen. Built with
additions and multiplications only (no transcendental call), so it is the same on every platform.

Loaded by ``test_response_rules_version_pin.py`` with ``importlib.util.spec_from_file_location``,
as the other ``tests/support`` modules are. Run as a script, it is the fill: it computes every
case's body in a temporary store (never the athlete's) and writes them under the current
``RULES_VERSION`` key. It writes only a new key: a key already in the file is refused, so changing
an existing version's numbers can only be done by hand and shows as a hand diff in review.

    uv run python runcoach-api/tests/support/regen_response_rules.py

``--add-case NAME`` adds one case that the current version's key does not hold yet, and refuses a
case it already holds, so no existing case's numbers change:

    uv run python runcoach-api/tests/support/regen_response_rules.py --add-case NAME
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api.config import AppConfig
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.main import app
from runcoach_api.metrics import session_features, steady_response
from runcoach_api.models import Record, Session

TESTS = Path(__file__).resolve().parent.parent
FIXTURES_DIR = TESTS / "fixtures"
PIN_PATH = TESTS / "data" / "response-rules.json"
FIXTURES = ("strap_run_hrv.fit", "dev_fields_run.fit", "hilly_long_run_17k_fr945.fit")
CONSTRUCTED = ("constructed_moving_gap_ungraded",)
CASES = FIXTURES + CONSTRUCTED

# The constructed stream (module docstring): an hour at 1 Hz, the gap and the altitude hole well
# after minute 10, so steady minutes can sit on both sides of each.
RUN_S = 3600
GAP_START_S = 2400
GAP_S = 20
GAP_M = 65.0  # 3.25 m/s across the gap
NO_ALTITUDE_FROM_S = 1500
NO_ALTITUDE_TO_S = 1620  # exclusive: two minutes without altitude
CLIMB = 0.01  # altitude rises 1 m per 100 m of distance
#: A moving-gap threshold above the gap's speed, which makes the gap a break that counts nothing.
GAP_MUTANT_SPEED_M_S = 4.0
CONSTRUCTED_DEVICE = "constructed-response-pin"
CONSTRUCTED_START = "2026-01-04T07:00:00+00:00"
COUNT_KEYS = ("status", "steady_minutes", "band_minutes")
STEADY_KEYS = ("minute", "gap_pace_s_km", "hr", "ef")
REL_TOL = 1e-9
REMEDY = (
    "Raise RULES_VERSION and re-run the fill (tests/support/regen_response_rules.py writes the new "
    "version's key). The pin uploads its fixtures, so a decoder or gate change fires it too."
)


def pinned_shape(body: Mapping[str, object]) -> dict:
    """The part of a summary body the pin holds: the counts and each steady minute's four numbers."""
    out: dict = {key: body.get(key) for key in COUNT_KEYS}
    out["steady"] = [{key: entry[key] for key in STEADY_KEYS} for entry in body.get("steady") or ()]
    return out


def upload_body(client: TestClient, name: str) -> dict:
    """Upload one fixture into the current store and return its stored-record summary body."""
    response = client.post("/sessions", files={"file": (name, (FIXTURES_DIR / name).read_bytes())})
    if response.status_code != 201:
        raise RuntimeError(f"{name}: upload failed with {response.status_code}: {response.text}")
    session_id = response.json()["session_id"]
    conn = db.get_connection()
    try:
        body = db._session_response_body(conn, session_id)
    finally:
        conn.close()
    if body is None:
        raise RuntimeError(f"{name}: the summary returned no body")
    return body


def constructed_session_and_records() -> tuple[Session, list[Record]]:
    """The constructed stream (module docstring) as the canonical session and its records."""
    records: list[Record] = []
    distance = 0.0
    for t in range(RUN_S + 1):
        if GAP_START_S < t < GAP_START_S + GAP_S:
            continue  # the watch wrote nothing while the runner kept going
        # A triangle wave between 3.2 and 3.3 m/s over four minutes: paces vary, within 5 %.
        speed = 3.2 + 0.1 * abs((t % 240) - 120) / 120
        if t == GAP_START_S + GAP_S:
            distance += GAP_M
        elif t > 0:
            distance += speed
        no_altitude = NO_ALTITUDE_FROM_S <= t < NO_ALTITUDE_TO_S
        records.append(
            Record(
                t=float(t),
                distance=distance,
                speed=speed,
                heart_rate=float(140 + t // 300),
                cadence=170.0,
                altitude=None if no_altitude else 100.0 + CLIMB * distance,
            )
        )
    session = Session(
        session_id=derive_session_id(CONSTRUCTED_DEVICE, CONSTRUCTED_START),
        sport="running",
        source_vendor="garmin",
        start_time=CONSTRUCTED_START,
        source_device=CONSTRUCTED_DEVICE,
        recording_interval="1hz",
        hr_source="chest_strap",
        timer_time_s=float(RUN_S),
        summary={"duration_s": float(RUN_S)},
    )
    return session, records


def store_constructed(conn) -> str:
    """Write the constructed stream into the store through ``db.persist`` (once: a second call
    finds it stored) and return its session id."""
    session, records = constructed_session_and_records()
    db.init_schema(conn)
    stored = conn.execute("SELECT 1 FROM sessions WHERE session_id = ?", (session.session_id,)).fetchone()
    if stored is None:
        db.persist(conn, session, records, [], {})
    return session.session_id


def constructed_rows_and_body() -> tuple[list[dict], dict]:
    """The constructed stream's ``segment_rows`` read back from the store, and its summary body."""
    conn = db.get_connection()
    try:
        session_id = store_constructed(conn)
        inputs = db.read_session_feature_inputs(conn, session_id)
        assert inputs is not None
        rows = session_features.segment_rows(*inputs)
        body = db._session_response_body(conn, session_id)
    finally:
        conn.close()
    if body is None:
        raise RuntimeError(f"{CONSTRUCTED[0]}: the summary returned no body")
    return rows, body


def constructed_bodies() -> dict[str, dict]:
    """The constructed case's pinned shape, from the store ``db.get_connection`` opens now."""
    return {CONSTRUCTED[0]: pinned_shape(constructed_rows_and_body()[1])}


def current_bodies() -> dict[str, dict]:
    """Every case's pinned shape: the fixtures uploaded into, and the constructed stream written
    into, the store ``db.get_connection`` opens now."""
    with TestClient(app) as client:
        bodies = {name: pinned_shape(upload_body(client, name)) for name in FIXTURES}
        bodies.update(constructed_bodies())
    return bodies


def case_body(name: str) -> dict:
    """One case's pinned shape, computed in the current store."""
    if name in CONSTRUCTED:
        with TestClient(app):
            return constructed_bodies()[name]
    if name in FIXTURES:
        with TestClient(app) as client:
            return pinned_shape(upload_body(client, name))
    raise KeyError(f"{name!r} is not a case; the cases are {', '.join(CASES)}")


def _same(old: object, new: object) -> bool:
    if isinstance(old, bool) or isinstance(new, bool) or isinstance(old, str) or isinstance(new, str):
        return old == new
    if isinstance(old, (int, float)) and isinstance(new, (int, float)):
        return math.isclose(float(old), float(new), rel_tol=REL_TOL)
    return old == new


def _minute(entry: Mapping[str, object] | None) -> object:
    return None if entry is None else entry.get("minute")


def first_difference(fixture: str, old: Mapping[str, object], new: Mapping[str, object]) -> str | None:
    """None when ``new`` matches ``old``; otherwise one red message naming the fixture, the first
    differing steady minute and its old and new value (and any count that moved), then the remedy.
    It names one value, never a block of new values to paste."""
    counts = [f"{key} {old.get(key)!r} -> {new.get(key)!r}" for key in COUNT_KEYS if not _same(old.get(key), new.get(key))]
    old_steady = list(old.get("steady") or ())
    new_steady = list(new.get("steady") or ())
    where = None
    for index in range(max(len(old_steady), len(new_steady))):
        o = old_steady[index] if index < len(old_steady) else None
        n = new_steady[index] if index < len(new_steady) else None
        if o is None or n is None:
            minute = _minute(o) if o is not None else _minute(n)
            where = (
                f"first differing minute {minute!r} (steady entry {index}): "
                f"old {'absent' if o is None else 'present'}, new {'absent' if n is None else 'present'}"
            )
            break
        for key in STEADY_KEYS:
            if not _same(o.get(key), n.get(key)):
                where = (
                    f"first differing minute {_minute(o)!r} (steady entry {index}): "
                    f"{key} old {o.get(key)!r} new {n.get(key)!r}"
                )
                break
        if where is not None:
            break
    if where is None and not counts:
        return None
    parts = [f"{fixture}: the response summary moved under RULES_VERSION {steady_response.RULES_VERSION}"]
    if counts:
        parts.append("counts " + ", ".join(counts))
    if where is not None:
        parts.append(where)
    return "; ".join(parts) + ". " + REMEDY


def compare(pinned: Mapping[str, Mapping[str, object]], current: Mapping[str, Mapping[str, object]]) -> list[str]:
    """The red messages, one per case whose body differs from its pinned one (or is missing)."""
    out: list[str] = []
    for name in CASES:
        if name not in pinned or name not in current:
            out.append(f"{name}: missing from the {'pin' if name not in pinned else 'current bodies'}. {REMEDY}")
            continue
        message = first_difference(name, pinned[name], current[name])
        if message is not None:
            out.append(message)
    return out


def read_pin(path: Path = PIN_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_new_version(path: Path, version: int, bodies: Mapping[str, Mapping[str, object]]) -> None:
    """Add ``bodies`` under ``str(version)``, keeping every other key; refuse a key already there."""
    key = str(version)
    data = read_pin(path) if path.exists() else {}
    if key in data:
        raise FileExistsError(
            f"{path.name} already holds RULES_VERSION {key}; the fill writes only a new version's key. "
            "Raise RULES_VERSION first (a hand edit of an existing version shows as a diff in review)."
        )
    data[key] = {name: bodies[name] for name in CASES}
    _write(path, data)


def add_case(path: Path, version: int, name: str, body: Mapping[str, object]) -> None:
    """Add one case ``name`` under the existing key ``str(version)``, keeping every other case as
    it is. A missing key or an unknown name raises ``KeyError``; a case the key already holds raises
    ``FileExistsError`` (changing an existing case's numbers is a hand edit, a diff in review)."""
    key = str(version)
    data = read_pin(path)
    if key not in data:
        raise KeyError(f"{path.name} holds no RULES_VERSION {key}; the full fill writes a new version")
    if name not in CASES:
        raise KeyError(f"{name!r} is not a case; the cases are {', '.join(CASES)}")
    if name in data[key]:
        raise FileExistsError(
            f"{path.name} already holds {name} under RULES_VERSION {key}; --add-case adds only a case "
            "the version does not hold (a hand edit of an existing case shows as a diff in review)."
        )
    cases = dict(data[key])
    cases[name] = dict(body)
    data[key] = {n: cases[n] for n in CASES if n in cases}
    _write(path, data)


def _write(path: Path, data: Mapping[str, object]) -> None:
    ordered = {k: data[k] for k in sorted(data, key=int)}
    path.write_text(json.dumps(ordered, indent=1, allow_nan=False) + "\n", encoding="utf-8", newline="\n")


def _isolate(data_dir: Path) -> None:
    """Point the store at ``data_dir``, as the tests' autouse fixture does: the athlete's store is
    never opened."""
    fake_config = AppConfig(
        host="127.0.0.1",
        port=8000,
        data_dir=data_dir,
        resting_hrv_profile_names=[],
        threshold_workout_names=[],
        athlete_timezone="UTC",
    )
    db.config_module.load_config = lambda *a, **k: fake_config
    db._load_config_cached.cache_clear()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fill the response summary's output pin.")
    parser.add_argument(
        "--add-case",
        metavar="NAME",
        help="add one case the current RULES_VERSION does not hold yet; refuses a case it holds",
    )
    args = parser.parse_args(argv)
    version = steady_response.RULES_VERSION
    with tempfile.TemporaryDirectory() as tmp:
        _isolate(Path(tmp) / "data")
        try:
            if args.add_case is not None:
                if args.add_case in read_pin().get(str(version), {}):
                    # Refuse before computing anything.
                    add_case(PIN_PATH, version, args.add_case, {})
                body = case_body(args.add_case)
            else:
                bodies = current_bodies()
        except (KeyError, FileExistsError) as error:
            print(error, file=sys.stderr)
            return 1
    try:
        if args.add_case is not None:
            add_case(PIN_PATH, version, args.add_case, body)
        else:
            write_new_version(PIN_PATH, version, bodies)
    except (KeyError, FileExistsError) as error:
        print(error, file=sys.stderr)
        return 1
    what = f"case {args.add_case}" if args.add_case is not None else "every case"
    print(f"wrote {what} under RULES_VERSION {version} to {PIN_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
