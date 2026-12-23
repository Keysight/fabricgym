"""
Domain exceptions for FabricGym.

Clear exception hierarchy for different failure modes.
"""


class FabricGymError(Exception):
    """Base exception for all FabricGym errors."""

    pass


class ValidationError(FabricGymError):
    """Configuration validation failed."""

    def __init__(self, errors: list[str]):
        """
        Initialize with list of validation errors.

        Args:
            errors: List of error messages
        """
        self.errors = errors
        message = f"Validation failed ({len(errors)} errors):\n  " + "\n  ".join(errors)
        super().__init__(message)


class DeploymentError(FabricGymError):
    """Topology deployment failed."""

    pass


class WorkloadError(FabricGymError):
    """Workload execution failed.

    Since: v1.0.0
    """

    pass


class TelemetryError(FabricGymError):
    """Telemetry collection failed.

    Since: v1.0.0
    """

    pass


class ExecutionError(FabricGymError):
    """Command execution failed (SSH or Docker)."""

    pass


class BandwidthMeasurementError(FabricGymError):
    """Bandwidth measurement failed."""

    pass
