"""``runcoach ready``: fetch, ask, judge, print, and offer a Garmin write only on a y (F047).

One test per behaviour of the story's acceptance criteria (AC-1, AC-6, AC-7, AC-9 to AC-14), written
from the story, the register rows REG-38 to REG-43 and the owner rulings R5e and R8 to R10, before
the command existed.

Each test runs the real CLI (``CliRunner`` over ``main.app``) against:

- a mock API (``ReadyApi``, installed with ``install_mock_client``): ``POST /wellness`` records the
  answers, ``GET /readiness`` serves the verdict body the test gives (the route's own rules are
  ``runcoach-api/tests/test_readiness_route.py``'s), ``GET /workouts/shapes/{name}`` serves the
  shape fixtures under ``fixtures/workout_shapes/`` and refuses a tempo work time outside 20:00 to
  40:00 with a 422 as the route does, and everything ``runcoach sync`` reads falls through to the
  conftest's ``FakeApi``;
- ``FakeGarminWorkouts`` from the conftest, handed over through ``sync._adapter``; it fails the test
  on any call naming a workout runcoach did not send (``protected``) and, with
  ``allow_writes=False``, on any write;
- ``sync.fetch`` replaced on the module by a recorder (``Fetch``), so the morning fetch is seen,
  ordered against the questions and the API calls, and can be made to fail.

The Garmin Coach calendar items are shaped as the read-only capture of the athlete's calendar
(``captures/sprint-036-planning/coach-calendar/``, Nov 2026) shows them: ``itemType`` ``workout``,
``title``, ``workoutId``, ``atpPlanId``, ``date``, ``id``; an event and finished activities are
other item types.

Today is the athlete's local Thu 17 Dec 2026 in ``America/Vancouver``. Every test runs under the
conftest's ``requests`` + ``curl_cffi`` block and ends by asserting the block saw nothing.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import sys
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from runcoach_cli import garmin, workouts_record
from runcoach_cli.commands import sync
from runcoach_cli.commands.sessions import _write_utf8
from typer.testing import CliRunner

pytestmark = pytest.mark.usefixtures("fresh_sync_state")

HERE = Path(__file__).parent
SHAPES = HERE / "fixtures" / "workout_shapes"
runner = CliRunner()

ZONE_NAME = "America/Vancouver"
TODAY = date(2026, 12, 17)  # Thu 17 Dec
YESTERDAY = TODAY - timedelta(days=1)
ITEMS = ("fatigue", "sleep", "soreness", "stress", "mood")
TEMPO_ID, VO2_ID, SCHEDULE_ID = 1001, 1002, 7001
SOFTEN_PROMPT = "Send the softened version to Garmin? [y/N]"
REMOVE_PROMPT = "Remove today's workout from Garmin? [y/N]"
AMBER_ADVICE = "cut the work by about 40% or drop one intensity"
RED_ADVICE = "run easy or rest"
FETCH_MARK = "[fetch ran]"
FIVE_ANSWERS = "1\n1\n1\n1\n1\n"
FIVE_SKIPS = "\n\n\n\n\n"
# Garmin Coach's plan id on the captured calendar.
ATP_PLAN = 1787370484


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
VO2 = _shape("vo2max")
TEMPO_TARGET = TEMPO["steps"][1]["intensity"]["resolved_target"]
VO2_TARGET = VO2["steps"][1]["children"][0]["intensity"]["resolved_target"]


def _mps(target: dict[str, float]) -> tuple[float, float]:
    """A served s/km range as Garmin's (slower, faster) m/s pair."""
    return 1000 / target["slow_s_per_km"], 1000 / target["fast_s_per_km"]


def _tenths(s_per_km: float) -> str:
    """A pace as ``m:ss.s``, half up to the tenth of a second."""
    tenths = int((Decimal(repr(s_per_km)) * 10).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    minutes, rest = divmod(tenths, 600)
    return f"{minutes}:{rest // 10:02d}.{rest % 10}"


# ---------------------------------------------------------------------------
# the send record and Garmin's copies
# ---------------------------------------------------------------------------


def _tempo_entry(day: date = TODAY, **extra: Any) -> workouts_record.SentEntry:
    return workouts_record.SentEntry(
        workout_id=TEMPO_ID,
        schedule_id=SCHEDULE_ID,
        day=day,
        name="runcoach Tempo 20:00",
        shape="tempo",
        knobs={"work_s": 1200},
        rows=["tempo"],
        targets_mps=[_mps(TEMPO_TARGET)],
        anchors_line=TEMPO["anchors_line"],
        sent_at="2026-12-10T08:00:00+00:00",
        state="sent",
        extra=dict(extra),
    )


def _vo2_entry(reps: int = 5) -> workouts_record.SentEntry:
    return workouts_record.SentEntry(
        workout_id=VO2_ID,
        schedule_id=SCHEDULE_ID,
        day=TODAY,
        name=f"runcoach VO2max {reps}x3:00",
        shape="vo2max",
        knobs={"reps": reps, "rep_s": 180, "recovery_s": 120},
        rows=["vo2max_intervals"],
        targets_mps=[_mps(VO2_TARGET)],
        anchors_line=VO2["anchors_line"],
        sent_at="2026-12-10T08:00:00+00:00",
        state="sent",
    )


def _stored_tempo(work_s: int = 1200) -> dict[str, Any]:
    body = oracle.tempo(
        TEMPO_TARGET["fast_s_per_km"], TEMPO_TARGET["slow_s_per_km"], TEMPO["anchors_line"], work_s
    )
    body.update(workoutId=TEMPO_ID, createdDate="2026-12-10T08:00:00.0")
    return body


def _stored_vo2(reps: int = 5) -> dict[str, Any]:
    body = oracle.vo2max(VO2_TARGET["fast_s_per_km"], VO2_TARGET["slow_s_per_km"], VO2["anchors_line"], reps)
    body.update(workoutId=VO2_ID, createdDate="2026-12-10T08:00:00.0")
    return body


def _item(workout_id: int, title: str, day: date = TODAY, schedule_id: int = SCHEDULE_ID) -> dict[str, Any]:
    return {
        "id": schedule_id,
        "itemType": "workout",
        "workoutId": workout_id,
        "title": title,
        "date": day.isoformat(),
    }


def _coach(title: str, workout_id: int, day: date = TODAY) -> dict[str, Any]:
    """A Garmin Coach plan workout as the captured calendar holds it."""
    return {
        "itemType": "workout",
        "date": day.isoformat(),
        "title": title,
        "workoutId": workout_id,
        "atpPlanId": ATP_PLAN,
        "id": workout_id + 79_000_000,
    }


def _repeat_group(body: dict[str, Any]) -> dict[str, Any]:
    [group] = [s for s in body["workoutSegments"][0]["workoutSteps"] if s["stepType"]["stepTypeId"] == 6]
    return group


def _record() -> dict[int, workouts_record.SentEntry]:
    return workouts_record.read_record()


# ---------------------------------------------------------------------------
# the readiness body the API serves
# ---------------------------------------------------------------------------


def _readiness(
    verdict: str = "GREEN",
    fired: tuple[str, ...] = (),
    *,
    hrv_day: date = TODAY,
    rhr_day: date = TODAY,
    feel_day: date | None = TODAY,
    session_end: str | None = None,
) -> dict[str, Any]:
    """A ``GET /readiness`` body as ``ReadinessResponse`` serves it; ``day`` and ``workout`` are
    echoed from the request by ``ReadyApi``."""
    recovery: dict[str, Any] = {
        "state": "none",
        "session_end": None,
        "load": None,
        "hours": None,
        "recovered_at": None,
    }
    if session_end is not None:
        recovery = {
            "state": "pending" if "recovery_pending" in fired else "passed",
            "session_end": session_end,
            "load": 84.0,
            "hours": 48,
            "recovered_at": "2026-12-17T07:30:00-08:00",
        }
    return {
        "day": TODAY.isoformat(),
        "timezone": ZONE_NAME,
        "verdict": verdict,
        "fired": list(fired),
        "hrv": {
            "verdict": "hrv_suppressed" if "hrv_suppressed" in fired else "hrv_normal",
            "cause": None,
            "day": hrv_day.isoformat(),
        },
        "resting_hr": {
            "state": "elevated" if "resting_hr_elevated" in fired else "normal",
            "bpm": 55.0 if "resting_hr_elevated" in fired else 49.0,
            "mean_bpm": 48.9,
            "threshold_bpm": 52.0,
            "day": rhr_day.isoformat(),
        },
        "recovery": recovery,
        "feel": {
            "counted": False,
            "days_collected": 3,
            "worse_items": [],
            "day": None if feel_day is None else feel_day.isoformat(),
        },
        "workout": "unknown",
    }


GREEN = _readiness()
AMBER = _readiness("AMBER", ("hrv_suppressed",))
RED = _readiness("RED", ("hrv_suppressed", "feel_worse"))


class ReadyApi:
    """The API as ``runcoach ready`` (and the ``runcoach sync`` after it) sees it.

    ``POST /wellness`` records each JSON body in ``wellness`` and answers the day's stored answers;
    ``GET /readiness`` records its query in ``readiness_requests`` and answers ``body`` with ``day``
    and ``workout`` echoed; ``GET /workouts/shapes/{name}`` serves the fixture at the asked knobs,
    refusing a tempo ``work_s`` outside 1200..2400 with a 422 as the route does; ``GET
    /sessions?on=DAY`` answers no run. Anything else goes to ``base`` (the conftest ``FakeApi``).
    Every request is logged in ``log`` as ``api <METHOD> <path>``.
    """

    def __init__(self, base: Any, log: list[str], body: dict[str, Any]) -> None:
        self.base = base
        self.log = log
        self.body = body
        self.wellness: list[dict[str, Any]] = []
        self.readiness_requests: list[dict[str, str]] = []
        self.shape_requests: list[tuple[str, dict[str, str]]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, dict(request.url.params)
        self.log.append(f"api {request.method} {path}")
        if request.method == "POST" and path == "/wellness":
            sent = json.loads(request.read())
            self.wellness.append(sent)
            stored = {item: sent.get(item) for item in ITEMS}
            day = sent.get("day") or TODAY.isoformat()
            return httpx.Response(200, json={"day": day, **stored, "answered_at": f"{day}T07:30:00-08:00"})
        if request.method == "GET" and path == "/readiness":
            self.readiness_requests.append(params)
            body = copy.deepcopy(self.body)
            body["day"] = params.get("day") or TODAY.isoformat()
            body["workout"] = params.get("workout", "unknown")
            return httpx.Response(200, json=body)
        if request.method == "GET" and path.startswith("/workouts/shapes/"):
            name = path.removeprefix("/workouts/shapes/")
            self.shape_requests.append((name, params))
            return self._shape(name, params)
        if request.method == "GET" and path == "/sessions" and "on" in params:
            return httpx.Response(200, json={"items": [], "next_cursor": None})
        return self.base(request)

    @staticmethod
    def _shape(name: str, params: dict[str, str]) -> httpx.Response:
        body = _shape(name)
        if name == "tempo":
            work_s = int(params.get("work_s", 1200))
            if not 1200 <= work_s <= 2400:
                return httpx.Response(422, json={"detail": "--work must be 20:00 to 40:00"})
            body["knobs"]["work_s"] = work_s
            body["steps"][1]["quantity"]["value"] = float(work_s)
        else:
            reps = int(params.get("reps", 5))
            body["knobs"]["reps"] = reps
            body["steps"][1]["repeat"] = reps
        body.update(today=TODAY.isoformat(), date=params.get("date"))
        return httpx.Response(200, json=body)


class Fetch:
    """Stands in for ``sync.fetch``: records each call (``calls``: client, api_url, start, end),
    logs ``fetch`` in the shared log, prints ``FETCH_MARK`` so its place among the prompts shows in
    the output, and raises ``error`` when set (after recording)."""

    def __init__(self, log: list[str], error: Exception | None = None) -> None:
        self.log = log
        self.error = error
        self.calls: list[tuple[Any, ...]] = []

    def __call__(self, client: Any, api_url: str, start: date, end: date, results: Any = None, **kwargs: Any):
        self.calls.append((client, api_url, start, end))
        self.log.append("fetch")
        _write_utf8(FETCH_MARK)
        if self.error is not None:
            raise self.error
        return [] if results is None else results


@pytest.fixture(autouse=True)
def offline(garmin_block: list[str]):
    """Every test here runs under the block and ends with nothing having reached the network."""
    yield garmin_block
    assert garmin_block == [], f"a request left the test: {garmin_block}"


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch, install_mock_client, fake_api, fake_garmin_workouts):
    """``ready(args, body=, fake=, input=, fetch_error=, open_error=, api_down=)`` runs ``runcoach
    <args>`` (``ready`` when ``args`` is None) and returns a namespace: ``result``, ``api``,
    ``fake``, ``fetch``, ``opened`` (clients opened) and ``log``. With no ``fake`` opening Garmin
    fails the test; ``open_error`` is raised by ``open_client`` instead. With ``api_down`` every API
    request is logged and refused with a connection error, as a stopped API refuses it."""
    monkeypatch.setattr(sync, "_library_missing", lambda: False)
    monkeypatch.setattr(sync, "today", lambda: TODAY)

    def run(
        args: list[str] | None = None,
        *,
        body: dict[str, Any] = GREEN,
        fake: Any = None,
        input: str = FIVE_ANSWERS,
        fetch_error: Exception | None = None,
        open_error: Exception | None = None,
        api_down: bool = False,
    ) -> SimpleNamespace:
        from runcoach_cli.main import app

        log: list[str] = []
        api = ReadyApi(fake_api(), log, body)
        if api_down:

            def refused(request: httpx.Request) -> httpx.Response:
                log.append(f"api {request.method} {request.url.path}")
                raise httpx.ConnectError("connection refused", request=request)

            install_mock_client(refused)
        else:
            install_mock_client(api)
        fetch = Fetch(log, fetch_error)
        monkeypatch.setattr(sync, "fetch", fetch)
        opened: list[int] = []

        def open_client():
            opened.append(1)
            if open_error is not None:
                raise open_error
            if fake is None:
                raise AssertionError("unexpected Garmin client opened")
            return fake

        monkeypatch.setattr(sync, "_adapter", lambda: SimpleNamespace(open_client=open_client))
        argv = ["ready"] if args is None else args
        result = runner.invoke(app, argv, input=input)
        print(f"$ runcoach {' '.join(argv)}  (input {input!r}) -> exit {result.exit_code}")
        print(result.output)
        if result.exception is not None and not isinstance(result.exception, SystemExit):
            print(f"exception: {result.exception!r}")
        if fake is not None:
            print("garmin calls:", [name for name, _args in fake.calls])
            assert fake.violations == [], f"a call the test did not expect reached Garmin: {fake.violations}"
        return SimpleNamespace(result=result, api=api, fake=fake, fetch=fetch, opened=opened, log=log)

    return run


def _workout_sent(run: SimpleNamespace) -> str:
    """The ``workout`` of the last ``GET /readiness``: the one the verdict was judged with."""
    assert run.api.readiness_requests, "GET /readiness was never called"
    return run.api.readiness_requests[-1].get("workout", "")


def _verdict_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if re.match(r"\s*(GREEN|AMBER|RED)\b", line)]


_SIGNAL_PREFIXES = ("HRV:", "resting HR:", "recent hard sessions:", "how you feel:")


def _signal_lines(output: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in output.splitlines():
        for prefix in _SIGNAL_PREFIXES:
            if line.strip().startswith(prefix):
                assert prefix not in found, f"two {prefix} lines: {output}"
                found[prefix] = line.strip()
    return found


def _prompt(item: str) -> str:
    return f"{item} (1-5, 1 = best, Enter skips): "


def _with_today(
    fake_garmin_workouts, entry: workouts_record.SentEntry, stored: dict[str, Any], **kwargs: Any
):
    """The account with ``entry`` recorded and its workout on today's calendar."""
    workouts_record.write_record({entry.workout_id: entry})
    return fake_garmin_workouts(
        workouts={entry.workout_id: stored},
        calendar=[_item(entry.workout_id, stored["workoutName"])],
        **kwargs,
    )


# ---------------------------------------------------------------------------
# AC-1: five questions, any skippable
# ---------------------------------------------------------------------------


def test_ac1_five_questions_enter_skips_and_rerun_replaces(ready, fake_garmin_workouts) -> None:
    # @AC-1: fatigue, sleep, soreness, stress and mood are asked in that order on a 1-5 scale; Enter
    # skips one; an answer outside 1-5 asks that item again; the answers are posted. A rerun asks
    # again and posts the new answers, which replace the day's.
    fake = fake_garmin_workouts(allow_writes=False)
    run = ready(fake=fake, input="2\n\n3\n9\nabc\n4\n1\n")
    out = run.result.output
    assert run.result.exit_code == 0, out
    positions = [out.index(_prompt(item)) for item in ITEMS]
    assert positions == sorted(positions), out
    assert out.count(_prompt("stress")) == 3, out
    assert [out.count(_prompt(item)) for item in ("fatigue", "sleep", "soreness", "mood")] == [1, 1, 1, 1], (
        out
    )
    [posted] = run.api.wellness
    assert {item: posted.get(item) for item in ITEMS} == {
        "fatigue": 2,
        "sleep": None,
        "soreness": 3,
        "stress": 4,
        "mood": 1,
    }, posted
    assert len(_verdict_lines(out)) == 1, out
    # @AC-2's line while fewer than 28 days are answered, from the served feel signal.
    assert _signal_lines(out)["how you feel:"].startswith(
        "how you feel: 3 of 28 days collected, not counted yet"
    ), out

    rerun = ready(fake=fake_garmin_workouts(allow_writes=False), input="\n5\n\n\n\n")
    assert rerun.result.exit_code == 0, rerun.result.output
    assert all(rerun.result.output.count(_prompt(item)) == 1 for item in ITEMS), rerun.result.output
    [posted] = rerun.api.wellness
    assert {item: posted.get(item) for item in ITEMS} == {
        "fatigue": None,
        "sleep": 5,
        "soreness": None,
        "stress": None,
        "mood": None,
    }, posted
    assert "kept this morning's answers" not in rerun.result.output
    assert len(_verdict_lines(rerun.result.output)) == 1, rerun.result.output


def test_ac1_rerun_with_all_skipped_keeps_the_mornings_answers(ready, fake_garmin_workouts) -> None:
    # @AC-1 (owner ruling R10): a rerun with all five skipped posts nothing, so the morning's answers
    # stay; it says so, and the verdict still prints.
    first = ready(fake=fake_garmin_workouts(allow_writes=False), input="2\n2\n2\n2\n2\n")
    assert first.result.exit_code == 0 and len(first.api.wellness) == 1, first.result.output

    rerun = ready(fake=fake_garmin_workouts(allow_writes=False), input=FIVE_SKIPS)
    out = rerun.result.output
    assert rerun.result.exit_code == 0, out
    assert all(out.count(_prompt(item)) == 1 for item in ITEMS), out
    assert rerun.api.wellness == [], rerun.api.wellness
    assert not any(line.startswith("api POST /wellness") for line in rerun.log), rerun.log
    assert "kept this morning's answers" in out, out
    assert rerun.api.readiness_requests, rerun.log
    assert len(_verdict_lines(out)) == 1 and "Go as planned" in out, out


def test_all_skipped_on_a_first_run_keeps_nothing(ready, fake_garmin_workouts) -> None:
    # @AC-1: the first run of the day with all five skipped has no earlier answers to keep: nothing is
    # posted, it says no answers are stored for today (never "kept this morning's answers"), and the
    # verdict still prints. The served feel signal holds no answer for today (its day is null).
    unanswered = _readiness(feel_day=None)
    run = ready(body=unanswered, fake=fake_garmin_workouts(allow_writes=False), input=FIVE_SKIPS)
    out = run.result.output
    assert run.result.exit_code == 0, out
    assert all(out.count(_prompt(item)) == 1 for item in ITEMS), out
    assert run.api.wellness == [], run.api.wellness
    assert "kept this morning's answers" not in out, out
    assert "no answers stored for today" in out, out
    assert run.api.readiness_requests, run.log
    assert len(_verdict_lines(out)) == 1 and "Go as planned" in out, out


# ---------------------------------------------------------------------------
# AC-6: which of today's workouts is hard
# ---------------------------------------------------------------------------


def test_ac6_coach_workout_hard_unless_easy_stride_or_recovery(ready, fake_garmin_workouts) -> None:
    # @AC-6 (owner rulings R5e, R8, R9): a calendar item of itemType "workout" on today is today's
    # workout; it is hard unless its title holds Easy, Recovery or Stride (any case). Any hard item
    # makes the day hard. Events, finished activities and other days' workouts are not today's
    # workout. A Garmin Coach workout gets no call beyond the calendar read.
    event = {
        "itemType": "event",
        "date": TODAY.isoformat(),
        "title": "Vancouver Historic Half",
        "workoutId": None,
        "atpPlanId": None,
        "id": None,
    }
    activity = {
        "itemType": "activity",
        "date": TODAY.isoformat(),
        "title": "West Vancouver - Tempo Intervals",
        "workoutId": None,
        "atpPlanId": None,
        "id": 25424047274,
    }
    cases = [
        ("Tempo Run", [_coach("Tempo Run", 1767908234)], "hard"),
        ("Half Marathon Race", [_coach("Half Marathon Race", 1772749180)], "hard"),
        ("Easy Run", [_coach("Easy Run", 1766128596)], "easy"),
        ("Stride Repeats", [_coach("Stride Repeats", 1767953007)], "easy"),
        ("RECOVERY run", [_coach("RECOVERY run", 1767953008)], "easy"),
        ("easy and tempo", [_coach("Easy Run", 1766128596), _coach("Tempo Run", 1767908234)], "hard"),
        (
            "event, activity, tomorrow's tempo",
            [event, activity, _coach("Tempo Run", 1767908234, TODAY + timedelta(days=1))],
            "none",
        ),
        ("empty calendar", [], "none"),
    ]
    for label, calendar, workout in cases:
        protected = {item["workoutId"] for item in calendar if item.get("workoutId") is not None}
        fake = fake_garmin_workouts(calendar=calendar, protected=protected, allow_writes=False)
        run = ready(fake=fake)
        assert run.result.exit_code == 0, (label, run.result.output)
        assert _workout_sent(run) == workout, (label, run.api.readiness_requests)
        assert fake.named("scheduled"), (label, fake.calls)
        assert {name for name, _args in fake.calls} <= {"scheduled", "list_activities"}, (label, fake.calls)


# ---------------------------------------------------------------------------
# AC-7: green changes nothing
# ---------------------------------------------------------------------------


def test_ac7_green_prints_go_as_planned_and_offers_nothing(ready, fake_garmin_workouts) -> None:
    # @AC-7: GREEN on a day holding runcoach's own workout: "Go as planned", no offer, no write, the
    # record untouched.
    entry = _tempo_entry()
    fake = _with_today(fake_garmin_workouts, entry, _stored_tempo(), allow_writes=False)
    before = _record()
    run = ready(body=GREEN, fake=fake, input=FIVE_ANSWERS + "y\n")
    out = run.result.output
    assert run.result.exit_code == 0, out
    assert _workout_sent(run) == "hard"
    [verdict] = _verdict_lines(out)
    assert verdict.strip().startswith("GREEN") and "Go as planned" in verdict, out
    assert "[y/N]" not in out, out
    assert fake.writes == [] and fake.named("get_workout") == [], fake.calls
    assert _record() == before


# ---------------------------------------------------------------------------
# AC-9: amber on a runcoach workout offers the softened copy
# ---------------------------------------------------------------------------


def test_ac9_amber_offers_softened_and_writes_only_on_y(ready, fake_garmin_workouts) -> None:
    # @AC-9 (REG-43): AMBER with today's runcoach tempo 20:00 offers "runcoach Tempo 12:00"
    # (work x0.6 rounded down to the minute); anything but y writes nothing. On y one update of the
    # same workout in place, paces unchanged, then one read-back, and the record marks it softened
    # while keeping the knobs it was sent with.
    for answer in ("n\n", "\n", "yes please\n"):
        fake = _with_today(fake_garmin_workouts, _tempo_entry(), _stored_tempo(), allow_writes=False)
        run = ready(body=AMBER, fake=fake, input=FIVE_ANSWERS + answer)
        out = run.result.output
        assert run.result.exit_code == 0, (answer, out)
        assert "runcoach Tempo 12:00" in out and SOFTEN_PROMPT in out, (answer, out)
        assert "nothing sent" in out, (answer, out)
        assert fake.writes == [], (answer, fake.calls)
        assert _record()[TEMPO_ID] == _tempo_entry(), answer

    fake = _with_today(fake_garmin_workouts, _tempo_entry(), _stored_tempo())
    run = ready(body=AMBER, fake=fake, input=FIVE_ANSWERS + "y\n")
    assert run.result.exit_code == 0, run.result.output
    assert [name for name, _args in fake.writes] == ["update_workout"], fake.calls
    [(workout_id, update)] = fake.updates
    assert workout_id == TEMPO_ID
    assert update["workoutName"] == "runcoach Tempo 12:00", update["workoutName"]
    [work] = oracle.work_steps(update)
    assert work["endConditionValue"] == 720, work
    assert (work["targetValueOne"], work["targetValueTwo"]) == _mps(TEMPO_TARGET), work
    assert update["estimatedDurationInSecs"] == 900 + 720 + 900, update["estimatedDurationInSecs"]
    names = [name for name, _args in fake.calls]
    after = fake.calls[names.index("update_workout") + 1 :]
    assert [args for name, args in after if name == "get_workout"] == [(TEMPO_ID,)], fake.calls
    entry = _record()[TEMPO_ID]
    assert workouts_record.is_softened(entry), entry
    assert entry.extra.get("softened_knobs") == {"work_s": 720}, entry.extra
    assert entry.extra.get("softened_name") == "runcoach Tempo 12:00", entry.extra
    assert (entry.knobs, entry.name, entry.state) == ({"work_s": 1200}, "runcoach Tempo 20:00", "sent"), entry

    # VO2max 5 x 3:00: reps x0.6 rounded down, 3 x 3:00; Garmin's repeat group holds the new count in
    # both of the fields that carry it.
    fake = _with_today(fake_garmin_workouts, _vo2_entry(5), _stored_vo2(5))
    run = ready(body=AMBER, fake=fake, input=FIVE_ANSWERS + "y\n")
    assert run.result.exit_code == 0, run.result.output
    assert "runcoach VO2max 3x3:00" in run.result.output, run.result.output
    [(workout_id, update)] = fake.updates
    assert workout_id == VO2_ID and update["workoutName"] == "runcoach VO2max 3x3:00", update["workoutName"]
    group = _repeat_group(update)
    assert (group["numberOfIterations"], group["endConditionValue"]) == (3, 3), group
    [work] = oracle.work_steps(update)
    assert work["endConditionValue"] == 180 and (work["targetValueOne"], work["targetValueTwo"]) == _mps(
        VO2_TARGET
    )
    assert update["estimatedDurationInSecs"] == 600 + 3 * (180 + 120) + 600, update["estimatedDurationInSecs"]
    names = [name for name, _args in fake.calls]
    after = fake.calls[names.index("update_workout") + 1 :]
    assert [args for name, args in after if name == "get_workout"] == [(VO2_ID,)], fake.calls
    assert workouts_record.is_softened(_record()[VO2_ID])

    # 3 reps: x0.6 is 1.8, held at the floor of 2 (offered only; N writes nothing).
    fake = _with_today(fake_garmin_workouts, _vo2_entry(3), _stored_vo2(3), allow_writes=False)
    run = ready(body=AMBER, fake=fake, input=FIVE_ANSWERS + "n\n")
    assert run.result.exit_code == 0, run.result.output
    assert "runcoach VO2max 2x3:00" in run.result.output and SOFTEN_PROMPT in run.result.output, (
        run.result.output
    )
    assert fake.writes == []


def test_ac9_already_softened_offers_nothing_on_amber(ready, fake_garmin_workouts) -> None:
    # @AC-9: a workout already softened today is not offered again on AMBER: the line names when (in
    # the served zone, 14:05Z in Vancouver's local time), with no prompt and no write. On RED its removal
    # is still offered.
    softened = _tempo_entry(
        softened_at="2026-12-17T14:05:00+00:00",
        softened_knobs={"work_s": 720},
        softened_name="runcoach Tempo 12:00",
    )
    fake = _with_today(fake_garmin_workouts, softened, _stored_tempo(720), allow_writes=False)
    run = ready(body=AMBER, fake=fake, input=FIVE_ANSWERS + "y\n")
    out = run.result.output
    assert run.result.exit_code == 0, out
    [line] = [line for line in out.splitlines() if "already softened at" in line]
    local = (
        datetime.fromisoformat("2026-12-17T14:05:00+00:00").astimezone(ZoneInfo(ZONE_NAME)).strftime("%H:%M")
    )
    assert local != "14:05", local  # the zone conversion is still proven
    assert local in line, (local, line)
    assert "[y/N]" not in out and SOFTEN_PROMPT not in out, out
    assert fake.writes == [], fake.calls

    fake = _with_today(fake_garmin_workouts, softened, _stored_tempo(720), allow_writes=False)
    run = ready(body=RED, fake=fake, input=FIVE_ANSWERS + "n\n")
    assert run.result.exit_code == 0, run.result.output
    assert REMOVE_PROMPT in run.result.output, run.result.output
    assert fake.writes == [], fake.calls
    assert TEMPO_ID in _record()


def test_ac9_list_shows_a_softened_entry_without_a_422_line(ready, fake_garmin_workouts) -> None:
    # @AC-9: after a soften on y, `runcoach workout list` reads today's range for the entry with the
    # knobs it was sent with: a range, not "the API answered 422" for a cut below send's range.
    fake = _with_today(fake_garmin_workouts, _tempo_entry(), _stored_tempo())
    run = ready(body=AMBER, fake=fake, input=FIVE_ANSWERS + "y\n")
    assert run.result.exit_code == 0 and len(fake.updates) == 1, run.result.output
    assert workouts_record.is_softened(_record()[TEMPO_ID])

    listed = ready(["workout", "list"], fake=None, input="")
    out = listed.result.output
    assert listed.result.exit_code == 0, out
    assert "the API answered 422" not in out, out
    today_range = (
        f"today {_tenths(TEMPO_TARGET['fast_s_per_km'])}-{_tenths(TEMPO_TARGET['slow_s_per_km'])} /km"
    )
    assert today_range in out, out
    assert listed.opened == [], "workout list opened Garmin"


# ---------------------------------------------------------------------------
# AC-10: red on a runcoach workout offers removal
# ---------------------------------------------------------------------------


def test_ac10_red_offers_removal_on_y(ready, fake_garmin_workouts) -> None:
    # @AC-10: RED with today's runcoach workout: "Run easy or rest today" and the removal prompt; N
    # writes nothing; y unschedules and deletes it and drops it from the record, as `runcoach
    # workout remove` does.
    fake = _with_today(fake_garmin_workouts, _tempo_entry(), _stored_tempo(), allow_writes=False)
    run = ready(body=RED, fake=fake, input=FIVE_ANSWERS + "n\n")
    assert run.result.exit_code == 0, run.result.output
    assert "Run easy or rest today" in run.result.output and REMOVE_PROMPT in run.result.output, (
        run.result.output
    )
    assert fake.writes == [] and TEMPO_ID in _record(), fake.calls

    fake = _with_today(fake_garmin_workouts, _tempo_entry(), _stored_tempo())
    run = ready(body=RED, fake=fake, input=FIVE_ANSWERS + "y\n")
    assert run.result.exit_code == 0, run.result.output
    assert [name for name, _args in fake.writes] == ["unschedule", "delete_workout"], fake.calls
    assert fake.named("unschedule") == [(SCHEDULE_ID,)] and fake.named("delete_workout") == [(TEMPO_ID,)], (
        fake.calls
    )
    assert _record() == {}
    assert fake.updates == []


# ---------------------------------------------------------------------------
# AC-11: other workouts get advice only
# ---------------------------------------------------------------------------


def test_ac11_coach_workout_gets_advice_only(ready, fake_garmin_workouts) -> None:
    # @AC-11: AMBER or RED with a Garmin Coach workout today, or nothing scheduled: the verdict and
    # plain advice, no prompt, no Garmin write of any kind.
    for body, advice in ((AMBER, AMBER_ADVICE), (RED, RED_ADVICE)):
        for calendar in ([_coach("Tempo Run", 1767908234)], []):
            protected = {item["workoutId"] for item in calendar}
            fake = fake_garmin_workouts(calendar=calendar, protected=protected, allow_writes=False)
            run = ready(body=body, fake=fake, input=FIVE_ANSWERS + "y\n")
            out = run.result.output
            assert run.result.exit_code == 0, out
            assert advice in out, (body["verdict"], calendar, out)
            assert len(_verdict_lines(out)) == 1, out
            assert "[y/N]" not in out, out
            assert fake.writes == [], fake.calls
            assert {name for name, _args in fake.calls} <= {"scheduled", "list_activities"}, fake.calls


def test_recorded_workout_not_on_todays_calendar_gets_advice_only(ready, fake_garmin_workouts) -> None:
    # @AC-11 (Negative Class; project-garmin-writes rule 1): an entry the send record holds for today
    # is runcoach's to change only while its workout id is on today's calendar. Recorded for today
    # but (a) absent from today's calendar, or (b) on tomorrow's date with a Garmin Coach workout
    # today: on AMBER and RED the plain advice, no prompt, no write and no read of that workout.
    coach = _coach("Tempo Run", 1767908234)
    calendars = {
        "absent": [],
        "tomorrow": [_item(TEMPO_ID, "runcoach Tempo 20:00", TODAY + timedelta(days=1)), coach],
    }
    for body, advice in ((AMBER, AMBER_ADVICE), (RED, RED_ADVICE)):
        for label, calendar in calendars.items():
            workouts_record.write_record({TEMPO_ID: _tempo_entry()})
            fake = fake_garmin_workouts(
                workouts={TEMPO_ID: _stored_tempo()},
                calendar=calendar,
                protected={coach["workoutId"]},
                allow_writes=False,
            )
            run = ready(body=body, fake=fake, input=FIVE_ANSWERS + "y\n")
            out = run.result.output
            case = (body["verdict"], label)
            assert run.result.exit_code == 0, (case, out)
            assert advice in out, (case, out)
            assert "[y/N]" not in out, (case, out)
            assert fake.writes == [], (case, fake.calls)
            assert fake.named("get_workout") == [], (case, fake.calls)
            assert _record() == {TEMPO_ID: _tempo_entry()}, case


# ---------------------------------------------------------------------------
# AC-12: Garmin unreachable
# ---------------------------------------------------------------------------


def test_ac12_garmin_unreachable_exits_0(ready, fake_garmin_workouts) -> None:
    # @AC-12: the calendar cannot be read: the workout line says so with Garmin's reason, the day is
    # judged with workout "unknown" (so recovery cannot fire), the verdict and reasons still print,
    # nothing is offered even with runcoach's workout recorded for today, exit 0.
    class Unreachable(fake_garmin_workouts):
        def scheduled(self, year: int, month: int) -> list[dict[str, Any]]:
            self._enter("scheduled", year, month)
            raise garmin.GarminUnreachable("connection refused")

    workouts_record.write_record({TEMPO_ID: _tempo_entry()})
    fake = Unreachable(workouts={TEMPO_ID: _stored_tempo()}, allow_writes=False)
    run = ready(body=AMBER, fake=fake, input=FIVE_ANSWERS + "y\n")
    out = run.result.output
    assert run.result.exit_code == 0, out
    [line] = [line for line in out.splitlines() if "today's workout unknown" in line]
    assert line.strip().startswith("today's workout unknown (Garmin: ") and "connection refused" in line, line
    assert _workout_sent(run) == "unknown"
    assert len(_signal_lines(out)) == 4, out
    assert len(_verdict_lines(out)) == 1, out
    assert "[y/N]" not in out, out
    assert fake.writes == [] and fake.named("get_workout") == [], fake.calls


# ---------------------------------------------------------------------------
# AC-13: the morning fetch runs first; a failed fetch still judges
# ---------------------------------------------------------------------------


def test_ac13_fetch_runs_first(ready, fake_garmin_workouts) -> None:
    # @AC-13: before the first question and before any judging, `ready` fetches from Garmin as
    # `runcoach sync` does (the sync range over an empty store, ending today), with one client, the
    # same client the calendar is then read with.
    fake = fake_garmin_workouts(
        calendar=[_coach("Easy Run", 1766128596)], protected={1766128596}, allow_writes=False
    )
    run = ready(fake=fake)
    out = run.result.output
    assert run.result.exit_code == 0, out
    [(client, _api_url, start, end)] = run.fetch.calls
    assert client is fake and run.opened == [1], run.opened
    assert (start, end) == (TODAY - timedelta(days=29), TODAY), (start, end)
    assert out.index(FETCH_MARK) < out.index(_prompt("fatigue")), out
    first_judge = min(i for i, e in enumerate(run.log) if e in ("api POST /wellness", "api GET /readiness"))
    assert run.log.index("fetch") < first_judge, run.log
    assert fake.named("scheduled"), fake.calls
    assert _workout_sent(run) == "easy"
    assert "Could not fetch from Garmin" not in out


_STALE = _readiness(
    "AMBER",
    ("hrv_suppressed",),
    hrv_day=YESTERDAY,
    rhr_day=YESTERDAY,
    feel_day=TODAY,
    session_end="2026-12-15T07:30:00-08:00",
)


def test_ac13_failed_fetch_judges_stored_data_dated(ready, fake_garmin_workouts) -> None:
    # @AC-13: the fetch fails (Garmin could not be opened, or the fetch itself stopped): `ready` says
    # why, still asks and judges on the stored data, and every signal line carries the date of its
    # reading; exit 0.
    cases = [
        ("open fails", {"open_error": garmin.GarminUnreachable("connection refused")}),
        (
            "fetch stops",
            {
                "fake": fake_garmin_workouts(allow_writes=False),
                "fetch_error": sync.SyncStop(
                    "could not reach Garmin Connect (timed out): run `runcoach sync`"
                ),
            },
        ),
    ]
    for label, kwargs in cases:
        run = ready(body=_STALE, **kwargs)
        out = run.result.output
        assert run.result.exit_code == 0, (label, out)
        assert "Could not fetch from Garmin" in out, (label, out)
        # AC-13: "if the fetch fails, it says why": the injected reason is printed.
        reason = (
            "connection refused" if label == "open fails" else "could not reach Garmin Connect (timed out)"
        )
        assert reason in out, (label, out)
        assert all(out.count(_prompt(item)) == 1 for item in ITEMS), (label, out)
        assert len(run.api.wellness) == 1, (label, run.api.wellness)
        lines = _signal_lines(out)
        assert set(lines) == set(_SIGNAL_PREFIXES), (label, out)
        assert lines["HRV:"].endswith("(as of Wed 16 Dec)"), (label, lines)
        assert lines["resting HR:"].endswith("(as of Wed 16 Dec)"), (label, lines)
        assert lines["how you feel:"].endswith("(as of Thu 17 Dec)"), (label, lines)
        assert "(as of " in lines["recent hard sessions:"], (label, lines)
        assert len(_verdict_lines(out)) == 1, (label, out)
        if label == "open fails":
            assert run.fetch.calls == [] and _workout_sent(run) == "unknown", (label, run.fetch.calls)


def test_ac13_other_day_judges_only(ready, fake_garmin_workouts) -> None:
    # @AC-13: `--day` other than today judges that day only: no fetch, no Garmin, no questions, no
    # answers posted, no offer (even on AMBER with runcoach's workout recorded on that day); the lines
    # and the verdict print, exit 0.
    other = date(2026, 12, 10)
    workouts_record.write_record({TEMPO_ID: _tempo_entry(day=other)})
    run = ready(["ready", "--day", other.isoformat()], body=AMBER, fake=None, input=FIVE_ANSWERS + "y\n")
    out = run.result.output
    assert run.result.exit_code == 0, out
    assert run.fetch.calls == [] and run.opened == [], run.log
    assert "(1-5" not in out, out
    assert run.api.wellness == []
    assert [(r.get("day"), r.get("workout")) for r in run.api.readiness_requests] == [
        (other.isoformat(), "unknown")
    ], run.api.readiness_requests
    assert len(_signal_lines(out)) == 4, out
    assert len(_verdict_lines(out)) == 1, out
    assert "[y/N]" not in out, out


def test_day_option_takes_only_yyyy_mm_dd(ready) -> None:
    # @AC-13: `--day` takes a day only as YYYY-MM-DD. The other forms `date.fromisoformat` reads
    # (basic 20261210, ISO week 2026-W50-4) and a day the calendar lacks are the CLI's usage error
    # naming --day (exit 2), with nothing sent to the API; a YYYY-MM-DD day is sent as that ISO date.
    for value in ("20261210", "2026-W50-4", "2026-02-30", "2026-12-1"):
        run = ready(["ready", "--day", value], body=AMBER, fake=None, input="")
        out = run.result.output
        assert run.result.exit_code == 2, (value, out)
        assert "--day" in out and value in out, (value, out)
        assert run.log == [] and run.fetch.calls == [] and run.opened == [], (value, run.log)

    run = ready(["ready", "--day", "2026-12-10"], body=AMBER, fake=None, input="")
    assert run.result.exit_code == 0, run.result.output
    assert [r.get("day") for r in run.api.readiness_requests] == ["2026-12-10"], run.api.readiness_requests


# ---------------------------------------------------------------------------
# The API not running (the story's Paths: the CLI's usual "could not reach API", exit 1)
# ---------------------------------------------------------------------------


def test_api_down_stops_before_the_first_question(ready, fake_garmin_workouts) -> None:
    # The API cannot be reached, from the fetch's first request or partway through the fetch: `ready`
    # stops with the CLI's usual "could not reach API ... Is it running?" error, exit 1, before any
    # question is asked, so no answer is typed and lost; it is not reported as a Garmin failure and
    # nothing is judged.
    down = ready(api_down=True, input=FIVE_ANSWERS)
    out = down.result.output
    assert down.result.exit_code == 1, out
    assert "could not reach API at http://example.test" in out and "Is it running?" in out, out
    assert "(1-5" not in out, out
    assert "Could not fetch from Garmin" not in out, out
    assert down.opened == [] and down.fetch.calls == [], down.log
    assert down.log and all(e.startswith("api GET ") for e in down.log), down.log

    stop = sync.SyncStop(sync._api_unreachable("http://example.test", TODAY))
    midway = ready(fake=fake_garmin_workouts(allow_writes=False), fetch_error=stop, input=FIVE_ANSWERS)
    out = midway.result.output
    assert midway.result.exit_code == 1, out
    assert "could not reach API at http://example.test" in out and "Is it running?" in out, out
    assert "(1-5" not in out, out
    assert "Could not fetch from Garmin" not in out, out
    assert len(midway.fetch.calls) == 1, midway.log
    assert midway.api.wellness == [] and midway.api.readiness_requests == [], midway.log


# ---------------------------------------------------------------------------
# AC-14: a softened workout is left alone by the next sync
# ---------------------------------------------------------------------------


def test_ac14_sync_leaves_a_softened_workout_alone(ready, fake_garmin_workouts) -> None:
    # @AC-14: after a y softens today's workout, `runcoach sync` that day makes no Garmin call on it
    # (no read, no update) and prints no "changed in Connect" line; the record still holds it as a
    # sent, softened workout.
    fake = _with_today(fake_garmin_workouts, _tempo_entry(), _stored_tempo())
    run = ready(body=AMBER, fake=fake, input=FIVE_ANSWERS + "y\n")
    assert run.result.exit_code == 0 and len(fake.updates) == 1, run.result.output
    seen = len(fake.calls)

    synced = ready(["sync"], fake=fake, input="")
    out = synced.result.output
    assert synced.result.exit_code == 0, out
    later = fake.calls[seen:]
    assert [args for name, args in later if name in ("get_workout", "update_workout")] == [], later
    assert len(fake.updates) == 1
    assert "changed in Connect" not in out, out
    entry = _record()[TEMPO_ID]
    assert entry.state == "sent" and workouts_record.is_softened(entry), entry
