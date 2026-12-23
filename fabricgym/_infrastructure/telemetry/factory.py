"""Selects the TelemetryManager implementation from settings."""

from pathlib import Path

from fabricgym._config.settings import get_settings
from fabricgym._infrastructure.telemetry import TelemetryStackManager
from fabricgym._infrastructure.telemetry.attached import AttachedTelemetryManager


def create_telemetry_manager(
    project_dir: Path | None = None,
    run_marker: Path | None = None,
) -> TelemetryStackManager | AttachedTelemetryManager:
    """Managed (default): FabricGym owns collector containers.
    Attached (telemetry.collector.mode): attach to a pre-provisioned
    stack — see telemetry/attached/README.md.

    ``run_marker`` is the in-progress marker of the run being served, which
    labels the managed collector; attached mode does not use it."""
    telemetry = get_settings().telemetry
    if telemetry.collector.mode == "attached":
        return AttachedTelemetryManager(
            collector=telemetry.collector, prometheus_url=telemetry.prometheus_url
        )
    return TelemetryStackManager(project_dir=project_dir, run_marker=run_marker)
