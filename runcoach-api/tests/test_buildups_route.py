"""``GET /metrics/buildups`` (F041 AC3 and AC5-AC10 over HTTP; reference sections 2 to 6 and 8).

**The store** is written through ``db``, never by upload: each running session is persisted by hand
with no records, and its saved load is then replaced with a chosen counted value, an uncounted
reason or a body carrying a threshold heart rate. Every history begins with one uncounted run, so
the chart's seed is 0.0 and CTL stays exactly 0.0 (``ctl + (0 - ctl) * k``) until the first day of
load: the trough of a build-up is the last zero day (ties: the later day), and the peak is the last
day of a block of daily load 150 (CTL rises on every such day and falls on every day after). So the
start and peak of each build-up are known by construction, not read back from the pure seam.

**The oracle** for CTL values (``ctl_start``, ``ctl_peak``, ``ctl_today``, ``steepest_week``) is the
served ``GET /metrics/load`` chart, read in the same test; for the cost of work, hand arithmetic on
the band minutes written here (11 identical minutes per week, so a week's median is the minute's
value); for resting heart rate, hand arithmetic on the rows written here.

**The cut start** (reference section 2 rule 5): the end-to-end store's episode moves the start from
the trough (2023-03-05) to its back-to-normal day (2023-03-20), and the store holds one decoy for
every later field between the two days: an uncounted run, a valued response week, seven resting-HR
days, a race and an episode. A field computed from the trough would count its decoy.

**The clock and the zone**: ``main._utcnow`` is frozen per test, and the zone is this file's own
config, America/Vancouver (the conftest pins UTC), so a race at 23:30 local is the next day in UTC.

Adversarial rows (each is a test below or a case inside one):

| input | what happens |
|---|---|
| no parameters | peaks from 2019-01-01 on, a build-up that began in 2018 served whole |
| only ``to`` before 2019 | a 200; ``from`` becomes ``to`` |
| ``from`` after ``to``; ``to`` after today; a malformed date | 422 naming the dates |
| a store with no running session (a counted cycling row) | an empty list, ``history_provisional`` false |
| a store whose load chart has no days (no session; an excluded session only) | an empty list, ``history_provisional`` false |
| 30 days of history (all provisional) | an empty list, ``history_provisional`` true |
| a running session with no saved load row | 500 naming the session |
| a weekly refusal (``ValueError``, ``TypeError``) | 500 with its message |
| a store fault in the snapshot | the request fails (500) |
| a build-up dropped as wholly in a rebuild | clamps nothing: the earlier build-up keeps its 28 days |
| a race at 23:30 local, the next day in UTC | dated by the local day |
| an ongoing build-up with a race and an episode at peak + 29 and peak + 35 | listed up to today; once ended, dropped at peak + 29 |
| no resting-HR rows, no episodes | every row ``no_rows``; ``episodes_recorded`` 0 |
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import importlib.util
import itertools
import sqlite3
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api import db, main
from runcoach_api.config import AppConfig
from runcoach_api.main import app
from runcoach_api.metrics import response_weeks, steady_response
from runcoach_api.models import Session

TESTS = Path(__file__).parent
REPO = TESTS.resolve().parents[1]
CONTRACT = REPO / "contracts" / "openapi.yaml"
SUPPORT = TESTS / "support"
PATH = "/metrics/buildups"
REF_PREFIX = "#/components/schemas/"
ZONE = "America/Vancouver"
LOAD = 150.0
BAND_MINUTES = 11
D = datetime.date


def _load(name: str):
    """``tests/`` is not a package (importlib mode), so a sibling module loads from its path."""
    spec = importlib.util.spec_from_file_location(name, SUPPORT / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


contract_walk = _load("contract_walk")
contract_validate = _load("contract_validate")


def _noon_utc(day: datetime.date) -> datetime.datetime:
    return datetime.datetime(day.year, day.month, day.day, 20, 0, tzinfo=datetime.UTC)


@pytest.fixture
def athlete(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch):
    """``athlete(today)``: this file's own config (America/Vancouver), the clock frozen at 20:00 UTC
    of ``today`` (noon or 13:00 local, the same local day) and an initialised store."""

    def _set(today: datetime.date) -> None:
        config = AppConfig(
            host="127.0.0.1",
            port=8000,
            data_dir=isolated_data_dir,
            resting_hrv_profile_names=[],
            threshold_workout_names=[],
            athlete_timezone=ZONE,
        )
        monkeypatch.setattr(db.config_module, "load_config", lambda *a, **k: config)
        db._load_config_cached.cache_clear()
        monkeypatch.setattr(main, "_utcnow", lambda: _noon_utc(today))
        conn = db.get_connection()
        try:
            db.init_schema(conn)
        finally:
            conn.close()

    return _set


# --- writing the store ---------------------------------------------------------------------------


class Store:
    """One connection that persists sessions and plants their saved loads, closed by ``close``."""

    #: Shared by every store of a test, so ids and devices never repeat.
    _numbers = itertools.count(1)

    def __init__(self) -> None:
        self.conn = db.get_connection()

    def close(self) -> None:
        self.conn.close()

    def session(
        self,
        start: datetime.datetime,
        *,
        value: float | None = None,
        reason: str | None = None,
        load_body: dict | None = None,
        **fields,
    ) -> str:
        """A running session at ``start`` whose saved load is ``value`` (counted), ``reason``
        (uncounted) or ``load_body`` whole."""
        n = next(self._numbers)
        session_id = f"s-buildup-{n:04d}"
        base = {
            "session_id": session_id,
            "sport": "running",
            "source_vendor": "garmin",
            "start_time": start.isoformat(),
            # One device per session, so two sessions may start at the same instant.
            "source_device": f"fr945-{n:04d}",
        }
        base.update(fields)
        db.persist(self.conn, Session(**base), [], [], {})
        body = load_body or {"session_load": {"value": value, "unavailable": reason}}
        with self.conn:
            self.conn.execute(f"DELETE FROM {db.SESSION_LOADS_TABLE} WHERE session_id = ?", (session_id,))
            db._write_session_load(self.conn, session_id, {"session_id": session_id, **body})
        return session_id

    def block(self, first: datetime.date, last: datetime.date, load: float = LOAD) -> dict[datetime.date, str]:
        """One counted run of ``load`` on every day ``first`` .. ``last``."""
        out = {}
        day = first
        while day <= last:
            out[day] = self.session(_noon_utc(day), value=load)
            day += datetime.timedelta(days=1)
        return out

    def uncounted(self, day: datetime.date) -> str:
        return self.session(_noon_utc(day) + datetime.timedelta(hours=1), reason="no_hr")

    def race(
        self,
        start: datetime.datetime,
        name: str,
        *,
        avg_hr: float,
        hr_source: str = "chest_strap",
        threshold: float | None = 170,
    ) -> str:
        """A race-tagged run with a stored summary and a saved load of 0.0 whose body holds
        ``inputs.threshold_hr_bpm.value``."""
        body = {"session_load": {"value": 0.0, "unavailable": None}, "inputs": {"threshold_hr_bpm": {"value": threshold}}}
        return self.session(
            start,
            load_body=body,
            activity_tag="race",
            name=name,
            hr_source=hr_source,
            summary={"distance_m": 10000.0, "duration_s": 2400.0, "avg_heart_rate": avg_hr},
        )

    def response(self, session_id: str, hr: float, ef: float) -> None:
        """A ``computed`` saved response row with 11 band minutes at ``hr`` and ``ef``."""
        band = [
            {"minute": 10.0 + i, "gap_pace_s_km": 300.0, "hr": hr, "ef": ef} for i in range(BAND_MINUTES)
        ]
        body = {
            "rules_version": steady_response.RULES_VERSION,
            "status": "computed",
            "steady_minutes": BAND_MINUTES,
            "band_minutes": BAND_MINUTES,
            "band": band,
            "steady": band,
            "decoupling_pct": None,
            "decoupling_unavailable": "too_few_band_minutes",
        }
        with self.conn:
            db._write_session_response(self.conn, session_id, body)

    def resting(self, day: datetime.date, bpm: int, *, serial: int = 1, state: str = "settled") -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO daily_resting_hr (day, watch_serial, watch, state, garmin_day_bpm,"
                " garmin_7day_avg_bpm, reading_time, utc_offset_s, file_time_created)"
                " VALUES (?, ?, 'fr945', ?, ?, NULL, ?, 0, NULL)",
                (day.isoformat(), serial, state, bpm, f"{day.isoformat()}T12:00:00+00:00"),
            )

    def episode(
        self,
        first_day: datetime.date,
        cause: str,
        body_site: str | None = None,
        rebuild_start: datetime.date | None = None,
        back_to_normal: datetime.date | None = None,
    ) -> int:
        values = {
            "first_day": first_day.isoformat(),
            "cause": cause,
            "body_site": body_site,
            "rebuild_start": None if rebuild_start is None else rebuild_start.isoformat(),
            "back_to_normal": None if back_to_normal is None else back_to_normal.isoformat(),
        }
        return db.create_episode(self.conn, values, now="2020-01-01T00:00:00+00:00")["episode_id"]


def _store():
    return Store()


def _get(**params) -> dict:
    response = TestClient(app).get(PATH, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _status(**params):
    response = TestClient(app, raise_server_exceptions=False).get(PATH, params=params)
    print(f"  {params} -> {response.status_code} {response.text[:300]}")
    return response


def _ctl() -> dict[str, float]:
    """Every served CTL by local date, from ``GET /metrics/load`` over the whole history."""
    response = TestClient(app).get("/metrics/load")
    assert response.status_code == 200, response.text
    return {day["date"]: day["ctl"] for day in response.json()["days"]}


def _spans(reply: dict) -> list[tuple[str, str]]:
    return [(b["start"], b["peak"]) for b in reply["buildups"]]


def _fingerprint(data_dir: Path) -> tuple[str, list]:
    digest = hashlib.sha256((data_dir / db.DB_FILENAME).read_bytes()).hexdigest()
    return digest, sorted((entry.name, entry.stat().st_size) for entry in data_dir.iterdir())


# --- the stores ----------------------------------------------------------------------------------


def _two_build_ups() -> None:
    """History from 2018-01-01. One build-up 2018-05-31 .. 2018-06-30 and one 2018-11-30 ..
    2019-01-20 (beginning in 2018, peaking in 2019). No resting-HR row and no episode."""
    s = _store()
    try:
        s.uncounted(D(2018, 1, 1))
        s.block(D(2018, 6, 1), D(2018, 6, 30))
        s.block(D(2018, 12, 1), D(2019, 1, 20))
    finally:
        s.close()


TWO_TODAY = D(2019, 6, 1)
FIRST_SPAN = ("2018-05-31", "2018-06-30")
SECOND_SPAN = ("2018-11-30", "2019-01-20")

#: The end-to-end store: trough 2023-03-05, cut start 2023-03-20, peak 2023-05-14.
E_TODAY = D(2023, 8, 1)
E_TROUGH, E_CUT, E_PEAK = D(2023, 3, 5), D(2023, 3, 20), D(2023, 5, 14)


def _end_to_end(*, races: bool = True) -> dict:
    """One build-up with every row field fed, and a decoy for each between the trough and the cut."""
    s = _store()
    ids: dict = {}
    try:
        s.uncounted(D(2023, 1, 2))
        carriers = s.block(D(2023, 3, 6), E_PEAK)
        # The rebuild: back to normal strictly between the trough and the peak cuts the start.
        ids["cut"] = s.episode(D(2023, 1, 25), "load_injury", "calf_achilles", D(2023, 2, 1), E_CUT)
        # Runs the chart could not count, beside a counted run on the same day (the curve is unchanged):
        # one before the cut start (a decoy), two after it.
        for day in (D(2023, 3, 10), D(2023, 4, 3), D(2023, 4, 4)):
            s.uncounted(day)
        # Cost of work: a decoy week before the cut, then four valued weeks.
        s.response(carriers[D(2023, 3, 14)], 200.0, 2.0)
        for day, hr, ef in (
            (D(2023, 3, 21), 140.0, 1.30),
            (D(2023, 3, 28), 144.0, 1.34),
            (D(2023, 4, 25), 150.0, 1.40),
            (D(2023, 5, 9), 152.0, 1.44),
        ):
            s.response(carriers[day], hr, ef)
        # Resting HR: seven decoy days before the cut; nine settled days in the first 14 (one with two
        # watches at 48 and 52) and a not-final row; six days in the last 14.
        for n in range(7):
            s.resting(D(2023, 3, 10) + datetime.timedelta(days=n), 99)
        for n, bpm in enumerate((40, 41, 42, 43, 44)):
            s.resting(D(2023, 3, 20) + datetime.timedelta(days=n), bpm)
        s.resting(D(2023, 3, 25), 48, serial=1)
        s.resting(D(2023, 3, 25), 52, serial=2)
        for n, bpm in enumerate((60, 61, 62)):
            s.resting(D(2023, 3, 26) + datetime.timedelta(days=n), bpm)
        s.resting(D(2023, 3, 29), 30, state="not_final")
        for n in range(6):
            s.resting(D(2023, 5, 1) + datetime.timedelta(days=n), 47)
        if races:
            s.race(_noon_utc(D(2023, 3, 12)), "Decoy 10k", avg_hr=160)
            s.race(_noon_utc(D(2023, 4, 10)), "Spring 10k", avg_hr=153)
            s.race(_noon_utc(D(2023, 4, 17)), "April 10k", avg_hr=152)
            s.race(_noon_utc(D(2023, 6, 11)), "Wrist 10k", avg_hr=160, hr_source="wrist")
            s.race(_noon_utc(D(2023, 6, 12)), "Late June 10k", avg_hr=160)
        # Episodes: a decoy before the cut, one the day before the peak, one on it, two sites on one
        # day after it, one at peak + 28 and one at peak + 29.
        s.episode(D(2023, 3, 12), "illness")
        ids["during"] = s.episode(D(2023, 5, 13), "illness")
        ids["on_peak"] = s.episode(E_PEAK, "accident", "ankle")
        ids["knee"] = s.episode(D(2023, 5, 17), "load_injury", "knee")
        ids["hip"] = s.episode(D(2023, 5, 17), "load_injury", "hip_pelvis")
        ids["p28"] = s.episode(D(2023, 6, 11), "existing_condition", "back_nerve")
        s.episode(D(2023, 6, 12), "illness", "other")
    finally:
        s.close()
    return ids


# --- AC10: the window, the empty stores and the errors ------------------------------------------


def test_ac10_the_default_window_serves_peaks_from_2019(athlete) -> None:
    athlete(TWO_TODAY)
    _two_build_ups()
    every = _get(**{"from": "2018-01-01"})
    print(f"  whole history: {_spans(every)}")
    assert _spans(every) == [FIRST_SPAN, SECOND_SPAN]
    reply = _get()
    print(f"  default: {_spans(reply)}")
    # The second began in 2018 and peaked in 2019: served whole, its start the 2018 trough.
    assert _spans(reply) == [SECOND_SPAN]
    assert reply["buildups"][0] == every["buildups"][1]
    assert reply["history_provisional"] is False


def test_ac10_to_alone_before_2019_is_a_200(athlete) -> None:
    athlete(TWO_TODAY)
    _two_build_ups()
    reply = _get(to="2018-06-01")
    print(f"  to=2018-06-01: {_spans(reply)}")
    # from becomes 2018-06-01: the first build-up's peak is on or after it and its start before it.
    assert _spans(reply) == [FIRST_SPAN]
    # A window touching neither build-up.
    assert _get(**{"from": "2018-07-01", "to": "2018-11-29"})["buildups"] == []
    # The window's edges are inclusive on both ends.
    assert _spans(_get(**{"from": "2018-06-30", "to": "2018-11-30"})) == [FIRST_SPAN, SECOND_SPAN]
    assert _spans(_get(**{"from": "2018-07-01", "to": "2018-11-30"})) == [SECOND_SPAN]


def test_ac10_from_after_to_is_a_422_naming_the_dates(athlete) -> None:
    athlete(TWO_TODAY)
    response = _status(**{"from": "2019-02-01", "to": "2019-01-01"})
    assert response.status_code == 422
    text = response.text
    assert "2019-02-01" in text and "2019-01-01" in text
    assert response.json()["detail"][0]["loc"] == ["query", "from"]
    for params in ({"from": "2019-13-01"}, {"to": "20190101"}, {"to": "2019-02-30"}):
        response = _status(**params)
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["query", next(iter(params))]


def test_ac10_to_after_today_is_a_422(athlete) -> None:
    athlete(TWO_TODAY)
    response = _status(to="2019-06-02")
    assert response.status_code == 422
    assert "2019-06-02" in response.text and "2019-06-01" in response.text
    assert response.json()["detail"][0]["loc"] == ["query", "to"]
    # Today itself is allowed.
    assert _status(to="2019-06-01").status_code == 200


def test_ac10_an_empty_store_serves_an_empty_list(athlete) -> None:
    athlete(TWO_TODAY)
    s = _store()
    try:
        s.session(_noon_utc(D(2019, 1, 5)), value=40.0, sport="cycling")
        s.resting(D(2019, 1, 5), 45)
        s.episode(D(2019, 2, 1), "illness")
    finally:
        s.close()
    reply = _get()
    print(f"  {reply}")
    assert reply == {"buildups": [], "history_provisional": False, "episodes_recorded": 1, "resting_hr_rows": 1}


@pytest.mark.parametrize("excluded", [False, True], ids=["no_session", "excluded_session_only"])
def test_ac10_a_store_with_no_chart_days_is_not_provisional(athlete, excluded: bool) -> None:
    """A load chart with no days at all is not provisional history: the route serves false, though
    the pure seam alone calls an empty series provisional. An excluded session (no load, reason
    ``sport_not_running``) starts no history, so it leaves the chart as empty as no session."""
    athlete(TWO_TODAY)
    if excluded:
        s = _store()
        try:
            s.session(_noon_utc(D(2019, 1, 5)), reason="sport_not_running", sport="cycling")
        finally:
            s.close()
    chart = TestClient(app).get("/metrics/load")
    assert chart.status_code == 200, chart.text
    print(f"  chart days: {chart.json()['days']}")
    assert chart.json()["days"] == []
    reply = _get()
    print(f"  {reply}")
    assert reply == {"buildups": [], "history_provisional": False, "episodes_recorded": 0, "resting_hr_rows": 0}


def test_ac10_thirty_days_of_history_is_provisional(athlete) -> None:
    athlete(D(2024, 1, 30))
    s = _store()
    try:
        s.block(D(2024, 1, 1), D(2024, 1, 30), load=50.0)
    finally:
        s.close()
    reply = _get()
    print(f"  {reply}")
    assert reply == {"buildups": [], "history_provisional": True, "episodes_recorded": 0, "resting_hr_rows": 0}


def test_ac10_a_session_with_no_load_row_is_a_500_naming_it(athlete) -> None:
    athlete(TWO_TODAY)
    _two_build_ups()
    s = _store()
    try:
        orphan = s.session(_noon_utc(D(2019, 2, 1)), value=10.0)
        with s.conn:
            s.conn.execute(f"DELETE FROM {db.SESSION_LOADS_TABLE} WHERE session_id = ?", (orphan,))
    finally:
        s.close()
    response = _status()
    assert response.status_code == 500
    assert orphan in response.json()["detail"]


def test_a_weekly_refusal_is_a_500(athlete, monkeypatch) -> None:
    athlete(TWO_TODAY)
    _two_build_ups()
    for error in (ValueError("weekly refused the range"), TypeError("weekly refused a row")):

        def refuse(*_args, error=error, **_kwargs):
            raise error

        monkeypatch.setattr(response_weeks, "weekly", refuse)
        response = _status()
        assert response.status_code == 500
        assert response.json()["detail"] == str(error)


@pytest.mark.parametrize("reader", ["list_resting_hr", "list_session_response_inputs", "list_episodes"])
@pytest.mark.parametrize("message", ["database is locked", "disk I/O error"])
def test_a_store_fault_fails_the_request(athlete, monkeypatch, message: str, reader: str) -> None:
    athlete(TWO_TODAY)
    _two_build_ups()

    def failing(*_args, **_kwargs):
        raise sqlite3.OperationalError(message)

    monkeypatch.setattr(db, reader, failing)
    assert _status().status_code == 500


# --- AC3: ongoing ---------------------------------------------------------------------------------


def test_ac3_an_ongoing_build_up_through_the_route(athlete) -> None:
    peak = D(2024, 4, 14)
    athlete(peak)
    s = _store()
    try:
        s.uncounted(D(2024, 1, 1))
        s.block(D(2024, 3, 4), peak)
        ended = s.episode(D(2024, 4, 19), "load_injury", "calf_achilles")
    finally:
        s.close()

    # No fall confirmed by today.
    reply = _get()
    ctl = _ctl()
    (b,) = reply["buildups"]
    print(f"  today=peak: {b['start']}..{b['peak']} ongoing={b['ongoing']} through={b['through']}")
    assert (b["start"], b["peak"], b["ongoing"], b["through"]) == ("2024-03-03", "2024-04-14", True, "2024-04-14")
    assert b["ctl_peak"] == ctl["2024-04-14"] and b["ctl_today"] == ctl["2024-04-14"]

    # A fall confirmed with the peak 10 days before today, not regained: still ongoing at the CTL peak.
    athlete(peak + datetime.timedelta(days=10))
    reply = _get()
    ctl = _ctl()
    (b,) = reply["buildups"]
    print(f"  today=peak+10: {b['start']}..{b['peak']} through={b['through']} ctl_today={b['ctl_today']}")
    assert ctl["2024-04-24"] <= ctl["2024-04-14"] - 5.0
    assert (b["peak"], b["ongoing"], b["through"]) == ("2024-04-14", True, "2024-04-24")
    assert b["ctl_peak"] == ctl["2024-04-14"] and b["ctl_today"] == ctl["2024-04-24"]
    assert [e["episode_id"] for e in b["ended_by"]] == [ended]


def test_an_ongoing_build_up_lists_races_and_endings_up_to_today(athlete) -> None:
    """The athlete's ruling of 2026-11-26, "Up to today": while a build-up is ongoing its races and
    ``ended_by`` episodes run from their usual start to today (its ``through``); once it has ended,
    the earlier of peak + 28 and the day before the next build-up's start applies. A plateau held
    2 below the peak's CTL keeps the build-up ongoing at peak + 40, with a race and an episode at
    peak + 29 and at peak + 35; the same store read once the fall is confirmed drops all four, and
    keeps the race at peak + 28."""
    peak = D(2024, 4, 14)
    athlete(peak)
    s = _store()
    try:
        s.uncounted(D(2024, 1, 1))
        s.block(D(2024, 3, 4), peak)
    finally:
        s.close()
    ctl_peak = _ctl()[peak.isoformat()]
    hold = float(int(ctl_peak) - 2)
    days = datetime.timedelta
    s = _store()
    try:
        s.block(peak + days(1), peak + days(40), load=hold)
        s.race(_noon_utc(peak + days(28)), "Peak plus 28", avg_hr=160)
        s.race(_noon_utc(peak + days(29)), "Peak plus 29", avg_hr=160)
        s.race(_noon_utc(peak + days(35)), "Peak plus 35", avg_hr=160)
        e29 = s.episode(peak + days(29), "load_injury", "calf_achilles")
        e35 = s.episode(peak + days(35), "load_injury", "knee")
    finally:
        s.close()

    athlete(peak + days(40))
    ctl = _ctl()
    (b,) = _get()["buildups"]
    print(f"  today=peak+40: peak={b['peak']} ongoing={b['ongoing']} through={b['through']}")
    print(f"    races={[r['date'] for r in b['races']]} ended_by={[e['first_day'] for e in b['ended_by']]}")
    assert min(ctl[d] for d in ctl if d > peak.isoformat()) > ctl_peak - 5.0
    assert (b["peak"], b["ongoing"], b["through"]) == (peak.isoformat(), True, (peak + days(40)).isoformat())
    assert [r["name"] for r in b["races"]] == ["Peak plus 28", "Peak plus 29", "Peak plus 35"]
    assert [e["episode_id"] for e in b["ended_by"]] == [e29, e35]

    # No run after peak + 40: the fall is confirmed and the build-up has ended.
    athlete(peak + days(100))
    (b,) = _get()["buildups"]
    print(f"  today=peak+100: peak={b['peak']} ongoing={b['ongoing']} through={b['through']}")
    print(f"    races={[r['date'] for r in b['races']]} ended_by={[e['first_day'] for e in b['ended_by']]}")
    assert (b["peak"], b["ongoing"], b["through"]) == (peak.isoformat(), False, None)
    assert [r["name"] for r in b["races"]] == ["Peak plus 28"]
    assert b["ended_by"] == []


# --- AC5-AC9: one build-up end to end -------------------------------------------------------------


def test_ac5_to_ac9_one_build_up_end_to_end(athlete) -> None:
    athlete(E_TODAY)
    ids = _end_to_end()
    reply = _get(**{"from": "2023-01-01"})
    ctl = _ctl()
    (b,) = reply["buildups"]
    print(f"  {b}")
    assert reply["episodes_recorded"] == 8 and reply["resting_hr_rows"] == 7 + 5 + 2 + 3 + 1 + 6
    assert reply["history_provisional"] is False

    # Section 2 and 3: the cut start, read by every later field.
    assert (b["start"], b["peak"], b["cut_by"]) == (E_CUT.isoformat(), E_PEAK.isoformat(), ids["cut"])
    assert (b["ongoing"], b["through"], b["ctl_today"], b["rebuild_end_not_recorded"]) == (False, None, None, False)
    assert b["ctl_start"] == ctl["2023-03-20"] and b["ctl_peak"] == ctl["2023-05-14"]
    assert b["weeks"] == pytest.approx(55 / 7)
    # CTL is concave on a constant block: the steepest week is the first one from the cut start.
    assert b["steepest_week"] == pytest.approx(ctl["2023-03-27"] - ctl["2023-03-20"], abs=0)
    assert b["runs_without_load"] == 2

    # Section 4: four valued weeks, two at each end; the decoy week before the cut is not counted.
    cost = b["cost_of_work"]
    assert cost["weeks_with_value"] == 4 and cost["unavailable"] is None
    assert cost["first"]["hr_bpm"] == pytest.approx(142.0) and cost["first"]["ef"] == pytest.approx(1.32)
    assert cost["last"]["hr_bpm"] == pytest.approx(151.0) and cost["last"]["ef"] == pytest.approx(1.42)
    assert (cost["first"]["weeks"], cost["first"]["first_monday"], cost["first"]["last_monday"]) == (
        2,
        "2023-03-20",
        "2023-03-27",
    )
    assert (cost["last"]["weeks"], cost["last"]["first_monday"], cost["last"]["last_monday"]) == (
        2,
        "2023-04-24",
        "2023-05-08",
    )

    # Section 5: nine days (the two-watch day once at 50, the not-final row out), median 44; six late.
    assert b["resting_hr"] == {
        "first": {"bpm": 44, "days": 9, "unavailable": None},
        "last": {"bpm": None, "days": 6, "unavailable": "too_few_days"},
    }

    # Section 6: races from the cut start to peak + 28, with their effort from the stored summary.
    assert [(r["date"], r["name"], r["effort"]) for r in b["races"]] == [
        ("2023-04-10", "Spring 10k", "real"),
        ("2023-04-17", "April 10k", "below"),
        ("2023-06-11", "Wrist 10k", "unknown"),
    ]
    assert b["races"][0] == {
        "date": "2023-04-10",
        "name": "Spring 10k",
        "distance_m": 10000.0,
        "duration_s": 2400.0,
        "avg_heart_rate": 153,
        "effort": "real",
    }
    assert [e["episode_id"] for e in b["during"]] == [ids["during"]]
    assert [(e["episode_id"], e["first_day"], e["cause"], e["body_site"]) for e in b["ended_by"]] == [
        (ids["on_peak"], "2023-05-14", "accident", "ankle"),
        (ids["knee"], "2023-05-17", "load_injury", "knee"),
        (ids["hip"], "2023-05-17", "load_injury", "hip_pelvis"),
        (ids["p28"], "2023-06-11", "existing_condition", "back_nerve"),
    ]


def test_a_dropped_build_up_clamps_nothing(athlete) -> None:
    """A second build-up starts eight days after the first's peak and lies wholly in a rebuild, so
    it is not served; the first's race and episode windows still run to its peak + 28."""
    p1 = D(2022, 6, 30)
    athlete(D(2022, 12, 1))
    s = _store()
    try:
        s.uncounted(D(2022, 1, 3))
        s.block(D(2022, 6, 1), p1)
        b2_start = p1 + datetime.timedelta(days=8)
        # Load 130: CTL rises more than 10.0 above the trough without regaining the first peak.
        s.block(b2_start + datetime.timedelta(days=1), p1 + datetime.timedelta(days=16), load=130.0)
        rebuild = s.episode(
            p1 + datetime.timedelta(days=2),
            "load_injury",
            "plantar_foot",
            p1 + datetime.timedelta(days=3),
            p1 + datetime.timedelta(days=40),
        )
        s.race(_noon_utc(p1 + datetime.timedelta(days=12)), "After the next start", avg_hr=160)
    finally:
        s.close()

    # With the rebuild the second is dropped: the race after its start belongs to the first.
    with_rebuild = _get(**{"from": "2022-01-01"})
    print(f"  with the rebuild: {_spans(with_rebuild)}")
    (b1,) = with_rebuild["buildups"]
    assert (b1["start"], b1["peak"]) == ("2022-05-31", "2022-06-30")
    assert [r["name"] for r in b1["races"]] == ["After the next start"]
    assert [e["episode_id"] for e in b1["ended_by"]] == [rebuild]

    conn = db.get_connection()
    try:
        conn.execute("UPDATE episodes SET rebuild_start = NULL, back_to_normal = NULL")
        conn.commit()
    finally:
        conn.close()
    # Without the rebuild the second is served, and it clamps the first at the day before its start.
    served = _get(**{"from": "2022-01-01"})
    print(f"  without it: {_spans(served)}")
    assert _spans(served) == [("2022-05-31", "2022-06-30"), (b2_start.isoformat(), "2022-07-16")]
    assert served["buildups"][0]["races"] == []
    assert [r["name"] for r in served["buildups"][1]["races"]] == ["After the next start"]
    assert [e["episode_id"] for e in served["buildups"][0]["ended_by"]] == [rebuild]


def test_a_race_late_evening_is_dated_by_the_local_day(athlete) -> None:
    athlete(E_TODAY)
    _end_to_end(races=False)
    # 23:30 on peak + 28 in Vancouver (PDT, UTC-7) is 06:30 UTC on peak + 29.
    local = datetime.datetime(2023, 6, 11, 23, 30, tzinfo=ZoneInfo(ZONE))
    s = _store()
    try:
        s.race(local.astimezone(datetime.UTC), "Midsummer night 10k", avg_hr=160)
        s.race(datetime.datetime(2023, 3, 20, 6, 30, tzinfo=datetime.UTC), "Before the cut start", avg_hr=160)
    finally:
        s.close()
    assert local.astimezone(datetime.UTC).date() == D(2023, 6, 12)
    (b,) = _get(**{"from": "2023-01-01"})["buildups"]
    print(f"  {b['races']}")
    # The second is 23:30 on 2023-03-19 local, the day before the cut start.
    assert [(r["date"], r["name"]) for r in b["races"]] == [("2023-06-11", "Midsummer night 10k")]


def test_a_null_or_non_numeric_resting_bpm_is_no_value_for_its_day(athlete) -> None:
    """``daily_resting_hr.garmin_day_bpm`` is a nullable INTEGER column, so a settled row may hold
    NULL, and a write from outside the app may hold text or a non-finite real. Each is no value for
    its day: the reply is a 200, and a day whose other watch holds a number keeps that number."""
    peak = D(2024, 4, 14)
    athlete(D(2024, 6, 1))
    s = _store()
    try:
        s.uncounted(D(2024, 1, 1))
        s.block(D(2024, 3, 4), peak)
        odd = {0: None, 1: "abc", 2: float("inf")}
        for n in range(14):
            day = peak - datetime.timedelta(days=n)
            s.resting(day, odd.get(n, 50))
        s.resting(peak - datetime.timedelta(days=4), None, serial=2)
        s.resting(peak, 52, serial=2)
    finally:
        s.close()
    response = TestClient(app, raise_server_exceptions=False).get(PATH, params={"from": "2024-01-01"})
    print(f"  {response.status_code} {response.text[:400]}")
    assert response.status_code == 200
    (b,) = response.json()["buildups"]
    # The peak is 52 (its NULL row gives no value), peak - 4 is 50 (likewise), the text and the
    # infinity days drop: 12 days, median 50.
    assert b["resting_hr"]["last"] == {"bpm": 50, "days": 12, "unavailable": None}


def test_ac7_ac9_build_ups_with_no_resting_hr_and_no_episodes(athlete) -> None:
    athlete(TWO_TODAY)
    _two_build_ups()
    reply = _get(**{"from": "2018-01-01"})
    assert reply["episodes_recorded"] == 0 and reply["resting_hr_rows"] == 0
    assert len(reply["buildups"]) == 2
    no_rows = {"bpm": None, "days": 0, "unavailable": "no_rows"}
    for b in reply["buildups"]:
        print(f"  {b['start']}: {b['resting_hr']} {b['during']} {b['ended_by']} {b['cost_of_work']}")
        assert b["resting_hr"] == {"first": no_rows, "last": no_rows}
        assert b["during"] == [] and b["ended_by"] == [] and b["races"] == []
        assert b["cut_by"] is None
        # Each run's row is the not_1hz one persist saves: every counted week is no_strap_1hz or no_running.
        assert b["cost_of_work"] == {
            "first": None,
            "last": None,
            "weeks_with_value": 0,
            "unavailable": "no_strap_weeks",
        }


# --- the contract and the writes -------------------------------------------------------------------


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


COMPONENTS = [
    "BuildUp",
    "BuildUpCostOfWork",
    "BuildUpCostValue",
    "BuildUpEpisode",
    "BuildUpRace",
    "BuildUpRestingHr",
    "BuildUpRestingHrValue",
    "BuildUps",
]


def test_the_route_is_implemented_in_the_contract() -> None:
    contract = _contract()
    built = app.openapi()
    op = contract["paths"][PATH]["get"]
    served = built["paths"][PATH]["get"]
    assert op["x-readiness"] == "implemented"
    assert op["operationId"] == served["operationId"] == "getBuildups"
    assert op["tags"] == served["tags"] == ["State & Metrics"]
    assert set(op["responses"]) == set(served["responses"]) == {"200", "422"}
    assert [(p["name"], p["in"], p["required"]) for p in op["parameters"]] == [
        ("from", "query", False),
        ("to", "query", False),
    ]
    seen, compared = contract_walk.walk(contract, built, ["BuildUps"])
    print(f"  {len(compared)} properties over {sorted(seen)}")
    assert sorted(seen) == COMPONENTS
    for document in (contract, built):
        schemas = document["components"]["schemas"]
        for name in COMPONENTS:
            assert sorted(schemas[name]["required"]) == sorted(schemas[name]["properties"]), name
    paths = list(contract["paths"])
    assert paths.index(PATH) == paths.index("/metrics/response") + 1
    components = list(contract["components"]["schemas"])
    start = components.index("DurabilityRun")
    print(f"  [slice compared] {components[start : start + 9]}")
    assert components[start + 1 : start + 9] == [
        "BuildUps",
        "BuildUp",
        "BuildUpCostOfWork",
        "BuildUpCostValue",
        "BuildUpRestingHr",
        "BuildUpRestingHrValue",
        "BuildUpRace",
        "BuildUpEpisode",
    ]
    tag = next(t for t in contract["tags"] if t["name"] == "State & Metrics")["description"]
    assert "getBuildups (GET /metrics/buildups" in tag
    assert contract["info"]["version"] == "0.7.0-draft"


def test_the_reply_validates_against_the_contract(athlete) -> None:
    contract = _contract()
    schema = {"$ref": f"{REF_PREFIX}BuildUps"}
    athlete(E_TODAY)
    _end_to_end()
    reply = _get(**{"from": "2023-01-01"})
    assert contract_validate.validate(contract, schema, reply) == []

    def broken(change) -> list[str]:
        changed = copy.deepcopy(reply)
        change(changed)
        return contract_validate.validate(contract, schema, changed)

    for key in list(reply):
        assert broken(lambda c, key=key: c.pop(key)), key
    for key in list(reply["buildups"][0]):
        assert broken(lambda c, key=key: c["buildups"][0].pop(key)), key
    b = reply["buildups"][0]
    for key in b["cost_of_work"]:
        assert broken(lambda c, key=key: c["buildups"][0]["cost_of_work"].pop(key)), key
    for key in b["cost_of_work"]["first"]:
        assert broken(lambda c, key=key: c["buildups"][0]["cost_of_work"]["first"].pop(key)), key
    for key in b["resting_hr"]["first"]:
        assert broken(lambda c, key=key: c["buildups"][0]["resting_hr"]["first"].pop(key)), key
    for key in b["races"][0]:
        assert broken(lambda c, key=key: c["buildups"][0]["races"][0].pop(key)), key
    for key in b["ended_by"][0]:
        assert broken(lambda c, key=key: c["buildups"][0]["ended_by"][0].pop(key)), key
    assert broken(lambda c: c["buildups"][0]["races"][0].update(effort="hard"))
    assert broken(lambda c: c["buildups"][0]["cost_of_work"].update(unavailable="no_weeks"))
    assert broken(lambda c: c["buildups"][0]["resting_hr"]["last"].update(unavailable="no_days"))
    assert broken(lambda c: c["buildups"][0]["ended_by"][0].update(cause="injury"))
    assert broken(lambda c: c["buildups"][0].update(ongoing=None))
    # The nullable fields may be null.
    assert not broken(lambda c: c["buildups"][0].update(steepest_week=None, through="2023-08-01", ctl_today=1.0))
    assert not broken(lambda c: c["buildups"][0]["races"][0].update(avg_heart_rate=None, distance_m=None))


def test_nothing_is_written(athlete, isolated_data_dir: Path) -> None:
    athlete(E_TODAY)
    _end_to_end()
    before = _fingerprint(isolated_data_dir)
    _get()
    _get(**{"from": "2023-01-01"})
    assert _status(**{"from": "2023-06-01", "to": "2023-05-01"}).status_code == 422
    after = _fingerprint(isolated_data_dir)
    print(f"  before {before}\n  after  {after}")
    assert after == before

# --- the local day, the ongoing build-up's rows, and the race wiring --------------------------------
#
# The runs above all start at 20:00 UTC, 12:00 or 13:00 local, so none of them tells the local day
# from the UTC day; the first three cases put a run where the two differ. Each case below goes red
# when the route passes UTC (the chart, the weekly view, today), stops the weekly view before
# today's week, reads an ongoing build-up's rows past its peak, compares ``from`` with ``through``,
# lets ``to`` move a window end, or judges every race by one threshold.


def _at(day: datetime.date, hour: int) -> datetime.datetime:
    return datetime.datetime(day.year, day.month, day.day, hour, 0, tzinfo=datetime.UTC)


def test_the_load_chart_is_dated_by_the_athletes_local_day(athlete) -> None:
    """Runs at 06:00 UTC are 22:00/23:00 the evening before in Vancouver, so the trough and peak
    are the local days, one day before the UTC days."""
    athlete(D(2024, 6, 1))
    s = _store()
    try:
        s.uncounted(D(2024, 1, 1))
        day = D(2024, 3, 5)
        while day <= D(2024, 4, 15):
            s.session(_at(day, 6), value=LOAD)
            day += datetime.timedelta(days=1)
    finally:
        s.close()
    (b,) = _get(**{"from": "2024-01-01"})["buildups"]
    print(f"  served {b['start']}..{b['peak']} ongoing={b['ongoing']}")
    assert (b["start"], b["peak"]) == ("2024-03-03", "2024-04-14")


def test_the_cost_of_work_weeks_are_local_weeks(athlete) -> None:
    """A valued run at 06:00 UTC on Monday 2024-04-15 is Sunday 2024-04-14 in Vancouver, the peak's
    own week (Monday 2024-04-08), so it is counted; by UTC it would fall in the week after the peak."""
    athlete(D(2024, 6, 1))
    s = _store()
    try:
        s.uncounted(D(2024, 1, 1))
        carriers = s.block(D(2024, 3, 4), D(2024, 4, 14))
        s.response(carriers[D(2024, 3, 12)], 140.0, 1.30)
        s.response(carriers[D(2024, 3, 26)], 144.0, 1.34)
        late = s.session(_at(D(2024, 4, 15), 6), value=0.0)
        s.response(late, 150.0, 1.40)
    finally:
        s.close()
    (b,) = _get(**{"from": "2024-01-01"})["buildups"]
    cost = b["cost_of_work"]
    print(f"  {b['start']}..{b['peak']}: {cost}")
    assert (b["start"], b["peak"]) == ("2024-03-03", "2024-04-14")
    assert cost["weeks_with_value"] == 3
    assert (cost["last"]["hr_bpm"], cost["last"]["first_monday"]) == (150.0, "2024-04-08")


def test_today_is_the_athletes_local_today(athlete, monkeypatch) -> None:
    """At 03:00 UTC on 2019-06-02 it is still 2019-06-01 in Vancouver, so ``to`` = 2019-06-02 is
    after today and refused."""
    athlete(D(2019, 6, 1))
    monkeypatch.setattr(main, "_utcnow", lambda: datetime.datetime(2019, 6, 2, 3, 0, tzinfo=datetime.UTC))
    response = _status(to="2019-06-02")
    assert response.status_code == 422
    assert "2019-06-01" in response.text


def test_an_ongoing_build_up_counts_the_current_week(athlete) -> None:
    """Today is Wednesday 2024-04-17 and the build-up peaks today; a valued run on Tuesday
    2024-04-16 is in the peak's week, which is today's week, and is counted."""
    today = D(2024, 4, 17)
    athlete(today)
    s = _store()
    try:
        s.uncounted(D(2024, 1, 1))
        carriers = s.block(D(2024, 3, 4), today)
        s.response(carriers[D(2024, 3, 12)], 140.0, 1.30)
        s.response(carriers[D(2024, 3, 26)], 144.0, 1.34)
        s.response(carriers[D(2024, 4, 16)], 150.0, 1.40)
    finally:
        s.close()
    (b,) = _get()["buildups"]
    cost = b["cost_of_work"]
    print(f"  {b['start']}..{b['peak']} ongoing={b['ongoing']}: {cost}")
    assert (b["peak"], b["ongoing"]) == ("2024-04-17", True)
    assert cost["weeks_with_value"] == 3
    assert (cost["last"]["hr_bpm"], cost["last"]["first_monday"]) == (150.0, "2024-04-15")


def test_an_ongoing_build_up_past_its_peak_reads_its_rows_to_the_peak(athlete) -> None:
    """An ongoing build-up whose fall is not yet past its 21 days (peak 2024-04-14, today
    2024-04-24) reads its cost-of-work weeks to the peak's Monday and its last resting window over
    peak - 13 .. peak, not to ``through``. A valued run on Monday 2024-04-22 and ten resting days
    after the peak at 60 bpm are outside both."""
    peak, today = D(2024, 4, 14), D(2024, 4, 24)
    athlete(today)
    s = _store()
    try:
        s.uncounted(D(2024, 1, 1))
        carriers = s.block(D(2024, 3, 4), peak)
        s.response(carriers[D(2024, 3, 12)], 140.0, 1.30)
        s.response(carriers[D(2024, 3, 26)], 144.0, 1.34)
        after = s.session(_noon_utc(D(2024, 4, 22)), value=0.0)
        s.response(after, 160.0, 1.50)
        for n in range(14):
            s.resting(D(2024, 4, 1) + datetime.timedelta(days=n), 50)
        for n in range(10):
            s.resting(D(2024, 4, 15) + datetime.timedelta(days=n), 60)
    finally:
        s.close()
    (b,) = _get()["buildups"]
    print(f"  {b['peak']} ongoing={b['ongoing']} through={b['through']}: {b['cost_of_work']} {b['resting_hr']}")
    assert (b["peak"], b["ongoing"], b["through"]) == ("2024-04-14", True, "2024-04-24")
    assert b["cost_of_work"]["weeks_with_value"] == 2
    assert b["cost_of_work"]["last"]["hr_bpm"] == 144.0
    assert b["resting_hr"]["last"] == {"bpm": 50, "days": 14, "unavailable": None}


def test_from_reads_the_peak_of_an_ongoing_build_up(athlete) -> None:
    """An ongoing build-up (peak 2024-04-14, today 2024-04-24) has its peak before ``from`` =
    2024-04-20, so it is not served, though its ``through`` is after ``from``."""
    athlete(D(2024, 4, 24))
    s = _store()
    try:
        s.uncounted(D(2024, 1, 1))
        s.block(D(2024, 3, 4), D(2024, 4, 14))
    finally:
        s.close()
    (b,) = _get()["buildups"]
    assert (b["peak"], b["ongoing"], b["through"]) == ("2024-04-14", True, "2024-04-24")
    assert _get(**{"from": "2024-04-20"})["buildups"] == []


def test_the_window_end_does_not_depend_on_to(athlete) -> None:
    """Two build-ups, the second starting eight days after the first's peak (2022-06-30), and a race
    on 2022-07-12, after the second's start and inside the first's peak + 28. With ``to`` before the
    second's start only the first is served, and its race window still ends the day before the
    second's start: the race is not the first's."""
    athlete(D(2022, 12, 1))
    p1 = D(2022, 6, 30)
    s = _store()
    try:
        s.uncounted(D(2022, 1, 3))
        s.block(D(2022, 6, 1), p1)
        s.block(p1 + datetime.timedelta(days=9), p1 + datetime.timedelta(days=16), load=130.0)
        s.race(_noon_utc(p1 + datetime.timedelta(days=12)), "After the next start", avg_hr=160)
    finally:
        s.close()
    every = _get(**{"from": "2022-01-01"})
    assert _spans(every) == [("2022-05-31", "2022-06-30"), ("2022-07-08", "2022-07-16")]
    (b1,) = _get(**{"from": "2022-01-01", "to": "2022-07-01"})["buildups"]
    print(f"  to=2022-07-01: {b1['start']}..{b1['peak']} races={b1['races']}")
    assert b1["races"] == []


def test_each_race_is_judged_by_its_own_saved_threshold(athlete) -> None:
    """Two races with different saved threshold HRs: 153 against 170 is real and 160 against 180 is
    below. Judged by the latest race's threshold (180), the first would be below."""
    athlete(D(2023, 8, 1))
    s = _store()
    try:
        s.uncounted(D(2023, 1, 2))
        s.block(D(2023, 3, 6), D(2023, 5, 14))
        s.race(_noon_utc(D(2023, 4, 10)), "Early 10k", avg_hr=153, threshold=170)
        s.race(_noon_utc(D(2023, 5, 1)), "Later 10k", avg_hr=160, threshold=180)
    finally:
        s.close()
    (b,) = _get(**{"from": "2023-01-01"})["buildups"]
    print(f"  {[(r['name'], r['avg_heart_rate'], r['effort']) for r in b['races']]}")
    assert [(r["name"], r["effort"]) for r in b["races"]] == [("Early 10k", "real"), ("Later 10k", "below")]


def test_a_non_finite_race_summary_is_served_null(athlete) -> None:
    """A race whose stored summary holds NaN and infinity is served with nulls, not a 500."""
    athlete(D(2023, 8, 1))
    s = _store()
    try:
        s.uncounted(D(2023, 1, 2))
        s.block(D(2023, 3, 6), D(2023, 5, 14))
        race = s.race(_noon_utc(D(2023, 4, 10)), "Odd 10k", avg_hr=153)
        with s.conn:
            s.conn.execute(
                "UPDATE sessions SET summary = ? WHERE session_id = ?",
                ('{"distance_m": Infinity, "duration_s": 2400.0, "avg_heart_rate": NaN}', race),
            )
    finally:
        s.close()
    response = _status(**{"from": "2023-01-01"})
    assert response.status_code == 200
    (b,) = response.json()["buildups"]
    (r,) = b["races"]
    assert (r["distance_m"], r["duration_s"], r["avg_heart_rate"]) == (None, 2400.0, None)
