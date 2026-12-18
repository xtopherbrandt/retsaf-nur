"""The re-send walk's stop branches: where ``runcoach sync``'s re-send stops, what it prints, and what
the send record and Garmin hold after (F046 AC-8, project rule ``project-garmin-writes`` rule 4).

Each test runs the real CLI (``CliRunner`` over ``main.app``) with ``sync.today`` pinned to
2026-12-17, against the sync's own ``FakeApi`` plus the shape route, and ``FakeGarminWorkouts`` from
the conftest, under the conftest's ``requests`` + ``curl_cffi`` block (each test ends by asserting
the block saw nothing).

The send record holds two ``sent`` entries: 501 (``runcoach Tempo 20:00``, Sat 19 Dec) and 502
(``runcoach Tempo 25:00``, Sun 20 Dec), both sent at 3.7572-3.9888 m/s. Today's tempo row has moved
(each end about 8 mm/s faster), so the walk reaches 501's update. 502 and its schedule id are
``protected`` in the fake, so any call naming them fails the test from inside the fake: a stop on
501 must end the walk before 502.

Families, named so the probe finds each one:

- ``test_calendar_stop_*``: ``scheduled`` raises a login needed, a rate limit or an unreachable
  Garmin. No update, no per-id call, the record unchanged.
- ``test_update_stop_*``: 501's ``update_workout`` raises one of the three. The recorded version is
  put back once (two updates), pending kept.
- ``test_readback_stop_*``: the read-back ``get_workout`` raises one of the three. The same.
- ``test_record_save_stop_*``: the record save fails (``os.replace`` onto the record path raises)
  before the update, or after the confirmed update.

The stop line is the output's last line: sync's own words (``sync.LOGIN_NEEDED`` for a login, else
``sync._garmin_reason(exc)``), or a line starting ``Re-send stopped: `` for a failed save. Every stop
exits 1.
"""

from __future__ import annotations

import importlib.util
import json
import os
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
ANCHORS = "rests on: Half 2026-11-29, 1:31:36"
NEW_ANCHORS = "rests on: 10K 2026-12-12, 38:40"
# What was sent, in m/s (targetValueOne slower, targetValueTwo faster), and today's moved row.
SENT = (3.7572, 3.9888)
MOVED = (3.7650, 3.9970)

FIRST, FIRST_SCHEDULE, FIRST_DAY, FIRST_WORK_S = 501, 7101, date(2026, 12, 19), 1200
SECOND, SECOND_SCHEDULE, SECOND_DAY, SECOND_WORK_S = 502, 7102, date(2026, 12, 20), 1500

LOGIN = garmin.LoginNeeded("Garmin refused the saved token", status=401)
RATE = garmin.RateLimited("Garmin answered 429", status=429)
DOWN = garmin.GarminUnreachable("connection refused")


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


oracle = _load_by_path("garmin_workout_oracle", HERE / "support" / "garmin_workout_oracle.py")


# ---------------------------------------------------------------------------
# The record, Garmin's copies and the API
# ---------------------------------------------------------------------------


def _entry(workout_id: int, schedule_id: int, day: date, work_s: int) -> workouts_record.SentEntry:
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


def _stored(workout_id: int, work_s: int) -> dict[str, Any]:
    """The workout as Garmin holds it after the send, its work target set to ``SENT`` in m/s."""
    body = oracle.tempo(1000 / SENT[1], 1000 / SENT[0], ANCHORS, work_s)
    (work,) = oracle.work_steps(body)
    work["targetValueOne"], work["targetValueTwo"] = SENT
    body.update(workoutId=workout_id, createdDate="2026-12-10T08:00:00.0")
    return body


def _item(workout_id: int, schedule_id: int, day: date, work_s: int) -> dict[str, Any]:
    minutes, seconds = divmod(work_s, 60)
    return {
        "id": schedule_id,
        "itemType": "workout",
        "workoutId": workout_id,
        "title": f"runcoach Tempo {minutes}:{seconds:02d}",
        "date": day.isoformat(),
    }


def _targets(body: dict[str, Any]) -> list[tuple[float, float]]:
    return [(step["targetValueOne"], step["targetValueTwo"]) for step in oracle.work_steps(body)]


def _same(got: Any, want: list[tuple[float, float]]) -> bool:
    got = [tuple(pair) for pair in got]
    return len(got) == len(want) and all(
        abs(g1 - w1) < 1e-9 and abs(g2 - w2) < 1e-9 for (g1, g2), (w1, w2) in zip(got, want)
    )


class ShapeApi:
    """``fake_api`` plus ``GET /workouts/shapes/tempo``, serving today's row at ``MOVED``."""

    def __init__(self, base: Any) -> None:
        self.base = base
        self.shape_requests = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/workouts/shapes/tempo":
            self.shape_requests += 1
            params = dict(request.url.params)
            body = json.loads((SHAPES / "tempo.json").read_text(encoding="utf-8"))
            work_s = int(params.get("work_s", 1200))
            body["knobs"]["work_s"] = work_s
            body["steps"][1]["quantity"]["value"] = float(work_s)
            body.update(today=TODAY.isoformat(), date=params.get("date"), anchors_line=NEW_ANCHORS)
            body["steps"][1]["intensity"]["resolved_target"] = {
                "fast_s_per_km": 1000 / MOVED[1],
                "slow_s_per_km": 1000 / MOVED[0],
            }
            return httpx.Response(200, json=body)
        if request.method == "GET" and path == "/sessions" and "on" in dict(request.url.params):
            return httpx.Response(200, json={"items": [], "next_cursor": None})
        return self.base(request)


@pytest.fixture(autouse=True)
def offline(garmin_block: list[str]):
    """Every test here runs under the block and ends with nothing having reached the network."""
    yield garmin_block
    assert garmin_block == [], f"a request left the test: {garmin_block}"


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, install_mock_client, fake_api, fake_garmin_workouts):
    """``run(calendar_error=, update_error=, readback_error=, fail_record_write=)`` writes the
    two-entry record, runs ``runcoach sync`` once and returns ``(result, fake, record_before)``.

    ``calendar_error`` is raised by every ``scheduled``; ``update_error`` by 501's first
    ``update_workout`` (the restore after it succeeds); ``readback_error`` by 501's second
    ``get_workout`` (the read-back after the update); ``fail_record_write=n`` makes the n-th
    ``os.replace`` onto the send record's path (counted from the start of the sync) raise
    ``OSError``, so the save fails however the walk calls it."""
    monkeypatch.setattr(sync, "_library_missing", lambda: False)
    monkeypatch.setattr(sync, "today", lambda: TODAY)
    monkeypatch.setattr(sessions, "LOCAL_ZONE", timezone(timedelta(hours=-8)))

    class StopGarmin(fake_garmin_workouts):
        def __init__(self, *, calendar_error=None, update_error=None, readback_error=None, **kwargs):
            super().__init__(**kwargs)
            self.calendar_error = calendar_error
            self.update_error = update_error
            self.readback_error = readback_error
            self.reads = 0

        def scheduled(self, year: int, month: int) -> list[dict[str, Any]]:
            if self.calendar_error is not None:
                self._enter("scheduled", year, month)
                raise self.calendar_error
            return super().scheduled(year, month)

        def update_workout(self, workout_id: int, body: dict[str, Any]) -> None:
            if self.update_error is not None and workout_id == FIRST and not self.updates:
                self._enter("update_workout", workout_id, body, ids=(workout_id,))
                self.updates.append((workout_id, body))
                raise self.update_error
            super().update_workout(workout_id, body)

        def get_workout(self, workout_id: int) -> dict[str, Any]:
            if workout_id == FIRST:
                self.reads += 1
                if self.readback_error is not None and self.reads == 2:
                    self._enter("get_workout", workout_id, ids=(workout_id,))
                    raise self.readback_error
            return super().get_workout(workout_id)

    def setup(
        *,
        calendar_error: Exception | None = None,
        update_error: Exception | None = None,
        readback_error: Exception | None = None,
        fail_record_write: int | None = None,
    ):
        workouts_record.write_record(
            {
                FIRST: _entry(FIRST, FIRST_SCHEDULE, FIRST_DAY, FIRST_WORK_S),
                SECOND: _entry(SECOND, SECOND_SCHEDULE, SECOND_DAY, SECOND_WORK_S),
            }
        )
        before = workouts_record.record_path().read_bytes()
        install_mock_client(ShapeApi(fake_api()))
        fake = StopGarmin(
            workouts={FIRST: _stored(FIRST, FIRST_WORK_S), SECOND: _stored(SECOND, SECOND_WORK_S)},
            calendar=[
                _item(FIRST, FIRST_SCHEDULE, FIRST_DAY, FIRST_WORK_S),
                _item(SECOND, SECOND_SCHEDULE, SECOND_DAY, SECOND_WORK_S),
            ],
            protected={SECOND},
            calendar_error=calendar_error,
            update_error=update_error,
            readback_error=readback_error,
        )
        monkeypatch.setattr(sync, "_adapter", lambda: SimpleNamespace(open_client=lambda: fake))
        if fail_record_write is not None:
            real_replace = os.replace
            record = workouts_record.record_path()
            writes = {"n": 0}

            def replace(src, dst, *args, **kwargs):
                if Path(dst) == record:
                    writes["n"] += 1
                    if writes["n"] == fail_record_write:
                        raise OSError(f"disk refused write {writes['n']}")
                return real_replace(src, dst, *args, **kwargs)

            monkeypatch.setattr(workouts_record.os, "replace", replace)
        result = runner.invoke(app, ["sync"])
        print(f"$ runcoach sync -> exit {result.exit_code}\n{result.output}")
        return result, fake, before

    return setup


def _last_line(output: str) -> str:
    return output.rstrip("\n").splitlines()[-1]


def _second_untouched(fake: Any) -> None:
    """502 got no per-id call: the fake refused none, and no call named its workout or schedule id."""
    assert fake.violations == [], fake.violations
    named = [(name, args) for name, args in fake.calls if SECOND in args or SECOND_SCHEDULE in args]
    assert named == [], named


def _record() -> dict[int, workouts_record.SentEntry]:
    return workouts_record.read_record()


def _expected(exc: garmin.GarminError) -> str:
    return sync.LOGIN_NEEDED if isinstance(exc, garmin.LoginNeeded) else sync._garmin_reason(exc)


# ---------------------------------------------------------------------------
# The calendar read stops the walk
# ---------------------------------------------------------------------------


def _calendar_stop(run, exc: garmin.GarminError) -> None:
    # AC-8: a login needed, rate limit or unreachable Garmin while reading the calendar ends the
    # walk with sync's own line, exit 1; nothing is updated and the record is as it was.
    result, fake, before = run(calendar_error=exc)

    assert result.exit_code == 1, result.output
    assert _last_line(result.output) == _expected(exc)
    assert "calendar could not be read" not in result.output
    assert fake.named("scheduled"), "the walk never read the calendar"
    assert fake.named("update_workout") == []
    assert fake.named("get_workout") == []
    _second_untouched(fake)
    assert workouts_record.record_path().read_bytes() == before


def test_calendar_stop_login(run) -> None:
    _calendar_stop(run, LOGIN)


def test_calendar_stop_rate_limited(run) -> None:
    _calendar_stop(run, RATE)


def test_calendar_stop_unreachable(run) -> None:
    _calendar_stop(run, DOWN)


# ---------------------------------------------------------------------------
# The update, or its read-back, stops the walk
# ---------------------------------------------------------------------------


def _after_failed_write(result: Any, fake: Any, exc: garmin.GarminError) -> None:
    # AC-8: the recorded version is put back once (two updates: the update and the restore), the
    # re-send failed line is printed, then sync's stop line last; pending stays for the next sync.
    assert result.exit_code == 1, result.output
    assert _last_line(result.output) == _expected(exc)
    lines = result.output.splitlines()
    assert any(line.startswith("runcoach Tempo 20:00 (Sat 19 Dec) re-send failed: ") for line in lines), lines
    assert [workout_id for workout_id, _body in fake.updates] == [FIRST, FIRST]
    assert len(fake.named("update_workout")) == 2
    assert _same(_targets(fake.updates[0][1]), [MOVED])
    assert _same(_targets(fake.updates[1][1]), [SENT])
    assert _same(_targets(fake.workouts[FIRST]), [SENT])
    _second_untouched(fake)
    record = _record()
    first = record[FIRST]
    assert first.state == "sent"
    assert _same(first.targets_mps, [SENT])
    assert _same(workouts_record.pending_targets(first) or [], [MOVED])
    second = record[SECOND]
    assert second.state == "sent" and second.day == SECOND_DAY
    assert _same(second.targets_mps, [SENT]) and workouts_record.pending_targets(second) is None
    assert "Re-sent" not in result.output


def test_update_stop_login(run) -> None:
    result, fake, _before = run(update_error=LOGIN)
    _after_failed_write(result, fake, LOGIN)


def test_update_stop_rate_limited(run) -> None:
    result, fake, _before = run(update_error=RATE)
    _after_failed_write(result, fake, RATE)


def test_update_stop_unreachable(run) -> None:
    result, fake, _before = run(update_error=DOWN)
    _after_failed_write(result, fake, DOWN)


def test_readback_stop_login(run) -> None:
    result, fake, _before = run(readback_error=LOGIN)
    assert fake.named("get_workout") == [(FIRST,), (FIRST,)]
    _after_failed_write(result, fake, LOGIN)


def test_readback_stop_rate_limited(run) -> None:
    result, fake, _before = run(readback_error=RATE)
    assert fake.named("get_workout") == [(FIRST,), (FIRST,)]
    _after_failed_write(result, fake, RATE)


def test_readback_stop_unreachable(run) -> None:
    result, fake, _before = run(readback_error=DOWN)
    assert fake.named("get_workout") == [(FIRST,), (FIRST,)]
    _after_failed_write(result, fake, DOWN)


# ---------------------------------------------------------------------------
# A failed record save stops the walk
# ---------------------------------------------------------------------------


def test_record_save_stop_before_update(run) -> None:
    # AC-8: the pending save before the update fails: no Garmin write at all, the stop line last,
    # exit 1, and the record on disk as it was.
    result, fake, before = run(fail_record_write=1)

    assert result.exit_code == 1, result.output
    last = _last_line(result.output)
    assert last.startswith("Re-send stopped: ") and "disk refused write 1" in last, last
    assert fake.named("update_workout") == []
    _second_untouched(fake)
    assert workouts_record.record_path().read_bytes() == before


def test_record_save_stop_after_confirmed_update(run) -> None:
    # AC-8: the update is confirmed by its read-back, then the save of the confirmed entry fails:
    # one update (no restore), Garmin holds today's targets, the record still holds the pending
    # targets beside the sent ones, the stop line last, exit 1.
    result, fake, _before = run(fail_record_write=2)

    assert result.exit_code == 1, result.output
    last = _last_line(result.output)
    assert last.startswith("Re-send stopped: ") and "disk refused write 2" in last, last
    assert len(fake.named("update_workout")) == 1
    assert _same(_targets(fake.workouts[FIRST]), [MOVED])
    _second_untouched(fake)
    first = _record()[FIRST]
    assert first.state == "sent"
    assert _same(first.targets_mps, [SENT])
    assert _same(workouts_record.pending_targets(first) or [], [MOVED])
    assert _same(_record()[SECOND].targets_mps, [SENT])
