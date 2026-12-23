"""
Process log capture for workload execution.

Captures per-rank stdout/stderr during workload runs for post-hoc debugging.
"""

from dataclasses import dataclass, field
from typing import Any, Optional

from fabricgym._domain.results import WorkloadMetrics


@dataclass(frozen=True)
class ProcessLog:
    """Captured stdout/stderr from a single workload process."""

    rank_id: int
    rank_name: str
    message_size_mb: float
    repetition: int
    stdout: str
    stderr: str


@dataclass
class WorkloadResult:
    """Workload metrics bundled with optional process logs and raw metrics data.

    What a [`WorkloadRunner`][fabricgym.workloads.WorkloadRunner] returns
    when it has more than headline metrics to hand back; a runner with
    nothing else may return [`WorkloadMetrics`][fabricgym.workloads.WorkloadMetrics]
    alone. The orchestrator stores each part only when the run has a
    results directory: logs under ``logs/``, the dataframe as
    ``metrics.parquet``, and ``manifest_artifacts`` merged into the
    manifest. A callback trial may also return one (see
    [`trials.run`][fabricgym.trials.run]).

    Since: v1.0.0
    """

    metrics: WorkloadMetrics
    """The run's headline metrics, stored as ``RunResults.metrics``."""
    process_logs: list[ProcessLog] = field(default_factory=list)
    """Captured stdout/stderr per process, one entry per rank, message size
    and repetition. Each is written to ``logs/rank<id>-<name>_msg<size>mb_rep<n>.log``
    in the run directory. Runners fill it when ``RuntimeContext.save_process_logs``
    is set; empty otherwise."""
    metrics_dataframe: Optional[Any] = None
    """Raw per-sample metrics as a pandas DataFrame in long form, with a
    ``metric`` column naming each row's metric; written to
    ``metrics.parquet`` (categorical columns converted to strings). None
    when the runner has no raw data."""
    manifest_artifacts: dict[str, Any] = field(default_factory=dict)
    """Plugin-declared manifest entries merged into RunResults.artifacts.

    Plugins that follow the workloads seam convention put their block under
    ``{"plugins": {"<vendor.name>": {...}}}``. See
    https://keysight.github.io/fabricgym/seams/workloads.html#runner
    """
