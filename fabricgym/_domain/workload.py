"""
Workload domain model - Traffic patterns for benchmarking.

Defines workload types (traffic, connectivity, etc.) with configuration
parameters and validation.
"""

from enum import Enum
from typing import TYPE_CHECKING, Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

if TYPE_CHECKING:
    from fabricgym._domain.workloads.registry import WorkloadDefinition


class WorkloadKind(str, Enum):
    """Supported workload types.

    Since: v1.0.0
    """

    TRAFFIC = "traffic"
    """iperf3 traffic in a chosen pattern: pairs, bisection, incast, ring
    or all-to-all."""
    CONNECTIVITY = "connectivity"
    """A short iperf3 flow between every ordered pair of hosts, to show
    which pairs can reach each other and at what speed."""
    FIO = "fio"
    """Storage I/O with fio. No core workload definition registers this
    kind, so a workload naming it does not resolve to a runner."""


class Workload(BaseModel):
    """
    Workload configuration with automatic Pydantic validation.

    Example:
        ```python
        from fabricgym.workloads import Workload, WorkloadKind

        workload = Workload(
            kind=WorkloadKind.TRAFFIC,
            message_sizes_mb=[256, 1024, 4096],
            repetitions=3,
            extra={"fabricgym.traffic": {"pattern": "pairs", "duration": 10, "parallel": 4}},
        )
        min_hosts = workload.min_endpoints_required()
        ```

    Since: v1.0.0
    """

    kind: str = Field(
        ...,
        description=(
            "Type of workload pattern. Built-in kinds are listed in "
            "``WorkloadKind``; third-party plugins may register additional "
            "kind names via the workload registry."
        ),
    )

    message_sizes_mb: list[float] = Field(
        ..., min_length=1, description="Message sizes to test (in megabytes)"
    )

    repetitions: int = Field(1, ge=1, le=1000, description="Number of repetitions per message size")

    duration_sec: Optional[int] = Field(None, gt=0, description="Duration for time-based workloads")

    # Adaptive sampling (Phase 1 enhancement A5)
    adaptive_sampling: bool = Field(
        False, description="Enable adaptive sampling (stop when CV < threshold)"
    )

    cv_threshold: float = Field(
        10.0,
        gt=0,
        le=100,
        description="CV percentage threshold for adaptive sampling stop condition",
    )

    max_repetitions: int = Field(
        50, ge=1, le=1000, description="Maximum repetitions ceiling for adaptive sampling"
    )

    # Extensibility for future workloads
    extra: dict[str, Any] = Field(
        default_factory=dict, description="Additional workload-specific parameters"
    )

    @field_validator("kind", mode="before")
    @classmethod
    def _coerce_kind(cls, v: Any) -> str:
        """Coerce ``WorkloadKind`` enum members to their ``.value`` string.

        ``Workload.kind`` is a free-form ``str`` so third-party plugins can
        register custom workload kinds without modifying core code. This
        validator preserves backwards compatibility for call sites that
        still pass a ``WorkloadKind`` enum member.
        """
        # WorkloadKind is a ``(str, Enum)``; ``isinstance(v, str)`` is True
        # for both raw strings and StrEnum members. Normalize enum members
        # to their string value so downstream comparisons stay simple.
        if isinstance(v, Enum):
            return str(v.value)
        if isinstance(v, str):
            return v
        raise TypeError(f"workload kind must be a str or WorkloadKind, got {type(v).__name__}")

    @field_validator("message_sizes_mb")
    @classmethod
    def sizes_must_be_positive(cls, v: list[float]) -> list[float]:
        """Ensure all message sizes are positive."""
        if any(s <= 0 for s in v):
            raise ValueError("All message sizes must be positive")
        return sorted(v)  # Return sorted for consistency

    def _resolve_definition(self) -> Optional["WorkloadDefinition"]:
        """
        Resolve this workload's ``WorkloadDefinition`` via the default registry.

        Returns ``None`` if no plugin is registered under ``self.kind``.
        """
        from fabricgym._domain.workloads.registry import default_registry

        try:
            return default_registry.get(self.kind)
        except (KeyError, ValueError):
            return None

    def min_endpoints_required(self) -> int:
        """
        Minimum number of endpoints needed for this workload.

        Delegates to ``WorkloadDefinition.min_endpoints`` via the registry,
        so plugins declare their own host requirements rather than core
        switching on the kind enum. Falls back to 2 when no definition is
        registered for the kind (matches the previous default branch).

        Returns:
            Minimum number of hosts required
        """
        defn = self._resolve_definition()
        return defn.min_endpoints if defn is not None else 2

    def estimate_duration_sec(self) -> float:
        """
        Estimate total workload duration in seconds.

        Returns:
            Estimated duration
        """
        if self.duration_sec:
            return self.duration_sec * self.repetitions

        # Rough estimate: 10ms per MB transferred
        total_data_mb = sum(self.message_sizes_mb) * self.repetitions
        return total_data_mb * 0.01

    def is_lossless(self) -> bool:
        """
        Check if this workload requires lossless transport (RDMA/RoCEv2).

        Delegates to ``WorkloadDefinition.is_lossless`` via the registry, so
        plugins (built-in and third-party) declare losslessness themselves
        rather than core switching on the kind enum. Lossless workloads
        warrant diagnostic telemetry (PFC counters, buffer occupancy).

        Returns:
            True if the workload's definition declares lossless transport.
        """
        defn = self._resolve_definition()
        return defn.is_lossless if defn is not None else False

    def validate_config(self) -> list[str]:
        """
        Additional business validation logic.

        Returns:
            List of error messages (empty if valid)
        """
        return []

    model_config = ConfigDict(
        validate_assignment=True,  # Validate on attribute changes
        json_schema_extra={
            "example": {
                "kind": "traffic",
                "message_sizes_mb": [256, 1024, 4096],
                "repetitions": 3,
                "extra": {"fabricgym.traffic": {"pattern": "pairs", "duration": 10, "parallel": 4}},
            }
        },
    )


def get_plugin_params(workload: "Workload", qualified_name: str) -> dict[str, Any]:
    """Read a plugin's namespaced params from ``Workload.extra``.

    Returns an empty dict if the plugin has no entry. Plugins use this to
    read their params from ``Workload.extra[qualified_name]`` instead of
    relying on dedicated fields on the core ``Workload`` model. Third-party
    workload plugins follow the same shape — their params live under their
    own ``vendor.name`` namespace in ``extra``.
    """
    params: dict[str, Any] = workload.extra.get(qualified_name, {})
    return params
