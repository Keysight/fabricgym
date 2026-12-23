import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.bound_validation import (
    BoundL3Incomplete,
    BundleUnsupported,
    validate_bound_l3,
    validate_bundles,
)


def _bound(*, switch_ip="10.0.0.0", switch_asn=65001, has_bgp_profile=True):
    iface = BoundInterface(
        name="Eth0",
        port_index=1,
        peer="leaf1",
        peer_port="Eth0",
        ip=switch_ip,
        prefix_len=31 if switch_ip else None,
    )
    node = BoundNode(
        name="spine1",
        role=NodeRole.SPINE,
        tier=1,
        profile="sonic-spine-frr",
        kind="sonic",
        nos_version="202012",
        interfaces=[iface],
        bgp_asn=switch_asn,
        router_id=("10.0.0.1" if switch_asn else None),
        routing=["bgp"] if has_bgp_profile else None,
    )
    return BoundTopology(
        name="t", template="clos", params={}, platform="physical", nodes=[node], links=[]
    )


class TestValidateBoundL3:
    def test_complete_bound_passes(self):
        validate_bound_l3(_bound())  # no raise

    def test_missing_switch_ip_raises(self):
        with pytest.raises(BoundL3Incomplete, match="spine1.*Eth0"):
            validate_bound_l3(_bound(switch_ip=None))

    def test_allocate_bound_remedy_is_fabric_build(self):
        with pytest.raises(BoundL3Incomplete) as exc:
            validate_bound_l3(_bound(switch_ip=None), addressing_source="allocate")
        msg = str(exc.value)
        assert "fabric build" in msg
        assert "source: allocate platform" not in msg

    def test_adopt_bound_keeps_the_adopt_or_rebuild_remedy(self):
        with pytest.raises(BoundL3Incomplete, match="source: allocate. platform"):
            validate_bound_l3(_bound(switch_ip=None), addressing_source="adopt")

    def test_missing_bgp_on_frr_node_raises(self):
        with pytest.raises(BoundL3Incomplete, match="spine1.*BGP"):
            validate_bound_l3(_bound(switch_asn=None, has_bgp_profile=True))

    def test_missing_bgp_on_non_frr_node_passes(self):
        validate_bound_l3(_bound(switch_asn=None, has_bgp_profile=False))


def test_incomplete_l3_is_a_pre_write_deploy_halt():
    """Deploy runs this gate before writing anything, so its refusal is a
    DeployValidationHalt: the CLI prints it cleanly and claims no partial writes."""
    from fabricgym._infrastructure.fabric.deploy_halts import DeployValidationHalt

    with pytest.raises(DeployValidationHalt):
        validate_bound_l3(_bound(switch_ip=None))


def _bundle_bound(*, kind="sonic", spine_links="all", mtu=9100):
    from fabricgym._domain.fabric.spec import L2Config

    def node(name, role, tier, peer, ports, member_links):
        return BoundNode(
            name=name,
            role=role,
            tier=tier,
            profile="p",
            kind=kind,
            nos_version="1",
            interfaces=[
                BoundInterface(name=m, port_index=i, peer=peer, peer_port=pp)
                for i, (m, pp) in enumerate(ports)
            ],
            l2=L2Config(vlan=3, member_links=member_links),
            defaults={} if mtu is None else {"mtu": mtu},
        )

    leaf = node(
        "leaf1",
        NodeRole.LEAF,
        0,
        "spine1",
        [("Ethernet0", "Ethernet4"), ("Ethernet8", "Ethernet12")],
        "all",
    )
    spine = node(
        "spine1",
        NodeRole.SPINE,
        1,
        "leaf1",
        [("Ethernet4", "Ethernet0"), ("Ethernet12", "Ethernet8")],
        spine_links,
    )
    return BoundTopology(
        name="t", template="t", params={}, platform="physical", nodes=[leaf, spine], links=[]
    )


def test_parallel_vlan_links_on_linux_node_refused():
    with pytest.raises(BundleUnsupported) as exc:
        validate_bundles(_bundle_bound(kind="linux"), deployer="physical")
    msg = str(exc.value)
    assert "leaf1" in msg and "Ethernet0" in msg and "Ethernet8" in msg


def test_parallel_vlan_links_on_containerlab_refused():
    with pytest.raises(BundleUnsupported, match="containerlab"):
        validate_bundles(_bundle_bound(), deployer="containerlab")


def test_one_sided_bundle_refused():
    with pytest.raises(BundleUnsupported, match="one-sided") as exc:
        validate_bundles(_bundle_bound(spine_links="host"), deployer="physical")
    msg = str(exc.value)
    assert "leaf1" in msg and "spine1" in msg and "Ethernet0" in msg


def test_sonic_physical_bundle_accepted():
    validate_bundles(_bundle_bound(), deployer="physical")


def test_bundle_without_mtu_refused():
    """A new bundle starts at SONiC's 9100 and a port joins only when its
    PORT mtu matches, so a bundle with no spec MTU cannot be made safely."""
    with pytest.raises(BundleUnsupported, match="mtu") as exc:
        validate_bundles(_bundle_bound(mtu=None), deployer="physical")
    msg = str(exc.value)
    assert "leaf1" in msg and "Ethernet0" in msg and "Ethernet8" in msg


class TestValidateCounterPoll:
    @staticmethod
    def _poll_bound(kind: str, **fields):
        from fabricgym._domain.fabric.spec import CounterPollConfig

        bound = _bound()
        node = bound.nodes[0].model_copy(
            update={"kind": kind, "counter_poll": CounterPollConfig(**fields)}
        )
        return bound.model_copy(update={"nodes": [node]})

    def test_no_counter_poll_passes(self):
        from fabricgym._infrastructure.fabric.bound_validation import validate_counter_poll

        validate_counter_poll(_bound())

    def test_unsupported_kind_refused(self, acme_registry):
        from fabricgym._infrastructure.fabric.bound_validation import (
            CounterPollUnsupported,
            validate_counter_poll,
        )

        with pytest.raises(CounterPollUnsupported) as exc:
            validate_counter_poll(self._poll_bound("acme", port_ms=100))
        assert "node 'spine1': kind 'acme' cannot set counter polling" in str(exc.value)

    def test_out_of_range_refused(self, monkeypatch):
        from fabricgym._infrastructure.fabric import nos_registry
        from fabricgym._infrastructure.fabric.bound_validation import (
            CounterPollUnsupported,
            validate_counter_poll,
        )
        from fabricgym._infrastructure.fabric.nos_registry import DriverCapabilities

        caps = DriverCapabilities(counter_poll_ranges_ms={"port_ms": (100, 30000)})
        monkeypatch.setattr(nos_registry, "capabilities_for_kind", lambda kind: caps)
        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.bound_validation.capabilities_for_kind",
            lambda kind: caps,
        )
        with pytest.raises(CounterPollUnsupported) as exc:
            validate_counter_poll(self._poll_bound("sonic", port_ms=50))
        msg = str(exc.value)
        assert "spine1" in msg and "port_ms" in msg and "50" in msg and "100" in msg
        assert "30000" in msg
        validate_counter_poll(self._poll_bound("sonic", port_ms=100))
        validate_counter_poll(self._poll_bound("sonic", port_ms=30000))

    def test_group_without_a_range_is_refused(self, monkeypatch):
        from fabricgym._infrastructure.fabric.bound_validation import (
            CounterPollUnsupported,
            validate_counter_poll,
        )
        from fabricgym._infrastructure.fabric.nos_registry import DriverCapabilities

        caps = DriverCapabilities(counter_poll_ranges_ms={"port_ms": (100, 30000)})
        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.bound_validation.capabilities_for_kind",
            lambda kind: caps,
        )
        with pytest.raises(CounterPollUnsupported, match="queue_watermark_ms"):
            validate_counter_poll(self._poll_bound("sonic", queue_watermark_ms=200))
