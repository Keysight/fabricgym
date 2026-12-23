"""Builders for run directories, shared by the reporting and workspace tests."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from fabricgym.testing import (  # noqa: F401 - re-exported for the tests that import from here
    T0_NS,
    finished_run,
    write_gauge,
    write_logs,
    write_spans,
)


def live_run(base: Path, run_id: str, *, pid: int | None = None) -> Path:
    """A run in progress: an ``.in_progress`` marker naming a live PID, no manifest."""
    run_dir = base / run_id
    run_dir.mkdir(parents=True)
    (base / f".in_progress.{run_id}").write_text(str(pid if pid is not None else os.getpid()))
    return run_dir


def dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid
