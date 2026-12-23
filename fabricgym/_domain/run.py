"""
Run domain model - Aggregate root for one FabricGym execution.

The Run entity represents one complete benchmarking execution including
topology, workload, telemetry configuration, and results.
"""

from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Run.name's own limit; a name that would exceed it is shortened, never rejected.
_RUN_NAME_MAX = 100


def descriptive_name(base: str, sizes_mb: "list[float]") -> str:
    """``<base>_<sizes>mb``: the run name the CLI builds, with the message sizes it covered.

    Sizes are whole MB joined by ``-`` (``_32-64-128mb``). When the full list
    would push the name past Run.name's 100-character limit, the smallest and
    largest stand in for it (``_32-to-16384mb``); when even that does not fit,
    or there are no sizes, the base is returned unchanged.
    """
    if not sizes_mb:
        return base
    whole = [int(s) for s in sizes_mb]
    for suffix in ("-".join(str(s) for s in whole), f"{min(whole)}-to-{max(whole)}"):
        name = f"{base}_{suffix}mb"
        if len(name) <= _RUN_NAME_MAX:
            return name
    return base


if TYPE_CHECKING:
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.results import RunResults
    from fabricgym._domain.telemetry import TelemetryConfig
    from fabricgym._domain.workload import Workload

#: How a run's id is spelled: its local start time, so runs sort by when they started.
RUN_ID_FORMAT = "%Y-%m-%dT%H-%M-%S"


class RunStatus(str, Enum):
    """Run lifecycle states."""

    CREATED = "created"
    VALIDATING = "validating"
    DEPLOYING = "deploying"
    RUNNING = "running"
    COLLECTING = "collecting"
    COMPLETED = "completed"
    FAILED = "failed"


class Run(BaseModel):
    """
    Aggregate root for one FabricGym run.

    Pydantic provides automatic validation, serialization, and type safety.

    Example:
        >>> run = Run(
        ...     name="baseline",
        ...     topology=DeployedTopology.load_yaml(Path("my-topology.yaml")),
        ...     workload=Workload(
        ...         kind=WorkloadKind.TRAFFIC,
        ...         message_sizes_mb=[256, 1024],
        ...         extra={"fabricgym.traffic": {"pattern": "pairs", "duration": 10, "parallel": 4}},
        ...     )
        ... )
        >>> errors = run.validate_ready()
        >>> if errors:
        ...     raise ValidationError(errors)
    """

    # ========================================================================
    # Identity
    # ========================================================================

    id: str = Field(
        default_factory=lambda: datetime.now().astimezone().strftime(RUN_ID_FORMAT),
        description="Unique run identifier (timestamp-based, local timezone)",
    )

    name: str = Field(
        ...,
        min_length=1,
        max_length=100,
        pattern=r"^[a-zA-Z0-9_-]+$",
        description="Human-readable run name (alphanumeric, underscores, hyphens)",
    )

    # ========================================================================
    # Components (Composition)
    # ========================================================================

    topology: "DeployedTopology" = Field(
        ..., description="Network fabric topology (System Under Test)"
    )

    topology_source: Optional[dict[str, Optional[str]]] = Field(
        default=None,
        description=(
            "The lab file the topology came from and the deploy it ran on: lab_dir, path "
            "(relative to the lab's fabric/ directory) and deployed_at. None for a "
            "built-in topology or a file outside every lab."
        ),
    )

    workload: "Workload" = Field(..., description="Traffic pattern to execute")

    telemetry: Optional["TelemetryConfig"] = Field(
        None, description="Telemetry configuration (Prometheus and the gNMI collector)"
    )

    # ========================================================================
    # Runtime State
    # ========================================================================

    status: RunStatus = Field(default=RunStatus.CREATED, description="Current run lifecycle state")

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp when run was created",
    )

    started_at: Optional[datetime] = Field(None, description="Timestamp when run execution started")

    completed_at: Optional[datetime] = Field(None, description="Timestamp when run completed")

    result_id: Optional[int] = Field(
        None, gt=0, description="Stable sequential ID assigned by ResultManager"
    )

    # ========================================================================
    # Results
    # ========================================================================

    results: Optional["RunResults"] = Field(
        None, description="Run results (populated after execution)"
    )

    # ========================================================================
    # Provenance & Metadata
    # ========================================================================

    git_sha: Optional[str] = Field(
        None, pattern=r"^[0-9a-f]{7,40}$", description="Git commit SHA for reproducibility"
    )

    tags: dict[str, Union[str, int, float, bool]] = Field(
        default_factory=dict,
        description="User-defined tags for filtering and categorization (categorical attributes)",
    )

    workload_params: dict[str, Any] = Field(
        default_factory=dict,
        description="Workload-specific parameters (performance/config specifics)",
    )

    name_sizes_from_results: bool = Field(
        False,
        description=(
            "Append the message sizes the workload actually swept (its metrics' "
            "sweep_results) to the name when the run's results are saved. Set for a "
            "workload that takes its sizes from its own options rather than the "
            "shared --message-sizes, whose name otherwise carries no sizes."
        ),
    )

    # ========================================================================
    # Validators
    # ========================================================================

    @field_validator("name")
    @classmethod
    def name_no_spaces(cls, v: str) -> str:
        """Ensure run name has no spaces."""
        if " " in v:
            raise ValueError("Name cannot contain spaces (use _ or -)")
        return v

    @model_validator(mode="after")
    def check_topology_workload_compatibility(self) -> "Run":
        """Ensure topology has enough endpoints for workload."""
        if not self.topology or not self.workload:
            return self

        hosts = self.topology.hosts()
        min_required = self.workload.min_endpoints_required()

        if len(hosts) < min_required:
            raise ValueError(
                f"Workload {self.workload.kind} requires {min_required} endpoints, "
                f'but topology "{self.topology.name}" has only {len(hosts)}'
            )

        return self

    # ========================================================================
    # Business Logic
    # ========================================================================

    def validate_ready(self) -> list[str]:
        """
        Perform business validation before execution.

        This checks conditions beyond basic Pydantic validation:
        - Topology is deployable
        - Workload is properly configured
        - Telemetry configuration is valid

        Returns:
            List of error messages (empty list if valid)
        """
        errors: list[str] = []

        # Topology validation
        if not self.topology.nodes:
            errors.append("Topology: no nodes")
        elif not self.topology.hosts() and self.workload.min_endpoints_required() > 0:
            errors.append("Topology: no host nodes")

        # Workload validation
        work_errors = self.workload.validate_config()
        errors.extend(f"Workload: {e}" for e in work_errors)

        # Telemetry validation
        if self.telemetry:
            telem_errors = self.telemetry.validate_config()
            errors.extend(f"Telemetry: {e}" for e in telem_errors)

        return errors

    def duration_seconds(self) -> Optional[float]:
        """Calculate run duration if completed."""
        if self.started_at and self.completed_at:
            return (self.completed_at - self.started_at).total_seconds()
        return None

    # ========================================================================
    # Pydantic Configuration
    # ========================================================================

    model_config = ConfigDict(
        validate_assignment=True,  # Validate on attribute changes too
        arbitrary_types_allowed=True,  # Allow non-Pydantic field types
        json_schema_extra={
            "example": {
                "name": "baseline-clos8h",
                "topology": {
                    "name": "containerlab-linux-bgp",
                    "type": "containerlab",
                    "source_file": "fabric/bound/containerlab-linux-bgp.yaml",
                },
                "workload": {
                    "kind": "traffic",
                    "message_sizes_mb": [256, 1024, 4096],
                    "repetitions": 3,
                    "extra": {
                        "fabricgym.traffic": {"pattern": "pairs", "duration": 10, "parallel": 4}
                    },
                },
                "telemetry": {"enabled": True, "prometheus_url": "http://localhost:9090"},
                "tags": {"fabric": "clos", "hosts": 8, "study": "baseline"},
            }
        },
    )


# Import concrete types for forward references (Pydantic v2 handles automatically)
from fabricgym._domain.fabric.deployed import DeployedTopology  # noqa: E402
from fabricgym._domain.results import RunResults  # noqa: E402
from fabricgym._domain.telemetry import TelemetryConfig  # noqa: E402
from fabricgym._domain.workload import Workload  # noqa: E402

# Pydantic v2 handles forward references automatically
# No need to call update_forward_refs() explicitly
