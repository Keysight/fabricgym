import multiprocessing
import os
import socket
import threading
from pathlib import Path

import pytest

from fabricgym._application.impairments.ledger import (
    Ledger,
    LedgerEntry,
    Owner,
    owner_state,
    pid_exists,
    process_start,
)

pytestmark = pytest.mark.unit


def _entry(name: str = "a", run_id: str = "r1") -> LedgerEntry:
    return LedgerEntry(
        name=name,
        kind="tests.fake",
        restore_spec={"target": {"id": name}},
        injected_ns=1,
        owner=Owner.current(run_id),
    )


def test_add_creates_file_and_gitignore(tmp_path):
    led = Ledger(tmp_path / "fabric", "clos@lab")
    led.add(_entry())
    assert led.path == tmp_path / "fabric" / "impairments" / "clos@lab.yaml"
    assert (tmp_path / "fabric" / "impairments" / ".gitignore").read_text() == "*\n"
    assert [e.name for e in Ledger(tmp_path / "fabric", "clos@lab").entries()] == ["a"]


def test_remove_last_entry_deletes_file(tmp_path):
    led = Ledger(tmp_path / "fabric", "f")
    led.add(_entry("a"))
    led.add(_entry("b"))
    led.remove("a")
    assert [e.name for e in led.entries()] == ["b"]
    led.remove("b")
    assert not led.path.exists()
    assert led.entries() == []


def test_entry_round_trips(tmp_path):
    led = Ledger(tmp_path / "fabric", "f")
    e = _entry()
    led.add(e)
    assert led.entries() == [e]


def test_adding_same_name_twice_rejected(tmp_path):
    led = Ledger(tmp_path / "fabric", "f")
    led.add(_entry())
    with pytest.raises(ValueError, match="already in the ledger"):
        led.add(_entry())


def test_owner_states():
    me = Owner.current("r")
    assert owner_state(me) == "live"
    assert owner_state(me, start_of=lambda _pid: None, exists=lambda _pid: False) == "dead"
    assert owner_state(me, start_of=lambda _pid: "a different start") == "dead"
    assert owner_state(me, hostname="some-other-host") == "other_host"


def test_process_start_of_self_and_missing():
    assert process_start(os.getpid())
    assert process_start(2**22 + 12345) is None


def test_owner_current_fields():
    me = Owner.current("r9")
    assert me.host == socket.gethostname() and me.pid == os.getpid() and me.run_id == "r9"


def test_failed_write_keeps_previous_file_and_leaves_no_temp(tmp_path, monkeypatch):
    led = Ledger(tmp_path / "fabric", "f")
    led.add(_entry("a"))
    before = led.path.read_text()

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        led.add(_entry("b"))
    monkeypatch.undo()
    assert led.path.read_text() == before
    assert [e.name for e in led.entries()] == ["a"]
    assert sorted(p.name for p in led.path.parent.iterdir()) == [
        ".gitignore",
        "f.yaml",
        "f.yaml.lock",
    ]


def test_unknown_recorded_start_reads_live_while_pid_exists():
    me = Owner(socket.gethostname(), os.getpid(), "", "r")
    assert owner_state(me, start_of=lambda _p: None, exists=lambda _p: True) == "live"
    assert owner_state(me, start_of=lambda _p: "Mon", exists=lambda _p: False) == "live"
    assert owner_state(me, start_of=lambda _p: None, exists=lambda _p: False) == "dead"


def test_failed_ps_reads_live_owner_with_known_start_as_live():
    # A recorded start time plus a ps failure/timeout now (None) must not read
    # as dead while the pid exists: recover would restore under a live run.
    me = Owner(socket.gethostname(), os.getpid(), "Mon Oct  5 10:00:00 2026", "r")
    assert owner_state(me, start_of=lambda _p: None, exists=lambda _p: True) == "live"
    assert owner_state(me, start_of=lambda _p: None, exists=lambda _p: False) == "dead"
    assert owner_state(me, start_of=lambda _p: "another start", exists=lambda _p: True) == "dead"


@pytest.mark.parametrize("pid", [0, -1, -os.getpid()])
def test_pid_exists_rejects_non_positive_pids(pid):
    assert pid_exists(pid) is False


def test_pid_exists_of_self():
    assert pid_exists(os.getpid()) is True


@pytest.mark.parametrize(
    "text",
    ["entries: [1, 2]\n", "entries:\n  - name: a\n", "foo: bar\n", ": : :\n[", "- x\n"],
)
def test_corrupt_ledger_names_the_file(tmp_path, text):
    from fabricgym._application.impairments.ledger import LedgerCorruptError

    led = Ledger(tmp_path / "fabric", "f")
    led.path.parent.mkdir(parents=True)
    led.path.write_text(text)
    with pytest.raises(LedgerCorruptError, match="f.yaml"):
        led.entries()


def _add_many(fabric_dir: str, prefix: str, count: int, barrier) -> None:
    barrier.wait()
    led = Ledger(Path(fabric_dir), "f")
    for i in range(count):
        led.add(_entry(f"{prefix}-{i}"))


def test_concurrent_adds_from_processes_all_survive(tmp_path):
    # Unlocked read-modify-write loses entries here almost every run; the
    # flock on f.yaml.lock makes every add land.
    ctx = multiprocessing.get_context("spawn")
    workers, count = 4, 25
    barrier = ctx.Barrier(workers)
    procs = [
        ctx.Process(target=_add_many, args=(str(tmp_path / "fabric"), f"p{w}", count, barrier))
        for w in range(workers)
    ]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(60)
        assert proc.exitcode == 0
    names = {e.name for e in Ledger(tmp_path / "fabric", "f").entries()}
    assert names == {f"p{w}-{i}" for w in range(workers) for i in range(count)}


def test_concurrent_adds_from_threads_all_survive(tmp_path):
    workers, count = 4, 25
    barrier = threading.Barrier(workers)
    threads = [
        threading.Thread(target=_add_many, args=(str(tmp_path / "fabric"), f"t{w}", count, barrier))
        for w in range(workers)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    names = {e.name for e in Ledger(tmp_path / "fabric", "f").entries()}
    assert names == {f"t{w}-{i}" for w in range(workers) for i in range(count)}


def _churn(fabric_dir: str, prefix: str, count: int, barrier) -> None:
    # Add-then-remove empties the ledger repeatedly, so the lock file is
    # deleted and recreated while other workers wait on it.
    barrier.wait()
    led = Ledger(Path(fabric_dir), "f")
    for i in range(count):
        led.add(_entry(f"{prefix}-tmp-{i}"))
        led.remove(f"{prefix}-tmp-{i}")
    led.add(_entry(f"{prefix}-keep"))


def test_concurrent_add_remove_with_lock_file_deletion_keeps_every_entry(tmp_path):
    workers, count = 4, 25
    barrier = threading.Barrier(workers)
    threads = [
        threading.Thread(target=_churn, args=(str(tmp_path / "fabric"), f"w{w}", count, barrier))
        for w in range(workers)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    names = {e.name for e in Ledger(tmp_path / "fabric", "f").entries()}
    assert names == {f"w{w}-keep" for w in range(workers)}


def test_emptied_ledger_deletes_its_lock_file(tmp_path):
    led = Ledger(tmp_path / "fabric", "f")
    led.add(_entry("a"))
    assert led.lock_path.is_file()
    led.remove("a")
    assert not led.path.exists() and not led.lock_path.exists()
    assert sorted(p.name for p in led.path.parent.iterdir()) == [".gitignore"]


def test_remove_without_a_ledger_directory_creates_nothing(tmp_path):
    Ledger(tmp_path / "fabric", "f").remove("a")
    assert not (tmp_path / "fabric").exists()
