"""Credential-aware SSH executor for physical device management."""

from __future__ import annotations

import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, cast

import paramiko
import structlog

from fabricgym._domain.fabric.credentials import (
    GnmiMtlsCredential,
    PasswordCredential,
    SSHAgentCredential,
    SSHCapableCredential,
    SSHKeyCredential,
)
from fabricgym._utils.exec_wrap import wrap_with_isolation
from fabricgym._utils.ssh import ssh_run_commands

if TYPE_CHECKING:
    from fabricgym._infrastructure.fabric.nos_adapter import NodeSession

logger = structlog.get_logger(__name__)

Credential = SSHCapableCredential

# Switch control planes under load shed incoming SSH connections by
# closing them before sending the banner ("Error reading SSH protocol
# banner" / EOFError). Those drops happen before any command runs, so
# retrying the connect is always safe.
_CONNECT_ATTEMPTS = 3
_CONNECT_RETRY_DELAY_S = 2.0


def _is_pre_banner_drop(exc: Exception) -> bool:
    """True when *exc* is a transient pre-banner connection drop."""
    return isinstance(exc, EOFError) or "banner" in str(exc).lower()


class SSHConnectFailure(paramiko.SSHException):
    """SSH connection could not be established after exhausting retries.

    Carries the host and attempt count — paramiko's own banner-error
    message has neither, so an operator can't tell which node dropped
    the connection. Subclasses ``paramiko.SSHException`` so existing
    broad handlers keep working; callers that present errors to humans
    (e.g. the deploy CLI) catch this type to print the message without
    a traceback.
    """

    def __init__(self, host: str, attempts: int, reason: Exception | str) -> None:
        super().__init__(f"SSH connection to {host} failed after {attempts} attempts: {reason}")
        self.host = host
        self.attempts = attempts


def require_ssh(session: NodeSession) -> ManagedSSHExecutor:
    """Narrow a driver-owned session to the SSH executor an SSH driver opened.

    For SSH drivers only, at the point they run commands on a session they
    opened themselves. A static narrowing, not a runtime check, so a test
    double that stands in for the executor passes through.

    Since: v1.0.0

    Args:
        session: A session the driver's own `open_session` returned.
    """
    return cast("ManagedSSHExecutor", session)


def open_ssh_session(
    driver: str,
    *,
    host: str,
    credential: PasswordCredential | SSHKeyCredential | SSHAgentCredential | GnmiMtlsCredential,
    vrf: str | None,
) -> ManagedSSHExecutor:
    """Open the SSH session an SSH driver's `open_session` returns.

    *driver* names the driver in the refusal message. Any credential type
    is accepted so a driver can pass its `open_session` argument through;
    one SSH cannot log in with is refused.

    Since: v1.0.0

    Args:
        driver: The driver's name, as the refusal message shows it.
        host: Address to dial: the node's control address, else its host.
        credential: The credential `open_session` was given.
        vrf: VRF the SSH connection runs in, or ``None`` for the default.

    Raises:
        ValueError: The credential is not one SSH can log in with.
    """
    if isinstance(credential, GnmiMtlsCredential):
        raise ValueError(
            f"The {driver} driver opens SSH sessions and cannot use a "
            f"{type(credential).__name__} credential"
        )
    return ManagedSSHExecutor(host=host, credential=credential, vrf=vrf)


class ManagedSSHExecutor:
    """SSH executor using credentials from the credential store.

    All methods use paramiko for credential-aware SSH connections.

    Since: v1.0.0
    """

    def __init__(
        self,
        host: str,
        credential: Credential,
        port: int = 22,
        vrf: str | None = None,
    ) -> None:
        self._host = host
        self._credential = credential
        self._port = port
        self._vrf = vrf
        self._client: paramiko.SSHClient | None = None

    @property
    def host(self) -> str:
        """Address this executor dials: the node's control address, else its host."""
        return self._host

    @property
    def username(self) -> str:
        """Login user, taken from the credential."""
        return self._credential.username

    def _ssh_kwargs(self) -> dict:
        kwargs: dict = {
            "user": self._credential.username,
            "port": self._port,
            "password": None,
            "key_path": None,
            "passphrase": None,
        }
        if isinstance(self._credential, PasswordCredential):
            kwargs["password"] = self._credential.password
        elif isinstance(self._credential, SSHKeyCredential):
            kwargs["key_path"] = self._credential.key_path
            kwargs["passphrase"] = self._credential.passphrase
        return kwargs

    def _connect(self) -> paramiko.SSHClient:
        """Create a paramiko SSH connection, retrying pre-banner drops.

        Deterministic failures (auth, host key, unreachable) raise
        immediately; only transient pre-banner connection drops retry.
        """
        for attempt in range(1, _CONNECT_ATTEMPTS + 1):
            try:
                return self._connect_once()
            except (paramiko.SSHException, EOFError) as exc:
                if not _is_pre_banner_drop(exc):
                    raise
                if attempt == _CONNECT_ATTEMPTS:
                    raise SSHConnectFailure(self._host, attempt, exc) from exc
                logger.warning(
                    "ssh_connect_retry",
                    host=self._host,
                    attempt=attempt,
                    max_attempts=_CONNECT_ATTEMPTS,
                    error=str(exc),
                )
                time.sleep(_CONNECT_RETRY_DELAY_S)
        raise AssertionError("unreachable")

    def _connect_once(self) -> paramiko.SSHClient:
        """Create a paramiko SSH connection with credential injection."""
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        connect_kwargs: dict = {
            "hostname": self._host,
            "port": self._port,
            "username": self._credential.username,
            "timeout": 10,
        }
        # Pin paramiko to the credential's auth method. Otherwise its defaults
        # (allow_agent=True, look_for_keys=True) offer every agent/on-disk key
        # before the configured credential, which trips sshd's MaxAuthTries
        # (commonly 6) on switches before the right one is even attempted.
        if isinstance(self._credential, PasswordCredential):
            connect_kwargs["password"] = self._credential.password
            connect_kwargs["allow_agent"] = False
            connect_kwargs["look_for_keys"] = False
        elif isinstance(self._credential, SSHKeyCredential):
            connect_kwargs["key_filename"] = str(Path(self._credential.key_path).expanduser())
            if self._credential.passphrase:
                connect_kwargs["passphrase"] = self._credential.passphrase
            connect_kwargs["allow_agent"] = False
            connect_kwargs["look_for_keys"] = False
        # SSHAgentCredential: leave defaults so paramiko discovers the running
        # agent via SSH_AUTH_SOCK.
        with self._maybe_override_agent_socket():
            client.connect(**connect_kwargs)
        return client

    def _get_client(self) -> paramiko.SSHClient:
        """Return the cached SSH connection, dialing a new one if needed.

        Bulk callers (e.g. before-snapshot capture: ~2 commands per
        interface) issue dozens of commands back-to-back; a fresh
        TCP+KEX+auth cycle per command takes seconds on a loaded switch
        control plane and each extra cycle is another chance to hit a
        switch-side pre-banner connection drop.
        """
        if self._client is not None:
            transport = self._client.get_transport()
            if transport is not None and transport.is_active():
                return self._client
            self._client.close()
            self._client = None
        self._client = self._connect()
        return self._client

    def close(self) -> None:
        """Close the cached SSH connection, if any. Safe to call repeatedly."""
        if self._client is not None:
            self._client.close()
            self._client = None

    @contextmanager
    def _maybe_override_agent_socket(self) -> Iterator[None]:
        """Temporarily set ``SSH_AUTH_SOCK`` if the credential pins one.

        Paramiko reads ``SSH_AUTH_SOCK`` from the environment when discovering
        the agent. Some setups (e.g. 1Password on macOS) expose keys via a
        non-default socket path; ``SSHAgentCredential.agent_socket`` lets the
        operator pin that path declaratively.
        """
        if not isinstance(self._credential, SSHAgentCredential):
            yield
            return
        if not self._credential.agent_socket:
            yield
            return
        prior = os.environ.get("SSH_AUTH_SOCK")
        os.environ["SSH_AUTH_SOCK"] = str(Path(self._credential.agent_socket).expanduser())
        try:
            yield
        finally:
            if prior is None:
                os.environ.pop("SSH_AUTH_SOCK", None)
            else:
                os.environ["SSH_AUTH_SOCK"] = prior

    def execute(self, command: str, timeout: int = 60) -> bool:
        """Execute command via paramiko. Raises RuntimeError on failure."""
        success = ssh_run_commands(
            host=self._host,
            commands=[wrap_with_isolation(command, self._vrf)],
            timeout=timeout,
            **self._ssh_kwargs(),
        )
        if not success:
            raise RuntimeError(f"SSH command failed on {self._host}: {command}")
        return True

    def execute_batch(self, commands: list[str], timeout: int = 60) -> bool:
        """Execute multiple commands in a single paramiko session. Raises RuntimeError on failure."""
        success = ssh_run_commands(
            host=self._host,
            commands=[wrap_with_isolation(c, self._vrf) for c in commands],
            timeout=timeout,
            **self._ssh_kwargs(),
        )
        if not success:
            raise RuntimeError(f"SSH batch execution failed on {self._host}")
        return True

    def execute_single(self, command: str, timeout: int = 30) -> subprocess.CompletedProcess:
        """Execute single command and capture stdout/stderr via paramiko.

        The underlying connection is cached on the executor and reused by
        subsequent calls; use :meth:`close` to release it.
        """
        client = self._get_client()
        wrapped = wrap_with_isolation(command, self._vrf)
        _, stdout_ch, stderr_ch = client.exec_command(wrapped, timeout=timeout)
        stdout = stdout_ch.read().decode()
        stderr = stderr_ch.read().decode()
        returncode = stdout_ch.channel.recv_exit_status()
        return subprocess.CompletedProcess(
            args=command, returncode=returncode, stdout=stdout, stderr=stderr
        )

    def execute_single_with_prompt(
        self,
        command: str,
        prompt_re: str | re.Pattern[str],
        response: str,
        *,
        timeout: int = 60,
        prompt_timeout: float = 10.0,
        poll_interval: float = 0.05,
    ) -> subprocess.CompletedProcess:
        """Execute *command*; wait for *prompt_re* to appear in the remote
        output, then write *response* (a newline is appended if missing) and
        capture the remainder.

        Mirrors a human SSHing in and answering an interactive prompt --
        we don't eagerly pre-send the answer (which can be lost when the
        remote flushes stdin or toggles TTY modes), we wait for the prompt
        to actually appear in stdout/stderr first.

        Raises ``RuntimeError`` if the command exits before the prompt is
        seen (suggests the prompt regex is wrong or the command didn't
        prompt at all) or if *prompt_timeout* elapses.
        """
        pattern = re.compile(prompt_re) if isinstance(prompt_re, str) else prompt_re

        client = self._get_client()
        wrapped = wrap_with_isolation(command, self._vrf)
        stdin_ch, stdout_ch, stderr_ch = client.exec_command(wrapped, timeout=timeout)
        channel = stdout_ch.channel

        stdout_buf = b""
        stderr_buf = b""
        deadline = time.monotonic() + prompt_timeout
        while True:
            progressed = False
            if channel.recv_ready():
                stdout_buf += channel.recv(4096)
                progressed = True
            if channel.recv_stderr_ready():
                stderr_buf += channel.recv_stderr(4096)
                progressed = True
            text = stdout_buf.decode(errors="replace") + stderr_buf.decode(errors="replace")
            if pattern.search(text):
                break
            if channel.exit_status_ready() and not progressed:
                # Command finished without printing the prompt. Drain
                # any final bytes so the error includes them.
                while channel.recv_ready():
                    stdout_buf += channel.recv(4096)
                while channel.recv_stderr_ready():
                    stderr_buf += channel.recv_stderr(4096)
                raise RuntimeError(
                    f"command exited before prompt {pattern.pattern!r} appeared on "
                    f"{self._host}: stdout={stdout_buf[:200]!r} "
                    f"stderr={stderr_buf[:200]!r}"
                )
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"timed out after {prompt_timeout}s waiting for prompt "
                    f"{pattern.pattern!r} on {self._host}. stdout so far: "
                    f"{stdout_buf[:200]!r}"
                )
            if not progressed:
                time.sleep(poll_interval)

        if not response.endswith("\n"):
            response += "\n"
        stdin_ch.write(response)
        stdin_ch.flush()
        channel.shutdown_write()

        stdout_buf += stdout_ch.read()
        stderr_buf += stderr_ch.read()
        returncode = channel.recv_exit_status()
        return subprocess.CompletedProcess(
            args=command,
            returncode=returncode,
            stdout=stdout_buf.decode(errors="replace"),
            stderr=stderr_buf.decode(errors="replace"),
        )
