"""``GET /sessions?on=YYYY-MM-DD``: the sessions that start on one local day in ``athlete_timezone`` (F042 AC7).

The day is ``[local midnight, next local midnight)`` in the configured zone, converted to UTC with
``zoneinfo``, so a 23-hour or 25-hour day is the day the athlete lived. Every test here sets the zone
to America/Vancouver (the autouse store reads UTC, under which a local day and a UTC day coincide and
no test could tell them apart). Sessions go in through ``db.persist`` as in
``test_sessions_list_route.py``; their start times are written in the stored ``+00:00`` spelling.

Probe table (inputs the filter reads, and what each must do):

| ``on`` | expected |
|---|---|
| a DST-start day (2026-03-08, 23 h) | the rows from 08:00Z that day to 07:00Z the next, both edges tested |
| a run at 23:30 local (07:30Z next UTC day) | listed on its local date, not on the UTC date |
| 0001-01-01 and 9999-12-31 in a zone east of UTC | 200 with no rows (the bound past the calendar is open) |
| a wrong month or day, basic format, one-digit parts, a time, spaces, text, empty | 422 at ``("query", "on")`` |
| absent | the route as F019 serves it |
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api.config import AppConfig
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.main import app
from runcoach_api.models import Context, Session

ZONE = "America/Vancouver"
CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "openapi.yaml"


@pytest.fixture
def zone(isolated_data_dir, monkeypatch: pytest.MonkeyPatch):
    """Point the config's ``athlete_timezone`` at ``name`` (default Vancouver), keeping the isolated store."""

    def _set(name: str = ZONE) -> None:
        cfg = AppConfig(
            host="127.0.0.1",
            port=8000,
            data_dir=isolated_data_dir,
            resting_hrv_profile_names=[],
            threshold_workout_names=[],
            athlete_timezone=name,
        )
        monkeypatch.setattr(db_module.config_module, "load_config", lambda *a, **k: cfg)
        db_module._load_config_cached.cache_clear()

    _set()
    return _set


def _persist(start_time: str, device: str, tag: str | None = None) -> str:
    session = Session(
        session_id=derive_session_id(device, start_time),
        sport="other",
        source_vendor="garmin",
        start_time=start_time,
        source_device=device,
        activity_tag=tag,
        context=Context(provenance={}),
    )
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
        db_module.persist(conn, session, [], [], {})
    finally:
        conn.close()
    return session.session_id


def _ids(client: TestClient, **params) -> tuple[list[str], str | None]:
    response = client.get("/sessions", params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    return [item["session_id"] for item in body["items"]], body["next_cursor"]


def _walk(client: TestClient, **params) -> list[str]:
    seen: list[str] = []
    since = None
    for _ in range(100):
        ids, since = _ids(client, **params) if since is None else _ids(client, since=since, **params)
        seen.extend(ids)
        if since is None:
            return seen
    raise AssertionError("the walk did not terminate")


def test_on_returns_only_that_local_day(zone) -> None:
    """2026-03-08 is the DST start in Vancouver: local midnight is 08:00Z (PST) and the next local
    midnight is 07:00Z on the 9th (PDT). A fixed -8 h offset would list the 07:00Z row; a UTC day would
    list the 00:00Z row and drop the late ones."""
    with TestClient(app) as client:
        before = _persist("2026-03-08T07:59:59+00:00", "d-before")  # 2026-03-07 23:59:59 PST
        first = _persist("2026-03-08T08:00:00+00:00", "d-first")  # 2026-03-08 00:00 PST
        mid = _persist("2026-03-08T20:00:00+00:00", "d-mid")  # 2026-03-08 13:00 PDT
        last = _persist("2026-03-09T06:59:59+00:00", "d-last")  # 2026-03-08 23:59:59 PDT
        after = _persist("2026-03-09T07:00:00+00:00", "d-after")  # 2026-03-09 00:00 PDT
        utc_day = _persist("2026-03-08T00:00:00+00:00", "d-utc")  # 2026-03-07 16:00 PST
        ids, cursor = _ids(client, on="2026-03-08")
        print(f"  on 2026-03-08: {ids}")
        assert ids == [last, mid, first], ids
        assert cursor is None
        assert _ids(client, on="2026-03-07")[0] == [before, utc_day]
        assert _ids(client, on="2026-03-09")[0] == [after]
        assert _ids(client, on="2026-03-10")[0] == []

        zone("Pacific/Auckland")
        for day in ("0001-01-01", "9999-12-31"):
            assert _ids(client, on=day) == ([], None), day
        zone("America/Vancouver")
        for day in ("0001-01-01", "9999-12-31"):
            assert _ids(client, on=day) == ([], None), day


def test_late_evening_run_is_on_its_local_date(zone) -> None:
    """November 2025, not 2026: tzdata 2026c keeps Vancouver on -07 from November 2026, while an older
    system tzdata (which ``zoneinfo`` reads first on Linux) still has -08 there; in 2025 both read PST."""
    with TestClient(app) as client:
        late = _persist("2025-11-20T07:30:00+00:00", "d-late")  # 2025-11-19 23:30 PST
        print(f"  local day lists: {_ids(client, on='2025-11-19')[0]}")
        assert _ids(client, on="2025-11-19")[0] == [late]
        assert _ids(client, on="2025-11-20")[0] == []
        zone("UTC")
        assert _ids(client, on="2025-11-20")[0] == [late]
        assert _ids(client, on="2025-11-19")[0] == []


def test_on_with_include_nights_and_limit(zone) -> None:
    with TestClient(app) as client:
        pairs = ((5, 14), (5, 18), (5, 22), (6, 2))
        runs = [_persist(f"2026-06-0{d}T{h:02d}:00:00+00:00", f"d-{d}-{h}") for d, h in pairs]
        night = _persist("2026-06-05T09:00:00+00:00", "d-night", tag="overnight_hrv")  # 02:00 PDT
        _persist("2026-06-05T06:00:00+00:00", "d-prev")  # 2026-06-04 23:00 PDT
        _persist("2026-06-06T08:00:00+00:00", "d-next")  # 2026-06-06 01:00 PDT
        day = list(reversed(runs))
        assert _ids(client, on="2026-06-05")[0] == day
        assert _ids(client, on="2026-06-05", include_nights="true")[0] == [*day, night]
        ids, cursor = _ids(client, on="2026-06-05", limit=2)
        assert ids == day[:2] and cursor is not None, (ids, cursor)
        for limit in (1, 2, 3, 4, 5):
            walked = _walk(client, on="2026-06-05", limit=limit)
            assert walked == day, (limit, walked)
            walked = _walk(client, on="2026-06-05", limit=limit, include_nights="true")
            assert walked == [*day, night], (limit, walked)


def _cursor(start_time: str, session_id: str) -> str:
    return base64.urlsafe_b64encode(f"{start_time}|{session_id}".encode()).decode("ascii")


def test_on_with_the_since_cursor(zone) -> None:
    with TestClient(app) as client:
        start = datetime.fromisoformat("2026-06-05T08:00:00+00:00")  # 01:00 PDT
        times = [(start + timedelta(hours=3 * i)).isoformat() for i in range(6)]
        day = list(reversed([_persist(t, f"d-{i}") for i, t in enumerate(times)]))
        newer = _persist("2026-06-07T12:00:00+00:00", "d-newer")
        # A cursor on a row of that day: the day's rows after it.
        cursor = _cursor(times[3], day[2])
        assert _ids(client, on="2026-06-05", since=cursor)[0] == day[3:]
        # A cursor on a newer day's row: the whole day, still bounded by it.
        assert _ids(client, on="2026-06-05", since=_cursor("2026-06-07T12:00:00+00:00", newer))[0] == day
        # A cursor older than the day: nothing.
        assert _ids(client, on="2026-06-05", since=_cursor("2026-06-01T00:00:00+00:00", "x")) == ([], None)
        # The served cursor walks the day and stops at its edge.
        ids, cursor = _ids(client, on="2026-06-05", limit=4)
        assert ids == day[:4]
        assert _ids(client, on="2026-06-05", limit=4, since=cursor) == (day[4:], None)


@pytest.mark.parametrize(
    "bad",
    [
        "2026-13-01",
        "2026-02-30",
        "2026-00-10",
        "20260301",
        "2026-3-1",
        "2026-03-01T00:00",
        " 2026-03-01",
        "2026-03-01 ",
        "yesterday",
        "",
        "2026-W10-1",
        "٢026-03-01",
    ],
)
def test_malformed_on_is_422_at_query_on(zone, bad: str) -> None:
    with TestClient(app) as client:
        response = client.get("/sessions", params={"on": bad})
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert [error["loc"] for error in detail] == [["query", "on"]], detail
    assert detail[0]["input"] == bad, detail


def test_without_on_the_route_is_unchanged(zone) -> None:
    """Without ``on`` the zone reads nothing: every row is listed, newest first, as F019 serves it."""
    with TestClient(app) as client:
        ids = [_persist(f"2026-0{m}-1{m}T0{m}:00:00+00:00", f"d-{m}") for m in range(1, 6)]
        assert _ids(client) == (list(reversed(ids)), None)
        assert _walk(client, limit=2) == list(reversed(ids))
        zone("UTC")
        assert _ids(client) == (list(reversed(ids)), None)


def test_on_is_in_the_contract() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    op = contract["paths"]["/sessions"]["get"]
    on = [p for p in op["parameters"] if p.get("name") == "on"]
    assert len(on) == 1, op["parameters"]
    on = on[0]
    assert on["in"] == "query" and on["required"] is False, on
    assert on["schema"] == {"type": "string", "format": "date"}, on
    assert "athlete_timezone" in on["description"] and "\n" not in on["description"].strip(), on
    assert "`on`" in op["responses"]["422"]["description"], op["responses"]["422"]
    served = {p["name"]: p for p in app.openapi()["paths"]["/sessions"]["get"]["parameters"]}
    assert list(served) == ["since", "limit", "include_nights", "on"], list(served)
    assert served["on"]["in"] == "query" and not served["on"].get("required", False)
    branches = served["on"]["schema"].get("anyOf", [served["on"]["schema"]])
    assert {"type": "string"} in [{k: v for k, v in b.items() if k == "type"} for b in branches], served["on"]
