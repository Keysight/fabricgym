import pytest
from pydantic import ValidationError

from fabricgym._domain.fabric.desired import (
    DesiredInterface,
    DesiredQos,
    DesiredSvi,
    DesiredVlanMember,
    LiveNodeState,
    MergeOp,
    NodeDesiredState,
    StateConflict,
    StateDiff,
)

pytestmark = pytest.mark.unit


def test_node_desired_state_roundtrips_json() -> None:
    state = NodeDesiredState(
        node="leaf1",
        kind="sonic",
        interfaces=[DesiredInterface(name="Ethernet0", mtu=9100, ip="10.0.0.1", prefix_len=31)],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0", tagged=False)],
        svis=[DesiredSvi(vlan=3, ip="192.168.3.1", prefix_len=24)],
        qos=DesiredQos(profile="roce-lossless", ports=["Ethernet0"], speed_mbps=100000),
    )
    again = NodeDesiredState.model_validate_json(state.model_dump_json())
    assert again == state


def test_desired_interface_defaults() -> None:
    iface = DesiredInterface(name="Ethernet0")
    assert iface.admin_up is True
    assert iface.ip is None and iface.mtu is None


def test_state_diff_is_empty() -> None:
    assert StateDiff().is_empty()
    assert not StateDiff(
        ops=[MergeOp(kind="create", table="vlan", key="3", after="present")]
    ).is_empty()
    assert not StateDiff(
        conflicts=[StateConflict(node="leaf1", object="vlan 3", live="absent", desired="present")]
    ).is_empty()


def test_merge_op_rejects_unknown_table() -> None:
    with pytest.raises(ValidationError):
        MergeOp(kind="create", table="nonsense", key="x", after="y")  # type: ignore[arg-type]  # intentionally invalid literal to exercise ValidationError


def test_live_node_state_defaults_empty() -> None:
    live = LiveNodeState()
    assert live.interfaces == {} and live.vlans == [] and live.qos_live == {}
