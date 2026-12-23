"""RuntimeContext — shared runtime resources passed to workload runner factories.

Each WorkloadDefinition.runner_factory accepts a single RuntimeContext
argument. The factory uses only the fields it needs; unused fields are
ignored. This standardizes the plugin-factory contract so the CLI (and
any other dispatcher) can instantiate any registered workload runner
without knowing per-workload kwargs.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.otel import OtelRun
    from fabricgym._domain.workloads.progress import ProgressEvent


def ignore_cancel_hook(_hook: Callable[[str], None]) -> None:
    """``RuntimeContext.on_cancel`` for a run with no impairments: never calls the hook."""


@dataclass(frozen=True)
class RuntimeContext:
    """Runtime resources available to a workload runner.

    Plugins use what they need; ignore the rest. New shared resources go
    here as new optional fields with sensible defaults so plugins that
    don't care about them don't have to update.

    Since: v1.0.0
    """

    credential_store: "CredentialStore | None" = None
    """Credentials for reaching the run's hosts and devices (SSH, device
    APIs), resolved from the deployed topology or the CLI's
    ``--credentials`` override. None when the caller supplied none; a
    runner that must log in should raise a clear error then."""
    save_process_logs: bool = False
    """Whether the operator asked for per-process stdout/stderr to be kept
    (the CLI's ``--save-process-logs``). A runner that honours it returns
    the captured output as ``WorkloadResult.process_logs``; runners that
    capture nothing ignore it."""
    artifacts_dir: Path | None = None
    """Per-run artifacts directory: ``<results_base>/<run_id>/artifacts/``.

    Created by the CLI inside a ``RunScope`` (see ``ResultManager.run_scope``)
    before ``runner_factory`` is called. Plugins that produce side-artifacts
    (e.g. a traffic generator's per-queue-pair/per-port CSVs) write
    directly to this path — no
    mkdir required on the plugin side.

    The CLI removes the directory after the run if no plugin wrote anything
    to it. If the run itself fails before committing a manifest, the
    surrounding ``RunScope`` moves the parent run dir to ``results/debug/``.

    None when the runner is invoked outside the standard CLI orchestration
    (e.g. programmatic use, tests). Plugins that depend on artifacts_dir for
    a feature (like ``save_artifacts=True``) should raise a clear error when
    it's None.

    The contract: ``artifacts_dir`` is the **shared** namespace between
    the plugin (producer) and fabricgym's viz/reporting layer (consumer).
    Filenames and schemas here matter to downstream consumers. For
    plugin-private debug / provenance / audit files that fabricgym core
    doesn't read, use ``plugin_dir`` instead."""

    plugin_dir: Path | None = None
    """Per-run plugin-private directory:
    ``<results_base>/<run_id>/plugins/<qualified_name>/``.

    Filesystem-natural namespace for plugin-specific files that fabricgym
    core does not consume: provenance dumps (e.g. the resolved request the
    workload sent to its traffic-generator software), debug snapshots, plugin-internal logs. The CLI computes the
    path from the workload's ``WorkloadDefinition.qualified_name`` so the
    plugin can't drift from its declared identity.

    Created by the CLI before ``runner_factory`` runs; removed (along with
    the empty ``plugins/`` parent) after the run if nothing was written.

    None when the runner is invoked outside the standard CLI orchestration."""

    progress: Callable[["ProgressEvent"], None] = field(default=lambda _e: None)
    """Workload progress hook.

    Plugins emit ``ProgressEvent`` instances via this callable to surface
    in-flight progress (e.g. ``ctx.progress(ProgressEvent.of(("iter", 7, 20)))``).
    The CLI overrides this with the active ``ProgressBroker.emit``; the
    default no-op lets plugins that don't care ignore the hook entirely,
    and lets tests construct ``RuntimeContext`` without wiring a broker."""

    otel: "OtelRun | None" = None
    """This run's OTLP collector (https://keysight.github.io/fabricgym/contributing/design/otel-collection.html#seam).

    Point OTLP producers at ``otel.endpoint``; read results with
    ``otel.sync()`` then ``otel.read(table)``. Set by the CLI for every run and by
    ``run_trials(otel=True)``; None otherwise. Plugins that need it should
    raise a clear error when it's None."""

    on_cancel: Callable[[Callable[[str], None]], None] = ignore_cancel_hook
    """Register a hook that stops the workload early.

    A runner that can stop mid-flight calls ``ctx.on_cancel(hook)`` once.
    When a triggered impairment fails to fire, the run will fail at the end
    whatever the workload does, so the impairment session calls
    ``hook(reason)`` once, ``reason`` being the impairment's error. The hook
    runs on the impairments' thread: it must only signal the workload (set an
    event, signal a child process) and return. The runner then stops and
    raises any ``Exception``; the run fails with the impairment's error,
    chained from the runner's. Set by the CLI and by ``run_trials`` when the
    run has impairments; the default accepts the hook and never calls it.
    Design: https://keysight.github.io/fabricgym/contributing/design/impairments.html#failures"""

    run_id: str | None = None
    """This run's id, which is also the run directory's name when the run has one. Set by the
    CLI and by ``run_trials``; None otherwise. A workload that labels data
    outside FabricGym with the run (a test-case name it sends with its own telemetry, say) reads it
    here and should raise a clear error when it is None."""
