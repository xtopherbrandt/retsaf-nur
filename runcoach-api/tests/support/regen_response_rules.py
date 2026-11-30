"""``tests/support/regen_response_rules.py``: the response summary's output pin and its fill.

The pin, ``tests/data/response-rules.json``, holds what the stored-record path
(``db._session_response_body``: ``read_session_feature_inputs``, then
``session_features.segment_rows``, then ``steady_response.summarize``) returns for three uploaded
fixtures, under the key ``str(steady_response.RULES_VERSION)``. Each pinned body is the status, the
steady and band minute counts, and every ``steady`` entry's ``minute``, ``gap_pace_s_km``, ``hr``
and ``ef``.

Loaded by ``test_response_rules_version_pin.py`` with ``importlib.util.spec_from_file_location``,
as the other ``tests/support`` modules are. Run as a script, it is the fill: it uploads the three
fixtures into a temporary store (never the athlete's), computes their bodies and writes them under
the current ``RULES_VERSION`` key. It writes only a new key: a key already in the file is refused,
so changing an existing version's numbers can only be done by hand and shows as a hand diff in
review.

    uv run python runcoach-api/tests/support/regen_response_rules.py
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

from fastapi.testclient import TestClient
from runcoach_api import db
from runcoach_api.config import AppConfig
from runcoach_api.main import app
from runcoach_api.metrics import steady_response

TESTS = Path(__file__).resolve().parent.parent
FIXTURES_DIR = TESTS / "fixtures"
PIN_PATH = TESTS / "data" / "response-rules.json"
FIXTURES = ("strap_run_hrv.fit", "dev_fields_run.fit", "hilly_long_run_17k_fr945.fit")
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


def current_bodies() -> dict[str, dict]:
    """Every fixture's pinned shape, uploaded into the store ``db.get_connection`` opens now."""
    with TestClient(app) as client:
        return {name: pinned_shape(upload_body(client, name)) for name in FIXTURES}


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
    """The red messages, one per fixture whose body differs from its pinned one (or is missing)."""
    out: list[str] = []
    for name in FIXTURES:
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
    data[key] = {name: bodies[name] for name in FIXTURES}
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


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        _isolate(Path(tmp) / "data")
        bodies = current_bodies()
    try:
        write_new_version(PIN_PATH, steady_response.RULES_VERSION, bodies)
    except FileExistsError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"wrote RULES_VERSION {steady_response.RULES_VERSION} to {PIN_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
