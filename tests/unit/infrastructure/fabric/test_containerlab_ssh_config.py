"""Containerlab nodes configured over SSH (`config_method: ssh`): VM images
such as vrnetlab's, which boot their own NOS and take no `exec:` lines."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import MagicMock, patch

import pytest
import yaml

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import ContainerlabSsh, KindMapping
from fabricgym._infrastructure.fabric import containerlab_deployer
from fabricgym._infrastructure.fabric.addressing import AddressAllocator
from fabricgym._infrastructure.fabric.containerlab_deployer import NewContainerlabDeployer
from fabricgym._infrastructure.fabric.containerlab_renderer import ContainerlabRenderer
from tests.unit.infrastructure.fabric.helpers import clab_platform

pytestmark = pytest.mark.unit


def _platform(ready_timeout_s: int = 30):
    platform = clab_platform()
    vm = KindMapping(
        image_template="vm-image:{nos_version}",
        config_method="ssh",
        telemetry="none",
        clab_kind="vmos",
        ssh=ContainerlabSsh(
            username="admin",
            password="pw",
            sudo=True,
            prepare_commands=["reset-factory-config", "sudo wait-for-services"],
            ready_timeout_s=ready_timeout_s,
        ),
    )
    return platform.model_copy(update={"kind_mappings": {**platform.kind_mappings, "vmos": vm}})


def _bound() -> BoundTopology:
    return BoundTopology(
        name="t",
        template="clos",
        params={},
        platform="containerlab",
        nodes=[
            BoundNode(
                name="leaf1",
                role=NodeRole.LEAF,
                tier=0,
                profile="vm-leaf",
                kind="vmos",
                nos_version="1",
                interfaces=[
                    BoundInterface(
                        name="Ethernet0",
                        port_index=1,
                        peer="host1",
                        peer_port="eth1",
                        ip="198.51.100.0",
                        prefix_len=31,
                    )
                ],
                interface_config={
                    "Ethernet0": ["config interface ip add Ethernet0 {ip}/{prefix_len}"]
                },
            ),
            BoundNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="h",
                kind="linux",
                nos_version="latest",
                interfaces=[
                    BoundInterface(
                        name="eth1",
                        port_index=1,
                        peer="leaf1",
                        peer_port="Ethernet0",
                        ip="198.51.100.1",
                        prefix_len=31,
                    )
                ],
                interface_config={"eth1": ["ip addr add {ip}/{prefix_len} dev eth1"]},
            ),
        ],
        links=[
            BoundLink(src_node="leaf1", src_port="Ethernet0", dst_node="host1", dst_port="eth1")
        ],
    )


def test_an_ssh_kind_without_its_ssh_block_fails_the_deploy():
    platform = _platform()
    bare = platform.kind_mappings["vmos"].model_copy(update={"ssh": None})
    platform = platform.model_copy(
        update={"kind_mappings": {**platform.kind_mappings, "vmos": bare}}
    )
    with pytest.raises(ValueError, match=r"kind 'vmos' has config_method 'ssh'.*no `ssh:` block"):
        _deploy(platform, FakeSsh(), ["healthy"])


def test_an_ssh_node_gets_no_exec_lines():
    platform, bound = _platform(), _bound()
    plan = AddressAllocator(platform.addressing).allocate(bound)
    nodes = yaml.safe_load(ContainerlabRenderer(platform).render(bound, plan))["topology"]["nodes"]
    assert nodes["leaf1"]["kind"] == "vmos" and nodes["leaf1"]["image"] == "vm-image:1"
    assert "exec" not in nodes["leaf1"]
    assert nodes["host1"]["exec"]


class FakeSsh:
    """One SSH executor per node; records the commands it runs."""

    def __init__(self, answers_after: int = 0, fail: str | None = None) -> None:
        self.answers_after = answers_after
        self.fail = fail
        self.made: list[tuple[str, str, str]] = []
        self.commands: list[str] = []
        self._probes = 0

    def factory(self, host, credential):
        self.made.append((host, credential.username, credential.password))
        return self

    def execute_single(self, command, timeout=30):
        if command == "true":
            self._probes += 1
            if self._probes <= self.answers_after:
                raise OSError("connection refused")
            return subprocess.CompletedProcess(command, 0, "", "")
        self.commands.append(command)
        rc = 1 if self.fail and self.fail in command else 0
        return subprocess.CompletedProcess(command, rc, "", "boom" if rc else "")

    def close(self) -> None:
        pass


def _deploy(platform, ssh: FakeSsh, health: list[str]):
    inspect = json.dumps(
        {
            "containers": [
                {"name": "clab-t-leaf1", "ipv4_address": "172.20.0.2/16"},
                {"name": "clab-t-host1", "ipv4_address": "172.20.0.3/16"},
            ]
        }
    )
    clock = iter(range(0, 100_000, 5))
    statuses = iter(health)
    deployer = NewContainerlabDeployer(mapping=platform)
    deployer._container_health = lambda container: next(statuses, health[-1])  # type: ignore[method-assign]
    deployer._ssh_executor = ssh.factory  # type: ignore[method-assign]
    deployer._sleep = lambda seconds: None  # type: ignore[method-assign]
    deployer._monotonic = lambda: next(clock)  # type: ignore[method-assign]
    with patch.object(containerlab_deployer, "subprocess") as sp:
        sp.run.side_effect = [MagicMock(returncode=0), MagicMock(returncode=0, stdout=inspect)]
        return deployer.deploy(_bound())


def test_an_ssh_node_is_prepared_then_configured_once_it_is_ready():
    ssh = FakeSsh(answers_after=2)
    deployed = _deploy(_platform(), ssh, ["starting", "starting", "healthy"])
    leaf = next(n for n in deployed.nodes if n.name == "leaf1")
    assert ssh.made[0] == ("172.20.0.2", "admin", "pw")
    assert ssh.commands[:2] == ["sudo reset-factory-config", "sudo wait-for-services"]
    assert (leaf.interfaces[0].ip, leaf.interfaces[0].prefix_len) == ("198.51.100.0", 31)
    assert ssh.commands[2] == "sudo config interface ip add Ethernet0 198.51.100.0/31"
    assert len(ssh.commands) == 3  # only the ssh node, not the linux host


def test_a_node_that_never_becomes_healthy_fails_the_deploy_naming_it():
    with pytest.raises(RuntimeError, match=r"leaf1.*not healthy after 30 s"):
        _deploy(_platform(), FakeSsh(), ["starting"])


def test_a_node_whose_ssh_never_answers_fails_the_deploy_naming_it():
    with pytest.raises(RuntimeError, match=r"leaf1.*SSH at 172.20.0.2 did not answer within 30 s"):
        _deploy(_platform(), FakeSsh(answers_after=10_000), ["healthy"])


def test_a_failing_command_fails_the_deploy_naming_node_and_command():
    with pytest.raises(RuntimeError, match=r"(?s)leaf1: .*exit 1.*sudo wait-for-services.*boom"):
        _deploy(_platform(), FakeSsh(fail="wait-for-services"), ["healthy"])


def test_an_empty_control_address_is_refused_at_once():
    platform = _platform()
    deployer = NewContainerlabDeployer(mapping=platform)
    deployer._container_health = lambda container: "healthy"  # type: ignore[method-assign]
    deployer._sleep = lambda seconds: pytest.fail("must not wait on an empty host")  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match=r"leaf1: containerlab reported no management address"):
        deployer._wait_until_ready("leaf1", "clab-t-leaf1", "", platform.kind_mappings["vmos"].ssh)
