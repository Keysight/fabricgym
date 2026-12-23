"""
Docker Compose manager for telemetry stack (no Ansible).

Manages the Prometheus stack via direct docker-compose calls.

The stack is this installation's own Compose project, ``fabricgym-<id8>``,
passed with ``-p`` on every call, and its services carry the installation's
labels. Compose otherwise names a project after the compose file's directory,
so every workspace's stack used to be project ``telemetry`` and stopping it
from one workspace stopped another's (docs/site/contributing/design/installation.md#telemetry-ownership).

A stack started before that change still runs as ``telemetry``. It is this
installation's when Compose's ``com.docker.compose.project.working_dir`` label
on its containers is this project directory; it is then used under that name
until its first ``down``, and every later start uses the new name. A
``telemetry`` project from any other directory is never touched.
"""

import json
import os
import socket
import subprocess
from pathlib import Path
from typing import Optional

import structlog

from fabricgym._application.exceptions import TelemetryError
from fabricgym._config.installation.identity import (
    BOOTSTRAP_LABEL,
    INSTALLATION_LABEL,
    USER_LABEL,
    InstallationIdentity,
    LabelOwner,
    current_identity,
)
from fabricgym._infrastructure.docker_utils import detect_docker_compose, has_legacy_docker_compose

logger = structlog.get_logger(__name__)

# `TelemetryError` is re-exported here, not defined here, and every telemetry
# module imports it from this path (`gnmic.py`, `attached.py`, the
# package `__init__`). It used to be a second, unrelated `TelemetryError`
# subclassing bare `Exception`, which meant a `pytest.raises(TelemetryError)`
# wired to `application.exceptions` failed against an exception of the same
# name — and telemetry failures sat outside the `FabricGymError` hierarchy every
# FabricGym error belongs to. Keep the single definition in
# `application.exceptions`; infrastructure importing it from there is the
# established pattern (`WorkloadError` in the workload runners).
__all__ = ["DockerComposeManager", "TelemetryError"]

LEGACY_PROJECT = "telemetry"
"""The project name every workspace's stack had before it was named per installation."""
PROJECT_LABEL = "com.docker.compose.project"
WORKING_DIR_LABEL = "com.docker.compose.project.working_dir"
# telemetry/docker-compose.yml interpolates these into every service's labels.
LABEL_ENV = {
    "FABRICGYM_LABEL_BOOTSTRAP": BOOTSTRAP_LABEL,
    "FABRICGYM_LABEL_USER": USER_LABEL,
    "FABRICGYM_LABEL_INSTALLATION": INSTALLATION_LABEL,
}


def _compose_containers(*filters: str) -> list[dict]:
    """``docker inspect`` of every container matching the label ``filters``."""
    args = ["docker", "ps", "-a", "--format", "{{.ID}}"]
    for flt in filters:
        args += ["--filter", f"label={flt}"]
    listed = subprocess.run(args, capture_output=True, text=True, check=False)
    if listed.returncode != 0:
        raise TelemetryError(
            f"Could not list telemetry containers: {listed.stderr.strip() or 'docker ps failed'}"
        )
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    if not ids:
        return []
    inspected = subprocess.run(
        ["docker", "container", "inspect", *ids], capture_output=True, text=True, check=False
    )
    try:
        return list(json.loads(inspected.stdout or "[]"))
    except json.JSONDecodeError as e:
        raise TelemetryError(f"`docker container inspect` printed no JSON: {e}") from e


def _labels(container: dict) -> dict[str, str]:
    return (container.get("Config") or {}).get("Labels") or {}


def _running(container: dict) -> bool:
    return bool((container.get("State") or {}).get("Running"))


def _same_dir(a: str, b: Path) -> bool:
    try:
        return Path(a).resolve() == b.resolve()
    except OSError:
        return os.path.abspath(a) == os.path.abspath(b)


class DockerComposeManager:
    """
    Manage Docker Compose stacks via direct CLI calls.

    Replaces: ansible/roles/telemetry/

    Automatically detects and uses either 'docker compose' (preferred) or
    'docker-compose' (legacy) based on availability.

    Example:
        >>> manager = DockerComposeManager(Path("telemetry"))
        >>> manager.up()
        >>> status = manager.ps()
        >>> manager.down()
    """

    def __init__(self, project_dir: Path, identity: Optional[InstallationIdentity] = None):
        """
        Initialize manager.

        Args:
            project_dir: Directory containing docker-compose.yml
            identity: The installation whose stack this is; None means the
                one this process runs in.

        Raises:
            ValueError: If docker-compose.yml not found
            TelemetryError: If neither docker compose nor docker-compose available
        """
        self.project_dir = project_dir.resolve()  # Use absolute path
        self.compose_file = self.project_dir / "docker-compose.yml"

        if not self.compose_file.exists():
            raise ValueError(f"docker-compose.yml not found in {project_dir}")

        # Detect docker compose plugin (only modern 'docker compose' is supported)
        compose_cmd = detect_docker_compose()
        if not compose_cmd:
            if has_legacy_docker_compose():
                raise TelemetryError(
                    "Found legacy 'docker-compose' but fabricgym requires the modern "
                    "'docker compose' plugin. Upgrade: https://docs.docker.com/compose/install/"
                )
            raise TelemetryError(
                "'docker compose' not found. "
                "Install Docker Compose: https://docs.docker.com/compose/install/"
            )

        self.compose_cmd = compose_cmd.cmd
        self._identity = identity

    @property
    def identity(self) -> InstallationIdentity:
        if self._identity is None:
            self._identity = current_identity()
        return self._identity

    @property
    def own_project(self) -> str:
        """This installation's project name, ``fabricgym-<id8>``."""
        return f"fabricgym-{self.identity.id8}"

    @property
    def project_name(self) -> str:
        """The project this installation's stack runs under now.

        ``telemetry`` while a pre-upgrade stack from this directory still has
        containers, otherwise ``fabricgym-<id8>``. Read from Docker on each
        call, so the first ``down`` of a legacy stack switches it.
        """
        legacy = _compose_containers(f"{PROJECT_LABEL}={LEGACY_PROJECT}")
        if any(_same_dir(_labels(c).get(WORKING_DIR_LABEL, ""), self.project_dir) for c in legacy):
            return LEGACY_PROJECT
        return self.own_project

    def _cmd(self, *args: str, project: Optional[str] = None) -> list[str]:
        return [
            *self.compose_cmd,
            "-p",
            project or self.project_name,
            "-f",
            str(self.compose_file),
            *args,
        ]

    def foreign_stack(self) -> Optional[str]:
        """Describe a running telemetry stack that is not this installation's.

        Another installation's ``fabricgym-<id8>`` project (by its labels), or
        a ``telemetry`` project from another directory. Its ports are fixed
        (Prometheus on 9090), so this installation's stack cannot start
        beside it. None when there is none.
        """
        for container in _compose_containers(INSTALLATION_LABEL, PROJECT_LABEL):
            labels = _labels(container)
            if _running(container) and self.identity.label_owner(labels) is LabelOwner.OTHER:
                user = labels.get(USER_LABEL) or "unknown"
                return f"Compose project '{labels.get(PROJECT_LABEL)}', started by user {user}"
        for container in _compose_containers(f"{PROJECT_LABEL}={LEGACY_PROJECT}"):
            labels = _labels(container)
            if _running(container) and not _same_dir(
                labels.get(WORKING_DIR_LABEL, ""), self.project_dir
            ):
                owner = labels.get(USER_LABEL)
                by = f"user {owner}" if owner else "another workspace"
                return f"Compose project '{LEGACY_PROJECT}', started by {by}"
        return None

    def refuse_foreign(self) -> None:
        """Raise TelemetryError when another installation's stack holds the host's ports."""
        foreign = self.foreign_stack()
        if foreign is None:
            return
        raise TelemetryError(
            f"Another telemetry stack is running on this host: {foreign}. Its Prometheus "
            "listens on port 9090, so this installation's stack cannot start beside it. "
            "FabricGym does not stop a stack it did not start: wait until its owner stops "
            "it, or ask them to."
        )

    def _label_env(self) -> dict[str, str]:
        """The variables the compose file turns into each service's labels."""
        labels = self.identity.labels()
        return {var: labels[key] for var, key in LABEL_ENV.items()}

    @staticmethod
    def check_ports(ports: dict[str, int]) -> list[str]:
        """
        Check if ports are available for binding.

        Args:
            ports: Mapping of service name to port number

        Returns:
            List of conflict descriptions (empty if all ports are free)
        """
        conflicts = []
        for service, port in ports.items():
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    sock.bind(("localhost", port))
            except OSError:
                conflicts.append(f"Port {port} ({service}) is already in use")
        return conflicts

    def up(self, detach: bool = True, env: dict[str, str] | None = None) -> None:
        """
        Start Docker Compose stack.

        Args:
            detach: Run in detached mode (default: True)
            env: Extra environment variables for docker-compose (e.g., port overrides)

        Raises:
            TelemetryError: If start fails
        """
        logger.info("starting_docker_compose", project_dir=str(self.project_dir))

        cmd = self._cmd("up")
        if detach:
            cmd.append("-d")

        run_kwargs: dict = {
            "capture_output": True,
            "text": True,
            "check": True,
            "cwd": self.project_dir,
        }
        # The exporter mounts the installed fabricgym._results package, so it works from
        # a wheel as well as a clone (the compose file defaults to the clone's copy).
        import fabricgym._results
        from fabricgym._results.manager import ResultManager

        results_pkg = str(Path(fabricgym._results.__file__).resolve().parent)
        # The exporters mount the runs directory ResultManager would use, runs/ in the
        # results root (absolute, so a root outside the workspace still mounts).
        runs_root = (ResultManager._default_results_root()[0] / "runs").expanduser().resolve()
        # Create it as the user: Docker would make a missing bind source root-owned.
        runs_root.mkdir(parents=True, exist_ok=True)
        run_kwargs["env"] = {
            **os.environ,
            "FABRICGYM_RESULTS_PKG": results_pkg,
            "FABRICGYM_RUNS_ROOT": str(runs_root),
            **self._label_env(),
            **(env or {}),
        }

        try:
            _result = subprocess.run(cmd, **run_kwargs)

            logger.info("docker_compose_started", project_dir=str(self.project_dir))

        except subprocess.CalledProcessError as e:
            logger.error("docker_compose_up_failed", stderr=e.stderr)
            raise TelemetryError(f"Failed to start docker-compose: {e.stderr}") from e

    def down(self, remove_volumes: bool = False) -> None:
        """
        Stop and remove Docker Compose stack.

        Args:
            remove_volumes: Remove volumes (default: False)

        Raises:
            TelemetryError: If stop fails
        """
        logger.info("stopping_docker_compose", project_dir=str(self.project_dir))

        cmd = self._cmd("down")
        if remove_volumes:
            cmd.append("-v")

        try:
            _result = subprocess.run(
                cmd, capture_output=True, text=True, check=True, cwd=self.project_dir
            )

            logger.info("docker_compose_stopped", project_dir=str(self.project_dir))

        except subprocess.CalledProcessError as e:
            logger.error("docker_compose_down_failed", stderr=e.stderr)
            raise TelemetryError(f"Failed to stop docker-compose: {e.stderr}") from e

    def ps(self) -> list[dict]:
        """
        Get status of running services.

        Returns:
            List of service status dicts

        Raises:
            TelemetryError: If ps command fails
        """
        cmd = self._cmd("ps", "--format", "json")

        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, check=True, cwd=self.project_dir
            )

            # Parse JSON output (one JSON object per line)
            services = []
            for line in result.stdout.strip().split("\n"):
                if line:
                    services.append(json.loads(line))

            return services

        except (subprocess.CalledProcessError, json.JSONDecodeError) as e:
            logger.error("docker_compose_ps_failed", error=str(e))
            raise TelemetryError(f"Failed to get docker-compose status: {e}") from e

    def is_running(self) -> bool:
        """
        Check if all services in the stack are running.

        Returns:
            True if all services are running, False if any are stopped or missing
        """
        try:
            services = self.ps()
            if not services:
                return False
            return all(s.get("State") == "running" for s in services)
        except (TelemetryError, Exception):
            return False

    def restart(self, service: Optional[str] = None) -> None:
        """
        Restart services.

        Args:
            service: Specific service to restart (None = all services)

        Raises:
            TelemetryError: If restart fails
        """
        cmd = self._cmd("restart")
        if service:
            cmd.append(service)

        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True, cwd=self.project_dir)

            logger.info("docker_compose_restarted", service=service if service else "all")

        except subprocess.CalledProcessError as e:
            logger.error("docker_compose_restart_failed", error=str(e))
            raise TelemetryError(f"Failed to restart: {e.stderr}") from e
