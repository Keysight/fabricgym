"""Shared helpers for the `lab_status` tests."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from fabricgym._application.lab_status import LabStatus, PipelineStatus, Step, WorkloadFit
from fabricgym._application.lab_status import lab_status as _lab_status
from fabricgym._cli._installation_description import described_kinds


def current(_path: Path) -> Mapping[str, Any]:
    """A build-status stub: every bound file is what `build` would write."""
    return {"status": "current", "reason": None}


def lab_status(
    lab: Path,
    *,
    bound_status: Callable[[Path], Mapping[str, Any]] = current,
    results_root: Path | None = None,
) -> LabStatus:
    """`lab_status` with the description's kinds, as the CLI passes them."""
    return _lab_status(
        lab, kinds=described_kinds(), bound_status=bound_status, results_root=results_root
    )


def need(status: LabStatus, **match: str):
    """The one need (across pipelines) whose fields equal ``match``."""
    found = [
        n
        for p in status.pipelines
        for n in p.needs
        if all(getattr(n, k) == v for k, v in match.items())
    ]
    assert len(found) == 1, (match, [p.needs for p in status.pipelines])
    return found[0]


def step(pipeline: PipelineStatus, step_id: str) -> Step:
    return next(s for s in pipeline.steps if s.id == step_id)


def fits(lab: Path) -> set[str]:
    return {f.workload for p in lab_status(lab).pipelines for f in p.first_test}


def fit(status: LabStatus, workload: str) -> WorkloadFit:
    return next(f for p in status.pipelines for f in p.first_test if f.workload == workload)


def tree_snapshot(root: Path) -> dict[str, tuple[int, bytes]]:
    return {
        p.relative_to(root).as_posix(): (p.stat().st_mtime_ns, p.read_bytes())
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }
