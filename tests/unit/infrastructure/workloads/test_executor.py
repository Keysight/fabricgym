"""Unit tests for Executor abstraction."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from fabricgym._domain.fabric.credentials import (
    PasswordCredential,
    SSHAgentCredential,
    SSHKeyCredential,
)
from fabricgym._infrastructure.workloads.executor import (
    DockerExecutor,
    ExecutionError,
    LocalExecutor,
    SSHExecutor,
    credential_to_ssh_args,
)
from fabricgym._utils.ssh import SSHError


class TestDockerExecutor:
    """Test DockerExecutor."""

    @patch("fabricgym._infrastructure.workloads.executor.docker_exec")
    def test_execute_success(self, mock_docker_exec):
        """Test successful command execution."""
        mock_docker_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="output\n", stderr=""
        )

        executor = DockerExecutor("container1")
        result = executor.execute("echo test")

        assert result.returncode == 0
        assert result.stdout == "output\n"
        mock_docker_exec.assert_called_once()

    @patch("fabricgym._infrastructure.workloads.executor.docker_exec")
    def test_execute_failure_raises(self, mock_docker_exec):
        """Test that docker_exec errors are wrapped in ExecutionError."""
        from fabricgym._utils.docker import DockerError

        mock_docker_exec.side_effect = DockerError("Container not found")

        executor = DockerExecutor("container1")

        with pytest.raises(ExecutionError) as exc_info:
            executor.execute("echo test")

        assert "Docker exec failed" in str(exc_info.value)

    @patch("fabricgym._infrastructure.workloads.executor.docker_copy_to_container")
    def test_copy_file_success(self, mock_copy):
        """Test successful file copy."""
        executor = DockerExecutor("container1")
        executor.copy_file(Path("/tmp/test.py"), "/remote/test.py")

        mock_copy.assert_called_once_with("container1", Path("/tmp/test.py"), "/remote/test.py")

    @patch("fabricgym._utils.docker.get_container_ip")
    def test_get_ip_success(self, mock_get_ip):
        """Test getting container IP."""
        mock_get_ip.return_value = "10.0.1.1"

        executor = DockerExecutor("container1")
        ip = executor.get_ip()

        assert ip == "10.0.1.1"

    @patch("fabricgym._utils.docker.get_container_ip")
    def test_get_ip_not_found(self, mock_get_ip):
        """Test error when container has no IP."""
        mock_get_ip.return_value = None

        executor = DockerExecutor("container1")

        with pytest.raises(ExecutionError) as exc_info:
            executor.get_ip()

        assert "Could not determine IP" in str(exc_info.value)


class TestSSHExecutor:
    """Test SSHExecutor."""

    @patch("fabricgym._infrastructure.workloads.executor.ssh_exec")
    def test_execute_success(self, mock_ssh_exec):
        """Test successful SSH command execution."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="output\n", stderr=""
        )

        executor = SSHExecutor("user@host", "eth1")
        result = executor.execute("echo test")

        assert result.returncode == 0
        mock_ssh_exec.assert_called_once()

    @patch("fabricgym._infrastructure.workloads.executor.ssh_exec")
    def test_execute_failure_raises(self, mock_ssh_exec):
        """Test that ssh_exec errors are wrapped in ExecutionError."""
        from fabricgym._utils.ssh import SSHError

        mock_ssh_exec.side_effect = SSHError("Connection refused")

        executor = SSHExecutor("user@host", "eth1")

        with pytest.raises(ExecutionError) as exc_info:
            executor.execute("echo test")

        assert "SSH exec failed" in str(exc_info.value)

    @patch("fabricgym._infrastructure.workloads.executor.copy_file")
    def test_copy_file_success(self, mock_copy):
        """Test successful file copy via SCP."""
        executor = SSHExecutor("user@host", "eth1")
        executor.copy_file(Path("/tmp/test.py"), "/remote/test.py")

        mock_copy.assert_called_once()

    @patch("fabricgym._infrastructure.workloads.executor.get_interface_ip")
    def test_get_ip_success(self, mock_get_ip):
        """Test getting IP from interface."""
        mock_get_ip.return_value = "192.168.1.10"

        executor = SSHExecutor("user@host", "eth1")
        ip = executor.get_ip()

        assert ip == "192.168.1.10"

    @patch("fabricgym._infrastructure.workloads.executor.get_interface_ip")
    def test_get_ip_cached(self, mock_get_ip):
        """Test that IP is cached after first call."""
        mock_get_ip.return_value = "192.168.1.10"

        executor = SSHExecutor("user@host", "eth1")

        # Call twice
        ip1 = executor.get_ip()
        ip2 = executor.get_ip()

        assert ip1 == ip2 == "192.168.1.10"
        # Should only call get_interface_ip once (cached)
        mock_get_ip.assert_called_once()

    @patch("fabricgym._infrastructure.workloads.executor.get_interface_ip")
    def test_get_ip_not_found(self, mock_get_ip):
        """Test error when interface has no IP."""
        mock_get_ip.return_value = None

        executor = SSHExecutor("user@host", "eth1")

        with pytest.raises(ExecutionError) as exc_info:
            executor.get_ip()

        assert "Could not determine IP" in str(exc_info.value)

    @patch("fabricgym._infrastructure.workloads.executor.ssh_exec")
    def test_execute_wraps_with_vrf(self, mock_ssh_exec):
        """Commands are wrapped in `sudo -n ip vrf exec <vrf> sh -c '<cmd>'` when vrf is set."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )

        executor = SSHExecutor("user@host0", "enp79s0f1np1", vrf="vrf-fab1")
        executor.execute("iperf3 -s -B 32.0.1.1 -p 5201 -D")

        sent = mock_ssh_exec.call_args.args[1]
        assert sent == ("sudo -n ip vrf exec vrf-fab1 sh -c 'iperf3 -s -B 32.0.1.1 -p 5201 -D'")

    @patch("fabricgym._infrastructure.workloads.executor.ssh_exec")
    def test_execute_no_wrap_without_vrf(self, mock_ssh_exec):
        """Without vrf, the command is sent verbatim."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )

        executor = SSHExecutor("user@host", "eth1")
        executor.execute("hostname")

        assert mock_ssh_exec.call_args.args[1] == "hostname"


class TestSSHExecutorCredential:
    @patch("fabricgym._infrastructure.workloads.executor.ssh_exec")
    def test_execute_threads_credential_kwargs_when_agent(self, mock_ssh_exec):
        from fabricgym._domain.fabric.credentials import SSHAgentCredential

        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        cred = SSHAgentCredential(username="agent-user")
        executor = SSHExecutor(
            ssh_host="host0",
            interface="enp1s0",
            credential=cred,
        )
        executor.execute("hostname")
        kwargs = mock_ssh_exec.call_args.kwargs
        assert kwargs.get("username") == "agent-user"
        assert kwargs.get("key_path") is None

    @patch("fabricgym._infrastructure.workloads.executor.ssh_exec")
    def test_execute_threads_credential_kwargs_when_key(self, mock_ssh_exec):
        from fabricgym._domain.fabric.credentials import SSHKeyCredential

        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        cred = SSHKeyCredential(username="admin", key_path="/k")
        executor = SSHExecutor(ssh_host="host", interface="eth1", credential=cred)
        executor.execute("hostname")
        kwargs = mock_ssh_exec.call_args.kwargs
        assert kwargs.get("username") == "admin"
        assert kwargs.get("key_path") == "/k"

    def test_constructor_rejects_password_credential(self):
        from fabricgym._domain.fabric.credentials import PasswordCredential
        from fabricgym._utils.ssh import SSHError

        cred = PasswordCredential(username="admin", password="x")
        with pytest.raises(SSHError, match="PasswordCredential"):
            SSHExecutor(ssh_host="host", interface="eth1", credential=cred)

    @patch("fabricgym._infrastructure.workloads.executor.ssh_exec")
    def test_no_credential_keeps_legacy_kwargs(self, mock_ssh_exec):
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        executor = SSHExecutor(ssh_host="host", interface="eth1")
        executor.execute("hostname")
        kwargs = mock_ssh_exec.call_args.kwargs
        assert kwargs.get("username") is None
        assert kwargs.get("key_path") is None

    @patch("subprocess.Popen")
    def test_execute_interactive_argv_includes_username(self, mock_popen):
        from fabricgym._domain.fabric.credentials import SSHAgentCredential

        cred = SSHAgentCredential(username="agent-user")
        executor = SSHExecutor(ssh_host="host", interface="eth1", credential=cred)
        executor.execute_interactive("workload-runner")
        argv = mock_popen.call_args.args[0]
        assert "-l" in argv
        assert argv[argv.index("-l") + 1] == "agent-user"


class TestLocalExecutor:
    """LocalExecutor runs commands locally and wraps with VRF when set."""

    @patch("fabricgym._infrastructure.workloads.executor.subprocess.run")
    def test_execute_runs_command_via_sh_c(self, mock_run):
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="hi\n", stderr=""
        )
        executor = LocalExecutor(interface="eth1")
        result = executor.execute("echo hi")
        assert result.stdout == "hi\n"
        argv = mock_run.call_args.args[0]
        assert argv == ["sh", "-c", "echo hi"]

    @patch("fabricgym._infrastructure.workloads.executor.subprocess.run")
    def test_execute_with_vrf_wraps_with_sudo_ip_vrf_exec(self, mock_run):
        """The VRF wrap must match SSHExecutor's so a host that flips
        between local-host and remote-host orchestration produces identical
        commands against the routing context."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        executor = LocalExecutor(interface="eth1", vrf="vrf-fab1")
        executor.execute("iperf3 -c 1.2.3.4")
        cmd = mock_run.call_args.args[0][2]
        assert cmd == "sudo -n ip vrf exec vrf-fab1 sh -c 'iperf3 -c 1.2.3.4'"

    @patch("fabricgym._infrastructure.workloads.executor.subprocess.run")
    def test_execute_failure_raises_execution_error(self, mock_run):
        mock_run.side_effect = subprocess.CalledProcessError(
            returncode=2, cmd=[], output="", stderr="boom"
        )
        executor = LocalExecutor(interface="eth1")
        with pytest.raises(ExecutionError, match="rc=2"):
            executor.execute("false")

    @patch("fabricgym._infrastructure.workloads.executor.subprocess.run")
    def test_execute_timeout_raises_execution_error(self, mock_run):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd=[], timeout=5)
        executor = LocalExecutor(interface="eth1")
        with pytest.raises(ExecutionError, match="timed out"):
            executor.execute("sleep 99", timeout=5)

    @patch("fabricgym._infrastructure.workloads.executor.subprocess.Popen")
    def test_execute_interactive_uses_sh_c(self, mock_popen):
        executor = LocalExecutor(interface="eth1", vrf="vrf-fab2")
        executor.execute_interactive("python runner.py")
        argv = mock_popen.call_args.args[0]
        assert argv[:2] == ["sh", "-c"]
        assert argv[2] == "sudo -n ip vrf exec vrf-fab2 sh -c 'python runner.py'"

    @patch("fabricgym._infrastructure.workloads.executor.shutil.copy")
    def test_copy_file_uses_shutil(self, mock_copy):
        executor = LocalExecutor(interface="eth1")
        executor.copy_file(Path("/src"), "/dst")
        mock_copy.assert_called_once_with("/src", "/dst")

    @patch("fabricgym._infrastructure.workloads.executor.subprocess.run")
    def test_get_ip_parses_ip_addr_output(self, mock_run):
        mock_run.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="3: eth1    inet 10.0.0.5/24 brd 10.0.0.255 scope global\n",
            stderr="",
        )
        executor = LocalExecutor(interface="eth1")
        assert executor.get_ip() == "10.0.0.5"

    @patch("fabricgym._infrastructure.workloads.executor.subprocess.run")
    def test_get_ip_with_vrf_does_not_wrap(self, mock_run):
        # VRF enslavement keeps the NIC visible in default ns, so the IP
        # discovery command does not need a VRF wrap.
        mock_run.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="3: eth1    inet 10.0.0.5/24 brd 10.0.0.255 scope global\n",
            stderr="",
        )
        executor = LocalExecutor(interface="eth1", vrf="vrf-fab3")
        executor.get_ip()
        cmd = mock_run.call_args.args[0][2]
        assert cmd == "ip -o -4 addr show eth1"

    @patch("fabricgym._infrastructure.workloads.executor.subprocess.run")
    def test_get_ip_no_inet_raises(self, mock_run):
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        executor = LocalExecutor(interface="eth1")
        with pytest.raises(ExecutionError, match="No IPv4 address"):
            executor.get_ip()


class TestCredentialToSSHArgs:
    def test_ssh_key_credential(self):
        cred = SSHKeyCredential(username="admin", key_path="~/.ssh/lab")
        username, key_path = credential_to_ssh_args(cred)
        assert username == "admin"
        assert key_path == "~/.ssh/lab"

    def test_ssh_key_credential_with_a_passphrase_is_refused(self):
        cred = SSHKeyCredential(username="admin", key_path="~/.ssh/lab", passphrase="p")
        with pytest.raises(SSHError, match="SSHAgentCredential"):
            credential_to_ssh_args(cred)

    def test_ssh_agent_credential(self):
        cred = SSHAgentCredential(username="agent-user")
        username, key_path = credential_to_ssh_args(cred)
        assert username == "agent-user"
        assert key_path is None

    def test_password_credential_rejected(self):
        cred = PasswordCredential(username="admin", password="secret")
        with pytest.raises(SSHError, match="PasswordCredential"):
            credential_to_ssh_args(cred)
