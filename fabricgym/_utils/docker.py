"""
Docker utilities for container operations.

Provides type-safe Docker exec for executing commands in containerlab containers.
"""

import subprocess
from pathlib import Path
from typing import Optional

import structlog

logger = structlog.get_logger(__name__)


class DockerError(Exception):
    """Docker operation failed."""

    pass


def docker_exec(
    container_id: str,
    command: str,
    timeout: int = 30,
    capture_output: bool = True,
    check: bool = False,
    workdir: Optional[str] = None,
) -> subprocess.CompletedProcess:
    """
    Execute command in Docker container.

    Args:
        container_id: Container ID or name
        command: Shell command to execute
        timeout: Command timeout in seconds (default: 30)
        capture_output: Capture stdout/stderr (default: True)
        check: Raise DockerError on non-zero exit (default: False)
        workdir: Working directory for command (optional)

    Returns:
        CompletedProcess with returncode, stdout, stderr

    Raises:
        DockerError: If check=True and command fails
        subprocess.TimeoutExpired: If command exceeds timeout

    Example:
        >>> result = docker_exec("clab-clos-host1", "hostname")
        >>> print(result.stdout.strip())
        clab-clos-host1
    """
    docker_cmd = ["docker", "exec"]

    if workdir:
        docker_cmd.extend(["-w", workdir])

    docker_cmd.extend([container_id, "sh", "-c", command])

    logger.debug(
        "docker_exec",
        container=container_id,
        command=command[:100],  # Truncate long commands
        timeout=timeout,
    )

    try:
        result = subprocess.run(
            docker_cmd,
            capture_output=capture_output,
            text=True,
            timeout=timeout,
            check=False,  # Handle errors ourselves
        )

        if result.returncode != 0:
            logger.warning(
                "docker_command_failed",
                container=container_id,
                returncode=result.returncode,
                stderr=result.stderr[:200] if result.stderr else None,
            )

            if check:
                raise DockerError(
                    f"Docker exec failed in {container_id} (rc={result.returncode}): {result.stderr}"
                )

        return result

    except subprocess.TimeoutExpired as e:
        logger.error("docker_timeout", container=container_id, timeout=timeout)
        if check:
            raise DockerError(f"Docker exec timed out after {timeout}s in {container_id}") from e
        raise


def docker_copy_to_container(
    container_id: str, local_path: Path, container_path: str, timeout: int = 30
) -> None:
    """
    Copy file from host to container.

    Args:
        container_id: Container ID or name
        local_path: Local file path
        container_path: Destination path in container
        timeout: Transfer timeout in seconds

    Raises:
        DockerError: If copy fails

    Example:
        >>> docker_copy_to_container(
        ...     "clab-clos-host1",
        ...     Path("script.py"),
        ...     "/tmp/script.py"
        ... )
    """
    if not local_path.exists():
        raise DockerError(f"Local file not found: {local_path}")

    docker_cmd = ["docker", "cp", str(local_path), f"{container_id}:{container_path}"]

    logger.debug(
        "docker_copy",
        container=container_id,
        local_path=str(local_path),
        container_path=container_path,
    )

    try:
        result = subprocess.run(
            docker_cmd, capture_output=True, text=True, timeout=timeout, check=False
        )

        if result.returncode != 0:
            logger.error(
                "docker_copy_failed",
                container=container_id,
                local_path=str(local_path),
                stderr=result.stderr,
            )
            raise DockerError(
                f"Failed to copy {local_path} to {container_id}:{container_path}: {result.stderr}"
            )

        logger.info(
            "file_copied_to_container",
            container=container_id,
            local_path=str(local_path),
            container_path=container_path,
        )

    except subprocess.TimeoutExpired as e:
        logger.error("docker_copy_timeout", container=container_id, timeout=timeout)
        raise DockerError(f"Docker copy timed out after {timeout}s") from e


def get_container_ip(container_id: str) -> Optional[str]:
    """
    Get container's IP address.

    Args:
        container_id: Container ID or name

    Returns:
        IP address string or None if not found

    Example:
        >>> ip = get_container_ip("clab-clos-host1")
        >>> print(ip)  # "10.0.1.1"
    """
    command = "hostname -I | awk '{print $1}'"

    result = docker_exec(container_id, command, timeout=5, check=False)

    if result.returncode == 0 and result.stdout.strip():
        ip: str = result.stdout.strip()
        logger.debug("container_ip_discovered", container=container_id, ip=ip)
        return ip

    logger.warning("container_ip_not_found", container=container_id)
    return None
