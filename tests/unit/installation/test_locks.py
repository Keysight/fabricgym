"""Installation and run locks (docs/site/contributing/design/installation.md#versions)."""

import fcntl
import multiprocessing
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from fabricgym._config.installation.errors import InstallationError
from fabricgym._config.installation.locks import (
    UNKNOWN_HOLDER,
    InstallLock,
    RunInProgressError,
    RunLock,
)
from fabricgym._config.installation.payload import file_hash
from fabricgym._config.installation.record import (
    CoreRecord,
    InstallRecord,
    read_record,
    write_record,
)
from fabricgym._config.installation.refresh import refresh_files

pytestmark = pytest.mark.unit


@pytest.fixture
def bootstrap(tmp_path: Path) -> Path:
    path = tmp_path / ".fabricgym"
    path.mkdir()
    return path


def test_exclusive_blocks_a_second_exclusive(bootstrap: Path) -> None:
    with InstallLock(bootstrap).exclusive():
        other = InstallLock(bootstrap)
        assert other.try_exclusive() is False
    assert other.try_exclusive() is True
    other.release()


def test_shared_holder_defers_exclusive(bootstrap: Path) -> None:
    with InstallLock(bootstrap).shared():
        other = InstallLock(bootstrap)
        assert other.try_exclusive() is False
        with InstallLock(bootstrap).shared():
            pass
    assert other.try_exclusive() is True
    other.release()


def test_try_exclusive_holds_until_released(bootstrap: Path) -> None:
    lock = InstallLock(bootstrap)
    assert lock.try_exclusive() is True
    assert InstallLock(bootstrap).try_exclusive() is False
    lock.release()
    again = InstallLock(bootstrap)
    assert again.try_exclusive() is True
    again.release()


def _hold_exclusive(bootstrap: str, ready: Any, seconds: float) -> None:
    with InstallLock(Path(bootstrap)).exclusive():
        ready.set()
        time.sleep(seconds)


def test_shared_waits_on_an_exclusive_holder_in_another_process(bootstrap: Path) -> None:
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Event()
    proc = ctx.Process(target=_hold_exclusive, args=(str(bootstrap), ready, 0.5))
    proc.start()
    try:
        assert ready.wait(30)
        start = time.monotonic()
        with InstallLock(bootstrap).shared():
            waited = time.monotonic() - start
        assert waited >= 0.2
    finally:
        proc.join(30)


def test_release_without_holding_is_harmless(bootstrap: Path) -> None:
    InstallLock(bootstrap).release()


def test_lock_files_live_in_the_bootstrap_dir(bootstrap: Path) -> None:
    with InstallLock(bootstrap).shared():
        pass
    with RunLock(bootstrap, "run-1"):
        pass
    # Created by acquiring; never part of the record.
    assert (bootstrap / "lock").is_file()
    assert (bootstrap / "run.lock").is_file()


def test_second_run_lock_is_refused_naming_the_first(bootstrap: Path) -> None:
    first = RunLock(bootstrap)
    first.acquire("run-20261019-aaa")
    try:
        with pytest.raises(RunInProgressError, match="run-20261019-aaa"):
            RunLock(bootstrap).acquire("run-20261019-bbb")
    finally:
        first.release()
    third = RunLock(bootstrap)
    third.acquire("run-20261019-ccc")
    third.release()


def test_refused_attempt_does_not_truncate_the_holders_id(bootstrap: Path) -> None:
    first = RunLock(bootstrap)
    first.acquire("run-1")
    with pytest.raises(RunInProgressError):
        RunLock(bootstrap).acquire("run-2")
    assert RunLock(bootstrap).holder() == "run-1"
    first.release()
    assert RunLock(bootstrap).holder() is None


def test_run_lock_holder_is_readable(bootstrap: Path) -> None:
    assert RunLock(bootstrap).holder() is None
    lock = RunLock(bootstrap)
    lock.acquire("run-1")
    assert RunLock(bootstrap).holder() == "run-1"
    lock.release()
    assert RunLock(bootstrap).holder() is None


def test_run_lock_holder_ignores_a_stale_id(bootstrap: Path) -> None:
    (bootstrap / "run.lock").write_text("run-dead\n")
    assert RunLock(bootstrap).holder() is None


def test_run_lock_probe_does_not_leave_it_held(bootstrap: Path) -> None:
    assert RunLock(bootstrap).holder() is None
    lock = RunLock(bootstrap)
    lock.acquire("run-1")
    assert RunLock(bootstrap).holder() == "run-1"
    lock.release()


def test_run_lock_held_without_an_id_is_unknown_not_none(bootstrap: Path) -> None:
    fd = os.open(bootstrap / "run.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert RunLock(bootstrap).holder() == UNKNOWN_HOLDER
        with pytest.raises(RunInProgressError, match=r"\(unknown\)"):
            RunLock(bootstrap).acquire("run-1")
    finally:
        os.close(fd)


def test_a_probe_sized_holder_does_not_cause_a_refusal(bootstrap: Path) -> None:
    """holder() probes by briefly holding the lock; a real acquire must ride that out."""
    fd = os.open(bootstrap / "run.lock", os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    threading.Timer(0.05, os.close, args=(fd,)).start()
    lock = RunLock(bootstrap)
    lock.acquire("run-1")
    assert RunLock(bootstrap).holder() == "run-1"
    lock.release()


def test_acquiring_twice_on_one_object_is_an_error(bootstrap: Path) -> None:
    lock = RunLock(bootstrap)
    lock.acquire("run-1")
    with pytest.raises(InstallationError):
        lock.acquire("run-2")
    assert RunLock(bootstrap).holder() == "run-1"
    lock.release()


def test_run_lock_context_manager_holds_then_releases(bootstrap: Path) -> None:
    with RunLock(bootstrap, "run-1"):
        assert RunLock(bootstrap).holder() == "run-1"
    assert RunLock(bootstrap).holder() is None


def test_run_lock_context_manager_needs_an_id(bootstrap: Path) -> None:
    with pytest.raises(InstallationError):
        with RunLock(bootstrap):
            pass


def test_run_in_progress_is_an_installation_error() -> None:
    assert issubclass(RunInProgressError, InstallationError)


# --- two processes refreshing at once -------------------------------------------------

TARGET = "0.17.0"


def guarded_refresh(bootstrap: str, workspace: str, source: str, counter: str) -> None:
    """What a refresh does: under the exclusive lock, skip if already at the target."""
    b, ws, src = Path(bootstrap), Path(workspace), Path(source)
    with InstallLock(b).exclusive():
        record = read_record(b)
        if record.fabricgym.version == TARGET:
            return
        shipped = {
            "config/port_forward.yaml": src / "port_forward.yaml",
            "fabric/a.yaml": src / "a.yaml",
        }
        files, _ = refresh_files(ws, record.files, shipped)
        with Path(counter).open("a") as handle:
            handle.write("x")
        record.files = files
        record.fabricgym = CoreRecord(version=TARGET)
        write_record(b, record)


def test_two_processes_refreshing_once(tmp_path: Path, bootstrap: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    src = tmp_path / "source"
    src.mkdir()
    (src / "port_forward.yaml").write_text("{}\n")
    (src / "a.yaml").write_text("a: 1\n")
    counter = tmp_path / "counter"
    write_record(
        bootstrap, InstallRecord(workspace=str(ws), fabricgym=CoreRecord(version="0.16.0"))
    )

    ctx = multiprocessing.get_context("spawn")
    args = (str(bootstrap), str(ws), str(src), str(counter))
    procs = [ctx.Process(target=guarded_refresh, args=args) for _ in range(2)]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(60)
        if proc.is_alive():
            proc.terminate()
            proc.join()
            pytest.fail("a refreshing process did not finish within 60s")
        assert proc.exitcode == 0

    assert counter.read_text() == "x"  # one refresh ran, the other saw it done
    record = read_record(bootstrap)
    assert record.fabricgym.version == TARGET
    assert record.files == {
        "config/port_forward.yaml": file_hash(src / "port_forward.yaml"),
        "fabric/a.yaml": file_hash(src / "a.yaml"),
    }
    assert (ws / "fabric/a.yaml").read_text() == "a: 1\n"
