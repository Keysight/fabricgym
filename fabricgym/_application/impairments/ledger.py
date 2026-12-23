"""Per-fabric record of impairments currently applied, for crash recovery."""

from __future__ import annotations

import fcntl
import os
import socket
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Literal, Optional

import yaml

from fabricgym._utils.atomic import atomic_write_text

OwnerState = Literal["live", "dead", "other_host"]


def process_start(pid: int) -> Optional[str]:
    """The process's start time as ``ps`` reports it, or None if it isn't running."""
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = out.stdout.strip()
    return text or None


@dataclass(frozen=True)
class Owner:
    host: str
    pid: int
    process_start: str
    run_id: str

    @classmethod
    def current(cls, run_id: str) -> "Owner":
        pid = os.getpid()
        return cls(socket.gethostname(), pid, process_start(pid) or "", run_id)


def pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False  # os.kill(0 or negative) signals a process group, not a pid
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # e.g. EPERM: the process exists
    return True


def owner_state(
    owner: Owner,
    *,
    hostname: Optional[str] = None,
    start_of: Callable[[int], Optional[str]] = process_start,
    exists: Callable[[int], bool] = pid_exists,
) -> OwnerState:
    """Same-host liveness only: another host's owner is never assumed dead.

    An empty recorded ``process_start`` means ``ps`` failed when the entry was
    written, so the start time can't distinguish a recycled pid: treat the owner
    as live whenever the pid exists, so recovery never restores under a live run.
    Likewise a None *current* start time means either "not running" or "``ps``
    failed or timed out"; the pid check decides, so a transient ``ps`` failure
    never reads a live owner as dead.
    """
    if owner.host != (hostname or socket.gethostname()):
        return "other_host"
    current = start_of(owner.pid)
    if not owner.process_start:
        return "live" if current is not None or exists(owner.pid) else "dead"
    if current is None:
        return "live" if exists(owner.pid) else "dead"
    return "live" if current == owner.process_start else "dead"


class LedgerCorruptError(ValueError):
    """The ledger file exists but can't be parsed into entries.

    Since: v1.0.0
    """


@dataclass(frozen=True)
class LedgerEntry:
    name: str
    kind: str
    restore_spec: dict[str, Any]
    injected_ns: int
    owner: Owner

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "LedgerEntry":
        return cls(**{**d, "owner": Owner(**d["owner"])})


class Ledger:
    """``<fabric_dir>/impairments/<fabric_name>.yaml``; one writer at a time.

    Every read-modify-write (``add``/``remove``) holds an exclusive ``flock``
    on the sibling ``<fabric_name>.yaml.lock``, so concurrent runs on one fabric
    (two processes, or two threads) can't drop each other's entries. The write
    itself stays an atomic temp-file + ``os.replace``, so readers (``entries``)
    never need the lock: they see the old file or the new one, never a torn one.
    """

    def __init__(self, fabric_dir: Path, fabric_name: str) -> None:
        self.fabric_dir = fabric_dir
        self.fabric_name = fabric_name
        self.path = fabric_dir / "impairments" / f"{fabric_name}.yaml"
        self.lock_path = self.path.with_name(self.path.name + ".lock")

    def entries(self) -> list[LedgerEntry]:
        if not self.path.is_file():
            return []
        try:
            data = yaml.safe_load(self.path.read_text()) or {}
            return [LedgerEntry.from_dict(d) for d in data["entries"]] if data else []
        except (yaml.YAMLError, KeyError, TypeError, AttributeError, ValueError) as exc:
            raise LedgerCorruptError(
                f"impairment ledger {self.path} is corrupt ({type(exc).__name__}: {exc}); "
                f"fix or delete the file by hand once the fabric is restored"
            ) from exc

    def _ensure_dir(self) -> None:
        directory = self.path.parent
        if not directory.is_dir():
            directory.mkdir(parents=True, exist_ok=True)
            (directory / ".gitignore").write_text("*\n")

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Hold the exclusive cross-process lock for one read-modify-write.

        The lock file is deleted (under the lock) when the ledger empties, so a
        waiter may wake holding the lock on an unlinked inode while a newcomer
        locks a fresh file at the same path. Re-checking after ``flock`` that the
        path still names the locked inode, and retrying if not, keeps it one
        holder at a time.
        """
        self._ensure_dir()
        while True:
            fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    current = os.stat(self.lock_path)
                except FileNotFoundError:
                    current = None
                if current is not None and current.st_ino == os.fstat(fd).st_ino:
                    break
            except BaseException:
                os.close(fd)
                raise
            os.close(fd)  # the file we locked was unlinked by the last holder; retry
        try:
            yield
        finally:
            os.close(fd)  # releases the flock

    def _write(self, entries: list[LedgerEntry]) -> None:
        """Rewrite the ledger; the caller holds ``_locked()``."""
        if not entries:
            self.path.unlink(missing_ok=True)
            self.lock_path.unlink(missing_ok=True)  # safe under the lock: see _locked
            return
        try:
            atomic_write_text(
                self.path,
                yaml.safe_dump({"entries": [e.to_dict() for e in entries]}, sort_keys=False),
            )
        except BaseException:
            # atomic_write_text leaves its temp sibling behind when the final
            # rename fails; the previous ledger file is untouched either way.
            self.path.with_name(self.path.name + ".tmp").unlink(missing_ok=True)
            raise

    def add(self, entry: LedgerEntry) -> None:
        with self._locked():
            current = self.entries()
            if any(e.name == entry.name for e in current):
                raise ValueError(f"impairment '{entry.name}' is already in the ledger {self.path}")
            self._write([*current, entry])

    def remove(self, name: str) -> None:
        if not self.path.parent.is_dir():
            return  # no ledger directory, so no entry to remove; don't create one to lock
        with self._locked():
            self._write([e for e in self.entries() if e.name != name])
