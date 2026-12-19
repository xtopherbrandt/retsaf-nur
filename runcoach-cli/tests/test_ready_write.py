"""``runcoach ready``'s Garmin writes on the athlete's y: soften today's workout in place, or remove it.

Written from F047 AC-9 and AC-10 and project rule ``project-garmin-writes`` (rules 1, 4 and 7), not
from the code. Each test runs ``ready_write`` against:

- a mock API serving ``GET /workouts/shapes/{name}`` from the tempo and VO2max fixtures at the
  knobs the request names (installed with ``install_mock_client``);
- ``FakeGarminWorkouts`` from the conftest, holding Garmin's copy of the workout as ``to_garmin``
  builds it from that served shape, so the step shapes are the ones a send stores. The fake logs
  every call in order and fails loudly on a call naming a workout it protects.

The send record holds today's workout (Thu 17 Dec 2026, workout 501). Every test runs under the
conftest's ``requests`` + ``curl_cffi`` block and ends by asserting the block saw nothing.
"""

from __future__ import annotations

import copy
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from runcoach_cli import garmin, ready_write, workout_remove, workouts_record
from runcoach_cli.garmin_workout import to_garmin, work_targets

SHAPES = Path(__file__).parent / "fixtures" / "workout_shapes"
API = "http://api.test"
TODAY = date(2026, 12, 17)
WORKOUT_ID, SCHEDULE_ID = 501, 7101
COACH_ID, COACH_SCHEDULE_ID = 900, 7900
TEMPO = {"work_s": 1200}
VO2 = {"reps": 5, "rep_s": 180, "recovery_s": 120}


# ---------------------------------------------------------------------------
# The served shape, Garmin's copy and the send record
# ---------------------------------------------------------------------------


def _shape_body(name: str, params: dict[str, str]) -> dict[str, Any]:
    """The shape route's body at the requested knobs, from the fixture."""
    body = json.loads((SHAPES / f"{name}.json").read_text(encoding="utf-8"))
    if name == "tempo":
        work_s = int(params["work_s"])
        body["knobs"]["work_s"] = work_s
        body["steps"][1]["quantity"]["value"] = float(work_s)
    else:
        reps, rep_s, recovery_s = int(params["reps"]), int(params["rep_s"]), int(params["recovery_s"])
        body["knobs"].update(reps=reps, rep_s=rep_s, recovery_s=recovery_s)
        group = body["steps"][1]
        group["repeat"] = reps
        group["children"][0]["quantity"]["value"] = float(rep_s)
        group["children"][1]["quantity"]["value"] = float(recovery_s)
    return body


def _sent(shape: str, knobs: dict[str, int]) -> dict[str, Any]:
    """Garmin's copy as the send stored it."""
    body = to_garmin(_shape_body(shape, {k: str(v) for k, v in knobs.items()}))
    body.update(workoutId=WORKOUT_ID, createdDate="2026-12-10T08:00:00.0")
    return body


def _entry(shape: str, knobs: dict[str, int]) -> workouts_record.SentEntry:
    sent = _sent(shape, knobs)
    return workouts_record.SentEntry(
        workout_id=WORKOUT_ID,
        schedule_id=SCHEDULE_ID,
        day=TODAY,
        name=sent["workoutName"],
        shape=shape,
        knobs=dict(knobs),
        rows=[shape],
        targets_mps=work_targets(sent),
        anchors_line=sent["description"],
        sent_at="2026-12-10T08:00:00+00:00",
        state="sent",
    )


def _calendar(name: str) -> list[dict[str, Any]]:
    return [
        {
            "id": SCHEDULE_ID,
            "itemType": "workout",
            "workoutId": WORKOUT_ID,
            "title": name,
            "date": TODAY.isoformat(),
        },
        {
            "id": COACH_SCHEDULE_ID,
            "itemType": "workout",
            "workoutId": COACH_ID,
            "title": "Base",
            "date": TODAY.isoformat(),
        },
    ]


def _repeat_group(body: dict[str, Any]) -> dict[str, Any]:
    (group,) = [s for s in body["workoutSegments"][0]["workoutSteps"] if s.get("type") == "RepeatGroupDTO"]
    return group


def _work_seconds(body: dict[str, Any]) -> list[float]:
    return [
        float(s["endConditionValue"])
        for s in body["workoutSegments"][0]["workoutSteps"]
        if s["stepType"]["stepTypeId"] == 3
    ]


def _on_read(n: int, edit) -> Any:
    """An ``edit_on_read`` hook that edits only the n-th read of the workout (1-based)."""
    reads = {"n": 0}

    def hook(served: dict[str, Any]) -> None:
        reads["n"] += 1
        if reads["n"] == n:
            edit(served)

    return hook


@pytest.fixture(autouse=True)
def offline(garmin_block: list[str]):
    """Every test here runs under the block and ends with nothing having reached the network."""
    yield garmin_block
    assert garmin_block == [], f"a request left the test: {garmin_block}"


@pytest.fixture
def api(install_mock_client):
    """The shape route; ``api["mode"]`` set to ``404``, ``down`` or ``unavailable`` breaks it."""
    state: dict[str, Any] = {"mode": "ok", "requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method != "GET" or not path.startswith("/workouts/shapes/"):
            raise AssertionError(f"unexpected API call {request.method} {path}")
        name = path.removeprefix("/workouts/shapes/")
        params = dict(request.url.params)
        state["requests"].append((name, params))
        if state["mode"] == "down":
            raise httpx.ConnectError("refused")
        if state["mode"] == "404":
            return httpx.Response(404, json={"detail": "Not Found"})
        body = _shape_body(name, params)
        if state["mode"] == "unavailable":
            body.update(status="unavailable", reason="no_threshold")
        return httpx.Response(200, json=body)

    install_mock_client(handler)
    return state


@pytest.fixture
def setup(fake_garmin_workouts):
    """``setup(shape, knobs, **fake_kwargs)`` -> ``(fake, entry)`` with the record written."""

    def make(shape: str = "tempo", knobs: dict[str, int] | None = None, fake_class=None, **kwargs: Any):
        knobs = dict(knobs or TEMPO)
        entry = _entry(shape, knobs)
        workouts_record.write_record({WORKOUT_ID: entry})
        cls = fake_class or fake_garmin_workouts
        fake = cls(
            workouts={
                WORKOUT_ID: _sent(shape, knobs),
                COACH_ID: {"workoutId": COACH_ID, "workoutName": "Base"},
            },
            calendar=_calendar(entry.name),
            protected={COACH_ID},
            **kwargs,
        )
        return fake, entry

    return make


def _calls(fake) -> list[tuple[str, int]]:
    return [(name, args[0]) for name, args in fake.calls]


# ---------------------------------------------------------------------------
# soften_today
# ---------------------------------------------------------------------------


# AC-9: on y, the softened copy replaces the workout in place and is read back.
def test_softened_copy_replaces_in_place_and_reads_back(api, setup) -> None:
    fake, entry = setup()
    before = _sent("tempo", TEMPO)

    done, lines = ready_write.soften_today(fake, API, entry)

    assert done is True
    assert _calls(fake) == [("get_workout", 501), ("update_workout", 501), ("get_workout", 501)]
    ((workout_id, update),) = fake.updates
    assert workout_id == WORKOUT_ID
    assert _work_seconds(update) == [720.0]  # 1200 s x0.6, whole minutes
    assert work_targets(update) == work_targets(before)  # paces unchanged
    assert update["estimatedDurationInSecs"] == 900 + 720 + 900
    assert update["workoutName"] == "runcoach Tempo 12:00"
    assert api["requests"] == [("tempo", {"work_s": "1200"})]
    assert lines == [
        "Softened runcoach Tempo 20:00 to runcoach Tempo 12:00 for Thu 17 Dec; sync your watch to get it"
    ]
    assert fake.violations == []


# AC-9 / rule 7: the record keeps what was sent and holds the cut beside it.
def test_record_keeps_the_sent_knobs_and_holds_the_softened_ones(api, setup) -> None:
    fake, entry = setup()

    done, _lines = ready_write.soften_today(fake, API, entry)

    assert done is True
    saved = workouts_record.read_record()[WORKOUT_ID]
    assert saved.knobs == {"work_s": 1200}
    assert saved.name == "runcoach Tempo 20:00"
    assert saved.state == "sent"
    assert saved.targets_mps == entry.targets_mps
    assert saved.extra["softened_knobs"] == {"work_s": 720}
    assert saved.extra["softened_name"] == "runcoach Tempo 12:00"
    assert workouts_record.is_softened(saved)
    assert datetime.fromisoformat(saved.extra["softened_at"]).utcoffset() is not None


# AC-9: the soften is reported; an entry another command removed meanwhile is not written back.
def test_entry_gone_meanwhile_is_reported_and_nothing_more(api, setup, fake_garmin_workouts) -> None:
    class DropsEntry(fake_garmin_workouts):
        def update_workout(self, workout_id: int, body: dict[str, Any]) -> None:
            super().update_workout(workout_id, body)
            workouts_record.write_record({})  # another runcoach command removed the entry

    fake, entry = setup(fake_class=DropsEntry)

    done, lines = ready_write.soften_today(fake, API, entry)

    assert done is True
    assert _calls(fake) == [("get_workout", 501), ("update_workout", 501), ("get_workout", 501)]
    assert workouts_record.read_record() == {}
    assert lines[0].startswith("Softened runcoach Tempo 20:00 to runcoach Tempo 12:00")
    assert "no longer in the send record" in lines[1]


# Rule 4: a read-back that differs is put back once with Garmin's copy as it was.
@pytest.mark.parametrize("restore_fails", [False, True], ids=["put-back", "put-back-fails"])
def test_readback_differs_puts_the_sent_copy_back_once(api, setup, restore_fails: bool) -> None:
    def longer(served: dict[str, Any]) -> None:
        served["workoutSegments"][0]["workoutSteps"][1]["endConditionValue"] = 1200.0

    kwargs: dict[str, Any] = {"edit_on_read": {WORKOUT_ID: _on_read(2, longer)}}
    if restore_fails:
        kwargs["fail_restore"] = {WORKOUT_ID: garmin.GarminError("server error")}
    fake, entry = setup(**kwargs)
    copy_before = _sent("tempo", TEMPO)

    done, lines = ready_write.soften_today(fake, API, entry)

    assert done is False
    assert _calls(fake) == [
        ("get_workout", 501),
        ("update_workout", 501),
        ("get_workout", 501),
        ("update_workout", 501),
    ]
    assert fake.updates[1][1] == copy_before
    assert not workouts_record.is_softened(workouts_record.read_record()[WORKOUT_ID])
    (line,) = lines
    assert line.startswith("runcoach Tempo 20:00 soften failed: Garmin's copy differs: ")
    if restore_fails:
        assert line.endswith("; putting it back also failed (server error)")
    else:
        assert line.endswith("; the planned workout is unchanged")


# Rule 1 / AC-14's twin: a copy edited or renamed in Connect is no longer runcoach's to change.
@pytest.mark.parametrize("change", ["renamed", "edited", "target-edited"])
def test_copy_edited_or_renamed_in_connect_gets_no_write(api, setup, change: str) -> None:
    def edit(served: dict[str, Any]) -> None:
        if change == "renamed":
            served["workoutName"] = "Thursday tempo"
        elif change == "edited":
            served["workoutSegments"][0]["workoutSteps"][1]["endConditionValue"] = 1500.0
        else:
            served["workoutSegments"][0]["workoutSteps"][1]["targetValueTwo"] += 0.01

    fake, entry = setup(edit_on_read={WORKOUT_ID: edit})

    done, lines = ready_write.soften_today(fake, API, entry)

    assert done is False
    assert fake.writes == []
    assert _calls(fake) == [("get_workout", 501)]
    assert lines == ["runcoach Tempo 20:00 was changed in Connect; runcoach leaves it alone"]
    assert not workouts_record.is_softened(workouts_record.read_record()[WORKOUT_ID])


# AC-9: a workout removed in Connect, or a shape the API cannot serve, gets no write.
@pytest.mark.parametrize("why", ["removed", "404", "down", "unavailable"])
def test_removed_or_unserved_gets_no_write(api, setup, why: str) -> None:
    fake, entry = setup(missing={WORKOUT_ID} if why == "removed" else set())
    if why != "removed":
        api["mode"] = why

    done, lines = ready_write.soften_today(fake, API, entry)

    assert done is False
    assert fake.writes == []
    (line,) = lines
    if why == "removed":
        assert line == "runcoach Tempo 20:00 was removed in Connect; nothing sent"
    else:
        assert line.startswith("runcoach Tempo 20:00 not softened: ")
        assert line.endswith("; nothing sent")
        reason = {
            "404": "the API has no workout shape route: update it",
            "down": f"the API at {API} could not be reached",
            "unavailable": "tempo unavailable: no_threshold",
        }[why]
        assert reason in line


# Rule 4: no write is retried; a failed soften is put back once and the run ends.
@pytest.mark.parametrize("where", ["first-read", "update", "read-back", "update-and-put-back"])
def test_no_call_is_retried_on_a_garmin_error(api, setup, fake_garmin_workouts, where: str) -> None:
    class Failing(fake_garmin_workouts):
        def get_workout(self, workout_id: int) -> dict[str, Any]:
            reads = len(self.named("get_workout"))
            if (where == "first-read" and reads == 0) or (where == "read-back" and reads == 1):
                self._enter("get_workout", workout_id, ids=(workout_id,))
                raise garmin.GarminUnreachable("Garmin could not be reached")
            return super().get_workout(workout_id)

        def update_workout(self, workout_id: int, body: dict[str, Any]) -> None:
            updates = len(self.named("update_workout"))
            if (where == "update" and updates == 0) or where == "update-and-put-back":
                self._enter("update_workout", workout_id, body, ids=(workout_id,))
                self.updates.append((workout_id, copy.deepcopy(body)))
                raise garmin.GarminError("status 500")
            super().update_workout(workout_id, body)

    fake, entry = setup(fake_class=Failing)

    done, lines = ready_write.soften_today(fake, API, entry)

    assert done is False
    expected = {
        "first-read": [("get_workout", 501)],
        "update": [("get_workout", 501), ("update_workout", 501), ("update_workout", 501)],
        "read-back": [
            ("get_workout", 501),
            ("update_workout", 501),
            ("get_workout", 501),
            ("update_workout", 501),
        ],
        "update-and-put-back": [("get_workout", 501), ("update_workout", 501), ("update_workout", 501)],
    }[where]
    assert _calls(fake) == expected
    if len(fake.updates) == 2:
        assert fake.updates[1][1] == _sent("tempo", TEMPO)  # the put-back is Garmin's copy as read
    assert not workouts_record.is_softened(workouts_record.read_record()[WORKOUT_ID])
    (line,) = lines
    if where == "first-read":
        assert line == "Could not soften runcoach Tempo 20:00: Garmin could not be reached. Nothing was sent."
    elif where == "update-and-put-back":
        assert (
            line == "runcoach Tempo 20:00 soften failed: status 500; putting it back also failed (status 500)"
        )
    elif where == "update":
        assert line == "runcoach Tempo 20:00 soften failed: status 500; the planned workout is unchanged"
    else:
        assert line == (
            "runcoach Tempo 20:00 soften failed: it could not be read back (Garmin could not be reached); "
            "the planned workout is unchanged"
        )


# AC-9: VO2max reps x0.6 rounded down, at least 2, even below send's 3-8 range (R3).
def test_vo2max_reps_cut_below_the_send_range(api, setup) -> None:
    knobs = {"reps": 3, "rep_s": 180, "recovery_s": 120}
    fake, entry = setup("vo2max", knobs)

    done, lines = ready_write.soften_today(fake, API, entry)

    assert done is True
    assert _calls(fake) == [("get_workout", 501), ("update_workout", 501), ("get_workout", 501)]
    ((_id, update),) = fake.updates
    group = _repeat_group(update)
    assert group["numberOfIterations"] == 2
    assert group["endConditionValue"] == 2
    assert update["estimatedDurationInSecs"] == 600 + 2 * (180 + 120) + 600
    assert work_targets(update) == entry.targets_mps
    assert lines == [
        "Softened runcoach VO2max 3x3:00 to runcoach VO2max 2x3:00 for Thu 17 Dec; sync your watch to get it"
    ]
    saved = workouts_record.read_record()[WORKOUT_ID]
    assert saved.knobs == knobs
    assert saved.extra["softened_knobs"] == {"reps": 2, "rep_s": 180, "recovery_s": 120}


# Rule 4: a read-back that kept the old repeat count is a difference, even with the end value cut.
def test_vo2max_readback_with_the_old_iteration_count_is_put_back(api, setup) -> None:
    def old_count(served: dict[str, Any]) -> None:
        _repeat_group(served)["numberOfIterations"] = 5

    fake, entry = setup("vo2max", VO2, edit_on_read={WORKOUT_ID: _on_read(2, old_count)})

    done, lines = ready_write.soften_today(fake, API, entry)

    assert done is False
    group = _repeat_group(fake.updates[0][1])
    assert (group["numberOfIterations"], group["endConditionValue"]) == (3, 3)
    assert _calls(fake) == [
        ("get_workout", 501),
        ("update_workout", 501),
        ("get_workout", 501),
        ("update_workout", 501),
    ]
    assert fake.updates[1][1] == _sent("vo2max", VO2)
    assert not workouts_record.is_softened(workouts_record.read_record()[WORKOUT_ID])
    assert lines == [
        (
            "runcoach VO2max 5x3:00 soften failed: Garmin's copy differs: repeat count 5 vs 3; "
            "the planned workout is unchanged"
        )
    ]


# ---------------------------------------------------------------------------
# remove_today
# ---------------------------------------------------------------------------


# AC-10: on y, today's workout is removed as `runcoach workout remove` does.
def test_remove_today_removes_as_workout_remove_does(setup) -> None:
    fake = setup()[0]
    done, lines = ready_write.remove_today(fake, TODAY)

    twin = setup()[0]
    want_done, want_lines = workout_remove.remove(twin, TODAY)

    assert (
        (done, lines) == (want_done, want_lines) == (True, ["Removed runcoach Tempo 20:00 from Thu 17 Dec."])
    )
    assert (
        _calls(fake) == _calls(twin) == [("get_workout", 501), ("unschedule", 7101), ("delete_workout", 501)]
    )
    assert workouts_record.read_record() == {}
    assert fake.violations == []
    assert COACH_ID in fake.workouts
