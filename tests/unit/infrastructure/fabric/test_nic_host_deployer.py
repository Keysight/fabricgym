from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from fabricgym._domain.fabric.graph import NodeRole


def _make_nic_host_bound() -> BoundTopology:
    """Create a minimal nic-host BoundTopology with two NICs."""
    return BoundTopology(
        name="nic-host-test",
        template="flat",
        params={"hosts": 2},
        platform="nic-host",
        nodes=[
            BoundNode(
                name="host0",
                role=NodeRole.HOST,
                tier=-1,
                group="rack0",
                profile="bare",
                kind="linux",
                nos_version="latest",
                interfaces=[
                    BoundInterface(
                        name="eth1",
                        port_index=1,
                        peer="host1",
                        peer_port="eth1",
                        ip="10.0.0.1",
                        prefix_len=24,
                    ),
                ],
                global_config=[],
                interface_config={},
            ),
            BoundNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="rack0",
                profile="bare",
                kind="linux",
                nos_version="latest",
                interfaces=[
                    BoundInterface(
                        name="eth1",
                        port_index=1,
                        peer="host0",
                        peer_port="eth1",
                        ip="10.0.0.2",
                        prefix_len=24,
                    ),
                ],
                global_config=[],
                interface_config={},
            ),
        ],
        links=[
            BoundLink(src_node="host0", src_port="eth1", dst_node="host1", dst_port="eth1"),
        ],
    )


@pytest.mark.unit
class TestNicHostDeployer:
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_interface_ip")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_validator")
    def test_deploy_returns_deployed_topology(self, mock_validator, mock_ssh_exec, mock_get_ip):
        from fabricgym._infrastructure.fabric.nic_host_deployer import (
            NicHostDeployer,
        )

        # Validator setup
        v = MagicMock()
        v.settings.get_ssh_target.return_value = "user@testhost"
        mock_validator.return_value = v

        # ssh_exec succeeds
        mock_ssh_exec.return_value = MagicMock(returncode=0)

        # get_interface_ip returns the configured IPs
        mock_get_ip.side_effect = ["10.0.0.1", "10.0.0.2"]

        deployer = NicHostDeployer(ssh_host="testhost")
        deployed = deployer.deploy(_make_nic_host_bound())

        assert isinstance(deployed, DeployedTopology)
        assert deployed.state == DeploymentState.DEPLOYED
        assert deployed.platform == "nic-host"
        assert deployed.deployer == "nic-host"
        assert len(deployed.nodes) == 2

        # Check fabric_ip is set from the NIC's configured IP
        h0 = next(n for n in deployed.nodes if n.name == "host0")
        assert h0.fabric_ip == "10.0.0.1"

        h1 = next(n for n in deployed.nodes if n.name == "host1")
        assert h1.fabric_ip == "10.0.0.2"

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_interface_ip")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_validator")
    def test_deploy_copies_telemetry_onto_every_node(
        self, mock_validator, mock_ssh_exec, mock_get_ip
    ):
        """A dropped copy would leave None, which the run refuses as built
        before declarations."""
        from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer

        v = MagicMock()
        v.settings.get_ssh_target.return_value = "user@testhost"
        mock_validator.return_value = v
        mock_ssh_exec.return_value = MagicMock(returncode=0)
        mock_get_ip.side_effect = ["10.0.0.1", "10.0.0.2"]
        base = _make_nic_host_bound()
        declared = {"host0": ["netdev"], "host1": []}
        bound = base.model_copy(
            update={
                "nodes": [n.model_copy(update={"telemetry": declared[n.name]}) for n in base.nodes]
            }
        )

        deployed = NicHostDeployer(ssh_host="testhost").deploy(bound)

        assert [n.name for n in deployed.nodes] == [n.name for n in bound.nodes]
        for dnode, bnode in zip(deployed.nodes, bound.nodes, strict=True):
            assert dnode.telemetry == bnode.telemetry, dnode.name
        assert [n.telemetry for n in deployed.nodes] == [["netdev"], []]

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_interface_ip")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_validator")
    def test_deploy_sets_ssh_executor(self, mock_validator, mock_ssh_exec, mock_get_ip):
        from fabricgym._infrastructure.fabric.nic_host_deployer import (
            NicHostDeployer,
        )

        v = MagicMock()
        v.settings.get_ssh_target.return_value = "user@testhost"
        mock_validator.return_value = v
        mock_ssh_exec.return_value = MagicMock(returncode=0)
        mock_get_ip.side_effect = ["10.0.0.1", "10.0.0.2"]

        deployer = NicHostDeployer(ssh_host="testhost")
        deployed = deployer.deploy(_make_nic_host_bound())

        h0 = next(n for n in deployed.nodes if n.name == "host0")
        assert h0.executor.type == "ssh"
        assert h0.executor.host == "user@testhost"  # type: ignore[attr-defined]
        assert h0.executor.interface == "eth1"  # type: ignore[attr-defined]

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_interface_ip")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_validator")
    def test_deploy_platform_stash(self, mock_validator, mock_ssh_exec, mock_get_ip):
        from fabricgym._infrastructure.fabric.nic_host_deployer import (
            NicHostDeployer,
        )

        v = MagicMock()
        v.settings.get_ssh_target.return_value = "user@testhost"
        mock_validator.return_value = v
        mock_ssh_exec.return_value = MagicMock(returncode=0)
        mock_get_ip.side_effect = ["10.0.0.1", "10.0.0.2"]

        deployer = NicHostDeployer(ssh_host="testhost")
        deployed = deployer.deploy(_make_nic_host_bound())

        assert deployed.platform_stash == {"nic-host": {"ssh_host": "testhost"}}

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_interface_ip")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_validator")
    def test_records_live_under_the_platform_name(self, mock_validator, mock_ssh_exec, mock_get_ip):
        """Any platform naming this deployer gets its own name on the record and
        as the stash key, and destroy reads the SSH host back from there."""
        from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer

        v = MagicMock()
        v.settings.get_ssh_target.side_effect = lambda host, **_: f"user@{host}"
        mock_validator.return_value = v
        mock_ssh_exec.return_value = MagicMock(returncode=0)
        mock_get_ip.side_effect = ["10.0.0.1", "10.0.0.2"]

        bound = _make_nic_host_bound().model_copy(update={"platform": "rig-a"})
        deployed = NicHostDeployer(ssh_host="deployhost").deploy(bound)
        assert deployed.platform == "rig-a"
        assert deployed.deployer == "nic-host"
        assert deployed.platform_stash == {"rig-a": {"ssh_host": "deployhost"}}

        mock_ssh_exec.reset_mock()
        # A deployer built with another host still flushes the recorded one.
        NicHostDeployer(ssh_host="otherhost").destroy(deployed)
        targets = {c.args[0] for c in mock_ssh_exec.call_args_list}
        assert targets == {"user@deployhost"}

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_validator")
    def test_destroy_does_not_raise(self, mock_validator, mock_ssh_exec):
        from fabricgym._infrastructure.fabric.nic_host_deployer import (
            NicHostDeployer,
        )

        v = MagicMock()
        v.settings.get_ssh_target.return_value = "user@testhost"
        mock_validator.return_value = v
        mock_ssh_exec.return_value = MagicMock(returncode=0)

        deployer = NicHostDeployer(ssh_host="testhost")

        # Build a minimal DeployedTopology
        deployed = DeployedTopology(
            name="nic-host-test",
            state=DeploymentState.DEPLOYED,
            platform="nic-host",
            nodes=[],
            links=[],
            platform_stash={"nic-host": {"ssh_host": "testhost"}},
        )

        # Should not raise
        deployer.destroy(deployed)

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_validator")
    def test_destroy_handles_timeout(self, mock_validator, mock_ssh_exec):
        """destroy() should not raise even if ssh_exec raises TimeoutExpired."""
        import subprocess

        from fabricgym._domain.fabric.deployed import (
            DeployedInterface,
            DeployedNode,
            ExecutorConfig,
        )
        from fabricgym._infrastructure.fabric.nic_host_deployer import (
            NicHostDeployer,
        )

        v = MagicMock()
        v.settings.get_ssh_target.return_value = "user@testhost"
        mock_validator.return_value = v
        mock_ssh_exec.side_effect = subprocess.TimeoutExpired(cmd="ssh", timeout=30)

        deployer = NicHostDeployer(ssh_host="testhost")
        deployed = DeployedTopology(
            name="nic-host-test",
            state=DeploymentState.DEPLOYED,
            platform="nic-host",
            nodes=[
                DeployedNode(
                    name="host0",
                    role=NodeRole.HOST,
                    tier=-1,
                    group="rack0",
                    profile="bare",
                    kind="linux",
                    nos_version="latest",
                    fabric_ip="10.0.0.1",
                    control_address="",
                    interfaces=[
                        DeployedInterface(
                            name="eth1",
                            ip="10.0.0.1",
                            prefix_len=24,
                            peer="host1",
                            peer_port="eth1",
                        )
                    ],
                    executor=ExecutorConfig(type="ssh", host="user@testhost", interface="eth1"),
                ),
            ],
            links=[],
            platform_stash={"nic-host": {"ssh_host": "testhost"}},
        )

        # Should not raise
        deployer.destroy(deployed)

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_interface_ip")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_validator")
    def test_deploy_executor_interface_matches_fabric_ip(
        self, mock_validator, mock_ssh_exec, mock_get_ip
    ):
        """ExecutorConfig.interface should be the interface carrying fabric_ip."""
        from fabricgym._infrastructure.fabric.nic_host_deployer import (
            NicHostDeployer,
        )

        v = MagicMock()
        v.settings.get_ssh_target.return_value = "user@testhost"
        mock_validator.return_value = v
        mock_ssh_exec.return_value = MagicMock(returncode=0)
        mock_get_ip.side_effect = ["10.0.0.1", "10.0.0.2"]

        # Build a bound topology where host0 has two interfaces
        bound = BoundTopology(
            name="nic-host-test",
            template="flat",
            params={"hosts": 2},
            platform="nic-host",
            nodes=[
                BoundNode(
                    name="host0",
                    role=NodeRole.HOST,
                    tier=-1,
                    group="rack0",
                    profile="bare",
                    kind="linux",
                    nos_version="latest",
                    interfaces=[
                        BoundInterface(
                            name="eth1",
                            port_index=1,
                            peer="host1",
                            peer_port="eth1",
                            ip="10.0.0.1",
                            prefix_len=24,
                        ),
                        BoundInterface(
                            name="eth2",
                            port_index=2,
                            peer="host1",
                            peer_port="eth2",
                            ip="10.0.0.3",
                            prefix_len=24,
                        ),
                    ],
                    global_config=[],
                    interface_config={},
                ),
            ],
            links=[],
        )

        deployer = NicHostDeployer(ssh_host="testhost")
        deployed = deployer.deploy(bound)

        h0 = next(n for n in deployed.nodes if n.name == "host0")
        # fabric_ip comes from the first discovered IP (eth1)
        assert h0.fabric_ip == "10.0.0.1"
        # executor interface should match the interface that carries fabric_ip
        assert h0.executor.interface == "eth1"  # type: ignore[attr-defined]


def _strip_addresses(bound: BoundTopology, *, keep_ip: bool) -> BoundTopology:
    """host0's NIC with its address removed (or only its prefix length)."""
    host0 = bound.nodes[0]
    update = {"prefix_len": None} if keep_ip else {"ip": None, "prefix_len": None}
    iface = host0.interfaces[0].model_copy(update=update)
    node = host0.model_copy(update={"interfaces": [iface]})
    return bound.model_copy(update={"nodes": [node, *bound.nodes[1:]]})


@pytest.mark.unit
class TestNicHostDeployerBoundAddresses:
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_interface_ip")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    def test_unaddressed_nic_is_left_alone(self, mock_ssh_exec, mock_get_ip):
        """A NIC build left unaddressed (adopt/none) gets no commands."""
        from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer

        mock_ssh_exec.return_value = MagicMock(returncode=0)
        mock_get_ip.return_value = "10.0.0.2"
        bound = _strip_addresses(_make_nic_host_bound(), keep_ip=False)

        deployed = NicHostDeployer(ssh_host="user@h").deploy(bound)

        commands = [c.args[1] for c in mock_ssh_exec.call_args_list]
        assert commands == [
            "sudo ip addr flush dev eth1",
            "sudo ip addr add 10.0.0.2/24 dev eth1 && sudo ip link set eth1 up",
        ]
        host0, host1 = deployed.nodes
        assert (host0.interfaces[0].ip, host0.fabric_ip) == (None, None)
        assert host1.interfaces[0].peer_ip is None

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    def test_ip_without_prefix_len_fails_loud(self, mock_ssh_exec):
        from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer

        bound = _strip_addresses(_make_nic_host_bound(), keep_ip=True)
        with pytest.raises(RuntimeError, match="no prefix_len"):
            NicHostDeployer(ssh_host="user@h").deploy(bound)
        mock_ssh_exec.assert_not_called()

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_interface_ip")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    def test_site_mode_none_addresses_nothing(self, mock_ssh_exec, mock_get_ip):
        """On a site `mode: none` the bound's IPs are declared intent, handed to
        plugins in `addressing`, never configured on a NIC."""
        from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer

        bound = _make_nic_host_bound().model_copy(update={"addressing_source": "none"})
        deployed = NicHostDeployer(ssh_host="user@h").deploy(bound)

        mock_ssh_exec.assert_not_called()
        assert not any(i.has_l3() for n in deployed.nodes for i in n.interfaces)
        assert deployed.addressing is not None
        assert {(x.node, x.ip) for x in deployed.addressing.links} == {
            ("host0", "10.0.0.1"),
            ("host1", "10.0.0.2"),
        }

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    def test_platform_source_none_addresses_nothing_without_a_site_mode(self, mock_ssh_exec):
        """A rig platform whose own file says `source: none` leaves the NICs alone
        even when the site sets no mode, so the bound records no source."""
        from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer

        bound = _make_nic_host_bound()
        assert bound.addressing_source is None
        deployed = NicHostDeployer(ssh_host="user@h", platform_source="none").deploy(bound)

        mock_ssh_exec.assert_not_called()
        assert not any(i.has_l3() for n in deployed.nodes for i in n.interfaces)

    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_interface_ip")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    def test_a_recorded_site_mode_wins_over_the_platform_source(self, mock_ssh_exec, mock_get_ip):
        from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer

        mock_ssh_exec.return_value = MagicMock(returncode=0)
        mock_get_ip.return_value = "10.0.0.2"
        bound = _make_nic_host_bound().model_copy(update={"addressing_source": "allocate"})
        NicHostDeployer(ssh_host="user@h", platform_source="none").deploy(bound)

        assert any("ip addr add" in c.args[1] for c in mock_ssh_exec.call_args_list)
