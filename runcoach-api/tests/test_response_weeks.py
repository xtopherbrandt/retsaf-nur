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

import statistics
from datetime import date
from zoneinfo import ZoneInfo

import pytest
from runcoach_api.metrics import response_weeks as rw
from runcoach_api.metrics.response_weeks import RangeError, resolve_range, weekly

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
    for start in (date(2026, 1, 12), date(2026, 1, 19)):
        week = _week(result, start)
        assert week == {
            "week_start": start.isoformat(),
            "band_minutes": 0,
            "runs": 0,
            "steady_minutes": 0,
            "hr_at_reference_bpm": None,
            "ef": None,
            "unavailable": "no_runs",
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
        },
        {
            "session_id": "late",
            "local_date": "2026-01-09",
            "steady_minutes": 30,
            "band_minutes": 22,
            "decoupling_pct": 5.0,
            "decoupling_unavailable": None,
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
