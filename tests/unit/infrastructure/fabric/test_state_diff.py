import json

import pytest

from fabricgym._domain.fabric.desired import (
    DesiredBundle,
    DesiredInterface,
    DesiredSvi,
    DesiredVlanMember,
    LiveBundle,
    LiveNodeState,
    LiveRouterInterface,
    NodeDesiredState,
    StateDiff,
)
from fabricgym._infrastructure.fabric.state_diff import compute_state_diff

pytestmark = pytest.mark.unit


def _desired() -> NodeDesiredState:
    return NodeDesiredState(
        node="leaf1",
        kind="sonic",
        interfaces=[DesiredInterface(name="Ethernet0", mtu=9100, ip="10.0.0.1", prefix_len=31)],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0", tagged=False)],
        svis=[DesiredSvi(vlan=3, ip="192.168.3.1", prefix_len=24)],
    )


def test_all_absent_produces_creates_no_conflicts() -> None:
    diff = compute_state_diff(_desired(), LiveNodeState())
    assert not diff.conflicts
    tables = sorted(op.table for op in diff.ops)
    assert tables == ["interface_ip", "interface_mtu", "svi", "vlan", "vlan_member"]
    assert all(op.kind == "create" for op in diff.ops)


def test_all_satisfied_is_empty() -> None:
    live = LiveNodeState(
        interfaces={
            "Ethernet0": DesiredInterface(name="Ethernet0", mtu=9100, ip="10.0.0.1", prefix_len=31)
        },
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0", tagged=False)],
        svis=[DesiredSvi(vlan=3, ip="192.168.3.1", prefix_len=24)],
    )
    assert compute_state_diff(_desired(), live).is_empty()


def test_mismatch_is_conflict_without_force() -> None:
    live = LiveNodeState(
        interfaces={
            "Ethernet0": DesiredInterface(name="Ethernet0", mtu=1500, ip="10.9.9.9", prefix_len=24)
        },
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0", tagged=True)],
        svis=[DesiredSvi(vlan=3, ip="192.168.3.1", prefix_len=24)],
    )
    diff = compute_state_diff(_desired(), live)
    objects = sorted(c.object for c in diff.conflicts)
    assert objects == [
        "interface_ip Ethernet0",
        "interface_mtu Ethernet0",
        "vlan_member 3|Ethernet0",
    ]
    assert not diff.ops


def test_force_turns_conflicts_into_modifies_with_before() -> None:
    live = LiveNodeState(
        interfaces={
            "Ethernet0": DesiredInterface(name="Ethernet0", mtu=1500, ip="10.9.9.9", prefix_len=24)
        },
    )
    diff = compute_state_diff(_desired(), live, force=True)
    assert not diff.conflicts
    ip_op = next(op for op in diff.ops if op.table == "interface_ip")
    assert ip_op.kind == "modify" and ip_op.before == "10.9.9.9/24" and ip_op.after == "10.0.0.1/31"


def test_qos_overlay_keys_diffed_individually() -> None:
    desired = _desired()
    overlay = {
        "BUFFER_POOL|ingress_lossy_pool": {"mode": "dynamic", "xoff": "29423360"},
        "PORT_QOS_MAP|Ethernet0": {"pfc_enable": "3,4"},
    }
    live = LiveNodeState(
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0", tagged=False)],
        svis=[DesiredSvi(vlan=3, ip="192.168.3.1", prefix_len=24)],
        interfaces={
            "Ethernet0": DesiredInterface(name="Ethernet0", mtu=9100, ip="10.0.0.1", prefix_len=31)
        },
        qos_live={"BUFFER_POOL|ingress_lossy_pool": {"mode": "dynamic", "xoff": "0"}},
    )
    diff = compute_state_diff(desired, live, overlays={"qos": overlay})
    # pool exists with different xoff -> conflict; PORT_QOS_MAP absent -> create
    assert [c.object for c in diff.conflicts] == ["qos BUFFER_POOL|ingress_lossy_pool"]
    qos_creates = [op for op in diff.ops if op.table == "qos"]
    assert [op.key for op in qos_creates] == ["PORT_QOS_MAP|Ethernet0"]


def _l2_member_desired() -> NodeDesiredState:
    """Ethernet0 is a pure VLAN member: no desired IP."""
    return NodeDesiredState(
        node="spine1",
        kind="sonic",
        interfaces=[DesiredInterface(name="Ethernet0", mtu=9100)],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0", tagged=False)],
    )


def test_member_port_with_bare_router_interface_is_deleted() -> None:
    diff = compute_state_diff(
        _l2_member_desired(),
        LiveNodeState(router_interfaces={"Ethernet0": LiveRouterInterface()}),
    )
    assert not diff.conflicts
    rif_ops = [op for op in diff.ops if op.table == "router_interface"]
    assert len(rif_ops) == 1
    op = rif_ops[0]
    assert (op.kind, op.key, op.after) == ("delete", "Ethernet0", "absent")
    assert json.loads(op.before or "") == {"fields": {}, "cidrs": []}
    tables = [o.table for o in diff.ops]
    assert tables.index("router_interface") < tables.index("vlan_member")


def test_member_port_router_interface_fields_and_ips_recorded_in_before() -> None:
    rif = LiveRouterInterface(fields={"vrf_name": "Vrf1"}, cidrs=["10.0.0.1/31", "fc00::1/126"])
    diff = compute_state_diff(
        _l2_member_desired(), LiveNodeState(router_interfaces={"Ethernet0": rif})
    )
    (op,) = [o for o in diff.ops if o.table == "router_interface"]
    assert json.loads(op.before or "") == {
        "fields": {"vrf_name": "Vrf1"},
        "cidrs": ["10.0.0.1/31", "fc00::1/126"],
    }


def test_desired_l3_port_router_interface_is_not_deleted() -> None:
    # _desired() gives Ethernet0 an IP: its INTERFACE entry is ours, not stale.
    live = LiveNodeState(
        router_interfaces={"Ethernet0": LiveRouterInterface(cidrs=["10.0.0.1/31"])}
    )
    diff = compute_state_diff(_desired(), live)
    assert not [o for o in diff.ops if o.table == "router_interface"]


def test_router_interface_absent_means_no_op() -> None:
    diff = compute_state_diff(_l2_member_desired(), LiveNodeState())
    assert not [o for o in diff.ops if o.table == "router_interface"]


# --- Bundles -----------------------------------------------------------------


def _bundle_desired(name: str = "PortChannel5", mtu: int | None = 9100) -> NodeDesiredState:
    """Ethernet40 and Ethernet44 bundled into `name` (already resolved), the
    bundle an untagged member of VLAN 3."""
    return NodeDesiredState(
        node="leaf1",
        kind="sonic",
        interfaces=[
            DesiredInterface(name="Ethernet40", mtu=mtu),
            DesiredInterface(name="Ethernet44", mtu=mtu),
        ],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port=name, tagged=False)],
        bundles=[DesiredBundle(name=name, members=["Ethernet40", "Ethernet44"], mtu=mtu)],
    )


def _in_bundle(name: str = "PortChannel5", **fields: str) -> LiveNodeState:
    """Both members already sit in live bundle `name`; ports at MTU 9100."""
    return LiveNodeState(
        interfaces={p: DesiredInterface(name=p, mtu=9100) for p in ("Ethernet40", "Ethernet44")},
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port=name, tagged=False)],
        port_bundles={"Ethernet40": name, "Ethernet44": name},
        bundles={
            name: LiveBundle(
                fields=fields or {"mtu": "9100", "admin_status": "up"},
                members=["Ethernet40", "Ethernet44"],
            )
        },
        bundle_names=[name],
    )


def _ops(diff: StateDiff, table: str) -> list[tuple[str, str, str | None, str]]:
    return [(o.kind, o.key, o.before, o.after) for o in diff.ops if o.table == table]


def test_new_bundle_creates_bundle_members_and_vlan_member() -> None:
    diff = compute_state_diff(_bundle_desired("PortChannel40"), LiveNodeState())
    assert not diff.conflicts
    ((kind, key, before, after),) = _ops(diff, "bundle")
    assert (kind, key, before) == ("create", "PortChannel40", None)
    assert json.loads(after) == {"mtu": "9100", "admin_status": "up"}
    assert _ops(diff, "bundle_member") == [
        ("create", "PortChannel40|Ethernet40", None, "present"),
        ("create", "PortChannel40|Ethernet44", None, "present"),
    ]
    assert _ops(diff, "vlan_member") == [("create", "3|PortChannel40", None, "untagged")]
    assert not _ops(diff, "bundle_interface")
    assert not _ops(diff, "router_interface")


def test_new_bundle_members_get_port_mtu_before_joining() -> None:
    live = LiveNodeState(
        interfaces={p: DesiredInterface(name=p, mtu=1500) for p in ("Ethernet40", "Ethernet44")}
    )
    diff = compute_state_diff(_bundle_desired("PortChannel40"), live, force=True)
    assert _ops(diff, "interface_mtu") == [
        ("modify", "Ethernet40", "1500", "9100"),
        ("modify", "Ethernet44", "1500", "9100"),
    ]


def test_joining_member_mtu_is_the_bundles_mtu() -> None:
    """SONiC adds a member only when its PORT mtu equals the bundle's, so a
    joining port takes the bundle's MTU, not its own."""
    desired = _bundle_desired("PortChannel40", mtu=9000)
    desired = desired.model_copy(
        update={
            "interfaces": [
                DesiredInterface(name="Ethernet40", mtu=9000),
                DesiredInterface(name="Ethernet44", mtu=9100),
            ]
        }
    )
    live = LiveNodeState(
        interfaces={p: DesiredInterface(name=p, mtu=1500) for p in ("Ethernet40", "Ethernet44")}
    )
    diff = compute_state_diff(desired, live, force=True)
    assert _ops(diff, "interface_mtu") == [
        ("modify", "Ethernet40", "1500", "9000"),
        ("modify", "Ethernet44", "1500", "9000"),
    ]


def test_bundle_without_mtu_creates_admin_status_only() -> None:
    diff = compute_state_diff(_bundle_desired("PortChannel40", mtu=None), LiveNodeState())
    ((_, _, _, after),) = _ops(diff, "bundle")
    assert json.loads(after) == {"admin_status": "up"}


def test_member_ports_direct_vlan_membership_deleted() -> None:
    live = LiveNodeState(
        vlans=[3],
        port_vlans={
            "Ethernet40": [DesiredVlanMember(vlan=3, port="Ethernet40", tagged=False)],
            "Ethernet44": [DesiredVlanMember(vlan=3, port="Ethernet44", tagged=False)],
        },
    )
    diff = compute_state_diff(_bundle_desired("PortChannel40"), live)
    deletes = [o for o in diff.ops if o.table == "vlan_member" and o.kind == "delete"]
    assert [(o.key, o.before, o.after) for o in deletes] == [
        ("3|Ethernet40", "untagged", "absent"),
        ("3|Ethernet44", "untagged", "absent"),
    ]
    first_join = next(
        i for i, o in enumerate(diff.ops) if o.table == "bundle_member" and o.kind == "create"
    )
    assert all(diff.ops.index(o) < first_join for o in deletes)


def test_member_port_memberships_in_any_vlan_deleted_once() -> None:
    live = LiveNodeState(
        vlans=[3],
        port_vlans={
            "Ethernet40": [
                DesiredVlanMember(vlan=3, port="Ethernet40", tagged=False),
                DesiredVlanMember(vlan=7, port="Ethernet40", tagged=True),
            ],
        },
    )
    diff = compute_state_diff(_bundle_desired("PortChannel40"), live)
    assert [o for o in _ops(diff, "vlan_member") if o[0] == "delete"] == [
        ("delete", "3|Ethernet40", "untagged", "absent"),
        ("delete", "7|Ethernet40", "tagged", "absent"),
    ]


def test_reused_bundle_keeps_untouched_fields() -> None:
    live = _in_bundle(min_links="2", mtu="9100", admin_status="up")
    diff = compute_state_diff(_bundle_desired(), live)
    assert diff.is_empty()
    assert not any("min_links" in f"{o.key}{o.before}{o.after}" for o in diff.ops)


def test_reused_bundle_field_change_journaled_without_force() -> None:
    live = _in_bundle(min_links="2", mtu="9100", admin_status="down")
    diff = compute_state_diff(_bundle_desired(), live)
    assert not diff.conflicts
    assert _ops(diff, "bundle") == [("modify", "PortChannel5|admin_status", "down", "up")]


def test_reused_bundle_absent_field_is_modified_from_absent() -> None:
    live = _in_bundle(min_links="2")
    diff = compute_state_diff(_bundle_desired(), live)
    assert _ops(diff, "bundle") == [
        ("modify", "PortChannel5|mtu", "absent", "9100"),
        ("modify", "PortChannel5|admin_status", "absent", "up"),
    ]


def test_reused_bundle_foreign_member_and_ip_removed() -> None:
    live = _in_bundle()
    live.port_bundles = {"Ethernet40": "PortChannel5", "Ethernet44": "PortChannel5"}
    live.bundles["PortChannel5"].members = ["Ethernet40", "Ethernet44", "Ethernet99"]
    live.bundles["PortChannel5"].interface = LiveRouterInterface(
        fields={"vrf_name": "Vrf1"}, cidrs=["10.1.1.1/31"]
    )
    diff = compute_state_diff(_bundle_desired(), live)
    assert _ops(diff, "bundle_member") == [
        ("delete", "PortChannel5|Ethernet99", "PortChannel5", "absent")
    ]
    ((kind, key, before, after),) = _ops(diff, "bundle_interface")
    assert (kind, key, after) == ("delete", "PortChannel5", "absent")
    assert json.loads(before or "") == {"fields": {"vrf_name": "Vrf1"}, "cidrs": ["10.1.1.1/31"]}


def test_port_in_another_bundle_moved() -> None:
    live = _in_bundle()
    live.port_bundles["Ethernet44"] = "PortChannel7"
    live.bundles["PortChannel5"].members = ["Ethernet40"]
    live.bundles["PortChannel7"] = LiveBundle(
        fields={"mtu": "9100"},
        members=["Ethernet44", "Ethernet48"],
        interface=LiveRouterInterface(cidrs=["10.2.2.2/31"]),
    )
    live.bundle_names = ["PortChannel5", "PortChannel7"]
    diff = compute_state_diff(_bundle_desired(), live)
    members = _ops(diff, "bundle_member")
    assert members == [
        ("delete", "PortChannel7|Ethernet44", "PortChannel7", "absent"),
        ("create", "PortChannel5|Ethernet44", None, "present"),
    ]
    # The other bundle loses only our port: its other members, fields and
    # IPs are not ours.
    assert not _ops(diff, "bundle_interface")
    assert not _ops(diff, "bundle")


def test_bundle_spanning_two_groups_releases_only_the_other_groups_ports() -> None:
    desired = _bundle_desired()
    desired.interfaces.append(DesiredInterface(name="Ethernet48", mtu=9100))
    desired.bundles.append(DesiredBundle(name="PortChannel48", members=["Ethernet48"], mtu=9100))
    live = _in_bundle()
    live.interfaces["Ethernet48"] = DesiredInterface(name="Ethernet48", mtu=9100)
    live.port_bundles["Ethernet48"] = "PortChannel5"
    live.bundles["PortChannel5"].members = ["Ethernet40", "Ethernet44", "Ethernet48"]
    diff = compute_state_diff(desired, live)
    assert _ops(diff, "bundle_member") == [
        ("delete", "PortChannel5|Ethernet48", "PortChannel5", "absent"),
        ("create", "PortChannel48|Ethernet48", None, "present"),
    ]


def test_mtu_change_on_bundled_port_goes_to_bundle() -> None:
    live = _in_bundle(mtu="1500", admin_status="up")
    live.interfaces = {p: DesiredInterface(name=p, mtu=1500) for p in ("Ethernet40", "Ethernet44")}
    diff = compute_state_diff(_bundle_desired(), live)
    assert not diff.conflicts
    assert _ops(diff, "bundle") == [("modify", "PortChannel5|mtu", "1500", "9100")]
    assert not _ops(diff, "interface_mtu")


def test_member_router_interface_deleted_before_join() -> None:
    live = LiveNodeState(router_interfaces={"Ethernet40": LiveRouterInterface()})
    diff = compute_state_diff(_bundle_desired("PortChannel40"), live)
    assert _ops(diff, "router_interface") == [
        ("delete", "Ethernet40", json.dumps({"cidrs": [], "fields": {}}), "absent")
    ]
    tables = [o.table for o in diff.ops]
    assert tables.index("router_interface") < tables.index("bundle_member")


def test_named_overlays_emit_per_table() -> None:
    live = LiveNodeState(overlays_live={"counter_poll": {"B|y": {"g": "1"}}})
    diff = compute_state_diff(
        _desired(),
        live,
        force=True,
        overlays={"qos": {"A|x": {"f": "1"}}, "counter_poll": {"B|y": {"g": "2"}}},
    )
    qos = [op for op in diff.ops if op.table == "qos"]
    assert [(op.kind, op.key) for op in qos] == [("create", "A|x")]
    poll = [op for op in diff.ops if op.table == "counter_poll"]
    assert [(op.kind, op.key, op.before) for op in poll] == [("modify", "B|y", '{"g": "1"}')]
