"""A build-up row's load, cost-of-work and resting heart rate fields (F041 AC5, AC6 and AC7, the
pure half; reference sections 3, 4 and 5).

``metrics.buildup_rows`` is pure: these tests hand it a build-up's start and peak with inputs built
here. The load fields read ``load_chart.Day`` values built directly (the chart's EWMA cannot hit
exact CTL values). The cost-of-work weeks come from the real ``response_weeks.weekly`` over
hand-made session bodies with no thresholds, so every field name read is the one the route serves.
The resting heart rate rows have the shape ``db.list_resting_hr`` returns, with made-up figures.
"""

from __future__ import annotations

import math
import statistics
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from runcoach_api.metrics import buildup_rows, load_chart, response_weeks, steady_response

ZONE = ZoneInfo("Europe/Berlin")
BAND_PACE = 300.0

# --- AC5: the load fields ----------------------------------------------------------------------


def _day(day: date, ctl: float, uncounted: int = 0) -> load_chart.Day:
    return load_chart.Day(
        date=day,
        load=0.0,
        ctl=ctl,
        atl=ctl,
        tsb=0.0,
        provisional=False,
        marked=bool(uncounted),
        uncounted_in_window=uncounted,
        counted=(),
        uncounted=tuple(
            load_chart.ReasonedSession(f"{day.isoformat()}-{n}", "no_load_row") for n in range(uncounted)
        ),
        excluded=(),
        after_gap=False,
    )


def _series(first: date, ctls: list[float], uncounted: dict[int, int] | None = None) -> list[load_chart.Day]:
    uncounted = uncounted or {}
    return [_day(first + timedelta(days=i), ctl, uncounted.get(i, 0)) for i, ctl in enumerate(ctls)]


def test_ac5_weeks_steepest_and_runs_without_load() -> None:
    start = date(2025, 3, 3)
    peak = start + timedelta(days=50)
    # Five days before the start and five after the peak, outside the build-up.
    first = start - timedelta(days=5)
    ctls = [20.0] * 5 + [20.0 + 0.5 * i for i in range(51)] + [50.0] * 5
    # The steepest 7-day rise: 6.2 ending on day 30 of the build-up (CTL(30) - CTL(23)).
    for i in range(24, 31):
        ctls[5 + i] = ctls[5 + 23] + (6.2 / 7) * (i - 23)
    for i in range(31, 51):
        ctls[5 + i] = ctls[5 + 30] + 0.1 * (i - 30)
    uncounted = {2: 1, 5 + 10: 1, 5 + 50: 1, 5 + 51: 3}  # one before start, two inside, three after peak
    days = _series(first, ctls, uncounted)
    fields = buildup_rows.load_fields(days, start, peak)
    print(f"  {fields}")
    assert fields["weeks"] == 50 / 7
    assert fields["steepest_week"] == pytest.approx(6.2)
    assert fields["runs_without_load"] == 2


def test_ac5_under_seven_days_has_no_steepest_week() -> None:
    start = date(2025, 3, 3)
    days = _series(start - timedelta(days=10), [20.0 + i for i in range(30)])
    six = buildup_rows.load_fields(days, start, start + timedelta(days=6))
    seven = buildup_rows.load_fields(days, start, start + timedelta(days=7))
    print(f"  6 days: {six}; 7 days: {seven}")
    assert six["steepest_week"] is None
    assert six["weeks"] == 6 / 7
    # At exactly 7 days there is one rise to read.
    assert seven["steepest_week"] == pytest.approx(7.0)


# --- AC6: cost of work -------------------------------------------------------------------------


def _computed(session_id: str, day: date, hrs: list[float], efs: list[float]) -> dict[str, Any]:
    band = [
        {"minute": 10.0 + i, "gap_pace_s_km": BAND_PACE, "hr": hr, "ef": ef}
        for i, (hr, ef) in enumerate(zip(hrs, efs, strict=True))
    ]
    body = {
        "rules_version": steady_response.RULES_VERSION,
        "status": "computed",
        "steady_minutes": len(band),
        "band_minutes": len(band),
        "band": band,
        "steady": band,
        "decoupling_pct": None,
        "decoupling_unavailable": "too_few_band_minutes",
    }
    return {"session_id": session_id, "start_time": f"{day.isoformat()}T08:00:00+00:00", "body": body}


def _saved(session_id: str, day: date, status: str) -> dict[str, Any]:
    body = {"rules_version": steady_response.RULES_VERSION, "status": status}
    return {"session_id": session_id, "start_time": f"{day.isoformat()}T08:00:00+00:00", "body": body}


def _unsaved(session_id: str, day: date) -> dict[str, Any]:
    return {"session_id": session_id, "start_time": f"{day.isoformat()}T08:00:00+00:00", "body": None}


def _valued(session_id: str, day: date, hr: float, ef: float) -> dict[str, Any]:
    """A run with ten band minutes all at ``hr`` and ``ef``: its week is valued at them."""
    return _computed(session_id, day, [hr] * 10, [ef] * 10)


def _weeks(sessions: list[dict[str, Any]], first_monday: date, last_sunday: date) -> list[dict[str, Any]]:
    return response_weeks.weekly(
        sessions, ZONE, first_monday, last_sunday, rules_version=steady_response.RULES_VERSION
    )["weeks"]


MONDAY = date(2025, 1, 6)


def _monday(n: int) -> date:
    return MONDAY + timedelta(weeks=n)


def test_ac6_ten_five_and_one_valued_weeks() -> None:
    # Twelve weeks of valued runs (Tuesdays); the build-up runs from the Wednesday of week 1 to the
    # Thursday of week 10, so weeks 0 and 11 are outside it and its ten valued weeks are 1..10.
    sessions = [
        _valued(f"r{n}", _monday(n) + timedelta(days=1), 140.0 + n, 1.30 + 0.01 * n) for n in range(12)
    ]
    weeks = _weeks(sessions, _monday(0), _monday(11) + timedelta(days=6))
    ten = buildup_rows.cost_of_work(weeks, _monday(1) + timedelta(days=2), _monday(10) + timedelta(days=3))
    print(f"  ten: {ten}")
    assert ten["unavailable"] is None
    assert ten["weeks_with_value"] == 10
    first, last = ten["first"], ten["last"]
    assert (first["weeks"], first["first_monday"], first["last_monday"]) == (
        4,
        _monday(1).isoformat(),
        _monday(4).isoformat(),
    )
    assert (last["weeks"], last["first_monday"], last["last_monday"]) == (
        4,
        _monday(7).isoformat(),
        _monday(10).isoformat(),
    )
    assert first["hr_bpm"] == pytest.approx(142.5)
    assert last["hr_bpm"] == pytest.approx(148.5)
    assert first["ef"] == pytest.approx(1.325)
    assert last["ef"] == pytest.approx(1.385)

    # Five valued weeks (1..5): the first 2 and the last 2.
    five = buildup_rows.cost_of_work(weeks, _monday(1), _monday(5) + timedelta(days=6))
    print(f"  five: {five}")
    assert five["weeks_with_value"] == 5
    assert (five["first"]["weeks"], five["first"]["first_monday"], five["first"]["last_monday"]) == (
        2,
        _monday(1).isoformat(),
        _monday(2).isoformat(),
    )
    assert (five["last"]["weeks"], five["last"]["first_monday"], five["last"]["last_monday"]) == (
        2,
        _monday(4).isoformat(),
        _monday(5).isoformat(),
    )
    assert five["first"]["hr_bpm"] == pytest.approx(141.5)
    assert five["last"]["hr_bpm"] == pytest.approx(144.5)

    # One valued week beside a week whose runs are under 10 band minutes: too few weeks.
    sparse = [
        _valued("one", _monday(0) + timedelta(days=1), 150.0, 1.3),
        _computed("short", _monday(1) + timedelta(days=1), [150.0] * 5, [1.3] * 5),
    ]
    one = buildup_rows.cost_of_work(
        _weeks(sparse, _monday(0), _monday(1) + timedelta(days=6)), _monday(0), _monday(1)
    )
    print(f"  one: {one}")
    assert one == {"first": None, "last": None, "weeks_with_value": 1, "unavailable": "too_few_weeks"}


def test_ac6_a_not_saved_week_names_not_saved() -> None:
    sessions = [
        _valued("one", _monday(0) + timedelta(days=1), 150.0, 1.3),
        _saved("strapless", _monday(1) + timedelta(days=1), "not_chest_strap"),
        _unsaved("unsaved", _monday(2) + timedelta(days=1)),
    ]
    weeks = _weeks(sessions, _monday(0), _monday(2) + timedelta(days=6))
    reply = buildup_rows.cost_of_work(weeks, _monday(0), _monday(2) + timedelta(days=3))
    print(f"  {reply}")
    assert reply == {"first": None, "last": None, "weeks_with_value": 1, "unavailable": "not_saved"}
    # The same unsaved run in a week outside the build-up names nothing.
    outside = buildup_rows.cost_of_work(weeks, _monday(0), _monday(1) + timedelta(days=3))
    assert outside["unavailable"] == "too_few_weeks"


def test_ac6_strapless_weeks_name_no_strap_weeks() -> None:
    sessions = [
        _saved("wrist", _monday(0) + timedelta(days=1), "not_chest_strap"),
        _saved("smart", _monday(2) + timedelta(days=1), "not_1hz"),
    ]
    # Week 1 has no running at all.
    weeks = _weeks(sessions, _monday(0), _monday(2) + timedelta(days=6))
    reply = buildup_rows.cost_of_work(weeks, _monday(0), _monday(2))
    print(f"  {reply}")
    assert reply == {"first": None, "last": None, "weeks_with_value": 0, "unavailable": "no_strap_weeks"}
    # A week of strap runs under 10 band minutes beside them is too few weeks, not no strap weeks.
    short = [*sessions, _computed("short", _monday(1) + timedelta(days=1), [150.0] * 5, [1.3] * 5)]
    mixed = buildup_rows.cost_of_work(
        _weeks(short, _monday(0), _monday(2) + timedelta(days=6)), _monday(0), _monday(2)
    )
    assert mixed["unavailable"] == "too_few_weeks"


def test_ac6_no_counted_weeks_is_too_few_weeks() -> None:
    """A build-up with no week inside it at all names too few weeks, not no strap weeks. The
    reference does not say which reason fits zero weeks; this pins the choice the code makes: with
    no week to look at, there is no evidence that the weeks were strapless."""
    reply = buildup_rows.cost_of_work([], _monday(0), _monday(2))
    print(f"  {reply}")
    assert reply == {"first": None, "last": None, "weeks_with_value": 0, "unavailable": "too_few_weeks"}
    # Weeks that all sit outside the build-up count as none.
    sessions = [_saved("wrist", _monday(0) + timedelta(days=1), "not_chest_strap")]
    outside = buildup_rows.cost_of_work(
        _weeks(sessions, _monday(0), _monday(0) + timedelta(days=6)), _monday(3), _monday(5)
    )
    print(f"  outside: {outside}")
    assert outside == {"first": None, "last": None, "weeks_with_value": 0, "unavailable": "too_few_weeks"}


def test_ac6_a_nan_week_has_no_value() -> None:
    # Weeks 0..2 valued; week 3's band holds a NaN heart rate, so its weekly HR is NaN while its EF
    # is a number, and week 4's a NaN EF beside a numeric HR. Neither has a value: n is 3, k is 1,
    # and the last value is week 2's.
    sessions = [
        _valued(f"r{n}", _monday(n) + timedelta(days=1), 140.0 + n, 1.30 + 0.01 * n) for n in range(3)
    ]
    sessions.append(_computed("nan-hr", _monday(3) + timedelta(days=1), [math.nan] + [160.0] * 9, [1.5] * 10))
    sessions.append(_computed("nan-ef", _monday(4) + timedelta(days=1), [160.0] * 10, [math.nan] + [1.5] * 9))
    weeks = _weeks(sessions, _monday(0), _monday(4) + timedelta(days=6))
    assert math.isnan(weeks[3]["hr_at_reference_bpm"]) and weeks[3]["ef"] == 1.5
    assert weeks[4]["hr_at_reference_bpm"] == 160.0 and math.isnan(weeks[4]["ef"])
    reply = buildup_rows.cost_of_work(weeks, _monday(0), _monday(4))
    print(f"  {reply}")
    assert reply["weeks_with_value"] == 3
    assert (reply["first"]["weeks"], reply["first"]["first_monday"]) == (1, _monday(0).isoformat())
    assert (reply["last"]["weeks"], reply["last"]["last_monday"]) == (1, _monday(2).isoformat())
    assert reply["last"]["hr_bpm"] == 142.0
    assert reply["last"]["ef"] == pytest.approx(1.32)
    # A week whose values are None (no runs) has no value either.
    none_week = {
        "week_start": _monday(5).isoformat(),
        "hr_at_reference_bpm": None,
        "ef": None,
        "reason": {"kind": "no_running", "runs": 0},
    }
    with_none = buildup_rows.cost_of_work([*weeks, none_week], _monday(0), _monday(5))
    assert with_none["weeks_with_value"] == 3


class _TiedRaises(dict):
    """A week whose tied block raises on any read."""

    def __getitem__(self, key: str) -> Any:
        if key == "tied":
            raise AssertionError("the tied block was read")
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key == "tied":
            raise AssertionError("the tied block was read")
        return super().get(key, default)


def test_ac6_the_tied_band_is_never_read() -> None:
    sessions = [
        _valued(f"r{n}", _monday(n) + timedelta(days=1), 140.0 + n, 1.30 + 0.01 * n) for n in range(6)
    ]
    sessions.append(_unsaved("unsaved", _monday(6) + timedelta(days=1)))
    weeks = _weeks(sessions, _monday(0), _monday(6) + timedelta(days=6))
    guarded = [_TiedRaises(week) for week in weeks]
    for start, peak in ((_monday(0), _monday(5)), (_monday(5), _monday(6)), (_monday(6), _monday(6))):
        assert buildup_rows.cost_of_work(guarded, start, peak) == buildup_rows.cost_of_work(
            weeks, start, peak
        )
    with pytest.raises(AssertionError, match="tied block"):
        guarded[0]["tied"]


# --- AC7: resting heart rate ------------------------------------------------------------------


def _row(day: date, bpm: int, *, state: str = "settled", serial: int = 1111111) -> dict[str, Any]:
    """A row as ``db.list_resting_hr`` returns it, with made-up figures and a made-up watch. The
    seven-day average is 7 bpm above a numeric day value, so a reader of the wrong column moves
    the window's value; a value that is not a number is copied as it is."""
    seven_day = bpm + 7 if type(bpm) in (int, float) else bpm
    return {
        "day": day.isoformat(),
        "watch_serial": serial,
        "watch": "fr945",
        "state": state,
        "garmin_day_bpm": bpm,
        "garmin_7day_avg_bpm": seven_day,
        "reading_time": f"{day.isoformat()}T22:00:00+00:00",
        "utc_offset_s": 3600,
        "file_time_created": None,
    }


START = date(2025, 4, 1)
PEAK = date(2025, 6, 30)


def _first_window_rows() -> list[dict[str, Any]]:
    """Nine settled days in the first 14 days; day 0 has two watches at 48 and 52."""
    rows = [_row(START, 48, serial=1111111), _row(START, 52, serial=2222222)]
    for offset, bpm in zip((1, 2, 4, 6, 8, 10, 12, 13), (44, 45, 46, 47, 49, 51, 53, 54), strict=True):
        rows.append(_row(START + timedelta(days=offset), bpm))
    # Outside the window on both sides.
    rows += [_row(START - timedelta(days=1), 90), _row(START + timedelta(days=14), 90)]
    return rows


def test_a_seven_day_for_one_day_swap_reds_the_row_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_row`` writes the seven-day average 7 bpm above the day value, so a day reader that reads
    ``garmin_7day_avg_bpm`` in place of ``garmin_day_bpm`` changes the window's value and the row
    tests above go red. The swapped reader here differs from ``_day_values`` in that column only."""
    rows = _first_window_rows()
    honest = buildup_rows.resting_hr(rows, START, PEAK, rows_in_store=len(rows))

    def seven_day_values(rows: Any) -> dict[date, float]:
        by_day: dict[date, list[Any]] = {}
        for row in rows:
            if row["state"] == buildup_rows.SETTLED:
                by_day.setdefault(date.fromisoformat(row["day"]), []).append(row["garmin_7day_avg_bpm"])
        values: dict[date, float] = {}
        for day, readings in by_day.items():
            numbers = [bpm for reading in readings if (bpm := buildup_rows.finite(reading)) is not None]
            if numbers:
                values[day] = statistics.median(numbers)
        return values

    monkeypatch.setattr(buildup_rows, "_day_values", seven_day_values)
    swapped = buildup_rows.resting_hr(rows, START, PEAK, rows_in_store=len(rows))
    print(f"  day column {honest['first']}  seven-day column {swapped['first']}")
    assert honest["first"] == {"bpm": 49, "days": 9, "unavailable": None}
    assert swapped["first"] == {"bpm": 56, "days": 9, "unavailable": None}


def test_ac7_two_watches_on_one_day_count_once_at_their_median() -> None:
    reply = buildup_rows.resting_hr(_first_window_rows(), START, PEAK, rows_in_store=11)
    print(f"  {reply}")
    # Day values 44 45 46 47 49 50 51 53 54: the median is 49. Two rows on day 0 would give 48.5.
    assert reply["first"] == {"bpm": 49, "days": 9, "unavailable": None}


def test_ac7_not_final_rows_are_excluded() -> None:
    rows = _first_window_rows()
    # A not-final row on a day of its own, and one beside the two-watch day.
    rows += [_row(START + timedelta(days=3), 30, state="not_final"), _row(START, 20, state="not_final")]
    reply = buildup_rows.resting_hr(rows, START, PEAK, rows_in_store=len(rows))
    print(f"  {reply}")
    assert reply["first"] == {"bpm": 49, "days": 9, "unavailable": None}


def test_ac7_six_days_is_too_few_days() -> None:
    rows = _first_window_rows()
    last_days = [PEAK - timedelta(days=offset) for offset in (0, 2, 4, 6, 9, 13)]
    rows += [_row(day, 45) for day in last_days]
    rows.append(_row(PEAK - timedelta(days=14), 45))  # outside the last window
    reply = buildup_rows.resting_hr(rows, START, PEAK, rows_in_store=len(rows))
    print(f"  {reply}")
    assert reply["last"] == {"bpm": None, "days": 6, "unavailable": "too_few_days"}
    # A seventh day is enough.
    rows.append(_row(PEAK - timedelta(days=11), 47))
    seven = buildup_rows.resting_hr(rows, START, PEAK, rows_in_store=len(rows))
    assert seven["last"] == {"bpm": 45, "days": 7, "unavailable": None}


def test_ac7_an_empty_store_is_no_rows() -> None:
    empty = buildup_rows.resting_hr([], START, PEAK, rows_in_store=0)
    print(f"  {empty}")
    no_rows = {"bpm": None, "days": 0, "unavailable": "no_rows"}
    assert empty == {"first": no_rows, "last": no_rows}
    # Rows in the store but none in a window: too few days, with 0.
    elsewhere = buildup_rows.resting_hr([_row(date(2020, 1, 1), 50)], START, PEAK, rows_in_store=1)
    assert elsewhere["first"] == {"bpm": None, "days": 0, "unavailable": "too_few_days"}


def test_a_resting_bpm_that_is_not_a_finite_number_is_no_value() -> None:
    """None, a bool, text, NaN and infinity in ``garmin_day_bpm`` are each no value for their day
    (the ``finite`` screen); seven days at 50 remain."""
    odd = [None, True, "50", float("nan"), float("inf")]
    rows = [_row(START + timedelta(days=n), bpm) for n, bpm in enumerate(odd)]
    rows += [_row(START + timedelta(days=len(odd) + n), 50) for n in range(7)]
    reply = buildup_rows.resting_hr(rows, START, PEAK, rows_in_store=len(rows))
    print(f"  {reply['first']}")
    assert reply["first"] == {"bpm": 50, "days": 7, "unavailable": None}


def test_the_end_medians_carry_no_float_noise_and_keep_a_midpoint() -> None:
    """The median of two 0.1 HR values (or two 0.001 EF values) is a float sum halved: 145.7 and
    146.1 give 145.89999999999998, and 1.301 and 1.302 give 1.3014999999999999. Each end's
    ``hr_bpm`` is served to 2 decimals and its ``ef`` to 4, so the noise goes and a true midpoint
    (145.25 from 145.2 and 145.3, 1.3015, 1.3895) stays."""
    figures = [(145.7, 1.301), (146.1, 1.302), (145.2, 1.389), (145.3, 1.390)]
    sessions = [_valued(f"m{n}", _monday(n) + timedelta(days=1), hr, ef) for n, (hr, ef) in enumerate(figures)]
    weeks = _weeks(sessions, _monday(0), _monday(3) + timedelta(days=6))
    assert [w["hr_at_reference_bpm"] for w in weeks] == [145.7, 146.1, 145.2, 145.3]
    cost = buildup_rows.cost_of_work(weeks, _monday(0), _monday(3) + timedelta(days=2))
    first, last = cost["first"], cost["last"]
    print(f"  first {first['hr_bpm']!r} {first['ef']!r}  last {last['hr_bpm']!r} {last['ef']!r}")
    assert (first["weeks"], last["weeks"]) == (2, 2)
    assert repr(first["hr_bpm"]) == "145.9" and repr(first["ef"]) == "1.3015"
    assert repr(last["hr_bpm"]) == "145.25" and repr(last["ef"]) == "1.3895"

# --- each window edge alone ------------------------------------------------------------------------
#
# The edge tests above put a decoy one day outside a window and the edge day inside it in one case,
# so a window shifted by one day trades the one for the other and the count is unchanged; and their
# two-watch day sits where its median and its larger reading give the same window median. These
# cases put each edge alone.


def test_the_last_window_ends_on_the_peak() -> None:
    """Seven days peak - 6 .. peak are seven days in the last window; shifted to peak - 14 ..
    peak - 1 it would hold six."""
    rows = [_row(PEAK - timedelta(days=n), 50) for n in range(7)]
    reply = buildup_rows.resting_hr(rows, START, PEAK, rows_in_store=len(rows))
    print(f"  {reply['last']}")
    assert reply["last"] == {"bpm": 50, "days": 7, "unavailable": None}


def test_a_two_watch_day_is_the_median_of_its_readings() -> None:
    """The two-watch day (48 and 52) is the middle of seven day values, so the window's median is
    that day's value: 50 as the median of its readings, 52 as the larger, 48 as the first."""
    values = [40, 41, 42, None, 60, 61, 62]
    rows = []
    for n, bpm in enumerate(values):
        day = START + timedelta(days=n)
        if bpm is None:
            rows += [_row(day, 48, serial=1), _row(day, 52, serial=2)]
        else:
            rows.append(_row(day, bpm))
    reply = buildup_rows.resting_hr(rows, START, PEAK, rows_in_store=len(rows))
    print(f"  {reply['first']}")
    assert reply["first"] == {"bpm": 50, "days": 7, "unavailable": None}


def test_a_run_without_load_on_the_start_day_is_counted() -> None:
    """The window is start .. peak inclusive at both ends; one uncounted run on the start day and
    one on the peak are two."""
    days = [_day(START + timedelta(days=n), 20.0 + n, 1 if n in (0, 10) else 0) for n in range(15)]
    fields = buildup_rows.load_fields(days, START, START + timedelta(days=10))
    print(f"  {fields}")
    assert fields["runs_without_load"] == 2


def test_an_even_window_serves_its_unrounded_median() -> None:
    """Eight day values 40 .. 47 have the median 43.5, served as it is."""
    rows = [_row(START + timedelta(days=n), 40 + n) for n in range(8)]
    reply = buildup_rows.resting_hr(rows, START, PEAK, rows_in_store=len(rows))
    print(f"  {reply['first']}")
    assert reply["first"] == {"bpm": 43.5, "days": 8, "unavailable": None}
