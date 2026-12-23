"""End-to-end test: template → build → render → validate."""

import pytest
import yaml

from fabricgym._application.topology_builder import TopologyBuilder
from fabricgym._domain.fabric.binding import RoleBinding
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
from fabricgym._domain.fabric.profile import DeviceProfile, InterfaceNaming
from fabricgym._domain.fabric.templates.clos import ClosTemplate
from fabricgym._infrastructure.fabric.addressing import AddressAllocator
from fabricgym._infrastructure.fabric.containerlab_renderer import ContainerlabRenderer
from tests.platform_helpers import ROLE_DEFAULTS


@pytest.fixture
def profiles():
    return {
        "sonic-spine": DeviceProfile(
            name="sonic-spine",
            kind="sonic",
            nos_version="202305",
            nos_interface_naming=InterfaceNaming(format="eth{n}"),
            defaults={"mtu": 9000},
            fabric_link_config=[
                "ip addr add {ip}/{prefix_len} dev {interface}",
                "ip link set {interface} mtu {mtu}",
            ],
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


@pytest.fixture
def binding():
    return RoleBinding(
        defaults={
            NodeRole.SPINE: "sonic-spine",
            NodeRole.LEAF: "sonic-leaf",
            NodeRole.HOST: "linux-host",
        }
    )


@pytest.fixture
def platform():
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="containerlab",
        addressing=AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=24,
        ),
        kind_mappings={
            "sonic": KindMapping(
                image_template="docker-sonic-vs:{nos_version}",
                config_method="exec",
                telemetry="none",
            ),
            "linux": KindMapping(
                image_template="nicolaka/netshoot:latest", config_method="exec", telemetry="none"
            ),
        },
    )


class TestFullPipeline:
    def test_clos_4h_build_and_render(self, profiles, binding, platform):
        builder = TopologyBuilder(profiles=profiles, binding=binding, platform="containerlab")
        bound = builder.build(
            name="clos-4h",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
        )
        assert len(bound.nodes) == 8
        assert len(bound.hosts()) == 4
        renderer = ContainerlabRenderer(platform)
        plan = AddressAllocator(platform.addressing).allocate(bound)
        clab_yaml = renderer.render(bound, plan)
        parsed = yaml.safe_load(clab_yaml)
        assert parsed["name"] == "clos-4h"
        assert len(parsed["topology"]["nodes"]) == 8
        assert len(parsed["topology"]["links"]) == 8
        assert parsed["topology"]["nodes"]["spine1"]["image"] == "docker-sonic-vs:202305"
        assert parsed["topology"]["nodes"]["host1"]["image"] == "nicolaka/netshoot:latest"
        for _node_name, node_cfg in parsed["topology"]["nodes"].items():
            for cmd in node_cfg.get("exec", []):
                assert "{ip}" not in cmd
                assert "{prefix_len}" not in cmd

    def test_round_trip_bound_yaml(self, profiles, binding, tmp_path):
        builder = TopologyBuilder(profiles=profiles, binding=binding, platform="containerlab")
        bound = builder.build(
            name="test",
            template=ClosTemplate(),
            params={"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
        )
        path = tmp_path / "bound.yaml"
        bound.save_yaml(path)
        from fabricgym._domain.fabric.bound import BoundTopology

        loaded = BoundTopology.load_yaml(path)
        assert loaded.name == bound.name
        assert len(loaded.nodes) == len(bound.nodes)
