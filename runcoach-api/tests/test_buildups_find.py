"""``metrics.buildups.find``: the build-up rule on a daily CTL series (F041 AC1-AC3, reference
section 2 rules 1-4).

Hand-built series, one value per day from ``D0`` (no EWMA: the chart cannot hit exact values).
Every edge is an exact float compare on the stored values: a rise of 10.0 and a fall of 5.0.
"""

from __future__ import annotations

from datetime import date, timedelta

from runcoach_api.metrics import buildups

D0 = date(2024, 1, 1)


def _day(i: int) -> date:
    return D0 + timedelta(days=i)


def _series(values: list[float]) -> list[tuple[date, float]]:
    return [(_day(i), v) for i, v in enumerate(values)]


def _find(values: list[float], today_index: int | None = None) -> buildups.Finding:
    days = _series(values)
    today = _day(len(values) - 1 if today_index is None else today_index)
    return buildups.find(days, today)


def _spans(finding: buildups.Finding) -> list[tuple[date, date]]:
    return [(b.start, b.peak) for b in finding.buildups]


def test_rule_constants_are_named_for_the_rule() -> None:
    assert buildups.RISE_TO_QUALIFY == 10.0
    assert buildups.FALL_TO_CONFIRM == 5.0
    assert buildups.REGAIN_DAYS == 21


# --- AC1: the rise ---------------------------------------------------------------------------


def test_ac1_a_dip_before_the_climb_stays_inside() -> None:
    finding = _find([20.0, 28.0, 22.0, 32.0] + [26.0] * 30)
    assert _spans(finding) == [(_day(0), _day(3))]
    (b,) = finding.buildups
    assert (b.ctl_start, b.ctl_peak) == (20.0, 32.0)
    assert b.ongoing is False
    assert b.through is None and b.ctl_today is None
    assert finding.history_provisional is False


def test_ac1_a_rise_of_9_99_is_not_a_build_up() -> None:
    finding = _find([20.0, 25.0, 29.99] + [24.0] * 30)
    assert finding.buildups == ()
    assert finding.history_provisional is False


def test_ac1_a_rise_of_exactly_10_is() -> None:
    finding = _find([20.0, 25.0, 30.0] + [24.0] * 30)
    assert _spans(finding) == [(_day(0), _day(2))]
    assert finding.buildups[0].ongoing is False


def test_ac1_of_two_equal_troughs_the_later_is_the_start() -> None:
    finding = _find([25.0, 20.0, 24.0, 20.0, 25.0, 30.0] + [24.0] * 30)
    assert _spans(finding) == [(_day(3), _day(5))]
    assert finding.buildups[0].ctl_start == 20.0


def test_ac1_the_trough_never_resets_before_qualifying() -> None:
    # A long jagged climb: each local low is above the first trough, so the start stays there.
    finding = _find([20.0, 26.0, 23.0, 27.0, 24.0, 29.0, 25.0, 30.5] + [25.0] * 30)
    assert _spans(finding) == [(_day(0), _day(7))]


# --- AC2: the fall, the 21-day regain and the next search ------------------------------------


def test_ac2_a_regain_on_day_21_continues_the_build_up() -> None:
    # Peak 30.0 on day 2, fall confirmed on day 3 at 25.0, back to 30.0 on day 23 = peak + 21.
    values = [20.0, 25.0, 30.0, 25.0] + [26.0] * 19 + [30.0] + [24.0] * 30
    assert len(values[:24]) == 24
    finding = _find(values)
    assert _spans(finding) == [(_day(0), _day(23))]
    (b,) = finding.buildups
    assert b.ctl_peak == 30.0
    assert b.ongoing is False


def test_ac2_a_regain_on_day_22_ends_it_and_the_next_starts_from_the_confirmation_day() -> None:
    # Peak 30.0 on day 2, confirmed on day 3 at 25.0, back to 30.0 only on day 24 = peak + 22.
    # The next search runs from day 3: its trough is day 3's 25.0, and 35.0 on day 25 qualifies.
    values = [20.0, 25.0, 30.0, 25.0] + [26.0] * 20 + [30.0, 35.0] + [34.0] * 5
    finding = _find(values)
    assert _spans(finding) == [(_day(0), _day(2)), (_day(3), _day(25))]
    first, second = finding.buildups
    assert first.ongoing is False and first.ctl_peak == 30.0
    assert second.ctl_start == 25.0 and second.ctl_peak == 35.0
    assert second.ongoing is True


def test_ac2_a_fall_of_4_99_ends_nothing() -> None:
    finding = _find([20.0, 25.0, 30.0] + [25.01] * 30 + [40.0])
    assert _spans(finding) == [(_day(0), _day(33))]
    assert finding.buildups[0].ctl_peak == 40.0


def test_ac2_a_fall_of_exactly_5_is_confirmed() -> None:
    finding = _find([20.0, 25.0, 30.0] + [25.0] * 30 + [40.0])
    # Confirmed on day 3, not regained by day 23: ended at day 2; the next search from day 3
    # finds 25.0 held (the later day is the trough) and 40.0 qualifies.
    assert _spans(finding) == [(_day(0), _day(2)), (_day(32), _day(33))]


def test_ac2_of_two_equal_peaks_the_later_is_the_peak() -> None:
    finding = _find([20.0, 30.0, 28.0, 30.0, 24.0] + [24.0] * 30)
    assert _spans(finding) == [(_day(0), _day(3))]
    assert finding.buildups[0].ctl_peak == 30.0


# --- AC3: ongoing ----------------------------------------------------------------------------


def test_ac3_no_confirmed_fall_is_ongoing() -> None:
    finding = _find([20.0, 25.0, 30.0, 32.0, 31.0])
    (b,) = finding.buildups
    assert (b.start, b.peak) == (_day(0), _day(3))
    assert b.ctl_peak == 32.0
    assert b.ongoing is True
    assert b.through == _day(4)
    assert b.ctl_today == 31.0


def test_ac3_a_confirmed_unregained_fall_inside_21_days_is_ongoing() -> None:
    # Peak 40.0 on day 3; confirmed on day 4; today is day 13, 10 days after the peak.
    values = [20.0, 25.0, 30.0, 40.0, 34.0, 33.0, 32.0, 31.0, 30.5, 30.0, 29.5, 29.0, 28.5, 28.25]
    finding = _find(values)
    (b,) = finding.buildups
    assert b.peak == _day(3) and b.ctl_peak == 40.0
    assert b.peak + timedelta(days=10) == _day(13)
    assert b.ongoing is True
    assert b.through == _day(13)
    assert b.ctl_today == 28.25


def test_ac3_a_confirmed_unregained_fall_ends_the_day_after_peak_plus_21() -> None:
    # Today on peak + 21 is still ongoing; today on peak + 22 is not.
    values = [20.0, 30.0, 24.0] + [24.0] * 30
    on_21 = _find(values, today_index=22)
    assert on_21.buildups[0].ongoing is True
    assert on_21.buildups[0].through == _day(22)
    on_22 = _find(values, today_index=23)
    assert on_22.buildups[0].ongoing is False
    assert on_22.buildups[0].through is None


def test_ac3_at_most_one_build_up_is_ongoing() -> None:
    # Peak 40.0 on day 3; a deep fall to 20.0 then a rise of 11.0 inside the 21 days. While the
    # first is ongoing no next search runs, so the rise is not a second build-up.
    values = [20.0, 25.0, 30.0, 40.0, 30.0, 20.0, 25.0, 28.0, 31.0]
    finding = _find(values)
    assert _spans(finding) == [(_day(0), _day(3))]
    assert [b.ongoing for b in finding.buildups] == [True]


def test_a_search_begun_at_confirmation_is_discarded_when_the_fall_is_regained() -> None:
    # Deep fall then a regain on peak + 10: one build-up, not a second from the confirmation day.
    values = [20.0, 30.0, 18.0, 29.0, 31.0] + [31.0] * 3 + [24.0] * 30
    finding = _find(values)
    assert _spans(finding) == [(_day(0), _day(7))]


# --- empty and provisional -------------------------------------------------------------------


def test_empty_and_provisional_history_find_nothing() -> None:
    finding = buildups.find([], _day(30))
    assert finding.buildups == ()
    assert finding.history_provisional is True
    flat = _find([25.0] * 40)
    assert flat.buildups == ()
    assert flat.history_provisional is False


def test_days_after_today_are_ignored() -> None:
    finding = _find([20.0, 25.0, 30.0, 31.0, 40.0, 30.0], today_index=3)
    (b,) = finding.buildups
    assert (b.peak, b.ctl_peak) == (_day(3), 31.0)
    assert (b.through, b.ctl_today) == (_day(3), 31.0)
    assert buildups.find(_series([25.0, 30.0]), D0 - timedelta(days=1)).history_provisional is True


def test_the_episodes_passed_to_find_cut_its_build_ups() -> None:
    """``find`` hands its episodes to the rebuild cut: with none the build-up starts at its trough
    (day 0); an episode rebuilding from before the start and back to normal on day 5 moves the start
    there (``cut_by``), and the same episode left out moves nothing. The cut rules themselves are
    ``test_buildups_cut.py``'s."""
    days = _series([20.0 + i for i in range(21)] + [30.0] * 40)
    episode = {"episode_id": 7, "first_day": _day(-10), "rebuild_start": _day(-10), "back_to_normal": _day(5)}
    (plain,) = buildups.find(days, days[-1][0], episodes=()).buildups
    (cut,) = buildups.find(days, days[-1][0], episodes=[episode]).buildups
    print(f"  without: {plain.start} cut_by={plain.cut_by}; with: {cut.start} cut_by={cut.cut_by}")
    assert (plain.start, plain.cut_by) == (_day(0), None)
    assert (cut.start, cut.peak, cut.cut_by) == (_day(5), _day(20), 7)
