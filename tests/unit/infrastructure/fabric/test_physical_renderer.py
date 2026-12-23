"""Unit tests for PhysicalRenderer."""

from __future__ import annotations

import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
from fabricgym._infrastructure.fabric.addressing import AddressAllocator
from fabricgym._infrastructure.fabric.physical_renderer import PhysicalRenderer
from tests.platform_helpers import ROLE_DEFAULTS


def _make_platform() -> PlatformMapping:
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="physical",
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
                boot_delay=60,
            ),
            "linux": KindMapping(
                image_template="nicolaka/netshoot:latest",
                config_method="exec",
                telemetry="none",
            ),
        },
    )


@pytest.mark.unit
@pytest.mark.unit
class TestRenderHostRoutesOnly:
    """I4: physical linux-host `host_link_config` route lines (`ip route
    del/add default`) must still be pushed even though desired-state
    interface config (`ip addr replace`) flows through the merge/replace
    deploy paths."""

    def _make_bound_with_host_routes(self) -> BoundTopology:
        return BoundTopology(
            name="test-physical",
            template="clos",
            params={"spines": 0, "leaves": 1, "hosts_per_leaf": 1},
            platform="physical",
            nodes=[
                BoundNode(
                    name="leaf1",
                    role=NodeRole.LEAF,
                    tier=0,
                    profile="sonic-leaf",
                    kind="sonic",
                    nos_version="202305",
                    interfaces=[
                        BoundInterface(name="eth1", port_index=1, peer="host1", peer_port="eth1"),
                    ],
                    interface_config={
                        "eth1": ["config interface ip add Ethernet0 {ip}/{prefix_len}"],
                    },
                    credential_ref="leaf-creds",
                    host="192.168.1.10",
                ),
                BoundNode(
                    name="host1",
                    role=NodeRole.HOST,
                    tier=-1,
                    group="leaf1",
                    profile="netshoot-host",
                    kind="linux",
                    nos_version="latest",
                    interfaces=[
                        BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
                    ],
                    interface_config={
                        "eth1": [
                            "ip addr add {ip}/{prefix_len} dev eth1",
                            "ip route del default",
                            "ip route add default via {peer_ip}",
                        ],
                    },
                    credential_ref=None,
                    host=None,
                ),
            ],
            links=[
                BoundLink(src_node="leaf1", src_port="eth1", dst_node="host1", dst_port="eth1"),
            ],
        )

    def test_resolves_peer_ip_and_drops_ip_addr_add(self):
        platform = _make_platform()
        bound = self._make_bound_with_host_routes()
        plan = AddressAllocator(platform.addressing).allocate(bound)
        renderer = PhysicalRenderer(platform)

        plans = renderer.render_host_routes_only(bound, plan)

        host_plan = next(p for p in plans if p.node_name == "host1")
        peer_ip = plan.get_ip("leaf1", "eth1")
        assert peer_ip
        assert host_plan.commands == [
            "ip route del default",
            f"ip route add default via {peer_ip}",
        ]
        assert not any("ip addr add" in cmd for cmd in host_plan.commands)
        assert host_plan.save_command is None

    def test_sonic_node_not_included(self):
        platform = _make_platform()
        bound = self._make_bound_with_host_routes()
        plan = AddressAllocator(platform.addressing).allocate(bound)
        renderer = PhysicalRenderer(platform)

        plans = renderer.render_host_routes_only(bound, plan)

        assert all(p.node_name != "leaf1" for p in plans)
