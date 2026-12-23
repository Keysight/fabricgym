import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig
from fabricgym._infrastructure.fabric.addressing import AddressAllocator


def _make_simple_bound_topo() -> BoundTopology:
    """spine1 -- leaf1 -- host1"""
    return BoundTopology(
        name="test",
        template="clos",
        params={"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
        platform="containerlab",
        nodes=[
            BoundNode(
                name="spine1",
                role=NodeRole.SPINE,
                tier=1,
                profile="s",
                kind="sonic",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
            BoundNode(
                name="leaf1",
                role=NodeRole.LEAF,
                tier=0,
                profile="s",
                kind="sonic",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
                    BoundInterface(name="eth2", port_index=2, peer="host1", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
            BoundNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth2"),
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
        ],
        links=[
            BoundLink(src_node="spine1", src_port="eth1", dst_node="leaf1", dst_port="eth1"),
            BoundLink(src_node="leaf1", src_port="eth2", dst_node="host1", dst_port="eth1"),
        ],
    )


def _make_multi_host_topo() -> BoundTopology:
    """leaf1 -- host1, leaf1 -- host2, leaf2 -- host3 (2 hosts under leaf1, 1 under leaf2)"""
    return BoundTopology(
        name="multi",
        template="clos",
        params={"spines": 1, "leaves": 2, "hosts_per_leaf": 2},
        platform="containerlab",
        nodes=[
            BoundNode(
                name="spine1",
                role=NodeRole.SPINE,
                tier=1,
                profile="s",
                kind="sonic",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
                    BoundInterface(name="eth2", port_index=2, peer="leaf2", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
            BoundNode(
                name="leaf1",
                role=NodeRole.LEAF,
                tier=0,
                profile="s",
                kind="sonic",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
                    BoundInterface(name="eth2", port_index=2, peer="host1", peer_port="eth1"),
                    BoundInterface(name="eth3", port_index=3, peer="host2", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
            BoundNode(
                name="leaf2",
                role=NodeRole.LEAF,
                tier=0,
                profile="s",
                kind="sonic",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth2"),
                    BoundInterface(name="eth2", port_index=2, peer="host3", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
            BoundNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth2")
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
            BoundNode(
                name="host2",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth3")
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
            BoundNode(
                name="host3",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf2",
                profile="l",
                kind="linux",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf2", peer_port="eth2")
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
        ],
        links=[
            BoundLink(src_node="spine1", src_port="eth1", dst_node="leaf1", dst_port="eth1"),
            BoundLink(src_node="spine1", src_port="eth2", dst_node="leaf2", dst_port="eth1"),
            BoundLink(src_node="leaf1", src_port="eth2", dst_node="host1", dst_port="eth1"),
            BoundLink(src_node="leaf1", src_port="eth3", dst_node="host2", dst_port="eth1"),
            BoundLink(src_node="leaf2", src_port="eth2", dst_node="host3", dst_port="eth1"),
        ],
    )


class TestAddressAllocator:
    def test_allocate_fabric_links(self):
        config = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=31,
        )
        plan = AddressAllocator(config).allocate(_make_simple_bound_topo())
        assert plan.get_ip("spine1", "eth1") is not None
        assert plan.get_ip("leaf1", "eth1") is not None
        assert plan.get_prefix_len("spine1", "eth1") == 31

    def test_allocate_host_links(self):
        config = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=31,
        )
        plan = AddressAllocator(config).allocate(_make_simple_bound_topo())
        assert plan.get_ip("host1", "eth1") is not None
        assert plan.get_prefix_len("host1", "eth1") == 31

    def test_fabric_ip_for_host(self):
        config = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=31,
        )
        plan = AddressAllocator(config).allocate(_make_simple_bound_topo())
        assert plan.fabric_ip("host1") == plan.get_ip("host1", "eth1")

    def test_no_overlapping_subnets(self):
        config = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=31,
        )
        plan = AddressAllocator(config).allocate(_make_simple_bound_topo())
        all_ips = plan.all_interface_ips()
        assert len(all_ips) == len(set(all_ips))

    def test_host_prefix_30_respected(self):
        """With host_prefix=30, each host-leaf link gets a /30 subnet."""
        config = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=30,
        )
        plan = AddressAllocator(config).allocate(_make_simple_bound_topo())
        assert plan.get_prefix_len("host1", "eth1") == 30
        assert plan.get_prefix_len("leaf1", "eth2") == 30

    def test_host_prefix_28_respected(self):
        """With host_prefix=28, each host-leaf link gets a /28 subnet."""
        config = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=28,
        )
        plan = AddressAllocator(config).allocate(_make_simple_bound_topo())
        assert plan.get_prefix_len("host1", "eth1") == 28
        assert plan.get_prefix_len("leaf1", "eth2") == 28

    def test_multi_host_unique_leaf_ips(self):
        """Each leaf interface gets a unique IP even with multiple hosts per leaf."""
        config = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=31,
        )
        plan = AddressAllocator(config).allocate(_make_multi_host_topo())
        leaf1_eth2 = plan.get_ip("leaf1", "eth2")
        leaf1_eth3 = plan.get_ip("leaf1", "eth3")
        # Each leaf port must have a unique IP
        assert leaf1_eth2 != leaf1_eth3

    def test_multi_host_no_overlapping_ips(self):
        """No duplicate IPs across all interfaces in a multi-host topology."""
        config = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=31,
        )
        plan = AddressAllocator(config).allocate(_make_multi_host_topo())
        all_ips = plan.all_interface_ips()
        assert len(all_ips) == len(set(all_ips))

    def test_multi_host_with_host_prefix_30(self):
        """Multi-host topology with /30 per link still gets unique leaf IPs."""
        config = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=30,
        )
        plan = AddressAllocator(config).allocate(_make_multi_host_topo())
        all_ips = plan.all_interface_ips()
        assert len(all_ips) == len(set(all_ips))
        # All host links use /30
        assert plan.get_prefix_len("host1", "eth1") == 30
        assert plan.get_prefix_len("host2", "eth1") == 30
        assert plan.get_prefix_len("host3", "eth1") == 30


class TestAddressExhaustion:
    """A10: exhausted subnet iterators must raise, not silently break."""

    def test_fabric_exhaustion_raises(self):

        # /31 fabric_base + /31 per link = 1 link max; ask for 2.
        config = AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/31",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=24,
        )
        topo = BoundTopology(
            name="t",
            template="clos",
            params={"spines": 2, "leaves": 1, "hosts_per_leaf": 0},
            platform="test",
            nodes=[
                BoundNode(
                    name="spine1",
                    role=NodeRole.SPINE,
                    tier=1,
                    profile="s",
                    kind="sonic",
                    nos_version="1",
                    interfaces=[
                        BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
                    ],
                ),
                BoundNode(
                    name="spine2",
                    role=NodeRole.SPINE,
                    tier=1,
                    profile="s",
                    kind="sonic",
                    nos_version="1",
                    interfaces=[
                        BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth2"),
                    ],
                ),
                BoundNode(
                    name="leaf1",
                    role=NodeRole.LEAF,
                    tier=0,
                    profile="s",
                    kind="sonic",
                    nos_version="1",
                    interfaces=[
                        BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
                        BoundInterface(name="eth2", port_index=2, peer="spine2", peer_port="eth1"),
                    ],
                ),
            ],
            links=[
                BoundLink(src_node="spine1", src_port="eth1", dst_node="leaf1", dst_port="eth1"),
                BoundLink(src_node="spine2", src_port="eth1", dst_node="leaf1", dst_port="eth2"),
            ],
        )
        with pytest.raises(ValueError, match="Address space exhausted.*fabric"):
            AddressAllocator(config).allocate(topo)


class TestAddressPlanFromBound:
    """Verify address_plan_from_bound is the deploy plan on allocate and adopt."""

    def _bound_with_l3(self) -> BoundTopology:
        return BoundTopology(
            name="t",
            template="clos",
            params={},
            platform="physical",
            nodes=[
                BoundNode(
                    name="spine1",
                    role=NodeRole.SPINE,
                    tier=1,
                    profile="p",
                    kind="sonic",
                    nos_version="1",
                    interfaces=[
                        BoundInterface(
                            name="Eth0",
                            port_index=1,
                            peer="leaf1",
                            peer_port="Eth0",
                            ip="10.0.0.0",
                            prefix_len=31,
                        ),
                        BoundInterface(
                            name="Eth1",
                            port_index=2,
                            peer="leaf2",
                            peer_port="Eth0",
                            ip="10.0.0.2",
                            prefix_len=31,
                        ),
                    ],
                ),
                BoundNode(
                    name="host1",
                    role=NodeRole.HOST,
                    tier=3,
                    profile="p",
                    kind="linux",
                    nos_version="1",
                    interfaces=[
                        BoundInterface(
                            name="eth1",
                            port_index=1,
                            peer="leaf1",
                            peer_port="Eth1",
                            ip="32.0.1.1",
                            prefix_len=24,
                        ),
                    ],
                ),
            ],
            links=[],
        )

    def test_per_interface_ips_populated(self):
        from fabricgym._infrastructure.fabric.addressing import address_plan_from_bound

        plan = address_plan_from_bound(self._bound_with_l3())
        assert plan.get_ip("spine1", "Eth0") == "10.0.0.0"
        assert plan.get_prefix_len("spine1", "Eth0") == 31
        assert plan.get_ip("host1", "eth1") == "32.0.1.1"

    def test_fabric_ip_set_for_switch(self):
        from fabricgym._infrastructure.fabric.addressing import address_plan_from_bound

        plan = address_plan_from_bound(self._bound_with_l3())
        # Switch fabric_ip = first interface IP (matches AddressAllocator final pass)
        assert plan.fabric_ip("spine1") == "10.0.0.0"

    def test_address_plan_from_bound_seeds_host_fabric_ip(self):
        from fabricgym._infrastructure.fabric.addressing import address_plan_from_bound

        bound = self._bound_with_l3()
        plan = address_plan_from_bound(bound)
        assert plan.fabric_ip("host1") == "32.0.1.1"

        # A host with no addressed interface has no fabric_ip.
        bare = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(
                        update={
                            "interfaces": [
                                i.model_copy(update={"ip": None, "prefix_len": None})
                                for i in n.interfaces
                            ]
                        }
                    )
                    if n.name == "host1"
                    else n
                    for n in bound.nodes
                ]
            }
        )
        assert address_plan_from_bound(bare).fabric_ip("host1") is None
