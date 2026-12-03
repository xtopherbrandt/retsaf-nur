"""The week and the range of the steady-stretch response signals (F037 AC6, AC7 and AC10's
counting; reference section 6 and the ``counts`` of section 8).

The expected values below were worked by hand from the reference, not read back from
``metrics.response_weeks``: each week runs Monday to Sunday of the run's local date, medians are
``statistics.median`` over the week's unrounded band minutes, and rounding (HR and decoupling to
0.1, EF to 0.001, Python's half-to-even ``round``) happens only in the reply.

Bodies are built by hand in the shape the per-run summary saves: ``rules_version``, ``status``,
``steady_minutes``, ``band_minutes``, ``band`` (one entry per band minute: ``minute``,
``gap_pace_s_km``, ``hr``, ``ef``), ``decoupling_pct``, ``decoupling_unavailable``. Held constant
unless a test says otherwise: every band minute at 300 s/km, steady minutes equal to band
minutes, and the zone UTC.
"""

from __future__ import annotations

import dataclasses
import math
import statistics
from datetime import date, datetime, timedelta
from types import MappingProxyType
from zoneinfo import ZoneInfo

import pytest
from runcoach_api.metrics import response_weeks as rw
from runcoach_api.metrics.response_weeks import (
    RangeError,
    RunThreshold,
    resolve_range,
    run_thresholds,
    weekly,
)
from runcoach_api.metrics.steady_response import TIED_FROM_FRACTION, TIED_TO_FRACTION, in_band, in_tied_band
from runcoach_api.metrics.riegel_b import POPULATION_B
from runcoach_api.metrics.threshold_pace import estimate

UTC = ZoneInfo("UTC")
VANCOUVER = ZoneInfo("America/Vancouver")
RULES = 1

# The AC6 week: Monday 2026-01-05 to Sunday 2026-01-11.
MON = date(2026, 1, 5)
SUN = date(2026, 1, 11)


def _band(hrs, efs=None):
    efs = efs if efs is not None else [1.3 + k / 1000 for k in range(len(hrs))]
    return [
        {"minute": 10.0 + k, "gap_pace_s_km": 300.0, "hr": float(hr), "ef": float(ef)}
        for k, (hr, ef) in enumerate(zip(hrs, efs, strict=True))
    ]


def _computed(
    hrs, efs=None, *, steady=None, rules_version=RULES, decoupling=None, unavailable="too_few_band_minutes"
):
    band = _band(hrs, efs)
    return {
        "rules_version": rules_version,
        "status": "computed",
        "steady_minutes": len(band) if steady is None else steady,
        "band_minutes": len(band),
        "band": band,
        "decoupling_pct": decoupling,
        "decoupling_unavailable": None if decoupling is not None else unavailable,
    }


def _status(status, rules_version=RULES):
    return {
        "rules_version": rules_version,
        "status": status,
        "steady_minutes": None,
        "band_minutes": None,
        "band": [],
        "decoupling_pct": None,
        "decoupling_unavailable": None,
    }


def _session(session_id, start_time, body):
    return {"session_id": session_id, "start_time": start_time, "body": body}


def _week(result, week_start):
    matches = [w for w in result["weeks"] if w["week_start"] == week_start.isoformat()]
    assert len(matches) == 1, result["weeks"]
    return matches[0]


# Monday run: 6 band minutes; Sunday run: 5. HRs and EFs distinct, so the median of all 11 is one
# value (the 6th smallest) and differs from the median of the two runs' own medians.
MON_HRS = [140, 141, 142, 143, 144, 145]
SUN_HRS = [150, 151, 152, 153, 154]
MON_EFS = [1.301, 1.302, 1.303, 1.304, 1.305, 1.306]
SUN_EFS = [1.401, 1.402, 1.403, 1.404, 1.405]


def _ac6_sessions():
    return [
        _session("mon", "2026-01-05T07:00:00+00:00", _computed(MON_HRS, MON_EFS)),
        _session("sun", "2026-01-11T18:00:00+00:00", _computed(SUN_HRS, SUN_EFS)),
    ]


# ---------------------------------------------------------------- AC6: the week


def test_ac6_two_runs_in_one_week_give_11_band_minutes_and_the_medians():
    result = weekly(_ac6_sessions(), UTC, MON, SUN, rules_version=RULES)
    assert [w["week_start"] for w in result["weeks"]] == ["2026-01-05"]
    week = result["weeks"][0]
    assert week["band_minutes"] == 11
    assert week["runs"] == 2
    assert week["steady_minutes"] == 11
    # The 6th of 11 sorted values: 140..145, 150..154 -> 145; EFs -> 1.306.
    assert week["hr_at_reference_bpm"] == 145.0
    assert week["ef"] == 1.306
    assert week["unavailable"] is None
    # Not the median of per-run medians (142.5 and 152 -> 147.25).
    assert week["hr_at_reference_bpm"] != round(statistics.median([142.5, 152.0]), 1)


def test_ac6_the_monday_run_alone_is_too_few_minutes():
    sessions = _ac6_sessions()[:1]
    week = weekly(sessions, UTC, MON, SUN, rules_version=RULES)["weeks"][0]
    assert week["band_minutes"] == 6
    assert week["runs"] == 1
    assert week["hr_at_reference_bpm"] is None
    assert week["ef"] is None
    assert week["unavailable"] == "too_few_minutes"


def test_a_week_of_exactly_10_band_minutes_has_values():
    hrs = [140, 141, 142, 143, 144, 150, 151, 152, 153, 154]
    efs = [1.30, 1.31, 1.32, 1.33, 1.34, 1.40, 1.41, 1.42, 1.43, 1.44]
    sessions = [
        _session("a", "2026-01-06T07:00:00+00:00", _computed(hrs[:5], efs[:5])),
        _session("b", "2026-01-08T07:00:00+00:00", _computed(hrs[5:], efs[5:])),
    ]
    week = weekly(sessions, UTC, MON, SUN, rules_version=RULES)["weeks"][0]
    assert week["band_minutes"] == 10
    # An even count: the mean of the two middle values (144, 150) and (1.34, 1.40).
    assert week["hr_at_reference_bpm"] == 147.0
    assert week["ef"] == 1.37
    assert week["unavailable"] is None


def test_a_week_of_9_band_minutes_is_too_few():
    sessions = [
        _session("a", "2026-01-06T07:00:00+00:00", _computed([140] * 4)),
        _session("b", "2026-01-08T07:00:00+00:00", _computed([150] * 5)),
    ]
    week = weekly(sessions, UTC, MON, SUN, rules_version=RULES)["weeks"][0]
    assert week["band_minutes"] == 9
    assert week["runs"] == 2
    assert week["hr_at_reference_bpm"] is None
    assert week["ef"] is None
    assert week["unavailable"] == "too_few_minutes"


def test_ac6_a_week_without_a_computed_run_is_no_runs():
    # Three weeks: the AC6 week, a week holding only a not_1hz run, and a week with no session.
    sessions = [*_ac6_sessions(), _session("smart", "2026-01-13T07:00:00+00:00", _status("not_1hz"))]
    result = weekly(sessions, UTC, MON, date(2026, 1, 25), rules_version=RULES)
    assert [w["week_start"] for w in result["weeks"]] == ["2026-01-05", "2026-01-12", "2026-01-19"]
    # The not_1hz week and the empty week say why they have no value.
    reasons = {
        date(2026, 1, 12): {"kind": "no_strap_1hz", "runs": 1},
        date(2026, 1, 19): {"kind": "no_running", "runs": 0},
    }
    for start, reason in reasons.items():
        week = _week(result, start)
        assert week == {
            "week_start": start.isoformat(),
            "band_minutes": 0,
            "runs": 0,
            "steady_minutes": 0,
            "hr_at_reference_bpm": None,
            "ef": None,
            "unavailable": "no_runs",
            "reason": reason,
            "tied": {
                "minutes": 0,
                "runs": 0,
                "threshold_from_s_km": None,
                "threshold_to_s_km": None,
                "threshold_confidence": None,
                "hr_bpm": None,
                "ef": None,
                "runs_by_threshold": {"tied": 0, "threshold_low": 0, "no_threshold": 0, "run_fill": 0},
                "unavailable": "no_runs",
            },
        }


def test_a_computed_run_with_no_band_minute_is_too_few_not_no_runs():
    sessions = [_session("a", "2026-01-06T07:00:00+00:00", _computed([], steady=7))]
    week = weekly(sessions, UTC, MON, SUN, rules_version=RULES)["weeks"][0]
    assert week["band_minutes"] == 0
    assert week["runs"] == 0  # runs with at least one band minute
    assert week["steady_minutes"] == 7
    assert week["unavailable"] == "too_few_minutes"


def test_ac6_from_on_a_wednesday_starts_that_monday():
    first, last = resolve_range(date(2026, 1, 7), date(2026, 1, 7), date(2026, 11, 18))
    assert (first, last) == (MON, SUN)
    result = weekly(_ac6_sessions(), UTC, first, last, rules_version=RULES)
    assert result["weeks"][0]["week_start"] == "2026-01-05"
    assert [r["session_id"] for r in result["runs"]] == ["mon", "sun"]


def test_a_sunday_from_starts_that_sundays_week():
    assert resolve_range(date(2026, 1, 11), None, date(2026, 1, 20)) == (MON, date(2026, 1, 25))
    assert resolve_range(date(2026, 1, 11), date(2026, 1, 11), date(2026, 11, 18)) == (MON, SUN)


def test_ac6_260_weeks_accepted_and_261_refused():
    first = date(2021, 1, 4)  # a Monday
    last_ok = date(2025, 12, 28)  # a Sunday, 260 weeks on
    assert (last_ok - first).days + 1 == 260 * 7
    assert resolve_range(first, last_ok, date(2026, 11, 18)) == (first, last_ok)
    # The same span by dates inside the end weeks.
    assert resolve_range(date(2021, 1, 10), date(2025, 12, 22), date(2026, 11, 18)) == (first, last_ok)
    with pytest.raises(RangeError) as caught:
        resolve_range(first, date(2025, 12, 29), date(2026, 11, 18))
    assert caught.value.param == "to"
    assert isinstance(caught.value, ValueError)
    # Only from, running through this week: 261 weeks is refused on from; 260 accepted.
    assert resolve_range(first, None, date(2025, 12, 28)) == (first, last_ok)
    with pytest.raises(RangeError) as caught:
        resolve_range(first, None, date(2025, 12, 29))
    assert caught.value.param == "from"


def test_ac6_to_before_from_is_refused():
    with pytest.raises(RangeError) as caught:
        resolve_range(date(2026, 1, 12), date(2026, 1, 11), date(2026, 11, 18))
    assert caught.value.param == "from"
    assert "before" in caught.value.message
    # Inside one week, to before from still snaps to the same week: refused all the same.
    with pytest.raises(RangeError) as caught:
        resolve_range(date(2026, 1, 9), date(2026, 1, 6), date(2026, 11, 18))
    assert caught.value.param == "from"
    # from equal to to is one week.
    assert resolve_range(date(2026, 1, 6), date(2026, 1, 6), date(2026, 11, 18)) == (MON, SUN)


# ---------------------------------------------------------------- AC7: the local week


def test_ac7_a_vancouver_sunday_evening_run_counts_in_the_week_before():
    # 06:30 UTC Monday 2026-01-05 is 22:30 PST Sunday 2026-01-04: the week of 2025-12-29.
    sessions = [_session("pst", "2026-01-05T06:30:00+00:00", _computed([140] * 10))]
    result = weekly(sessions, VANCOUVER, date(2025, 12, 29), SUN, rules_version=RULES)
    assert _week(result, date(2025, 12, 29))["band_minutes"] == 10
    assert _week(result, MON)["band_minutes"] == 0
    assert result["runs"][0]["local_date"] == "2026-01-04"
    # The same instant under UTC is in the later week.
    utc = weekly(sessions, UTC, date(2025, 12, 29), SUN, rules_version=RULES)
    assert _week(utc, MON)["band_minutes"] == 10
    # PDT: 06:30 UTC Monday 2026-07-06 is 23:30 Sunday 2026-07-05 locally.
    summer = [_session("pdt", "2026-07-06T06:30:00+00:00", _computed([140] * 10))]
    result = weekly(summer, VANCOUVER, date(2026, 6, 29), date(2026, 7, 12), rules_version=RULES)
    assert _week(result, date(2026, 6, 29))["band_minutes"] == 10
    assert _week(result, date(2026, 7, 6))["band_minutes"] == 0
    # Local midnight Monday (07:00 UTC in PDT) opens the new week.
    midnight = [_session("mid", "2026-07-06T07:00:00+00:00", _computed([140] * 10))]
    result = weekly(midnight, VANCOUVER, date(2026, 6, 29), date(2026, 7, 12), rules_version=RULES)
    assert _week(result, date(2026, 7, 6))["band_minutes"] == 10
    assert result["runs"][0]["local_date"] == "2026-07-06"


def test_an_offset_start_time_is_bucketed_by_its_instant():
    # 23:30 at -08:00 on Sunday is 07:30 UTC Monday: UTC buckets it into the Monday week.
    sessions = [_session("off", "2026-01-04T23:30:00-08:00", _computed([140] * 10))]
    result = weekly(sessions, UTC, date(2025, 12, 29), SUN, rules_version=RULES)
    assert _week(result, MON)["band_minutes"] == 10
    assert result["runs"][0]["local_date"] == "2026-01-05"


def test_a_naive_start_time_is_refused_naming_the_session():
    sessions = [_session("naive-1", "2026-01-06T07:00:00", _computed([140] * 10))]
    with pytest.raises(ValueError, match="naive-1"):
        weekly(sessions, UTC, MON, SUN, rules_version=RULES)


def test_a_start_time_off_the_calendar_is_outside_every_range():
    # Converting to UTC overflows past 9999-12-31: no local date, so never in range, never counted.
    sessions = [_session("far", "9999-12-31T23:00:00-05:00", None), *_ac6_sessions()]
    result = weekly(sessions, UTC, MON, SUN, rules_version=RULES)
    assert result["counts"]["not_saved"] == 0
    assert result["counts"]["computed"] == 2


# ---------------------------------------------------------------- the range


def test_the_default_range_is_26_weeks_ending_this_local_week():
    first, last = resolve_range(None, None, date(2026, 11, 18))  # a Wednesday
    assert last == date(2026, 11, 22)
    assert first == date(2026, 5, 25)
    assert (last - first).days + 1 == 26 * 7
    assert first.weekday() == 0 and last.weekday() == 6
    result = weekly([], UTC, first, last, rules_version=RULES)
    assert len(result["weeks"]) == 26
    assert result["weeks"][0]["week_start"] == "2026-05-25"
    assert result["weeks"][-1]["week_start"] == "2026-11-16"


def test_only_from_runs_through_this_week():
    assert resolve_range(date(2026, 10, 1), None, date(2026, 11, 18)) == (
        date(2026, 9, 28),
        date(2026, 11, 22),
    )
    # from in this very week: one week.
    assert resolve_range(date(2026, 11, 22), None, date(2026, 11, 16)) == (
        date(2026, 11, 16),
        date(2026, 11, 22),
    )
    # from after this week: the range would end before it starts.
    with pytest.raises(RangeError) as caught:
        resolve_range(date(2026, 11, 23), None, date(2026, 11, 18))
    assert caught.value.param == "from"


def test_only_to_gives_the_26_weeks_ending_at_its_week():
    first, last = resolve_range(None, date(2026, 3, 4), date(2026, 11, 18))
    assert last == date(2026, 3, 8)
    assert first == date(2025, 9, 8)
    assert (last - first).days + 1 == 26 * 7
    # A to after today is not clipped to today.
    assert resolve_range(None, date(2027, 1, 1), date(2026, 11, 18))[1] == date(2027, 1, 3)


def test_a_range_off_the_calendar_is_refused():
    with pytest.raises(RangeError) as caught:
        resolve_range(None, date(1, 1, 3), date(2026, 11, 18))
    assert caught.value.param == "to"
    with pytest.raises(RangeError) as caught:
        resolve_range(date(9999, 12, 30), date(9999, 12, 31), date(2026, 11, 18))
    assert caught.value.param == "to"


def test_weekly_refuses_bounds_that_are_not_whole_weeks():
    with pytest.raises(ValueError):
        weekly([], UTC, date(2026, 1, 6), SUN, rules_version=RULES)
    with pytest.raises(ValueError):
        weekly([], UTC, MON, date(2026, 1, 10), rules_version=RULES)
    with pytest.raises(ValueError):
        weekly([], UTC, date(2026, 1, 12), SUN, rules_version=RULES)


# ---------------------------------------------------------------- AC10: the counts


def test_ac10_counts_computed_not_1hz_not_saved_and_older_rules():
    sessions = [
        _session("now", "2026-01-05T07:00:00+00:00", _computed([140] * 6)),
        _session("smart", "2026-01-06T07:00:00+00:00", _status("not_1hz")),
        _session("none", "2026-01-07T07:00:00+00:00", None),
        _session("old", "2026-01-08T07:00:00+00:00", _computed([150] * 5, rules_version=0)),
        # Outside the range (the week before, and the week after): not counted.
        _session("before", "2026-01-04T23:59:59+00:00", None),
        _session("after", "2026-01-12T00:00:00+00:00", _status("not_chest_strap")),
    ]
    result = weekly(sessions, UTC, MON, SUN, rules_version=RULES)
    assert result["counts"] == {
        "computed": 2,
        "not_1hz": 1,
        "not_chest_strap": 0,
        "no_segments": 0,
        "not_saved": 1,
        "older_rules": 1,
    }


def test_an_older_rules_row_is_still_served_under_its_status():
    sessions = [
        _session("old", "2026-01-06T07:00:00+00:00", _computed([150] * 10, rules_version=0)),
        _session("old-strap", "2026-01-07T07:00:00+00:00", _status("not_chest_strap", rules_version=0)),
    ]
    result = weekly(sessions, UTC, MON, SUN, rules_version=RULES)
    week = result["weeks"][0]
    assert week["band_minutes"] == 10
    assert week["hr_at_reference_bpm"] == 150.0
    assert [r["session_id"] for r in result["runs"]] == ["old"]
    assert result["counts"]["computed"] == 1
    assert result["counts"]["not_chest_strap"] == 1
    assert result["counts"]["older_rules"] == 2


def test_every_status_is_counted_under_its_own_key():
    sessions = [
        _session("a", "2026-01-05T07:00:00+00:00", _status("not_1hz")),
        _session("b", "2026-01-06T07:00:00+00:00", _status("not_chest_strap")),
        _session("c", "2026-01-07T07:00:00+00:00", _status("no_segments")),
        _session("d", "2026-01-08T07:00:00+00:00", _computed([])),
    ]
    counts = weekly(sessions, UTC, MON, SUN, rules_version=RULES)["counts"]
    assert counts == {
        "computed": 1,
        "not_1hz": 1,
        "not_chest_strap": 1,
        "no_segments": 1,
        "not_saved": 0,
        "older_rules": 0,
    }


def test_an_unknown_status_is_refused_naming_the_session():
    sessions = [_session("odd-1", "2026-01-05T07:00:00+00:00", _status("mystery"))]
    with pytest.raises(ValueError, match="odd-1"):
        weekly(sessions, UTC, MON, SUN, rules_version=RULES)


def test_a_body_whose_band_disagrees_with_its_count_is_refused():
    body = _computed([140] * 3)
    body["band_minutes"] = 4
    with pytest.raises(ValueError, match="bad-1"):
        weekly([_session("bad-1", "2026-01-05T07:00:00+00:00", body)], UTC, MON, SUN, rules_version=RULES)


# ---------------------------------------------------------------- the runs and the reply


def test_runs_lists_computed_runs_with_band_minutes():
    sessions = [
        _session("late", "2026-01-09T07:00:00+00:00", _computed([140] * 22, steady=30, decoupling=4.987654)),
        _session("early", "2026-01-05T07:00:00+00:00", _computed([140] * 3, steady=8)),
        _session("zero", "2026-01-06T07:00:00+00:00", _computed([], steady=5)),
        _session("smart", "2026-01-07T07:00:00+00:00", _status("not_1hz")),
        _session("none", "2026-01-08T07:00:00+00:00", None),
    ]
    result = weekly(sessions, UTC, MON, SUN, rules_version=RULES)
    assert result["runs"] == [
        {
            "session_id": "early",
            "local_date": "2026-01-05",
            "steady_minutes": 8,
            "band_minutes": 3,
            "decoupling_pct": None,
            "decoupling_unavailable": "too_few_band_minutes",
            "threshold_s_km": None,
            "threshold_confidence": None,
            "tied_minutes": None,
        },
        {
            "session_id": "late",
            "local_date": "2026-01-09",
            "steady_minutes": 30,
            "band_minutes": 22,
            "decoupling_pct": 5.0,
            "decoupling_unavailable": None,
            "threshold_s_km": None,
            "threshold_confidence": None,
            "tied_minutes": None,
        },
    ]
    assert result["weeks"][0]["steady_minutes"] == 43
    assert result["weeks"][0]["runs"] == 2


def test_the_reply_rounds_half_to_even():
    # Every value below is exact in binary, so the tie is a true tie: half-to-even goes down,
    # half-up would go up.
    hrs = [150.25] * 10
    efs = [1.0625] * 10
    sessions = [_session("tie", "2026-01-05T07:00:00+00:00", _computed(hrs, efs, decoupling=2.25))]
    result = weekly(sessions, UTC, MON, SUN, rules_version=RULES)
    week = result["weeks"][0]
    assert week["hr_at_reference_bpm"] == 150.2
    assert week["ef"] == 1.062
    assert result["runs"][0]["decoupling_pct"] == 2.2


def test_the_medians_read_the_unrounded_minutes():
    # Ten minutes: five at 150.26 and five at 150.36 HR. The unrounded median is 150.31 -> 150.3;
    # rounding each minute first (150.3, 150.4) would give 150.35 -> 150.4. EF likewise: 1.2006 and
    # 1.2016 give 1.2011 -> 1.201 unrounded, 1.2015 -> 1.202 rounded first.
    hrs = [150.26] * 5 + [150.36] * 5
    efs = [1.2006] * 5 + [1.2016] * 5
    sessions = [_session("u", "2026-01-05T07:00:00+00:00", _computed(hrs, efs))]
    week = weekly(sessions, UTC, MON, SUN, rules_version=RULES)["weeks"][0]
    assert week["hr_at_reference_bpm"] == 150.3
    assert week["ef"] == 1.201
    # The guard: rounding first really does give other values for these minutes.
    assert round(statistics.median([round(h, 1) for h in hrs]), 1) == 150.4
    assert round(statistics.median([round(e, 3) for e in efs]), 3) == 1.202


def test_one_week_range_and_an_empty_input():
    result = weekly([], UTC, MON, SUN, rules_version=RULES)
    assert len(result["weeks"]) == 1
    assert result["weeks"][0]["unavailable"] == "no_runs"
    assert result["runs"] == []
    assert set(result["counts"].values()) == {0}


def test_the_module_reads_no_clock_and_no_store():
    import ast

    with open(rw.__file__, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
    for name in imported:
        assert not name.startswith(
            ("sqlite3", "fastapi", "runcoach_api.db", "runcoach_api.config", "time")
        ), name
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not called & {"today", "now", "utcnow", "time"}, called


def test_runs_are_served_oldest_first_when_their_ids_sort_the_other_way():
    """Real session ids are hashes, so their order is not the date order: here the older run has
    the larger id, and ``runs`` must still be oldest first (the contract's ``ResponseRun`` order)."""
    sessions = [
        _session("a-newer", "2026-01-09T07:00:00+00:00", _computed([140] * 3, steady=3)),
        _session("z-older", "2026-01-06T07:00:00+00:00", _computed([140] * 4, steady=4)),
    ]
    result = weekly(sessions, UTC, MON, SUN, rules_version=RULES)
    order = [(run["local_date"], run["session_id"]) for run in result["runs"]]
    print(f"[slice compared] runs={order}")
    assert order == [("2026-01-06", "z-older"), ("2026-01-09", "a-newer")]


# ---------------------------------------------------------------- F038: the threshold-tied band
#
# F038 reference sections 2 to 4. Week and band rules are driven through a hand-built
# ``thresholds`` map, so ``T`` is exact (264 / 0.88 == 300.0 and 264 / 0.80 == 330.0 in floats).
# These tests pass ``rules_version=V2`` with bodies at 1 and 2, so the rules are tested at the
# call's argument, not at the module constant. Held constant unless a test says otherwise: the
# zone UTC, the AC6 week, and every steady minute's ``ef`` distinct from its ``hr``.

V2 = 2
T264 = 264.0
NO_FILL = {"tied": 0, "threshold_low": 0, "no_threshold": 0, "run_fill": 0}


def _steady(paces, hrs, efs=None):
    efs = efs if efs is not None else [1.2 + k / 1000 for k in range(len(paces))]
    return [
        {"minute": 10.0 + k, "gap_pace_s_km": float(p), "hr": float(hr), "ef": float(ef)}
        for k, (p, hr, ef) in enumerate(zip(paces, hrs, efs, strict=True))
    ]


def _v2(paces, hrs=None, efs=None, *, rules_version=V2):
    """A computed body as the writer saves it on the current rules: ``steady`` every steady minute,
    ``band`` its subset in the fixed band (the writer's own filter)."""
    hrs = hrs if hrs is not None else [140.0 + k for k in range(len(paces))]
    steady = _steady(paces, hrs, efs)
    band = [dict(m) for m in steady if in_band(m["gap_pace_s_km"])]
    return {
        "rules_version": rules_version,
        "status": "computed",
        "steady_minutes": len(steady),
        "band_minutes": len(band),
        "steady": steady,
        "band": band,
        "decoupling_pct": None,
        "decoupling_unavailable": "too_few_band_minutes",
    }


def _tied(t=T264, confidence="high"):
    return RunThreshold("tied", t, confidence)


def _run(result, session_id):
    matches = [r for r in result["runs"] if r["session_id"] == session_id]
    assert len(matches) == 1, result["runs"]
    return matches[0]


# -- run_thresholds (AC2): plain rows in the shape the threshold reader hands over

AC2_START = datetime(2026, 1, 5, 7, 0, tzinfo=UTC)
US = timedelta(microseconds=1)
#: A fitted b the route would trust (F043 reference section 6): every call below converts with it.
B = 1.0391


def _race_row(session_id, start, pace, duration=1200):
    return {
        "session_id": session_id,
        "start_time": start.isoformat(),
        "sport": "running",
        "activity_tag": "race",
        "kind": "race",
        "timer_time_s": duration,
        "duration_s": duration,
        "quality_flags": [],
        "gap_avg_pace_s_per_km": pace,
        "gap_coverage": 1.0,
        "gps_degraded_fraction": 0.0,
    }


def _two_races():
    return [
        _race_row("r1", AC2_START - timedelta(days=20), 260.0),
        _race_row("r2", AC2_START - timedelta(days=10), 262.0),
    ]


def test_f038_ac2_the_threshold_is_the_estimate_at_start_less_1_us():
    # A race ending its start exactly 1 us before the run is inside the run's threshold.
    rows = [*_two_races(), _race_row("r3", AC2_START - US, 240.0)]
    sessions = [_session("run", AC2_START.isoformat(), _v2([300.0]))]
    entry = run_thresholds(sessions, rows, B, rules_version=V2)["run"]
    expected = estimate(rows, AC2_START - US, B)
    without_r3 = estimate(rows, AC2_START - 2 * US, B)
    print(
        f"[slice compared] T={entry.threshold_s_km!r} expected={expected.value!r} without_r3={without_r3.value!r}"
    )
    assert entry == RunThreshold("tied", expected.value, expected.confidence)
    assert entry.threshold_s_km != without_r3.value


def test_run_thresholds_converts_every_race_with_the_b_it_is_given():
    # 1200 s races: their 60-minute pace depends on b, so a run's threshold moves with it.
    rows = _two_races()
    sessions = [_session("run", AC2_START.isoformat(), _v2([300.0]))]
    fitted = run_thresholds(sessions, rows, B, rules_version=V2)["run"]
    population = run_thresholds(sessions, rows, POPULATION_B, rules_version=V2)["run"]
    print(f"[slice compared] b={B}: {fitted.threshold_s_km!r}; b={POPULATION_B}: {population.threshold_s_km!r}")
    assert fitted.threshold_s_km == estimate(rows, AC2_START - US, B).value
    assert population.threshold_s_km == estimate(rows, AC2_START - US, POPULATION_B).value
    assert fitted.threshold_s_km < population.threshold_s_km


def test_f038_ac2_a_qualifying_race_is_not_in_its_own_threshold():
    rows = [*_two_races(), _race_row("run", AC2_START, 240.0)]
    sessions = [_session("run", AC2_START.isoformat(), _v2([300.0]))]
    entry = run_thresholds(sessions, rows, B, rules_version=V2)["run"]
    before = estimate(rows, AC2_START - US, B)
    with_itself = estimate(rows, AC2_START, B)
    print(
        f"[slice compared] T={entry.threshold_s_km!r} before={before.value!r} with_itself={with_itself.value!r}"
    )
    assert [e.session_id for e in before.efforts] == ["r1", "r2"]
    assert entry.threshold_s_km == before.value
    assert entry.confidence == before.confidence == "medium"
    assert entry.status == "tied"
    assert entry.threshold_s_km != with_itself.value


def test_f038_ac2_a_non_finite_estimate_is_no_threshold():
    # Real rows, no patch: a finite but absurd GAP pace overflows the interval's slow end, so the
    # estimate carries a finite value with an infinite interval_high (as GET /state's
    # estimate_not_finite judges it). A 60-minute race, so its 60-minute pace is the pace run (a
    # shorter one converts slower, past float range, and is excluded).
    rows = [_race_row("huge", AC2_START - timedelta(days=1), 1.75e308, duration=3600)]
    result = estimate(rows, AC2_START - US, B)
    assert math.isfinite(result.value) and not math.isfinite(result.interval_high)
    sessions = [_session("run", AC2_START.isoformat(), _v2([300.0]))]
    entry = run_thresholds(sessions, rows, B, rules_version=V2)["run"]
    assert entry == RunThreshold("no_threshold", None, None)


def test_run_thresholds_a_non_finite_error_alone_is_no_threshold(monkeypatch):
    # Real rows cannot give a non-finite error with a finite interval (error is sqrt(P) and the
    # interval's ends are z sqrt(P) from x), so the seam is patched: the real two-race estimate
    # with only its error replaced.
    real = estimate(_two_races(), AC2_START - US, B)
    assert real.confidence == "medium"
    for bad in (math.inf, math.nan):
        patched = dataclasses.replace(real, error=bad)
        monkeypatch.setattr(rw.threshold_pace, "estimate", lambda rows, as_of, b, p=patched: p)
        sessions = [_session("run", AC2_START.isoformat(), _v2([300.0]))]
        entry = run_thresholds(sessions, _two_races(), B, rules_version=V2)["run"]
        print(f"[slice compared] error={bad!r} value={patched.value!r} entry={entry}")
        assert all(math.isfinite(n) for n in (patched.value, patched.interval_low, patched.interval_high))
        assert entry == RunThreshold("no_threshold", None, None)


def test_run_thresholds_low_keeps_the_value_and_none_has_none():
    sessions = [
        _session("late", (AC2_START + timedelta(days=60)).isoformat(), _v2([300.0])),
        _session("first", (AC2_START - timedelta(days=30)).isoformat(), _v2([300.0])),
    ]
    entries = run_thresholds(sessions, _two_races(), B, rules_version=V2)
    low = estimate(_two_races(), AC2_START + timedelta(days=60) - US, B)
    assert low.confidence == "low"
    assert entries["late"] == RunThreshold("threshold_low", low.value, "low")
    assert entries["first"] == RunThreshold("no_threshold", None, None)


def test_run_thresholds_skips_older_rules_and_non_computed_rows():
    sessions = [
        _session("v1", AC2_START.isoformat(), _computed([140] * 3)),
        _session("smart", AC2_START.isoformat(), _status("not_1hz", rules_version=V2)),
        _session("none", AC2_START.isoformat(), None),
        _session("now", AC2_START.isoformat(), _v2([300.0])),
    ]
    assert set(run_thresholds(sessions, _two_races(), B, rules_version=V2)) == {"now"}


def test_run_thresholds_refuses_a_naive_start_time():
    sessions = [_session("naive", "2026-01-05T07:00:00", _v2([300.0]))]
    with pytest.raises(ValueError, match="naive"):
        run_thresholds(sessions, _two_races(), B, rules_version=V2)


def test_run_thresholds_lets_an_estimate_error_propagate():
    rows = [{**_race_row("bad", AC2_START - timedelta(days=1), 260.0), "start_time": "2026-01-04T07:00:00"}]
    sessions = [_session("run", AC2_START.isoformat(), _v2([300.0]))]
    with pytest.raises(ValueError, match="bad"):
        run_thresholds(sessions, rows, B, rules_version=V2)


# -- the band (AC3)


def test_f038_ac3_band_edges_at_t_264():
    assert T264 / TIED_TO_FRACTION == 300.0 and T264 / TIED_FROM_FRACTION == 330.0
    assert in_tied_band(300.0, T264)
    assert in_tied_band(329.99, T264)
    assert not in_tied_band(330.0, T264)
    assert not in_tied_band(299.99, T264)
    sessions = [_session("run", "2026-01-06T07:00:00+00:00", _v2([299.99, 300.0, 329.99, 330.0]))]
    result = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"run": _tied()})
    print(f"[slice compared] tied_minutes={_run(result, 'run')['tied_minutes']}")
    assert _run(result, "run")["tied_minutes"] == 2
    assert result["weeks"][0]["tied"]["minutes"] == 2


# -- the week (AC4 to AC7)


def test_f038_ac4_medium_serves_low_is_threshold_low_none_is_no_threshold():
    paces = [305.0] * 10
    sessions = [
        _session("medium", "2026-01-06T07:00:00+00:00", _v2(paces)),
        _session("low", "2026-01-13T07:00:00+00:00", _v2(paces)),
        _session("none", "2026-01-20T07:00:00+00:00", _v2(paces)),
    ]
    thresholds = {
        "medium": RunThreshold("tied", T264, "medium"),
        "low": RunThreshold("threshold_low", T264, "low"),
        "none": RunThreshold("no_threshold", None, None),
    }
    result = weekly(sessions, UTC, MON, date(2026, 1, 25), rules_version=V2, thresholds=thresholds)
    medium, low, none = result["weeks"]
    assert medium["tied"]["hr_bpm"] == 144.5
    assert medium["tied"]["ef"] == round(statistics.median(1.2 + k / 1000 for k in range(10)), 3)
    assert medium["tied"]["unavailable"] is None
    assert medium["tied"]["threshold_confidence"] == "medium"
    assert low["tied"]["unavailable"] == "threshold_low" and low["tied"]["hr_bpm"] is None
    assert low["tied"]["minutes"] == 0
    assert low["tied"]["runs_by_threshold"] == {**NO_FILL, "threshold_low": 1}
    assert none["tied"]["unavailable"] == "no_threshold" and none["tied"]["ef"] is None
    fixed = [{k: v for k, v in w.items() if k not in ("week_start", "tied")} for w in result["weeks"]]
    assert fixed[0] == fixed[1] == fixed[2]
    assert fixed[0]["hr_at_reference_bpm"] == 144.5
    assert _run(result, "low")["threshold_s_km"] == T264
    assert _run(result, "low")["threshold_confidence"] == "low"
    assert _run(result, "low")["tied_minutes"] is None
    assert [_run(result, "none")[k] for k in ("threshold_s_km", "threshold_confidence", "tied_minutes")] == [
        None,
        None,
        None,
    ]
    # An absent entry reads as no_threshold too.
    absent = weekly(sessions[2:], UTC, date(2026, 1, 19), date(2026, 1, 25), rules_version=V2)
    assert absent["weeks"][0]["tied"]["unavailable"] == "no_threshold"


def test_f038_ac5_ten_tied_minutes_serve_nine_are_too_few():
    # Week 1: 6 + 4 tied minutes (HR 150..155 and 160..163); week 2: 5 + 4.
    def run(n, hr0):
        return _v2([310.0] * n, [hr0 + k for k in range(n)], [1.1 + (hr0 + k) / 10000 for k in range(n)])

    sessions = [
        _session("a", "2026-01-05T07:00:00+00:00", run(6, 150)),
        _session("b", "2026-01-09T07:00:00+00:00", run(4, 160)),
        _session("c", "2026-01-12T07:00:00+00:00", run(5, 150)),
        _session("d", "2026-01-16T07:00:00+00:00", run(4, 160)),
    ]
    thresholds = {sid: _tied() for sid in "abcd"}
    result = weekly(sessions, UTC, MON, date(2026, 1, 18), rules_version=V2, thresholds=thresholds)
    ten, nine = (w["tied"] for w in result["weeks"])
    hrs = [150, 151, 152, 153, 154, 155, 160, 161, 162, 163]
    print(f"[slice compared] ten={ten} nine={nine}")
    assert ten["minutes"] == 10 and ten["runs"] == 2
    assert ten["hr_bpm"] == round(statistics.median(hrs), 1) == 154.5
    assert ten["ef"] == round(statistics.median([1.1 + h / 10000 for h in hrs]), 3)
    assert ten["unavailable"] is None
    assert ten["threshold_from_s_km"] == ten["threshold_to_s_km"] == T264
    assert ten["runs_by_threshold"] == {**NO_FILL, "tied": 2}
    assert nine["minutes"] == 9 and nine["runs"] == 2
    assert nine["hr_bpm"] is None and nine["ef"] is None
    assert nine["unavailable"] == "too_few_minutes"


def test_the_tied_week_rounds_the_unrounded_medians_hr_to_a_tenth_and_ef_to_a_thousandth():
    # Every other tied fixture gives whole-number HR, whose median rounds the same to 0.1 or 0.01.
    # Here the ten tied minutes carry HR with two decimals, so the two roundings differ.
    hrs = [150.37, 150.41, 150.12, 151.93, 149.88, 150.26, 150.33, 150.74, 150.29, 150.81]
    efs = [1.23456, 1.23511, 1.22987, 1.24102, 1.23333, 1.23077, 1.23999, 1.23401, 1.23612, 1.23188]
    sessions = [_session("r1", "2026-01-06T07:00:00+00:00", _v2([305.0] * 10, hrs, efs))]
    result = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"r1": _tied()})
    tied = result["weeks"][0]["tied"]
    hr_median, ef_median = statistics.median(hrs), statistics.median(efs)
    print(f"[slice compared] minutes={tied['minutes']} hr={tied['hr_bpm']} (median {hr_median}) "
          f"ef={tied['ef']} (median {ef_median})")
    assert tied["minutes"] == 10
    assert round(hr_median, 2) != round(hr_median, 1)  # the fixture tells the two roundings apart
    assert round(ef_median, 4) != round(ef_median, 3)
    assert tied["hr_bpm"] == round(hr_median, 1) == 150.4
    assert tied["ef"] == round(ef_median, 3)


def test_f038_ac6_each_run_is_judged_on_its_own_band():
    # T 243: 276.14-303.75; T 264: 300.0-330.0. 290 is in the first only, 320 in the second only.
    sessions = [
        _session("t243", "2026-01-06T07:00:00+00:00", _v2([290.0, 320.0])),
        _session("t264", "2026-01-08T07:00:00+00:00", _v2([290.0, 320.0])),
    ]
    thresholds = {"t243": _tied(243.0), "t264": _tied(264.0)}
    result = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds=thresholds)
    tied = result["weeks"][0]["tied"]
    assert _run(result, "t243")["tied_minutes"] == 1
    assert _run(result, "t264")["tied_minutes"] == 1
    assert tied["minutes"] == 2 and tied["runs"] == 2
    assert (tied["threshold_from_s_km"], tied["threshold_to_s_km"]) == (243.0, 264.0)
    # Judged on one week-wide band instead (T 243), 320 would be out and the minutes 2 at 290.
    assert in_tied_band(320.0, 264.0) and not in_tied_band(320.0, 243.0)


def test_f038_ac6_a_tied_run_without_a_tied_minute_is_outside_the_range():
    # T 230: 261.36-287.5; its run's 300 s/km minute is not tied (it is in the fixed band).
    sessions = [
        _session("t243", "2026-01-06T07:00:00+00:00", _v2([290.0, 320.0])),
        _session("t264", "2026-01-08T07:00:00+00:00", _v2([290.0, 320.0])),
        _session("t230", "2026-01-09T07:00:00+00:00", _v2([300.0])),
    ]
    thresholds = {"t243": _tied(243.0), "t264": _tied(264.0), "t230": _tied(230.0)}
    result = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds=thresholds)
    tied = result["weeks"][0]["tied"]
    assert (tied["threshold_from_s_km"], tied["threshold_to_s_km"]) == (243.0, 264.0)
    assert tied["runs"] == 2
    assert tied["runs_by_threshold"] == {**NO_FILL, "tied": 3}
    assert _run(result, "t230")["tied_minutes"] == 0
    assert _run(result, "t230")["threshold_s_km"] == 230.0


def test_f038_ac7_a_v1_row_waits_for_the_fill():
    sessions = [
        _session("v1", "2026-01-05T07:00:00+00:00", _computed([140] * 4, rules_version=1)),
        _session("v1-smart", "2026-01-06T07:00:00+00:00", _status("not_1hz", rules_version=1)),
        _session("now", "2026-01-07T07:00:00+00:00", _v2([305.0] * 5)),
    ]
    before = weekly(sessions, UTC, MON, SUN, rules_version=1)
    result = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"now": _tied()})
    week = result["weeks"][0]
    assert week["tied"]["unavailable"] == "run_fill"
    assert week["tied"]["runs_by_threshold"] == {**NO_FILL, "tied": 1, "run_fill": 1}
    assert week["tied"]["minutes"] == 5
    assert [_run(result, "v1")[k] for k in ("threshold_s_km", "threshold_confidence", "tied_minutes")] == [
        None,
        None,
        None,
    ]
    # The fixed values are served as before.
    fixed = {k: v for k, v in week.items() if k != "tied"}
    assert fixed == {k: v for k, v in before["weeks"][0].items() if k != "tied"}
    assert fixed["band_minutes"] == 9


def test_run_fill_is_named_before_no_threshold():
    # Under 10 tied minutes, no tied and no threshold_low run: a v1 run and a run with no
    # threshold. Both run_fill and no_threshold hold; run_fill comes first.
    sessions = [
        _session("v1", "2026-01-05T07:00:00+00:00", _computed([140] * 4, rules_version=1)),
        _session("none", "2026-01-07T07:00:00+00:00", _v2([305.0] * 5)),
    ]
    thresholds = {"none": RunThreshold("no_threshold", None, None)}
    result = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds=thresholds)
    tied = result["weeks"][0]["tied"]
    print(f"[slice compared] tied={tied}")
    assert tied["runs_by_threshold"] == {**NO_FILL, "no_threshold": 1, "run_fill": 1}
    assert tied["minutes"] == 0
    assert tied["unavailable"] == "run_fill"


def test_f038_ac7_ten_or_more_tied_minutes_serve_beside_run_fill():
    sessions = [
        _session("v1", "2026-01-05T07:00:00+00:00", _computed([140] * 4, rules_version=1)),
        _session("now", "2026-01-07T07:00:00+00:00", _v2([305.0] * 12)),
    ]
    result = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"now": _tied()})
    tied = result["weeks"][0]["tied"]
    assert tied["minutes"] == 12
    assert tied["unavailable"] is None
    assert tied["hr_bpm"] == 145.5 and tied["ef"] == round(
        statistics.median(1.2 + k / 1000 for k in range(12)), 3
    )
    assert tied["runs_by_threshold"]["run_fill"] == 1


def test_f038_threshold_confidence_is_the_lowest_of_the_counted_runs():
    def week(entries):
        sessions = [
            _session(sid, f"2026-01-0{6 + k}T07:00:00+00:00", _v2(paces))
            for k, (sid, paces) in enumerate((("x", [305.0] * 3), ("y", entries[1][1])))
        ]
        thresholds = {"x": entries[0][0], "y": entries[1][0]}
        return weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds=thresholds)["weeks"][0]["tied"]

    both = week(((_tied(250.0, "high"), None), (_tied(264.0, "medium"), [305.0] * 3)))
    assert both["threshold_confidence"] == "medium"
    same_t = week(((_tied(264.0, "high"), None), (_tied(264.0, "medium"), [305.0] * 3)))
    assert same_t["threshold_confidence"] == "medium"
    # The medium run has no tied minute (250 s/km is faster than 264/0.88), so runs does not count it.
    uncounted = week(((_tied(264.0, "high"), None), (_tied(264.0, "medium"), [250.0] * 3)))
    assert uncounted["runs"] == 1 and uncounted["threshold_confidence"] == "high"
    none_counted = week(((_tied(200.0, "high"), None), (_tied(200.0, "medium"), [305.0] * 3)))
    assert none_counted["runs"] == 0 and none_counted["threshold_confidence"] is None
    assert none_counted["threshold_from_s_km"] is None and none_counted["threshold_to_s_km"] is None
    assert none_counted["unavailable"] == "too_few_minutes"


def test_f038_an_unreadable_threshold_marks_every_week():
    sessions = [
        _session("now", "2026-01-07T07:00:00+00:00", _v2([305.0] * 15)),
        # A current-rules body with no steady list: never read while the threshold is unreadable.
        _session("bare", "2026-01-08T07:00:00+00:00", {**_v2([305.0] * 2), "steady": None}),
    ]
    readable = weekly(
        sessions[:1], UTC, MON, date(2026, 1, 18), rules_version=V2, thresholds={"now": _tied()}
    )
    result = weekly(
        sessions,
        UTC,
        MON,
        date(2026, 1, 18),
        rules_version=V2,
        thresholds={"now": _tied(), "bare": _tied()},
        threshold_unreadable=True,
    )
    assert readable["weeks"][0]["tied"]["hr_bpm"] is not None
    for week in result["weeks"]:
        tied = week["tied"]
        assert tied["unavailable"] == "threshold_unreadable"
        assert tied["hr_bpm"] is None and tied["ef"] is None
        assert tied["threshold_from_s_km"] is None and tied["threshold_to_s_km"] is None
        assert tied["threshold_confidence"] is None
        assert tied["minutes"] == 0 and tied["runs"] == 0
    for run in result["runs"]:
        assert (run["threshold_s_km"], run["threshold_confidence"], run["tied_minutes"]) == (None, None, None)
    assert result["weeks"][0]["band_minutes"] == 17


def test_f038_a_tied_only_run_is_listed():
    # 320 s/km is outside 4:45-5:15 and inside T 264's band.
    sessions = [_session("slow", "2026-01-07T07:00:00+00:00", _v2([320.0] * 3))]
    result = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"slow": _tied()})
    run = _run(result, "slow")
    assert run["band_minutes"] == 0 and run["tied_minutes"] == 3
    assert result["weeks"][0]["runs"] == 0
    assert result["weeks"][0]["tied"]["runs"] == 1
    # Without the map it has no band minute and is not listed (F037's rule).
    assert weekly(sessions, UTC, MON, SUN, rules_version=V2)["runs"] == []


def test_f038_v1_bodies_without_steady_are_never_read():
    sessions = _ac6_sessions()
    assert all("steady" not in s["body"] for s in sessions)
    for version in (RULES, V2):
        result = weekly(sessions, UTC, MON, SUN, rules_version=version)
        assert result["weeks"][0]["band_minutes"] == 11
    # A tied entry for an older-rules body is not read: the run waits for the fill.
    result = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"mon": _tied(), "sun": _tied()})
    assert result["weeks"][0]["tied"]["runs_by_threshold"] == {**NO_FILL, "run_fill": 2}
    # A current-rules body with no steady key is read only when tied, and then refused naming it.
    bare = {k: v for k, v in _v2([305.0] * 2).items() if k != "steady"}
    lone = [_session("bare", "2026-01-07T07:00:00+00:00", bare)]
    assert weekly(lone, UTC, MON, SUN, rules_version=V2)["weeks"][0]["tied"]["unavailable"] == "no_threshold"
    with pytest.raises(ValueError, match="'bare'"):
        weekly(lone, UTC, MON, SUN, rules_version=V2, thresholds={"bare": _tied()})


def test_f038_the_fixed_fields_are_unchanged_by_the_tied_band():
    sessions = [
        *_ac6_sessions(),
        _session("now", "2026-01-07T07:00:00+00:00", _v2([290.0, 305.0, 320.0] * 4)),
        _session("slow", "2026-01-08T07:00:00+00:00", _v2([320.0] * 3)),
        _session("smart", "2026-01-09T07:00:00+00:00", _status("not_1hz", rules_version=V2)),
        _session("none", "2026-01-10T07:00:00+00:00", None),
    ]
    plain = weekly(sessions, UTC, MON, SUN, rules_version=V2)
    tied = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"now": _tied(), "slow": _tied()})
    run_keys = ("threshold_s_km", "threshold_confidence", "tied_minutes")

    def fixed_runs(result):
        return [
            {k: v for k, v in r.items() if k not in run_keys} for r in result["runs"] if r["band_minutes"]
        ]

    assert [{k: v for k, v in w.items() if k != "tied"} for w in plain["weeks"]] == [
        {k: v for k, v in w.items() if k != "tied"} for w in tied["weeks"]
    ]
    assert fixed_runs(plain) == fixed_runs(tied)
    assert plain["counts"] == tied["counts"]
    assert tied["weeks"][0]["tied"]["minutes"] == 11


# -- adversarial inputs (the task's probe table)


@pytest.mark.parametrize("bad", [0.0, -264.0, math.nan, math.inf, None])
def test_a_tied_entry_with_an_unusable_threshold_is_refused_naming_the_session(bad):
    sessions = [_session("odd", "2026-01-07T07:00:00+00:00", _v2([305.0]))]
    with pytest.raises(ValueError, match="'odd'"):
        weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"odd": _tied(bad)})


def test_an_entry_with_an_unknown_status_or_confidence_is_refused():
    sessions = [_session("odd", "2026-01-07T07:00:00+00:00", _v2([305.0]))]
    for entry in (RunThreshold("maybe", T264, "high"), RunThreshold("tied", T264, "low")):
        with pytest.raises(ValueError, match="'odd'"):
            weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"odd": entry})


@pytest.mark.parametrize("field", ["hr", "ef"])
@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_a_tied_minute_with_a_non_finite_hr_or_ef_is_refused(field, bad):
    body = _v2([305.0] * 3)
    body["steady"][1][field] = bad
    sessions = [_session("odd", "2026-01-07T07:00:00+00:00", body)]
    with pytest.raises(ValueError, match="'odd'"):
        weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"odd": _tied()})
    # Outside the tied band the minute is not read: the same body under T 200 is served.
    weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"odd": _tied(200.0)})


def test_an_entry_for_a_session_not_passed_is_ignored():
    sessions = [_session("now", "2026-01-07T07:00:00+00:00", _v2([305.0] * 2))]
    result = weekly(sessions, UTC, MON, SUN, rules_version=V2, thresholds={"now": _tied(), "ghost": _tied()})
    assert result["weeks"][0]["tied"]["runs_by_threshold"] == {**NO_FILL, "tied": 1}


def test_a_threshold_low_run_with_twelve_band_minutes_is_not_counted():
    sessions = [_session("low", "2026-01-07T07:00:00+00:00", _v2([305.0] * 12))]
    result = weekly(
        sessions,
        UTC,
        MON,
        SUN,
        rules_version=V2,
        thresholds={"low": RunThreshold("threshold_low", T264, "low")},
    )
    tied = result["weeks"][0]["tied"]
    assert tied["minutes"] == 0 and tied["unavailable"] == "threshold_low"


def test_the_default_thresholds_map_is_read_only():
    import inspect

    default = inspect.signature(weekly).parameters["thresholds"].default
    assert isinstance(default, MappingProxyType) and len(default) == 0
