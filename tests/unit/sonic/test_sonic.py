"""Tests for SONiCDriver NOS adapter."""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock

import pytest

from fabricgym._infrastructure.fabric.nos_adapter import NOSAdapter, get_adapter
from fabricgym.sonic.driver import SONiCDriver


@pytest.fixture()
def adapter() -> SONiCDriver:
    return SONiCDriver()


@pytest.fixture()
def executor() -> MagicMock:
    return MagicMock()


class TestGetAdapter:
    def test_returns_sonic_adapter(self) -> None:
        adapter = get_adapter("sonic")
        assert isinstance(adapter, SONiCDriver)


class TestSONiCDriverProtocol:
    def test_satisfies_protocol(self) -> None:
        """SONiCDriver must be structurally compatible with NOSAdapter."""
        adapter: NOSAdapter = SONiCDriver()
        assert adapter is not None


class TestDetectVersion:
    def test_parses_sonic_software_version_line(
        self, adapter: SONiCDriver, executor: MagicMock
    ) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=(
                "SONiC Software Version: SONiC.202305.1\n"
                "Distribution: Debian 11.6\n"
                "Kernel: 5.10.0-18-2-amd64\n"
                "Build commit: abc1234\n"
            ),
            stderr="",
        )
        result = adapter.detect_version(executor)
        assert "SONiC.202305.1" in result
        executor.execute_single.assert_called_once_with("show version")

    def test_returns_full_version_output(self, adapter: SONiCDriver, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="SONiC Software Version: SONiC.202311.0\nDistribution: Debian 11.7\n",
            stderr="",
        )
        result = adapter.detect_version(executor)
        assert "202311" in result


class TestValidateVersion:
    def test_compatible_version(self, adapter: SONiCDriver) -> None:
        """Short version string should match when it appears in detected."""
        errors = adapter.validate_version("SONiC.202305.1", "202305")
        assert errors == []

    def test_incompatible_version(self, adapter: SONiCDriver) -> None:
        """Different version string should return errors."""
        errors = adapter.validate_version("SONiC.202305.1", "202311")
        assert len(errors) > 0

    def test_exact_match(self, adapter: SONiCDriver) -> None:
        errors = adapter.validate_version("SONiC.202305.1", "SONiC.202305.1")
        assert errors == []

    def test_empty_expected_no_errors(self, adapter: SONiCDriver) -> None:
        """Empty expected version means no constraint — no errors."""
        errors = adapter.validate_version("SONiC.202305.1", "")
        assert errors == []


class TestDiscoverInterfaces:
    SHOW_INTERFACE_STATUS = (
        "  Interface            Lanes    Speed    MTU    FEC    Alias    Vlan    Oper    Admin    Type    Asym PFC\n"
        "-----------  ---------------  -------  -----  -----  -------  ------  ------  -------  ------  ----------\n"
        "  Ethernet0          1,2,3,4     100G   9100    rs   etp1     routed    up       up    QSFP28       N/A\n"
        "  Ethernet4          5,6,7,8     100G   9100    rs   etp2     routed  down       up    QSFP28       N/A\n"
        "  Ethernet8        9,10,11,12     100G   9100    rs   etp3     routed    up     down    QSFP28       N/A\n"
    )

    def test_returns_ethernet_interfaces(self, adapter: SONiCDriver, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=self.SHOW_INTERFACE_STATUS, stderr=""
        )
        result = adapter.discover_interfaces(executor)
        names = [iface["name"] for iface in result]
        assert "Ethernet0" in names
        assert "Ethernet4" in names
        assert "Ethernet8" in names

    def test_filters_non_ethernet(self, adapter: SONiCDriver, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=(
                "  Interface    Lanes    Speed    MTU    FEC    Alias    Vlan    Oper    Admin\n"
                "-----------  -------  -------  -----  -----  -------  ------  ------  -------\n"
                "  Ethernet0        1     100G   9100    rs   etp1     routed    up       up\n"
                "  Loopback0        -        -      -      -        -       -     up       up\n"
                "  Management0      -     1G    1500      -        -       -     up       up\n"
            ),
            stderr="",
        )
        result = adapter.discover_interfaces(executor)
        names = [iface["name"] for iface in result]
        assert "Ethernet0" in names
        assert "Loopback0" not in names
        assert "Management0" not in names

    def test_empty_output(self, adapter: SONiCDriver, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        assert adapter.discover_interfaces(executor) == []

    def test_parses_oper_and_admin_state(self, adapter: SONiCDriver, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=self.SHOW_INTERFACE_STATUS, stderr=""
        )
        result = adapter.discover_interfaces(executor)
        eth0 = next(i for i in result if i["name"] == "Ethernet0")
        assert eth0["oper_state"] == "up"
        assert eth0["admin_state"] == "up"
        eth4 = next(i for i in result if i["name"] == "Ethernet4")
        assert eth4["oper_state"] == "down"


class TestCaptureInterfaceConfig:
    def test_captures_ip_and_mtu(self, adapter: SONiCDriver, executor: MagicMock) -> None:
        show_ip_output = (
            "Interface    Master    IPv4 address/mask    Admin/Oper    BGP Neighbor    Neighbor IP\n"
            "-----------  --------  -------------------  ------------  --------------  -------------\n"
            "Ethernet0              10.0.0.1/31          up/up\n"
        )
        show_iface_output = (
            "Ethernet0\n"
            "  Admin State:                    up\n"
            "  Oper State:                     up\n"
            "  MTU:                            9100\n"
            "  Speed:                          100G\n"
        )

        def side_effect(cmd: str) -> subprocess.CompletedProcess:
            if "show ip interface" in cmd:
                return subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=show_ip_output, stderr=""
                )
            elif "show interface" in cmd:
                return subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=show_iface_output, stderr=""
                )
            return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

        executor.execute_single.side_effect = side_effect
        result = adapter.capture_interface_config(executor, "Ethernet0")
        assert result["interface"] == "Ethernet0"
        assert result["ip"] == "10.0.0.1"
        assert result["prefix_len"] == 31
        assert result["mtu"] == 9100
        assert result["admin_state"] == "up"

    def test_captures_config_no_ip(self, adapter: SONiCDriver, executor: MagicMock) -> None:
        show_ip_output = (
            "Interface    Master    IPv4 address/mask    Admin/Oper\n"
            "-----------  --------  -------------------  ------------\n"
        )
        show_iface_output = (
            "Ethernet0\n"
            "  Admin State:                    down\n"
            "  MTU:                            1500\n"
        )

        def side_effect(cmd: str) -> subprocess.CompletedProcess:
            if "show ip interface" in cmd:
                return subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=show_ip_output, stderr=""
                )
            return subprocess.CompletedProcess(
                args=[], returncode=0, stdout=show_iface_output, stderr=""
            )

        executor.execute_single.side_effect = side_effect
        result = adapter.capture_interface_config(executor, "Ethernet0")
        assert result["ip"] is None
        assert result["prefix_len"] is None
        assert result["mtu"] == 1500
        assert result["admin_state"] == "down"


class TestCaptureGlobalConfig:
    def test_captures_ip_forward_enabled(self, adapter: SONiCDriver, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="net.ipv4.ip_forward = 1\n", stderr=""
        )
        result = adapter.capture_global_config(executor)
        assert result["ip_forward"] is True
        executor.execute_single.assert_called_once_with("sudo sysctl net.ipv4.ip_forward")

    def test_captures_ip_forward_disabled(self, adapter: SONiCDriver, executor: MagicMock) -> None:
        executor.execute_single.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="net.ipv4.ip_forward = 0\n", stderr=""
        )
        result = adapter.capture_global_config(executor)
        assert result["ip_forward"] is False


class TestWrapSession:
    def test_adds_sudo_to_plain_commands(self, adapter: SONiCDriver) -> None:
        commands = ["config interface ip add Ethernet0 10.0.0.1/31"]
        result = adapter.wrap_session(commands)
        assert result == ["sudo config interface ip add Ethernet0 10.0.0.1/31"]

    def test_does_not_double_sudo(self, adapter: SONiCDriver) -> None:
        commands = ["sudo config interface ip add Ethernet0 10.0.0.1/31"]
        result = adapter.wrap_session(commands)
        assert result == ["sudo config interface ip add Ethernet0 10.0.0.1/31"]

    def test_does_not_prefix_vtysh(self, adapter: SONiCDriver) -> None:
        commands = ["vtysh -c 'show bgp summary'"]
        result = adapter.wrap_session(commands)
        assert result == ["vtysh -c 'show bgp summary'"]

    def test_mixed_commands(self, adapter: SONiCDriver) -> None:
        commands = [
            "config interface ip add Ethernet0 10.0.0.1/31",
            "sudo config save -y",
            "vtysh -c 'show bgp summary'",
        ]
        result = adapter.wrap_session(commands)
        assert result[0] == "sudo config interface ip add Ethernet0 10.0.0.1/31"
        assert result[1] == "sudo config save -y"
        assert result[2] == "vtysh -c 'show bgp summary'"


class TestSaveCommand:
    def test_returns_save_command(self, adapter: SONiCDriver) -> None:
        assert adapter.save_command() == "sudo config save -y"


class TestDiscoverHostname:
    def test_first_label_lowercased(self, adapter: SONiCDriver, executor: MagicMock) -> None:
        executor.execute_single.return_value = MagicMock(stdout="Spine-X.lab.example\n")
        assert adapter.discover_hostname(executor) == "spine-x"
        executor.execute_single.assert_called_once_with("hostname")
