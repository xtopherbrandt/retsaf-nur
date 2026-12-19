"""``GET /readiness``: the morning readiness verdict and its four signals (F047, AC-2 to AC-8, AC-13).

Written from the story's acceptance criteria and the register rows REG-38 to REG-42 in
``specification/research/00-design-decisions.md``, before the route existed: every expected value
below is derived here from the spec's words (sample SD, the 28 and 42 day windows, the 60/90 load
lines, 48/72 h) and never read from ``metrics.readiness`` or ``metrics.readiness_signals``
(``contract-tables-need-an-independent-oracle``). The resting-HR expectations are recomputed by
``_rhr_above`` in this file from the seeded figures, so a changed constant in the code cannot move
both sides.

Each test drives the real app through ``TestClient``. The store is the autouse per-test
``tmp_path`` store, rebound below to ``America/Vancouver`` (so local day, UTC and the served offset
differ) and checked to be inside ``tmp_path`` before the first request
(``isolate-the-environment-before-the-first-request``). The clock is ``main._utcnow`` pinned to
08:00 local on Fri 11 Sep 2026. Rows are seeded through the store's own helpers: HRV readings
through the real ingestion path (the conftest ``seed_hrv_series``), resting HR through
``db.persist_resting_hr``, the answers through ``db.persist_wellness``; run loads are written
straight into ``sessions`` and ``session_loads``, so a load sits exactly on 59.9, 60.0 or 90.0.

What each seeded HRV history judges to is checked through ``GET /metrics/hrv`` before it is used
(``_hrv``), so a failure names the premise, not the readiness rule.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api import main as main_module
from runcoach_api.config import AppConfig
from runcoach_api.ingestion.daily_resting_hr import DayReading
from runcoach_api.main import app

ZONE_NAME = "America/Vancouver"
ZONE = ZoneInfo(ZONE_NAME)
D = date(2026, 9, 11)  # Fri 11 Sep 2026, the judged local day
NOW = datetime(2026, 9, 11, 8, 0, tzinfo=ZONE).astimezone(UTC)  # 15:00Z
PDT = timedelta(hours=-7)
ITEMS = ("fatigue", "sleep", "soreness", "stress", "mood")
SNAPSHOT = "health_snapshot"


# ---------------------------------------------------------------------------
# environment
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def vancouver(isolated_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The isolated store, in ``America/Vancouver``, with the clock pinned; proved inside
    ``tmp_path`` before any request is made."""
    monkeypatch.setenv("RUNCOACH_DATA_DIR", str(isolated_data_dir))
    config = AppConfig(
        host="127.0.0.1",
        port=8000,
        data_dir=isolated_data_dir,
        resting_hrv_profile_names=[],
        threshold_workout_names=[],
        athlete_timezone=ZONE_NAME,
    )
    monkeypatch.setattr(db_module.config_module, "load_config", lambda *a, **k: config)
    db_module._load_config_cached.cache_clear()
    monkeypatch.setattr(main_module, "_utcnow", lambda: NOW)
    resolved = db_module._load_config_cached().data_dir
    assert resolved.resolve().is_relative_to(tmp_path.resolve()), resolved
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
    finally:
        conn.close()
    return isolated_data_dir


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _write(fn: Callable) -> None:
    conn = db_module.get_connection()
    try:
        fn(conn)
        conn.commit()
    finally:
        conn.close()


def _ready(client: TestClient, workout: str = "hard", day: date | None = None) -> dict:
    params = {"workout": workout}
    if day is not None:
        params["day"] = day.isoformat()
    resp = client.get("/readiness", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# HRV: seeded through the real ingestion path; the verdict it judges to is checked first
# ---------------------------------------------------------------------------

# state -> (end, days, suppress_last, expected /metrics/hrv verdict, expected unavailable_reason)
_HRV_SEEDS = {
    "normal": (D, 21, 0, "hrv_normal", None),
    "suppressed": (D, 21, 5, "hrv_suppressed", None),
    "unestablished": (D, 10, 5, "hrv_unavailable", "baseline_unestablished"),
    "normal_until_yesterday": (D - timedelta(days=1), 21, 0, "hrv_normal", None),
}


@pytest.fixture
def hrv(client: TestClient, seed_hrv_series):
    """``hrv(state)``: replace the store's HRV readings with one of ``_HRV_SEEDS`` (or none, for
    ``"unavailable"``) and check ``GET /metrics/hrv`` judges ``D`` as intended."""
    seeded: list[str] = []

    def set_state(state: str) -> None:
        def drop(conn) -> None:
            for session_id in seeded:
                db_module.delete_session(conn, session_id)

        _write(drop)
        seeded.clear()
        if state == "unavailable":
            verdict, reason = "hrv_unavailable", "no_tier_sustains_a_trend"
        else:
            end, days, suppress, verdict, reason = _HRV_SEEDS[state]
            result = seed_hrv_series(end=end, days=days, suppress_last=suppress, tier=SNAPSHOT, zone=ZONE)
            seeded.extend(s.session_id for s in result.sessions)
        trend = client.get("/metrics/hrv", params={"to": D.isoformat()}).json()
        assert (trend["verdict"], trend.get("unavailable_reason")) == (verdict, reason), (state, trend)

    return set_state


# ---------------------------------------------------------------------------
# resting HR: one Garmin figure per local day, through db.persist_resting_hr
# ---------------------------------------------------------------------------


def _alternating(first: date, last: date, values: tuple[int, ...]) -> dict[date, int]:
    out: dict[date, int] = {}
    day, i = first, 0
    while day <= last:
        out[day] = values[i % len(values)]
        day += timedelta(days=1)
        i += 1
    return out


def _readings(
    by_day: dict[date, int], *, serial: int = 1, state: str = "settled", hour: int = 7, minute: int = 0
):
    return [
        DayReading(
            day=day,
            watch_serial=serial,
            watch="watch",
            state=state,
            garmin_day_bpm=bpm,
            garmin_7day_avg_bpm=None,
            reading_time=datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZONE).astimezone(UTC),
            utc_offset_s=-7 * 3600,
            file_time_created=None,
        )
        for day, bpm in sorted(by_day.items())
    ]


def _rhr(by_day: dict[date, int], **kwargs) -> None:
    """Replace every stored resting HR row with ``by_day`` (one watch, settled by default)."""

    def write(conn) -> None:
        conn.execute("DELETE FROM daily_resting_hr")
        conn.commit()
        db_module.persist_resting_hr(conn, _readings(by_day, **kwargs))

    _write(write)


def _rhr_add(by_day: dict[date, int], **kwargs) -> None:
    _write(lambda conn: db_module.persist_resting_hr(conn, _readings(by_day, **kwargs)))


def _rhr_window(by_day: dict[date, int], day: date) -> list[int]:
    return [by_day[d] for d in (day - timedelta(days=k) for k in range(1, 29)) if d in by_day]


def _rhr_threshold(by_day: dict[date, int], day: date) -> tuple[float, float]:
    """(mean, threshold) of ``day``'s 28 days before, from the register row's words: sample SD,
    threshold = mean + max(2 SD, 3 bpm)."""
    window = _rhr_window(by_day, day)
    mean = statistics.fmean(window)
    return mean, mean + max(2 * statistics.stdev(window), 3.0)


def _rhr_above(by_day: dict[date, int], day: date) -> bool:
    return day in by_day and by_day[day] >= _rhr_threshold(by_day, day)[1]


# A steady baseline: 48/50 alternating, the 31 days before D (each of D, D-1, D-2 has 28 days).
RHR_BASE = _alternating(D - timedelta(days=31), D - timedelta(days=1), (48, 50))


def _rhr_normal() -> None:
    _rhr({**RHR_BASE, D: 49})


def _rhr_elevated() -> None:
    _rhr({**RHR_BASE, D - timedelta(days=1): 56, D: 56})


# ---------------------------------------------------------------------------
# how you feel: through db.persist_wellness
# ---------------------------------------------------------------------------


def _answers(value: int | None = None, **items: int | None) -> dict[str, int | None]:
    return {item: items.get(item, value) for item in ITEMS}


def _feel(by_day: dict[date, dict[str, int | None]]) -> None:
    """Replace every stored answer with ``by_day``."""

    def write(conn) -> None:
        conn.execute("DELETE FROM wellness_answers")
        conn.commit()
        for day, answers in sorted(by_day.items()):
            at = datetime(day.year, day.month, day.day, 7, 30, tzinfo=ZONE).isoformat()
            db_module.persist_wellness(conn, day, answers, at)

    _write(write)


def _feel_history(days: int, today: dict[str, int | None] | None, base: tuple[int, ...] = (1, 2)) -> dict:
    """``days`` answered days right before ``D`` (every item alternating ``base``), plus ``today``."""
    history = {D - timedelta(days=k): _answers(base[k % len(base)]) for k in range(1, days + 1)}
    if today is not None:
        history[D] = today
    return history


# Against a 1/2 baseline (mean 1.5, sample SD ~0.51) a 3 is ~2.9 z worse and a 2 is ~0.98 z.
FEEL_TWO_WORSE = _feel_history(28, _answers(1, fatigue=3, sleep=3))
FEEL_ONE_WORSE = _feel_history(28, _answers(1, fatigue=3))
FEEL_NONE_WORSE = _feel_history(28, _answers(2))


# ---------------------------------------------------------------------------
# recent hard sessions: run loads written straight into sessions and session_loads
# ---------------------------------------------------------------------------

TIMER_S = 3600


def _runs(*runs: tuple[float, float | None]) -> None:
    """Replace the stored runs with one per ``(hours since it ended, load)``; each lasted
    ``TIMER_S`` of timer time, so it started ``TIMER_S`` before it ended."""

    def write(conn) -> None:
        conn.execute("DELETE FROM session_loads WHERE session_id LIKE 'run-%'")
        conn.execute("DELETE FROM sessions WHERE session_id LIKE 'run-%'")
        for i, (ago_h, load) in enumerate(runs):
            end = NOW - timedelta(hours=ago_h)
            start = end - timedelta(seconds=TIMER_S)
            session_id = f"run-{i}"
            conn.execute(
                "INSERT INTO sessions (session_id, start_time, sport, source_vendor, source_device, timer_time_s)"
                " VALUES (?, ?, 'running', 'garmin', ?, ?)",
                (session_id, start.isoformat(), f"watch-{i}", float(TIMER_S)),
            )
            conn.execute(
                "INSERT INTO session_loads (session_id, load_value, load_reason, body) VALUES (?, ?, ?, '{}')",
                (session_id, load, None if load is not None else "no_hr"),
            )

    _write(write)


def _local(served: str | None) -> datetime:
    assert served is not None
    moment = datetime.fromisoformat(served)
    assert moment.utcoffset() == PDT, f"{served} is not local time in {ZONE_NAME} with its offset"
    return moment


def _calm() -> None:
    """Every signal quiet: HRV is set by the caller; resting HR normal, no feel worse, no hard run."""
    _rhr_normal()
    _feel(FEEL_NONE_WORSE)
    _runs()


# ---------------------------------------------------------------------------
# AC-2: how you feel counts only with a baseline
# ---------------------------------------------------------------------------


def test_ac2_feel_not_counted_under_28_days(client, hrv) -> None:
    # @AC-2: 27 answered days in the 42 before today (one more, 43 days back, is outside the window):
    # not counted, days_collected 27, and bad answers today play no part; the 28th day counts it.
    hrv("normal")
    _rhr_normal()
    _runs()
    bad_today = _answers(5)
    history = _feel_history(27, bad_today)
    history[D - timedelta(days=43)] = _answers(1)
    _feel(history)

    body = _ready(client)
    assert body["feel"]["counted"] is False, body["feel"]
    assert body["feel"]["days_collected"] == 27, body["feel"]
    assert "feel_worse" not in body["fired"], body
    assert (body["verdict"], body["fired"]) == ("GREEN", []), body

    history[D - timedelta(days=28)] = _answers(1)
    _feel(history)
    body = _ready(client)
    assert (body["feel"]["counted"], body["feel"]["days_collected"]) == (True, 28), body["feel"]
    assert body["feel"]["worse_items"] == list(ITEMS), body["feel"]
    assert body["fired"] == ["feel_worse"] and body["verdict"] == "AMBER", body


def test_ac2_zero_spread_item_never_worse(client, hrv) -> None:
    # @AC-2 (owner ruling R5a): an item answered the same every day has no spread, so it never reads
    # worse; the items with spread are still z-scored, in fatigue..mood order.
    hrv("normal")
    _rhr_normal()
    _runs()
    history = {D - timedelta(days=k): _answers(1 + k % 2, fatigue=2, sleep=2) for k in range(1, 29)}
    history[D] = _answers(5)
    _feel(history)

    body = _ready(client)
    assert body["feel"]["counted"] is True, body["feel"]
    assert body["feel"]["worse_items"] == ["soreness", "stress", "mood"], body["feel"]

    # The 1.5 z line, by the sample SD (REG-41): 28 days of 2 x 1, 19 x 2, 7 x 3 put a 3 at
    # z 1.4991 (not worse); 9 x 1, 13 x 2, 6 x 3 put it at z 1.5016 (worse). With the population SD
    # both would read worse.
    def spread(ones: int, twos: int) -> list[int]:
        return [1] * ones + [2] * twos + [3] * (28 - ones - twos)

    for ones, twos, worse in ((2, 19, []), (9, 13, ["fatigue"])):
        values = spread(ones, twos)
        z = (3 - statistics.fmean(values)) / statistics.stdev(values)
        assert (z >= 1.5) == bool(worse), z
        history = {D - timedelta(days=k + 1): _answers(1, fatigue=v) for k, v in enumerate(values)}
        history[D] = _answers(1, fatigue=3)
        _feel(history)
        body = _ready(client)
        assert body["feel"]["worse_items"] == worse, (ones, twos, z, body["feel"])


# ---------------------------------------------------------------------------
# AC-3: the four signals, each with its reading's day
# ---------------------------------------------------------------------------


def test_ac3_four_signals_each_with_its_day(client, hrv) -> None:
    # @AC-3: HRV, resting HR, the last hard run and how you feel are all served with the day (or the
    # session end) of the reading each used; the zone is served; times are local with the offset.
    hrv("normal")
    _rhr_normal()
    _feel(FEEL_NONE_WORSE)
    _runs((10, 75.0))

    body = _ready(client, workout="easy")
    assert body["day"] == D.isoformat()
    assert body["timezone"] == ZONE_NAME
    assert body["workout"] == "easy"

    assert body["hrv"]["verdict"] == "hrv_normal" and body["hrv"]["cause"] is None, body["hrv"]
    assert body["hrv"]["day"] == D.isoformat(), body["hrv"]

    mean, threshold = _rhr_threshold({**RHR_BASE, D: 49}, D)
    rhr = body["resting_hr"]
    assert (rhr["state"], rhr["bpm"], rhr["day"]) == ("normal", 49, D.isoformat()), rhr
    assert rhr["mean_bpm"] == pytest.approx(mean) and rhr["threshold_bpm"] == pytest.approx(threshold), rhr

    feel = body["feel"]
    assert (feel["counted"], feel["days_collected"], feel["worse_items"], feel["day"]) == (
        True,
        28,
        [],
        D.isoformat(),
    ), feel

    end = NOW - timedelta(hours=10)
    recovery = body["recovery"]
    assert (recovery["state"], recovery["load"], recovery["hours"]) == ("pending", 75.0, 48), recovery
    assert _local(recovery["session_end"]) == end, recovery
    assert _local(recovery["recovered_at"]) == end + timedelta(hours=48), recovery


def test_ac3_recovery_reads_hr_load(client, hrv) -> None:
    # @AC-3 (owner ruling R1, REG-42): hard is an HR load of 60 or more; recovery is 48 h from the
    # run's end (start + timer time), 72 h at 90 or more; the latest recovery end wins.
    hrv("normal")
    _rhr_normal()
    _feel(FEEL_NONE_WORSE)

    def end(ago_h: float) -> datetime:
        return NOW - timedelta(hours=ago_h)

    # (runs, state, load, hours, session end)
    cases = [
        (((10, 59.9),), "none", None, None, None),
        (((10, None),), "none", None, None, None),
        (((47, 60.0),), "pending", 60.0, 48, end(47)),
        (((49, 89.9),), "passed", 89.9, 48, end(49)),
        (((71, 90.0),), "pending", 90.0, 72, end(71)),
        (((73, 90.0),), "passed", 90.0, 72, end(73)),
        # The step's pair: the later run's recovery also ends later (20 + 48 beats 70 + 72).
        (((70, 95.0), (20, 61.0)), "pending", 61.0, 48, end(20)),
        # A load-95 run 30 h ago outlasts a load-61 run 20 h ago: its recovery ends at +42 h, the
        # later run's at +28 h, so the earlier run is the one reported.
        (((30, 95.0), (20, 61.0)), "pending", 95.0, 72, end(30)),
    ]
    for runs, state, load, hours, session_end in cases:
        _runs(*runs)
        recovery = _ready(client)["recovery"]
        assert (recovery["state"], recovery["load"], recovery["hours"]) == (state, load, hours), (
            runs,
            recovery,
        )
        if session_end is None:
            assert recovery["session_end"] is None and recovery["recovered_at"] is None, (runs, recovery)
        else:
            assert _local(recovery["session_end"]) == session_end, (runs, recovery)
            assert _local(recovery["recovered_at"]) == session_end + timedelta(hours=hours), (runs, recovery)


# ---------------------------------------------------------------------------
# AC-4: resting HR elevated is a trend
# ---------------------------------------------------------------------------


def test_ac4_resting_hr_trend(client, hrv) -> None:
    # @AC-4 (REG-40): elevated is at least max(2 SD, 3 bpm) above the mean of the 28 days before, on
    # today and on 1 of the 2 days before, each day against its own 28 days.
    hrv("normal")
    _feel(FEEL_NONE_WORSE)
    _runs()
    d1, d2, d3 = (D - timedelta(days=k) for k in (1, 2, 3))
    floor_base = _alternating(D - timedelta(days=31), d1, (50, 51))  # 2 SD ~1.0: the 3 bpm floor binds
    wide_base = _alternating(D - timedelta(days=31), d1, (46, 54))  # 2 SD ~8.1: 2 SD binds

    cases = [
        ("today alone above", {**RHR_BASE, D: 56}, "normal"),
        ("today and the day before", {**RHR_BASE, d1: 56, D: 56}, "elevated"),
        ("today and two days before", {**RHR_BASE, d2: 56, D: 56}, "elevated"),
        ("today and three days before", {**RHR_BASE, d3: 56, D: 56}, "normal"),
        ("under the 3 bpm floor, over 2 SD", {**floor_base, d1: 53, D: 53}, "normal"),
        ("over the 3 bpm floor", {**floor_base, d1: 54, D: 54}, "elevated"),
        ("over 3 bpm, under 2 SD", {**wide_base, d1: 57, D: 57}, "normal"),
        ("over 2 SD", {**wide_base, d1: 60, D: 60}, "elevated"),
    ]
    for label, by_day, state in cases:
        # The oracle agrees with the case's intent before the route is asked.
        oracle = _rhr_above(by_day, D) and (_rhr_above(by_day, d1) or _rhr_above(by_day, d2))
        assert oracle == (state == "elevated"), label
        _rhr(by_day)
        rhr = _ready(client)["resting_hr"]
        mean, threshold = _rhr_threshold(by_day, D)
        assert rhr["state"] == state, (label, rhr)
        assert rhr["bpm"] == by_day[D] and rhr["day"] == D.isoformat(), (label, rhr)
        assert rhr["mean_bpm"] == pytest.approx(mean), (label, rhr)
        assert rhr["threshold_bpm"] == pytest.approx(threshold), (label, rhr)


def test_ac4_not_enough_days(client, hrv) -> None:
    # @AC-4: fewer than 14 of the 28 days before today hold a figure: "not enough days", whatever
    # today reads; a figure 29 days back is outside the window. 14 of them judge again.
    hrv("normal")
    _feel(FEEL_NONE_WORSE)
    _runs()
    twelve = _alternating(D - timedelta(days=28), D - timedelta(days=17), (48, 50))
    assert len(twelve) == 12  # with D-1 below, 13 of the 28 days before D hold a figure
    outside = {D - timedelta(days=29): 49}
    _rhr({**twelve, **outside, D - timedelta(days=1): 60, D: 60})
    body = _ready(client)
    assert body["resting_hr"]["state"] == "not_enough_days", body["resting_hr"]
    assert "resting_hr_elevated" not in body["fired"], body

    fourteen = {**twelve, D - timedelta(days=16): 49, D - timedelta(days=15): 49}
    _rhr({**fourteen, D: 49})
    assert _ready(client)["resting_hr"]["state"] == "normal"


def test_ac4_two_rows_one_day_settled_first(client, hrv) -> None:
    # @AC-4: two watches wrote one day: a settled figure beats a later not_final one; between two of
    # one state the later reading wins.
    hrv("normal")
    _feel(FEEL_NONE_WORSE)
    _runs()
    d1 = D - timedelta(days=1)
    _rhr({**RHR_BASE, d1: 56})
    _rhr_add({D: 56}, serial=1, state="settled", hour=7, minute=0)
    _rhr_add({D: 49}, serial=2, state="not_final", hour=7, minute=30)
    rhr = _ready(client)["resting_hr"]
    assert (rhr["bpm"], rhr["state"]) == (56, "elevated"), rhr

    _rhr({**RHR_BASE, d1: 56})
    _rhr_add({D: 49}, serial=1, state="not_final", hour=7, minute=0)
    _rhr_add({D: 56}, serial=2, state="not_final", hour=7, minute=30)
    rhr = _ready(client)["resting_hr"]
    assert (rhr["bpm"], rhr["state"]) == (56, "elevated"), rhr


# ---------------------------------------------------------------------------
# AC-5: red
# ---------------------------------------------------------------------------


def test_ac5_red(client, hrv) -> None:
    # @AC-5 (REG-38): HRV suppressed and 2 feel items 1.5 z or more worse: RED.
    hrv("suppressed")
    _rhr_normal()
    _runs()
    _feel(FEEL_TWO_WORSE)
    body = _ready(client)
    assert (body["verdict"], body["fired"]) == ("RED", ["hrv_suppressed", "feel_worse"]), body
    assert body["feel"]["worse_items"] == ["fatigue", "sleep"], body["feel"]

    # One item worse is not red.
    _feel(FEEL_ONE_WORSE)
    body = _ready(client)
    assert body["verdict"] == "AMBER" and body["fired"] == ["hrv_suppressed"], body


def test_ac5_red_on_unavailable_with_rhr(client, hrv) -> None:
    # @AC-5: HRV unavailable with resting HR elevated is a degraded HRV axis: with 2 feel items worse,
    # RED. Without the elevated resting HR, or with HRV normal, the same answers are not RED.
    hrv("unavailable")
    _runs()
    _rhr_elevated()
    _feel(FEEL_TWO_WORSE)
    body = _ready(client)
    assert (body["verdict"], body["fired"]) == ("RED", ["resting_hr_elevated", "feel_worse"]), body

    _rhr_normal()
    body = _ready(client)
    assert (body["verdict"], body["fired"]) == ("AMBER", ["feel_worse"]), body

    hrv("normal")
    _rhr_elevated()
    body = _ready(client)
    assert (body["verdict"], body["fired"]) == ("AMBER", ["resting_hr_elevated", "feel_worse"]), body


# ---------------------------------------------------------------------------
# AC-6: amber, naming what fired
# ---------------------------------------------------------------------------


def test_ac6_amber_names_what_fired(client, hrv) -> None:
    # @AC-6 (REG-39): each trigger alone gives AMBER naming it; recovery pending fires only when
    # today's workout is hard; several fire in the order hrv, resting HR, feel, recovery.
    hrv("suppressed")
    _calm()
    body = _ready(client)
    assert (body["verdict"], body["fired"]) == ("AMBER", ["hrv_suppressed"]), body

    hrv("normal")
    _rhr_elevated()
    body = _ready(client)
    assert (body["verdict"], body["fired"]) == ("AMBER", ["resting_hr_elevated"]), body

    _calm()
    _feel(FEEL_TWO_WORSE)
    body = _ready(client)
    assert (body["verdict"], body["fired"]) == ("AMBER", ["feel_worse"]), body

    _calm()
    _runs((10, 70.0))
    body = _ready(client, workout="hard")
    assert (body["verdict"], body["fired"]) == ("AMBER", ["recovery_pending"]), body
    for workout in ("easy", "none", "unknown"):
        body = _ready(client, workout=workout)
        assert body["recovery"]["state"] == "pending", (workout, body)
        assert (body["verdict"], body["fired"]) == ("GREEN", []), (workout, body)

    _rhr_elevated()
    _feel(FEEL_TWO_WORSE)
    body = _ready(client, workout="hard")
    assert body["fired"] == ["resting_hr_elevated", "feel_worse", "recovery_pending"], body
    assert body["verdict"] == "AMBER", body

    hrv("suppressed")
    _feel(FEEL_NONE_WORSE)
    body = _ready(client, workout="hard")
    assert body["fired"] == ["hrv_suppressed", "resting_hr_elevated", "recovery_pending"], body
    assert body["verdict"] == "AMBER", body


# ---------------------------------------------------------------------------
# AC-7: green changes nothing
# ---------------------------------------------------------------------------


def _counts() -> dict[str, int]:
    conn = db_module.get_connection()
    try:
        tables = [
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
        ]
        return {t: conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}
    finally:
        conn.close()


def test_ac7_green_changes_nothing(client, hrv) -> None:
    # @AC-7: nothing fired: GREEN with nothing named, whatever today's workout; the check writes
    # nothing to the store.
    hrv("normal")
    _calm()
    _runs((60, 70.0))  # a hard run whose 48 h have passed
    before = _counts()
    for workout in ("hard", "easy", "none", "unknown"):
        body = _ready(client, workout=workout)
        assert (body["verdict"], body["fired"], body["workout"]) == ("GREEN", [], workout), body
        assert body["recovery"]["state"] == "passed", body["recovery"]
    assert _counts() == before


# ---------------------------------------------------------------------------
# AC-8: HRV unavailable biases conservative
# ---------------------------------------------------------------------------


def test_ac8_unavailable_never_green_with_rhr_or_one_feel_item(client, hrv) -> None:
    # @AC-8: an unavailable HRV names its cause; with resting HR elevated, or with one feel item worse,
    # the verdict is AMBER, never GREEN; the band and mean behind an unavailable verdict are never
    # read back as suppressed.
    hrv("unavailable")
    _calm()
    body = _ready(client)
    assert (body["hrv"]["verdict"], body["hrv"]["cause"]) == (
        "hrv_unavailable",
        "no_tier_sustains_a_trend",
    ), body
    assert (body["verdict"], body["fired"]) == ("GREEN", []), body

    _rhr_elevated()
    body = _ready(client)
    assert (body["verdict"], body["fired"]) == ("AMBER", ["resting_hr_elevated"]), body

    _rhr_normal()
    _feel(FEEL_ONE_WORSE)
    body = _ready(client)
    assert (body["verdict"], body["fired"]) == ("AMBER", ["feel_worse"]), body

    # The same single item with HRV normal is GREEN: the one-item rule belongs to unavailable HRV.
    hrv("normal")
    body = _ready(client)
    assert (body["verdict"], body["fired"]) == ("GREEN", []), body

    # Ten readings, the last five low: a band exists and the week sits under it, but the baseline is
    # not established, so HRV is unavailable and nothing reads as suppressed.
    hrv("unestablished")
    _feel(FEEL_NONE_WORSE)
    body = _ready(client)
    assert (body["hrv"]["verdict"], body["hrv"]["cause"]) == ("hrv_unavailable", "baseline_unestablished"), (
        body
    )
    assert (body["verdict"], body["fired"]) == ("GREEN", []), body


# ---------------------------------------------------------------------------
# AC-13: each signal carries the day of its reading
# ---------------------------------------------------------------------------


def test_ac13_signal_days_are_the_readings_days(client, hrv) -> None:
    # @AC-13: the newest HRV reading and resting HR figure are yesterday's: the HRV signal's day is
    # yesterday, and resting HR reads no reading today with yesterday as its newest day.
    yesterday = D - timedelta(days=1)
    hrv("normal_until_yesterday")
    _rhr({k: v for k, v in RHR_BASE.items() if k <= yesterday})
    _feel(FEEL_NONE_WORSE)
    _runs()
    body = _ready(client)
    assert body["day"] == D.isoformat()
    assert body["hrv"]["verdict"] == "hrv_normal" and body["hrv"]["day"] == yesterday.isoformat(), body["hrv"]
    assert body["resting_hr"]["state"] == "no_reading", body["resting_hr"]
    assert body["resting_hr"]["day"] == yesterday.isoformat(), body["resting_hr"]


def test_a_past_day_is_judged_at_its_start(client, hrv, monkeypatch: pytest.MonkeyPatch) -> None:
    # @AC-13: a day before today is judged as it stood at the start of that local day, so it reads the
    # same every time. Judged on Thu 10 Sep: a load-70 run ended at 20:00 on Wed 9 Sep (recovering
    # until 20:00 Fri) is pending; a load-75 run ended at 22:00 on the judged day itself had not
    # happened yet at its start, so it is not the session reported. Asked again three hours later,
    # the body is the same.
    past = D - timedelta(days=1)
    hrv("normal")
    _calm()
    _runs((36, 70.0), (10, 75.0))
    earlier_end = NOW - timedelta(hours=36)
    assert earlier_end.astimezone(ZONE).date() == past - timedelta(days=1)
    assert (NOW - timedelta(hours=10)).astimezone(ZONE).date() == past

    body = _ready(client, day=past)
    recovery = body["recovery"]
    assert (recovery["state"], recovery["load"], recovery["hours"]) == ("pending", 70.0, 48), recovery
    assert _local(recovery["session_end"]) == earlier_end, recovery
    assert "recovery_pending" in body["fired"], body

    monkeypatch.setattr(main_module, "_utcnow", lambda: NOW + timedelta(hours=3))
    assert _ready(client, day=past) == body


def test_a_day_near_the_calendar_limit_is_a_422(client) -> None:
    # A day whose read windows reach past the calendar's first or last day is the parameter's
    # problem: a 422 naming 'day' (as GET /metrics/hrv names its parameters), not a 500.
    for day in ("0001-01-01", "0001-03-01", "9999-12-31"):
        resp = client.get("/readiness", params={"day": day, "workout": "unknown"})
        assert resp.status_code == 422, (day, resp.status_code, resp.text)
        detail = resp.json()["detail"]
        assert isinstance(detail, str) and "'day'" in detail and day in detail, (day, detail)
