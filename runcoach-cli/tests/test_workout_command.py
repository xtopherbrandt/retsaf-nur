"""``runcoach workout send|list|remove`` end to end (F045 AC-3 to AC-13).

Each test runs the real CLI (``CliRunner`` over ``main.app``) against a mock API serving ``GET
/workouts/shapes/{name}`` from the shape fixtures under ``fixtures/workout_shapes/`` (what the route
serves on the paces seed store, today 2026-12-17; the API's ``test_workout_shapes.py`` checks the
tempo fixture equals the route's body) and against ``FakeGarminWorkouts`` from the conftest, handed
to the command through ``sync._adapter``. The fake records every call and fails the test on a call
it was not set up for: a write when writes are refused, or any call naming a workout runcoach did
not send (``protected``), so "receives no call" is checked by the fake itself.

Every test runs under the conftest's ``requests`` + ``curl_cffi`` block and ends by asserting the
block saw nothing. The upload errors of AC-8 and AC-13 are what the adapter really produces: the
installed library's ``upload_workout`` is run against a stubbed session answering a status or
raising a ``requests`` error, and its exception goes through ``garmin_connect.translate_error``.

Dates are the athlete's local days: today 2026-12-17, the workout day 2026-12-19 (a Saturday).
Expected pace text is computed here from the served floats (``m:ss.s``, half up to the tenth).
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import sys
from collections.abc import Callable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import requests
from runcoach_cli import config, garmin_connect, workouts_record
from runcoach_cli.commands import sync
from typer.testing import CliRunner

HERE = Path(__file__).parent
SHAPES = HERE / "fixtures" / "workout_shapes"
TODAY = date(2026, 12, 17)
DAY = date(2026, 12, 19)
DAY_TEXT = DAY.strftime("%a %d %b")
SENT_LINE = f"Sent. It is on your Garmin calendar for {DAY_TEXT}; sync your watch to get it."
UPLOAD_URL = ("POST", "https://connectapi.garmin.com/workout-service/workout")
# A Garmin Coach workout and its calendar item; runcoach never calls either.
COACH_ID, COACH_SCHEDULE_ID = 900, 6001
# A runcoach workout already in the send record (AC-8), and an unrecorded one of the same name
# created before the send began; neither may receive a call.
RECORDED_ID, OLDER_ID = 500, 400

runner = CliRunner()


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


oracle = _load_by_path("garmin_workout_oracle", HERE / "support" / "garmin_workout_oracle.py")


def _shape(name: str) -> dict[str, Any]:
    return json.loads((SHAPES / f"{name}.json").read_text(encoding="utf-8"))


TEMPO = _shape("tempo")
TEMPO_TARGET = TEMPO["steps"][1]["intensity"]["resolved_target"]
VALUE_ONE = 1000 / TEMPO_TARGET["slow_s_per_km"]
VALUE_TWO = 1000 / TEMPO_TARGET["fast_s_per_km"]


def _tenths(s_per_km: float) -> str:
    """A pace as ``m:ss.s``, half up to the tenth of a second."""
    tenths = int((Decimal(repr(s_per_km)) * 10).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    minutes, rest = divmod(tenths, 600)
    return f"{minutes}:{rest // 10:02d}.{rest % 10}"


TEMPO_FAST_TEXT = _tenths(TEMPO_TARGET["fast_s_per_km"])
TEMPO_SLOW_TEXT = _tenths(TEMPO_TARGET["slow_s_per_km"])


def _tempo_oracle() -> dict[str, Any]:
    return oracle.tempo(TEMPO_TARGET["fast_s_per_km"], TEMPO_TARGET["slow_s_per_km"], TEMPO["anchors_line"])


def _stored(workout_id: int, name: str, created: str) -> dict[str, Any]:
    """A workout as Garmin's library holds it."""
    body = _tempo_oracle()
    body.update(workoutId=workout_id, workoutName=name, createdDate=created)
    return body


def _entry(
    workout_id: int,
    day: date,
    *,
    shape: str = "tempo",
    schedule_id: int | None = 7001,
    targets: list[tuple[float, float]] | None = None,
    state: str = "sent",
) -> workouts_record.SentEntry:
    if shape == "tempo":
        name, knobs, rows = "runcoach Tempo 20:00", {"work_s": 1200}, ["tempo"]
    else:
        name, knobs, rows = (
            "runcoach VO2max 5x3:00",
            {"reps": 5, "rep_s": 180, "recovery_s": 120},
            ["vo2max_intervals"],
        )
    return workouts_record.SentEntry(
        workout_id=workout_id,
        schedule_id=schedule_id,
        day=day,
        name=name,
        shape=shape,
        knobs=knobs,
        rows=rows,
        targets_mps=targets or [(VALUE_ONE, VALUE_TWO)],
        anchors_line=TEMPO["anchors_line"],
        sent_at="2026-12-10T08:00:00+00:00",
        state=state,  # type: ignore[arg-type]
    )


class ShapeApi:
    """The API as ``runcoach workout`` sees it: ``GET /workouts/shapes/{name}`` serves the fixture
    (``date`` echoed from the query) or ``bodies[name]`` when given; ``refuse(name, params)``
    returning a detail answers 422 with it. Any other request fails the test."""

    def __init__(
        self,
        bodies: dict[str, dict[str, Any]] | None = None,
        refuse: Callable[[str, dict[str, str]], str | None] | None = None,
    ) -> None:
        self.bodies = bodies or {}
        self.refuse = refuse
        self.requests: list[tuple[str, dict[str, str]]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method != "GET" or not path.startswith("/workouts/shapes/"):
            raise AssertionError(f"unexpected request {request.method} {request.url}")
        name = path.removeprefix("/workouts/shapes/")
        params = dict(request.url.params)
        self.requests.append((name, params))
        detail = self.refuse(name, params) if self.refuse is not None else None
        if detail is not None:
            return httpx.Response(422, json={"detail": detail})
        body = copy.deepcopy(self.bodies.get(name) or _shape(name))
        body["date"] = params.get("date")
        return httpx.Response(200, json=body)


@pytest.fixture(autouse=True)
def offline(garmin_block: list[str]):
    """Every test here runs under the block and ends with nothing having reached the network."""
    yield garmin_block
    assert garmin_block == [], f"a request left the test: {garmin_block}"


@pytest.fixture
def cli(prewritten_config: Path, monkeypatch: pytest.MonkeyPatch, install_mock_client):
    """``cli(args, fake=None, api=None, input="")`` runs ``runcoach workout <args>``; with no
    ``fake`` opening Garmin fails the test. Returns ``(result, opened)``: ``opened`` counts the
    clients opened."""
    monkeypatch.setattr(sync, "_library_missing", lambda: False)
    monkeypatch.setattr(sync, "today", lambda: TODAY)
    try:
        from runcoach_cli.commands import workout as workout_module
    except ImportError:
        workout_module = None
    if workout_module is not None and hasattr(workout_module, "today"):
        monkeypatch.setattr(workout_module, "today", lambda: TODAY)

    def run(
        args: list[str], fake: Any = None, api: ShapeApi | None = None, input: str = ""
    ) -> tuple[Any, list[int]]:
        from runcoach_cli.main import app

        install_mock_client(api or ShapeApi())
        opened: list[int] = []

        def open_client():
            opened.append(1)
            if fake is None:
                raise AssertionError("unexpected Garmin client opened")
            return fake

        monkeypatch.setattr(sync, "_adapter", lambda: SimpleNamespace(open_client=open_client))
        result = runner.invoke(app, ["workout", *args], input=input)
        print(f"$ runcoach workout {' '.join(args)}  (input {input!r}) -> exit {result.exit_code}")
        print(result.output)
        if fake is not None:
            print("garmin calls:", [name for name, _args in fake.calls])
            assert fake.violations == [], f"a call the test did not expect reached Garmin: {fake.violations}"
        return result, opened

    return run


def _garmin_error(library_garmin, answer: object) -> Exception:
    """What the adapter raises for an upload answered with ``answer`` (a status, or a ``requests``
    error raised by the session): the installed library's own exception, translated."""
    lib, session = library_garmin(lambda method, url, params: answer)
    with pytest.raises(Exception) as caught:
        lib.upload_workout({"workoutName": "runcoach error probe"})
    assert session.requests and session.requests[0] == UPLOAD_URL, session.requests
    return garmin_connect.translate_error(caught.value)


def _record() -> dict[int, workouts_record.SentEntry]:
    return workouts_record.read_record()


def _no_record_written() -> bool:
    return not workouts_record.record_path().exists()


def _send_tempo(cli, fake, *extra: str, input: str = "y\n", api: ShapeApi | None = None):
    return cli(["send", "tempo", "--date", DAY.isoformat(), *extra], fake=fake, api=api, input=input)


def _off_by(key: str, delta: float) -> Callable[[dict[str, Any]], None]:
    def edit(workout: dict[str, Any]) -> None:
        [work] = oracle.work_steps(workout)
        work[key] += delta

    return edit


def _drop_cooldown(workout: dict[str, Any]) -> None:
    workout["workoutSegments"][0]["workoutSteps"].pop()


def test_ac3_cli_exit2_and_second_on_a_day(cli, fake_garmin_workouts) -> None:
    # AC-3: a knob outside its range or a past date: the API's 422 detail, exit 2, nothing sent; a
    # date that already holds a runcoach workout names it and says to remove it first.
    refusals = {
        ("tempo", "work_s", "2401"): "--work must be 20:00 to 40:00",
        ("vo2max", "rep_s", "119"): "--rep must be 2:00 to 5:00",
        ("tempo", "date", "2026-12-16"): "date 2026-12-16 is before today (2026-12-17)",
    }

    def refuse(name: str, params: dict[str, str]) -> str | None:
        for (shape, key, value), detail in refusals.items():
            if name == shape and params.get(key) == value:
                return detail
        return None

    cases = [
        (["send", "tempo", "--date", "2026-12-19", "--work", "40:01"], "20:00 to 40:00", ("work_s", "2401")),
        (["send", "vo2max", "--date", "2026-12-19", "--rep", "1:59"], "2:00 to 5:00", ("rep_s", "119")),
        (["send", "tempo", "--date", "2026-12-16"], "before today", ("date", "2026-12-16")),
    ]
    for args, words, (key, value) in cases:
        fake = fake_garmin_workouts(allow_writes=False)
        api = ShapeApi(refuse=refuse)
        result, opened = cli(args, fake=fake, api=api, input="y\n")
        assert result.exit_code == 2, (args, result.output)
        assert words in result.output, (args, result.output)
        assert api.requests and api.requests[-1][1].get(key) == value, (args, api.requests)
        assert fake.calls == [] and opened == [], (args, fake.calls)
    assert _no_record_written()

    workouts_record.write_record({RECORDED_ID: _entry(RECORDED_ID, DAY, shape="vo2max")})
    fake = fake_garmin_workouts(allow_writes=False)
    result, opened = cli(["send", "tempo", "--date", DAY.isoformat()], fake=fake, input="y\n")
    assert result.exit_code == 2, result.output
    assert "runcoach VO2max 5x3:00" in result.output and "remove it first" in result.output, result.output
    assert fake.writes == [], fake.calls
    assert list(_record()) == [RECORDED_ID]


def test_ac4_unavailable_no_garmin_call(cli) -> None:
    # AC-4: a store with no threshold: the tempo row is unavailable, the shape too; no Garmin call.
    unavailable = _shape("tempo")
    unavailable.update(status="unavailable", reason="no_threshold", anchors_line="rests on: no race")
    unavailable["steps"][1]["intensity"]["resolved_target"] = None
    result, opened = cli(
        ["send", "tempo", "--date", "2026-12-18"], api=ShapeApi({"tempo": unavailable}), input="y\n"
    )
    assert result.exit_code == 1, result.output
    assert "tempo unavailable: no threshold pace" in result.output
    assert opened == []
    assert _no_record_written()


def test_ac5_n_enter_dry_run_write_nothing(cli, fake_garmin_workouts) -> None:
    # AC-5: N, Enter or --dry-run: the steps print with their paces, nothing is written to Garmin
    # and no send record is written.
    for extra, answer in (([], "n\n"), ([], "\n"), (["--dry-run"], "")):
        fake = fake_garmin_workouts(allow_writes=False)
        result, opened = _send_tempo(cli, fake, *extra, input=answer)
        assert result.exit_code == 0, (extra, answer, result.output)
        assert TEMPO_FAST_TEXT in result.output and TEMPO_SLOW_TEXT in result.output, result.output
        assert TEMPO["anchors_line"] in result.output, result.output
        assert fake.writes == [] and opened == [], (extra, answer, fake.calls)
        assert _no_record_written(), (extra, answer)


def test_ac6_y_sends_checks_schedules_records(cli, fake_garmin_workouts) -> None:
    # AC-6: y uploads the oracle's JSON once, reads it back, schedules it for the day, takes the
    # schedule id from the month read, records it under the workout id and prints the Sent line.
    fake = fake_garmin_workouts()
    result, _opened = _send_tempo(cli, fake)
    assert result.exit_code == 0, result.output
    [uploaded] = fake.uploads
    [work] = oracle.work_steps(uploaded)
    assert work["targetValueOne"] == VALUE_ONE and abs(VALUE_ONE - 3.7572) < 0.0001, work
    assert work["targetValueTwo"] == VALUE_TWO and abs(VALUE_TWO - 3.9896) < 0.0001, work
    assert uploaded["workoutName"] == "runcoach Tempo 20:00"
    assert uploaded == _tempo_oracle()
    names = [name for name, _args in fake.calls]
    assert [name for name, _args in fake.writes] == ["upload_workout", "schedule_workout"], names
    assert fake.named("get_workout") == [(1001,)], names
    assert fake.named("schedule_workout") == [(1001, DAY)], names
    assert names.index("get_workout") < names.index("schedule_workout"), names
    after = names[names.index("schedule_workout") :]
    assert ("scheduled", (2026, 12)) in fake.calls[names.index("schedule_workout") :], after
    entry = _record()[1001]
    assert (entry.schedule_id, entry.day, entry.name, entry.shape, entry.state) == (
        7001,
        DAY,
        "runcoach Tempo 20:00",
        "tempo",
        "sent",
    ), entry
    assert entry.rows == ["tempo"] and entry.knobs.get("work_s") == 1200, entry
    assert entry.targets_mps == [(VALUE_ONE, VALUE_TWO)], entry.targets_mps
    assert entry.anchors_line == TEMPO["anchors_line"]
    assert DAY_TEXT == "Sat 19 Dec"
    assert SENT_LINE in result.output


def test_ac7_readback_2mm_off_deletes(cli, fake_garmin_workouts) -> None:
    # AC-7: a target 2 mm/s off (either end) or a missing step on read-back: the upload is deleted,
    # nothing scheduled or recorded, the message names the step, exit 1.
    for edit, names_step in (
        (_off_by("targetValueOne", -0.002), True),
        (_off_by("targetValueTwo", +0.002), True),
        (_drop_cooldown, False),
    ):
        fake = fake_garmin_workouts(edit_on_read={1001: edit})
        result, _opened = _send_tempo(cli, fake)
        assert result.exit_code == 1, result.output
        assert len(fake.uploads) == 1
        assert fake.named("delete_workout") == [(1001,)], fake.calls
        assert fake.named("schedule_workout") == [], fake.calls
        assert _no_record_written()
        if names_step:
            assert "step 2" in result.output, result.output
        assert SENT_LINE not in result.output


def _with_recorded(fake_garmin_workouts, **kwargs: Any):
    """AC-8's account: a recorded ``runcoach Tempo 20:00`` (in the send record, on another day) and
    an unrecorded one of the same name created before the send; both protected."""
    workouts_record.write_record({RECORDED_ID: _entry(RECORDED_ID, date(2026, 12, 24), schedule_id=6500)})
    return fake_garmin_workouts(
        workouts={
            RECORDED_ID: _stored(RECORDED_ID, "runcoach Tempo 20:00", "2026-12-10T08:00:00.0"),
            OLDER_ID: _stored(OLDER_ID, "runcoach Tempo 20:00", "2026-12-11T08:00:00.0"),
        },
        calendar=[
            {
                "id": 6500,
                "itemType": "workout",
                "workoutId": RECORDED_ID,
                "title": "runcoach Tempo 20:00",
                "date": "2026-12-24",
            }
        ],
        protected={RECORDED_ID, OLDER_ID},
        **kwargs,
    )


def test_ac8_landed_and_matching_is_kept(cli, fake_garmin_workouts, library_garmin) -> None:
    # AC-8: a 502 after Garmin stored the workout: one upload, the list is paged, the landed copy
    # matches, so it is scheduled and recorded as in AC-6; exit 0.
    error = _garmin_error(library_garmin, 502)
    assert getattr(error, "status", None) == 502, error
    fake = _with_recorded(fake_garmin_workouts, upload_error=error, upload_lands=True)
    result, _opened = _send_tempo(cli, fake)
    assert result.exit_code == 0, result.output
    assert len(fake.uploads) == 1
    assert fake.named("list_workouts"), fake.calls
    assert fake.named("schedule_workout") == [(1001, DAY)], fake.calls
    assert fake.named("delete_workout") == [], fake.calls
    record = _record()
    assert sorted(record) == [RECORDED_ID, 1001] and record[1001].schedule_id == 7001, record
    assert SENT_LINE in result.output


def test_ac8_landed_but_differs_is_deleted(cli, fake_garmin_workouts, library_garmin) -> None:
    # AC-8: a timeout (no status) and a 502, each after the workout landed with a target that
    # differs: one upload, the landed copy deleted, nothing scheduled or recorded, exit 1.
    timeout = _garmin_error(library_garmin, requests.Timeout("read timed out"))
    assert getattr(timeout, "status", None) is None, timeout
    for error in (timeout, _garmin_error(library_garmin, 502)):
        fake = _with_recorded(
            fake_garmin_workouts,
            upload_error=error,
            upload_lands=True,
            edit_on_read={1001: _off_by("targetValueOne", -0.002)},
        )
        result, _opened = _send_tempo(cli, fake)
        assert result.exit_code == 1, (error, result.output)
        assert len(fake.uploads) == 1, error
        assert fake.named("list_workouts"), (error, fake.calls)
        assert fake.named("delete_workout") == [(1001,)], (error, fake.calls)
        assert fake.named("schedule_workout") == [], (error, fake.calls)
        assert list(_record()) == [RECORDED_ID], error
        assert SENT_LINE not in result.output


def test_ac8_not_landed_says_not_sent(cli, fake_garmin_workouts, library_garmin) -> None:
    # AC-8: a timeout and nothing landed: one upload, the list is paged, none found: not sent, exit 1.
    error = _garmin_error(library_garmin, requests.Timeout("read timed out"))
    fake = _with_recorded(fake_garmin_workouts, upload_error=error)
    result, _opened = _send_tempo(cli, fake)
    assert result.exit_code == 1, result.output
    assert len(fake.uploads) == 1
    assert fake.named("list_workouts"), fake.calls
    assert [name for name, _args in fake.writes] == ["upload_workout"], fake.calls
    assert fake.named("get_workout") == [], fake.calls
    assert "not sent" in result.output.lower(), result.output
    assert list(_record()) == [RECORDED_ID]


def test_ac8_4xx_skips_the_check(cli, fake_garmin_workouts, library_garmin) -> None:
    # AC-8: a 4xx with a status (400, 401, 403, 404, 429) skips the check: one upload, no list read,
    # nothing recorded, exit 1.
    for status in (400, 401, 403, 404, 429):
        error = _garmin_error(library_garmin, status)
        fake = _with_recorded(fake_garmin_workouts, upload_error=error)
        result, _opened = _send_tempo(cli, fake)
        assert result.exit_code == 1, (status, type(error).__name__, result.output)
        assert len(fake.uploads) == 1, status
        assert fake.named("list_workouts") == [], (status, fake.calls)
        assert [name for name, _args in fake.writes] == ["upload_workout"], (status, fake.calls)
        assert list(_record()) == [RECORDED_ID], status


def test_ac9_clash_note_and_coach_untouched(cli, fake_garmin_workouts) -> None:
    # AC-9: a Garmin Coach workout "Tempo Run" and a finished activity "Morning Run" on the day: only
    # the workout item counts; the note prints, the send goes on, the Coach workout gets no call.
    fake = fake_garmin_workouts(
        workouts={COACH_ID: _stored(COACH_ID, "Tempo Run", "2026-11-01T08:00:00.0")},
        calendar=[
            {
                "id": COACH_SCHEDULE_ID,
                "itemType": "workout",
                "workoutId": COACH_ID,
                "title": "Tempo Run",
                "date": DAY.isoformat(),
            },
            {
                "id": 6002,
                "itemType": "activity",
                "workoutId": None,
                "title": "Morning Run",
                "date": DAY.isoformat(),
            },
        ],
        protected={COACH_ID},
    )
    result, _opened = _send_tempo(cli, fake)
    assert result.exit_code == 0, result.output
    note = f'Note: Garmin\'s calendar already has "Tempo Run" on {DAY_TEXT}. Both will be there; pick one on the watch.'
    assert note in result.output, result.output
    assert "Morning Run" not in result.output
    assert fake.named("schedule_workout") == [(1001, DAY)], fake.calls
    assert sorted(_record()) == [1001]
    assert SENT_LINE in result.output


def test_ac10_list_sent_and_today(cli) -> None:
    # AC-10: one recorded workout: its date, name, the range sent and today's range per work step.
    sent = (3.75, 3.98)
    workouts_record.write_record({1001: _entry(1001, DAY, targets=[sent])})
    api = ShapeApi()
    result, opened = cli(["list"], api=api)
    assert result.exit_code == 0, result.output
    assert DAY.isoformat() in result.output or DAY_TEXT in result.output, result.output
    assert "runcoach Tempo 20:00" in result.output
    sent_fast, sent_slow = _tenths(1000 / sent[1]), _tenths(1000 / sent[0])
    assert (sent_fast, sent_slow) == ("4:11.3", "4:26.7")
    assert sent_fast in result.output and sent_slow in result.output, result.output
    assert TEMPO_FAST_TEXT in result.output and TEMPO_SLOW_TEXT in result.output, result.output
    assert api.requests and api.requests[0][0] == "tempo" and api.requests[0][1].get("work_s") == "1200", (
        api.requests
    )
    assert opened == []


def test_ac11_remove_only_own(cli, fake_garmin_workouts) -> None:
    # AC-11: remove unschedules and deletes the recorded runcoach workout and drops it; the Garmin
    # Coach workout on the same day gets no call; a day with no runcoach workout says so, exit 1.
    workouts_record.write_record({1001: _entry(1001, DAY, schedule_id=7001)})
    fake = fake_garmin_workouts(
        workouts={
            1001: _stored(1001, "runcoach Tempo 20:00", "2026-12-17T08:00:00.0"),
            COACH_ID: _stored(COACH_ID, "Tempo Run", "2026-11-01T08:00:00.0"),
        },
        calendar=[
            {
                "id": 7001,
                "itemType": "workout",
                "workoutId": 1001,
                "title": "runcoach Tempo 20:00",
                "date": DAY.isoformat(),
            },
            {
                "id": COACH_SCHEDULE_ID,
                "itemType": "workout",
                "workoutId": COACH_ID,
                "title": "Tempo Run",
                "date": DAY.isoformat(),
            },
        ],
        protected={COACH_ID},
    )
    result, _opened = cli(["remove", DAY.isoformat()], fake=fake, input="y\n")
    assert result.exit_code == 0, result.output
    assert fake.named("unschedule") == [(7001,)], fake.calls
    assert fake.named("delete_workout") == [(1001,)], fake.calls
    assert [name for name, _args in fake.writes] == ["unschedule", "delete_workout"], fake.calls
    assert _record() == {}
    calls = list(fake.calls)
    result, _opened = cli(["remove", "2026-12-20"], fake=fake, input="y\n")
    assert result.exit_code == 1, result.output
    assert "No runcoach workout on" in result.output, result.output
    assert fake.calls == calls


def test_ac13_schedule_fails_upload_deleted(cli, fake_garmin_workouts, library_garmin) -> None:
    # AC-13: the upload reads back right, then scheduling fails: the month is read for the workout
    # id, it is not on the calendar, the upload is deleted; the schedule is never re-posted.
    fake = fake_garmin_workouts(schedule_error=_garmin_error(library_garmin, 502))
    result, _opened = _send_tempo(cli, fake)
    assert result.exit_code == 1, result.output
    names = [name for name, _args in fake.calls]
    assert fake.named("schedule_workout") == [(1001, DAY)], names
    assert "scheduled" in names[names.index("schedule_workout") :], names
    assert fake.named("delete_workout") == [(1001,)], names
    assert _no_record_written()
    assert SENT_LINE not in result.output


def test_ac13_record_write_fails_prints_ids(cli, fake_garmin_workouts) -> None:
    # AC-13: the record write fails after upload and schedule: both Garmin ids print, exit 1.
    blocker = config.CONFIG_PATH.parent / f".{workouts_record.RECORD_FILE_NAME}.{os.getpid()}.tmp"
    blocker.mkdir(parents=True)
    fake = fake_garmin_workouts()
    result, _opened = _send_tempo(cli, fake)
    assert result.exit_code == 1, result.output
    assert fake.named("schedule_workout") == [(1001, DAY)], fake.calls
    assert "1001" in result.output and "7001" in result.output, result.output
    assert _no_record_written()
    assert SENT_LINE not in result.output


def test_ac13_remove_partial_keeps_entry(cli, fake_garmin_workouts, library_garmin) -> None:
    # AC-13: remove fails between unschedule and delete: the entry stays, marked remove_partial, exit 1.
    workouts_record.write_record({1001: _entry(1001, DAY, schedule_id=7001)})
    fake = fake_garmin_workouts(
        workouts={1001: _stored(1001, "runcoach Tempo 20:00", "2026-12-17T08:00:00.0")},
        calendar=[
            {
                "id": 7001,
                "itemType": "workout",
                "workoutId": 1001,
                "title": "runcoach Tempo 20:00",
                "date": DAY.isoformat(),
            }
        ],
        delete_error=_garmin_error(library_garmin, 502),
    )
    result, _opened = cli(["remove", DAY.isoformat()], fake=fake, input="y\n")
    assert result.exit_code == 1, result.output
    assert fake.named("unschedule") == [(7001,)] and fake.named("delete_workout") == [(1001,)], fake.calls
    record = _record()
    assert list(record) == [1001] and record[1001].state == "remove_partial", record


def test_ac12_cli_tests_offline_under_the_block(cli, fake_garmin_workouts, offline, monkeypatch) -> None:
    # AC-12: a whole send runs with garminconnect unimportable: the fake's module and the command
    # never import it, and the block saw no request.
    for name in [m for m in sys.modules if m.split(".")[0] == "garminconnect"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "garminconnect", None)  # any import of it now raises
    fake = fake_garmin_workouts()
    result, _opened = _send_tempo(cli, fake)
    assert result.exit_code == 0, result.output
    assert SENT_LINE in result.output
    assert sys.modules.get("garminconnect") is None
    assert [m for m in sys.modules if m.startswith("garminconnect.")] == []
    assert type(fake).__module__ != "garminconnect" and "garminconnect" not in fake_garmin_workouts.__module__
    assert offline == []
