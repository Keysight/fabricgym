"""Tests for LinuxAdapter NOS adapter."""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock

import pytest

from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter
from fabricgym._infrastructure.fabric.nos_adapter import NOSAdapter, get_adapter


@pytest.fixture()
def adapter() -> LinuxAdapter:
    return LinuxAdapter()


@pytest.fixture()
def executor() -> MagicMock:
    return MagicMock()


class TestGetAdapter:
    def test_returns_linux_adapter(self) -> None:
        adapter = get_adapter("linux")
        assert isinstance(adapter, LinuxAdapter)

    def test_unknown_kind_raises(self) -> None:
        with pytest.raises(ValueError, match="No NOS adapter for kind 'bogus'"):
            get_adapter("bogus")


class TestLinuxAdapterProtocol:
    def test_satisfies_protocol(self) -> None:
        """LinuxAdapter must be structurally compatible with NOSAdapter."""
        adapter: NOSAdapter = LinuxAdapter()
        assert adapter is not None


class TestDetectVersion:
    def test_returns_kernel_version(self, adapter: LinuxAdapter, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="5.15.0-91-generic\n", stderr=""
        )
        result = adapter.detect_version(executor)
        assert result == "5.15.0-91-generic"
        executor.execute_single.assert_called_once_with("uname -r")


class TestValidateVersion:
    def test_always_returns_empty(self, adapter: LinuxAdapter) -> None:
        assert adapter.validate_version("5.15.0", "6.0.0") == []
        assert adapter.validate_version("5.15.0", "5.15.0") == []


class TestDiscoverInterfaces:
    def test_parses_ip_link_output(self, adapter: LinuxAdapter, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=(
                "1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN mode DEFAULT group default qlen 1000\\    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00\n"
                "2: eth0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc fq_codel state UP mode DEFAULT group default qlen 1000\\    link/ether aa:bb:cc:dd:ee:ff brd ff:ff:ff:ff:ff:ff\n"
                "3: eth1: <BROADCAST,MULTICAST> mtu 9000 qdisc noop state DOWN mode DEFAULT group default qlen 1000\\    link/ether 11:22:33:44:55:66 brd ff:ff:ff:ff:ff:ff\n"
            ),
            stderr="",
        )
        result = adapter.discover_interfaces(executor)
        assert len(result) == 3
        assert result[0] == {"name": "lo", "admin_state": "UNKNOWN", "mtu": 65536}
        assert result[1] == {"name": "eth0", "admin_state": "UP", "mtu": 1500}
        assert result[2] == {"name": "eth1", "admin_state": "DOWN", "mtu": 9000}

    def test_empty_output(self, adapter: LinuxAdapter, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        assert adapter.discover_interfaces(executor) == []


class TestCaptureInterfaceConfig:
    def test_captures_config(self, adapter: LinuxAdapter, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=(
                "2: eth1: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 9000 qdisc fq_codel state UP group default qlen 1000\n"
                "    link/ether aa:bb:cc:dd:ee:ff brd ff:ff:ff:ff:ff:ff\n"
                "    inet 10.0.0.1/24 brd 10.0.0.255 scope global eth1\n"
                "       valid_lft forever preferred_lft forever\n"
            ),
            stderr="",
        )
        result = adapter.capture_interface_config(executor, "eth1")
        assert result["interface"] == "eth1"
        assert result["ip"] == "10.0.0.1"
        assert result["prefix_len"] == 24
        assert result["mtu"] == 9000
        assert result["admin_state"] == "UP"

    def test_captures_config_no_ip(self, adapter: LinuxAdapter, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=(
                "3: eth1: <BROADCAST,MULTICAST> mtu 1500 qdisc noop state DOWN group default qlen 1000\n"
                "    link/ether aa:bb:cc:dd:ee:ff brd ff:ff:ff:ff:ff:ff\n"
            ),
            stderr="",
        )
        result = adapter.capture_interface_config(executor, "eth1")
        assert result["interface"] == "eth1"
        assert result["ip"] is None
        assert result["prefix_len"] is None
        assert result["mtu"] == 1500
        assert result["admin_state"] == "DOWN"


class TestCaptureGlobalConfig:
    def test_captures_ip_forward(self, adapter: LinuxAdapter, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="net.ipv4.ip_forward = 1\n", stderr=""
        )
        result = adapter.capture_global_config(executor)
        assert result == {"ip_forward": "1"}


class TestWrapSession:
    def test_passthrough(self, adapter: LinuxAdapter) -> None:
        commands = ["ip addr add 10.0.0.1/24 dev eth1", "ip link set eth1 up"]
        assert adapter.wrap_session(commands) == commands


class TestSaveCommand:
    def test_returns_none(self, adapter: LinuxAdapter) -> None:
        assert adapter.save_command() is None


class TestDiscoverHostname:
    def test_first_label_lowercased(self) -> None:
        from unittest.mock import MagicMock

        from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter

        session = MagicMock()
        session.execute_single.return_value = MagicMock(stdout="Host-1.lab.example\n")
        assert LinuxAdapter().discover_hostname(session) == "host-1"
