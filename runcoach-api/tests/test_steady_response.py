"""F037 AC1 to AC5: the per-run steady-stretch summary (reference sections 2 to 5).

``metrics.steady_response`` reads the counted-segment stream ``session_features.segment_rows``
returns, cuts it into one-minute blocks (reference section 3), marks the steady minutes (section 4)
and builds the per-run summary with its band minutes and decoupling (section 5).

Every expected count below was derived from the reference text and the feature's acceptance
criteria, not from this module: the planning re-measure of 2026-11-18 computed each AC number with
an independent reading of the reference (68 of 68 matched) and the tables here copy those numbers.

The constructed streams hold these axes fixed unless a test says otherwise: ``dt`` 1 s per segment,
flat ground (``i`` 0, ``graded`` true, ``g`` 1), heart rate 145, GAP pace 300 s/km, no moving gap,
no excluded HR, and the stream starting at ``t`` 0. Each segment carries every key ``segment_rows``
sets.
"""

from __future__ import annotations

import json
import math

import pytest
from runcoach_api.metrics import gap
from runcoach_api.metrics import steady_response as SR

RUN_1HZ_STRAP = {"sport": "running", "recording_interval": "1hz", "hr_source": "chest_strap"}


def seg(
    t: float,
    *,
    dt: object = 1.0,
    pace: float = 300.0,
    hr: object = 145.0,
    i: object = 0.0,
    graded: bool = True,
    g: object = 1.0,
    moving_gap: bool = False,
    hr_excluded: bool = False,
    v_actual: object = None,
) -> dict:
    """One counted segment, keyed as ``segment_rows`` keys it, at GAP pace ``pace`` (s/km)."""
    if v_actual is None:
        v_actual = 1000.0 / pace / g
    return {
        "t_start": float(t),
        "dt": dt,
        "s_start": 0.0,
        "contributed_m": 0.0,
        "v_actual": v_actual,
        "speed": v_actual,
        "i": i,
        "graded": graded,
        "clamped": False,
        "g": g,
        "block_id": 0,
        "heart_rate": hr,
        "hr_excluded": hr_excluded,
        "moving_gap": moving_gap,
        "gps_degraded": False,
    }


def segs(n: int, start: float, **kw) -> list[dict]:
    """``n`` consecutive 1 s segments from ``start``."""
    return [seg(start + k, **kw) for k in range(n)]


def summary(segments: list[dict], session: dict | None = None) -> dict | None:
    return SR.summarize(session or RUN_1HZ_STRAP, lambda: segments)


def steady(segments: list[dict]) -> int:
    body = summary(segments)
    assert body is not None and body["status"] == "computed"
    return body["steady_minutes"]


def block(
    minute: float,
    pace: float = 300.0,
    *,
    max_grade: float | None = 0.0,
    ungraded_share: float = 0.0,
    chain: int = 0,
    hr: float = 145.0,
) -> SR.Block:
    return SR.Block(
        minute=minute,
        t=60.0,
        gap_pace_s_km=pace,
        hr=hr,
        max_grade=max_grade,
        ungraded_share=ungraded_share,
        ef=(60000.0 / pace) / hr,
        chain=chain,
    )


# AC1 ---------------------------------------------------------------------------------------------


def test_ac1_2400_segments_give_40_blocks_and_29_steady_minutes():
    stream = segs(2400, 0)
    blocks = SR.minute_blocks(stream)
    assert len(blocks) == 40
    assert len({b.chain for b in blocks}) == 1
    flags = SR.steady_flags(blocks)
    assert [round(b.minute) for b, f in zip(blocks, flags) if f] == list(range(10, 39))
    body = summary(stream)
    assert body["status"] == "computed"
    assert body["steady_minutes"] == 29
    assert body["band_minutes"] == 29
    assert body["rules_version"] == 2


def test_ac1_2399_segments_drop_the_partial_block():
    stream = segs(2399, 0)
    assert len(SR.minute_blocks(stream)) == 39
    assert steady(stream) == 28


# F038 AC1, the body half: every steady minute is saved ------------------------------------------


def _off_band_stream() -> list[dict]:
    """The 40-block AC1 stream with minutes 25-34 moved to 320 s/km, outside the fixed band.

    It holds still: flat ground, heart rate 145, 1 s ``dt``, no break, one chain. 320 against 300 is
    6.7 % (and 300 against 320 is 6.25 %), so the neighbour rule un-steadies 24, 25, 34 and 35;
    26-33 stay steady at 320. The expected minutes below were written from that reading of the
    rule, before the code.
    """
    return [seg(t, pace=320.0 if 1500 <= t < 2100 else 300.0) for t in range(2400)]


EXPECTED_STEADY = list(range(10, 24)) + list(range(26, 34)) + list(range(36, 39))
EXPECTED_BAND = list(range(10, 24)) + list(range(36, 39))


def test_ac1_steady_lists_every_steady_minute_unrounded_in_time_order():
    body = summary(_off_band_stream())
    assert body["status"] == "computed"
    steady_list = body["steady"]
    print(f"[slice compared] steady minutes={[m['minute'] for m in steady_list]}")
    assert [m["minute"] for m in steady_list] == [float(m) for m in EXPECTED_STEADY]
    for m in steady_list:
        assert set(m) == {"minute", "gap_pace_s_km", "hr", "ef"}
        pace = 320.0 if 26 <= m["minute"] <= 33 else 300.0
        assert m["gap_pace_s_km"] == pytest.approx(pace)
        assert m["hr"] == 145.0
        assert m["ef"] == pytest.approx((60000.0 / pace) / 145.0)

    # Unrounded: a 145.4 bpm stream keeps 145.4 in every steady minute.
    odd = summary(segs(2400, 0, hr=145.4))
    assert len(odd["steady"]) == 29
    assert all(m["hr"] == pytest.approx(145.4) and m["hr"] != 145.0 for m in odd["steady"])


def test_the_band_is_the_in_band_subset_of_steady_in_the_same_order():
    body = summary(_off_band_stream())
    print(f"[slice compared] band minutes={[m['minute'] for m in body['band']]}")
    assert [m["minute"] for m in body["band"]] == [float(m) for m in EXPECTED_BAND]
    assert [m for m in body["steady"] if 285 <= m["gap_pace_s_km"] < 315] == body["band"]
    assert body["band_minutes"] == 17
    assert body["decoupling_pct"] is None
    assert body["decoupling_unavailable"] == "too_few_band_minutes"

    # Every steady minute in band: the two lists are equal.
    whole = summary(segs(2400, 0))
    assert whole["steady"] == whole["band"] and len(whole["band"]) == 29

    # The band edges: 285.0 is in the band, 315.0 is not; both are steady minutes.
    at_from = summary(segs(2400, 0, pace=285.0))
    at_to = summary(segs(2400, 0, pace=315.0))
    assert len(at_from["steady"]) == len(at_to["steady"]) == 29
    assert at_from["band"] == at_from["steady"]
    assert at_to["band"] == [] and at_to["band_minutes"] == 0


def test_steady_minutes_counts_the_steady_list():
    streams = {
        "off band": _off_band_stream(),
        "whole": segs(2400, 0),
        "partial": segs(2399, 0),
        "no steady minute": segs(2400, 0, graded=False),
    }
    counts = {}
    for name, stream in streams.items():
        body = summary(stream)
        assert body["status"] == "computed"
        assert body["steady_minutes"] == len(body["steady"])
        assert body["band_minutes"] == len(body["band"])
        counts[name] = body["steady_minutes"]
    print(f"[slice compared] {counts}")
    assert counts == {"off band": 25, "whole": 29, "partial": 28, "no steady minute": 0}
    empty = summary(streams["no steady minute"])
    assert (empty["steady"], empty["band"]) == ([], [])


def test_a_body_that_is_not_computed_has_an_empty_steady_list():
    for session, loader, status in (
        (_session("smart", "chest_strap"), _raises, "not_1hz"),
        (_session("1hz", "wrist_ppg"), _raises, "not_chest_strap"),
        (_session("1hz", "chest_strap"), list, "no_segments"),
    ):
        body = SR.summarize(session, loader)
        assert body["status"] == status
        assert body["steady"] == [] and body["band"] == []
        assert body["rules_version"] == 2


# AC2 (changes strictly inside minute 20, at offset 30 s) -----------------------------------------


def test_ac2_a_6s_break_inside_minute_20_gives_26():
    # an uncounted 6 s break: the next segment starts 6 s after the previous one ended
    stream = segs(1230, 0) + segs(1170, 1236)
    blocks = SR.minute_blocks(stream)
    assert len(blocks) == 39  # 20 before, 19 after, the shifted tail ends in a partial block
    assert len({b.chain for b in blocks}) == 2
    assert steady(stream) == 26


def test_ac2_a_segment_without_hr_inside_minute_20_gives_26():
    stream = segs(1230, 0) + [seg(1230, hr=None)] + segs(1169, 1231)
    assert steady(stream) == 26


def test_ac2_a_moving_gap_inside_minute_20_gives_26():
    stream = segs(1230, 0) + [seg(1230, dt=6.0, moving_gap=True)] + segs(1170, 1236)
    assert steady(stream) == 26


def test_ac2_minute_20_six_percent_slower_gives_26():
    stream = segs(1200, 0) + segs(60, 1200, pace=318.0) + segs(1140, 1260)
    assert steady(stream) == 26  # blocks 19, 20 and 21 fail the neighbour test


def test_ac2_minute_20_ungraded_gives_28():
    stream = segs(1200, 0) + segs(60, 1200, graded=False) + segs(1140, 1260)
    assert steady(stream) == 28


def test_ac2_minute_20_at_4pct_grade_with_gap_held_gives_28():
    # GAP pace is held at 300 (v_actual * g fixed): only minute 20's grade fails it. Holding RAW
    # pace at 300 instead would make minute 20's GAP pace about 242.6 s/km and give 26.
    g4 = gap.g(0.04)
    stream = segs(1200, 0) + segs(60, 1200, i=0.04, g=g4) + segs(1140, 1260)
    blocks = SR.minute_blocks(stream)
    assert blocks[20].max_grade == pytest.approx(0.04)
    assert blocks[20].gap_pace_s_km == pytest.approx(300.0)
    assert steady(stream) == 28


def test_ac2_minute_20_four_percent_slower_gives_29():
    stream = segs(1200, 0) + segs(60, 1200, pace=312.0) + segs(1140, 1260)
    assert steady(stream) == 29


def test_a_neighbour_exactly_5_percent_away_is_within():
    # The tolerance is relative to the minute under test: 315 against 300 is exactly 0.05 for the
    # neighbours (steady, by <=); 300 against 315 is 0.0476 for minute 20 itself.
    blocks = [block(18), block(19), block(20, 315.0), block(21), block(22)]
    assert abs(315.0 - 300.0) / 300.0 == SR.PACE_TOL
    assert SR.steady_flags(blocks)[1:4] == [True, True, True]
    over = [block(18), block(19), block(20, 315.0001), block(21), block(22)]
    assert SR.steady_flags(over)[1:4] == [False, True, False]


def test_a_break_on_the_minute_boundary_keeps_the_chain():
    # a 6 s break whose next segment starts just as block 19 closed: nothing is dropped
    stream = segs(1200, 0) + segs(1200, 1206)
    blocks = SR.minute_blocks(stream)
    assert len(blocks) == 40
    assert len({b.chain for b in blocks}) == 1
    assert steady(stream) == 29


def test_a_moving_gap_on_the_minute_boundary_gives_27():
    stream = segs(1200, 0) + [seg(1200, dt=6.0, moving_gap=True)] + segs(1200, 1206)
    blocks = SR.minute_blocks(stream)
    assert len(blocks) == 40
    assert len({b.chain for b in blocks}) == 2
    assert steady(stream) == 27


# AC3 ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("pace", "band"), [(284.9, 0), (285.0, 29), (314.9, 29), (315.0, 0)])
def test_ac3_band_edges_whole_stream(pace, band):
    body = summary(segs(2400, 0, pace=pace))
    assert body["steady_minutes"] == 29
    assert body["band_minutes"] == band
    # The stream at 315.0 computes 315.00000000000006 (outside under < and <= alike), so the band's
    # comparisons are also pinned at the exact edge values.
    assert SR.in_band(pace) is bool(band)


def test_ac3_minute_9_99_is_not_steady_and_10_0_is():
    assert SR.steady_flags([block(8.99), block(9.99), block(10.99)])[1] is False
    assert SR.steady_flags([block(9.0), block(10.0), block(11.0)])[1] is True


def test_ac3_max_grade_edge():
    assert SR.steady_flags([block(11), block(12, max_grade=0.03), block(13)])[1] is True
    assert SR.steady_flags([block(11), block(12, max_grade=0.0301), block(13)])[1] is False
    assert SR.steady_flags([block(11), block(12, max_grade=None), block(13)])[1] is False


def test_ac3_ungraded_share_edge():
    assert SR.steady_flags([block(11), block(12, ungraded_share=0.20), block(13)])[1] is True
    assert SR.steady_flags([block(11), block(12, ungraded_share=0.21), block(13)])[1] is False


# AC4 ---------------------------------------------------------------------------------------------


def _raises():
    raise AssertionError("records were read")


def _session(interval, source, sport="running"):
    return {"sport": sport, "recording_interval": interval, "hr_source": source}


# A body that is not computed carries no fade key (F040 reference section 2): equality with this
# dict, which has none, pins that.
NULL_BODY = {
    "rules_version": 2,
    "steady_minutes": None,
    "band_minutes": None,
    "steady": [],
    "band": [],
    "decoupling_pct": None,
    "decoupling_unavailable": None,
}


def test_ac4_statuses_in_reference_order():
    cases = [
        (_session("smart", "chest_strap"), _raises, "not_1hz"),
        (_session("irregular", "chest_strap"), _raises, "not_1hz"),
        (_session(None, "chest_strap"), _raises, "not_1hz"),
        (_session("1hz", "wrist_ppg"), _raises, "not_chest_strap"),
        (_session("1hz", "chest_strap"), list, "no_segments"),
        (_session("smart", "wrist_ppg"), _raises, "not_1hz"),
    ]
    statuses = []
    for session, loader, status in cases:
        body = SR.summarize(session, loader)
        statuses.append(body["status"])
        assert body == {**NULL_BODY, "status": status}
    assert statuses == [
        "not_1hz",
        "not_1hz",
        "not_1hz",
        "not_chest_strap",
        "no_segments",
        "not_1hz",
    ]


def test_ac4_the_first_two_statuses_read_no_segments():
    calls = []

    def loader():
        calls.append(1)
        raise AssertionError("records were read")

    for session in (
        _session("smart", "chest_strap"),
        _session("irregular", "chest_strap"),
        _session(None, "chest_strap"),
        _session("1hz", "wrist_ppg"),
        _session("1hz", None),
    ):
        assert SR.summarize(session, loader)["status"] in {"not_1hz", "not_chest_strap"}
    assert calls == []


def test_a_non_running_session_gets_no_summary():
    calls = []
    for sport in ("cycling", "walking", None):
        assert SR.summarize(_session("1hz", "chest_strap", sport), lambda: calls.append(1)) is None
    assert calls == []


# AC5 ---------------------------------------------------------------------------------------------


def _ac5_stream(band_hrs: list[float]) -> list[dict]:
    """Chain A: 15 minutes at 330 s/km, HR 145 (minutes 10 to 13 steady, outside the band, at an EF
    of about 1.254). One HR-less segment ends that chain. Chain B at 300 s/km: an end block, one
    band minute per entry of ``band_hrs``, an end block."""
    out = segs(900, 0, pace=330.0)
    out.append(seg(900, hr=None))
    t = 901
    for hr in [145.0, *band_hrs, 145.0]:
        out += segs(60, t, hr=hr)
        t += 60
    return out


HR_EF_140 = 200.0 / 1.40  # 300 s/km is 200 m/min
HR_EF_133 = 200.0 / 1.33


def test_ac5_19_band_minutes_have_no_decoupling():
    body = summary(_ac5_stream([HR_EF_140] * 10 + [HR_EF_133] * 9))
    assert body["steady_minutes"] == 4 + 19
    assert body["band_minutes"] == 19
    assert body["decoupling_pct"] is None
    assert body["decoupling_unavailable"] == "too_few_band_minutes"


def test_ac5_20_band_minutes_decouple_5_0():
    body = summary(_ac5_stream([HR_EF_140] * 10 + [HR_EF_133] * 10))
    assert body["steady_minutes"] == 4 + 20
    assert body["band_minutes"] == 20
    x = body["decoupling_pct"]
    assert round(x, 1) == 5.0
    assert abs(x - 5.0) < 1e-9
    assert body["decoupling_unavailable"] is None


def test_ac5_21_band_minutes_first_half_is_the_first_10():
    # an 11-minute first half would give about 4.566
    body = summary(_ac5_stream([HR_EF_140] * 10 + [HR_EF_133] * 11))
    assert body["band_minutes"] == 21
    assert abs(body["decoupling_pct"] - 5.0) < 1e-9


# Adversarial inputs ------------------------------------------------------------------------------


@pytest.mark.parametrize("dt", [0.0, -1.0, math.nan, math.inf, None, "absent"])
def test_a_degenerate_dt_drops_the_block(dt):
    bad = seg(1230)
    if dt == "absent":
        del bad["dt"]
    else:
        bad["dt"] = dt
    # The next segment starts at 1230 whatever dt says, so no break follows the bad segment: the
    # dt screen alone drops the block (a later start would let the break rule drop it instead).
    stream = segs(1230, 0) + [bad] + segs(1169, 1230)
    blocks = SR.minute_blocks(stream)
    assert len(blocks) == 39
    assert len({b.chain for b in blocks}) == 2
    assert steady(stream) == 26


@pytest.mark.parametrize(
    "change",
    [
        {"hr_excluded": True},
        {"hr": None},
        {"hr": math.nan},
        {"g": math.nan},
        {"v_actual": math.nan},
        {"i": math.nan},
    ],
)
def test_a_degenerate_segment_drops_the_block_and_ends_the_chain(change):
    stream = segs(1230, 0) + [seg(1230, **change)] + segs(1169, 1231)
    blocks = SR.minute_blocks(stream)
    assert len(blocks) == 39
    assert len({b.chain for b in blocks}) == 2
    assert all(b.max_grade is not None and not math.isnan(b.max_grade) for b in blocks)
    assert steady(stream) == 26


def test_a_block_with_no_gap_distance_is_dropped():
    stream = segs(1200, 0) + segs(60, 1200, v_actual=0.0) + segs(1140, 1260)
    blocks = SR.minute_blocks(stream)
    assert len(blocks) == 39
    assert len({b.chain for b in blocks}) == 2
    assert steady(stream) == 9 + 17


def test_every_segment_ungraded_gives_no_steady_minute():
    stream = segs(2400, 0, graded=False)
    assert all(b.max_grade is None for b in SR.minute_blocks(stream))
    body = summary(stream)
    assert body["status"] == "computed"
    assert body["steady_minutes"] == 0


def test_an_empty_stream_is_no_segments():
    assert summary([])["status"] == "no_segments"
    assert SR.minute_blocks([]) == []


def test_59_seconds_of_segments_give_no_block():
    body = summary(segs(59, 0))
    assert SR.minute_blocks(segs(59, 0)) == []
    assert body["status"] == "computed"
    assert (body["steady_minutes"], body["band_minutes"], body["band"]) == (0, 0, [])


def test_the_body_round_trips_through_json():
    body = summary(_ac5_stream([HR_EF_140] * 10 + [HR_EF_133] * 10))
    assert json.loads(json.dumps(body, allow_nan=False)) == body
    first = body["band"][0]
    assert set(first) == {"minute", "gap_pace_s_km", "hr", "ef"}
    assert first["gap_pace_s_km"] == pytest.approx(300.0)
    assert first["ef"] == pytest.approx(1.40)
    assert body["steady"] and set(body["steady"][0]) == {"minute", "gap_pace_s_km", "hr", "ef"}
    for status_session in (_session("smart", "chest_strap"), RUN_1HZ_STRAP):
        other = SR.summarize(status_session, list)
        assert json.loads(json.dumps(other, allow_nan=False)) == other


def test_rules_constants():
    assert (SR.BLOCK_S, SR.MIN_MINUTE, SR.UNGRADED_MAX, SR.GRADE_MAX, SR.PACE_TOL) == (
        60.0,
        10.0,
        0.20,
        0.03,
        0.05,
    )
    assert (SR.BAND_FROM_S_KM, SR.BAND_TO_S_KM, SR.DECOUPLING_MIN_BAND_MINUTES) == (285.0, 315.0, 20)
    assert SR.RULES_VERSION == 2


def test_band_minutes_keep_their_unrounded_hr_through_the_served_week():
    """A 1 Hz stream at 145.4 bpm: each saved band minute keeps 145.4 (not ``round(hr)``), and the
    week served from the saved body reads 145.4. Every other stream here runs at a whole-number
    heart rate, so a rounded band ``hr`` would pass them all."""
    from datetime import date
    from zoneinfo import ZoneInfo

    from runcoach_api.metrics import response_weeks

    hr = 145.4
    v = 1000.0 / 300.0
    segments = [
        {
            "t_start": float(k),
            "dt": 1.0,
            "v_actual": v,
            "i": 0.0,
            "graded": True,
            "g": 1.0,
            "heart_rate": hr,
            "hr_excluded": False,
            "moving_gap": False,
        }
        for k in range(2400)
    ]
    body = SR.summarize(RUN_1HZ_STRAP, lambda: segments)
    assert body is not None and body["status"] == "computed"
    saved = json.loads(json.dumps(body, allow_nan=False))  # as the store round-trips it
    print(f"[slice compared] band_minutes={saved['band_minutes']} band hr values={sorted({m['hr'] for m in saved['band']})}")
    assert saved["band_minutes"] == 29
    assert all(m["hr"] == pytest.approx(hr) for m in saved["band"])

    reply = response_weeks.weekly(
        [{"session_id": "s1", "start_time": "2026-11-03T07:00:00+00:00", "body": saved}],
        ZoneInfo("UTC"),
        date(2026, 11, 2),
        date(2026, 11, 8),
        rules_version=SR.RULES_VERSION,
    )
    week = reply["weeks"][0]
    print(f"[slice compared] week={week}")
    assert week["hr_at_reference_bpm"] == 145.4


def test_both_tied_band_edges_are_divided_not_multiplied_by_a_reciprocal():
    # The fast edge (inclusive). At T 243 the two forms differ by one ulp: 243 / 0.88 is
    # 276.1363636363636 and 243 * (1 / 0.88) is 276.1363636363637. A pace exactly on the divided
    # edge is in the band.
    t = 243.0
    edge = t / SR.TIED_TO_FRACTION
    reciprocal = t * (1 / SR.TIED_TO_FRACTION)
    print(f"[slice compared] fast: divided={edge!r} reciprocal={reciprocal!r}")
    assert edge == 276.1363636363636 and reciprocal > edge
    assert SR.in_tied_band(276.1363636363636, t)
    assert not SR.in_tied_band(math.nextafter(edge, 0.0), t)

    # The slow edge (exclusive). At T 347.1808377838783 the two forms differ by one ulp:
    # T / 0.80 is 433.97604722984784 and T * (1 / 0.80) is 433.9760472298479. A pace exactly on the
    # divided edge is out of the band; the pace one ulp faster is in it.
    t = 347.1808377838783
    edge = t / SR.TIED_FROM_FRACTION
    reciprocal = t * (1 / SR.TIED_FROM_FRACTION)
    print(f"[slice compared] slow: divided={edge!r} reciprocal={reciprocal!r}")
    assert edge == 433.97604722984784 and reciprocal > edge
    assert not SR.in_tied_band(433.97604722984784, t)
    assert SR.in_tied_band(math.nextafter(edge, 0.0), t)


# F040 AC1 and AC3: the fade is saved in the computed body (F040 reference section 2) ------------

# GAP pace is held at 300 s/km throughout, so a block's ef is (60000 / 300) / hr = 200 / hr. These
# heart rates give ef 1.40 and 1.33 exactly up to rounding: 200 / 1.40 = 142.857... bpm and
# 200 / 1.33 = 150.375... bpm.
HR_EF_140 = 200.0 / 1.40
HR_EF_133 = 200.0 / 1.33
#: The steep grade every non-target minute carries: above GRADE_MAX (0.03), so the minute is not
#: steady. Its GAP pace stays 300 (``g`` is 1), so the target minutes' neighbour rule still holds.
STEEP_I = 0.05
FIRST_TARGET = range(10, 18)  # 8 minutes, all < 100 / 3
FINAL_TARGET = range(70, 82)  # 12 minutes, all >= 200 / 3


def _fade_stream(first_minutes, final_minutes) -> list[dict]:
    """A 100-minute 1 Hz stream (6000 one-second segments, blocks at minutes 0 to 99, so S = 100).

    The minutes in ``first_minutes`` run at ``HR_EF_140`` and those in ``final_minutes`` at
    ``HR_EF_133``, on flat ground: those are the steady minutes. Every other minute is graded at
    ``STEEP_I`` and runs at 145 bpm, so it is not steady and enters neither third."""
    out = []
    for k in range(6000):
        m = k // 60
        if m in first_minutes:
            out.append(seg(k, hr=HR_EF_140))
        elif m in final_minutes:
            out.append(seg(k, hr=HR_EF_133))
        else:
            out.append(seg(k, i=STEEP_I))
    return out


def _run(timer_s=None, duration_s=None) -> dict:
    return {**RUN_1HZ_STRAP, "timer_time_s": timer_s, "duration_s": duration_s}


def test_f040_ac1_a_100_minute_run_saves_its_fade_at_rules_version_2():
    body = SR.summarize(_run(6000), lambda: _fade_stream(FIRST_TARGET, FINAL_TARGET))
    saved = json.loads(json.dumps(body, allow_nan=False))  # as the store round-trips it
    print(f"[slice compared] status={saved['status']} steady={saved['steady_minutes']} fade={saved['fade']} "
          f"unavailable={saved['fade_unavailable']} counts={saved['fade_minutes']}")
    assert saved["rules_version"] == 2 == SR.RULES_VERSION
    assert saved["status"] == "computed"
    assert saved["steady_minutes"] == 20
    assert [round(m["minute"]) for m in saved["steady"]] == [*FIRST_TARGET, *FINAL_TARGET]
    fade = saved["fade"]
    assert abs(fade["fade_pct"] - 5.0) < 1e-9
    assert abs(fade["ef_first"] - 1.40) < 1e-9
    assert abs(fade["ef_final"] - 1.33) < 1e-9
    assert (fade["minutes_first"], fade["minutes_final"]) == (8, 12)
    assert fade["minutes_total"] == 100
    assert abs(fade["median_steady_gap_s_km"] - 300.0) < 1e-9
    assert saved["fade_unavailable"] is None
    assert saved["fade_minutes"] is None


def test_f040_ac3_5399_s_of_timer_is_a_short_run():
    body = SR.summarize(_run(5399, 6000), lambda: _fade_stream(FIRST_TARGET, FINAL_TARGET))
    assert body["status"] == "computed"
    assert (body["fade"], body["fade_unavailable"], body["fade_minutes"]) == (None, "short_run", None)
    # The steady half of the body is unchanged by the fade.
    assert body["steady_minutes"] == 20


def test_f040_ac3_5400_s_is_judged():
    body = SR.summarize(_run(5400), lambda: _fade_stream(FIRST_TARGET, FINAL_TARGET))
    assert body["fade_unavailable"] is None
    assert abs(body["fade"]["fade_pct"] - 5.0) < 1e-9


def test_f040_ac3_a_null_timer_falls_back_to_the_summary_duration():
    def stream():
        return _fade_stream(FIRST_TARGET, FINAL_TARGET)

    judged = SR.summarize(_run(None, 6000), stream)
    assert judged["fade_unavailable"] is None and abs(judged["fade"]["fade_pct"] - 5.0) < 1e-9
    neither = SR.summarize(_run(None, None), stream)
    assert (neither["fade"], neither["fade_unavailable"]) == (None, "short_run")
    # No key at all reads as None: a session mapping without the two keys is a short run.
    absent = SR.summarize(RUN_1HZ_STRAP, stream)
    assert (absent["fade"], absent["fade_unavailable"]) == (None, "short_run")
    # A timer stored as text is not a timer: it falls back to the summary's duration.
    text_timer = SR.summarize(_run("6000", None), stream)
    assert text_timer["fade_unavailable"] == "short_run"
    text_timer_with_duration = SR.summarize(_run("6000", 6000), stream)
    assert text_timer_with_duration["fade_unavailable"] is None


def test_f040_ac3_too_few_equal_pace_minutes_keep_both_counts():
    body = SR.summarize(_run(6000), lambda: _fade_stream(FIRST_TARGET, range(70, 74)))
    saved = json.loads(json.dumps(body, allow_nan=False))
    print(f"[slice compared] fade={saved['fade']} unavailable={saved['fade_unavailable']} "
          f"counts={saved['fade_minutes']}")
    assert saved["fade"] is None
    assert saved["fade_unavailable"] == "too_few_minutes"
    assert saved["fade_minutes"] == {"first": 8, "final": 4}


def test_f040_a_body_that_is_not_computed_has_no_fade_key():
    fade_keys = {"fade", "fade_unavailable", "fade_minutes"}
    for session, loader, status in (
        ({**_session("smart", "chest_strap"), "timer_time_s": 6000}, _raises, "not_1hz"),
        ({**_session("1hz", "wrist_ppg"), "timer_time_s": 6000}, _raises, "not_chest_strap"),
        ({**_session("1hz", "chest_strap"), "timer_time_s": 6000}, list, "no_segments"),
    ):
        body = SR.summarize(session, loader)
        assert body["status"] == status
        assert not fade_keys & set(body), body
    computed = SR.summarize(_run(6000), lambda: _fade_stream(FIRST_TARGET, FINAL_TARGET))
    assert fade_keys <= set(computed)
