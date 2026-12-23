"""
Results domain models - Run execution results and metrics.

Contains WorkloadMetrics and RunResults with automatic serialization
to manifest.json format.
"""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Import v3.0.0 schemas
from .schemas_v3 import (
    MANIFEST_SCHEMA_VERSION,
    ComparisonFingerprint,
    EnvironmentInfo,
    ManifestV3,
    MetricsV3,
    RunContext,
    SweepResult,
    SweepSummary,
)


class PluginArtifact(BaseModel):
    """One plugin-declared artifact as it lands in the manifest.

    The orchestrator builds these from the plugin's ``ArtifactSpec``
    declarations + the values the runner stashed on
    ``metrics.artifacts``, so each entry is self-describing — readers
    don't need to consult the plugin registry to render it.
    """

    value: str = Field(..., description="The artifact value (UUID, URL, path, etc.)")
    name: str = Field(..., description="Human-readable label for display")
    show_in_results_show: bool = Field(
        False,
        description="When True, `results show` renders this artifact as `<name>: <value>`.",
    )

    model_config = ConfigDict(frozen=True)


class WorkloadMetrics(BaseModel):
    """
    Core metrics per RFC specification.

    Example:
        ```python
        from fabricgym.workloads import WorkloadMetrics

        metrics = WorkloadMetrics(
            jct_seconds=12.34,
            throughput_gbps=95.5,
            total_data_transferred_bytes=1_000_000_000,
            bandwidth_utilization_pct=95.5,
        )
        ```

    Since: v1.0.0
    """

    jct_seconds: float = Field(..., gt=0, description="Job Completion Time in seconds")

    throughput_gbps: Optional[float] = Field(
        None,
        ge=0,
        description="Average throughput in gigabits per second (exposed as effective_bandwidth_gbps)",
    )

    # RFC-compliant metrics (added Phase 1)
    total_data_transferred_bytes: Optional[int] = Field(
        None, ge=0, description="Total data transferred in bytes (RFC Section 4.1)"
    )

    bandwidth_utilization_pct: Optional[float] = Field(
        None,
        ge=0,
        description="Bandwidth utilization as percentage of measured bandwidth (RFC Section 4.3). "
        "Can exceed 100% when aggregate workload throughput surpasses single-flow measurement.",
    )

    retransmits: Optional[int] = Field(
        None, ge=0, description="Number of TCP retransmissions (if applicable)"
    )

    fct_samples: list[float] = Field(
        default_factory=list, description="Flow Completion Times for individual flows"
    )

    # v3.0.0: Per-message-size sweep results
    sweep_results: list[dict] = Field(
        default_factory=list, description="Per-message-size results (v3.0.0)"
    )

    # Plugin-emitted artifact values keyed by the *local* (unqualified)
    # slug declared on the plugin's ``WorkloadDefinition.artifacts``.
    # The orchestrator looks each entry up against the workload's
    # declared ``ArtifactSpec`` list, qualifies the slug with the
    # plugin's ``vendor.name``, attaches metadata (label, show flag),
    # and writes it into ``RunResults.plugin_artifacts``.
    # Entries the plugin emits without a matching spec are dropped with
    # a warning — the contract is "declare what you emit".
    artifacts: dict[str, str] = Field(
        default_factory=dict,
        description="Plugin-emitted artifact values keyed by local slug. "
        "Promoted into RunResults.plugin_artifacts by the orchestrator.",
    )

    model_config = ConfigDict(frozen=True)  # Immutable after creation


class RunResults(BaseModel):
    """
    Complete results of one run's execution.

    Replaces manual JSON/CSV manipulation from Ansible report role.
    Provides automatic serialization to manifest.json (v3.0.0 format).

    Example:
        >>> results = RunResults(
        ...     run_id="2025-12-18T10-30-45",
        ...     run_name="baseline",
        ...     metrics=WorkloadMetrics(...),
        ...     start_time=datetime.utcnow(),
        ...     end_time=datetime.utcnow()
        ... )
        >>> manifest_dict = results.to_manifest()
    """

    id: int = Field(
        ..., gt=0, description="Stable sequential ID (persists even if earlier runs deleted)"
    )

    run_id: str = Field(..., description="Unique run identifier (timestamp)")

    run_name: str = Field(..., description="Run name")

    metrics: WorkloadMetrics = Field(..., description="Core workload metrics")

    start_time: datetime = Field(..., description="Workload execution start time")

    end_time: datetime = Field(..., description="Workload execution end time")

    duration_seconds: Optional[float] = Field(None, ge=0, description="Total execution duration")

    # Artifacts (file paths relative to run directory)
    artifacts: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Generated artifact references. Flat entries (e.g. 'process_logs': 'logs/') "
            "are paths relative to the run dir. Nested entries under 'plugins' "
            "({'plugins': {'<vendor.name>': {'schema_version': str, 'trials': [...]}}}) "
            "are plugin-declared blocks; each trial dict carries 'tag' and 'files'."
        ),
    )

    # Plugin-declared artifacts keyed by *qualified* slug
    # (``vendor.name.local_slug``). Each entry carries the value plus
    # the spec metadata so the manifest is self-describing — readers
    # like ``results show`` render straight from this block, no plugin
    # discovery required at read time.
    plugin_artifacts: dict[str, "PluginArtifact"] = Field(
        default_factory=dict,
        description="Plugin-declared artifacts with embedded spec metadata, "
        "keyed by fully-qualified slug (vendor.name.local_slug).",
    )

    # Validation status
    validation_status: str = Field(
        "VALID", pattern=r"^(VALID|INVALID|SKIPPED)$", description="Schema validation status"
    )

    validation_errors: list[str] = Field(
        default_factory=list, description="Schema validation errors (if any)"
    )

    # Metadata and tags
    tags: dict[str, Any] = Field(
        default_factory=dict,
        description="User-defined tags for filtering and comparison (categorical attributes)",
    )

    workload_params: dict[str, Any] = Field(
        default_factory=dict,
        description="Workload-specific parameters (performance/config specifics)",
    )

    # Provenance
    git_sha: Optional[str] = Field(None, description="Git commit SHA")

    schema_version: str = Field(MANIFEST_SCHEMA_VERSION, description="Manifest schema version")

    # v3.0.0 fields
    environment: Optional[EnvironmentInfo] = Field(
        None, description="Environment information (auto-captured if not provided)"
    )

    context: Optional[RunContext] = Field(None, description="Run context and metadata")

    sweep_results: list[dict] = Field(
        default_factory=list, description="Per-message-size sweep results"
    )

    comparison_fingerprint: Optional[ComparisonFingerprint] = Field(
        None, description="Fingerprint for cross-run comparisons (auto-generated if not provided)"
    )

    # Topology metadata
    topology_info: dict[str, Any] = Field(
        default_factory=dict, description="Topology metadata (name, type, bandwidth, etc.)"
    )

    # Telemetry export outcome. None when telemetry was disabled (export never
    # attempted); "success" when timeseries.parquet was written; "none" when no
    # started source has a Prometheus catalog (nothing to export, not a
    # failure); "failed: <reason>" when Phase 8 raised. Surfaced in the manifest so users see why a run has
    # no timeseries instead of having to dig through structlog output.
    telemetry_export_status: Optional[str] = Field(
        None, description="Outcome of the post-workload Prometheus export step"
    )

    # Per-run OTLP collector outcome (docs/site/contributing/design/otel-collection.md#loss).
    # None when the run had no collector.
    telemetry_otel: Optional[dict[str, Any]] = Field(
        None, description="Per-run OTLP collector outcome"
    )

    # The telemetry verdict: {"status": "ok" | "failed", "expected", "recorded",
    # "workload_recorded"}, plus "stopped_mid_run" (nodes that recorded but were
    # not fresh at the end) and "error" when what was recorded could not be
    # read back, or {"status": "disabled"} for a run with telemetry
    # off. None only on results that never ran through the orchestrator.
    telemetry: Optional[dict[str, Any]] = Field(
        None, description="What the run was expected to record, and what it recorded"
    )

    # Owner (distribution name, or None when unknown) of each plugin namespace
    # present in the run. None means "not recorded" (older runs); {} means
    # "recorded, no plugin data".
    plugin_owners: Optional[dict[str, Optional[str]]] = Field(
        None, description="Owner of each plugin namespace in the run"
    )

    # Non-fatal problems recorded during the run (e.g. an external OTLP sink
    # failing mid-run). Emitted in the manifest only when non-empty.
    warnings: list[str] = Field(default_factory=list, description="Non-fatal run warnings")

    @model_validator(mode="after")
    def compute_defaults(self) -> "RunResults":
        """Auto-compute defaults: duration, environment, fingerprint, sweep_results."""
        # Duration
        if self.duration_seconds is None:
            if self.start_time and self.end_time:
                self.duration_seconds = (self.end_time - self.start_time).total_seconds()

        # Copy sweep_results from metrics if not already set
        if not self.sweep_results and self.metrics.sweep_results:
            self.sweep_results = self.metrics.sweep_results

        # Environment: no auto-capture here (A3 — domain must not shell out).
        # Orchestrator injects a pre-captured EnvironmentInfo via
        # `fabricgym._infrastructure.environment.capture_environment()`.
        # When env is None, `to_manifest()` already emits an empty dict.

        # Context (create empty if not provided)
        if self.context is None:
            self.context = RunContext()

        # Comparison fingerprint
        if self.comparison_fingerprint is None:
            # Where the run's file lives and when it was deployed say nothing about the
            # fabric, so a redeploy of the same topology stays comparable.
            comparable = {k: v for k, v in self.topology_info.items() if k != "source"}
            topology_str = json.dumps(comparable, sort_keys=True)
            topology_hash = hashlib.sha256(topology_str.encode()).hexdigest()[:16]

            workload_str = json.dumps(self.workload_params, sort_keys=True)
            workload_hash = hashlib.sha256(workload_str.encode()).hexdigest()[:16]

            config_str = json.dumps({**self.tags, **self.workload_params}, sort_keys=True)
            config_hash = hashlib.sha256(config_str.encode()).hexdigest()[:16]

            self.comparison_fingerprint = ComparisonFingerprint(
                topology_hash=topology_hash,
                workload_hash=workload_hash,
                config_hash=config_hash,
                baseline_compatible=True,
            )

        return self

    def to_manifest(self, telemetry_timing: Optional[dict] = None) -> dict:
        """
        Convert to manifest.json v3.0.0 format.

        Args:
            telemetry_timing: Optional Prometheus timing data

        Returns:
            Dictionary in v3.0.0 format with sweep aggregations
        """
        # Build MetricsV3 structure
        is_sweep = len(self.sweep_results) > 0

        if is_sweep:
            # Calculate sweep summary from sweep_results
            sweep_summary = SweepSummary.from_sweep_results(self.sweep_results)

            metrics_v3 = MetricsV3(
                type="sweep",
                sweep_dimension="message_size",
                sweep_summary=sweep_summary,
                sweep_results=cast(list[SweepResult], self.sweep_results),
                fct_samples=self.metrics.fct_samples,
                raw_metrics={
                    "jct_seconds": self.metrics.jct_seconds,
                    "throughput_gbps": self.metrics.throughput_gbps,  # DEPRECATED: Use effective_bandwidth_gbps
                    # RFC-compliant metrics
                    "effective_bandwidth_gbps": self.metrics.throughput_gbps,  # RFC Section 4.2
                    "total_data_transferred_bytes": self.metrics.total_data_transferred_bytes,
                    "bandwidth_utilization_pct": self.metrics.bandwidth_utilization_pct,
                },
            )
        else:
            # Single run (no sweep)
            metrics_v3 = MetricsV3(
                type="single",
                sweep_dimension=None,
                sweep_summary=None,
                sweep_results=[],
                fct_samples=self.metrics.fct_samples,
                raw_metrics={
                    "jct_seconds": self.metrics.jct_seconds,
                    "throughput_gbps": self.metrics.throughput_gbps,  # DEPRECATED: Use effective_bandwidth_gbps
                    # RFC-compliant metrics
                    "effective_bandwidth_gbps": self.metrics.throughput_gbps,  # RFC Section 4.2
                    "total_data_transferred_bytes": self.metrics.total_data_transferred_bytes,
                    "bandwidth_utilization_pct": self.metrics.bandwidth_utilization_pct,
                },
            )

        # The `experiment` tag is the operator's experiment name, stamped by
        # `fabricgym experiment run`; nothing here derives one.
        emitted_tags = dict(self.tags)

        # Build v3.0.0 manifest
        manifest: dict[str, Any] = {
            "schema_version": self.schema_version,
            "id": self.id,
            "run_id": self.run_id,
            "run_name": self.run_name,
            "timestamp": self.start_time.isoformat(),
            "git_sha": self.git_sha,
            # v3.0.0 fields
            "environment": self.environment.model_dump() if self.environment else {},
            "context": self.context.model_dump() if self.context else {},
            "metrics": metrics_v3.model_dump(),
            "comparison_fingerprint": self.comparison_fingerprint.model_dump()
            if self.comparison_fingerprint
            else {},
            # Existing fields
            "tags": emitted_tags,
            "topology": self.topology_info,
            "workload": self.workload_params,
            "artifacts": self.artifacts,
            "plugin_artifacts": {k: v.model_dump() for k, v in self.plugin_artifacts.items()},
            "telemetry_timing": telemetry_timing,
            # Additional metadata
            "timing": {
                "start_time": self.start_time.isoformat(),
                "end_time": self.end_time.isoformat(),
                "duration_seconds": self.duration_seconds,
            },
            "validation": {"status": self.validation_status, "errors": self.validation_errors},
        }

        # Emit telemetry_export_status only when set — absence means "no export
        # was attempted" (telemetry disabled), which is meaningfully different
        # from "status unknown".
        if self.telemetry_export_status is not None:
            manifest["telemetry_export_status"] = self.telemetry_export_status
        if self.telemetry_otel is not None:
            manifest["telemetry_otel"] = self.telemetry_otel
        if self.telemetry is not None:
            manifest["telemetry"] = self.telemetry
        if self.plugin_owners is not None:
            manifest["plugin_owners"] = dict(self.plugin_owners)
        if self.warnings:
            manifest["warnings"] = list(self.warnings)

        # Validate before anything is written: a manifest that drifts from the
        # model fails here, not at a reader. The dict is returned as built, so
        # the written bytes do not depend on how the model would dump it.
        ManifestV3.model_validate(manifest)
        return manifest

    def save_to_directory(self, output_dir: Path, telemetry_timing: Optional[dict] = None) -> None:
        """
        Save results to directory (manifest.json only).

        Args:
            output_dir: Directory to save files to
            telemetry_timing: Optional Prometheus timing data
        """
        output_dir.mkdir(parents=True, exist_ok=True)

        # Write manifest.json using v3.0.0 format
        import json

        from fabricgym._utils.atomic import atomic_write_text

        manifest_path = output_dir / "manifest.json"
        manifest_dict = self.to_manifest(telemetry_timing=telemetry_timing)
        atomic_write_text(manifest_path, json.dumps(manifest_dict, indent=2))

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "run_id": "2025-12-18T10-30-45",
                "run_name": "baseline",
                "metrics": {
                    "jct_seconds": 12.34,
                    "throughput_gbps": 95.5,
                    "effective_bandwidth_gbps": 95.5,
                    "bandwidth_utilization_pct": 95.5,
                },
                "start_time": "2025-12-18T10:30:45.123Z",
                "end_time": "2025-12-18T10:31:00.456Z",
            }
        }
    )
