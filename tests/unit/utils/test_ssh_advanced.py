"""Advanced unit tests for SSH utilities - uncovered functions."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from fabricgym._utils.ssh import (
    SSHError,
    copy_file,
    discover_all_ips,
    verify_all_interfaces,
    verify_interface_up,
)


class TestVerifyInterfaceUp:
    """Test verify_interface_up function."""

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_interface_is_up(self, mock_ssh_exec):
        """Test detecting interface that is UP."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="2: eth1: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc fq state UP mode DEFAULT\n",
            stderr="",
        )

        is_up, message = verify_interface_up("user@host", "eth1")

        assert is_up is True
        assert "is UP" in message

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_interface_is_down(self, mock_ssh_exec):
        """Test detecting interface that is DOWN."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="2: eth1: <NO-CARRIER,BROADCAST,MULTICAST,UP> mtu 1500 qdisc fq state DOWN mode DEFAULT\n",
            stderr="",
        )

        is_up, message = verify_interface_up("user@host", "eth1")

        assert is_up is False
        assert "is DOWN" in message

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_interface_not_found(self, mock_ssh_exec):
        """Test handling of non-existent interface."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr='Device "eth99" does not exist.\n'
        )

        is_up, message = verify_interface_up("user@host", "eth99")

        assert is_up is False
        assert "not found" in message
        assert "eth99" in message

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_interface_state_unknown(self, mock_ssh_exec):
        """Test handling interface with unknown state."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="2: eth1: <BROADCAST,MULTICAST> mtu 1500\n",  # No UP or DOWN
            stderr="",
        )

        is_up, message = verify_interface_up("user@host", "eth1")

        assert is_up is False
        assert "unknown" in message.lower()

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_unparseable_output(self, mock_ssh_exec):
        """Test handling of output that doesn't contain interface name."""
        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="some garbage output\n", stderr=""
        )

        is_up, message = verify_interface_up("user@host", "eth1")

        assert is_up is False
        assert "Could not parse" in message


class TestCopyFile:
    """Test copy_file function."""

    @patch("subprocess.run")
    def test_successful_file_copy(self, mock_run):
        """Test successful file copy via scp."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["scp"], returncode=0, stdout="", stderr=""
        )

        # Create a temp file
        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(b"test content")

        try:
            # Should not raise
            copy_file("user@host", tmp_path, "/remote/script.py")

            # Verify scp was called
            mock_run.assert_called_once()
            call_args = mock_run.call_args[0][0]
            assert "scp" in call_args
            assert str(tmp_path) in call_args
            assert "user@host:/remote/script.py" in call_args
        finally:
            tmp_path.unlink()

    @patch("subprocess.run")
    def test_copy_file_raises_on_failure(self, mock_run):
        """Test that SSHError is raised when scp fails."""
        mock_run.return_value = subprocess.CompletedProcess(
            args=["scp"], returncode=1, stdout="", stderr="Permission denied\n"
        )

        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)

        try:
            with pytest.raises(SSHError) as exc_info:
                copy_file("user@host", tmp_path, "/root/forbidden.py")

            assert "Failed to copy" in str(exc_info.value)
            assert "Permission denied" in str(exc_info.value)
        finally:
            tmp_path.unlink()

    def test_copy_file_raises_when_local_file_missing(self):
        """Test that SSHError is raised when local file doesn't exist."""
        fake_path = Path("/nonexistent/file.txt")

        with pytest.raises(SSHError) as exc_info:
            copy_file("user@host", fake_path, "/remote/file.txt")

        assert "Local file not found" in str(exc_info.value)

    @patch("subprocess.run")
    def test_copy_file_timeout_raises(self, mock_run):
        """Test that timeout during scp raises SSHError."""
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="scp", timeout=30)

        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp_path = Path(tmp.name)

        try:
            with pytest.raises(SSHError) as exc_info:
                copy_file("user@host", tmp_path, "/remote/file.txt", timeout=30)

            assert "timed out" in str(exc_info.value).lower()
        finally:
            tmp_path.unlink()


class TestDiscoverAllIPs:
    """Test discover_all_ips function."""

    @patch("fabricgym._utils.ssh.get_interface_ip")
    def test_discovers_multiple_interfaces(self, mock_get_ip):
        """Test discovering IPs for multiple interfaces."""
        # Mock different IPs for each interface
        ip_map = {"eth0": "10.0.1.1", "eth1": "10.0.2.1", "eth2": "10.0.3.1"}
        mock_get_ip.side_effect = lambda host, iface, version, **kwargs: ip_map.get(iface)

        result = discover_all_ips("user@host", ["eth0", "eth1", "eth2"])

        assert len(result) == 3
        assert result["eth0"] == "10.0.1.1"
        assert result["eth1"] == "10.0.2.1"
        assert result["eth2"] == "10.0.3.1"

    @patch("fabricgym._utils.ssh.get_interface_ip")
    def test_handles_interfaces_without_ip(self, mock_get_ip):
        """Test handling interfaces that have no IP configured."""

        # Some interfaces have IPs, some don't
        def get_ip_side_effect(host, iface, version, **kwargs):
            if iface == "eth0":
                return "10.0.1.1"
            elif iface == "eth1":
                return None  # No IP
            elif iface == "eth2":
                return "10.0.3.1"
            return None

        mock_get_ip.side_effect = get_ip_side_effect

        result = discover_all_ips("user@host", ["eth0", "eth1", "eth2"])

        assert len(result) == 3
        assert result["eth0"] == "10.0.1.1"
        assert result["eth1"] is None
        assert result["eth2"] == "10.0.3.1"

    @patch("fabricgym._utils.ssh.get_interface_ip")
    def test_empty_interface_list(self, mock_get_ip):
        """Test with empty interface list."""
        result = discover_all_ips("user@host", [])

        assert result == {}
        mock_get_ip.assert_not_called()

    @patch("fabricgym._utils.ssh.get_interface_ip")
    def test_ipv6_discovery(self, mock_get_ip):
        """Test discovering IPv6 addresses."""
        mock_get_ip.return_value = "2001:db8::1"

        result = discover_all_ips("user@host", ["eth0"], ip_version=6)

        assert result["eth0"] == "2001:db8::1"
        mock_get_ip.assert_called_once_with("user@host", "eth0", 6, username=None, key_path=None)


class TestVerifyAllInterfaces:
    """Test verify_all_interfaces function."""

    @patch("fabricgym._utils.ssh.verify_interface_up")
    def test_all_interfaces_up(self, mock_verify):
        """Test when all interfaces are UP."""
        mock_verify.return_value = (True, "Interface is UP")

        all_up, errors = verify_all_interfaces("user@host", ["eth0", "eth1", "eth2"])

        assert all_up is True
        assert len(errors) == 0
        assert mock_verify.call_count == 3

    @patch("fabricgym._utils.ssh.verify_interface_up")
    def test_some_interfaces_down(self, mock_verify):
        """Test when some interfaces are DOWN."""

        # eth0 UP, eth1 DOWN, eth2 UP
        def verify_side_effect(host, iface, **kwargs):
            if iface == "eth1":
                return False, f"Interface {iface} is DOWN"
            return True, f"Interface {iface} is UP"

        mock_verify.side_effect = verify_side_effect

        all_up, errors = verify_all_interfaces("user@host", ["eth0", "eth1", "eth2"])

        assert all_up is False
        assert len(errors) == 1
        assert "eth1 is DOWN" in errors[0]

    @patch("fabricgym._utils.ssh.verify_interface_up")
    def test_all_interfaces_down(self, mock_verify):
        """Test when all interfaces are DOWN."""
        mock_verify.return_value = (False, "Interface is DOWN")

        all_up, errors = verify_all_interfaces("user@host", ["eth0", "eth1"])

        assert all_up is False
        assert len(errors) == 2

    @patch("fabricgym._utils.ssh.verify_interface_up")
    def test_empty_interface_list(self, mock_verify):
        """Test with empty interface list."""
        all_up, errors = verify_all_interfaces("user@host", [])

        assert all_up is True  # No errors means all up
        assert len(errors) == 0
        mock_verify.assert_not_called()


class TestSSHExecTimeout:
    """Test ssh_exec timeout handling."""

    @patch("subprocess.run")
    def test_timeout_without_check_raises_timeout_expired(self, mock_run):
        """Test that TimeoutExpired is raised when check=False."""
        from fabricgym._utils.ssh import ssh_exec

        mock_run.side_effect = subprocess.TimeoutExpired(cmd="ssh", timeout=5)

        with pytest.raises(subprocess.TimeoutExpired):
            ssh_exec("user@host", "sleep 10", timeout=5, check=False)

    @patch("subprocess.run")
    def test_timeout_with_check_raises_ssh_error(self, mock_run):
        """Test that SSHError is raised when check=True and timeout occurs."""
        from fabricgym._utils.ssh import ssh_exec

        mock_run.side_effect = subprocess.TimeoutExpired(cmd="ssh", timeout=5)

        with pytest.raises(SSHError) as exc_info:
            ssh_exec("user@host", "sleep 10", timeout=5, check=True)

        assert "timed out" in str(exc_info.value).lower()


class TestGetInterfaceIPEdgeCases:
    """Test edge cases for get_interface_ip."""

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_ipv6_address_found(self, mock_ssh_exec):
        """Test finding IPv6 address."""
        from fabricgym._utils.ssh import get_interface_ip

        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="    inet6 2001:db8::1/64 scope global\n", stderr=""
        )

        ip = get_interface_ip("user@host", "eth1", ip_version=6)

        assert ip == "2001:db8::1"

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_skips_link_local_ipv6(self, mock_ssh_exec):
        """Test that link-local IPv6 (fe80::) is skipped."""
        from fabricgym._utils.ssh import get_interface_ip

        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="    inet6 fe80::1/64 scope link\n    inet6 2001:db8::1/64 scope global\n",
            stderr="",
        )

        ip = get_interface_ip("user@host", "eth1", ip_version=6)

        # Should return the global address, not link-local
        assert ip == "2001:db8::1"

    def test_invalid_ip_version_raises(self):
        """Test that invalid IP version raises ValueError."""
        from fabricgym._utils.ssh import get_interface_ip

        with pytest.raises(ValueError) as exc_info:
            get_interface_ip("user@host", "eth1", ip_version=5)

        assert "ip_version must be 4 or 6" in str(exc_info.value)

    @patch("fabricgym._utils.ssh.ssh_exec")
    def test_multiple_ipv4_addresses_returns_first(self, mock_ssh_exec):
        """Test that first IP is returned when multiple exist."""
        from fabricgym._utils.ssh import get_interface_ip

        mock_ssh_exec.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="    inet 10.0.1.1/24 brd 10.0.1.255 scope global eth1\n"
            "    inet 10.0.1.2/24 scope global secondary eth1\n",
            stderr="",
        )

        ip = get_interface_ip("user@host", "eth1")

        # Should return first IP
        assert ip == "10.0.1.1"
