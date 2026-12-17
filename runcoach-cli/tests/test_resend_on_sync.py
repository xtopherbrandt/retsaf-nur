"""``runcoach sync`` re-sends the pace targets of upcoming runcoach workouts whose paces moved (F046).

One test per acceptance criterion (two where a criterion has two givens), written from the spec and
the F045-F046 reference ("F046: which workouts sync re-sends"), not from the re-send code.

Each test runs the real CLI (``CliRunner`` over ``main.app``) with ``sync.today`` pinned to
2026-12-17, against:

- a mock API (``ResendApi``): the sync's own ``FakeApi`` from the conftest (``/openapi.json``,
  ``GET /sessions`` for the range, uploads and race tags), plus ``GET /workouts/shapes/{name}``
  serving today's tempo row at the targets the test gives (or a 404, an API older than F045), and
  ``GET /sessions?on=DAY`` serving the runs stored on that local day;
- ``FakeGarminWorkouts`` from the conftest, extended here only to log its calls into the same
  ordered log as the API and to note what the send record held as pending at each update. It
  fails the test on a call naming a workout it protects, so "receives no call" is checked by the
  fake itself.

The send record holds ``runcoach Tempo 20:00`` for Sat 19 Dec 2026 (workout 501), sent at
4:10.7-4:26.2 /km. Its targets are typed here in m/s (3.7572 slower, 3.9888 faster: Garmin's
``targetValueOne`` and ``targetValueTwo``), not derived from s/km floats, and today's row is served
in s/km as 1000 / m/s of the m/s values each test names. "Moved" is any end of any work step
differing by more than 1 mm/s; every value here is clearly inside or outside that line, never on
it. The expected range text is typed in by hand.

Every test runs under the conftest's ``requests`` + ``curl_cffi`` block and ends by asserting the
block saw nothing.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from datetime import date, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from runcoach_cli import garmin, workouts_record
from runcoach_cli.commands import sessions, sync
from runcoach_cli.main import app
from typer.testing import CliRunner

pytestmark = pytest.mark.usefixtures("fresh_sync_state")

HERE = Path(__file__).parent
SHAPES = HERE / "fixtures" / "workout_shapes"
runner = CliRunner()

TODAY = date(2026, 12, 17)
YESTERDAY = date(2026, 12, 16)
DAY = date(2026, 12, 19)
WORKOUT_ID, SCHEDULE_ID = 501, 7101
NAME = "runcoach Tempo 20:00"
ANCHORS = "rests on: Half 2026-11-29, 1:31:36"
NEW_ANCHORS = "rests on: 10K 2026-12-12, 38:40"

# What was sent, in m/s: (targetValueOne slower, targetValueTwo faster) = 4:26.2 and 4:10.7 /km.
SENT = (3.7572, 3.9888)
# A fixture race moved the row: each end ~8 mm/s faster (4:25.6 and 4:10.2 /km).
MOVED = (3.7650, 3.9970)
# Within 1 mm/s at each end (0.6 and 0.4 mm/s): not moved.
NUDGED = (3.7572 + 0.0006, 3.9888 - 0.0004)
# 1.2 mm/s slower at the slow end only: moved, yet both ranges read 4:10.7-4:26.2 at 0.1 s/km.
SAME_TENTHS = (3.7560, 3.9888)

SENT_RANGE = "4:10.7-4:26.2"
MOVED_RANGE = "4:10.2-4:25.6"


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


oracle = _load_by_path("garmin_workout_oracle", HERE / "support" / "garmin_workout_oracle.py")


def _widened() -> tuple[float, float]:
    """The tempo label dropped from medium to low with the threshold unchanged: the band around the
    sent band's centre (in s/km) goes from about +-3 % to +-5 %, as m/s (slower, faster)."""
    centre = (1000 / SENT[0] + 1000 / SENT[1]) / 2
    return 1000 / (centre * 1.05), 1000 / (centre * 0.95)


# ---------------------------------------------------------------------------
# The send record and Garmin's copy
# ---------------------------------------------------------------------------


def _entry(
    workout_id: int = WORKOUT_ID, day: date = DAY, work_s: int = 1200, schedule_id: int = SCHEDULE_ID
) -> workouts_record.SentEntry:
    minutes, seconds = divmod(work_s, 60)
    return workouts_record.SentEntry(
        workout_id=workout_id,
        schedule_id=schedule_id,
        day=day,
        name=f"runcoach Tempo {minutes}:{seconds:02d}",
        shape="tempo",
        knobs={"work_s": work_s},
        rows=["tempo"],
        targets_mps=[SENT],
        anchors_line=ANCHORS,
        sent_at="2026-12-10T08:00:00+00:00",
        state="sent",
    )


def _stored(
    workout_id: int = WORKOUT_ID, work_s: int = 1200, targets: tuple[float, float] = SENT
) -> dict[str, Any]:
    """The workout as Garmin holds it after the send: the hand-built oracle, its work target set to
    the m/s values directly."""
    body = oracle.tempo(1000 / targets[1], 1000 / targets[0], ANCHORS, work_s)
    (work,) = oracle.work_steps(body)
    work["targetValueOne"], work["targetValueTwo"] = targets
    body.update(workoutId=workout_id, createdDate="2026-12-10T08:00:00.0")
    return body


def _item(workout_id: int, schedule_id: int, day: date, name: str = NAME) -> dict[str, Any]:
    return {
        "id": schedule_id,
        "itemType": "workout",
        "workoutId": workout_id,
        "title": name,
        "date": day.isoformat(),
    }


def _write_record(*entries: workouts_record.SentEntry) -> None:
    workouts_record.write_record({entry.workout_id: entry for entry in entries})


def _steps(body: dict[str, Any]) -> list[tuple[Any, ...]]:
    """Every step in document order, repeats opened: (stepTypeId, endConditionValue, targetTypeId)."""
    out: list[tuple[Any, ...]] = []

    def walk(steps: list[dict[str, Any]]) -> None:
        for step in steps:
            out.append(
                (
                    step["stepType"]["stepTypeId"],
                    float(step["endConditionValue"]),
                    (step.get("targetType") or {}).get("workoutTargetTypeId"),
                )
            )
            walk(step.get("workoutSteps") or [])

    for segment in body["workoutSegments"]:
        walk(segment["workoutSteps"])
    return out


def _targets(body: dict[str, Any]) -> list[tuple[float, float]]:
    return [(step["targetValueOne"], step["targetValueTwo"]) for step in oracle.work_steps(body)]


def _same_targets(got: Any, want: list[tuple[float, float]]) -> bool:
    got = [tuple(pair) for pair in got]
    return len(got) == len(want) and all(
        abs(g1 - w1) < 1e-9 and abs(g2 - w2) < 1e-9 for (g1, g2), (w1, w2) in zip(got, want)
    )


def _edit_on_read_number(n: int, edit) -> Any:
    """An ``edit_on_read`` hook that edits only the n-th read of the workout (1-based)."""
    reads = {"n": 0}

    def hook(served: dict[str, Any]) -> None:
        reads["n"] += 1
        if reads["n"] == n:
            edit(served)

    return hook


def _readback_two_mm_off(served: dict[str, Any]) -> None:
    (work,) = oracle.work_steps(served)
    work["targetValueTwo"] += 0.002


# ---------------------------------------------------------------------------
# The API and the Garmin fake
# ---------------------------------------------------------------------------


def _shape_body(
    name: str, params: dict[str, str], targets: tuple[float, float], anchors: str, status: str
) -> dict[str, Any]:
    """The shape route's body for today: the tempo fixture at ``targets`` (m/s, slower first),
    served in s/km as the route serves it."""
    if name != "tempo":
        raise AssertionError(f"unexpected shape {name}")
    body = json.loads((SHAPES / "tempo.json").read_text(encoding="utf-8"))
    work_s = int(params.get("work_s", 1200))
    body["knobs"]["work_s"] = work_s
    body["steps"][1]["quantity"]["value"] = float(work_s)
    body.update(today=TODAY.isoformat(), date=params.get("date"), anchors_line=anchors)
    if status == "unavailable":
        body.update(status="unavailable", reason="no_threshold")
        body["steps"][1]["intensity"]["resolved_target"] = None
    else:
        body["steps"][1]["intensity"]["resolved_target"] = {
            "fast_s_per_km": 1000 / targets[1],
            "slow_s_per_km": 1000 / targets[0],
        }
    return body


class ResendApi:
    """``fake_api`` (the sync's mock API) plus the shape route and ``GET /sessions?on=DAY``.

    ``targets`` is today's tempo row in m/s; ``status`` ``unavailable`` serves the row unavailable;
    ``old_api`` answers the shape route 404 (an API from before F045). ``runs_on[day]`` lists the
    sessions stored on that local day. Every request is appended to ``log`` as ``api <METHOD> <path>``.
    """

    def __init__(
        self,
        base: Any,
        log: list[str],
        targets: tuple[float, float] = SENT,
        *,
        anchors: str = ANCHORS,
        status: str = "ok",
        old_api: bool = False,
        runs_on: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        self.base = base
        self.log = log
        self.targets = targets
        self.anchors = anchors
        self.status = status
        self.old_api = old_api
        self.runs_on = runs_on or {}
        self.shape_requests: list[tuple[str, dict[str, str]]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.log.append(f"api {request.method} {path}")
        params = dict(request.url.params)
        if request.method == "GET" and path.startswith("/workouts/shapes/"):
            name = path.removeprefix("/workouts/shapes/")
            self.shape_requests.append((name, params))
            if self.old_api:
                return httpx.Response(404, json={"detail": "Not Found"})
            return httpx.Response(
                200, json=_shape_body(name, params, self.targets, self.anchors, self.status)
            )
        if request.method == "GET" and path == "/sessions" and "on" in params:
            return httpx.Response(
                200, json={"items": self.runs_on.get(params["on"], []), "next_cursor": None}
            )
        return self.base(request)


def _run(session_id: str, day: date, name: str) -> dict[str, Any]:
    """A ``GET /sessions`` row: a run stored on ``day`` carrying ``name``."""
    return {
        "session_id": session_id,
        "start_time": f"{day.isoformat()}T15:00:00+00:00",
        "sport": "running",
        "activity_tag": None,
        "name": name,
        "distance_m": 8000.0,
        "duration_s": 2400.0,
        "avg_pace_s_per_km": 300.0,
        "quality_flags": [],
        "workout_id": None,
    }


@pytest.fixture
def garmin_class(fake_garmin_workouts):
    """``FakeGarminWorkouts`` that also logs each call (``garmin <method>``) into the shared log,
    notes the send record's pending targets at each ``update_workout`` (``pending_at_update``),
    and, with ``fail_first_update``, raises it from the first update (nothing stored)."""

    class ResendGarmin(fake_garmin_workouts):
        def __init__(
            self, *, log: list[str], fail_first_update: Exception | None = None, **kwargs: Any
        ) -> None:
            super().__init__(**kwargs)
            self.log = log
            self.fail_first_update = fail_first_update
            self.pending_at_update: list[Any] = []

        def _enter(self, method: str, *args: Any, ids: tuple[Any, ...] = ()) -> None:
            self.log.append(f"garmin {method}")
            super()._enter(method, *args, ids=ids)

        def update_workout(self, workout_id: int, body: dict[str, Any]) -> None:
            entry = workouts_record.read_record().get(workout_id)
            self.pending_at_update.append(None if entry is None else workouts_record.pending_targets(entry))
            if self.fail_first_update is not None and not self.updates:
                self._enter("update_workout", workout_id, body, ids=(workout_id,))
                self.updates.append((workout_id, copy.deepcopy(body)))
                raise self.fail_first_update
            super().update_workout(workout_id, body)

    return ResendGarmin


@pytest.fixture(autouse=True)
def offline(garmin_block: list[str]):
    """Every test here runs under the block and ends with nothing having reached the network."""
    yield garmin_block
    assert garmin_block == [], f"a request left the test: {garmin_block}"


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, install_mock_client, fake_api, garmin_class):
    """``env(api_kwargs, garmin_kwargs)`` -> ``(api, fake, log)``; ``sync()`` runs ``runcoach sync``."""
    monkeypatch.setattr(sync, "_library_missing", lambda: False)
    monkeypatch.setattr(sync, "today", lambda: TODAY)
    monkeypatch.setattr(sessions, "LOCAL_ZONE", timezone(timedelta(hours=-8)))

    def setup(api: dict[str, Any] | None = None, fake: dict[str, Any] | None = None):
        log: list[str] = []
        resend_api = ResendApi(fake_api(), log, **(api or {}))
        install_mock_client(resend_api)
        garmin_kwargs = {
            "workouts": {WORKOUT_ID: _stored()},
            "calendar": [_item(WORKOUT_ID, SCHEDULE_ID, DAY)],
            **(fake or {}),
        }
        client = garmin_class(log=log, **garmin_kwargs)
        monkeypatch.setattr(sync, "_adapter", lambda: SimpleNamespace(open_client=lambda: client))
        return resend_api, client, log

    return setup


def _sync(*args: str):
    result = runner.invoke(app, ["sync", *args])
    print(f"$ runcoach sync {' '.join(args)} -> exit {result.exit_code}\n{result.output}")
    return result


def _resend_lines(output: str) -> list[str]:
    return [
        line
        for line in output.splitlines()
        if "runcoach " in line and ("Re-sent" in line or "re-send" in line)
    ]


def _line_with(output: str, *parts: str) -> str:
    found = [line for line in output.splitlines() if all(part in line for part in parts)]
    assert len(found) == 1, f"expected one line with {parts}: {output}"
    return found[0]


def _record() -> dict[int, workouts_record.SentEntry]:
    return workouts_record.read_record()


# ---------------------------------------------------------------------------
# AC-1: paces unchanged makes no write
# ---------------------------------------------------------------------------


def test_ac1_unchanged_no_write(env) -> None:
    # AC-1: today's row equals what was sent: no write, no re-send line.
    _write_record(_entry())
    api, fake, _log = env({"targets": SENT})

    result = _sync()

    assert result.exit_code == 0, result.output
    assert api.shape_requests and api.shape_requests[0][0] == "tempo", "the re-send never read today's row"
    assert api.shape_requests[0][1].get("work_s") == "1200"
    assert fake.writes == []
    assert _resend_lines(result.output) == []
    assert NAME not in result.output
    entry = _record()[WORKOUT_ID]
    assert _same_targets(entry.targets_mps, [SENT]) and workouts_record.pending_targets(entry) is None
    assert fake.workouts[WORKOUT_ID] == _stored()


def test_ac1_within_tolerance_no_write(env) -> None:
    # AC-1: each end differs by 1 mm/s or less (0.6 and 0.4 mm/s): not moved, no write.
    _write_record(_entry())
    api, fake, _log = env({"targets": NUDGED})

    result = _sync()

    assert result.exit_code == 0, result.output
    assert api.shape_requests, "the re-send never read today's row"
    assert fake.writes == []
    assert _resend_lines(result.output) == []
    assert _same_targets(_record()[WORKOUT_ID].targets_mps, [SENT])
    assert fake.workouts[WORKOUT_ID] == _stored()


# ---------------------------------------------------------------------------
# AC-2 and AC-3: moved paces are re-sent in place
# ---------------------------------------------------------------------------


def test_ac2_moved_resent_in_place(env) -> None:
    # AC-2: moved by ~8 mm/s: pending recorded first, one update with the same id, the same
    # steps, the new targets and today's anchors line, a read-back, then the pending made sent.
    _write_record(_entry())
    _api, fake, _log = env({"targets": MOVED, "anchors": NEW_ANCHORS})

    result = _sync()

    assert result.exit_code == 0, result.output
    assert _resend_lines(result.output) == [
        f"Re-sent {NAME} for Sat 19 Dec: {SENT_RANGE} -> {MOVED_RANGE}; sync your watch to get it"
    ]
    assert [workout_id for workout_id, _body in fake.updates] == [WORKOUT_ID]
    ((_id, body),) = fake.updates
    assert _steps(body) == _steps(_stored())
    assert _same_targets(_targets(body), [MOVED])
    assert body["description"] == NEW_ANCHORS
    assert body["workoutName"] == NAME
    assert len(fake.pending_at_update) == 1 and _same_targets(fake.pending_at_update[0] or [], [MOVED])
    names = [name for name, _args in fake.calls]
    assert ("get_workout", (WORKOUT_ID,)) in fake.calls[names.index("update_workout") + 1 :], "no read-back"
    assert [name for name, _args in fake.writes] == ["update_workout"]
    entry = _record()[WORKOUT_ID]
    assert _same_targets(entry.targets_mps, [MOVED])
    assert workouts_record.pending_targets(entry) is None
    assert entry.extra.get(workouts_record.LAST_RESENT_KEY)
    assert entry.state == "sent" and entry.day == DAY and entry.schedule_id == SCHEDULE_ID
    assert fake.calendar == [_item(WORKOUT_ID, SCHEDULE_ID, DAY)]


def test_ac2_equal_tenths_print_hundredths(env) -> None:
    # AC-2: moved by 1.2 mm/s at the slow end only; both ranges read 4:10.7-4:26.2 at 0.1 s/km,
    # so both print at 0.01 s/km.
    _write_record(_entry())
    _api, fake, _log = env({"targets": SAME_TENTHS})

    result = _sync()

    assert result.exit_code == 0, result.output
    assert _resend_lines(result.output) == [
        f"Re-sent {NAME} for Sat 19 Dec: 4:10.70-4:26.16 -> 4:10.70-4:26.24; sync your watch to get it"
    ]
    assert len(fake.updates) == 1
    assert _same_targets(_targets(fake.updates[0][1]), [SAME_TENTHS])


def test_ac3_widened_band_is_moved(env) -> None:
    # AC-3: tempo label medium -> low, threshold unchanged: +-3 % becomes +-5 % about the same
    # centre; the band widened, so the workout is re-sent as in AC-2.
    _write_record(_entry())
    widened = _widened()
    _api, fake, _log = env({"targets": widened})

    result = _sync()

    assert result.exit_code == 0, result.output
    assert _resend_lines(result.output) == [
        f"Re-sent {NAME} for Sat 19 Dec: {SENT_RANGE} -> 4:05.5-4:31.4; sync your watch to get it"
    ]
    assert len(fake.updates) == 1 and fake.updates[0][0] == WORKOUT_ID
    assert _steps(fake.updates[0][1]) == _steps(_stored())
    assert _same_targets(_targets(fake.updates[0][1]), [widened])
    assert _same_targets(_record()[WORKOUT_ID].targets_mps, [widened])


# ---------------------------------------------------------------------------
# AC-4 and AC-5: edited or deleted in Connect
# ---------------------------------------------------------------------------


def test_ac4_hand_edit_left_alone_and_skipped_later(env) -> None:
    # AC-4: Garmin's copy has a work step of 25:00 (neither the sent nor any pending version):
    # nothing written, marked left alone, the line printed; the next sync makes no call on it.
    def lengthen_work(served: dict[str, Any]) -> None:
        (work,) = oracle.work_steps(served)
        work["endConditionValue"] = 1500.0

    _write_record(_entry())
    _api, fake, _log = env({"targets": MOVED}, {"edit_on_read": {WORKOUT_ID: lengthen_work}})

    first = _sync()

    assert fake.writes == []
    assert f"{NAME} (Sat 19 Dec) changed in Connect; not updated" in first.output.splitlines()
    assert _resend_lines(first.output) == []
    entry = _record()[WORKOUT_ID]
    assert entry.state == "left_alone"
    assert _same_targets(entry.targets_mps, [SENT])

    fake.protected = {WORKOUT_ID}
    reads_before = len(fake.named("get_workout"))

    later = _sync()

    assert fake.violations == []
    assert len(fake.named("get_workout")) == reads_before
    assert fake.writes == []
    assert "changed in Connect" not in later.output
    assert _record()[WORKOUT_ID].state == "left_alone"


def test_ac5_deleted_in_connect_dropped(env) -> None:
    # AC-5: Garmin answers not found for the recorded id: the entry is dropped, the line printed.
    _write_record(_entry())
    _api, fake, _log = env({"targets": MOVED}, {"missing": {WORKOUT_ID}})

    result = _sync()

    assert f"{NAME} (Sat 19 Dec) was removed in Connect" in result.output.splitlines()
    assert WORKOUT_ID not in _record()
    assert fake.writes == []
    assert fake.named("get_workout") == [(WORKOUT_ID,)]


# ---------------------------------------------------------------------------
# AC-6: past and done workouts are left alone; today's unrun one is re-sent
# ---------------------------------------------------------------------------


def test_ac6_past_and_done_skipped_today_unrun_resent(env) -> None:
    # AC-6: 511 dated yesterday; 512 dated today with a run stored today carrying its name;
    # 513 dated today, not yet run. Paces moved. 511 and 512 receive no Garmin call (the fake
    # protects them); 513 is read and re-sent.
    past = _entry(511, YESTERDAY, schedule_id=7111)
    done = _entry(512, TODAY, work_s=1500, schedule_id=7112)
    unrun = _entry(513, TODAY, schedule_id=7113)
    _write_record(past, done, unrun)
    _api, fake, _log = env(
        {
            "targets": MOVED,
            "runs_on": {TODAY.isoformat(): [_run("s-run-today", TODAY, "runcoach Tempo 25:00")]},
        },
        {
            "workouts": {511: _stored(511), 512: _stored(512, 1500), 513: _stored(513)},
            "calendar": [
                _item(511, 7111, YESTERDAY),
                _item(512, 7112, TODAY, "runcoach Tempo 25:00"),
                _item(513, 7113, TODAY),
            ],
            "protected": {511, 512},
        },
    )

    result = _sync()

    assert result.exit_code == 0, result.output
    assert fake.violations == []
    touched = {arg for _name, args in fake.calls for arg in args if isinstance(arg, int)}
    assert not touched & {511, 512, 7111, 7112}, fake.calls
    assert {args[0] for args in fake.named("get_workout")} == {513}
    assert [workout_id for workout_id, _body in fake.updates] == [513]
    assert _resend_lines(result.output) == [
        f"Re-sent {NAME} for Thu 17 Dec: {SENT_RANGE} -> {MOVED_RANGE}; sync your watch to get it"
    ]
    record = _record()
    assert _same_targets(record[511].targets_mps, [SENT]) and record[511].state == "sent"
    assert _same_targets(record[512].targets_mps, [SENT]) and record[512].state == "sent"
    assert _same_targets(record[513].targets_mps, [MOVED])


# ---------------------------------------------------------------------------
# AC-7: an unavailable row or an old API leaves it as sent
# ---------------------------------------------------------------------------


def test_ac7_unavailable_left_as_sent(env) -> None:
    # AC-7: today's tempo row is unavailable (no threshold): nothing written, targets kept.
    _write_record(_entry())
    _api, fake, _log = env({"status": "unavailable"})

    result = _sync()

    line = _line_with(result.output, NAME, "left as sent: ")
    assert "threshold" in line.split("left as sent: ", 1)[1]
    assert fake.writes == []
    assert fake.workouts[WORKOUT_ID] == _stored()
    entry = _record()[WORKOUT_ID]
    assert _same_targets(entry.targets_mps, [SENT]) and workouts_record.pending_targets(entry) is None


def test_ac7_old_api_left_as_sent(env) -> None:
    # AC-7: the API has no shape route (404): nothing written, targets kept.
    _write_record(_entry())
    api, fake, _log = env({"old_api": True})

    result = _sync()

    assert api.shape_requests, "the re-send never asked for the shape"
    line = _line_with(result.output, NAME, "left as sent: ")
    assert line.split("left as sent: ", 1)[1].strip()
    assert fake.writes == []
    assert fake.workouts[WORKOUT_ID] == _stored()
    assert _same_targets(_record()[WORKOUT_ID].targets_mps, [SENT])


# ---------------------------------------------------------------------------
# AC-8: a failed or wrong re-send is put back once and reported
# ---------------------------------------------------------------------------


def test_ac8_failed_resend_restored_once_exit1(env) -> None:
    # AC-8, both givens: (a) update_workout raises; (b) the read-back is 2 mm/s off. Each time:
    # one restore of the recorded version, no other retry, the line, pending kept, exit 1.
    cases = {
        "update raises": {"fail_first_update": garmin.GarminError("Garmin answered 500", status=500)},
        "read-back 2 mm/s off": {"edit_on_read": {WORKOUT_ID: _edit_on_read_number(2, _readback_two_mm_off)}},
    }
    for label, fake_kwargs in cases.items():
        _write_record(_entry())
        _api, fake, _log = env({"targets": MOVED}, fake_kwargs)

        result = _sync()

        assert result.exit_code == 1, (label, result.output)
        line = _line_with(result.output, NAME, "re-send failed: ")
        assert line.split("re-send failed: ", 1)[1].strip(), label
        if label == "read-back 2 mm/s off":
            assert "step 2" in line, line
        assert [workout_id for workout_id, _body in fake.updates] == [WORKOUT_ID, WORKOUT_ID], label
        (_i, attempt), (_j, restore) = fake.updates
        assert _same_targets(_targets(attempt), [MOVED]), label
        assert _steps(restore) == _steps(_stored()), label
        assert _same_targets(_targets(restore), [SENT]), label
        assert _same_targets(_targets(fake.workouts[WORKOUT_ID]), [SENT]), label
        entry = _record()[WORKOUT_ID]
        assert _same_targets(entry.targets_mps, [SENT]), label
        assert _same_targets(workouts_record.pending_targets(entry) or [], [MOVED]), label
        assert entry.state == "sent", label
        assert "Re-sent" not in result.output, label


def test_ac8_restore_failed_next_sync_resends(env) -> None:
    # AC-8: the read-back is off and the restore also fails, so Garmin keeps the pending version.
    # The next sync finds Garmin's copy equal to the pending targets, treats it as not edited and
    # re-sends it (never left alone).
    _write_record(_entry())
    _api, fake, _log = env(
        {"targets": MOVED},
        {
            "edit_on_read": {WORKOUT_ID: _edit_on_read_number(2, _readback_two_mm_off)},
            "fail_restore": {WORKOUT_ID: garmin.GarminError("Garmin answered 500", status=500)},
        },
    )

    first = _sync()

    assert first.exit_code == 1, first.output
    _line_with(first.output, NAME, "re-send failed: ")
    assert len(fake.updates) == 2
    assert _same_targets(_targets(fake.workouts[WORKOUT_ID]), [MOVED])
    entry = _record()[WORKOUT_ID]
    assert entry.state == "sent"
    assert _same_targets(workouts_record.pending_targets(entry) or [], [MOVED])

    second = _sync()

    assert second.exit_code == 0, second.output
    assert "changed in Connect" not in second.output
    assert _resend_lines(second.output) == [
        f"Re-sent {NAME} for Sat 19 Dec: {SENT_RANGE} -> {MOVED_RANGE}; sync your watch to get it"
    ]
    assert len(fake.updates) == 3
    entry = _record()[WORKOUT_ID]
    assert entry.state == "sent"
    assert _same_targets(entry.targets_mps, [MOVED])
    assert workouts_record.pending_targets(entry) is None


# ---------------------------------------------------------------------------
# AC-9: sync's other work and the unattended limits
# ---------------------------------------------------------------------------


def _activity(activity_id: int, local: str, gmt: str) -> dict[str, Any]:
    return {
        "activityId": activity_id,
        "activityName": f"run {activity_id}",
        "startTimeLocal": local,
        "startTimeGMT": gmt,
        "activityType": {"typeKey": "running", "typeId": 1, "parentTypeId": 17},
        "eventType": {"typeKey": "uncategorized", "typeId": 9},
        "distance": 8000.0,
        "duration": 2400.0,
        "manualActivity": False,
    }


def test_ac9_order_after_tags_and_no_create(env) -> None:
    # AC-9: a run to upload today and moved paces: uploads, then tags, then the re-send; sync never
    # calls upload, schedule, unschedule or delete.
    _write_record(_entry())
    api, fake, log = env({"targets": MOVED})
    fake.activities = [_activity(101, "2026-12-17 07:00:00", "2026-12-17 15:00:00")]

    result = _sync()

    assert result.exit_code == 0, result.output
    assert api.base.uploads == [b"ACT-101"]
    upload = log.index("api POST /sessions")
    tags = len(log) - 1 - log[::-1].index("api PUT /race-tags")
    resend = [i for i, event in enumerate(log) if event.startswith(("api GET /workouts/shapes/", "garmin "))]
    assert resend, log
    assert upload < tags < min(resend), log
    assert log.index("garmin get_workout") > tags
    for method in ("upload_workout", "schedule_workout", "unschedule", "delete_workout"):
        assert fake.named(method) == [], method
    assert [name for name, _args in fake.writes] == ["update_workout"]
    assert _resend_lines(result.output) == [
        f"Re-sent {NAME} for Sat 19 Dec: {SENT_RANGE} -> {MOVED_RANGE}; sync your watch to get it"
    ]


def test_ac9_help_says_it_resends() -> None:
    # AC-9: `runcoach sync --help` says it re-sends runcoach workouts whose paces moved.
    shown = runner.invoke(app, ["sync", "--help"])

    assert shown.exit_code == 0, shown.output
    flat = " ".join(shown.output.translate({ord(c): " " for c in "│╭╮╰╯─"}).split())
    assert "re-sends runcoach workouts whose paces moved" in flat, flat


def test_ac9_tags_setup_fake_fails_on_a_write(
    monkeypatch: pytest.MonkeyPatch,
    install_mock_client,
    prewritten_config,
    openapi_with,
    fake_api,
    fake_garmin,
) -> None:
    # AC-9: sync with the tags tests' setup (install_mock_client, prewritten_config, openapi_with,
    # a tags API mock) and the sync tests' FakeGarmin, which serves the sent copy on read and
    # fails on any write: the re-send's update_workout raises and nothing is written.
    monkeypatch.setattr(sync, "_library_missing", lambda: False)
    monkeypatch.setattr(sync, "today", lambda: TODAY)
    monkeypatch.setattr(sessions, "LOCAL_ZONE", timezone(timedelta(hours=-8)))
    _write_record(_entry())
    log: list[str] = []
    install_mock_client(ResendApi(fake_api(doc=openapi_with("setRaceTags")), log, MOVED))

    class ReadOnlyGarmin(fake_garmin):
        def __init__(self) -> None:
            super().__init__()
            self.held = _stored()
            self.attempts: list[str] = []

        def get_workout(self, workout_id: int) -> dict[str, Any]:
            if workout_id != WORKOUT_ID:
                raise AssertionError(f"unexpected read of workout {workout_id}")
            return copy.deepcopy(self.held)

        def scheduled(self, year: int, month: int) -> list[dict[str, Any]]:
            return [_item(WORKOUT_ID, SCHEDULE_ID, DAY)] if (year, month) == (2026, 12) else []

        def update_workout(self, workout_id: int, body: dict[str, Any]) -> None:
            self.attempts.append("update_workout")
            super().update_workout(workout_id, body)

    client = ReadOnlyGarmin()
    monkeypatch.setattr(sync, "_adapter", lambda: SimpleNamespace(open_client=lambda: client))

    result = _sync()

    assert isinstance(result.exception, AssertionError), (result.exception, result.output)
    assert str(result.exception) == "unexpected Garmin write: update_workout"
    assert client.attempts == ["update_workout"]
    assert client.held == _stored()
