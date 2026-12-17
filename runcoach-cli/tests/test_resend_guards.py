"""The guards of sync's re-send walk, each pinned by a journey that goes red when the guard is removed.

Rules from ``project-garmin-writes`` the walk keeps (F046): a workout renamed in Connect is never
written (rule 1, AC-4), and neither is one whose name still starts ``runcoach`` but differs from the
recorded name (rule 3: never overwrite an edit; a re-send would write the generated name back); the
day is the calendar item matched on the workout id, so a drag in Connect is followed (AC-6); a
recorded workout whose id is on neither month's calendar cannot be shown to be upcoming and is left
as sent, while a deleted one is still dropped (AC-5); "today" is the day the API names, never the
computer's clock (rule 6); and exactly 1 mm/s at an end is not moved (AC-1).

Every test runs the real CLI against the mock API and ``FakeGarminWorkouts`` set up by the F046
journey tests (``test_resend_on_sync.py``, whose helpers and fixtures are reused here unchanged),
with ``sync.today`` pinned to Thu 17 Dec 2026, under the conftest's network block.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


journeys = _load_by_path("resend_journey_helpers", Path(__file__).parent / "test_resend_on_sync.py")

# The journey tests' fixtures, used as they are (``offline`` is autouse: nothing reaches the network).
env = journeys.env
garmin_class = journeys.garmin_class
offline = journeys.offline
pytestmark = pytest.mark.usefixtures("fresh_sync_state")

TODAY, YESTERDAY, DAY = journeys.TODAY, journeys.YESTERDAY, journeys.DAY
TOMORROW = date(2026, 12, 18)
WORKOUT_ID, SCHEDULE_ID, NAME = journeys.WORKOUT_ID, journeys.SCHEDULE_ID, journeys.NAME
SENT, MOVED = journeys.SENT, journeys.MOVED
SENT_RANGE, MOVED_RANGE = journeys.SENT_RANGE, journeys.MOVED_RANGE
_entry, _stored, _item = journeys._entry, journeys._stored, journeys._item
_write_record, _record, _sync = journeys._write_record, journeys._record, journeys._sync
_resend_lines, _same_targets = journeys._resend_lines, journeys._same_targets


def _renamed(name: str):
    def edit(served: dict[str, Any]) -> None:
        served["workoutName"] = name

    return edit


# ---------------------------------------------------------------------------
# Rule 1 and rule 3 (AC-4): a renamed copy is an edited copy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "new_name",
    ["Tempo, my way", "runcoach Tempo 20:00 (moved to the track)"],
    ids=["no-longer-runcoach", "still-runcoach-but-renamed"],
)
def test_ac4_renamed_copy_left_alone_and_skipped_later(env, new_name: str) -> None:
    # AC-4: the paces moved, but Garmin's copy carries a name other than the recorded one: no
    # update, the left-alone line, the entry marked; the next sync makes no call on it.
    _write_record(_entry())
    _api, fake, _log = env({"targets": MOVED}, {"edit_on_read": {WORKOUT_ID: _renamed(new_name)}})

    first = _sync()

    assert first.exit_code == 0, first.output
    assert fake.writes == []
    assert f"{NAME} (Sat 19 Dec) changed in Connect; not updated" in first.output.splitlines()
    assert _resend_lines(first.output) == []
    assert _record()[WORKOUT_ID].state == "left_alone"

    fake.protected = {WORKOUT_ID}
    reads_before = len(fake.named("get_workout"))

    later = _sync()

    assert fake.violations == []
    assert len(fake.named("get_workout")) == reads_before
    assert fake.writes == []
    assert "changed in Connect" not in later.output


# ---------------------------------------------------------------------------
# AC-6: the day is the calendar item matched on the workout id
# ---------------------------------------------------------------------------


def test_ac6_drag_in_connect_is_followed(env) -> None:
    # AC-6: 501 recorded for Sat 19 Dec but dragged to yesterday is past: no call beyond the
    # calendar read. 502 recorded for yesterday but dragged to tomorrow is re-sent for Fri 18 Dec.
    dragged_back = _entry(501, DAY, schedule_id=7101)
    dragged_on = _entry(502, YESTERDAY, schedule_id=7102)
    _write_record(dragged_back, dragged_on)
    _api, fake, _log = env(
        {"targets": MOVED},
        {
            "workouts": {501: _stored(501), 502: _stored(502)},
            "calendar": [_item(501, 7101, YESTERDAY), _item(502, 7102, TOMORROW)],
            "protected": {501},
        },
    )

    result = _sync()

    assert result.exit_code == 0, result.output
    assert fake.violations == []
    assert [workout_id for workout_id, _body in fake.updates] == [502]
    assert _resend_lines(result.output) == [
        f"Re-sent {NAME} for Fri 18 Dec: {SENT_RANGE} -> {MOVED_RANGE}; sync your watch to get it"
    ]
    record = _record()
    assert _same_targets(record[501].targets_mps, [SENT]) and record[501].state == "sent"
    assert _same_targets(record[502].targets_mps, [MOVED])


# ---------------------------------------------------------------------------
# Rule 3 and AC-5: not on the calendar window is left as sent; deleted is dropped
# ---------------------------------------------------------------------------


def test_not_on_calendar_left_as_sent_and_deleted_still_dropped(env) -> None:
    # Rule 3: 501's id is on neither this month's nor next month's calendar, so it cannot be shown
    # to be upcoming: no write, the not-found line, the record unchanged. AC-5: 503 was deleted in
    # Connect (its calendar item went with it): dropped with the removed line.
    _write_record(_entry(501, DAY, schedule_id=7101), _entry(503, DAY, schedule_id=7103))
    _api, fake, _log = env(
        {"targets": MOVED},
        {"workouts": {501: _stored(501)}, "calendar": [], "missing": {503}},
    )

    result = _sync()

    assert result.exit_code == 0, result.output
    assert fake.writes == []
    lines = result.output.splitlines()
    assert f"{NAME} (Sat 19 Dec) not found on Garmin's calendar; left as sent" in lines
    assert f"{NAME} (Sat 19 Dec) was removed in Connect" in lines
    assert _resend_lines(result.output) == []
    record = _record()
    assert 503 not in record
    assert _same_targets(record[501].targets_mps, [SENT]) and record[501].state == "sent"


# ---------------------------------------------------------------------------
# Rule 6: today is the API's day, not the computer's clock
# ---------------------------------------------------------------------------


class _ApiDayAhead(journeys.ResendApi):
    """The shape route names Fri 18 Dec as today (the athlete's local day) while the computer's
    clock (``sync.today``) still reads Thu 17 Dec."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        resp = super().__call__(request)
        if request.url.path.startswith("/workouts/shapes/") and resp.status_code == 200:
            body = resp.json()
            body["today"] = TOMORROW.isoformat()
            return httpx.Response(200, json=body)
        return resp


def test_today_comes_from_the_api(env, monkeypatch: pytest.MonkeyPatch) -> None:
    # Rule 6: a workout on Thu 17 Dec is past on the API's Fri 18 Dec: no call beyond the calendar.
    monkeypatch.setattr(journeys, "ResendApi", _ApiDayAhead)
    _write_record(_entry(day=TODAY))
    _api, fake, _log = env(
        {"targets": MOVED},
        {"calendar": [_item(WORKOUT_ID, SCHEDULE_ID, TODAY)], "protected": {WORKOUT_ID}},
    )

    result = _sync()

    assert result.exit_code == 0, result.output
    assert fake.violations == []
    assert fake.writes == []
    assert _resend_lines(result.output) == []
    assert _same_targets(_record()[WORKOUT_ID].targets_mps, [SENT])


# ---------------------------------------------------------------------------
# AC-1: exactly 1 mm/s at an end, end to end
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "today_targets",
    [(SENT[0] - 0.001, SENT[1]), (SENT[0], SENT[1] - 0.001)],
    ids=["slow-end", "fast-end"],
)
def test_ac1_exactly_one_millimetre_no_write(env, today_targets: tuple[float, float]) -> None:
    # AC-1: today's row differs from what was sent by exactly 0.001 m/s at one end: not moved. At
    # the slow end the served s/km turns back into m/s 1.000000000000334 mm/s away, float noise
    # just over the line, so a comparison that does not round it re-sends.
    _write_record(_entry())
    api, fake, _log = env({"targets": today_targets})

    result = _sync()

    assert result.exit_code == 0, result.output
    assert api.shape_requests, "the re-send never read today's row"
    assert fake.writes == []
    assert _resend_lines(result.output) == []
    assert _same_targets(_record()[WORKOUT_ID].targets_mps, [SENT])
