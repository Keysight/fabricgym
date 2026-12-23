from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.adopt import (
    AdoptDiff,
    BgpChange,
    IfaceL3Change,
    allocate_conflicts,
    compute_adopt_diff,
)


def _bound_with(*, ip=None, prefix=None, asn=None, rid=None):
    iface = BoundInterface(
        name="Eth0", port_index=1, peer="leaf1", peer_port="Eth0", ip=ip, prefix_len=prefix
    )
    node = BoundNode(
        name="spine1",
        role=NodeRole.SPINE,
        tier=1,
        profile="p",
        kind="sonic",
        nos_version="202012",
        interfaces=[iface],
        bgp_asn=asn,
        router_id=rid,
    )
    return BoundTopology(
        name="t", template="clos", params={}, platform="physical", nodes=[node], links=[]
    )


class TestComputeAdoptDiff:
    def test_no_change(self):
        a = _bound_with(ip="10.0.0.0", prefix=31, asn=65001, rid="10.0.0.1")
        diff = compute_adopt_diff(existing=a, discovered=a)
        assert diff.is_empty()

    def test_l3_changed(self):
        a = _bound_with(ip="10.0.0.0", prefix=31)
        b = _bound_with(ip="32.0.0.0", prefix=24)
        diff = compute_adopt_diff(existing=a, discovered=b)
        assert not diff.is_empty()
        assert ("spine1", "Eth0") in diff.iface_changes
        change = diff.iface_changes[("spine1", "Eth0")]
        assert change.before == ("10.0.0.0", 31)
        assert change.after == ("32.0.0.0", 24)

    def test_l3_newly_set(self):
        a = _bound_with()  # nulls
        b = _bound_with(ip="10.0.0.0", prefix=31)
        diff = compute_adopt_diff(existing=a, discovered=b)
        change = diff.iface_changes[("spine1", "Eth0")]
        assert change.before is None
        assert change.after == ("10.0.0.0", 31)

    def test_bgp_changed(self):
        a = _bound_with(asn=65001, rid="10.0.0.1")
        b = _bound_with(asn=65002, rid="10.0.0.2")
        diff = compute_adopt_diff(existing=a, discovered=b)
        change = diff.bgp_changes["spine1"]
        assert change.before == (65001, "10.0.0.1")
        assert change.after == (65002, "10.0.0.2")


class TestAllocateConflicts:
    def test_allocate_conflicts_ignores_unset_live(self):
        diff = AdoptDiff(
            iface_changes={
                ("leaf1", "eth1"): IfaceL3Change(before=("192.0.2.1", 31), after=None),
            },
            bgp_changes={"spine1": BgpChange(before=(65001, "192.0.2.0"), after=None)},
        )
        assert allocate_conflicts(diff).is_empty()

    def test_allocate_conflicts_keeps_differing_live(self):
        differing = IfaceL3Change(before=("192.0.2.1", 31), after=("10.9.9.1", 31))
        differing_bgp = BgpChange(before=(65001, "192.0.2.0"), after=(65099, "10.9.9.0"))
        diff = AdoptDiff(
            iface_changes={
                ("leaf1", "eth1"): differing,
                ("leaf1", "eth2"): IfaceL3Change(before=("192.0.2.3", 31), after=None),
            },
            bgp_changes={
                "spine1": differing_bgp,
                "spine2": BgpChange(before=(65002, "192.0.2.4"), after=None),
            },
        )
        kept = allocate_conflicts(diff)
        assert kept.iface_changes == {("leaf1", "eth1"): differing}
        assert kept.bgp_changes == {"spine1": differing_bgp}
