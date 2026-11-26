"""``metrics/real_effort.py`` and ``metrics/buildup_events.py``: a race's effort and the race and
episode windows of one build-up (F041 reference section 6).

Pure unit tests over hand-built dicts shaped as the db reader returns them: race rows carry
``local_date``, ``name``, ``distance_m``, ``duration_s``, ``avg_heart_rate``, ``hr_source`` and
``threshold_hr_bpm``; episodes carry ``episode_id``, ``first_day``, ``cause`` and ``body_site``.
"""

from __future__ import annotations

import math
from datetime import date, timedelta

from runcoach_api.metrics import buildup_events
from runcoach_api.metrics.real_effort import effort

START = date(2025, 1, 6)
PEAK = date(2025, 4, 1)


def _race(day: date, name: str = "race", *, avg_hr=150, hr_source="chest_strap", threshold=170) -> dict:
    return {
        "local_date": day.isoformat(),
        "name": name,
        "distance_m": 10000.0,
        "duration_s": 2700.0,
        "avg_heart_rate": avg_hr,
        "hr_source": hr_source,
        "threshold_hr_bpm": threshold,
    }


def _episode(episode_id: int, day: date, *, cause="overuse", body_site="calf") -> dict:
    return {
        "episode_id": episode_id,
        "first_day": day.isoformat(),
        "rebuild_start": None,
        "back_to_normal": None,
        "cause": cause,
        "body_site": body_site,
    }


def _names(races: list[dict]) -> list[str]:
    return [race["name"] for race in races]


def _ids(entries: list[dict]) -> list[int]:
    return [entry["episode_id"] for entry in entries]


# --- AC8: races ---------------------------------------------------------------------------------


def test_ac8_a_race_at_peak_plus_28_is_listed_and_29_is_not():
    end = buildup_events.window_end(PEAK, None)
    assert end == PEAK + timedelta(days=28)
    rows = [
        _race(START - timedelta(days=1), "before start"),
        _race(START, "on start"),
        _race(PEAK + timedelta(days=28), "plus 28"),
        _race(PEAK + timedelta(days=29), "plus 29"),
    ]
    races = buildup_events.races(rows, START, end)
    assert _names(races) == ["on start", "plus 28"]
    listed = races[1]
    assert listed == {
        "date": PEAK + timedelta(days=28),
        "name": "plus 28",
        "distance_m": 10000.0,
        "duration_s": 2700.0,
        "avg_heart_rate": 150,
        "effort": "below",
    }


def test_ac8_a_race_after_the_next_start_belongs_to_the_next_build_up():
    next_start = PEAK + timedelta(days=10)
    next_peak = next_start + timedelta(days=60)
    end = buildup_events.window_end(PEAK, next_start)
    assert end == next_start - timedelta(days=1)
    rows = [
        _race(PEAK + timedelta(days=9), "inside"),
        _race(next_start + timedelta(days=2), "after next start"),
    ]
    assert _names(buildup_events.races(rows, START, end)) == ["inside"]
    next_end = buildup_events.window_end(next_peak, None)
    assert _names(buildup_events.races(rows, next_start, next_end)) == ["after next start"]
    # A next start later than peak + 28 leaves the 28-day window in charge.
    assert buildup_events.window_end(PEAK, PEAK + timedelta(days=40)) == PEAK + timedelta(days=28)
    assert buildup_events.window_end(PEAK, PEAK + timedelta(days=29)) == PEAK + timedelta(days=28)
    assert buildup_events.window_end(PEAK, PEAK + timedelta(days=28)) == PEAK + timedelta(days=27)


def test_ac8_153_against_170_is_real_and_152_is_below():
    # 10 x 153 = 1530 >= 9 x 170 = 1530; 10 x 152 = 1520 < 1530.
    assert effort("chest_strap", 153, 170) == "real"
    assert effort("chest_strap", 152, 170) == "below"
    assert effort("chest_strap", 153.0, 170.0) == "real"
    assert effort("chest_strap", 152.9, 170) == "below"
    # The compare is exact: a float a hair under 153 is below, though 0.9 x 170 rounds to it.
    assert effort("chest_strap", math.nextafter(153.0, 0.0), 170) == "below"
    rows = [_race(PEAK, "real one", avg_hr=153), _race(PEAK, "below one", avg_hr=152)]
    races = buildup_events.races(rows, START, buildup_events.window_end(PEAK, None))
    assert [race["effort"] for race in races] == ["real", "below"]


def test_ac8_the_90_percent_line_is_exact_not_float():
    # 0.9 x 107 in floats is 96.3 exactly as printed, but the float 96.3 sits a hair under the
    # exact 9/10 x 107 = 96.3: the exact compare says below where a float compare would say real.
    assert 96.3 >= 0.9 * 107
    assert effort("chest_strap", 96.3, 107) == "below"
    assert effort("chest_strap", 91.8, 102) == "below"
    # The same lines in whole tenths of a beat, as integers, are on the line and real.
    assert effort("chest_strap", 963, 1070) == "real"


def test_ac8_wrist_hr_is_unknown():
    assert effort("wrist_ppg", 160, 170) == "unknown"
    assert effort(None, 160, 170) == "unknown"
    rows = [_race(PEAK, "wrist", avg_hr=160, hr_source="wrist_ppg")]
    races = buildup_events.races(rows, START, PEAK)
    assert [race["effort"] for race in races] == ["unknown"]


def test_ac8_no_threshold_is_unknown():
    assert effort("chest_strap", 160, None) == "unknown"
    assert effort("chest_strap", None, 170) == "unknown"
    assert effort("chest_strap", float("nan"), 170) == "unknown"
    assert effort("chest_strap", 160, float("inf")) == "unknown"
    assert effort("chest_strap", True, 170) == "unknown"
    rows = [_race(PEAK, "no threshold", avg_hr=160, threshold=None)]
    races = buildup_events.races(rows, START, PEAK)
    assert [race["effort"] for race in races] == ["unknown"]


# --- AC9: episodes ------------------------------------------------------------------------------


def test_ac9_episodes_on_the_peak_and_at_plus_28_end_it():
    episodes = [_episode(1, PEAK), _episode(2, PEAK + timedelta(days=28), cause="illness", body_site=None)]
    end = buildup_events.window_end(PEAK, None)
    ended = buildup_events.ended_by(episodes, PEAK, end)
    assert ended == [
        {"episode_id": 1, "first_day": PEAK, "cause": "overuse", "body_site": "calf"},
        {"episode_id": 2, "first_day": PEAK + timedelta(days=28), "cause": "illness", "body_site": None},
    ]
    assert buildup_events.during(episodes, START, PEAK) == []


def test_ac9_plus_29_is_in_neither():
    episodes = [_episode(3, PEAK + timedelta(days=29))]
    end = buildup_events.window_end(PEAK, None)
    assert buildup_events.ended_by(episodes, PEAK, end) == []
    assert buildup_events.during(episodes, START, PEAK) == []


def test_ac9_the_day_before_the_peak_is_during():
    episodes = [
        _episode(4, PEAK - timedelta(days=1)),
        _episode(5, START),
        _episode(6, START - timedelta(days=1)),
    ]
    end = buildup_events.window_end(PEAK, None)
    assert _ids(buildup_events.during(episodes, START, PEAK)) == [5, 4]
    assert buildup_events.ended_by(episodes, PEAK, end) == []


def test_ac9_two_sites_on_one_day_are_two_entries():
    day = PEAK + timedelta(days=5)
    episodes = [_episode(7, day, body_site="calf"), _episode(8, day, body_site="foot")]
    ended = buildup_events.ended_by(episodes, PEAK, buildup_events.window_end(PEAK, None))
    assert _ids(ended) == [7, 8]
    assert [entry["body_site"] for entry in ended] == ["calf", "foot"]


def test_ac9_an_episode_after_the_next_start_is_only_the_next_build_ups():
    next_start = PEAK + timedelta(days=10)
    next_peak = next_start + timedelta(days=60)
    episodes = [_episode(9, next_start + timedelta(days=3))]
    assert next_start + timedelta(days=3) <= PEAK + timedelta(days=28)
    end = buildup_events.window_end(PEAK, next_start)
    assert buildup_events.ended_by(episodes, PEAK, end) == []
    assert buildup_events.during(episodes, START, PEAK) == []
    assert _ids(buildup_events.during(episodes, next_start, next_peak)) == [9]
    next_end = buildup_events.window_end(next_peak, None)
    assert buildup_events.ended_by(episodes, next_peak, next_end) == []
