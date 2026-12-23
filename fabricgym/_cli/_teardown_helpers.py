"""
Shared resource detection and cleanup helpers.

Reusable detect/cleanup functions consumed by the top-level cleanup command
(`fabricgym/_cli/cleanup.py`) and per-subcommand cleanup commands (telemetry). Containerlab labs are selected by owner in
`fabricgym._infrastructure.fabric.lab_ownership`, not here. Extracted from `cli/cleanup.py` so the cleanup module can be
rewritten as registry-driven plumbing without breaking existing imports.
"""

from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console

if TYPE_CHECKING:
    from fabricgym._infrastructure.telemetry.managed_collector import ManagedCollector

console = Console()


# ---------------------------------------------------------------------------
# Telemetry detection / cleanup
# ---------------------------------------------------------------------------


def _workspace_telemetry() -> Path:
    from fabricgym._config.installation.api import current

    return current().workspace / "telemetry"


def detect_telemetry(project_dir: Path | None = None) -> list[dict]:
    """
    Detect running telemetry Docker Compose services.

    Returns:
        List of service status dicts, or empty list.
    """
    try:
        from fabricgym._infrastructure.telemetry import DockerComposeManager

        manager = DockerComposeManager(project_dir or _workspace_telemetry())
        return manager.ps()
    except Exception:
        return []


def cleanup_telemetry(project_dir: Path | None = None, remove_volumes: bool = False) -> None:
    """
    Stop the telemetry stack.

    Args:
        project_dir: Directory containing docker-compose.yml; default the workspace's
            telemetry directory.
        remove_volumes: Also remove data volumes.
    """
    from fabricgym._infrastructure.telemetry import DockerComposeManager, TelemetryError

    try:
        manager = DockerComposeManager(project_dir or _workspace_telemetry())
        manager.down(remove_volumes=remove_volumes)
        console.print("[green]  Telemetry stack stopped[/green]")
    except (ValueError, TelemetryError) as e:
        console.print(f"[red]  Failed to stop telemetry: {e}[/red]")


def _collector(project_dir: Path | None) -> "ManagedCollector":
    from fabricgym._infrastructure.telemetry.managed_collector import ManagedCollector

    return ManagedCollector(project_dir or _workspace_telemetry())


def detect_collector(project_dir: Path | None = None) -> list[str]:
    """This installation's collector containers, by name: the managed gNMI
    collector, then the netdev reader.

    Another installation's are never listed: cleanup leaves them alone.
    An unreadable Docker counts as none, like ``detect_telemetry``.
    """
    from fabricgym._infrastructure.telemetry import TelemetryError
    from fabricgym._infrastructure.telemetry.netdev_source import netdev_readers

    found: list[str] = []
    for detect in (lambda: _collector(project_dir).mine(), netdev_readers):
        try:
            found += detect()
        except (TelemetryError, OSError):
            pass
    return found


def cleanup_collector(project_dir: Path | None = None) -> list[str]:
    """Remove this installation's gNMI collector and netdev reader; another's stay.

    The netdev reader's scrape job goes with it. Each is removed on its own,
    so one Docker failure does not keep the other running.

    Returns:
        The container names removed.
    """
    from fabricgym._infrastructure.telemetry import TelemetryError
    from fabricgym._infrastructure.telemetry.netdev_source import stop_netdev

    removed: list[str] = []
    try:
        gnmi = _collector(project_dir).stop()
    except (TelemetryError, OSError) as e:  # OSError: no docker binary, as detect allows
        console.print(f"[red]  Failed to remove the gNMI collector: {e}[/red]")
    else:
        for name in gnmi:
            console.print(f"[green]  Removed gNMI collector {name}[/green]")
        removed += gnmi
    try:
        netdev = stop_netdev(project_dir or _workspace_telemetry())
    except (TelemetryError, OSError) as e:
        console.print(f"[red]  Failed to remove the netdev reader: {e}[/red]")
    else:
        for name in netdev:
            console.print(f"[green]  Removed netdev reader {name}[/green]")
        removed += netdev
    return removed


# ---------------------------------------------------------------------------
# Port forward detection / cleanup
# ---------------------------------------------------------------------------


def detect_port_forwards() -> list[tuple]:
    """
    Detect running port forward tunnels.

    Returns:
        List of (tunnel, is_running, message) tuples, or empty list.
    """
    try:
        from fabricgym._infrastructure.telemetry import PortForwardManager

        manager = PortForwardManager()
        return manager.status()
    except Exception:
        return []


def cleanup_port_forwards() -> int:
    """
    Stop all port forward tunnels.

    Returns:
        Number of tunnels stopped.
    """
    try:
        from fabricgym._infrastructure.telemetry import PortForwardManager

        manager = PortForwardManager()
        count = manager.stop_all()
        console.print(f"[green]  Stopped {count} port forward tunnel(s)[/green]")
        return count
    except Exception as e:
        console.print(f"[red]  Failed to stop port forwards: {e}[/red]")
        return 0
