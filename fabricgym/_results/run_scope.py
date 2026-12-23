"""Per-run filesystem lifecycle as a context manager.

`RunScope` owns the on-disk directory for a single run. Enter creates the
directory and a sidecar marker file containing the owning process's PID.
Exit decides what to do with the directory based on whether the run
committed (i.e. wrote a valid manifest.json):

  - committed:        keep dir, remove marker
  - empty:            rmdir, remove marker
  - content, no manifest: os.rename dir to <debug_root>/<run_id>/, remove marker

The marker file lets a future `ResultManager.create_run` finish cleanup
that this exit skipped (process killed before __exit__ ran). The owning
PID lets the sweep distinguish a genuine crashed orphan (PID dead) from
a concurrently-running scope (PID alive) — the sweep skips live owners
so two parallel `fabricgym run` invocations don't clobber each other.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Optional, Type


@dataclass
class RunScope:
    """Filesystem lifecycle for a single run directory."""

    run_dir: Path
    marker_path: Path
    debug_root: Path

    @property
    def manifest_path(self) -> Path:
        return self.run_dir / "manifest.json"

    def __enter__(self) -> "RunScope":
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.marker_path.parent.mkdir(parents=True, exist_ok=True)
        self.marker_path.write_text(f"{os.getpid()}\n")
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc_val: Optional[BaseException],
        exc_tb: Optional[TracebackType],
    ) -> None:
        try:
            self._finalize()
        finally:
            self._remove_marker()
        # Do not suppress the exception.
        return None

    def _finalize(self) -> None:
        if not self.run_dir.exists():
            return
        if _is_valid_manifest(self.manifest_path):
            return
        if not any(self.run_dir.iterdir()):
            self.run_dir.rmdir()
            return
        # Has content but no valid manifest — preserve for debug.
        self.debug_root.mkdir(parents=True, exist_ok=True)
        dest = self.debug_root / self.run_dir.name
        # If a previous crash already moved a same-named dir here, append
        # a numeric suffix rather than clobbering.
        dest = _unique_path(dest)
        src = self.run_dir
        os.rename(src, dest)
        # Include the source path so callers / log scrapers can reconcile
        # any prior path references that pointed at <results>/runs/<id>/...
        # — those file references move with the rename, but log lines that
        # already mentioned them are now stale.
        print(
            f"Crash artifacts moved: {src} → {dest} (manifest never written)",
            file=sys.stderr,
        )

    def _remove_marker(self) -> None:
        try:
            self.marker_path.unlink()
        except FileNotFoundError:
            pass


def _is_valid_manifest(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            json.load(f)
        return True
    except (json.JSONDecodeError, OSError):
        return False


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    n = 1
    while True:
        candidate = path.with_name(f"{path.name}.{n}")
        if not candidate.exists():
            return candidate
        n += 1


def _marker_owned_by_current_process(marker_path: Path) -> bool:
    """Return True if the marker file names *this* process as the owner.

    Lets run-directory allocation tell our own ``RunScope``'s directory —
    which it must reuse, per ``ResultManager.run_scope``'s contract — apart
    from any other directory occupying the same second, which it must not
    touch. A PID cannot be forged by another process, so this is a safe
    ownership test where an "is it free?" check would race.

    Deliberately stricter than ``_marker_owner_alive``: anything we cannot
    positively attribute to this PID counts as somebody else's, so an
    unreadable or malformed marker makes the caller choose a different
    directory rather than risk overwriting a live run.
    """
    try:
        content = marker_path.read_text().strip()
    except OSError:
        return False
    try:
        return int(content) == os.getpid()
    except ValueError:
        return False


def _marker_owner_alive(marker_path: Path) -> bool:
    """Return True if the marker file names a still-living process.

    The marker contents are the owning process's PID (written by
    ``RunScope.__enter__``). A live PID means the run is still in
    progress in another process and the sweep must leave it alone.

    Conservative on errors: if we cannot determine ownership (file
    unreadable, empty, or malformed) we report alive so the sweep
    skips. A forgotten/corrupt marker lingers — annoying but safe.
    A wrong "dead" verdict would silently relocate a real run's
    artifacts to ``results/debug/``, which is the failure we are
    explicitly avoiding.
    """
    try:
        content = marker_path.read_text().strip()
    except OSError:
        return True
    if not content:
        return True
    try:
        pid = int(content)
    except ValueError:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # PID exists but owned by another user — still alive.
        return True
    except OSError:
        return True
    return True


def run_marker_is_stale(marker: str) -> bool:
    """True when the container labelled with run ``marker`` belongs to a run that ended.

    The run is over when its in-progress marker is gone or names a dead
    process. Same rule as the run-directory sweep: anything unreadable, empty
    or malformed counts as alive, so the container stays. An empty ``marker``
    (no run label) is never stale: there is no run to have ended.

    Only a definite "no such file" means gone. ``Path.exists()`` cannot be
    used: for a marker this user may not stat (another user's run), older
    Pythons raise and newer ones answer False, which would remove a live
    container. Any other ``OSError`` therefore counts as alive.

    Shared by the OTel collector's stale sweep and the managed gNMI
    collector's slot check.
    """
    if not marker:
        return False
    try:
        os.stat(marker)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return not _marker_owner_alive(Path(marker))
