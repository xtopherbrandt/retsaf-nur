"""The send record changes one entry at a time under a lock file beside it.

Two runcoach commands (a remove and a sync's re-send, say) each read the record, worked, and wrote
the whole dict back, so the later write undid the earlier one. ``change_entry`` re-reads under
``record_lock`` and writes back only its own key; these tests pin the re-read, the wait, the stale
takeover (serialized behind a breaker file, never moving a lock) and the POSIX-only PID probe.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import replace
from datetime import date

import pytest
from runcoach_cli import workouts_record
from runcoach_cli.workouts_record import (
    LOCK_FILE_NAME,
    RecordError,
    SentEntry,
    change_entry,
    read_record,
    record_lock,
    record_path,
    write_record,
)


def _entry(workout_id: int, name: str) -> SentEntry:
    return SentEntry(
        workout_id=workout_id,
        schedule_id=workout_id + 1000,
        day=date(2026, 12, 20),
        name=name,
        shape="threshold",
        knobs={"reps": 3},
        rows=["3 x 8 min"],
        targets_mps=[(4.0, 4.2)],
        anchors_line="anchors",
        sent_at="2026-12-18T10:00:00+00:00",
        state="sent",
    )


def _lock_path():
    return record_path().with_name(LOCK_FILE_NAME)


def _write_lock(pid: int, age_s: float = 0.0) -> None:
    lock = _lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(f"{pid} 2026-12-18T10:00:00+00:00", encoding="utf-8")
    if age_s:
        stamp = time.time() - age_s
        os.utime(lock, (stamp, stamp))


def _dead_pid() -> int:
    """A PID with no live process (POSIX: os.kill(pid, 0) raises ProcessLookupError)."""
    pid = 4_000_000
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return pid
        except PermissionError:
            pass
        pid += 1


def test_change_entry_rereads_and_changes_only_its_entry() -> None:
    a, b = _entry(1, "A"), _entry(2, "B")
    write_record({1: a, 2: b})
    stale_view = read_record()
    # Another process changes B on disk after this one read the record.
    write_record({1: a, 2: replace(b, name="B changed elsewhere")})

    seen: list[SentEntry | None] = []

    def rename_a(current: SentEntry | None) -> SentEntry | None:
        seen.append(current)
        assert current is not None
        return replace(current, name="A changed here")

    result = change_entry(1, rename_a)

    after = read_record()
    assert seen == [stale_view[1]]
    assert result is not None and result.name == "A changed here"
    assert after[1].name == "A changed here"
    assert after[2].name == "B changed elsewhere"
    assert after[2] == replace(b, name="B changed elsewhere")
    assert not _lock_path().exists()


def test_change_entry_drops_the_entry_when_change_returns_none() -> None:
    write_record({1: _entry(1, "A"), 2: _entry(2, "B")})

    assert change_entry(1, lambda current: None) is None

    assert set(read_record()) == {2}
    assert not _lock_path().exists()


def test_change_entry_waits_for_a_held_lock() -> None:
    write_record({1: _entry(1, "A")})
    held = threading.Event()
    released_at: list[float] = []

    def hold() -> None:
        with record_lock():
            held.set()
            time.sleep(0.3)
            released_at.append(time.monotonic())

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(5)

    changed_at: list[float] = []

    def rename(current: SentEntry | None) -> SentEntry | None:
        changed_at.append(time.monotonic())
        assert current is not None
        return replace(current, name="after release")

    change_entry(1, rename)
    holder.join()

    assert released_at and changed_at
    assert changed_at[0] >= released_at[0]
    assert read_record()[1].name == "after release"


def test_change_entry_times_out_with_a_record_error_naming_the_lock() -> None:
    write_record({1: _entry(1, "A")})
    _write_lock(os.getpid())  # fresh and alive: not stale

    with pytest.raises(RecordError) as caught, record_lock(wait_s=0.2):
        pytest.fail("the lock was taken while another command held it")

    message = str(caught.value)
    assert str(record_path()) in message
    assert str(_lock_path()) in message
    assert "in use by another runcoach command" in message
    assert _lock_path().exists()  # the holder's lock is left alone


def test_change_entry_takes_over_a_stale_lock() -> None:
    write_record({1: _entry(1, "A")})
    # Old by mtime (a live PID, so only age makes it stale).
    _write_lock(os.getpid(), age_s=workouts_record.LOCK_STALE_S + 30)

    change_entry(1, lambda current: replace(current, name="old lock taken"))

    assert read_record()[1].name == "old lock taken"
    assert not _lock_path().exists()
    assert list(_lock_path().parent.glob(LOCK_FILE_NAME + ".stale.*")) == []

    if os.name == "posix":
        # Fresh by mtime but its PID is gone: stale on POSIX.
        _write_lock(_dead_pid())
        change_entry(1, lambda current: replace(current, name="dead pid taken"))
        assert read_record()[1].name == "dead pid taken"
        assert not _lock_path().exists()


def test_no_pid_probe_off_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    write_record({1: _entry(1, "A")})
    _write_lock(4_000_000)  # a PID that is not alive, fresh mtime

    def no_kill(pid: int, sig: int) -> None:
        pytest.fail(f"os.kill({pid}, {sig}) called off POSIX: it terminates on Windows")

    monkeypatch.setattr(workouts_record.os, "name", "nt")
    monkeypatch.setattr(workouts_record.os, "kill", no_kill)

    with pytest.raises(RecordError), record_lock(wait_s=0.2):
        pytest.fail("a fresh lock was taken over off POSIX")

    assert read_record()[1].name == "A"


def test_stale_takeover_is_serialized_behind_a_breaker(monkeypatch: pytest.MonkeyPatch) -> None:
    write_record({1: _entry(1, "A")})
    _write_lock(os.getpid(), age_s=workouts_record.LOCK_STALE_S + 30)
    lock = _lock_path()
    breaker = lock.with_name(LOCK_FILE_NAME + ".breaker")
    calls: list[tuple[str, str]] = []
    real_replace, real_unlink, real_open = os.replace, os.unlink, os.open

    def spy_replace(src, dst, *args, **kwargs):
        calls.append(("replace", str(src)))
        return real_replace(src, dst, *args, **kwargs)

    def spy_unlink(path, *args, **kwargs):
        calls.append(("unlink", str(path)))
        return real_unlink(path, *args, **kwargs)

    def spy_open(path, flags, *args, **kwargs):
        calls.append(("open", str(path)))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(workouts_record.os, "replace", spy_replace)
    monkeypatch.setattr(workouts_record.os, "unlink", spy_unlink)
    monkeypatch.setattr(workouts_record.os, "open", spy_open)

    with record_lock(wait_s=0.5):
        assert [c for c in calls if c[0] == "replace"] == []  # a lock is never moved
        take_breaker = calls.index(("open", str(breaker)))
        drop_stale = calls.index(("unlink", str(lock)))
        create_own = max(i for i, c in enumerate(calls) if c == ("open", str(lock)))
        drop_breaker = calls.index(("unlink", str(breaker)))
        assert take_breaker < drop_stale < create_own < drop_breaker
        assert lock.exists()
        assert lock.read_text(encoding="utf-8") != f"{os.getpid()} 2026-12-18T10:00:00+00:00"
        assert not breaker.exists()
    assert not lock.exists()


def test_a_stale_breaker_is_cleared_and_a_held_one_is_not() -> None:
    write_record({1: _entry(1, "A")})
    lock = _lock_path()
    breaker = lock.with_name(LOCK_FILE_NAME + ".breaker")
    _write_lock(os.getpid(), age_s=workouts_record.LOCK_STALE_S + 30)

    # A fresh breaker: another command is mid-takeover, so this one waits and leaves both alone.
    breaker.write_text("4000000 2026-12-18T10:00:00+00:00", encoding="utf-8")
    with pytest.raises(RecordError), record_lock(wait_s=0.2):
        pytest.fail("the lock was taken while another command held the breaker")
    assert breaker.exists() and lock.exists()

    # A breaker left by a command that crashed holding it: cleared, then the stale lock is taken.
    stamp = time.time() - workouts_record.LOCK_STALE_S - 30
    os.utime(breaker, (stamp, stamp))
    change_entry(1, lambda current: replace(current, name="taken past a dead breaker"))
    assert read_record()[1].name == "taken past a dead breaker"
    assert not lock.exists() and not breaker.exists()


def test_a_release_leaves_another_holders_lock_alone() -> None:
    write_record({1: _entry(1, "A")})
    lock = _lock_path()
    with record_lock():
        # Another command took the lock over meanwhile (this one held it past LOCK_STALE_S).
        lock.write_text("4000000 2026-12-18T11:00:00+00:00", encoding="utf-8")
    assert lock.read_text(encoding="utf-8") == "4000000 2026-12-18T11:00:00+00:00"


def test_two_takeovers_of_one_stale_lock_leave_one_holder(monkeypatch: pytest.MonkeyPatch) -> None:
    # Commands A and B both see the same stale lock. B takes it over first; A's takeover, judged
    # on the stale lock it saw, must not move B's fresh lock aside and acquire beside B.
    write_record({1: _entry(1, "A")})
    _write_lock(os.getpid(), age_s=workouts_record.LOCK_STALE_S + 30)
    lock = _lock_path()
    real_is_stale = workouts_record._lock_is_stale
    b_holds: list[object] = []

    def b_takes_over_between_a_check_and_a_rename(path):
        stale = real_is_stale(path)
        if stale and not b_holds:
            b = record_lock(wait_s=0.5)
            b_holds.append(b)
            b.__enter__()  # B: renames the stale lock aside, writes its fresh lock
        return stale

    monkeypatch.setattr(workouts_record, "_lock_is_stale", b_takes_over_between_a_check_and_a_rename)

    assert len(b_holds) == 0
    with pytest.raises(RecordError), record_lock(wait_s=0.3):  # A
        pytest.fail("A acquired the lock while B held it")

    assert len(b_holds) == 1
    b_lock_text = lock.read_text(encoding="utf-8")
    assert b_lock_text.split()[0] == str(os.getpid())
    assert b_lock_text != f"{os.getpid()} 2026-12-18T10:00:00+00:00"  # B's, not the stale one
    assert list(lock.parent.glob(LOCK_FILE_NAME + ".stale.*")) == []
    b_holds[0].__exit__(None, None, None)
    assert not lock.exists()


def _b_takes_over_when_a_judges(monkeypatch: pytest.MonkeyPatch, lock, b_text: list[str]) -> list[object]:
    """Patch ``_lock_is_stale`` so command B takes the stale lock over the moment A judges it stale."""
    real_is_stale = workouts_record._lock_is_stale
    b_holds: list[object] = []

    def b_takes_over(path):
        stale = real_is_stale(path)
        if stale and not b_holds:
            b = record_lock(wait_s=0.5)
            b_holds.append(b)
            b.__enter__()
            b_text.append(lock.read_text(encoding="utf-8"))
        return stale

    monkeypatch.setattr(workouts_record, "_lock_is_stale", b_takes_over)
    return b_holds


def _when_a_takes_over(monkeypatch: pytest.MonkeyPatch, b_text: list[str], act) -> None:
    """Run ``act`` once, at A's first lock-file create after B took over (A is mid-takeover)."""
    real_create = workouts_record._create_lock
    done: list[bool] = []

    def create(path, *args, **kwargs):
        if b_text and not done:  # B has finished taking over
            done.append(True)
            act()
        return real_create(path, *args, **kwargs)

    monkeypatch.setattr(workouts_record, "_create_lock", create)


def test_three_contenders_for_one_stale_lock_leave_one_holder(monkeypatch: pytest.MonkeyPatch) -> None:
    # A and B (and D) all see the same stale lock. B takes it over first; A then acts on its stale
    # judgement; D, still looping, tries to create the lock while A is mid-takeover.
    write_record({1: _entry(1, "A")})
    _write_lock(os.getpid(), age_s=workouts_record.LOCK_STALE_S + 30)
    lock = _lock_path()
    holders: dict[str, str] = {}
    b_text: list[str] = []
    b_holds = _b_takes_over_when_a_judges(monkeypatch, lock, b_text)
    d_holds: list[object] = []

    def d_tries() -> None:
        d = record_lock(wait_s=0.3)
        try:
            d.__enter__()
        except RecordError:
            return
        d_holds.append(d)
        holders["D"] = lock.read_text(encoding="utf-8")

    _when_a_takes_over(monkeypatch, b_text, d_tries)

    a = record_lock(wait_s=0.3)
    try:
        a.__enter__()
    except RecordError:
        pass
    else:
        holders["A"] = lock.read_text(encoding="utf-8")
        a.__exit__(None, None, None)
        pytest.fail("A acquired the lock while B held it")

    assert len(b_holds) == 1 and b_text
    holders["B"] = b_text[0]
    on_disk = lock.read_text(encoding="utf-8")
    assert len(holders) == 1, f"two commands hold the lock: {sorted(holders)}"
    assert {name: text == on_disk for name, text in holders.items()} == {"B": True}
    assert list(lock.parent.glob(LOCK_FILE_NAME + ".*")) == []
    b_holds[0].__exit__(None, None, None)
    for d in d_holds:
        d.__exit__(None, None, None)
    assert not lock.exists()


def test_a_released_lock_is_never_restored_as_an_orphan(monkeypatch: pytest.MonkeyPatch) -> None:
    # B took the stale lock over; A, judged on the stale lock, is mid-takeover when B releases.
    # A then gets the free lock, and after A leaves no lock file remains that nobody holds.
    write_record({1: _entry(1, "A")})
    _write_lock(os.getpid(), age_s=workouts_record.LOCK_STALE_S + 30)
    lock = _lock_path()
    b_text: list[str] = []
    b_holds = _b_takes_over_when_a_judges(monkeypatch, lock, b_text)
    _when_a_takes_over(monkeypatch, b_text, lambda: b_holds[0].__exit__(None, None, None))

    a_ran: list[str] = []
    with record_lock(wait_s=0.5):  # A
        a_ran.append(lock.read_text(encoding="utf-8"))

    assert len(b_holds) == 1 and b_text
    assert a_ran and a_ran[0] != b_text[0]
    assert not lock.exists(), f"orphan lock left behind: {lock.read_text(encoding='utf-8')!r}"
    assert list(lock.parent.glob(LOCK_FILE_NAME + ".*")) == []


@pytest.mark.parametrize("refusals", [2, None], ids=["refused_twice", "refused_throughout"])
def test_a_takeover_unlink_refused_on_windows_is_retried_or_a_record_error(
    monkeypatch: pytest.MonkeyPatch, refusals: int | None
) -> None:
    # On Windows a command reading the stale lock holds it open, and unlinking it raises
    # PermissionError. The takeover retries for up to a second as a release does; when the unlink is
    # still refused, the command gets the record's "in use; try again" RecordError (which remove and
    # ready print), never a PermissionError traceback, and the breaker is not left behind.
    write_record({1: _entry(1, "A")})
    _write_lock(os.getpid(), age_s=workouts_record.LOCK_STALE_S + 30)
    lock = _lock_path()
    stale_text = lock.read_text(encoding="utf-8")
    refused: list[str] = []
    real_unlink = os.unlink

    def held_open(path, *args, **kwargs):
        if str(path) == str(lock) and (refusals is None or len(refused) < refusals):
            refused.append(str(path))
            raise PermissionError(13, "The process cannot access the file", str(path))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(workouts_record.os, "unlink", held_open)

    if refusals is not None:
        change_entry(1, lambda current: replace(current, name="taken after the reader let go"))
        assert len(refused) == refusals
        assert read_record()[1].name == "taken after the reader let go"
        assert not lock.exists()
    else:
        with pytest.raises(RecordError) as raised:
            change_entry(1, lambda current: replace(current, name="never written"))
        assert len(refused) > 1, refused
        assert str(raised.value) == (
            f"the send record at {record_path()} is in use by another runcoach command (lock {lock}); try again"
        )
        assert read_record()[1].name == "A"
        assert lock.read_text(encoding="utf-8") == stale_text
    assert not lock.with_name(LOCK_FILE_NAME + ".breaker").exists()
