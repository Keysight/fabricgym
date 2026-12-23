"""File locks in the bootstrap directory (docs/site/contributing/design/installation.md#versions).

``<bootstrap dir>/lock`` serialises refreshes (exclusive) against runs (shared).
``<bootstrap dir>/run.lock`` is held exclusively by the process that starts a run, and
holds that run's id. ``<bootstrap dir>/record.lock`` is held briefly around every
re-read and write of the tracking file, and ``<state dir>/initialize.lock`` around one
component's ``initialize``, so a step can run inside a run without the install lock.
When more than one is taken the order is install lock, initialize lock, record lock.
All use ``flock``, which the kernel drops when the process dies.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import Final

from fabricgym._config.installation.errors import InstallationError

_LOCK_FILENAME: Final = "lock"
_RUN_LOCK_FILENAME: Final = "run.lock"
_RECORD_LOCK_FILENAME: Final = "record.lock"
INITIALIZE_LOCK_FILENAME: Final = "initialize.lock"
UNKNOWN_HOLDER: Final = "(unknown)"
_ACQUIRE_PATIENCE: Final = 0.2
_ACQUIRE_POLL: Final = 0.005


class RunInProgressError(InstallationError):
    """Another run holds the run lock."""


def _open(path: Path) -> int:
    return os.open(path, os.O_RDWR | os.O_CREAT, 0o644)


def _try_flock(fd: int, mode: int) -> bool:
    try:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def held(path: Path) -> Iterator[None]:
    """Hold an exclusive ``flock`` on ``path`` (created if missing), blocking until granted."""
    fd = _open(path)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def record_lock(bootstrap_dir: Path) -> contextlib.AbstractContextManager[None]:
    """The short lock around a re-read and write of ``fabricgym.yaml``."""
    return held(bootstrap_dir / _RECORD_LOCK_FILENAME)


class InstallLock:
    """The installation lock: refresh takes it exclusively, a run holds it shared.

    ``shared()`` and ``exclusive()`` block until granted and are context managers.
    ``try_exclusive()`` does not block; on ``True`` the lock stays held until
    ``release()``. Each acquisition opens its own descriptor, so two ``InstallLock``
    objects (even in one process) exclude each other.
    """

    def __init__(self, bootstrap_dir: Path) -> None:
        self._path = bootstrap_dir / _LOCK_FILENAME
        self._held: int | None = None

    @contextmanager
    def _hold(self, mode: int, on_wait: Callable[[], None] | None = None) -> Iterator[None]:
        fd = _open(self._path)
        try:
            if not _try_flock(fd, mode):
                if on_wait is not None:
                    on_wait()
                fcntl.flock(fd, mode)
            yield
        finally:
            os.close(fd)  # closing the descriptor drops the lock

    def shared(
        self, on_wait: Callable[[], None] | None = None
    ) -> contextlib.AbstractContextManager[None]:
        """Block until a shared lock is held; released on exit.

        ``on_wait`` is called once, before blocking, when the lock is not free at once.
        """
        return self._hold(fcntl.LOCK_SH, on_wait)

    def exclusive(self) -> contextlib.AbstractContextManager[None]:
        """Block until the exclusive lock is held; released on exit."""
        return self._hold(fcntl.LOCK_EX)

    def try_exclusive(self) -> bool:
        """Take the exclusive lock if free, without blocking; call ``release()`` after ``True``."""
        if self._held is not None:
            return True
        fd = _open(self._path)
        if _try_flock(fd, fcntl.LOCK_EX):
            self._held = fd
            return True
        os.close(fd)
        return False

    def release(self) -> None:
        """Release a lock taken by ``try_exclusive()``; harmless when none is held."""
        if self._held is not None:
            os.close(self._held)
            self._held = None


class RunLock:
    """The run lock: one run at a time, holding the run's id for the deferral notice.

    Use ``acquire(run_id)`` / ``release()``, or ``with RunLock(dir, run_id):``.
    """

    def __init__(self, bootstrap_dir: Path, run_id: str | None = None) -> None:
        self._path = bootstrap_dir / _RUN_LOCK_FILENAME
        self._run_id = run_id
        self._held: int | None = None

    def _read_id(self, fd: int) -> str:
        """The id in the file; only call when the lock is known to be held by someone."""
        text = os.pread(fd, 4096, 0).decode(errors="replace").strip()
        return text or UNKNOWN_HOLDER

    def acquire(self, run_id: str) -> None:
        """Take the lock and record ``run_id``; raise if another run holds it.

        The flock is retried for ``_ACQUIRE_PATIENCE`` seconds before refusing, because
        ``holder()`` probes by briefly taking the lock itself and must not cause a refusal.
        """
        if self._held is not None:
            raise InstallationError("This RunLock already holds the run lock.")
        fd = _open(self._path)
        deadline = time.monotonic() + _ACQUIRE_PATIENCE
        while not _try_flock(fd, fcntl.LOCK_EX):
            if time.monotonic() >= deadline:
                holder = self._read_id(fd)
                os.close(fd)
                raise RunInProgressError(
                    f"Run {holder} is in progress; wait for it to finish before starting another."
                )
            time.sleep(_ACQUIRE_POLL)
        # Never truncate before the lock is ours (a refused attempt leaves the id intact),
        # and write before shortening so a reader never sees an empty file under the lock.
        data = run_id.encode()
        os.pwrite(fd, data, 0)
        os.ftruncate(fd, len(data))
        self._held = fd

    def release(self) -> None:
        """Release the lock; harmless when not held. The id stays, but is ignored unlocked."""
        if self._held is not None:
            os.close(self._held)
            self._held = None

    def holder(self) -> str | None:
        """The id of the run holding the lock; ``None`` only when no run holds it.

        A leftover id from a dead run does not count: the lock is probed first. A lock held
        with no id readable yet reports ``UNKNOWN_HOLDER``.
        """
        if not self._path.exists():
            return None
        fd = _open(self._path)
        try:
            if _try_flock(fd, fcntl.LOCK_EX):
                return None
            return self._read_id(fd)
        finally:
            os.close(fd)

    def __enter__(self) -> RunLock:
        if self._run_id is None:
            raise InstallationError("RunLock needs a run id to be used as a context manager.")
        self.acquire(self._run_id)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
