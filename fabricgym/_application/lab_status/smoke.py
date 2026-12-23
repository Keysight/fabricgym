"""A pipeline's smoke run: its newest ``smoke=true`` run, matched by topology source.

A run belongs to a pipeline when the ``topology.source`` its manifest records
names this lab and the pipeline's deployed file (on containerlab, its bound
file or the deployed file made from it), not by the topology's name, which two
labs can share. Only manifests are read, through the reader ``fabricgym results
list`` uses; no run artifact is loaded.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fabricgym._domain.workloads.registry import TrafficVerdict, WorkloadRegistry
from fabricgym._domain.workloads.traffic import traffic_flowed

from .models import SmokeStatus
from .references import safe_error


def _verdict(
    manifest: Mapping[str, Any], workload: str, registry: WorkloadRegistry
) -> TrafficVerdict:
    metrics = manifest.get("metrics")
    metrics = metrics if isinstance(metrics, Mapping) else {}
    raw = metrics.get("raw_metrics")
    # A single run's bandwidth and byte counts sit under raw_metrics.
    flat = {**(raw if isinstance(raw, Mapping) else {}), **metrics}
    try:
        check = registry.get(workload).traffic_check or traffic_flowed
    except (KeyError, ValueError):  # a workload no longer installed, or ambiguous
        check = traffic_flowed
    try:
        return check(flat)
    except Exception as exc:  # a plugin's check is its own code
        return TrafficVerdict(False, f"the workload's traffic check failed: {safe_error(exc)}")


def _status(
    manifest: Mapping[str, Any],
    current: str | None,
    compare_deploy: bool,
    registry: WorkloadRegistry,
) -> SmokeStatus:
    tags = manifest.get("tags") or {}
    workload = str(tags.get("workload", ""))
    validation = manifest.get("validation")
    completed = not (isinstance(validation, Mapping) and validation.get("status") == "INVALID")
    if completed:
        verdict = _verdict(manifest, workload, registry)
        traffic, reason = verdict.flowed, verdict.reason
    else:
        traffic, reason = False, "the run recorded validation errors"
    source = manifest["topology"]["source"]
    result_id = manifest.get("id")
    return SmokeStatus(
        run_id=str(manifest.get("run_id", "")),
        result_id=result_id if isinstance(result_id, int) else None,
        workload=workload,
        completed=completed,
        traffic=traffic,
        reason=reason,
        current_deploy=not compare_deploy or source.get("deployed_at") == current,
        when=str(manifest.get("timestamp", "")),
    )


def smoke_status(
    results_root: Path | None,
    *,
    lab_dirs: set[str],
    paths: frozenset[str],
    deployed_at: str | None,
    compare_deploy: bool = True,
    registry: WorkloadRegistry,
) -> SmokeStatus | None:
    """The newest ``smoke=true`` run on one of ``paths`` in a lab in ``lab_dirs``, or None.

    ``paths`` are the files, relative to ``fabric/``, a run of this pipeline
    records: its deployed file (on containerlab, its bound file and any deployed
    file made from it); ``deployed_at`` is that deployed file's current
    ``deployed_at``. With ``compare_deploy`` false (a platform with no deploy
    step: the run deployed in-run, so its recorded ``deployed_at`` is its own)
    every matching run is on the current deploy. None for ``results_root`` reads nothing.
    """
    if results_root is None:
        return None
    from fabricgym._results.manager import ResultManager

    for run in ResultManager(results_root).list_runs():  # newest first
        manifest = run.load_manifest()
        if manifest is None:
            continue
        tags, topology = manifest.get("tags"), manifest.get("topology")
        source = topology.get("source") if isinstance(topology, Mapping) else None
        if (
            isinstance(tags, Mapping)
            and tags.get("smoke") is True
            and isinstance(source, Mapping)
            and os.path.abspath(str(source.get("lab_dir", ""))) in lab_dirs
            and isinstance(source.get("path"), str)
            and source["path"] in paths
        ):
            return _status(manifest, deployed_at, compare_deploy, registry)
    return None
