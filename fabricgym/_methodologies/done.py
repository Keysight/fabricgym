"""Which of an experiment's steps the results store already satisfies
(docs/site/contributing/design/experiments.md#done)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fabricgym._methodologies.record import LoadedExperiment
from fabricgym._methodologies.values import (
    EXPERIMENT_TAG,
    METHODOLOGY_TAG,
    Done,
    DoneRun,
    Next,
    Step,
)
from fabricgym._reporting.workspace import catalog

logger = logging.getLogger(__name__)


def results_root() -> Path:
    """The standard results root, whose ``runs/`` ``trials.FileSystemRepository()`` and
    ``fabricgym run`` write to (FABRICGYM_RESULTS_ROOT, else the setting or default)."""
    from fabricgym._results.manager import ResultManager

    return Path(ResultManager().results_root)


def _entries(root: Path) -> list[catalog.RunEntry]:
    base = root / "runs"
    return catalog.scan(base) if base.is_dir() else []


def finished_ids(root: Path) -> set[str]:
    return {e.run_id for e in _entries(root) if e.state == "finished"}


def _reads(loaded: LoadedExperiment, manifest: Mapping[str, Any]):
    exp = loaded.methodology
    return exp.run_key(manifest), exp.slot(manifest)


def _wrong_tag(loaded: LoadedExperiment, manifest: Mapping[str, Any]) -> str | None:
    """Which of the experiment's two tags the run does not carry, as a message, or None."""
    tags = manifest.get("tags") or {}
    if tags.get(EXPERIMENT_TAG) != loaded.name:
        return f"its experiment tag is {tags.get(EXPERIMENT_TAG)!r}, not {loaded.name!r}"
    if tags.get(METHODOLOGY_TAG) != loaded.methodology.id:
        return (
            f"its methodology tag is {tags.get(METHODOLOGY_TAG)!r}, not {loaded.methodology.id!r}"
        )
    return None


def scan_done(loaded: LoadedExperiment, root: Path, key: str) -> Done:
    """The experiment's finished runs under ``key``, the comparability key of its resolved params."""
    by_slot: dict[str, list[DoneRun]] = {}
    for entry in sorted(_entries(root), key=lambda e: e.run_id):  # oldest first
        if entry.state != "finished" or entry.manifest is None:
            continue
        manifest = entry.manifest
        if _wrong_tag(loaded, manifest) is not None:
            continue
        try:
            run_key, slot = _reads(loaded, manifest)
        except Exception as exc:  # noqa: BLE001 - one unreadable run must not stop the experiment
            logger.warning(
                "methodology %s could not read run %s: %s", loaded.methodology.id, entry.run_id, exc
            )
            continue
        if run_key != key or slot is None:
            continue
        by_slot.setdefault(slot.id, []).append(DoneRun(entry.run_id, entry.path, manifest))
    return Done(by_slot)


def match(nxt: Next, done: Done) -> list[tuple[Step, DoneRun | None]]:
    left = {slot: list(done[slot]) for slot in done.slots()}
    rows: list[tuple[Step, DoneRun | None]] = []
    for step in nxt.steps:
        pool = left.get(step.slot.id) or []
        rows.append((step, pool.pop(0) if pool else None))
    return rows


def read_back(
    loaded: LoadedExperiment, manifest: Mapping[str, Any], step: Step, key: str
) -> str | None:
    """Why a run a step just made does not count for it, or None when it does."""
    if (wrong := _wrong_tag(loaded, manifest)) is not None:
        return wrong
    try:
        run_key, slot = _reads(loaded, manifest)
    except Exception as exc:  # noqa: BLE001
        return f"the methodology could not read it back: {exc}"
    if run_key != key:
        return f"it reads back with key {run_key!r}, not the experiment's {key!r}"
    if slot is None or slot.id != step.slot.id:
        return f"it reads back as slot {slot.id if slot else None!r}, not {step.slot.id!r}"
    return None
