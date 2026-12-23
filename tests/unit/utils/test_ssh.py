"""Unit tests for SSH utilities."""

import subprocess
from unittest.mock import MagicMock, patch

import paramiko
import pytest

from fabricgym._utils.ssh import SSHError, get_interface_ip, ssh_exec, ssh_run_commands


class TestSSHExec:
    """Test ssh_exec function."""

    @patch("subprocess.run")
    def test_successful_command(self, mock_run):
        """Test successful SSH command execution."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["ssh", "host", "hostname"], returncode=0, stdout="remote-host\n", stderr=""
        )

        result = ssh_exec("user@host", "hostname")

        assert result.returncode == 0
        assert result.stdout == "remote-host\n"
        mock_run.assert_called_once()

    @patch("subprocess.run")
    def test_command_failure_without_check(self, mock_run):
        """Test failed command without check=True."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["ssh", "host", "false"], returncode=1, stdout="", stderr="command failed\n"
        )

        result = ssh_exec("user@host", "false", check=False)

        assert result.returncode == 1
        # Should not raise exception

    @patch("subprocess.run")
    def test_command_failure_with_check(self, mock_run):
        """Test failed command with check=True raises SSHError."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["ssh", "host", "false"], returncode=1, stdout="", stderr="command failed\n"
        )

        with pytest.raises(SSHError) as exc_info:
            ssh_exec("user@host", "false", check=True)

        assert "failed" in str(exc_info.value).lower()


class TestGetInterfaceIP:
    """Test get_interface_ip function."""

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_ipv4_address_found(self, mock_ssh_exec):
        """Test finding IPv4 address."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="    inet 10.0.1.1/24 brd 10.0.1.255 scope global eth1\n",
            stderr="",
        )

        ip = get_interface_ip("user@host", "eth1", ip_version=4)

        assert ip == "10.0.1.1"

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_no_address_configured(self, mock_ssh_exec):
        """Test interface with no IP configured."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="2: eth1: <BROADCAST,MULTICAST,UP> mtu 1500\n", stderr=""
        )

        ip = get_interface_ip("user@host", "eth1")

        assert ip is None

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_command_failure(self, mock_ssh_exec):
        """Test when SSH command fails."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr='Device "eth99" does not exist.\n'
        )

        ip = get_interface_ip("user@host", "eth99")

        assert ip is None


class TestSSHRunCommands:
    """Test ssh_run_commands function."""

    @staticmethod
    def _make_exec_result(exit_code=0, stderr_bytes=b""):
        """Create a mock (stdin, stdout, stderr) tuple for exec_command."""
        stdout = MagicMock()
        stdout.channel.recv_exit_status.return_value = exit_code
        stdout.read.return_value = b""
        stderr = MagicMock()
        stderr.read.return_value = stderr_bytes
        return (MagicMock(), stdout, stderr)

    @patch("fabricgym._utils.ssh.paramiko.SSHClient")
    def test_password_auth_success(self, mock_client_cls):
        """Test successful command execution with password auth."""
        client = mock_client_cls.return_value
        client.exec_command.return_value = self._make_exec_result()

        result = ssh_run_commands("leaf1", ["cmd1", "cmd2"], user="admin", password="admin")

        assert result is True
        client.connect.assert_called_once_with(
            hostname="leaf1",
            port=22,
            username="admin",
            timeout=10,
            allow_agent=False,
            look_for_keys=False,
            password="admin",
        )
        assert client.exec_command.call_count == 2
        client.close.assert_called_once()

    @patch("fabricgym._utils.ssh.paramiko.SSHClient")
    @patch("os.path.exists", return_value=True)
    def test_key_auth_success(self, mock_exists, mock_client_cls):
        """Test successful command execution with key auth."""
        client = mock_client_cls.return_value
        client.exec_command.return_value = self._make_exec_result()

        result = ssh_run_commands("leaf1", ["cmd1"], user="admin", key_path="/path/to/key")

        assert result is True
        client.connect.assert_called_once_with(
            hostname="leaf1",
            port=22,
            username="admin",
            timeout=10,
            allow_agent=False,
            look_for_keys=False,
            key_filename="/path/to/key",
        )

    @patch("fabricgym._utils.ssh.paramiko.SSHClient")
    def test_command_failure_returns_false(self, mock_client_cls):
        """Test that a failed command returns False."""
        client = mock_client_cls.return_value
        client.exec_command.return_value = self._make_exec_result(
            exit_code=1, stderr_bytes=b"error output"
        )

        result = ssh_run_commands("leaf1", ["bad_cmd"], password="admin")

        assert result is False
        client.close.assert_called_once()

    @patch("fabricgym._utils.ssh.paramiko.SSHClient")
    def test_connection_failure_raises_ssh_error(self, mock_client_cls):
        """Test that connection failure raises SSHError."""
        client = mock_client_cls.return_value
        client.connect.side_effect = paramiko.AuthenticationException("bad password")

        with pytest.raises(SSHError, match="Authentication failed"):
            ssh_run_commands("leaf1", ["cmd"], password="wrong")

        client.close.assert_called_once()

    def test_no_auth_raises_ssh_error(self):
        """Test that missing auth params raises SSHError."""
        with pytest.raises(SSHError, match="No authentication method"):
            ssh_run_commands("leaf1", ["cmd"])

    @patch("fabricgym._utils.ssh.paramiko.SSHClient")
    def test_stops_on_first_failure(self, mock_client_cls):
        """Test that execution stops after first failed command."""
        client = mock_client_cls.return_value
        client.exec_command.return_value = self._make_exec_result(
            exit_code=1, stderr_bytes=b"error"
        )

        result = ssh_run_commands("leaf1", ["cmd1", "cmd2", "cmd3"], password="admin")

        assert result is False
        assert client.exec_command.call_count == 1


class TestSSHExecCredentialKwargs:
    @patch("subprocess.run")
    def test_username_added_to_argv(self, mock_run):
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        ssh_exec("host0", "hostname", username="agent-user")
        argv = mock_run.call_args.args[0]
        assert "-l" in argv
        assert argv[argv.index("-l") + 1] == "agent-user"

    @patch("subprocess.run")
    def test_key_path_added_to_argv(self, mock_run):
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        ssh_exec("host", "hostname", username="admin", key_path="~/.ssh/lab")
        argv = mock_run.call_args.args[0]
        assert "-i" in argv
        assert argv[argv.index("-i") + 1] == "~/.ssh/lab"

    @patch("subprocess.run")
    def test_no_kwargs_legacy_argv(self, mock_run):
        """Backwards-compat: callers that don't pass username/key_path get
        the same argv as before — no -l, no -i."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        ssh_exec("host", "hostname")
        argv = mock_run.call_args.args[0]
        assert "-l" not in argv
        assert "-i" not in argv


class TestSSHHelpersCredentialKwargs:
    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_get_interface_ip_threads_kwargs(self, mock_ssh_exec):
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="2: eth1: <UP>\n    inet 10.0.0.1/24 scope global eth1\n",
            stderr="",
        )
        from fabricgym._utils.ssh import get_interface_ip

        get_interface_ip("host", "eth1", username="agent-user", key_path="/k")
        kwargs = mock_ssh_exec.call_args.kwargs
        assert kwargs.get("username") == "agent-user"
        assert kwargs.get("key_path") == "/k"

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_verify_interface_up_threads_kwargs(self, mock_ssh_exec):
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="2: eth1: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 state UP\n",
            stderr="",
        )
        from fabricgym._utils.ssh import verify_interface_up

        verify_interface_up("host", "eth1", username="agent-user")
        kwargs = mock_ssh_exec.call_args.kwargs
        assert kwargs.get("username") == "agent-user"

    @patch("subprocess.run")
    def test_copy_file_passes_username_and_key(self, mock_run, tmp_path):
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        from fabricgym._utils.ssh import copy_file

        local = tmp_path / "f"
        local.write_text("x")
        copy_file("host", local, "/tmp/f", username="agent-user", key_path="/k")
        argv = mock_run.call_args.args[0]
        assert argv[0] == "scp"
        # scp encodes username in the host string (user@host:remote_path);
        # key flag still surfaces via -i.
        assert "/k" in argv  # -i flag's value present
