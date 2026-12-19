"""Remove, sync's re-send and send each save only their own send-record entry.

Each of the three Garmin-write paths used to hold the whole record across its Garmin calls (and
remove across its y/N prompt), then write all of it back, so an entry another runcoach command
changed meanwhile was reverted. Each test here injects that other command's write at an exact point,
inside ``_ask``, inside a fake ``get_workout`` or inside a fake ``upload_workout``, through
``change_entry`` as a real command makes it, and checks what is on disk afterwards and which Garmin
calls were made.

The remove and send tests run ``runcoach workout`` as the F045 command tests do
(``test_workout_command.py``); the walk tests run ``runcoach sync`` against the re-send stop tests'
record, Garmin copies and shape API (``test_resend_stops.py``: 501 on Sat 19 Dec and 502 on Sun 20
Dec, both sent at ``SENT``, today's row moved to ``MOVED``). Both modules' helpers are reused
unchanged. Every test runs under the conftest's ``requests`` + ``curl_cffi`` block and ends by
asserting the block saw nothing.

Sync's re-send and ``runcoach ready``'s soften (``ready_write.soften_today``, with the soften tests'
shape API and Garmin copy from ``test_ready_write.py``) also read their entry again under the record
lock before writing to Garmin: the last two tests change the entry just before that point and check
that no ``update_workout`` is made for it.
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import replace
from datetime import date, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from runcoach_cli import workouts_record
from runcoach_cli.commands import sessions, sync
from runcoach_cli.main import app
from runcoach_cli.workouts_record import change_entry, read_record
from typer.testing import CliRunner

HERE = Path(__file__).parent
runner = CliRunner()


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


commands = _load_by_path("workout_command_helpers", HERE / "test_workout_command.py")
stops = _load_by_path("resend_stops_helpers", HERE / "test_resend_stops.py")
ready = _load_by_path("ready_write_helpers", HERE / "test_ready_write.py")

cli = commands.cli
pytestmark = pytest.mark.usefixtures("fresh_sync_state")

DAY = commands.DAY
OTHER_DAY = DAY + timedelta(days=1)
SOFTENED_AT = "2026-12-17T07:30:00+00:00"
CUT, CUT_NAME = {"work_s": 720}, "runcoach Tempo 12:00"


@pytest.fixture(autouse=True)
def offline(garmin_block: list[str]):
    """Every test here runs under the block and ends with nothing having reached the network."""
    yield garmin_block
    assert garmin_block == [], f"a request left the test: {garmin_block}"


def _stored_1001() -> dict[int, dict[str, Any]]:
    return {1001: commands._stored(1001, "runcoach Tempo 20:00", "2026-12-17T08:00:00.0")}


def _calendar_1001() -> list[dict[str, Any]]:
    return [
        {
            "id": 7001,
            "itemType": "workout",
            "workoutId": 1001,
            "title": "runcoach Tempo 20:00",
            "date": DAY.isoformat(),
        }
    ]


def _answer_yes_after(monkeypatch: pytest.MonkeyPatch, other_write) -> None:
    """``_ask`` makes ``other_write()`` (another command's save while the prompt waits), then says y."""
    from runcoach_cli.commands import workout as workout_module

    def ask(question: str) -> bool:
        other_write()
        return True

    monkeypatch.setattr(workout_module, "_ask", ask)


# ---------------------------------------------------------------------------
# remove
# ---------------------------------------------------------------------------


def test_remove_keeps_a_change_made_while_it_waited(cli, fake_garmin_workouts, monkeypatch) -> None:
    # F045 AC-11: while the y/N prompt waits, another runcoach command sends 1002 for the next day. The remove
    # of 1001 goes ahead and 1002 is still on disk afterwards.
    workouts_record.write_record({1001: commands._entry(1001, DAY, schedule_id=7001)})
    other = commands._entry(1002, OTHER_DAY, schedule_id=7002)
    _answer_yes_after(monkeypatch, lambda: change_entry(1002, lambda _: other))
    fake = fake_garmin_workouts(workouts=_stored_1001(), calendar=_calendar_1001(), protected={1002})

    result, _opened = cli(["remove", DAY.isoformat()], fake=fake)

    assert result.exit_code == 0, result.output
    assert fake.named("unschedule") == [(7001,)] and fake.named("delete_workout") == [(1001,)], fake.calls
    assert read_record() == {1002: other}


def test_remove_stops_when_its_entry_changed_during_the_prompt(
    cli, fake_garmin_workouts, monkeypatch
) -> None:
    # F045 AC-11: while the prompt waits, a sync marks 1001 left alone (edited in Connect). After the y the
    # remove re-reads the record, sees the change, says so and exits 1 without opening Garmin.
    workouts_record.write_record({1001: commands._entry(1001, DAY, schedule_id=7001)})
    _answer_yes_after(monkeypatch, lambda: change_entry(1001, workouts_record.mark_left_alone))
    fake = fake_garmin_workouts(workouts=_stored_1001(), calendar=_calendar_1001())

    result, opened = cli(["remove", DAY.isoformat()], fake=fake)

    assert result.exit_code == 1, result.output
    assert "changed by another runcoach command" in result.output, result.output
    assert opened == [] and fake.calls == [], fake.calls
    record = read_record()
    assert list(record) == [1001] and record[1001].state == "left_alone", record


def test_remove_stops_when_its_entry_changed_during_its_garmin_calls(cli, fake_garmin_workouts) -> None:
    # F045 AC-11/AC-13: while remove reads Garmin's copy, a sync marks 1001 left alone. Remove unschedules it (its own
    # read still showed the runcoach name), then its remove_partial save finds the entry no longer
    # what it started from: it says so, makes no delete, and keeps the sync's state.
    workouts_record.write_record({1001: commands._entry(1001, DAY, schedule_id=7001)})
    fake = fake_garmin_workouts(
        workouts=_stored_1001(),
        calendar=_calendar_1001(),
        edit_on_read={1001: lambda _served: change_entry(1001, workouts_record.mark_left_alone)},
    )

    result, _opened = cli(["remove", DAY.isoformat()], fake=fake, input="y\n")

    assert result.exit_code == 1, result.output
    assert "runcoach Tempo 20:00 on Sat 19 Dec changed by another runcoach command" in result.output, (
        result.output
    )
    assert [name for name, _args in fake.calls] == ["get_workout", "unschedule"], fake.calls
    record = read_record()
    assert list(record) == [1001] and record[1001].state == "left_alone", record


_UNSCHEDULED = "runcoach Tempo 20:00 on Sat 19 Dec changed by another runcoach command after it was taken off the calendar; "
_LIBRARY = "it is still in the Garmin workout library (id 1001)"


@pytest.mark.parametrize(
    ("other_write", "deleted_in_connect", "line"),
    [
        (
            workouts_record.mark_left_alone,
            False,
            f"{_UNSCHEDULED}{_LIBRARY}, and `runcoach workout remove` will not find it again: delete it in Connect.",
        ),
        (
            lambda _entry: None,
            False,
            f"{_UNSCHEDULED}{_LIBRARY}, and `runcoach workout remove` will not find it again: delete it in Connect.",
        ),
        (
            lambda entry: replace(entry, state="remove_partial"),
            False,
            f"{_UNSCHEDULED}{_LIBRARY}. Run `runcoach workout remove 2026-12-19` again to finish.",
        ),
        (
            lambda _entry: None,
            True,
            f"{_UNSCHEDULED}it was already deleted in Connect, so nothing is left to remove.",
        ),
    ],
    ids=["marked_left_alone", "dropped", "another_remove_part_done", "dropped_and_deleted_in_connect"],
)
def test_remove_stopped_after_unscheduling_says_it_left_the_library_copy(
    cli, fake_garmin_workouts, other_write, deleted_in_connect, line
) -> None:
    # F045 AC-11/AC-13: while remove unschedules 1001, another runcoach command changes its entry (a sync marks it
    # left alone, another remove drops it or saves it part-done). Remove's save after the unschedule finds the
    # change, so it makes no delete and says where the workout is: off the calendar, still in the library,
    # and whether `workout remove` can reach it again (not once the entry is left alone or gone).
    workouts_record.write_record({1001: commands._entry(1001, DAY, schedule_id=7001)})

    class Racing(fake_garmin_workouts):
        def unschedule(self, schedule_id: int) -> None:
            super().unschedule(schedule_id)
            change_entry(1001, other_write)

    fake = Racing(
        workouts=_stored_1001(), calendar=_calendar_1001(), missing={1001} if deleted_in_connect else set()
    )

    result, _opened = cli(["remove", DAY.isoformat()], fake=fake, input="y\n")

    assert result.exit_code == 1, result.output
    assert line in result.output.splitlines(), result.output
    assert [name for name, _args in fake.calls] == ["get_workout", "unschedule"], fake.calls
    found_again = workouts_record.on_day(read_record(), DAY)
    assert (found_again is not None) == ("again to finish" in line), found_again


# ---------------------------------------------------------------------------
# send
# ---------------------------------------------------------------------------


def test_send_keeps_a_resend_made_while_it_uploaded(cli, fake_garmin_workouts) -> None:
    # F045 AC-6: while the upload is in flight, a sync re-sends 500 (the next day) and confirms new targets.
    # The send records 1001 and 500 keeps the re-sent targets.
    before = commands._entry(500, OTHER_DAY, schedule_id=6500, targets=[(3.5, 3.7)])
    workouts_record.write_record({500: before})
    resent = replace(
        before, targets_mps=[(3.6, 3.8)], extra={workouts_record.LAST_RESENT_KEY: "2026-12-17T09:00:00+00:00"}
    )

    class Racing(fake_garmin_workouts):
        def upload_workout(self, body: dict[str, Any]) -> dict[str, Any]:
            change_entry(500, lambda _: resent)
            return super().upload_workout(body)

    fake = Racing(protected={500})

    result, _opened = commands._send_tempo(cli, fake)

    assert result.exit_code == 0, result.output
    record = read_record()
    assert sorted(record) == [500, 1001], record
    assert record[500] == resent
    assert record[1001].state == "sent" and record[1001].day == DAY


# ---------------------------------------------------------------------------
# sync's re-send walk
# ---------------------------------------------------------------------------


@pytest.fixture
def walk(monkeypatch: pytest.MonkeyPatch, install_mock_client, fake_api, fake_garmin_workouts):
    """``walk(on_first_read)`` writes 501 and 502, runs ``runcoach sync`` once and returns
    ``(result, fake)``; ``on_first_read()`` runs inside the first ``get_workout`` of 501, before
    Garmin's copy is served (another command's save while the walk reads). ``serve``, when given,
    then edits that served copy (another command's Garmin write in the same moment)."""
    monkeypatch.setattr(sync, "_library_missing", lambda: False)
    monkeypatch.setattr(sync, "today", lambda: stops.TODAY)
    monkeypatch.setattr(sessions, "LOCAL_ZONE", timezone(timedelta(hours=-8)))

    def setup(on_first_read, serve=None):
        workouts_record.write_record(
            {
                stops.FIRST: stops._entry(
                    stops.FIRST, stops.FIRST_SCHEDULE, stops.FIRST_DAY, stops.FIRST_WORK_S
                ),
                stops.SECOND: stops._entry(
                    stops.SECOND, stops.SECOND_SCHEDULE, stops.SECOND_DAY, stops.SECOND_WORK_S
                ),
            }
        )
        install_mock_client(stops.ShapeApi(fake_api()))
        fired: list[int] = []

        def first_read(served: dict[str, Any]) -> None:
            if not fired:
                fired.append(1)
                on_first_read()
                if serve is not None:
                    serve(served)

        fake = fake_garmin_workouts(
            workouts={
                stops.FIRST: stops._stored(stops.FIRST, stops.FIRST_WORK_S),
                stops.SECOND: stops._stored(stops.SECOND, stops.SECOND_WORK_S),
            },
            calendar=[
                stops._item(stops.FIRST, stops.FIRST_SCHEDULE, stops.FIRST_DAY, stops.FIRST_WORK_S),
                stops._item(stops.SECOND, stops.SECOND_SCHEDULE, stops.SECOND_DAY, stops.SECOND_WORK_S),
            ],
            edit_on_read={stops.FIRST: first_read},
        )
        monkeypatch.setattr(sync, "_adapter", lambda: SimpleNamespace(open_client=lambda: fake))
        result = runner.invoke(app, ["sync"])
        print(f"$ runcoach sync -> exit {result.exit_code}\n{result.output}")
        print("garmin calls:", [name for name, _args in fake.calls])
        assert fake.violations == [], fake.violations
        return result, fake

    return setup


def _updated_ids(fake: Any) -> list[int]:
    return [workout_id for workout_id, _body in fake.updates]


def _resent(entry: workouts_record.SentEntry) -> bool:
    return stops._same(entry.targets_mps, [stops.MOVED]) and workouts_record.pending_targets(entry) is None


FIRST_LEFT = "runcoach Tempo 20:00 (Sat 19 Dec) changed by another runcoach command; left as it is"


def test_sync_keeps_a_send_made_while_it_walked(walk) -> None:
    # F046 AC-2: while the walk reads 501's copy, `workout send` records 503 on another day. The walk re-sends
    # 501 and 502 and 503 is still on disk afterwards, unchanged.
    sent = replace(stops._entry(503, 7103, date(2026, 12, 22), stops.FIRST_WORK_S), targets_mps=[stops.SENT])
    result, fake = walk(lambda: change_entry(503, lambda _: sent))

    assert result.exit_code == 0, result.output
    assert _updated_ids(fake) == [stops.FIRST, stops.SECOND], fake.calls
    record = read_record()
    assert sorted(record) == [stops.FIRST, stops.SECOND, 503], record
    assert record[503] == sent
    assert _resent(record[stops.FIRST]) and _resent(record[stops.SECOND]), record


def test_walk_leaves_an_entry_removed_during_its_read_dropped(walk) -> None:
    # F046 AC-2/AC-5: while the walk reads 501's copy, `workout remove` drops 501. The walk's pending save finds it
    # gone: 501 stays dropped, gets no update, and the walk says so and goes on to 502.
    result, fake = walk(lambda: change_entry(stops.FIRST, lambda _: None))

    assert FIRST_LEFT in result.output.splitlines(), result.output
    assert _updated_ids(fake) == [stops.SECOND], fake.calls
    record = read_record()
    assert sorted(record) == [stops.SECOND], record
    assert _resent(record[stops.SECOND]), record


def test_walk_makes_no_write_on_an_entry_softened_meanwhile(walk) -> None:
    # F046 AC-4: while the walk reads 501's copy, `runcoach ready` softens it (softened_at in its extra). The
    # walk makes no update on 501, which keeps softened_at and its sent targets; 502 is re-sent.
    def soften() -> None:
        change_entry(stops.FIRST, lambda e: replace(e, extra={**e.extra, "softened_at": SOFTENED_AT}))

    result, fake = walk(soften)

    assert FIRST_LEFT in result.output.splitlines(), result.output
    assert _updated_ids(fake) == [stops.SECOND], fake.calls
    first = read_record()[stops.FIRST]
    assert first.extra.get("softened_at") == SOFTENED_AT, first
    assert stops._same(first.targets_mps, [stops.SENT]) and workouts_record.pending_targets(first) is None, (
        first
    )
    assert _resent(read_record()[stops.SECOND])


def test_a_second_sync_keeps_the_first_syncs_resend(walk) -> None:
    # F046 AC-2/AC-4: sync A reads 501's entry; while A reads Garmin's copy, sync B re-sends 501 (the
    # copy now holds the moved targets) and confirms them in the record. A's copy compare sees targets it
    # did not send, but its left-alone save finds the entry no longer the one it read: A leaves 501 as B
    # left it, prints no "changed in Connect", and goes on to re-send 502.
    resent_at = "2026-12-17T06:00:00+00:00"
    entry = stops._entry(stops.FIRST, stops.FIRST_SCHEDULE, stops.FIRST_DAY, stops.FIRST_WORK_S)
    by_b = replace(
        entry,
        targets_mps=[stops.MOVED],
        anchors_line=stops.NEW_ANCHORS,
        extra={workouts_record.LAST_RESENT_KEY: resent_at},
    )

    def b_resends(served: dict[str, Any]) -> None:
        (work,) = stops.oracle.work_steps(served)
        work["targetValueOne"], work["targetValueTwo"] = stops.MOVED
        served["description"] = stops.NEW_ANCHORS

    result, fake = walk(lambda: change_entry(stops.FIRST, lambda _: by_b), serve=b_resends)

    assert FIRST_LEFT in result.output.splitlines(), result.output
    assert "changed in Connect" not in result.output, result.output
    assert _updated_ids(fake) == [stops.SECOND], fake.calls
    first = read_record()[stops.FIRST]
    assert first == by_b, first
    assert first.state == "sent" and workouts_record.pending_targets(first) is None, first
    assert first.extra[workouts_record.LAST_RESENT_KEY] == resent_at, first
    assert _resent(read_record()[stops.SECOND])


def test_resend_makes_no_garmin_write_when_softened_after_its_pending_save(walk, monkeypatch) -> None:
    # F047 AC-14: the walk saves 501's pending targets, then `runcoach ready` softens 501 before the walk's
    # update. The walk re-reads 501 under the record lock, finds it softened, makes no update on it and says
    # so; 501 keeps its softened mark and sent targets, and 502 is re-sent.
    from runcoach_cli import resend

    saved_pending: list[int] = []
    real_change_entry = resend.change_entry

    def change_then_soften(workout_id, change):
        new = real_change_entry(workout_id, change)
        pending = new is not None and workouts_record.pending_targets(new) is not None
        if workout_id == stops.FIRST and pending and not saved_pending:
            saved_pending.append(workout_id)
            change_entry(stops.FIRST, lambda e: workouts_record.mark_softened(e, CUT, CUT_NAME, SOFTENED_AT))
        return new

    monkeypatch.setattr(resend, "change_entry", change_then_soften)

    result, fake = walk(lambda: None)

    assert saved_pending == [stops.FIRST], "the walk never saved 501's pending targets"
    assert FIRST_LEFT in result.output.splitlines(), result.output
    assert _updated_ids(fake) == [stops.SECOND], fake.calls
    first = read_record()[stops.FIRST]
    assert workouts_record.softened_at(first) == SOFTENED_AT, first
    assert stops._same(first.targets_mps, [stops.SENT]), first
    assert _resent(read_record()[stops.SECOND])


# ---------------------------------------------------------------------------
# runcoach ready's soften
# ---------------------------------------------------------------------------


def test_soften_makes_no_garmin_write_while_a_resend_holds_the_entry(
    fake_garmin_workouts, install_mock_client
) -> None:
    # F047 AC-14: ready read today's 501, then (while ready reads Garmin's copy) a sync's re-send confirms
    # new targets on 501. Ready re-reads 501 under the record lock before writing, finds it changed, makes
    # no update and says why; the record keeps the re-send and holds no softened mark.
    from runcoach_cli import ready_write

    entry = ready._entry("tempo", ready.TEMPO)
    workouts_record.write_record({ready.WORKOUT_ID: entry})
    resent = replace(
        entry,
        targets_mps=[(slower + 0.01, faster + 0.01) for slower, faster in entry.targets_mps],
        extra={workouts_record.LAST_RESENT_KEY: "2026-12-17T06:00:00+00:00"},
    )
    fired: list[int] = []

    def resend_lands(_served: dict[str, Any]) -> None:
        if not fired:
            fired.append(1)
            change_entry(ready.WORKOUT_ID, lambda _: resent)

    install_mock_client(
        lambda request: httpx.Response(
            200,
            json=ready._shape_body(
                request.url.path.removeprefix("/workouts/shapes/"), dict(request.url.params)
            ),
        )
    )
    fake = fake_garmin_workouts(
        workouts={ready.WORKOUT_ID: ready._sent("tempo", ready.TEMPO)},
        calendar=ready._calendar(entry.name),
        edit_on_read={ready.WORKOUT_ID: resend_lands},
    )

    done, lines = ready_write.soften_today(fake, ready.API, entry)

    print("lines:", lines, "garmin calls:", [name for name, _args in fake.calls])
    assert fired == [1], "the re-send was never injected"
    assert done is False
    assert fake.updates == [], fake.calls
    assert lines == [
        "runcoach Tempo 20:00 changed by another runcoach command since it was read; nothing sent"
    ]
    saved = read_record()[ready.WORKOUT_ID]
    assert saved == resent and not workouts_record.is_softened(saved), saved
    assert fake.violations == [], fake.violations
