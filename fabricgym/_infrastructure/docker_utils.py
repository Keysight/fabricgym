"""
Utilities for Docker Compose command detection.

Only the modern 'docker compose' plugin is supported.
The legacy standalone 'docker-compose' binary is not supported.
"""

import subprocess
from typing import Optional

import structlog

logger = structlog.get_logger(__name__)


class DockerComposeCommand:
    """
    Detected docker compose command configuration.

    Attributes:
        cmd: Base command (always ["docker", "compose"])
        version: Version string
    """

    def __init__(self, cmd: list[str], version: str):
        self.cmd = cmd
        self.version = version


def detect_docker_compose() -> Optional[DockerComposeCommand]:
    """
    Detect the modern 'docker compose' plugin.

    Only 'docker compose' (V2 plugin) is supported. The legacy standalone
    'docker-compose' binary is not supported.

    Returns:
        DockerComposeCommand if 'docker compose' plugin is available, None otherwise

    Example:
        >>> cmd_info = detect_docker_compose()
        >>> if cmd_info:
        ...     subprocess.run([*cmd_info.cmd, "up", "-d"])
    """
    try:
        result = subprocess.run(
            ["docker", "compose", "version"], capture_output=True, text=True, timeout=2
        )
        if result.returncode == 0:
            version = result.stdout.strip()
            logger.debug("docker_compose_detected", cmd="docker compose", version=version)
            return DockerComposeCommand(cmd=["docker", "compose"], version=version)
    except (subprocess.SubprocessError, FileNotFoundError, subprocess.TimeoutExpired):
        pass

    logger.error("docker_compose_not_found")
    return None


def has_legacy_docker_compose() -> bool:
    """
    Check if the legacy standalone 'docker-compose' binary is installed.

    Used to provide a more helpful error message when 'docker compose' is
    not available but the legacy binary is.

    Returns:
        True if 'docker-compose' binary is available
    """
    try:
        result = subprocess.run(
            ["docker-compose", "--version"], capture_output=True, text=True, timeout=2
        )
        return result.returncode == 0
    except (subprocess.SubprocessError, FileNotFoundError, subprocess.TimeoutExpired):
        return False
