from typing import Any

import pytest

from fabricgym._domain.fabric.desired import (
    DesiredBundle,
    DesiredInterface,
    DesiredQos,
    DesiredSvi,
    DesiredVlanMember,
    NodeDesiredState,
)
from fabricgym.sonic.driver import SONiCDriver

pytestmark = pytest.mark.unit

BASELINE: dict[str, Any] = {
    "DEVICE_METADATA": {"localhost": {"hostname": "sw1", "hwsku": "SKU"}},
    "MGMT_INTERFACE": {"eth0|10.0.0.5/24": {}},
    "FEATURE": {"telemetry": {"state": "enabled"}},
    "PORT": {
        "Ethernet0": {"lanes": "1,2", "mtu": "1500", "admin_status": "down", "speed": "100000"},
        "Ethernet8": {"lanes": "5,6", "mtu": "1500", "admin_status": "up", "speed": "100000"},
    },
    "VLAN": {"Vlan99": {"vlanid": "99"}},
    "VLAN_MEMBER": {"Vlan99|Ethernet8": {"tagging_mode": "untagged"}},
    "INTERFACE": {"Ethernet8": {}, "Ethernet8|10.1.1.1/31": {}},
    "BUFFER_QUEUE": {"Ethernet0|0-9": {"profile": "egress_lossy_profile"}},
}


def _desired() -> NodeDesiredState:
    return NodeDesiredState(
        node="sw1",
        kind="sonic",
        interfaces=[DesiredInterface(name="Ethernet0", mtu=9100, ip="10.0.0.1", prefix_len=31)],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0")],
        svis=[DesiredSvi(vlan=3, ip="192.168.3.1", prefix_len=24)],
        qos=DesiredQos(profile="roce-lossless", ports=["Ethernet0"], speed_mbps=100000),
    )


def test_system_tables_preserved_verbatim() -> None:
    out = SONiCDriver().render_replace_config(BASELINE, _desired())
    assert out["DEVICE_METADATA"] == BASELINE["DEVICE_METADATA"]
    assert out["MGMT_INTERFACE"] == BASELINE["MGMT_INTERFACE"]
    assert out["FEATURE"] == BASELINE["FEATURE"]


def test_dataplane_tables_rebuilt_from_desired() -> None:
    out = SONiCDriver().render_replace_config(BASELINE, _desired())
    assert out["VLAN"] == {"Vlan3": {"vlanid": "3"}}  # Vlan99 gone (replace owns the box)
    assert out["VLAN_MEMBER"] == {"Vlan3|Ethernet0": {"tagging_mode": "untagged"}}
    assert out["VLAN_INTERFACE"] == {"Vlan3": {}, "Vlan3|192.168.3.1/24": {}}
    assert out["INTERFACE"] == {"Ethernet0": {}, "Ethernet0|10.0.0.1/31": {}}
    # QoS overlay merged in
    assert "PORT_QOS_MAP" in out and "Ethernet0" in out["PORT_QOS_MAP"]
    assert "BUFFER_QUEUE" in out and "Ethernet0|3-4" in out["BUFFER_QUEUE"]
    assert "Ethernet0|0-9" not in out["BUFFER_QUEUE"]  # replaced, not merged


def test_port_attrs_patched_only_for_desired_ports() -> None:
    out = SONiCDriver().render_replace_config(BASELINE, _desired())
    assert out["PORT"]["Ethernet0"]["mtu"] == "9100"
    assert out["PORT"]["Ethernet0"]["admin_status"] == "up"
    assert out["PORT"]["Ethernet0"]["lanes"] == "1,2"  # lane map untouched
    assert out["PORT"]["Ethernet8"] == BASELINE["PORT"]["Ethernet8"]  # not ours -> verbatim


def test_baseline_not_mutated() -> None:
    import copy

    frozen = copy.deepcopy(BASELINE)
    SONiCDriver().render_replace_config(BASELINE, _desired())
    assert BASELINE == frozen


_BUNDLE_BASELINE: dict[str, Any] = {
    "PORT": {
        "Ethernet40": {"lanes": "1", "mtu": "9100", "admin_status": "up"},
        "Ethernet44": {"lanes": "2", "mtu": "9100", "admin_status": "up"},
        "Ethernet200": {"lanes": "3", "mtu": "9100", "admin_status": "up"},
    },
    "PORTCHANNEL": {
        "PortChannel5": {"min_links": "2", "mtu": "1500", "admin_status": "up"},
        "PortChannel80": {"min_links": "9", "mtu": "9100", "admin_status": "up"},
    },
    "PORTCHANNEL_MEMBER": {
        "PortChannel5|Ethernet40": {},
        "PortChannel5|Ethernet99": {},
        "PortChannel80|Ethernet200": {},
    },
    "PORTCHANNEL_INTERFACE": {
        "PortChannel5": {},
        "PortChannel5|10.1.1.1/31": {},
        "PortChannel80": {},
        "PortChannel80|10.2.2.1/31": {},
    },
    "VLAN_MEMBER": {"Vlan7|Ethernet44": {"tagging_mode": "untagged"}},
    "INTERFACE": {"Ethernet44": {}, "Ethernet44|10.9.9.1/31": {}},
}


def _bundle_desired(name: str) -> NodeDesiredState:
    return NodeDesiredState(
        node="sw1",
        kind="sonic",
        interfaces=[
            DesiredInterface(name="Ethernet40", mtu=9100),
            DesiredInterface(name="Ethernet44", mtu=9100),
        ],
        vlans=[3],
        bundles=[DesiredBundle(name=name, members=["Ethernet40", "Ethernet44"], mtu=9100)],
        vlan_members=[DesiredVlanMember(vlan=3, port=name)],
    )


def test_strict_render_patches_bundle_fields() -> None:
    out = SONiCDriver().render_replace_config(_BUNDLE_BASELINE, _bundle_desired("PortChannel5"))
    assert out["PORTCHANNEL"]["PortChannel5"] == {
        "min_links": "2",
        "mtu": "9100",
        "admin_status": "up",
    }
    assert out["PORTCHANNEL"]["PortChannel80"] == _BUNDLE_BASELINE["PORTCHANNEL"]["PortChannel80"]
    members = out["PORTCHANNEL_MEMBER"]
    assert set(members) == {
        "PortChannel5|Ethernet40",
        "PortChannel5|Ethernet44",
        "PortChannel80|Ethernet200",
    }
    # the reused bundle's IPs go; the unrelated bundle's stay
    assert set(out["PORTCHANNEL_INTERFACE"]) == {"PortChannel80", "PortChannel80|10.2.2.1/31"}
    # member ports lose their VLAN membership and router interface; the
    # bundle carries the VLAN
    assert out["VLAN_MEMBER"] == {"Vlan3|PortChannel5": {"tagging_mode": "untagged"}}
    assert "INTERFACE" not in out


def test_strict_render_creates_new_bundle_like_portchannel_add() -> None:
    out = SONiCDriver().render_replace_config(_BUNDLE_BASELINE, _bundle_desired("PortChannel40"))
    assert out["PORTCHANNEL"]["PortChannel40"] == {
        "admin_status": "up",
        "mtu": "9100",
        "lacp_key": "auto",
        "fast_rate": "false",
        "min_links": "1",
    }
    assert "PortChannel40|Ethernet40" in out["PORTCHANNEL_MEMBER"]
    assert "PortChannel40|Ethernet44" in out["PORTCHANNEL_MEMBER"]
    # our members leave the bundle that held them
    assert "PortChannel5|Ethernet40" not in out["PORTCHANNEL_MEMBER"]
    assert "PortChannel80|Ethernet200" in out["PORTCHANNEL_MEMBER"]
    assert "PortChannel5" in out["PORTCHANNEL"]  # untouched, not ours


def test_strict_render_bundle_leaves_baseline_unmutated() -> None:
    import copy

    before = copy.deepcopy(_BUNDLE_BASELINE)
    SONiCDriver().render_replace_config(_BUNDLE_BASELINE, _bundle_desired("PortChannel5"))
    assert _BUNDLE_BASELINE == before


def test_strict_render_member_mtu_follows_join_state() -> None:
    """A port already in its bundle keeps its PORT mtu (the bundle's MTU
    governs and SONiC never rewrites the row); a port about to join gets the
    bundle MTU, exactly as the merge plan sets it before joining."""
    desired = _bundle_desired("PortChannel5").model_copy(
        update={
            "interfaces": [
                DesiredInterface(name="Ethernet40", mtu=9000),
                DesiredInterface(name="Ethernet44", mtu=9000),
            ],
            "bundles": [
                DesiredBundle(name="PortChannel5", members=["Ethernet40", "Ethernet44"], mtu=9000)
            ],
        }
    )
    out = SONiCDriver().render_replace_config(_BUNDLE_BASELINE, desired)
    assert out["PORT"]["Ethernet40"]["mtu"] == "9100"  # already in PortChannel5
    assert out["PORT"]["Ethernet44"]["mtu"] == "9000"  # joins now
    assert out["PORTCHANNEL"]["PortChannel5"]["mtu"] == "9000"
