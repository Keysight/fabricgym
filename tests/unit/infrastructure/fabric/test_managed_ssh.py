"""Unit tests for ManagedSSHExecutor."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import paramiko
import pytest

from fabricgym._domain.fabric.credentials import PasswordCredential, SSHKeyCredential
from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor, SSHConnectFailure


@pytest.fixture
def password_cred() -> PasswordCredential:
    return PasswordCredential(username="admin", password="secret")


@pytest.fixture
def key_cred() -> SSHKeyCredential:
    return SSHKeyCredential(username="deploy", key_path="/home/user/.ssh/id_rsa")


@pytest.fixture
def executor_password(password_cred: PasswordCredential) -> ManagedSSHExecutor:
    return ManagedSSHExecutor(host="192.168.1.1", credential=password_cred)


@pytest.fixture
def executor_key(key_cred: SSHKeyCredential) -> ManagedSSHExecutor:
    return ManagedSSHExecutor(host="192.168.1.2", credential=key_cred, port=2222)


class TestManagedSSHExecutorProperties:
    def test_host_property(self, executor_password: ManagedSSHExecutor) -> None:
        assert executor_password.host == "192.168.1.1"

    def test_username_from_password_credential(self, executor_password: ManagedSSHExecutor) -> None:
        assert executor_password.username == "admin"

    def test_username_from_key_credential(self, executor_key: ManagedSSHExecutor) -> None:
        assert executor_key.username == "deploy"


class TestManagedSSHExecutorSshKwargs:
    def test_password_credential_kwargs(self, executor_password: ManagedSSHExecutor) -> None:
        kwargs = executor_password._ssh_kwargs()
        assert kwargs["user"] == "admin"
        assert kwargs["password"] == "secret"
        assert kwargs["key_path"] is None
        assert kwargs["port"] == 22

    def test_key_credential_kwargs(self, executor_key: ManagedSSHExecutor) -> None:
        kwargs = executor_key._ssh_kwargs()
        assert kwargs["user"] == "deploy"
        assert kwargs["key_path"] == "/home/user/.ssh/id_rsa"
        assert kwargs["password"] is None
        assert kwargs["port"] == 2222


class TestManagedSSHExecutorExecute:
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ssh_run_commands")
    def test_execute_with_password_credential_passes_correct_kwargs(
        self, mock_ssh: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_ssh.return_value = True
        result = executor_password.execute("hostname")

        assert result is True
        mock_ssh.assert_called_once_with(
            host="192.168.1.1",
            commands=["hostname"],
            timeout=60,
            user="admin",
            password="secret",
            key_path=None,
            passphrase=None,
            port=22,
        )

    @patch("fabricgym._infrastructure.fabric.managed_ssh.ssh_run_commands")
    def test_execute_with_key_credential_passes_key_path(
        self, mock_ssh: MagicMock, executor_key: ManagedSSHExecutor
    ) -> None:
        mock_ssh.return_value = True
        result = executor_key.execute("uptime")

        assert result is True
        mock_ssh.assert_called_once_with(
            host="192.168.1.2",
            commands=["uptime"],
            timeout=60,
            user="deploy",
            password=None,
            key_path="/home/user/.ssh/id_rsa",
            passphrase=None,
            port=2222,
        )

    @patch("fabricgym._infrastructure.fabric.managed_ssh.ssh_run_commands")
    def test_execute_raises_runtime_error_on_failure(
        self, mock_ssh: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_ssh.return_value = False
        with pytest.raises(RuntimeError, match="SSH command failed on 192.168.1.1"):
            executor_password.execute("bad-command")

    @patch("fabricgym._infrastructure.fabric.managed_ssh.ssh_run_commands")
    def test_execute_custom_timeout(
        self, mock_ssh: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_ssh.return_value = True
        executor_password.execute("sleep 10", timeout=120)

        _, call_kwargs = mock_ssh.call_args
        assert call_kwargs["timeout"] == 120


class TestManagedSSHExecutorExecuteBatch:
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ssh_run_commands")
    def test_execute_batch_calls_ssh_run_commands_with_multiple_commands(
        self, mock_ssh: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_ssh.return_value = True
        commands = ["cmd1", "cmd2", "cmd3"]
        result = executor_password.execute_batch(commands)

        assert result is True
        mock_ssh.assert_called_once_with(
            host="192.168.1.1",
            commands=commands,
            timeout=60,
            user="admin",
            password="secret",
            key_path=None,
            passphrase=None,
            port=22,
        )

    @patch("fabricgym._infrastructure.fabric.managed_ssh.ssh_run_commands")
    def test_execute_batch_raises_runtime_error_on_failure(
        self, mock_ssh: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_ssh.return_value = False
        with pytest.raises(RuntimeError, match="SSH batch execution failed on 192.168.1.1"):
            executor_password.execute_batch(["cmd1", "cmd2"])


class TestManagedSSHExecutorExecuteSingle:
    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_execute_single_returns_completed_process(
        self, mock_paramiko: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_paramiko.AutoAddPolicy.return_value = MagicMock()

        mock_stdout = MagicMock()
        mock_stdout.read.return_value = b"hostname-output\n"
        mock_stdout.channel.recv_exit_status.return_value = 0
        mock_stderr = MagicMock()
        mock_stderr.read.return_value = b""
        mock_client.exec_command.return_value = (None, mock_stdout, mock_stderr)

        result = executor_password.execute_single("hostname")

        assert result.returncode == 0
        assert result.stdout == "hostname-output\n"
        assert result.stderr == ""
        mock_client.connect.assert_called_once_with(
            hostname="192.168.1.1",
            port=22,
            username="admin",
            timeout=10,
            password="secret",
            allow_agent=False,
            look_for_keys=False,
        )
        mock_client.exec_command.assert_called_once_with("hostname", timeout=30)
        # Connection stays cached for reuse; released via close().
        mock_client.close.assert_not_called()

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_execute_single_uses_key_credential(
        self, mock_paramiko: MagicMock, executor_key: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_paramiko.AutoAddPolicy.return_value = MagicMock()

        mock_stdout = MagicMock()
        mock_stdout.read.return_value = b""
        mock_stdout.channel.recv_exit_status.return_value = 0
        mock_stderr = MagicMock()
        mock_stderr.read.return_value = b""
        mock_client.exec_command.return_value = (None, mock_stdout, mock_stderr)

        executor_key.execute_single("whoami")

        connect_kwargs = mock_client.connect.call_args[1]
        assert connect_kwargs["username"] == "deploy"
        assert "key_filename" in connect_kwargs
        # Agent + on-disk-key probing is suppressed so the configured key is
        # the only one offered (prevents tripping sshd's MaxAuthTries).
        assert connect_kwargs["allow_agent"] is False
        assert connect_kwargs["look_for_keys"] is False

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_execute_single_custom_timeout(
        self, mock_paramiko: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_paramiko.AutoAddPolicy.return_value = MagicMock()

        mock_stdout = MagicMock()
        mock_stdout.read.return_value = b""
        mock_stdout.channel.recv_exit_status.return_value = 0
        mock_stderr = MagicMock()
        mock_stderr.read.return_value = b""
        mock_client.exec_command.return_value = (None, mock_stdout, mock_stderr)

        executor_password.execute_single("hostname", timeout=10)

        mock_client.exec_command.assert_called_once_with("hostname", timeout=10)


class TestManagedSSHExecutorConnectionReuse:
    """The paramiko client is cached and reused across ``execute_single``
    calls. Bulk callers (before-snapshot capture runs ~2 commands per
    interface) previously opened a fresh TCP+KEX+auth cycle per command,
    which is slow (~5s per cycle on loaded switches) and multiplies
    exposure to switch-side pre-banner connection drops."""

    def _wire_exec(self, mock_client: MagicMock) -> None:
        mock_stdout = MagicMock()
        mock_stdout.read.return_value = b""
        mock_stdout.channel.recv_exit_status.return_value = 0
        mock_stderr = MagicMock()
        mock_stderr.read.return_value = b""
        mock_client.exec_command.return_value = (None, mock_stdout, mock_stderr)

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_execute_single_reuses_live_connection(
        self, mock_paramiko: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_client.get_transport.return_value.is_active.return_value = True
        self._wire_exec(mock_client)

        executor_password.execute_single("hostname")
        executor_password.execute_single("uptime")

        assert mock_client.connect.call_count == 1
        assert mock_client.exec_command.call_count == 2
        mock_client.close.assert_not_called()

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_execute_single_reconnects_when_transport_dead(
        self, mock_paramiko: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        self._wire_exec(mock_client)

        mock_client.get_transport.return_value.is_active.return_value = True
        executor_password.execute_single("hostname")

        # Transport dies between commands — the next call must reconnect
        # rather than exec_command on a dead client.
        mock_client.get_transport.return_value = None
        executor_password.execute_single("uptime")

        assert mock_client.connect.call_count == 2

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_prompt_path_shares_cached_connection(
        self, mock_paramiko: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_client.get_transport.return_value.is_active.return_value = True
        self._wire_exec(mock_client)

        executor_password.execute_single("hostname")

        mock_stdin = MagicMock()
        mock_stdout = MagicMock()
        mock_stderr = MagicMock()
        channel = mock_stdout.channel
        channel.recv_ready.side_effect = [True, False]
        channel.recv_stderr_ready.return_value = False
        channel.recv.return_value = b"[yes/NO]: "
        channel.exit_status_ready.return_value = False
        mock_stdout.read.return_value = b"done\n"
        mock_stderr.read.return_value = b""
        channel.recv_exit_status.return_value = 0
        mock_client.exec_command.return_value = (mock_stdin, mock_stdout, mock_stderr)

        executor_password.execute_single_with_prompt(
            "some-command", prompt_re=r"\[yes/NO\]:", response="yes", poll_interval=0.0
        )

        assert mock_client.connect.call_count == 1
        mock_client.close.assert_not_called()

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_close_shuts_cached_client(
        self, mock_paramiko: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_client.get_transport.return_value.is_active.return_value = True
        self._wire_exec(mock_client)

        executor_password.execute_single("hostname")
        executor_password.close()

        mock_client.close.assert_called_once()
        # Closing again is a no-op, and closing before any connect is safe.
        executor_password.close()
        mock_client.close.assert_called_once()


class TestManagedSSHExecutorConnectRetry:
    """Pre-banner connection drops (server accepts TCP then closes before
    the SSH banner — e.g. a loaded switch control plane shedding load) are
    transient and happen before any command runs, so retrying the connect
    is always safe. Auth failures are deterministic and must not retry."""

    BANNER_ERROR = "Error reading SSH protocol bannerEOFError()"

    def _make_good_client(self) -> MagicMock:
        client = MagicMock()
        mock_stdout = MagicMock()
        mock_stdout.read.return_value = b"ok\n"
        mock_stdout.channel.recv_exit_status.return_value = 0
        mock_stderr = MagicMock()
        mock_stderr.read.return_value = b""
        client.exec_command.return_value = (None, mock_stdout, mock_stderr)
        return client

    @patch("fabricgym._infrastructure.fabric.managed_ssh.time.sleep")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_retries_pre_banner_drop_then_succeeds(
        self,
        mock_paramiko: MagicMock,
        mock_sleep: MagicMock,
        executor_password: ManagedSSHExecutor,
    ) -> None:
        mock_paramiko.SSHException = paramiko.SSHException
        dropped = MagicMock()
        dropped.connect.side_effect = paramiko.SSHException(self.BANNER_ERROR)
        good = self._make_good_client()
        mock_paramiko.SSHClient.side_effect = [dropped, good]

        result = executor_password.execute_single("hostname")

        assert result.returncode == 0
        assert dropped.connect.call_count == 1
        assert good.connect.call_count == 1
        mock_sleep.assert_called_once()

    @patch("fabricgym._infrastructure.fabric.managed_ssh.time.sleep")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_gives_up_after_max_attempts(
        self,
        mock_paramiko: MagicMock,
        mock_sleep: MagicMock,
        executor_password: ManagedSSHExecutor,
    ) -> None:
        mock_paramiko.SSHException = paramiko.SSHException
        clients = [MagicMock(), MagicMock(), MagicMock()]
        for c in clients:
            c.connect.side_effect = paramiko.SSHException(self.BANNER_ERROR)
        mock_paramiko.SSHClient.side_effect = clients

        with pytest.raises(paramiko.SSHException, match="banner"):
            executor_password.execute_single("hostname")

        assert mock_paramiko.SSHClient.call_count == 3

    @patch("fabricgym._infrastructure.fabric.managed_ssh.time.sleep")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_exhaustion_raises_contextual_connect_failure(
        self,
        mock_paramiko: MagicMock,
        mock_sleep: MagicMock,
        executor_password: ManagedSSHExecutor,
    ) -> None:
        """Retry exhaustion raises SSHConnectFailure naming the host and
        attempt count — paramiko's own message has neither, so without
        this the operator can't tell which node dropped the connection."""
        mock_paramiko.SSHException = paramiko.SSHException
        clients = [MagicMock(), MagicMock(), MagicMock()]
        for c in clients:
            c.connect.side_effect = paramiko.SSHException(self.BANNER_ERROR)
        mock_paramiko.SSHClient.side_effect = clients

        with pytest.raises(SSHConnectFailure) as exc_info:
            executor_password.execute_single("hostname")

        message = str(exc_info.value)
        assert "192.168.1.1" in message
        assert "3" in message
        assert "banner" in message.lower()
        # Subclass of paramiko.SSHException so existing broad handlers
        # (drift checker, best-effort destroy) keep catching it.
        assert isinstance(exc_info.value, paramiko.SSHException)

    @patch("fabricgym._infrastructure.fabric.managed_ssh.time.sleep")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_auth_failure_is_not_retried(
        self,
        mock_paramiko: MagicMock,
        mock_sleep: MagicMock,
        executor_password: ManagedSSHExecutor,
    ) -> None:
        mock_paramiko.SSHException = paramiko.SSHException
        denied = MagicMock()
        denied.connect.side_effect = paramiko.AuthenticationException("Authentication failed.")
        mock_paramiko.SSHClient.side_effect = [denied]

        with pytest.raises(paramiko.AuthenticationException):
            executor_password.execute_single("hostname")

        assert mock_paramiko.SSHClient.call_count == 1
        mock_sleep.assert_not_called()


class TestManagedSSHExecutorExecuteSingleWithPrompt:
    """``execute_single_with_prompt`` waits for the prompt regex in the
    remote output before sending the response, so the answer can't be
    lost to a pre-prompt stdin flush on the remote side."""

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_waits_for_prompt_then_sends_response(
        self, mock_paramiko: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_paramiko.AutoAddPolicy.return_value = MagicMock()

        mock_stdin = MagicMock()
        mock_stdout = MagicMock()
        mock_stderr = MagicMock()
        channel = mock_stdout.channel

        # Prompt arrives in two chunks so we exercise the accumulating buffer.
        recv_ready_states = iter([False, True, True, False])
        channel.recv_ready.side_effect = lambda: next(recv_ready_states)
        channel.recv_stderr_ready.return_value = False
        channel.recv.side_effect = [
            b"Warning: IxServer will be restarted\nAre you sure?\n",
            b"[yes/NO]:  ",
        ]
        channel.exit_status_ready.return_value = False
        mock_stdout.read.return_value = b"yes\nSuccessfully enabled.\n"
        mock_stderr.read.return_value = b""
        channel.recv_exit_status.return_value = 0
        mock_client.exec_command.return_value = (mock_stdin, mock_stdout, mock_stderr)

        result = executor_password.execute_single_with_prompt(
            "set lldp-peer-info enabled",
            prompt_re=r"\[yes/NO\]:",
            response="yes",
            poll_interval=0.0,
        )

        assert result.returncode == 0
        assert "Successfully enabled" in result.stdout
        # Response sent only AFTER the prompt was matched.
        mock_stdin.write.assert_called_once_with("yes\n")
        mock_stdin.flush.assert_called_once()
        channel.shutdown_write.assert_called_once()
        mock_client.close.assert_not_called()

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_raises_when_command_exits_before_prompt(
        self, mock_paramiko: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_paramiko.AutoAddPolicy.return_value = MagicMock()

        mock_stdin = MagicMock()
        mock_stdout = MagicMock()
        mock_stderr = MagicMock()
        channel = mock_stdout.channel
        channel.recv_ready.return_value = False
        channel.recv_stderr_ready.return_value = False
        channel.exit_status_ready.return_value = True
        mock_client.exec_command.return_value = (mock_stdin, mock_stdout, mock_stderr)

        with pytest.raises(RuntimeError, match="exited before prompt"):
            executor_password.execute_single_with_prompt(
                "some-command",
                prompt_re=r"\[yes/NO\]:",
                response="yes",
                poll_interval=0.0,
            )
        mock_stdin.write.assert_not_called()
        mock_client.close.assert_not_called()

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_raises_on_prompt_timeout(
        self, mock_paramiko: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_paramiko.AutoAddPolicy.return_value = MagicMock()

        mock_stdin = MagicMock()
        mock_stdout = MagicMock()
        mock_stderr = MagicMock()
        channel = mock_stdout.channel
        channel.recv_ready.return_value = False
        channel.recv_stderr_ready.return_value = False
        channel.exit_status_ready.return_value = False
        mock_client.exec_command.return_value = (mock_stdin, mock_stdout, mock_stderr)

        with pytest.raises(RuntimeError, match="timed out .* waiting for prompt"):
            executor_password.execute_single_with_prompt(
                "some-command",
                prompt_re=r"\[yes/NO\]:",
                response="yes",
                prompt_timeout=0.05,
                poll_interval=0.0,
            )
        mock_stdin.write.assert_not_called()


class TestManagedSSHExecutorVrf:
    """VRF wrapping mirrors what SSHExecutor does on the workloads side."""

    @pytest.fixture
    def executor_vrf(self, password_cred: PasswordCredential) -> ManagedSSHExecutor:
        return ManagedSSHExecutor(
            host="host0.example.com",
            credential=password_cred,
            vrf="vrf-fab1",
        )

    def test_no_vrf_default(self, executor_password: ManagedSSHExecutor) -> None:
        # Existing constructor path — vrf must default to None.
        assert executor_password._vrf is None

    @patch("fabricgym._infrastructure.fabric.managed_ssh.ssh_run_commands")
    def test_execute_wraps_command_with_vrf(
        self, mock_ssh: MagicMock, executor_vrf: ManagedSSHExecutor
    ) -> None:
        mock_ssh.return_value = True
        executor_vrf.execute("sudo lldpctl -f json")

        _, call_kwargs = mock_ssh.call_args
        assert call_kwargs["commands"] == [
            "sudo -n ip vrf exec vrf-fab1 sh -c 'sudo lldpctl -f json'"
        ]

    @patch("fabricgym._infrastructure.fabric.managed_ssh.ssh_run_commands")
    def test_execute_no_wrap_without_vrf(
        self, mock_ssh: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_ssh.return_value = True
        executor_password.execute("hostname")

        _, call_kwargs = mock_ssh.call_args
        assert call_kwargs["commands"] == ["hostname"]

    @patch("fabricgym._infrastructure.fabric.managed_ssh.ssh_run_commands")
    def test_execute_batch_wraps_each_command(
        self, mock_ssh: MagicMock, executor_vrf: ManagedSSHExecutor
    ) -> None:
        mock_ssh.return_value = True
        executor_vrf.execute_batch(["hostname", "ip -j -4 addr show dev enp0s0"])

        _, call_kwargs = mock_ssh.call_args
        assert call_kwargs["commands"] == [
            "sudo -n ip vrf exec vrf-fab1 sh -c hostname",
            "sudo -n ip vrf exec vrf-fab1 sh -c 'ip -j -4 addr show dev enp0s0'",
        ]

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_execute_single_wraps_command_with_vrf(
        self, mock_paramiko: MagicMock, executor_vrf: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_paramiko.AutoAddPolicy.return_value = MagicMock()

        mock_stdout = MagicMock()
        mock_stdout.read.return_value = b""
        mock_stdout.channel.recv_exit_status.return_value = 0
        mock_stderr = MagicMock()
        mock_stderr.read.return_value = b""
        mock_client.exec_command.return_value = (None, mock_stdout, mock_stderr)

        executor_vrf.execute_single("hostname")

        mock_client.exec_command.assert_called_once_with(
            "sudo -n ip vrf exec vrf-fab1 sh -c hostname", timeout=30
        )

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_execute_single_no_wrap_without_vrf(
        self, mock_paramiko: MagicMock, executor_password: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_paramiko.AutoAddPolicy.return_value = MagicMock()

        mock_stdout = MagicMock()
        mock_stdout.read.return_value = b""
        mock_stdout.channel.recv_exit_status.return_value = 0
        mock_stderr = MagicMock()
        mock_stderr.read.return_value = b""
        mock_client.exec_command.return_value = (None, mock_stdout, mock_stderr)

        executor_password.execute_single("hostname")

        mock_client.exec_command.assert_called_once_with("hostname", timeout=30)


class TestKeyPassphrase:
    @pytest.fixture
    def executor(self) -> ManagedSSHExecutor:
        cred = SSHKeyCredential(username="deploy", key_path="/k", passphrase="s3cret")
        return ManagedSSHExecutor(host="192.0.2.2", credential=cred)

    def test_batch_kwargs_carry_the_passphrase(self, executor: ManagedSSHExecutor) -> None:
        assert executor._ssh_kwargs()["passphrase"] == "s3cret"

    @patch("fabricgym._infrastructure.fabric.managed_ssh.paramiko")
    def test_execute_single_passes_the_passphrase(
        self, mock_paramiko: MagicMock, executor: ManagedSSHExecutor
    ) -> None:
        mock_client = MagicMock()
        mock_paramiko.SSHClient.return_value = mock_client
        mock_stdout = MagicMock()
        mock_stdout.read.return_value = b""
        mock_stdout.channel.recv_exit_status.return_value = 0
        mock_stderr = MagicMock()
        mock_stderr.read.return_value = b""
        mock_client.exec_command.return_value = (None, mock_stdout, mock_stderr)

        executor.execute_single("whoami")

        assert mock_client.connect.call_args[1]["passphrase"] == "s3cret"

    def test_an_unencrypted_key_sends_no_passphrase(self, executor_key: ManagedSSHExecutor) -> None:
        assert executor_key._ssh_kwargs()["passphrase"] is None


@patch("fabricgym._utils.ssh.paramiko")
def test_ssh_run_commands_decrypts_the_key_with_the_passphrase(mock_paramiko, tmp_path) -> None:
    from fabricgym._utils.ssh import ssh_run_commands

    key = tmp_path / "id"
    key.write_text("x")
    mock_client = MagicMock()
    mock_paramiko.SSHClient.return_value = mock_client
    stdout = MagicMock()
    stdout.channel.recv_exit_status.return_value = 0
    stdout.read.return_value = b""
    stderr = MagicMock()
    stderr.read.return_value = b""
    mock_client.exec_command.return_value = (None, stdout, stderr)

    ssh_run_commands("192.0.2.2", ["true"], key_path=str(key), passphrase="s3cret")

    assert mock_client.connect.call_args[1]["passphrase"] == "s3cret"
