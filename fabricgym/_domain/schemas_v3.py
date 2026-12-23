"""
Pydantic models for manifest schema v3.0.0.

Major changes from v2.0.0:
- Added EnvironmentInfo for reproducibility
- Added RunContext for metadata/notes
- Added SweepSummary for aggregated sweep statistics
- Added ComparisonFingerprint for cross-run comparison
"""

import statistics
from typing import Any, Literal, Optional, cast

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

MANIFEST_SCHEMA_VERSION = "0.20.0"
"""On-disk manifest format version.

Bumps ONLY when the manifest shape changes (new/removed/renamed
top-level fields, or shape changes within them). Cosmetic / CLI /
behavior bumps of fabricgym leave this constant alone.

Policy: when this constant *does* bump, it is set to the current
fabricgym package version. The two values share a numbering
namespace so a schema_version always names the fabricgym release
that introduced that shape — readers can do
``schema_version >= 0.7.0`` to test "produced by fabricgym 0.7.0+,
carries plugin_artifacts." The enforceable half of this policy
(``schema_version <= fabricgym __version__``) is asserted by a
unit test; the "only on format change" half is human convention.
"""


class PluginPackage(BaseModel):
    """An installed FabricGym plugin package, as recorded in ``environment.plugins``.

    A plugin package is an installed distribution, other than ``fabricgym``,
    that publishes an entry point in a ``fabricgym.*`` group. A run's manifest
    lists one per distribution, sorted by name.

    Since: v1.0.0
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(..., description="Distribution name")

    version: str = Field(..., description="Installed version")

    editable: bool = Field(..., description="Whether it runs from a working tree")

    namespace: str | None = Field(None, description="Namespace the package declares")


class EnvironmentInfo(BaseModel):
    """
    Environment information for reproducibility.
    """

    python_version: str = Field(..., description="Python version (e.g., '3.13.0')")

    fabricgym_version: str = Field(..., description="FabricGym version")

    docker_version: Optional[str] = Field(None, description="Docker version if available")

    containerlab_version: Optional[str] = Field(
        None, description="Containerlab version if available"
    )

    kernel_version: str = Field(..., description="OS kernel version")

    platform: str = Field(..., description="Platform/OS (e.g., 'Linux', 'Darwin')")

    plugins: list[PluginPackage] = Field(
        default_factory=list,
        description="Installed FabricGym plugin packages (name, version, editable)",
    )

    # Note: `capture_current` was removed in A3. The runtime-capture logic
    # (docker/containerlab subprocess probes) now lives in
    # `fabricgym._infrastructure.environment.capture_environment` — domain
    # must not shell out or carry environment side effects.


class TelemetryTiming(BaseModel):
    """
    Telemetry collection timing for Prometheus queries.

    Stores millisecond timestamps needed for querying time-series data
    from Prometheus and other telemetry systems.
    """

    prometheus_start_ms: Optional[int] = Field(
        None, description="Prometheus query start time (milliseconds since epoch)"
    )

    prometheus_stop_ms: Optional[int] = Field(
        None, description="Prometheus query stop time (milliseconds since epoch)"
    )

    prometheus_duration_ms: Optional[int] = Field(
        None, description="Duration of telemetry collection (milliseconds)"
    )

    prometheus_start_iso: Optional[str] = Field(
        None, description="Start time in ISO format (human readable)"
    )

    prometheus_stop_iso: Optional[str] = Field(
        None, description="Stop time in ISO format (human readable)"
    )


class RunContext(BaseModel):
    """
    Context and metadata about the run.
    """

    description: Optional[str] = Field(None, description="Human-readable description of this run")

    purpose: Optional[str] = Field(
        None, description="Purpose category (e.g., 'comparison-study', 'baseline', 'optimization')"
    )

    notes: Optional[str] = Field(None, description="Additional notes or observations")

    operator: Optional[str] = Field(None, description="Person or system that executed this run")

    related_runs: list[str] = Field(
        default_factory=list,
        description="Related run IDs (for multi-stage runs or comparisons)",
    )


class SweepSummary(BaseModel):
    """
    Aggregated statistics across ALL message sizes in a sweep.

    Answers: "How did this sweep perform overall?"
    """

    jct_mean: float = Field(..., gt=0, description="Mean JCT across all message sizes in sweep")

    jct_median: float = Field(..., gt=0, description="Median JCT across all message sizes")

    jct_p95: float = Field(..., gt=0, description="95th percentile JCT")

    jct_min: float = Field(..., gt=0, description="Minimum JCT across sweep")

    jct_max: float = Field(..., gt=0, description="Maximum JCT across sweep")

    throughput_mean_gbps: Optional[float] = Field(
        None, ge=0, description="Mean throughput across sweep"
    )

    bandwidth_utilization_mean_pct: Optional[float] = Field(
        None, ge=0, description="Mean bandwidth utilization across sweep"
    )

    @classmethod
    def from_sweep_results(cls, sweep_results: list[dict]) -> "SweepSummary":
        """
        Calculate sweep summary from individual sweep results.

        Args:
            sweep_results: List of per-message-size results

        Returns:
            SweepSummary with aggregated statistics
        """
        if not sweep_results:
            raise ValueError("Cannot create SweepSummary from empty sweep_results")

        # Extract metrics from each message size
        jcts = [r["jct_mean"] for r in sweep_results]

        # Calculate statistics. Use statistics.quantiles for a correctly
        # interpolated p95 — the previous `int(len * 0.95)` formula always
        # returned the max index for n <= 20 (audit B2).
        if len(jcts) >= 2:
            jct_p95 = statistics.quantiles(jcts, n=100, method="inclusive")[94]
        else:
            jct_p95 = jcts[0]

        # Calculate throughput and bandwidth utilization means
        throughputs = [
            r.get("throughput_gbps") for r in sweep_results if r.get("throughput_gbps") is not None
        ]
        utilizations = [
            r.get("bandwidth_utilization_pct")
            for r in sweep_results
            if r.get("bandwidth_utilization_pct") is not None
        ]

        return cls(
            jct_mean=statistics.mean(jcts),
            jct_median=statistics.median(jcts),
            jct_p95=jct_p95,
            jct_min=min(jcts),
            jct_max=max(jcts),
            throughput_mean_gbps=statistics.mean(cast(list[float], throughputs))
            if throughputs
            else None,
            bandwidth_utilization_mean_pct=statistics.mean(cast(list[float], utilizations))
            if utilizations
            else None,
        )


class SweepResult(BaseModel):
    """
    Results for a single message size within a sweep.

    One entry per message size tested.
    """

    message_size_mb: float = Field(..., gt=0, description="Message size in megabytes")

    repetitions: int = Field(..., gt=0, description="Number of repetitions at this message size")

    jct_mean: float = Field(..., gt=0, description="Mean JCT across repetitions")

    jct_min: float = Field(..., gt=0, description="Minimum JCT across repetitions")

    jct_max: float = Field(..., gt=0, description="Maximum JCT across repetitions")

    throughput_gbps: Optional[float] = Field(
        None,
        ge=0,
        description="Throughput for this message size (DEPRECATED: use effective_bandwidth_gbps)",
    )

    # RFC-compliant metrics (Phase 1)
    effective_bandwidth_gbps: Optional[float] = Field(
        None, ge=0, description="Effective bandwidth in Gb/s (RFC Section 4.2)"
    )

    total_data_transferred_bytes: Optional[int] = Field(
        None, ge=0, description="Total data transferred in bytes (RFC Section 4.1)"
    )

    bandwidth_utilization_pct: Optional[float] = Field(
        None, ge=0, description="Bandwidth utilization as percentage (RFC Section 4.3)"
    )

    # Statistical analysis fields (Phase 1 enhancements)
    jct_std: Optional[float] = Field(None, ge=0, description="Sample standard deviation of JCT")

    jct_cv_pct: Optional[float] = Field(
        None, ge=0, description="Coefficient of Variation as percentage"
    )

    ci_95_lower: Optional[float] = Field(
        None, description="Lower bound of 95% confidence interval for JCT mean"
    )

    ci_95_upper: Optional[float] = Field(
        None, description="Upper bound of 95% confidence interval for JCT mean"
    )

    passes_repeatability: Optional[bool] = Field(
        None, description="True if CV < 10% (acceptable reproducibility)"
    )

    jct_median: Optional[float] = Field(None, ge=0, description="Median JCT (robust to outliers)")

    outlier_count: Optional[int] = Field(None, ge=0, description="Number of IQR outliers detected")

    data_quality: Optional[str] = Field(
        None,
        pattern=r"^(OK|WARN)$",
        description="Data quality flag: OK if <= 20% outliers, WARN otherwise",
    )

    distribution_flag: Optional[str] = Field(
        None,
        pattern=r"^(NORMAL|NON_NORMAL|INSUFFICIENT_DATA)$",
        description="Distribution normality flag from Shapiro-Wilk test",
    )

    # Adaptive sampling fields
    sampling_mode: Optional[str] = Field(
        None,
        pattern=r"^(fixed|adaptive)$",
        description="Whether fixed or adaptive sampling was used",
    )

    # Per-rep raw JCT samples for box-plot / Q-Q diagnostic (followup #22).
    # Workload runners (the built-in and plugin workloads) populate this; the report's
    # box-plot and Q-Q diagnostic depend on it being present.
    jct_samples: list[float] = Field(
        default_factory=list,
        description="Raw per-repetition JCT samples for distribution plots",
    )


class MetricsV3(BaseModel):
    """
    Enhanced metrics structure for v3.0.0.

    Key improvements:
    - Explicit sweep vs single-run distinction
    - Sweep-level aggregations (sweep_summary)
    - Per-message-size details (sweep_results)
    """

    type: Literal["sweep", "single"] = Field(
        ..., description="Whether this is a sweep across message sizes or single run"
    )

    sweep_dimension: Optional[str] = Field(
        None, description="Dimension being swept (e.g., 'message_size', 'hosts')"
    )

    # NEW: Aggregated statistics across ALL message sizes
    sweep_summary: Optional[SweepSummary] = Field(
        None, description="Aggregated stats across all message sizes (sweep only)"
    )

    # EXISTING: One entry per message size
    sweep_results: list[SweepResult] = Field(
        default_factory=list, description="Per-message-size results (one array entry per size)"
    )

    # Flow completion times
    fct_samples: list[float] = Field(
        default_factory=list, description="Individual flow completion times"
    )

    # DEPRECATED: Legacy top-level metrics (for backward compat)
    raw_metrics: Optional[dict[str, Any]] = Field(
        None, description="DEPRECATED: Legacy top-level metrics"
    )

    @computed_field
    def is_sweep(self) -> bool:
        """Check if this is a sweep run."""
        return self.type == "sweep"


class ComparisonFingerprint(BaseModel):
    """
    Fingerprint for quick compatibility checks in comparisons.

    Enables efficient filtering of "comparable" runs.
    """

    topology_hash: str = Field(
        ..., description="Hash of topology configuration (e.g., 'clos-16h-v1')"
    )

    workload_hash: str = Field(
        ..., description="Hash of workload configuration (e.g., 'iperf3-pairs-v1')"
    )

    config_hash: str = Field(..., description="Hash of other relevant config parameters")

    baseline_compatible: bool = Field(
        default=True, description="Whether this run is compatible with baseline comparisons"
    )


class ManifestTiming(BaseModel):
    """When a run's workload started and ended."""

    model_config = ConfigDict(extra="forbid")

    start_time: str = Field(..., description="Workload start (ISO format)")
    end_time: str = Field(..., description="Workload end (ISO format)")
    duration_seconds: Optional[float] = Field(None, ge=0, description="Workload duration")


class ManifestValidation(BaseModel):
    """The run's own validation verdict."""

    model_config = ConfigDict(extra="forbid")

    status: str = Field(..., description="Validation status")
    errors: list[str] = Field(..., description="Validation errors, empty when none")


class ManifestV3(BaseModel):
    """
    Complete manifest structure for v3.0.0+ (current schema 0.20.0).

    `RunResults.to_manifest()` builds the manifest and validates it against this
    model before returning it, so a manifest that drifts from the model fails at
    write rather than at a reader. A key the model does not name is refused.
    `FileSystemRepository.load` reads a manifest back through it. Readers that
    only display data still use the parsed JSON.
    """

    schema_version: str = Field(MANIFEST_SCHEMA_VERSION, description="Manifest schema version")

    id: int = Field(
        ...,
        gt=0,
        description="Stable sequential ID (1, 2, 3...). Persists even if earlier runs deleted.",
    )

    run_id: str = Field(..., description="Unique run identifier (timestamp)")

    run_name: str = Field(..., description="Run name")

    timestamp: str = Field(..., description="Run timestamp (ISO format)")

    git_sha: Optional[str] = Field(None, description="Git commit SHA")

    # v3.0.0 fields; to_manifest() writes {} for an absent environment or fingerprint.
    environment: Optional[EnvironmentInfo] = Field(
        None, description="Environment information for reproducibility"
    )

    context: RunContext = Field(default_factory=RunContext, description="Run context and metadata")

    metrics: MetricsV3 = Field(..., description="Enhanced metrics with sweep aggregations")

    comparison_fingerprint: Optional[ComparisonFingerprint] = Field(
        None, description="Fingerprint for cross-run comparisons"
    )

    # Existing fields from v2.0.0
    # The experiment name lives under tags["experiment"]; the run's own name is
    # the top-level run_name (experiment_id was renamed to it).
    tags: dict[str, Any] = Field(
        default_factory=dict, description="User-defined tags for filtering"
    )

    topology: dict[str, Any] = Field(default_factory=dict, description="Topology metadata")

    workload: dict[str, Any] = Field(default_factory=dict, description="Workload configuration")

    artifacts: dict[str, Any] = Field(
        default_factory=dict,
        description="Paths to generated artifacts; artifacts['plugins'] nests per plugin",
    )

    plugin_artifacts: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="Plugin-declared artifacts (value, name, display flags)"
    )

    telemetry_timing: Optional[TelemetryTiming] = Field(
        None, description="Prometheus/telemetry timing for data export"
    )

    timing: ManifestTiming = Field(..., description="Workload start, end and duration")

    validation: ManifestValidation = Field(..., description="The run's validation verdict")

    telemetry_export_status: Optional[str] = Field(
        None,
        description=(
            "Prometheus export status (success, none, in_progress or failed: <reason>); "
            "absent when no export was attempted"
        ),
    )

    telemetry_otel: Optional[dict[str, Any]] = Field(
        None, description="OTel collection outcome; absent when OTel collection was off"
    )

    telemetry: Optional[dict[str, Any]] = Field(
        None,
        description=(
            "Telemetry verdict: status (ok, failed or disabled) and, unless disabled, the "
            "expected sources by node and workload, the nodes each source recorded, and "
            "whether the workload's sources recorded data"
        ),
    )

    plugin_owners: Optional[dict[str, Optional[str]]] = Field(
        None, description="Which package owns each plugin namespace the run used"
    )

    warnings: list[str] = Field(default_factory=list, description="Non-fatal run warnings")

    @field_validator("environment", "comparison_fingerprint", mode="before")
    @classmethod
    def _empty_means_absent(cls, value: Any) -> Any:
        return None if value == {} else value

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "schema_version": MANIFEST_SCHEMA_VERSION,
                "id": 1,
                "run_id": "2026-01-12T10-30-45",
                "run_name": "baseline",
                "tags": {"experiment": "baseline", "fabric": "clos", "hosts": 4},
                "environment": {"python_version": "3.13.0", "fabricgym_version": "2.0.0"},
                "metrics": {
                    "type": "sweep",
                    "sweep_summary": {
                        "jct_mean": 2.45,
                        "throughput_mean_gbps": 95.5,
                        "bandwidth_utilization_mean_pct": 95.5,
                    },
                    "sweep_results": [
                        {
                            "message_size_mb": 256,
                            "jct_mean": 1.094,
                            "effective_bandwidth_gbps": 95.5,
                        }
                    ],
                },
            }
        },
    )
