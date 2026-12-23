"""
SSH utilities for remote command execution.

Provides type-safe SSH execution for remote workload coordination on physical
hardware (lab hosts, bare metal, etc.) and containerlab topology nodes.
"""

import os
import subprocess
from pathlib import Path
from typing import Optional, Tuple

import paramiko
import structlog

logger = structlog.get_logger(__name__)


class SSHError(Exception):
    """SSH operation failed."""

    pass


def ssh_exec(
    host: str,
    command: str,
    timeout: int = 30,
    capture_output: bool = True,
    check: bool = False,
    *,
    username: str | None = None,
    key_path: str | None = None,
) -> subprocess.CompletedProcess:
    """
    Execute command on remote host via SSH.

    Args:
        host: SSH host (user@hostname or hostname)
        command: Shell command to execute
        timeout: Command timeout in seconds (default: 30)
        capture_output: Capture stdout/stderr (default: True)
        check: Raise SSHError on non-zero exit (default: False)
        username: Optional SSH username; appended as ``-l <username>`` to argv
            when provided. Keyword-only to preserve backwards compatibility
            with existing positional call sites.
        key_path: Optional path to an SSH private key; appended as
            ``-i <key_path>`` to argv when provided. Keyword-only.

    Returns:
        CompletedProcess with returncode, stdout, stderr

    Raises:
        SSHError: If check=True and command fails
        subprocess.TimeoutExpired: If command exceeds timeout

    Example:
        >>> result = ssh_exec("user@remote-host", "hostname")
        >>> if result.returncode == 0:
        ...     print(result.stdout.strip())
    """
    ssh_cmd = [
        "ssh",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "ConnectTimeout=10",
    ]
    if username is not None:
        ssh_cmd.extend(["-l", username])
    if key_path is not None:
        ssh_cmd.extend(["-i", key_path])
    ssh_cmd.extend([host, command])

    logger.debug(
        "ssh_exec",
        host=host,
        command=command[:100],  # Truncate long commands
        timeout=timeout,
    )

    try:
        result = subprocess.run(
            ssh_cmd,
            capture_output=capture_output,
            text=True,
            timeout=timeout,
            check=False,  # We handle errors ourselves
        )

        if result.returncode != 0:
            logger.warning(
                "ssh_command_failed",
                host=host,
                returncode=result.returncode,
                stderr=result.stderr[:200] if result.stderr else None,
            )

            if check:
                raise SSHError(
                    f"SSH command failed on {host} (rc={result.returncode}): {result.stderr}"
                )

        return result

    except subprocess.TimeoutExpired as e:
        logger.error("ssh_timeout", host=host, timeout=timeout)
        if check:
            raise SSHError(f"SSH command timed out after {timeout}s on {host}") from e
        raise


def get_interface_ip(
    host: str,
    interface: str,
    ip_version: int = 4,
    *,
    username: str | None = None,
    key_path: str | None = None,
) -> Optional[str]:
    """
    Get IP address from specific interface on remote host.

    Args:
        host: SSH host
        interface: Network interface name (e.g., enp79s0f1np1)
        ip_version: IP version 4 or 6 (default: 4)
        username: Optional SSH username, threaded through to ``ssh_exec``.
            Keyword-only to preserve backwards compatibility with existing
            positional call sites.
        key_path: Optional path to an SSH private key, threaded through to
            ``ssh_exec``. Keyword-only.

    Returns:
        IP address string (without CIDR suffix) or None if not found

    Example:
        >>> ip = get_interface_ip("user@host", "eth1")
        >>> print(ip)  # "10.0.1.1" or None
    """
    if ip_version not in (4, 6):
        raise ValueError(f"ip_version must be 4 or 6, got {ip_version}")

    ip_flag = "-4" if ip_version == 4 else "-6"
    command = f"ip {ip_flag} addr show {interface}"

    result = ssh_exec(host, command, timeout=10, check=False, username=username, key_path=key_path)

    if result.returncode != 0:
        logger.warning(
            "interface_query_failed", host=host, interface=interface, stderr=result.stderr
        )
        return None

    # Parse output for inet/inet6 line
    # IPv4: "inet 10.0.1.1/24 brd 10.0.1.255 scope global enp79s0f1np1"
    # IPv6: "inet6 2002::1/64 scope global"
    search_prefix = "inet " if ip_version == 4 else "inet6 "

    for line in result.stdout.splitlines():
        if search_prefix in line:
            # Skip link-local IPv6 addresses (fe80::)
            if ip_version == 6 and "fe80::" in line:
                continue

            parts = line.strip().split()
            if len(parts) >= 2:
                ip_with_cidr = parts[1]
                ip: str = ip_with_cidr.split("/")[0]

                logger.debug("interface_ip_discovered", host=host, interface=interface, ip=ip)
                return ip

    logger.warning("interface_no_ip", host=host, interface=interface, ip_version=ip_version)
    return None


def verify_interface_up(
    host: str,
    interface: str,
    *,
    username: str | None = None,
    key_path: str | None = None,
) -> Tuple[bool, str]:
    """
    Check if network interface is administratively up.

    Args:
        host: SSH host
        interface: Network interface name
        username: Optional SSH username, threaded through to ``ssh_exec``.
            Keyword-only to preserve backwards compatibility.
        key_path: Optional path to an SSH private key, threaded through to
            ``ssh_exec``. Keyword-only.

    Returns:
        Tuple of (is_up: bool, status_message: str)

    Example:
        >>> is_up, msg = verify_interface_up("user@host", "eth1")
        >>> if not is_up:
        ...     print(f"Interface down: {msg}")
    """
    command = f"ip link show {interface}"

    result = ssh_exec(host, command, timeout=10, check=False, username=username, key_path=key_path)

    if result.returncode != 0:
        return False, f"Interface {interface} not found: {result.stderr.strip()}"

    # Parse output for state
    # Expected: "2: enp79s0f1np1: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 ..."
    for line in result.stdout.splitlines():
        if interface in line:
            if "UP" in line and "state UP" in line:
                return True, f"Interface {interface} is UP"
            elif "DOWN" in line:
                return False, f"Interface {interface} is DOWN"
            else:
                return False, f"Interface {interface} state unknown: {line}"

    return False, f"Could not parse interface status for {interface}"


def copy_file(
    host: str,
    local_path: Path,
    remote_path: str,
    timeout: int = 30,
    *,
    username: str | None = None,
    key_path: str | None = None,
) -> None:
    """
    Copy local file to remote host via scp.

    Args:
        host: SSH host
        local_path: Local file path
        remote_path: Remote destination path
        timeout: Transfer timeout in seconds (default: 30)
        username: Optional SSH username. When provided, the destination is
            rewritten from ``host:remote_path`` to ``username@host:remote_path``
            so scp authenticates as that user. Keyword-only to preserve
            backwards compatibility with existing positional call sites.
        key_path: Optional path to an SSH private key; appended as
            ``-i <key_path>`` to the scp argv when provided. Keyword-only.

    Raises:
        SSHError: If copy fails

    Example:
        >>> copy_file(
        ...     "user@host",
        ...     Path("script.py"),
        ...     "/tmp/script.py"
        ... )
    """
    if not local_path.exists():
        raise SSHError(f"Local file not found: {local_path}")

    scp_cmd = [
        "scp",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "ConnectTimeout=10",
    ]
    if key_path is not None:
        scp_cmd.extend(["-i", key_path])
    destination = (
        f"{username}@{host}:{remote_path}" if username is not None else f"{host}:{remote_path}"
    )
    scp_cmd.extend([str(local_path), destination])

    logger.debug("scp_file", host=host, local_path=str(local_path), remote_path=remote_path)

    try:
        result = subprocess.run(
            scp_cmd, capture_output=True, text=True, timeout=timeout, check=False
        )

        if result.returncode != 0:
            logger.error(
                "scp_failed",
                host=host,
                local_path=str(local_path),
                remote_path=remote_path,
                stderr=result.stderr,
            )
            raise SSHError(f"Failed to copy {local_path} to {host}:{remote_path}: {result.stderr}")

        logger.info("file_copied", host=host, local_path=str(local_path), remote_path=remote_path)

    except subprocess.TimeoutExpired as e:
        logger.error("scp_timeout", host=host, timeout=timeout)
        raise SSHError(f"File copy timed out after {timeout}s") from e


def discover_all_ips(
    host: str,
    interfaces: list[str],
    ip_version: int = 4,
    *,
    username: str | None = None,
    key_path: str | None = None,
) -> dict[str, Optional[str]]:
    """
    Discover IPs for multiple interfaces.

    Args:
        host: SSH host
        interfaces: List of interface names
        ip_version: IP version 4 or 6 (default: 4)
        username: Optional SSH username, threaded through to
            ``get_interface_ip`` for each interface. Keyword-only.
        key_path: Optional path to an SSH private key, threaded through to
            ``get_interface_ip`` for each interface. Keyword-only.

    Returns:
        Dict mapping interface name to IP address (or None if not found)

    Example:
        >>> ips = discover_all_ips("user@host", ["eth0", "eth1"])
        >>> print(ips)
        {'eth0': '10.0.1.1', 'eth1': '10.0.1.2'}
    """
    result = {}

    for interface in interfaces:
        ip = get_interface_ip(host, interface, ip_version, username=username, key_path=key_path)
        result[interface] = ip

        if ip:
            logger.info("ip_discovered", host=host, interface=interface, ip=ip)
        else:
            logger.warning("no_ip_found", host=host, interface=interface)

    return result


def verify_all_interfaces(
    host: str,
    interfaces: list[str],
    *,
    username: str | None = None,
    key_path: str | None = None,
) -> Tuple[bool, list[str]]:
    """
    Verify all interfaces are up.

    Args:
        host: SSH host
        interfaces: List of interface names
        username: Optional SSH username, threaded through to
            ``verify_interface_up`` for each interface. Keyword-only.
        key_path: Optional path to an SSH private key, threaded through to
            ``verify_interface_up`` for each interface. Keyword-only.

    Returns:
        Tuple of (all_up: bool, error_messages: list[str])

    Example:
        >>> all_up, errors = verify_all_interfaces("user@host", ["eth0", "eth1"])
        >>> if not all_up:
        ...     for error in errors:
        ...         print(error)
    """
    errors = []

    for interface in interfaces:
        is_up, msg = verify_interface_up(host, interface, username=username, key_path=key_path)
        if not is_up:
            errors.append(msg)
            logger.warning("interface_down", host=host, interface=interface, message=msg)
        else:
            logger.debug("interface_up", host=host, interface=interface)

    all_up = len(errors) == 0
    return all_up, errors


def ssh_run_commands(
    host: str,
    commands: list[str],
    user: str = "admin",
    password: str | None = None,
    key_path: str | None = None,
    port: int = 22,
    timeout: int = 60,
    connect_timeout: int = 10,
    passphrase: str | None = None,
) -> bool:
    """
    Run a list of commands over a single SSH session using paramiko.

    Supports password or key-based authentication. Does not persist host keys.

    Args:
        host: Hostname or IP to connect to
        commands: List of shell commands to execute sequentially
        user: SSH username (default: "admin")
        password: SSH password (used if key_path not provided)
        key_path: Path to SSH private key (takes priority over password)
        port: SSH port (default: 22)
        timeout: Per-command timeout in seconds (default: 60)
        connect_timeout: Connection timeout in seconds (default: 10)
        passphrase: Passphrase that decrypts the key at key_path, if encrypted

    Returns:
        True if all commands succeeded, False if any command failed

    Raises:
        SSHError: If SSH connection fails

    Example:
        >>> ssh_run_commands(
        ...     "clab-topo-leaf1",
        ...     ["sudo config interface ip add Ethernet4 10.0.0.2/31"],
        ...     password="admin",
        ... )
    """
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.WarningPolicy())

    try:
        connect_kwargs: dict = {
            "hostname": host,
            "port": port,
            "username": user,
            "timeout": connect_timeout,
            "allow_agent": False,
            "look_for_keys": False,
        }

        if key_path and os.path.exists(key_path):
            logger.debug("ssh_connect", host=host, auth="key", key_path=key_path)
            connect_kwargs["key_filename"] = key_path
            if passphrase:
                connect_kwargs["passphrase"] = passphrase
        elif password:
            logger.debug("ssh_connect", host=host, auth="password", user=user)
            connect_kwargs["password"] = password
        else:
            raise SSHError(f"No authentication method provided for {host}")

        try:
            client.connect(**connect_kwargs)
        except paramiko.AuthenticationException as e:
            raise SSHError(f"Authentication failed for {user}@{host}: {e}") from e
        except paramiko.SSHException as e:
            raise SSHError(f"SSH error connecting to {host}: {e}") from e
        except OSError as e:
            raise SSHError(f"Connection error to {host}: {e}") from e

        for cmd in commands:
            logger.debug("ssh_run_command", host=host, command=cmd[:100])
            try:
                stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
                exit_code = stdout.channel.recv_exit_status()
                if exit_code != 0:
                    stderr_text = stderr.read().decode("utf-8", errors="replace").strip()
                    logger.warning(
                        "ssh_command_failed",
                        host=host,
                        command=cmd[:100],
                        exit_code=exit_code,
                        stderr=stderr_text[:200],
                    )
                    return False
            except Exception as e:
                logger.warning("ssh_command_error", host=host, command=cmd[:100], error=str(e))
                return False
        return True
    finally:
        client.close()
