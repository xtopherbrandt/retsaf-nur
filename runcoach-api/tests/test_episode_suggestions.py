"""``metrics/episode_suggestions.py``: the breakdown-episode suggestion rule (F035 reference section 4).

Pure unit tests over hand-built row dicts and a ``ZoneInfo``: the module imports neither
``config`` nor ``db`` nor ``sqlite3``, so no database is needed here. The fixtures are F035
reference section 6's A, B and C, built as rows in ``America/Vancouver`` with every start time at
17:00 local, which is the next UTC day in both PDT and PST: a rule that dated by the UTC day would
put every hit and run one day late and fail the literal dates asserted below.

The expected values are written by hand from the reference, never computed with the module.
"""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from runcoach_api.metrics import episode_suggestions as es
from runcoach_api.metrics.load_chart import EXCLUSION_REASONS

ZONE = ZoneInfo("America/Vancouver")
UTC = ZoneInfo("UTC")


def utc_at(day: str, hour: int = 17, minute: int = 0) -> str:
    """The stored (aware UTC) ``start_time`` of a local wall-clock time on ``day`` in ``ZONE``."""
    local = datetime.combine(date.fromisoformat(day), time(hour, minute), tzinfo=ZONE)
    return local.astimezone(UTC).isoformat()


def strava(
    activity_id, day, activity_type, name, description=None, private_note=None, deleted=False, start_time=...
):
    return {
        "activity_id": activity_id,
        "start_time": utc_at(day) if start_time is ... else start_time,
        "activity_type": activity_type,
        "name": name,
        "description": description,
        "private_note": private_note,
        "deleted_in_strava": deleted,
    }


def run(session_id, day, load_value=50.0, load_reason=None, start_time=...):
    return {
        "session_id": session_id,
        "start_time": utc_at(day) if start_time is ... else start_time,
        "load_value": load_value,
        "load_reason": load_reason,
    }


def episode(first_day, rebuild_start=None, back_to_normal=None):
    return {"first_day": first_day, "rebuild_start": rebuild_start, "back_to_normal": back_to_normal}


D = date.fromisoformat


# --- Fixture A (reference section 6) -------------------------------------------------------------

A_RUN_DAYS = [
    "2021-09-01",
    "2021-09-05",
    "2021-09-09",
    "2021-09-13",
    "2021-09-18",
    "2021-09-22",
    "2021-10-01",
    "2021-11-06",
    "2021-11-13",
    "2021-11-20",
    "2021-11-27",
    "2021-12-04",
]


def fixture_a_runs(capture_reason="declared_capture", capture_load=None):
    rows = [run(f"s{i:02d}", d) for i, d in enumerate(A_RUN_DAYS, start=1)]
    rows.append(run("cap", "2021-10-20", load_value=capture_load, load_reason=capture_reason))
    return rows


def fixture_a_strava():
    return [
        strava(101, "2021-08-01", "Virtual Run", "Still getting over the flu"),
        strava(102, "2021-09-18", "Run", "Morning Run", description="Cut short by tight calf"),
        strava(103, "2021-09-22", "Run", "Morning Run", private_note="Calf still way too tight"),
        strava(104, "2021-10-01", "Run", "Calf is still tight and sore"),
        strava(105, "2021-10-15", "Alpine Ski", "sore knees"),
        strava(106, "2021-11-06", "Run", "Walk Run #2, calf tightened up"),
        strava(107, "2021-11-27", "Run", "Calf tightened up half way"),
        strava(108, "2021-12-04", "Trail Run", "Callaghan has a sore paw"),
        strava(109, "2021-12-30", "Run", "injured", deleted=True),
    ]


def a_episode():
    return episode("2021-09-18", rebuild_start="2021-11-06")


def spans(result):
    return [(c.first_day, c.last_day) for c in result.candidates]


def hit_days(result):
    return [h.date for c in result.candidates for h in c.notes]


def test_fixture_a_serves_three_candidates():
    result = es.suggest(fixture_a_strava(), fixture_a_runs(), [], ZONE, None)

    assert result.strava_rows == 9
    assert result.notes_read is True
    assert len(result.candidates) == 3
    first, second, third = result.candidates

    assert (first.first_day, first.last_day) == (D("2021-08-01"), D("2021-08-01"))
    assert [(h.date, h.activity_id, h.matched, h.excerpt) for h in first.notes] == [
        (D("2021-08-01"), 101, ("flu",), "Still getting over the flu |  | "),
    ]
    assert first.run_gaps == ()

    assert (second.first_day, second.last_day) == (D("2021-09-18"), D("2021-11-06"))
    assert [(h.date, h.activity_id, h.matched, h.excerpt) for h in second.notes] == [
        (D("2021-09-18"), 102, ("calf",), "Morning Run | Cut short by tight calf | "),
        (D("2021-09-22"), 103, ("calf",), "Morning Run |  | Calf still way too tight"),
        (D("2021-10-01"), 104, ("calf", "sore"), "Calf is still tight and sore |  | "),
        (D("2021-11-06"), 106, ("calf",), "Walk Run #2, calf tightened up |  | "),
    ]
    assert [(g.first_day, g.last_day, g.days) for g in second.run_gaps] == [
        (D("2021-10-01"), D("2021-11-06"), 36),
    ]

    assert (third.first_day, third.last_day) == (D("2021-11-27"), D("2021-12-04"))
    assert [(h.date, h.activity_id, h.matched, h.excerpt) for h in third.notes] == [
        (D("2021-11-27"), 107, ("calf",), "Calf tightened up half way |  | "),
        (D("2021-12-04"), 108, ("sore",), "Callaghan has a sore paw |  | "),
    ]
    assert third.run_gaps == ()


def test_fixture_a_reads_no_ski_or_deleted_row():
    result = es.suggest(fixture_a_strava(), fixture_a_runs(), [], ZONE, None)
    read_ids = {h.activity_id for c in result.candidates for h in c.notes}
    assert 105 not in read_ids and 109 not in read_ids
    assert D("2021-10-15") not in hit_days(result) and D("2021-12-30") not in hit_days(result)
    # Both rows still count as stored Strava rows.
    assert result.strava_rows == 9

    # The same two rows, typed Run and not deleted, are read: the type and the flag are what drop them.
    rows = fixture_a_strava()
    rows[4] = strava(105, "2021-10-15", "Run", "sore knees")
    rows[8] = strava(109, "2021-12-30", "Run", "injured", deleted=False)
    flipped = es.suggest(rows, fixture_a_runs(), [], ZONE, None)
    flipped_ids = {h.activity_id for c in flipped.candidates for h in c.notes}
    assert {105, 109} <= flipped_ids

    # A row with no start_time (a failed row can carry one) is counted but never dated or read.
    rows = fixture_a_strava() + [strava(110, "2021-12-30", "Run", "injured", start_time=None)]
    with_null = es.suggest(rows, fixture_a_runs(), [], ZONE, None)
    assert with_null.strava_rows == 10
    assert 110 not in {h.activity_id for c in with_null.candidates for h in c.notes}


def test_a_declared_capture_does_not_end_a_run_gap():
    for reason in sorted(EXCLUSION_REASONS):
        result = es.suggest(fixture_a_strava(), fixture_a_runs(capture_reason=reason), [], ZONE, None)
        gaps = [(g.first_day, g.last_day, g.days) for c in result.candidates for g in c.run_gaps]
        assert gaps == [(D("2021-10-01"), D("2021-11-06"), 36)], reason

    # The same session counted in load is a run day and splits the gap into 19 + 17 days.
    counted = es.suggest(
        fixture_a_strava(), fixture_a_runs(capture_reason=None, capture_load=40.0), [], ZONE, None
    )
    gaps = [(g.first_day, g.last_day, g.days) for c in counted.candidates for g in c.run_gaps]
    assert gaps == [(D("2021-10-01"), D("2021-10-20"), 19), (D("2021-10-20"), D("2021-11-06"), 17)]

    # A running session the load computation could not price (another reason) is a run day too.
    unpriced = es.suggest(fixture_a_strava(), fixture_a_runs(capture_reason="no_hr"), [], ZONE, None)
    assert len([g for c in unpriced.candidates for g in c.run_gaps]) == 2


def test_fixture_a_episode_hides_the_september_candidate():
    result = es.suggest(fixture_a_strava(), fixture_a_runs(), [a_episode()], ZONE, None)
    assert spans(result) == [(D("2021-08-01"), D("2021-08-01")), (D("2021-11-27"), D("2021-12-04"))]
    assert result.strava_rows == 9 and result.notes_read is True

    # Episodes given as dates, not strings, hide the same candidate.
    as_dates = episode(D("2021-09-18"), rebuild_start=D("2021-11-06"))
    assert spans(es.suggest(fixture_a_strava(), fixture_a_runs(), [as_dates], ZONE, None)) == spans(result)

    # back_to_normal, when present, ends the covered span instead of rebuild_start (11-13 + 14 = 11-27):
    # the 11-27 hit is dropped, and the 12-04 hit, past the covered span, is served alone.
    longer = episode("2021-09-18", rebuild_start="2021-11-06", back_to_normal="2021-11-13")
    assert spans(es.suggest(fixture_a_strava(), fixture_a_runs(), [longer], ZONE, None)) == [
        (D("2021-08-01"), D("2021-08-01")),
        (D("2021-12-04"), D("2021-12-04")),
    ]


def test_since_keeps_candidates_whose_last_day_is_on_or_after_it():
    episodes = [a_episode()]
    on_last = es.suggest(fixture_a_strava(), fixture_a_runs(), episodes, ZONE, D("2021-12-04"))
    assert spans(on_last) == [(D("2021-11-27"), D("2021-12-04"))]

    after_last = es.suggest(fixture_a_strava(), fixture_a_runs(), episodes, ZONE, D("2021-12-05"))
    assert spans(after_last) == []
    assert after_last.strava_rows == 9 and after_last.notes_read is True

    # A candidate that starts before since but ends on or after it is kept whole.
    straddling = es.suggest(fixture_a_strava(), fixture_a_runs(), [], ZONE, D("2021-11-06"))
    assert spans(straddling) == [(D("2021-09-18"), D("2021-11-06")), (D("2021-11-27"), D("2021-12-04"))]
    assert len(straddling.candidates[0].notes) == 4

    assert spans(es.suggest(fixture_a_strava(), fixture_a_runs(), [], ZONE, D("2021-11-07"))) == [
        (D("2021-11-27"), D("2021-12-04")),
    ]


# --- Fixture B (reference section 6, edges) ------------------------------------------------------


def test_fourteen_days_group_fifteen_do_not():
    rows = [
        strava(201, "2022-01-01", "Run", "knee niggle"),
        strava(202, "2022-01-15", "Run", "knee again"),
        strava(203, "2022-03-01", "Run", "sore legs"),
        strava(204, "2022-03-16", "Run", "sore again"),
    ]
    result = es.suggest(rows, [], [], ZONE, None)
    assert spans(result) == [
        (D("2022-01-01"), D("2022-01-15")),
        (D("2022-03-01"), D("2022-03-01")),
        (D("2022-03-16"), D("2022-03-16")),
    ]
    assert [h.activity_id for h in result.candidates[0].notes] == [201, 202]
    assert all(c.run_gaps == () for c in result.candidates)

    # A run gap joins on the same 14-day link: its first day 14 days after a hit groups, 15 does not.
    runs = [run("r1", "2022-01-29"), run("r2", "2022-02-14")]
    linked = es.suggest(rows[:2], runs, [], ZONE, None)
    assert spans(linked) == [(D("2022-01-01"), D("2022-02-14"))]
    unlinked = es.suggest(rows[:2], [run("r1", "2022-01-30"), run("r2", "2022-02-14")], [], ZONE, None)
    assert spans(unlinked) == [(D("2022-01-01"), D("2022-01-15")), (D("2022-01-30"), D("2022-02-14"))]

    # A hit inside a longer run gap joins it and leaves the group's last day at the gap's end.
    inside = es.suggest(
        [strava(205, "2022-01-05", "Run", "knee")],
        [run("g1", "2022-01-01"), run("g2", "2022-02-15")],
        [],
        ZONE,
        None,
    )
    assert spans(inside) == [(D("2022-01-01"), D("2022-02-15"))]


def test_covered_span_edge_hides_day_15_serves_day_16():
    episodes = [episode("2022-06-01")]  # covered 2022-05-18 to 2022-06-15
    hidden = es.suggest([strava(301, "2022-06-15", "Run", "calf tight")], [], episodes, ZONE, None)
    assert spans(hidden) == []
    served = es.suggest([strava(302, "2022-06-16", "Run", "calf tight")], [], episodes, ZONE, None)
    assert spans(served) == [(D("2022-06-16"), D("2022-06-16"))]

    # The lower edge is inclusive too: 05-18 hidden, 05-17 served.
    assert spans(es.suggest([strava(303, "2022-05-18", "Run", "calf")], [], episodes, ZONE, None)) == []
    assert spans(es.suggest([strava(304, "2022-05-17", "Run", "calf")], [], episodes, ZONE, None)) == [
        (D("2022-05-17"), D("2022-05-17")),
    ]


def test_rebuild_start_ends_the_covered_span_when_back_to_normal_is_null():
    # No back_to_normal: the covered span runs to rebuild_start + 14 (07-15), not first_day + 14 (06-15).
    episodes = [episode("2022-06-01", rebuild_start="2022-07-01")]
    past_first_day = es.suggest([strava(311, "2022-06-20", "Run", "calf tight")], [], episodes, ZONE, None)
    assert spans(past_first_day) == []
    on_edge = es.suggest([strava(312, "2022-07-15", "Run", "calf tight")], [], episodes, ZONE, None)
    assert spans(on_edge) == []
    one_past = es.suggest([strava(313, "2022-07-16", "Run", "calf tight")], [], episodes, ZONE, None)
    assert spans(one_past) == [(D("2022-07-16"), D("2022-07-16"))]


# --- Fixture C (reference section 6) -------------------------------------------------------------


def test_fixture_c_one_gap_of_31_days():
    runs = [run("c1", "2026-01-18"), run("c2", "2026-02-18")]
    result = es.suggest([], runs, [], ZONE, None)
    assert result.strava_rows == 0
    assert result.notes_read is False
    assert len(result.candidates) == 1
    (candidate,) = result.candidates
    assert (candidate.first_day, candidate.last_day) == (D("2026-01-18"), D("2026-02-18"))
    assert candidate.notes == ()
    assert [(g.first_day, g.last_day, g.days) for g in candidate.run_gaps] == [
        (D("2026-01-18"), D("2026-02-18"), 31),
    ]

    # 13 days apart is no gap; 14 is.
    assert es.suggest([], [run("c1", "2026-01-18"), run("c2", "2026-01-31")], [], ZONE, None).candidates == ()
    fourteen = es.suggest([], [run("c1", "2026-01-18"), run("c2", "2026-02-01")], [], ZONE, None)
    assert [g.days for c in fourteen.candidates for g in c.run_gaps] == [14]


# --- Rule details ---------------------------------------------------------------------------------


def test_hits_are_dated_in_the_athlete_timezone():
    # 23:30 local on 2021-09-17 is 06:30 UTC on 09-18; 00:30 local on 09-18 is 07:30 UTC on 09-18.
    late = strava(401, "2021-09-17", "Run", "calf", start_time=utc_at("2021-09-17", 23, 30))
    early = strava(402, "2021-09-18", "Run", "calf", start_time=utc_at("2021-09-18", 0, 30))
    assert late["start_time"].startswith("2021-09-18T06:30")
    result = es.suggest([late, early], [], [], ZONE, None)
    assert [(h.activity_id, h.date) for h in result.candidates[0].notes] == [
        (401, D("2021-09-17")),
        (402, D("2021-09-18")),
    ]

    # Run days too: a run at 23:30 local closes a gap on its local day, not the UTC day after.
    runs = [run("t1", "2021-01-01"), run("t2", "2021-01-14", start_time=utc_at("2021-01-14", 23, 30))]
    assert es.suggest([], runs, [], ZONE, None).candidates == ()  # 13 local days, no gap

    # The same hit in another zone falls on the UTC day.
    utc_result = es.suggest([late], [], [], UTC, None)
    assert utc_result.candidates[0].notes[0].date == D("2021-09-18")


def test_matched_words_are_lowercased_deduplicated_in_order():
    row = strava(
        501,
        "2021-05-01",
        "Run",
        "Calf SORE",
        description="calf pain, sore Knee",
        private_note="PHYSIO said calf",
    )
    (candidate,) = es.suggest([row], [], [], ZONE, None).candidates
    (hit,) = candidate.notes
    assert hit.matched == ("calf", "sore", "pain", "knee", "physio")
    assert hit.excerpt == "Calf SORE | calf pain, sore Knee | PHYSIO said calf"

    # The excerpt is the first 120 characters of the joined text.
    long_row = strava(502, "2021-05-01", "Run", "x" * 100, description="calf " + "y" * 50)
    (long_candidate,) = es.suggest([long_row], [], [], ZONE, None).candidates
    assert long_candidate.notes[0].excerpt == ("x" * 100 + " | calf " + "y" * 50)[:120]
    assert len(long_candidate.notes[0].excerpt) == 120

    # Word boundaries: "hip" and "ill" need a trailing boundary, stems do not.
    stems = strava(503, "2021-05-01", "Run", "Hips, chilly, skill; injured achilles, back at it, first run")
    (stem_candidate,) = es.suggest([stems], [], [], ZONE, None).candidates
    assert stem_candidate.notes[0].matched == ("injur", "achill", "back at it", "first run")
    no_hit = strava(504, "2021-05-01", "Run", "Easy run, felt great")
    assert es.suggest([no_hit], [], [], ZONE, None).candidates == ()


def test_a_running_session_with_no_saved_load_counts_as_a_run_day():
    with_middle = [
        run("n1", "2021-03-01"),
        run("n2", "2021-03-10", load_value=None, load_reason=None),
        run("n3", "2021-03-20"),
    ]
    assert es.suggest([], with_middle, [], ZONE, None).candidates == ()

    without_middle = [with_middle[0], with_middle[2]]
    result = es.suggest([], without_middle, [], ZONE, None)
    assert [(g.first_day, g.last_day, g.days) for c in result.candidates for g in c.run_gaps] == [
        (D("2021-03-01"), D("2021-03-20"), 19),
    ]


# Every stem the reference pattern closes with a trailing \b: a longer word that begins with the
# stem is no hit, and the bare word is.
@pytest.mark.parametrize(
    ("stem", "longer", "bare"),
    [
        ("hip", "Hipster loop", "Tight hip"),
        ("tear", "Teardrop trail", "Small tear"),
        ("ill", "Illness gone", "Felt ill"),
        ("ill", "Illinois loop", "Still ill"),
        ("flu", "Fluent stride", "Got the flu"),
        ("fell", "Fellow runners", "Fell on ice"),
    ],
)
def test_a_stem_with_a_trailing_boundary_does_not_hit_a_longer_word(stem, longer, bare):
    longer_row = strava(601, "2021-05-01", "Run", longer)
    assert es.suggest([longer_row], [], [], ZONE, None).candidates == ()

    bare_row = strava(602, "2021-05-01", "Run", bare)
    (candidate,) = es.suggest([bare_row], [], [], ZONE, None).candidates
    assert candidate.notes[0].matched == (stem,)


def test_one_stored_strava_row_of_any_type_means_notes_were_read():
    result = es.suggest([strava(701, "2021-05-01", "Alpine Ski", "Powder day")], [], [], ZONE, None)
    assert result.strava_rows == 1
    assert result.notes_read is True
    assert result.candidates == ()


# The pattern's alternatives that no other test reaches: each, in a note on its own, hits and
# matches only itself. Where the pattern leaves the stem open, a longer word is used, so a trailing
# boundary added to the stem goes red too.
@pytest.mark.parametrize(
    ("text", "stem"),
    [
        ("covid", "covid"),
        ("feverish", "fever"),
        ("sciatica", "sciatic"),
        ("plantar", "plantar"),
        ("nerve", "nerve"),
        ("rehabbing", "rehab"),
        ("shins", "shin"),
        ("strained", "strain"),
        ("ankle", "ankle"),
        ("sickness", "sick"),
    ],
)
def test_each_remaining_alternative_of_the_word_pattern_hits_on_its_own(text, stem):
    row = strava(801, "2021-05-01", "Run", f"Easy jog, {text} today")
    (candidate,) = es.suggest([row], [], [], ZONE, None).candidates
    assert candidate.notes[0].matched == (stem,)


# --- Hiding: the shapes beside the single-day edges ------------------------------------------------


def test_a_candidate_that_starts_before_the_covered_span_and_ends_inside_it_is_hidden():
    episodes = [episode("2022-06-01")]  # covered 2022-05-18 to 2022-06-15
    # A run gap 05-01 to 05-20 starts before the covered span and ends inside it.
    runs = [run("p1", "2022-05-01"), run("p2", "2022-05-20")]
    assert spans(es.suggest([], runs, [], ZONE, None)) == [(D("2022-05-01"), D("2022-05-20"))]
    assert spans(es.suggest([], runs, episodes, ZONE, None)) == []
    # Hits on 05-04 and 05-18 group (14 days apart) into a span that ends on the lower edge. The
    # hide is per element, before grouping: the 05-18 hit on the edge is dropped, and the 05-04 hit,
    # outside the covered span, is served alone.
    hits = [strava(811, "2022-05-04", "Run", "calf tight"), strava(812, "2022-05-18", "Run", "calf again")]
    assert spans(es.suggest(hits, [], [], ZONE, None)) == [(D("2022-05-04"), D("2022-05-18"))]
    assert spans(es.suggest(hits, [], episodes, ZONE, None)) == [(D("2022-05-04"), D("2022-05-04"))]


def test_a_covered_note_or_gap_does_not_carry_a_later_breakdown_into_hiding():
    """Covered notes and run gaps are dropped before grouping, so what lies past the covered span
    groups on its own and is served: an element inside the span cannot chain a later one in."""
    episodes = [episode("2025-06-13", back_to_normal="2025-06-29")]  # covered 2025-05-30 to 2025-07-13
    hits = [
        strava(871, "2025-07-10", "Run", "back sore"),
        strava(872, "2025-07-21", "Run", "Dog pulled, calf tight"),
        strava(873, "2025-08-01", "Run", "knee sore"),
    ]
    # With no episode the three hits chain (11 days, then 11) into one candidate.
    assert spans(es.suggest(hits, [], [], ZONE, None)) == [(D("2025-07-10"), D("2025-08-01"))]
    # The 07-10 hit lies inside the covered span and is dropped; 07-21 and 08-01 are served.
    result = es.suggest(hits, [], episodes, ZONE, None)
    assert spans(result) == [(D("2025-07-21"), D("2025-08-01"))]
    assert [h.activity_id for h in result.candidates[0].notes] == [872, 873]
    # A run gap that touches the covered span (07-01 to 07-20) is dropped whole, and a hit 10 days
    # after its end is served alone.
    runs = [run("q1", "2025-07-01"), run("q2", "2025-07-20")]
    later = [strava(874, "2025-07-30", "Run", "calf tight")]
    assert spans(es.suggest(later, runs, [], ZONE, None)) == [(D("2025-07-01"), D("2025-07-30"))]
    after_gap = es.suggest(later, runs, episodes, ZONE, None)
    assert spans(after_gap) == [(D("2025-07-30"), D("2025-07-30"))]
    assert after_gap.candidates[0].run_gaps == ()


def test_every_stored_episode_hides_its_own_candidates_in_either_order():
    hits = [strava(821, "2022-01-10", "Run", "calf tight"), strava(822, "2022-09-10", "Run", "knee sore")]
    january, september = episode("2022-01-05"), episode("2022-09-01")
    assert len(es.suggest(hits, [], [], ZONE, None).candidates) == 2
    assert es.suggest(hits, [], [january, september], ZONE, None).candidates == ()
    assert es.suggest(hits, [], [september, january], ZONE, None).candidates == ()
    assert spans(es.suggest(hits, [], [january], ZONE, None)) == [(D("2022-09-10"), D("2022-09-10"))]
    assert spans(es.suggest(hits, [], [september], ZONE, None)) == [(D("2022-01-10"), D("2022-01-10"))]


# --- The ends of the calendar ----------------------------------------------------------------------
#
# Python's dates run from 0001-01-01 to 9999-12-31. The covered span and the grouping reach 14 days
# past a date; there they stop at the calendar's end instead of raising. A start time whose local
# date in the athlete's zone falls outside the calendar is not dated, like a null one, and still
# counts in ``strava_rows``.


def test_an_episode_in_year_one_covers_from_the_first_day_of_the_calendar():
    episodes = [episode("0001-01-01")]  # covered 0001-01-01 to 0001-01-15
    hidden = es.suggest([strava(831, "0001-01-10", "Run", "calf tight")], [], episodes, ZONE, None)
    assert spans(hidden) == []
    served = es.suggest([strava(832, "0001-01-16", "Run", "calf tight")], [], episodes, ZONE, None)
    assert spans(served) == [(D("0001-01-16"), D("0001-01-16"))]
    # It hides nothing near fixture A, two thousand years later.
    with_episode = es.suggest(fixture_a_strava(), fixture_a_runs(), episodes, ZONE, None)
    assert with_episode == es.suggest(fixture_a_strava(), fixture_a_runs(), [], ZONE, None)
    assert len(with_episode.candidates) == 3


def test_an_episode_near_the_last_day_of_the_calendar_covers_to_it():
    episodes = [episode("9999-12-01", back_to_normal="9999-12-25")]  # covered 9999-11-17 to 9999-12-31
    late = strava(841, "9999-12-31", "Run", "calf tight", start_time="9999-12-31T18:00:00+00:00")
    assert spans(es.suggest([late], [], [], ZONE, None)) == [(D("9999-12-31"), D("9999-12-31"))]
    assert spans(es.suggest([late], [], episodes, ZONE, None)) == []


def test_spans_near_the_last_day_of_the_calendar_group():
    hits = [strava(851, "9999-12-20", "Run", "calf tight"), strava(852, "9999-12-30", "Run", "calf again")]
    assert spans(es.suggest(hits, [], [], ZONE, None)) == [(D("9999-12-20"), D("9999-12-30"))]
    runs = [run("e1", "9999-12-01"), run("e2", "9999-12-30")]
    result = es.suggest(hits, runs, [], ZONE, None)
    assert spans(result) == [(D("9999-12-01"), D("9999-12-30"))]
    assert [(g.first_day, g.last_day, g.days) for g in result.candidates[0].run_gaps] == [
        (D("9999-12-01"), D("9999-12-30"), 29),
    ]


@pytest.mark.parametrize(
    ("start_time", "zone"),
    [
        pytest.param("0001-01-01T03:00:00+00:00", ZONE, id="year-one-west-of-utc"),
        pytest.param("9999-12-31T23:00:00+00:00", ZoneInfo("Asia/Tokyo"), id="year-9999-east-of-utc"),
    ],
)
def test_a_start_time_whose_local_date_is_off_the_calendar_is_not_dated(start_time, zone):
    off = strava(861, "2021-05-01", "Run", "calf tight", start_time=start_time)
    result = es.suggest([off], [], [], zone, None)
    assert result.candidates == ()
    assert result.strava_rows == 1
    # A run at that instant makes no run day: the two dated runs around it still make one gap.
    dated = [run("o1", "2021-05-01"), run("o2", "2021-06-01")]
    with_off = es.suggest([], [*dated, run("o3", "2021-05-01", start_time=start_time)], [], zone, None)
    assert with_off == es.suggest([], dated, [], zone, None)
    assert [len(c.run_gaps) for c in with_off.candidates] == [1]
    # The same instant in UTC is on the calendar and is dated.
    (candidate,) = es.suggest([off], [], [], UTC, None).candidates
    assert candidate.first_day == D(start_time[:10])
