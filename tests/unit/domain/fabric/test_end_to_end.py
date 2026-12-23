"""End-to-end: build → simulate deploy → create ranks."""

from unittest.mock import MagicMock, patch

from fabricgym._application.rank_builder import create_ranks
from fabricgym._application.topology_builder import TopologyBuilder
from fabricgym._domain.fabric.binding import RoleBinding
from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
from fabricgym._domain.fabric.profile import DeviceProfile, InterfaceNaming
from fabricgym._domain.fabric.templates.clos import ClosTemplate
from fabricgym._infrastructure.fabric.addressing import AddressAllocator
from tests.platform_helpers import ROLE_DEFAULTS


class TestEndToEnd:
    def test_build_to_deployed_to_ranks(self):
        """Full pipeline without actually calling containerlab."""
        profiles = {
            "sonic-spine": DeviceProfile(
                name="sonic-spine",
                kind="sonic",
                nos_version="202305",
                nos_interface_naming=InterfaceNaming(format="eth{n}"),
                defaults={"mtu": 9000},
                fabric_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
                global_config=["sysctl -w net.ipv4.ip_forward=1"],
            ),
            "sonic-leaf": DeviceProfile(
                name="sonic-leaf",
                kind="sonic",
                nos_version="202305",
                nos_interface_naming=InterfaceNaming(format="eth{n}"),
                defaults={"mtu": 9000},
                fabric_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
                host_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
                global_config=["sysctl -w net.ipv4.ip_forward=1"],
            ),
            "linux-host": DeviceProfile(
                name="linux-host",
                kind="linux",
                nos_version="latest",
                nos_interface_naming=InterfaceNaming(format="eth{n}"),
                defaults={"mtu": 1500},
                host_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
            ),
        }
        binding = RoleBinding(
            defaults={
                NodeRole.SPINE: "sonic-spine",
                NodeRole.LEAF: "sonic-leaf",
                NodeRole.HOST: "linux-host",
            }
        )
        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="containerlab",
            addressing=AddressingConfig(
                source="allocate",
                fabric_base="10.0.0.0/16",
                host_base="10.1.0.0/16",
            ),
            kind_mappings={
                "sonic": KindMapping(
                    image_template="sonic:{nos_version}", config_method="exec", telemetry="none"
                ),
                "linux": KindMapping(
                    image_template="netshoot:latest", config_method="exec", telemetry="none"
                ),
            },
        )

        # Build
        builder = TopologyBuilder(profiles=profiles, binding=binding, platform="containerlab")
        bound = builder.build(
            name="test-clos",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
        )
        assert len(bound.nodes) == 8
        assert len(bound.hosts()) == 4

        # Simulate deploy: allocate IPs and construct DeployedTopology
        allocator = AddressAllocator(platform.addressing)
        plan = allocator.allocate(bound)

        deployed_nodes = []
        for bnode in bound.nodes:
            fabric_ip = plan.fabric_ip(bnode.name) or ""
            control_address = bnode.control_address or bnode.host or ""
            interfaces = [
                DeployedInterface(
                    name=bi.name,
                    ip=plan.get_ip(bnode.name, bi.name) or "",
                    prefix_len=plan.get_prefix_len(bnode.name, bi.name) or 24,
                    peer=bi.peer,
                    peer_port=bi.peer_port,
                )
                for bi in bnode.interfaces
            ]
            deployed_nodes.append(
                DeployedNode(
                    name=bnode.name,
                    role=bnode.role,
                    tier=bnode.tier,
                    group=bnode.group,
                    profile=bnode.profile,
                    kind=bnode.kind,
                    nos_version=bnode.nos_version,
                    fabric_ip=fabric_ip,
                    control_address=control_address,
                    interfaces=interfaces,
                    executor=ExecutorConfig.model_validate(
                        {"type": "docker", "container_id": f"clab-{bnode.name}"}
                    ),
                )
            )

        deployed = DeployedTopology(
            name="test-clos",
            state=DeploymentState.DEPLOYED,
            platform="containerlab",
            nodes=deployed_nodes,
            links=[],
            measured_bandwidth_gbps=100.0,
            platform_stash={},
        )

        # Verify DeployedTopology
        assert len(deployed.hosts()) == 4
        groups = deployed.hosts_by_group()
        assert len(groups) == 2
        assert len(groups["leaf1"]) == 2
        assert len(groups["leaf2"]) == 2

        # Create ranks (mocked executors)
        with patch("fabricgym._application.rank_builder.create_executor") as mock_exec:
            mock_exec.return_value = MagicMock()
            ranks = create_ranks(deployed)
            assert len(ranks) == 4
            assert all(r.ip for r in ranks)
            ips = [r.ip for r in ranks]
            assert len(set(ips)) == 4  # All unique

    def test_round_trip_persistence(self, tmp_path):
        """BoundTopology → save → load → verify."""
        profiles = {
            "linux": DeviceProfile(
                name="linux",
                kind="linux",
                nos_version="latest",
                nos_interface_naming=InterfaceNaming(format="eth{n}"),
                host_link_config=["ip addr add {ip}/{prefix_len} dev {interface}"],
            ),
        }
        binding = RoleBinding(
            defaults={NodeRole.SPINE: "linux", NodeRole.LEAF: "linux", NodeRole.HOST: "linux"}
        )
        builder = TopologyBuilder(profiles=profiles, binding=binding, platform="containerlab")
        bound = builder.build(
            name="test",
            template=ClosTemplate(),
            params={"spines": 1, "leaves": 1, "hosts_per_leaf": 2},
        )
        path = tmp_path / "bound.yaml"
        bound.save_yaml(path)
        from fabricgym._domain.fabric.bound import BoundTopology

        loaded = BoundTopology.load_yaml(path)
        assert loaded.name == bound.name
        assert len(loaded.nodes) == len(bound.nodes)
        assert len(loaded.hosts()) == 2
