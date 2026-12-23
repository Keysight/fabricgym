"""
SSH port forwarding manager for telemetry services.

Manages SSH tunnels to forward Prometheus and other services
from remote hosts (devpods, physical machines) to localhost.

Replaces: scripts/port_forward.py (877 lines)
"""

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

import structlog
import yaml

from fabricgym._config import get_settings
from fabricgym._infrastructure.telemetry.port_forward_models import (
    ForwardTunnel,
    PortForwardConfig,
)
from fabricgym._utils.pidfile import parse_pid

logger = structlog.get_logger(__name__)


class PortForwardError(Exception):
    """Port forwarding operation failed."""

    pass


class PortForwardManager:
    """
    Manage SSH port forwarding tunnels.

    Example:
        >>> manager = PortForwardManager()
        >>> manager.start_all()
        >>> manager.status()
        >>> manager.stop_all()
    """

    def __init__(self, config_path: Optional[Path] = None):
        """
        Initialize manager.

        Args:
            config_path: Path to port_forward.yaml (default: the workspace's config/port_forward.yaml)
        """
        self.config_path = config_path or self._find_config_file()
        self.config = self._load_config()

    @property
    def pid_dir(self) -> Path:
        """Tunnel pid files, in the installation's bootstrap directory (created on use)."""
        from fabricgym._config.installation.api import current

        path = current().bootstrap_dir / "port-forwards"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def log_dir(self) -> Path:
        """Tunnel logs, in the installation's bootstrap directory (created on use)."""
        from fabricgym._config.installation.api import current

        path = current().bootstrap_dir / "logs"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _find_config_file(self) -> Path:
        """The installation workspace's config/port_forward.yaml."""
        from fabricgym._config.settings import workspace_config_dir

        return workspace_config_dir() / "port_forward.yaml"

    def _load_config(self) -> PortForwardConfig:
        """
        Load and merge port_forward.yaml + .local.yaml.

        Returns:
            Merged PortForwardConfig
        """
        config_data: dict[str, Any] = {}

        # Load global config
        if self.config_path.exists():
            with open(self.config_path) as f:
                config_data = yaml.safe_load(f) or {}
            logger.debug("loaded_port_forward_config", path=str(self.config_path))

        # Load local config (merges with global)
        local_path = self.config_path.parent / "port_forward.local.yaml"
        if local_path.exists():
            with open(local_path) as f:
                local_data = yaml.safe_load(f) or {}

            # Merge hosts
            if "hosts" in local_data:
                if "hosts" not in config_data:
                    config_data["hosts"] = {}
                config_data["hosts"].update(local_data["hosts"])

            # Merge overrides
            if "overrides" in local_data:
                if "overrides" not in config_data:
                    config_data["overrides"] = {}
                # Deep merge overrides by host
                for host, service_overrides in local_data["overrides"].items():
                    if host not in config_data["overrides"]:
                        config_data["overrides"][host] = {}
                    config_data["overrides"][host].update(service_overrides)

            logger.debug("loaded_local_port_forward_config", path=str(local_path))

        return PortForwardConfig(**config_data)

    def generate_tunnels(self) -> list[ForwardTunnel]:
        """
        Generate tunnel list from configuration.

        Returns:
            List of ForwardTunnel objects to create
        """
        tunnels = []
        fabricgym_settings = get_settings()

        for hostname, host_config in self.config.hosts.items():
            # Resolve SSH target from fabricgym config
            ssh_target = fabricgym_settings.get_ssh_target(hostname, require_user=False)

            service_names = self._service_names(host_config.services)

            # Create tunnel for each service
            for service_name in service_names:
                if service_name not in self.config.services:
                    logger.warning("service_not_defined", service=service_name, host=hostname)
                    continue

                service = self.config.services[service_name]

                # Check for explicit override
                if (
                    hostname in self.config.overrides
                    and service_name in self.config.overrides[hostname]
                ):
                    override = self.config.overrides[hostname][service_name]
                    local_port = override.local
                    remote_port = override.remote
                else:
                    # Apply offset
                    local_port = service.local + host_config.offset
                    remote_port = service.remote

                tunnels.append(
                    ForwardTunnel(
                        host=hostname,
                        service=service_name,
                        local_port=local_port,
                        remote_port=remote_port,
                        ssh_target=ssh_target,
                    )
                )

        return tunnels

    def validate(self) -> tuple[bool, list[str]]:
        """
        Validate configuration.

        Returns:
            Tuple of (success, list of error messages)
        """
        errors = []

        # Generate tunnels
        try:
            tunnels = self.generate_tunnels()
        except Exception as e:
            return False, [f"Failed to generate tunnels: {e}"]

        if not tunnels:
            errors.append("No port forwards configured")
            return False, errors

        # Check for internal port conflicts (same local port used twice)
        seen_ports: dict[int, ForwardTunnel] = {}
        for tunnel in tunnels:
            if tunnel.local_port in seen_ports:
                other = seen_ports[tunnel.local_port]
                errors.append(
                    f"Port conflict: {tunnel.local_port} used by both "
                    f"{tunnel.host}:{tunnel.service} and {other.host}:{other.service}"
                )
            else:
                seen_ports[tunnel.local_port] = tunnel

        # Check for system port conflicts
        for tunnel in tunnels:
            if self.is_port_in_use(tunnel.local_port):
                # Check if it's one of our tunnels
                if not self._is_our_tunnel(tunnel):
                    errors.append(
                        f"Port {tunnel.local_port} ({tunnel.service}) already in use by another process"
                    )

        return len(errors) == 0, errors

    def start_all(self) -> dict[str, bool]:
        """
        Start all port forward tunnels.

        Returns:
            Dict mapping tunnel name to success status
        """
        tunnels = self.generate_tunnels()
        results = {}

        for tunnel in tunnels:
            success = self._start_tunnel(tunnel)
            results[tunnel.name] = success

        return results

    def stop_all(self) -> int:
        """
        Stop all port forward tunnels.

        Returns:
            Number of tunnels stopped
        """
        tunnels = self.generate_tunnels()
        count = 0

        for tunnel in tunnels:
            if self._stop_tunnel(tunnel):
                count += 1

        return count

    def status(self) -> list[tuple[ForwardTunnel, bool, str]]:
        """
        Get status of all tunnels.

        Returns:
            List of (tunnel, is_running, message) tuples
        """
        tunnels = self.generate_tunnels()
        statuses = []

        for tunnel in tunnels:
            pid_file = self._get_pid_file(tunnel)

            if not pid_file.exists():
                statuses.append((tunnel, False, "Not running"))
                continue

            try:
                pid = parse_pid(pid_file.read_text())
                if self._is_process_running(pid):
                    tunnel.pid = pid
                    statuses.append((tunnel, True, f"Running (PID: {pid})"))
                else:
                    statuses.append((tunnel, False, "Stale PID file"))
            except (ValueError, OSError):
                statuses.append((tunnel, False, "Invalid PID file"))

        return statuses

    def is_port_in_use(self, port: int) -> bool:
        """
        Check if port is in use on localhost.

        Args:
            port: Port number to check

        Returns:
            True if port is in use
        """
        try:
            result = subprocess.run(
                ["lsof", "-i", f":{port}", "-sTCP:LISTEN"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            return result.returncode == 0 and bool(result.stdout.strip())
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return False

    def suggest_offset(self, hostname: str) -> Optional[int]:
        """
        Suggest port offset to avoid conflicts.

        Args:
            hostname: Hostname to check

        Returns:
            Suggested offset (in increments of 100) or None
        """
        if hostname not in self.config.hosts:
            return None

        host_config = self.config.hosts[hostname]
        service_names = self._service_names(host_config.services)

        # Get base ports
        base_ports = [
            self.config.services[s].local for s in service_names if s in self.config.services
        ]

        if not base_ports:
            return None

        # Try offsets in increments of 100
        for offset in range(100, 10000, 100):
            if offset == host_config.offset:
                continue

            # Check if this offset would avoid all conflicts
            conflicts = False
            for base_port in base_ports:
                new_port = base_port + offset
                if self.is_port_in_use(new_port):
                    conflicts = True
                    break

            if not conflicts:
                return offset

        return None

    def check_inside_devpod(self) -> bool:
        """
        Check if running inside a devpod.

        Returns:
            True if inside devpod
        """
        return bool(os.environ.get("DEVPOD_WORKSPACE_ID"))

    def check_devpod_auto_add(self) -> bool:
        """
        Check if devpod should be auto-added to config.

        Returns:
            True if devpod was added to config
        """
        workspace_id = os.environ.get("DEVPOD_WORKSPACE_ID")
        if not workspace_id:
            return False

        # Check if already configured
        devpod_host = f"{workspace_id}.devpod"
        if devpod_host in self.config.hosts:
            return False

        # Offer to add
        print(f"\n🤖 DevPod detected: {workspace_id}")
        print("This devpod is not in port forward configuration.")
        print("Add it now? (y/N): ", end="", flush=True)

        try:
            response = input().strip().lower()
            if response == "y":
                self._add_devpod_to_config(workspace_id, devpod_host)
                print(f"✓ Added {devpod_host} to config/port_forward.local.yaml\n")
                return True
        except (EOFError, KeyboardInterrupt):
            print()

        return False

    def _add_devpod_to_config(self, workspace_id: str, devpod_host: str) -> None:
        """Add devpod to local config file."""
        local_path = self.config_path.parent / "port_forward.local.yaml"

        # Load existing or create new
        if local_path.exists():
            with open(local_path) as f:
                local_config = yaml.safe_load(f) or {}
        else:
            local_config = {}

        # Find free offset
        existing_offsets = {cfg.offset for cfg in self.config.hosts.values() if cfg.offset > 0}
        offset = 100
        while offset in existing_offsets:
            offset += 100

        # Add host
        if "hosts" not in local_config:
            local_config["hosts"] = {}

        local_config["hosts"][devpod_host] = {
            "services": "all",
            "offset": offset,
            "auto_detected": True,
        }

        # Save
        with open(local_path, "w") as f:
            yaml.dump(local_config, f, default_flow_style=False, sort_keys=False)

        # Reload config
        self.config = self._load_config()

    def _start_tunnel(self, tunnel: ForwardTunnel) -> bool:
        """Start a single SSH tunnel."""
        pid_file = self._get_pid_file(tunnel)
        log_file = self._get_log_file(tunnel)

        # Check if already running
        if pid_file.exists():
            try:
                pid = parse_pid(pid_file.read_text())
                if self._is_process_running(pid):
                    if self.is_port_in_use(tunnel.local_port):
                        logger.info("tunnel_already_running", tunnel=tunnel.name, pid=pid)
                        return True
                    else:
                        # Stale tunnel, clean up
                        logger.warning("cleaning_stale_tunnel", tunnel=tunnel.name, pid=pid)
                        self._kill_process(pid)
                        pid_file.unlink(missing_ok=True)
            except (ValueError, OSError):
                pid_file.unlink(missing_ok=True)

        # Check if port in use by something else
        if self.is_port_in_use(tunnel.local_port):
            logger.error("port_in_use", port=tunnel.local_port, tunnel=tunnel.name)
            return False

        # Start SSH tunnel
        cmd = [
            "ssh",
            "-N",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "ServerAliveInterval=60",
            "-o",
            "ServerAliveCountMax=3",
            "-L",
            f"{tunnel.local_port}:localhost:{tunnel.remote_port}",
            tunnel.ssh_target,
        ]

        logger.info(
            "starting_tunnel",
            tunnel=tunnel.name,
            local=tunnel.local_port,
            remote=tunnel.remote_port,
        )

        try:
            with open(log_file, "w") as log:
                proc = subprocess.Popen(cmd, stdout=log, stderr=log)
                pid_file.write_text(str(proc.pid))

            # Wait and verify
            time.sleep(0.5)
            if self._is_process_running(proc.pid):
                logger.info("tunnel_started", tunnel=tunnel.name, pid=proc.pid)
                return True
            else:
                logger.error("tunnel_failed_to_start", tunnel=tunnel.name)
                pid_file.unlink(missing_ok=True)
                return False

        except Exception as e:
            logger.error("tunnel_start_error", tunnel=tunnel.name, error=str(e))
            return False

    def _stop_tunnel(self, tunnel: ForwardTunnel) -> bool:
        """Stop a single SSH tunnel."""
        pid_file = self._get_pid_file(tunnel)

        if not pid_file.exists():
            return False

        try:
            pid = parse_pid(pid_file.read_text())
        except (ValueError, OSError):
            pid_file.unlink(missing_ok=True)
            return False

        if not self._is_process_running(pid):
            pid_file.unlink(missing_ok=True)
            return False

        # Kill process
        logger.info("stopping_tunnel", tunnel=tunnel.name, pid=pid)
        self._kill_process(pid)

        # Wait for cleanup
        time.sleep(0.5)

        # Verify stopped
        if not self._is_process_running(pid):
            pid_file.unlink(missing_ok=True)
            logger.info("tunnel_stopped", tunnel=tunnel.name)
            return True
        else:
            logger.warning("tunnel_kill_failed", tunnel=tunnel.name, pid=pid)
            return False

    def _kill_process(self, pid: int) -> None:
        """Kill process by PID."""
        try:
            os.kill(pid, signal.SIGTERM)
            time.sleep(0.5)
            if self._is_process_running(pid):
                os.kill(pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass

    def _is_process_running(self, pid: int) -> bool:
        """Check if process is running."""
        try:
            os.kill(pid, 0)
            return True
        except (OSError, ProcessLookupError):
            return False

    def _is_our_tunnel(self, tunnel: ForwardTunnel) -> bool:
        """Check if port is used by our tunnel."""
        pid_file = self._get_pid_file(tunnel)
        if not pid_file.exists():
            return False

        try:
            pid = parse_pid(pid_file.read_text())
            return self._is_process_running(pid)
        except Exception:
            return False

    def _service_names(self, services: str | list[str]) -> list[str]:
        """A host's `services:` as names: "all", one name, or a list of names."""
        if services == "all":
            return list(self.config.services.keys())
        if isinstance(services, str):
            return [services]
        return list(services)

    def _get_pid_file(self, tunnel: ForwardTunnel) -> Path:
        """Get PID file path for tunnel."""
        return self.pid_dir / f"{tunnel.name}.pid"

    def _get_log_file(self, tunnel: ForwardTunnel) -> Path:
        """Get log file path for tunnel."""
        return self.log_dir / f"{tunnel.name}.log"
