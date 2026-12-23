import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedLink,  # noqa: F401
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
from fabricgym._domain.fabric.graph import NodeRole


def _exec(container_id: str) -> ExecutorConfig:
    return ExecutorConfig.model_validate({"type": "docker", "container_id": container_id})


class TestDeployedNode:
    def test_create_deployed_node(self):
        node = DeployedNode(
            name="host1",
            role=NodeRole.HOST,
            tier=-1,
            group="leaf1",
            profile="linux-netshoot",
            kind="linux",
            nos_version="latest",
            fabric_ip="10.1.1.2",
            control_address="172.20.0.5",
            interfaces=[
                DeployedInterface(
                    name="eth1", ip="10.1.1.2", prefix_len=24, peer="leaf1", peer_port="eth3"
                )
            ],
            executor=_exec("clab-host1"),
        )
        assert node.fabric_ip == "10.1.1.2"
        assert node.executor.type == "docker"

    def test_gnmi_field_optional(self):
        node = DeployedNode(
            name="sw1",
            role=NodeRole.LEAF,
            tier=0,
            profile="p",
            kind="sonic",
            nos_version="20241211",
            fabric_ip=None,
            control_address="192.0.2.10",
            interfaces=[],
            executor=ExecutorConfig(type="ssh"),
        )
        assert node.gnmi is None

    def test_gnmi_field_round_trips(self):
        node = DeployedNode(
            name="sw1",
            role=NodeRole.LEAF,
            tier=0,
            profile="p",
            kind="sonic",
            nos_version="20241211",
            fabric_ip=None,
            control_address="192.0.2.10",
            interfaces=[],
            executor=ExecutorConfig(type="ssh"),
            gnmi=GnmiConfig(port=50051, tls_mode=GnmiTlsMode.SKIP_VERIFY),
        )
        rt = DeployedNode.model_validate(node.model_dump(mode="json"))
        assert rt.gnmi is not None
        assert rt.gnmi.port == 50051
        assert rt.gnmi.tls_mode == GnmiTlsMode.SKIP_VERIFY


class TestDeployedTopology:
    def _make_topo(self) -> DeployedTopology:
        nodes = [
            DeployedNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="1",
                fabric_ip="10.1.1.2",
                control_address="172.20.0.5",
                interfaces=[],
                executor=_exec("c1"),
            ),
            DeployedNode(
                name="host2",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="1",
                fabric_ip="10.1.1.3",
                control_address="172.20.0.6",
                interfaces=[],
                executor=_exec("c2"),
            ),
            DeployedNode(
                name="host3",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf2",
                profile="l",
                kind="linux",
                nos_version="1",
                fabric_ip="10.1.2.2",
                control_address="172.20.0.7",
                interfaces=[],
                executor=_exec("c3"),
            ),
            DeployedNode(
                name="spine1",
                role=NodeRole.SPINE,
                tier=1,
                profile="s",
                kind="sonic",
                nos_version="1",
                fabric_ip="10.0.0.1",
                control_address="172.20.0.2",
                interfaces=[],
                executor=_exec("c0"),
            ),
        ]
        return DeployedTopology(
            name="test",
            state=DeploymentState.DEPLOYED,
            platform="containerlab",
            nodes=nodes,
            links=[],
            measured_bandwidth_gbps=100.0,
            platform_stash={},
        )

    def test_hosts(self):
        assert len(self._make_topo().hosts()) == 3

    def test_hosts_by_group(self):
        groups = self._make_topo().hosts_by_group()
        assert len(groups["leaf1"]) == 2
        assert len(groups["leaf2"]) == 1

    def test_round_trip_yaml(self, tmp_path):
        topo = self._make_topo()
        path = tmp_path / "deployed.yaml"
        topo.save_yaml(path)
        loaded = DeployedTopology.load_yaml(path)
        assert loaded.name == "test"
        assert loaded.measured_bandwidth_gbps == 100.0
        assert len(loaded.hosts()) == 3

    def test_is_bound_topology_false(self):
        assert not DeployedTopology.is_bound_topology(self._make_topo())

    def test_is_bound_topology_true(self):
        from fabricgym._domain.fabric.bound import BoundTopology

        bound = BoundTopology(
            name="test", template="clos", params={}, platform="clab", nodes=[], links=[]
        )
        assert DeployedTopology.is_bound_topology(bound)

    def test_state_values(self):
        assert DeploymentState.DEPLOYED == "deployed"
        assert DeploymentState.FAILED == "failed"


class TestDeployedBoundSourceHash:
    def _empty_deployed(self, **overrides):
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        base = {
            "name": "t",
            "state": DeploymentState.DEPLOYED,
            "platform": "physical",
            "nodes": [],
            "links": [],
            "measured_bandwidth_gbps": None,
            "platform_stash": {},
        }
        base.update(overrides)
        return DeployedTopology(**base)

    def test_default_null(self):
        d = self._empty_deployed()
        assert d.bound_source_hash is None

    def test_populated(self):
        d = self._empty_deployed(bound_source_hash="a" * 64)
        assert d.bound_source_hash == "a" * 64

    def test_round_trip(self):
        from fabricgym._domain.fabric.deployed import DeployedTopology

        d = self._empty_deployed(bound_source_hash="abc123")
        reborn = DeployedTopology.model_validate(d.model_dump(mode="json"))
        assert reborn == d


class TestExecutorConfigCredentialRef:
    def test_default_is_none(self):
        cfg = ExecutorConfig(type="ssh")
        dumped = cfg.model_dump()
        assert "credential_ref" in dumped
        assert dumped["credential_ref"] is None

    def test_round_trip_with_ref(self):
        cfg = ExecutorConfig.model_validate(
            {"type": "ssh", "host": "host0", "interface": "enp1s0", "credential_ref": "agent-user"}
        )
        assert cfg.credential_ref == "agent-user"
        reborn = ExecutorConfig.model_validate(cfg.model_dump())
        assert reborn.credential_ref == "agent-user"

    def test_extras_still_allowed(self):
        cfg = ExecutorConfig.model_validate(
            {"type": "ssh", "host": "host0", "interface": "enp1s0", "vrf": "vrf-fab1"}
        )
        extras = cfg.model_extra or {}
        assert extras.get("host") == "host0"
        assert extras.get("vrf") == "vrf-fab1"


class TestDeployedTopologyCredentials:
    def test_default_is_none(self):
        topo = DeployedTopology(
            name="t",
            state=DeploymentState.DEPLOYED,
            platform="containerlab",
            nodes=[],
            links=[],
        )
        assert topo.credentials is None
        assert "credentials" in topo.model_dump()

    def test_round_trip_with_label(self):
        topo = DeployedTopology(
            name="t",
            state=DeploymentState.DEPLOYED,
            platform="physical",
            nodes=[],
            links=[],
            credentials="physical-lab",
        )
        reborn = DeployedTopology.model_validate(topo.model_dump())
        assert reborn.credentials == "physical-lab"


def test_deployed_interface_carries_peer_ip_and_l1_speed_mode():
    iface = DeployedInterface(
        name="Ethernet0",
        ip="10.0.0.1",
        prefix_len=31,
        peer="leaf-a",
        peer_port="Ethernet0",
        peer_ip="10.0.0.0",
        l1_speed_mode="100g_pam4_rs_fec",
    )
    assert iface.peer_ip == "10.0.0.0"
    assert iface.l1_speed_mode == "100g_pam4_rs_fec"


def test_deployed_interface_peer_ip_optional():
    iface = DeployedInterface(
        name="Ethernet0",
        ip="10.0.0.1",
        prefix_len=31,
        peer="leaf-a",
        peer_port="Ethernet0",
    )
    assert iface.peer_ip is None
    assert iface.l1_speed_mode is None


def test_deployed_node_uses_control_address():
    """control_address replaces the old mgmt_ip field (hard rename, no alias)."""
    node = DeployedNode(
        name="host1",
        role=NodeRole.HOST,
        tier=-1,
        profile="netshoot-host",
        kind="linux",
        nos_version="latest",
        fabric_ip="10.0.0.1",
        control_address="10.0.0.99",
        interfaces=[],
        executor=ExecutorConfig(type="ssh", host="10.0.0.99"),
    )
    assert node.control_address == "10.0.0.99"
    # The old field name is gone — no alias.
    assert "mgmt_ip" not in type(node).model_fields


def test_unmanaged_interface_omits_l3():
    iface = DeployedInterface(name="1.1", peer="switch1", peer_port="Ethernet64")
    assert iface.ip is None and iface.prefix_len is None
    assert iface.has_l3() is False


def test_addressed_interface_has_l3():
    iface = DeployedInterface(name="eth1", ip="10.0.0.1", prefix_len=31, peer="s", peer_port="e1")
    assert iface.has_l3() is True


def test_legacy_empty_string_ip_rejected():
    with pytest.raises(ValidationError, match=r"ip: '' .*re-deploy") as exc_info:
        DeployedInterface(name="eth1", ip="", prefix_len=24, peer="s", peer_port="e1")
    assert "fabric_ip" not in str(exc_info.value)


def test_legacy_empty_string_fabric_ip_rejected():
    with pytest.raises(ValidationError, match=r"fabric_ip: '' .*re-deploy"):
        DeployedNode(
            name="h1",
            role=NodeRole.HOST,
            tier=-1,
            profile="p",
            kind="linux",
            nos_version="1",
            fabric_ip="",
            control_address="192.0.2.10",
            interfaces=[],
            executor=_exec("c-h1"),
        )
