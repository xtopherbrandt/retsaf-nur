"""The durability level, trend and served entry over the saved fades of 26 local weeks (F040
reference sections 3-5 and the planning correction of 2026-11-20 on ``rows_unreadable`` and the
unavailable order).

Table first: every expected value below was worked by hand from the reference text (the local
Monday weeks, window and prior, the median of 3 or more runs, the rounded delta, the trend table,
the unavailable order) before the module existed, not read back from it.

Weeks are local Monday weeks in ``America/Vancouver``; ``AS_OF`` is Wednesday 2026-11-18 12:00
local, so W0 starts Monday 2026-11-16 and Wk starts 7k days from it. Every instant is built from
the zone (``datetime(..., tzinfo=ZONE)``), never from a hand-typed offset: the offset for dates
after 2026-11-01 differs between tz databases.

window(Wk) is weeks Wk-11 .. Wk and prior(Wk) weeks Wk-23 .. Wk-12; the trend's six levels are
window and prior of W0, W-1 and W-2.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from runcoach_api.metrics import durability as dur
from runcoach_api.metrics.durability import durability

ZONE = ZoneInfo("America/Vancouver")
AS_OF = datetime(2026, 11, 18, 12, 0, tzinfo=ZONE)
W0_MONDAY = datetime(2026, 11, 16, tzinfo=ZONE)
RV = 2  # the current rules version handed to the module
OLD_RV = 1


def _delta(level: float, prior: float) -> float:
    """The reference's rounded delta, worked here so each table states what it relies on."""
    return round(level - prior, 9)


def _local(k: int, day: int = 2, hour: int = 10, minute: int = 0, second: int = 0) -> datetime:
    """A local instant in week Wk (k <= 0): ``day`` days after its Monday."""
    base = W0_MONDAY.date() + timedelta(days=7 * k + day)
    return datetime(base.year, base.month, base.day, hour, minute, second, tzinfo=ZONE)


def _iso(instant: datetime) -> str:
    return instant.astimezone(UTC).isoformat()


_counter = iter(range(1, 1_000_000))


def _run(
    k: int | None = None,
    fade: object = 1.0,
    *,
    at: datetime | None = None,
    tag: str | None = None,
    rules_version: int = RV,
    status: str = "computed",
    timer: object = 6000.0,
    duration: object = None,
    body: object = "default",
    sid: str | None = None,
) -> dict:
    """A run as the ``/state`` read hands it. ``fade`` is a number (saved as ``fade_pct``), or a
    whole ``fade`` value when given as a dict / list / str / None via ``body``-free use."""
    n = next(_counter)
    if at is None:
        at = _local(k, minute=n % 60, second=n % 59)
    if body == "default":
        if isinstance(fade, int | float) and not isinstance(fade, bool):
            saved_fade: object = {"fade_pct": fade, "ef_first": 1.4, "ef_final": 1.33}
        else:
            saved_fade = fade
        body = {"status": status, "rules_version": rules_version, "fade": saved_fade}
    return {
        "session_id": sid or f"s{n:04d}",
        "start_time": _iso(at),
        "body": body,
        "activity_tag": tag,
        "timer_time_s": timer,
        "duration_s": duration,
    }


def _older(k: int, **kw) -> dict:
    """A run whose saved row is on the previous rules version (no ``fade`` key, as F037 wrote)."""
    return _run(k, body={"status": "computed", "rules_version": OLD_RV}, **kw)


def _entry(runs, as_of=AS_OF):
    return durability(runs, ZONE, as_of, rules_version=RV)


# --- AC4: the level and races ---------------------------------------------------------------


def _ac4_runs(race_tag):
    return [_run(0, 2.0), _run(-3, -1.2), _run(-7, 3.0), _run(-11, 8.0, tag=race_tag)]


def test_ac4_the_level_is_the_median_of_three_non_race_fades():
    # Qualifying: 2.0, -1.2, 3.0 (8.0 is tagged race); median of three = 2.0.
    out = _entry(_ac4_runs("race"))
    assert out["estimate"] == {"value": 2.0, "unit": "percent", "confidence": "low"}
    assert out["runs_counted"] == 3
    assert out["unavailable"] is None
    assert out["emerging"] is True
    assert [r["fade_pct"] for r in out["runs"]] == [3.0, -1.2, 2.0]


def test_ac4_untagging_the_race_makes_four():
    # Same rows, the tag removed: median of -1.2, 2.0, 3.0, 8.0 = (2.0 + 3.0) / 2 = 2.5.
    runs = _ac4_runs("race")
    before = [dict(r["body"]) for r in runs]
    for r in runs:
        r["activity_tag"] = None
    out = _entry(runs)
    assert out["estimate"]["value"] == 2.5
    assert out["runs_counted"] == 4
    assert [r["body"] for r in runs] == before  # no body changes


def test_the_race_tag_is_matched_as_stored():
    # The tag reader's rule: the stored tag equals "race" exactly; "Race" is another tag.
    runs = [_run(0, 1.0), _run(-1, 1.0), _run(-2, 1.0, tag="training"), _run(-3, 50.0, tag="Race")]
    out = _entry(runs)
    assert out["runs_counted"] == 4
    assert out["estimate"]["value"] == 1.0


# --- AC5: too few runs ----------------------------------------------------------------------


def test_ac5_two_runs_are_too_few_runs():
    out = _entry([_run(0, 1.0), _run(-5, 2.0)])
    assert out["estimate"] is None
    assert out["unavailable"] == dur.TOO_FEW_RUNS == "too_few_runs"
    assert out["runs_counted"] == 2
    assert out["not_filled"] == 0
    assert len(out["runs"]) == 2


def test_exactly_three_runs_give_a_level():
    out = _entry([_run(0, 1.0), _run(-5, 2.0), _run(-11, 4.0)])
    assert out["estimate"]["value"] == 2.0
    assert out["unavailable"] is None


# --- AC6: old rows and the fill -------------------------------------------------------------


def test_ac6_an_older_rules_long_run_is_not_filled_beside_a_served_value():
    # Four qualifying 1.0, 2.0, 3.0, 4.0 -> 2.5; the 100-minute older-rules run in W-3 is not
    # filled and not in the level.
    runs = [_run(0, 1.0), _run(-1, 2.0), _run(-2, 3.0), _run(-4, 4.0), _older(-3, timer=6000.0)]
    out = _entry(runs)
    assert out["estimate"]["value"] == 2.5
    assert out["runs_counted"] == 4
    assert out["not_filled"] == 1
    assert out["unavailable"] is None


def test_ac6_two_current_runs_and_one_unfilled_are_run_fill():
    out = _entry([_run(0, 1.0), _run(-1, 2.0), _older(-3, timer=6000.0)])
    assert out["estimate"] is None
    assert out["unavailable"] == dur.RUN_FILL == "run_fill"
    assert out["not_filled"] == 1
    assert out["runs_counted"] == 2


def test_ac6_a_run_with_no_row_is_not_counted():
    out = _entry([_run(0, 1.0), _run(-1, 2.0), _run(-3, body=None)])
    assert out["unavailable"] == "too_few_runs"
    assert out["not_filled"] == 0
    assert out["runs_counted"] == 2
    assert len(out["runs"]) == 2


def test_ac6_a_short_older_rules_run_is_not_counted():
    # 5399 s of timer is not long; a nan timer falls back to duration_s (6000: long).
    runs = [_run(0, 1.0), _run(-1, 2.0), _older(-3, timer=5399.0, duration=7000.0)]
    assert _entry(runs)["not_filled"] == 0
    assert _entry(runs)["unavailable"] == "too_few_runs"
    runs = [_run(0, 1.0), _run(-1, 2.0), _older(-3, timer=float("nan"), duration=6000.0)]
    assert _entry(runs)["not_filled"] == 1
    runs = [_run(0, 1.0), _run(-1, 2.0), _older(-3, timer=None, duration=None)]
    assert _entry(runs)["not_filled"] == 0
    runs = [_run(0, 1.0), _run(-1, 2.0), _older(-3, timer=5400)]
    assert _entry(runs)["not_filled"] == 1


def test_not_filled_skips_races_and_runs_outside_the_window():
    runs = [
        _run(0, 1.0),
        _run(-1, 2.0),
        _run(-2, 3.0),
        _older(-3, tag="race"),
        _older(-12),
        _older(0, at=AS_OF + timedelta(seconds=1)),
    ]
    assert _entry(runs)["not_filled"] == 0


def test_an_older_rules_body_with_a_malformed_fade_is_not_read_but_not_filled():
    runs = [
        _run(0, 1.0),
        _run(-1, 2.0),
        _run(-2, 3.0),
        _run(-3, "5.0", rules_version=OLD_RV),
    ]
    out = _entry(runs)
    assert out["unavailable"] is None
    assert out["runs_counted"] == 3
    assert out["not_filled"] == 1


def test_a_body_without_a_fade_key_is_not_read():
    # A not_1hz row carries no fade key: not qualifying, not unreadable.
    runs = [_run(0, 1.0), _run(-1, 2.0), _run(-2, 3.0)]
    runs.append(_run(-3, body={"status": "not_1hz", "rules_version": RV}))
    runs.append(_run(-4, body={"status": "computed", "rules_version": RV, "fade": None}))
    out = _entry(runs)
    assert out["unavailable"] is None
    assert out["runs_counted"] == 3


# --- AC7: trend ---------------------------------------------------------------------------
#
# Runs sit in six weeks, three equal fades each: x in W0, y in W-1, z in W-12, u in W-13, v in
# W-24, w in W-25. Each level then holds two weeks of three runs, so its median is the mean of
# the two values: L0 = (x + y)/2, L1 = (y + z)/2, L2 = (z + u)/2, P0 = (z + u)/2,
# P1 = (u + v)/2, P2 = (v + w)/2. With z = u = 0:
#
# | case      | x    | y   | v    | w    | L0  | P0 | L1   | P1    | L2 | P2   | deltas            |
# |-----------|------|-----|------|------|-----|----|------|-------|----|------|-------------------|
# | improving | -1.2 | -0.8| 2.0  | 2.0  | -1.0| 0  | -0.4 | 1.0   | 0  | 2.0  | -1.0, -1.4, -2.0  |
# | declining | -2.8 | 4.8 | -1.0 | -1.0 | 1.0 | 0  | 2.4  | -0.5  | 0  | -1.0 | +1.0, +2.9, +1.0  |
# | stable    | -2.9 | 4.9 | -0.9 | -0.9 | 1.0 | 0  | 2.45 | -0.45 | 0  | -0.9 | +1.0, +2.9, +0.9  |


def _six_weeks(x, y, v, w, *, v_runs=3, w_runs=3):
    runs = []
    for k, value, count in (
        (0, x, 3),
        (-1, y, 3),
        (-12, 0.0, 3),
        (-13, 0.0, 3),
        (-24, v, v_runs),
        (-25, w, w_runs),
    ):
        runs += [_run(k, value) for _ in range(count)]
    return runs


def _assert_checks(out, expected):
    trend = out["trend"]
    assert trend["checks"] == expected
    assert trend["change"] == expected[0]


def test_ac7_three_checks_of_minus_1_or_less_are_improving():
    expected = [_delta(-1.0, 0.0), _delta(-0.4, 1.0), _delta(0.0, 2.0)]
    assert expected == [-1.0, -1.4, -2.0]
    out = _entry(_six_weeks(-1.2, -0.8, 2.0, 2.0))
    _assert_checks(out, expected)
    assert out["trend"]["direction"] == dur.IMPROVING == "improving"
    assert out["estimate"]["value"] == pytest.approx(-1.0, abs=1e-12)


def test_ac7_three_checks_of_plus_1_or_more_are_declining():
    expected = [_delta(1.0, 0.0), _delta(2.4, -0.5), _delta(0.0, -1.0)]
    assert expected == [1.0, 2.9, 1.0]
    out = _entry(_six_weeks(-2.8, 4.8, -1.0, -1.0))
    _assert_checks(out, expected)
    assert out["trend"]["direction"] == dur.DECLINING == "declining"


def test_ac7_a_check_of_0_9_is_stable():
    expected = [_delta(1.0, 0.0), _delta(2.45, -0.45), _delta(0.0, -0.9)]
    assert expected == [1.0, 2.9, 0.9]
    out = _entry(_six_weeks(-2.9, 4.9, -0.9, -0.9))
    _assert_checks(out, expected)
    assert out["trend"]["direction"] == dur.STABLE == "stable"


def test_ac7_a_short_window_is_unknown():
    # W-25 empty and W-24 with two runs: P2 holds 2 runs, no level; P1 holds 3 + 2 runs.
    out = _entry(_six_weeks(-1.2, -0.8, 2.0, 2.0, v_runs=2, w_runs=0))
    assert out["trend"]["direction"] == dur.UNKNOWN == "unknown"
    assert out["trend"]["checks"][2] is None
    assert out["trend"]["checks"][0] == -1.0
    assert out["estimate"]["value"] == pytest.approx(-1.0, abs=1e-12)


def test_a_race_in_a_prior_week_never_counts():
    # The improving rows plus one race of fade 100.0 in W-14, a week in no window (W-13 .. W0)
    # and in all three priors. P0 = six 0.0 + 100.0 -> 0.0 and P2 = six 2.0 + 100.0 -> 2.0 either
    # way, but P1 (W-24 .. W-13) = three 0.0, three 2.0 is 1.0 without it and 2.0 with it, so a
    # counted race would move the W-1 check from -0.4 - 1.0 = -1.4 to -0.4 - 2.0 = -2.4.
    base = _six_weeks(-1.2, -0.8, 2.0, 2.0)
    race = _run(-14, 100.0, tag="race", sid="prior-race")
    without = _entry(base)
    assert without["trend"]["checks"] == [-1.0, -1.4, -2.0]

    out = _entry([*base, race])
    assert "prior-race" not in [r["session_id"] for r in out["runs"]]
    assert out["runs"] == without["runs"]
    assert out["trend"] == without["trend"]
    assert out["trend"]["direction"] == without["trend"]["direction"] == "improving"
    assert out["runs_counted"] == without["runs_counted"]
    assert out["estimate"] == without["estimate"]

    # The same run untagged does count, so the race tag is what keeps it out.
    counted = _entry([*base, dict(race, activity_tag=None)])
    assert counted["trend"]["checks"] == [-1.0, _delta(-0.4, 2.0), -2.0] == [-1.0, -2.4, -2.0]
    assert "prior-race" in [r["session_id"] for r in counted["runs"]]


def test_no_prior_gives_unknown_with_null_change():
    out = _entry([_run(0, 1.0), _run(-1, 2.0), _run(-2, 3.0)])
    assert out["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}


# --- AC8: as-of and finiteness --------------------------------------------------------------


def test_ac8_a_run_after_as_of_is_not_read():
    base = [_run(0, 1.0, at=AS_OF - timedelta(hours=1)), _run(-1, 2.0), _run(-2, 3.0)]
    late = _run(0, 100.0, at=AS_OF + timedelta(seconds=1))
    assert _entry([*base, late]) == _entry(base)
    assert _entry(base)["estimate"]["value"] == 2.0
    # A run starting exactly at as_of is read.
    on_time = _run(0, 100.0, at=AS_OF)
    assert _entry([*base, on_time])["runs_counted"] == 4


def test_ac8_a_nan_fade_is_estimate_not_finite():
    runs = [_run(0, 1.0), _run(-1, 2.0), _run(-2, 3.0), _run(-20, float("nan"))]
    out = _entry(runs)
    assert out["estimate"] is None
    assert out["unavailable"] == dur.ESTIMATE_NOT_FINITE == "estimate_not_finite"
    assert len(out["runs"]) == 4
    assert out["runs_counted"] == 3
    assert out["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}


def test_ac8_an_overflowing_level_is_estimate_not_finite():
    # Four fades of 1.7e308: the median of an even count adds the middle two and overflows to
    # inf. (A median of three picks the middle value and does not overflow.)
    assert math.isinf(1.7e308 + 1.7e308)
    out = _entry([_run(k, 1.7e308) for k in (0, -1, -2, -3)])
    assert out["unavailable"] == "estimate_not_finite"
    assert out["estimate"] is None
    assert len(out["runs"]) == 4
    # A delta that overflows: window 1.7e308, prior -1.7e308.
    runs = [_run(k, 1.7e308) for k in (0, -1, -2)] + [_run(k, -1.7e308) for k in (-12, -13, -14)]
    assert _entry(runs)["unavailable"] == "estimate_not_finite"


def test_an_int_fade_beyond_float_range_is_not_finite():
    out = _entry([_run(0, 1.0), _run(-1, 2.0), _run(-2, 10**400)])
    assert out["unavailable"] == "estimate_not_finite"


@pytest.mark.parametrize(
    "fade",
    [[], "5.0", {"fade_pct": "5"}, {"fade_pct": True}, {}, {"fade_pct": None}, 5.0],
    ids=["list", "str", "str_pct", "bool_pct", "empty", "none_pct", "bare_number"],
)
def test_a_malformed_fade_is_rows_unreadable(fade):
    runs = [_run(0, 1.0), _run(-1, 2.0), _run(-2, 3.0)]
    runs.append(_run(-23, body={"status": "computed", "rules_version": RV, "fade": fade}))
    out = _entry(runs)
    assert out["unavailable"] == dur.ROWS_UNREADABLE == "rows_unreadable"
    assert out["estimate"] is None
    assert out["runs_counted"] == 3
    assert len(out["runs"]) == 3
    assert out["trend"] == {"direction": "unknown", "change": None, "checks": [None, None, None]}


@pytest.mark.parametrize("body", ["not json", ["computed"], 7], ids=["str", "list", "int"])
def test_a_body_that_is_not_a_mapping_is_rows_unreadable(body):
    runs = [_run(0, 1.0), _run(-1, 2.0), _run(-2, 3.0), _run(-5, body=body)]
    assert _entry(runs)["unavailable"] == "rows_unreadable"


def test_unreadable_rows_outside_w_minus_23_are_not_read():
    runs = [_run(0, 1.0), _run(-1, 2.0), _run(-2, 3.0)]
    runs.append(_run(-24, body="not json"))
    runs.append(_run(-25, "5.0"))
    out = _entry(runs)
    assert out["unavailable"] is None
    assert len(out["runs"]) == 3


def test_unavailable_in_the_ruled_order():
    malformed = _run(-4, "5.0")
    nan = _run(-20, float("nan"))
    unfilled = _older(-3)
    two = [_run(0, 1.0), _run(-1, 2.0)]
    # rows_unreadable before estimate_not_finite, run_fill and too_few_runs.
    assert _entry([*two, malformed, nan, unfilled])["unavailable"] == "rows_unreadable"
    # estimate_not_finite before run_fill and too_few_runs.
    assert _entry([*two, nan, unfilled])["unavailable"] == "estimate_not_finite"
    # run_fill before too_few_runs.
    assert _entry([*two, unfilled])["unavailable"] == "run_fill"
    assert _entry(two)["unavailable"] == "too_few_runs"
    # Each still serves runs, not_filled and runs_counted.
    out = _entry([*two, malformed, nan, unfilled])
    assert (out["runs_counted"], out["not_filled"], len(out["runs"])) == (2, 1, 3)
    # An unfilled run beside 3 qualifying runs leaves the value served.
    assert _entry([*two, _run(-2, 3.0), unfilled])["unavailable"] is None


# --- the weeks, the runs list, the constants ----------------------------------------------


def test_the_weeks_are_local_monday_weeks():
    # Sunday 23:30 local closing W-12 is Monday morning in UTC (W-11); it belongs to W-12, so it
    # is outside window(W0). Monday 00:30 local opening W-11 is inside.
    sunday = _local(-12, day=6, hour=23, minute=30)
    assert sunday.astimezone(UTC).weekday() == 0
    runs = [_run(0, 1.0), _run(-1, 1.0), _run(-2, 1.0), _run(at=sunday, fade=50.0)]
    out = _entry(runs)
    assert out["runs_counted"] == 3
    assert out["estimate"]["value"] == 1.0
    assert len(out["runs"]) == 4
    monday = _local(-11, day=0, hour=0, minute=30)
    out = _entry([_run(0, 1.0), _run(-1, 1.0), _run(at=monday, fade=50.0)])
    assert out["runs_counted"] == 3
    # W0 holds as_of's local date: as_of at Monday 00:10 local makes that week W0.
    early = datetime(2026, 11, 16, 0, 10, tzinfo=ZONE)
    out = _entry([_run(at=early - timedelta(minutes=5), fade=1.0)], as_of=early)
    assert out["runs_counted"] == 1


def test_runs_lists_qualifying_runs_oldest_first():
    runs = [
        _run(0, 1.0, sid="w0"),
        _run(-25, 4.0, at=_local(-25, day=0, hour=0, minute=1), sid="w25"),
        _run(-26, 9.0, at=_local(-26, day=6, hour=23, minute=59), sid="w26"),
        _run(-12, 2.0, sid="w12"),
        _run(-3, 7.0, tag="race", sid="race"),
        _older(-4, sid="old"),
    ]
    out = _entry(runs)
    assert [r["session_id"] for r in out["runs"]] == ["w25", "w12", "w0"]
    first = out["runs"][0]
    assert set(first) == {"session_id", "start_time", "fade_pct"}
    assert first["start_time"] == runs[1]["start_time"]
    assert first["fade_pct"] == 4.0


def test_a_negative_zero_fade_is_kept():
    out = _entry([_run(0, -0.0), _run(-1, -0.0), _run(-2, -0.0)])
    assert out["estimate"]["value"] == 0.0
    assert math.copysign(1.0, out["runs"][0]["fade_pct"]) == -1.0


def test_always_low_and_emerging():
    served = _entry([_run(0, 1.0), _run(-1, 2.0), _run(-2, 3.0), _run(-3, 4.0), _run(-4, 5.0)])
    assert served["estimate"]["confidence"] == "low"
    assert served["estimate"]["unit"] == "percent"
    assert served["emerging"] is True
    assert _entry([])["emerging"] is True
    assert _entry([])["estimate"] is None
    assert set(served) == {
        "estimate",
        "emerging",
        "unavailable",
        "not_filled",
        "trend",
        "runs_counted",
        "runs",
    }


def test_a_naive_as_of_is_refused():
    with pytest.raises(ValueError, match="as_of"):
        durability([], ZONE, AS_OF.replace(tzinfo=None), rules_version=RV)


def test_the_constants():
    assert (dur.WINDOW_WEEKS, dur.READ_WEEKS, dur.MIN_RUNS) == (12, 26, 3)
    assert (dur.TREND_STEP, dur.TREND_CHECKS, dur.DELTA_DIGITS) == (1.0, 3, 9)
    from runcoach_api.metrics import long_run_fade

    assert dur.long_enough is long_run_fade.long_enough
