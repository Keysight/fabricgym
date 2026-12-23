"""End to end: build the shipped nic-host example, then deploy it through the
nic-host deployer against a recording SSH executor.

Build stamps each NIC's address on the bound interface (``ip``/``prefix_len``);
the deployer must address exactly those, one flush/add/up per NIC.
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from fabricgym._infrastructure.fabric import nic_host_deployer
from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer

from .conftest import spec_bound
from .scenarios import SCENARIOS

_ADD = re.compile(r"sudo ip addr add (\S+)/\d+ dev (\S+)")


class _RecordingHost:
    """Stands in for the SSH host: records every command, and reports back
    whatever address was added to an interface."""

    def __init__(self) -> None:
        self.commands: list[tuple[str, str]] = []
        self.addresses: dict[str, str] = {}

    def ssh_exec(self, target: str, command: str, check: bool = True) -> MagicMock:
        self.commands.append((target, command))
        for ip, dev in _ADD.findall(command):
            self.addresses[dev] = ip
        return MagicMock(returncode=0)

    def get_interface_ip(self, target: str, interface: str) -> str | None:
        return self.addresses.get(interface)


@pytest.mark.integration
def test_built_nic_host_example_deploys_every_nic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = next(s for s in SCENARIOS if s.name == "nic-host-linux")
    bound = spec_bound(scenario, tmp_path)

    host = _RecordingHost()
    monkeypatch.setattr(nic_host_deployer, "ssh_exec", host.ssh_exec)
    monkeypatch.setattr(nic_host_deployer, "get_interface_ip", host.get_interface_ip)

    deployed = NicHostDeployer(ssh_host="user@rig").deploy(bound)

    assert host.commands == [
        ("user@rig", "sudo ip addr flush dev eth1"),
        ("user@rig", "sudo ip addr add 10.0.0.1/24 dev eth1 && sudo ip link set eth1 up"),
        ("user@rig", "sudo ip addr flush dev eth1"),
        ("user@rig", "sudo ip addr add 10.0.0.2/24 dev eth1 && sudo ip link set eth1 up"),
    ]
    by_name = {n.name: n for n in deployed.nodes}
    h1, h2 = by_name["host1"].interfaces[0], by_name["host2"].interfaces[0]
    assert (h1.ip, h1.prefix_len, h1.peer_ip) == ("10.0.0.1", 24, "10.0.0.2")
    assert (h2.ip, h2.prefix_len, h2.peer_ip) == ("10.0.0.2", 24, "10.0.0.1")
    assert by_name["host1"].fabric_ip == "10.0.0.1"
    assert by_name["host2"].fabric_ip == "10.0.0.2"
