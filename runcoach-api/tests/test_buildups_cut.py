"""``metrics.buildups.find``: the rebuild cut (F041 AC4, reference section 2 rule 5).

Hand-built daily CTL series and episode dicts (``episode_id``, ``first_day``, ``rebuild_start``,
``back_to_normal`` as ``date``). An episode acts on a build-up only when its ``rebuild_start`` is
before that build-up's peak. The cases are written from the reference text, one per bullet of rule
5 and its no-``back_to_normal`` paragraph, each with the edge beside it (on the start, on the peak,
one day inside), so deleting or loosening a bullet turns a row red.
"""

from __future__ import annotations

from datetime import date, timedelta

from runcoach_api.metrics import buildups

D0 = date(2024, 1, 1)


def _day(i: int) -> date:
    return D0 + timedelta(days=i)


def _series(values: list[float]) -> list[tuple[date, float]]:
    return [(_day(i), v) for i, v in enumerate(values)]


def _episode(
    episode_id: int,
    rebuild_start: date | None,
    back_to_normal: date | None,
    first_day: date | None = None,
) -> dict:
    return {
        "episode_id": episode_id,
        "first_day": first_day if first_day is not None else (rebuild_start or D0),
        "rebuild_start": rebuild_start,
        "back_to_normal": back_to_normal,
    }


# One build-up: start day 0 (CTL 20.0), a climb of 1.0 a day to the peak on day 20 (CTL 40.0),
# then a fall to 30.0 held long enough that the build-up ends (not ongoing).
CLIMB = [20.0 + i for i in range(21)] + [30.0] * 40
START, PEAK = 0, 20


def _find(values: list[float], episodes: list[dict]) -> buildups.Finding:
    days = _series(values)
    return buildups.find(days, days[-1][0], episodes)


def test_the_uncut_climb_is_one_build_up() -> None:
    (b,) = _find(CLIMB, []).buildups
    assert (b.start, b.peak, b.ctl_start, b.ctl_peak) == (_day(START), _day(PEAK), 20.0, 40.0)
    assert b.cut_by is None and b.rebuild_end_not_recorded is False


# --- (a) back_to_normal strictly inside ------------------------------------------------------


def test_ac4a_back_to_normal_inside_moves_the_start() -> None:
    ep = _episode(7, rebuild_start=_day(-30), back_to_normal=_day(5))
    (b,) = _find(CLIMB, [ep]).buildups
    assert b.start == _day(5)
    assert b.ctl_start == 25.0
    assert b.cut_by == 7
    assert (b.peak, b.ctl_peak) == (_day(PEAK), 40.0)
    # The rise is now 6.0, under 10.0, and the row is still served.
    ep_late = _episode(8, rebuild_start=_day(-30), back_to_normal=_day(PEAK - 1))
    (late,) = _find(CLIMB, [ep_late]).buildups
    assert late.start == _day(PEAK - 1)
    assert late.ctl_peak - late.ctl_start == 1.0
    assert late.cut_by == 8
    # One day inside the start still cuts.
    ep_first = _episode(9, rebuild_start=_day(-30), back_to_normal=_day(START + 1))
    (first,) = _find(CLIMB, [ep_first]).buildups
    assert (first.start, first.ctl_start, first.cut_by) == (_day(1), 21.0, 9)


def test_ac4a_rebuild_starting_inside_but_ending_before_the_peak_cuts() -> None:
    ep = _episode(3, rebuild_start=_day(2), back_to_normal=_day(6))
    (b,) = _find(CLIMB, [ep]).buildups
    assert (b.start, b.ctl_start, b.cut_by) == (_day(6), 26.0, 3)


# --- (b) wholly in a rebuild -----------------------------------------------------------------


def test_ac4b_a_build_up_wholly_in_a_rebuild_is_not_served() -> None:
    on_peak = _episode(1, rebuild_start=_day(-10), back_to_normal=_day(PEAK))
    assert _find(CLIMB, [on_peak]).buildups == ()
    after_peak = _episode(2, rebuild_start=_day(START), back_to_normal=_day(PEAK + 5))
    assert _find(CLIMB, [after_peak]).buildups == ()
    # The finding is still a finding: the history is not provisional.
    assert _find(CLIMB, [on_peak]).history_provisional is False


# --- (c) back_to_normal on or before the start -----------------------------------------------


def test_ac4c_back_to_normal_on_the_start_cuts_nothing() -> None:
    on_start = _episode(4, rebuild_start=_day(-20), back_to_normal=_day(START))
    (b,) = _find(CLIMB, [on_start]).buildups
    assert (b.start, b.ctl_start, b.cut_by) == (_day(START), 20.0, None)
    before = _episode(5, rebuild_start=_day(-20), back_to_normal=_day(-3))
    (b2,) = _find(CLIMB, [before]).buildups
    assert (b2.start, b2.cut_by) == (_day(START), None)


def test_ac4_the_later_back_to_normal_cuts() -> None:
    early = _episode(11, rebuild_start=_day(-30), back_to_normal=_day(4))
    late = _episode(12, rebuild_start=_day(-25), back_to_normal=_day(9))
    for order in ([early, late], [late, early]):
        (b,) = _find(CLIMB, order).buildups
        assert (b.start, b.ctl_start, b.cut_by) == (_day(9), 29.0, 12)


# --- (d) no back_to_normal -------------------------------------------------------------------

# Two build-ups: days 0..20 (peak 40.0), a fall to 10.0 held 30 days, then a climb from day 51
# (CTL 10.0) to day 71 (CTL 30.0), then a fall that ends it.
TWO = CLIMB[:21] + [10.0] * 31 + [11.0 + i for i in range(20)] + [20.0] * 40
SECOND_START, SECOND_PEAK = 51, 71


def test_two_build_ups_uncut() -> None:
    spans = [(b.start, b.peak) for b in _find(TWO, []).buildups]
    assert spans == [(_day(0), _day(20)), (_day(SECOND_START), _day(SECOND_PEAK))]


def test_ac4d_no_back_to_normal_flags_the_first_build_up_after_rebuild_start() -> None:
    # rebuild_start after the first peak: the second build-up is the first whose peak is after it.
    ep = _episode(21, rebuild_start=_day(30), back_to_normal=None)
    first, second = _find(TWO, [ep]).buildups
    assert first.rebuild_end_not_recorded is False
    assert second.rebuild_end_not_recorded is True
    # It cuts nothing.
    assert (first.start, second.start) == (_day(0), _day(SECOND_START))
    assert first.cut_by is None and second.cut_by is None
    # rebuild_start before the first peak: the first carries it, and only the first.
    ep_early = _episode(22, rebuild_start=_day(10), back_to_normal=None)
    first, second = _find(TWO, [ep_early]).buildups
    assert (first.rebuild_end_not_recorded, second.rebuild_end_not_recorded) == (True, False)
    assert first.start == _day(0)
    # rebuild_start on the first peak: the peak is not after it, so the second carries it.
    ep_on_peak = _episode(23, rebuild_start=_day(20), back_to_normal=None)
    first, second = _find(TWO, [ep_on_peak]).buildups
    assert (first.rebuild_end_not_recorded, second.rebuild_end_not_recorded) == (False, True)
    # rebuild_start after every peak: no build-up carries it.
    ep_after = _episode(24, rebuild_start=_day(SECOND_PEAK + 1), back_to_normal=None)
    assert [b.rebuild_end_not_recorded for b in _find(TWO, [ep_after]).buildups] == [False, False]


def test_ac4d_the_flag_skips_a_build_up_that_is_not_served() -> None:
    gone = _episode(31, rebuild_start=_day(-5), back_to_normal=_day(25))
    open_ended = _episode(32, rebuild_start=_day(5), back_to_normal=None)
    (only,) = _find(TWO, [gone, open_ended]).buildups
    assert only.start == _day(SECOND_START)
    assert only.rebuild_end_not_recorded is True


def test_an_episode_with_no_rebuild_start_does_nothing() -> None:
    ep = _episode(41, rebuild_start=None, back_to_normal=_day(5), first_day=_day(3))
    (b,) = _find(CLIMB, [ep]).buildups
    assert (b.start, b.cut_by, b.rebuild_end_not_recorded) == (_day(START), None, False)
    neither = _episode(42, rebuild_start=None, back_to_normal=None, first_day=_day(3))
    (b2,) = _find(CLIMB, [neither]).buildups
    assert (b2.start, b2.cut_by, b2.rebuild_end_not_recorded) == (_day(START), None, False)


# --- (e) an injury after the peak ------------------------------------------------------------


def test_ac4e_an_injury_after_the_peak_leaves_the_build_up_whole() -> None:
    # rebuild_start after the first peak, back_to_normal later still and before the next start.
    ep = _episode(51, rebuild_start=_day(PEAK + 10), back_to_normal=_day(PEAK + 25))
    first, second = _find(TWO, [ep]).buildups
    assert (first.start, first.peak, first.cut_by) == (_day(0), _day(20), None)
    assert (second.start, second.cut_by) == (_day(SECOND_START), None)
    # rebuild_start on the peak is not before it: still whole.
    ep_on = _episode(52, rebuild_start=_day(PEAK), back_to_normal=_day(PEAK + 25))
    first, _ = _find(TWO, [ep_on]).buildups
    assert (first.start, first.cut_by) == (_day(0), None)


# --- (f) a rebuild inside the build-up, recovered after its peak ------------------------------


def test_ac4f_a_rebuild_inside_the_build_up_ending_after_the_peak_cuts_nothing() -> None:
    on_peak = _episode(61, rebuild_start=_day(START + 1), back_to_normal=_day(PEAK))
    (b,) = _find(CLIMB, [on_peak]).buildups
    assert (b.start, b.peak, b.cut_by) == (_day(START), _day(PEAK), None)
    after = _episode(62, rebuild_start=_day(12), back_to_normal=_day(PEAK + 9))
    (b2,) = _find(CLIMB, [after]).buildups
    assert (b2.start, b2.cut_by) == (_day(START), None)


# --- the athlete's re-measured pattern -------------------------------------------------------


def _interp(anchors: list[tuple[date, float]]) -> list[tuple[date, float]]:
    out: list[tuple[date, float]] = []
    for (d0, v0), (d1, v1) in zip(anchors, anchors[1:]):
        span = (d1 - d0).days
        for k in range(span):
            out.append((d0 + timedelta(days=k), v0 + (v1 - v0) * k / span))
    out.append(anchors[-1])
    return out


def test_the_athletes_three_cuts() -> None:
    """The planning re-measure's pattern on a hand-built series with its build-up dates: the 2021
    calf (after the 2021-07-10 peak) cuts the 2021-11-13 build-up to 2022-01-01; the 2023 calf
    (after the 2023-09-23 peak) leaves 2023 whole and cuts the 2023-12-12 build-up to 2024-02-20;
    the foot cuts the 2025-07-03 build-up to 2025-07-09. The five episodes carry the athlete's real
    first day, rebuild start and back-to-normal day (the 2023-07-11 existing condition had no
    rebuild); the CTL series and its build-up dates are hand-built, not the athlete's."""
    d = date
    anchors = [
        (d(2021, 1, 1), 40.0),
        (d(2021, 2, 20), 30.0),
        (d(2021, 7, 10), 60.0),
        (d(2021, 11, 13), 25.0),
        (d(2022, 3, 29), 55.0),
        (d(2023, 3, 14), 20.0),
        (d(2023, 9, 23), 50.0),
        (d(2023, 12, 12), 22.0),
        (d(2024, 9, 29), 52.0),
        (d(2025, 7, 3), 18.0),
        (d(2025, 10, 5), 45.0),
        (d(2026, 3, 19), 15.0),
        (d(2026, 10, 25), 50.0),
        (d(2026, 11, 21), 48.0),
    ]
    days = _interp(anchors)
    today = d(2026, 11, 21)
    whole = [(b.start, b.peak) for b in buildups.find(days, today).buildups]
    assert whole == [(a[0], b[0]) for a, b in zip(anchors[1::2], anchors[2::2])]

    episodes = [
        _episode(1, d(2021, 11, 4), d(2022, 1, 1), first_day=d(2021, 9, 21)),
        _episode(2, None, d(2023, 7, 18), first_day=d(2023, 7, 11)),
        _episode(3, d(2023, 12, 1), d(2024, 2, 20), first_day=d(2023, 11, 7)),
        _episode(4, d(2025, 6, 29), d(2025, 7, 9), first_day=d(2025, 6, 13)),
        _episode(5, d(2025, 11, 2), d(2025, 11, 17), first_day=d(2025, 10, 10)),
    ]
    found = buildups.find(days, today, episodes).buildups
    rows = [(b.start, b.peak, b.cut_by) for b in found]
    assert rows == [
        (d(2021, 2, 20), d(2021, 7, 10), None),
        (d(2022, 1, 1), d(2022, 3, 29), 1),
        (d(2023, 3, 14), d(2023, 9, 23), None),
        (d(2024, 2, 20), d(2024, 9, 29), 3),
        (d(2025, 7, 9), d(2025, 10, 5), 4),
        (d(2026, 3, 19), d(2026, 10, 25), None),
    ]
    ctl = dict(days)
    for b in found:
        assert b.ctl_start == ctl[b.start]
        assert b.rebuild_end_not_recorded is False
    assert found[-1].ongoing is True and found[-1].through == today


def test_episode_dates_as_iso_text_are_read_as_dates() -> None:
    ep = {"episode_id": 7, "first_day": "2023-12-02", "rebuild_start": _day(-30).isoformat(),
          "back_to_normal": _day(5).isoformat()}
    (b,) = _find(CLIMB, [ep]).buildups
    assert (b.start, b.cut_by) == (_day(5), 7)
