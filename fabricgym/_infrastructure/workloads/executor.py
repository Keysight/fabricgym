"""
Executor abstraction for running commands on hosts (Docker, SSH, or local).

Provides unified interface for executing commands regardless of backend.
"""

import shutil
import subprocess
from pathlib import Path
from typing import Optional, Protocol

import structlog

from fabricgym._domain.fabric.credentials import (
    Credential,
    PasswordCredential,
    SSHAgentCredential,
    SSHKeyCredential,
)
from fabricgym._utils.docker import DockerError, docker_copy_to_container, docker_exec
from fabricgym._utils.exec_wrap import wrap_with_isolation
from fabricgym._utils.ssh import (
    SSHError,
    copy_file,
    get_interface_ip,
    ssh_exec,
)


def credential_to_ssh_args(cred: Credential) -> tuple[str | None, str | None]:
    """Translate a Credential to (username, key_path) for subprocess ssh argv.

    PasswordCredential cannot be expressed in subprocess ssh argv without a
    helper like sshpass, nor can a key passphrase (ssh would prompt for it);
    raise so the caller fails fast at executor construction rather than
    discovering the limitation under load.
    """
    if isinstance(cred, PasswordCredential):
        raise SSHError(
            f"PasswordCredential ({cred.username}) cannot be used for "
            "subprocess SSH; use SSHKeyCredential or SSHAgentCredential, "
            "or upgrade this code path to paramiko"
        )
    if isinstance(cred, SSHKeyCredential):
        if cred.passphrase:
            raise SSHError(
                f"SSHKeyCredential ({cred.username}) has a passphrase, which subprocess "
                "SSH cannot supply; load the key into an agent and use SSHAgentCredential"
            )
        return cred.username, cred.key_path
    if isinstance(cred, SSHAgentCredential):
        return cred.username, None
    raise SSHError(f"Unknown credential type: {type(cred).__name__}")


logger = structlog.get_logger(__name__)


class ExecutionError(Exception):
    """Command execution failed."""

    pass


class Executor(Protocol):
    """
    Protocol for executing commands on hosts.

    Implementations:
    - DockerExecutor: Execute via docker exec
    - SSHExecutor: Execute via SSH
    """

    def execute(self, command: str, timeout: int = 30) -> subprocess.CompletedProcess:
        """Execute command on host."""
        ...

    def execute_interactive(self, command: str) -> subprocess.Popen:
        """Execute command with interactive stdin/stdout (returns Popen for bidirectional communication)."""
        ...

    def copy_file(self, local_path: Path, remote_path: str) -> None:
        """Copy file to host."""
        ...

    def get_ip(self) -> str:
        """Get host IP address."""
        ...


class DockerExecutor:
    """
    Execute commands in Docker container.

    Example:
        >>> executor = DockerExecutor("clab-clos-host1")
        >>> result = executor.execute("hostname")
        >>> print(result.stdout)
    """

    def __init__(self, container_id: str):
        """
        Initialize executor.

        Args:
            container_id: Docker container ID or name
        """
        self.container_id = container_id

    def execute(self, command: str, timeout: int = 30) -> subprocess.CompletedProcess:
        """
        Execute command in container.

        Args:
            command: Shell command
            timeout: Timeout in seconds

        Returns:
            CompletedProcess

        Raises:
            ExecutionError: If command fails
        """
        try:
            return docker_exec(self.container_id, command, timeout=timeout, check=True)
        except DockerError as e:
            raise ExecutionError(f"Docker exec failed: {e}") from e

    def copy_file(self, local_path: Path, remote_path: str) -> None:
        """
        Copy file to container.

        Args:
            local_path: Local file path
            remote_path: Destination path in container

        Raises:
            ExecutionError: If copy fails
        """
        try:
            docker_copy_to_container(self.container_id, local_path, remote_path)
        except DockerError as e:
            raise ExecutionError(f"Docker copy failed: {e}") from e

    def execute_interactive(self, command: str) -> subprocess.Popen:
        """
        Execute command with interactive stdin/stdout pipes.

        Args:
            command: Shell command

        Returns:
            Popen object with stdin/stdout pipes

        Raises:
            ExecutionError: If command fails to start
        """
        try:
            proc = subprocess.Popen(
                ["docker", "exec", "-i", self.container_id, "sh", "-c", command],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,  # Line buffered
            )
            return proc
        except Exception as e:
            raise ExecutionError(f"Docker interactive exec failed: {e}") from e

    def get_ip(self) -> str:
        """
        Get container IP address.

        Returns:
            IP address

        Raises:
            ExecutionError: If IP cannot be determined
        """
        from fabricgym._utils.docker import get_container_ip

        ip = get_container_ip(self.container_id)
        if not ip:
            raise ExecutionError(f"Could not determine IP for container {self.container_id}")
        return ip


class SSHExecutor:
    """
    Execute commands on remote host via SSH.

    Example:
        >>> executor = SSHExecutor("user@remote-host", "eth1")
        >>> result = executor.execute("hostname")

    When ``vrf`` is set, every command is wrapped with
    ``sudo -n ip vrf exec <vrf>`` on the remote side so the workload
    runs against the VRF's routing table. The remote user must have
    passwordless sudo for ``ip``.
    """

    def __init__(
        self,
        ssh_host: str,
        interface: Optional[str],
        vrf: Optional[str] = None,
        credential: Optional[Credential] = None,
    ):
        """
        Initialize executor.

        Args:
            ssh_host: SSH connection string (user@host)
            interface: Network interface name (for IP discovery); None for a host
                with no fabric interface (a hosts-only fabric)
            vrf: Optional Linux VRF; commands are wrapped with
                ``sudo -n ip vrf exec <vrf>`` when set.
            credential: Optional ``Credential`` (SSHKeyCredential or
                SSHAgentCredential) translated at construction into
                ``(username, key_path)`` and threaded through every
                subprocess SSH/SCP call. PasswordCredential raises
                ``SSHError`` here because subprocess ssh argv cannot
                express a password without a helper.
        """
        self.ssh_host = ssh_host
        self.interface = interface
        self.vrf = vrf
        self._username: str | None = None
        self._key_path: str | None = None
        if credential is not None:
            self._username, self._key_path = credential_to_ssh_args(credential)
        self._cached_ip: Optional[str] = None

    def execute(self, command: str, timeout: int = 30) -> subprocess.CompletedProcess:
        """
        Execute command via SSH.

        Args:
            command: Shell command
            timeout: Timeout in seconds

        Returns:
            CompletedProcess

        Raises:
            ExecutionError: If command fails
        """
        try:
            return ssh_exec(
                self.ssh_host,
                wrap_with_isolation(command, self.vrf),
                timeout=timeout,
                check=True,
                username=self._username,
                key_path=self._key_path,
            )
        except SSHError as e:
            raise ExecutionError(f"SSH exec failed: {e}") from e

    def copy_file(self, local_path: Path, remote_path: str) -> None:
        """
        Copy file to remote host via SCP.

        Args:
            local_path: Local file path
            remote_path: Destination path on remote host

        Raises:
            ExecutionError: If copy fails
        """
        try:
            copy_file(
                self.ssh_host,
                local_path,
                remote_path,
                username=self._username,
                key_path=self._key_path,
            )
        except SSHError as e:
            raise ExecutionError(f"SCP failed: {e}") from e

    def execute_interactive(self, command: str) -> subprocess.Popen:
        """
        Execute command with interactive stdin/stdout pipes via SSH.

        Args:
            command: Shell command

        Returns:
            Popen object with stdin/stdout pipes

        Raises:
            ExecutionError: If command fails to start
        """
        argv: list[str] = ["ssh", "-o", "StrictHostKeyChecking=no"]
        if self._username:
            argv += ["-l", self._username]
        if self._key_path:
            argv += ["-i", self._key_path]
        argv += [self.ssh_host, wrap_with_isolation(command, self.vrf)]
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,  # Line buffered
            )
            return proc
        except Exception as e:
            raise ExecutionError(f"SSH interactive exec failed: {e}") from e

    def get_ip(self) -> str:
        """
        Get host IP address from interface.

        Returns:
            IP address

        Raises:
            ExecutionError: If IP cannot be determined
        """
        if self.interface is None:
            raise ExecutionError(
                f"{getattr(self, 'ssh_host', 'this host')} has no fabric interface (a hosts-only "
                "fabric): there is no fabric IP to look up, and the management interface is never used"
            )
        if self._cached_ip:
            return self._cached_ip

        ip = get_interface_ip(
            self.ssh_host,
            self.interface,
            username=self._username,
            key_path=self._key_path,
        )
        if not ip:
            raise ExecutionError(
                f"Could not determine IP for {self.ssh_host} interface {self.interface}"
            )

        self._cached_ip = ip
        return ip


class LocalExecutor:
    """
    Execute commands on the running host directly, without SSH.

    Drop-in replacement for ``SSHExecutor`` when the orchestrator and the
    target host are the same machine — avoids the cost and reliability
    cliffs of SSH-to-self under load (sshd MaxStartups, CPU contention with
    a saturated NIC, host-key warnings on every fresh session, etc.).

    Like ``SSHExecutor``, when ``vrf`` is set, every command is wrapped
    with ``sudo -n ip vrf exec <vrf>`` so the workload runs against the
    VRF's routing table.
    """

    def __init__(
        self,
        interface: Optional[str],
        vrf: Optional[str] = None,
    ):
        """
        Args:
            interface: Network interface name (for IP discovery via
                ``ip addr show``); None for a host with no fabric interface
                (a hosts-only fabric).
            vrf: Optional Linux VRF; commands are wrapped with
                ``sudo -n ip vrf exec <vrf>`` when set.
        """
        self.interface = interface
        self.vrf = vrf
        self._cached_ip: Optional[str] = None

    def execute(self, command: str, timeout: int = 30) -> subprocess.CompletedProcess:
        wrapped = wrap_with_isolation(command, self.vrf)
        try:
            return subprocess.run(
                ["sh", "-c", wrapped],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
            )
        except subprocess.CalledProcessError as e:
            raise ExecutionError(
                f"Local exec failed (rc={e.returncode}): {e.stderr.strip()}"
            ) from e
        except subprocess.TimeoutExpired as e:
            raise ExecutionError(f"Local exec timed out after {timeout}s") from e

    def execute_interactive(self, command: str) -> subprocess.Popen:
        wrapped = wrap_with_isolation(command, self.vrf)
        try:
            return subprocess.Popen(
                ["sh", "-c", wrapped],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except Exception as e:
            raise ExecutionError(f"Local interactive exec failed: {e}") from e

    def copy_file(self, local_path: Path, remote_path: str) -> None:
        try:
            shutil.copy(str(local_path), remote_path)
        except (OSError, shutil.SameFileError) as e:
            raise ExecutionError(f"Local copy failed: {e}") from e

    def get_ip(self) -> str:
        if self.interface is None:
            raise ExecutionError(
                f"{getattr(self, 'ssh_host', 'this host')} has no fabric interface (a hosts-only "
                "fabric): there is no fabric IP to look up, and the management interface is never used"
            )
        if self._cached_ip:
            return self._cached_ip
        # `ip -o -4 addr show <iface>` runs unprivileged in default ns.
        # VRF-enslaved NICs remain visible in default ns (VRF only constrains
        # routing, not interface visibility), so no wrap is needed.
        cmd = f"ip -o -4 addr show {self.interface}"
        try:
            result = subprocess.run(
                ["sh", "-c", cmd],
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            raise ExecutionError(
                f"Could not determine IP for interface {self.interface}: {e}"
            ) from e
        for line in result.stdout.splitlines():
            parts = line.split()
            if "inet" in parts:
                idx = parts.index("inet")
                self._cached_ip = parts[idx + 1].split("/")[0]
                return self._cached_ip
        location = f" (VRF {self.vrf})" if self.vrf else ""
        raise ExecutionError(f"No IPv4 address on interface {self.interface}{location}")
