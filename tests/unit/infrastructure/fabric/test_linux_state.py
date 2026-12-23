import json
from typing import Any

import pytest

from fabricgym._domain.fabric.desired import (
    DesiredInterface,
    DesiredSvi,
    DesiredVlanMember,
    MergeOp,
    NodeDesiredState,
    StateDiff,
)
from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter

pytestmark = pytest.mark.unit

IP_LINK = [
    {"ifname": "eth1", "mtu": 9100, "operstate": "UP", "flags": ["UP"], "master": "br-fg"},
    {"ifname": "br-fg", "mtu": 9100, "operstate": "UP", "flags": ["UP"]},
]
IP_ADDR = [
    {
        "ifname": "br-fg.3",
        "addr_info": [{"family": "inet", "local": "192.168.3.1", "prefixlen": 24}],
    },
]
BRIDGE_VLAN = [
    {"ifname": "eth1", "vlans": [{"vlan": 3, "flags": ["PVID", "Egress Untagged"]}]},
]


class FakeExecutor:
    host = "test-host"

    def execute_single(self, command: str, timeout: int = 30) -> Any:
        class R:
            stderr = ""
            returncode = 0
            stdout = "[]"

        if command.startswith("ip -j link"):
            R.stdout = json.dumps(IP_LINK)
        elif command.startswith("ip -j -4 addr"):
            R.stdout = json.dumps(IP_ADDR)
        elif command.startswith("bridge -j vlan"):
            R.stdout = json.dumps(BRIDGE_VLAN)
        return R()


def _desired() -> NodeDesiredState:
    return NodeDesiredState(
        node="host1",
        kind="linux",
        interfaces=[DesiredInterface(name="eth1", mtu=9100)],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="eth1")],
        svis=[DesiredSvi(vlan=3, ip="192.168.3.1", prefix_len=24)],
    )


def test_discover_sees_bridge_vlan_and_svi() -> None:
    live = LinuxAdapter().discover_desired_scope(FakeExecutor(), _desired())  # type: ignore[arg-type]
    assert live.interfaces["eth1"].mtu == 9100
    assert live.vlans == [3]
    assert [(m.vlan, m.port, m.tagged) for m in live.vlan_members] == [(3, "eth1", False)]
    assert [(s.vlan, s.ip) for s in live.svis] == [(3, "192.168.3.1")]


def test_plan_merge_creates_bridge_then_member_then_svi() -> None:
    diff = StateDiff(
        ops=[
            MergeOp(kind="create", table="svi", key="Vlan3", after="192.168.3.1/24"),
            MergeOp(kind="create", table="vlan", key="3", after="present"),
            MergeOp(kind="create", table="vlan_member", key="3|eth1", after="untagged"),
        ]
    )
    plan = LinuxAdapter().plan_merge_commands(diff, _desired())
    assert plan.commands == [
        "ip link add br-fg type bridge vlan_filtering 1 2>/dev/null || true",
        "ip link set br-fg up",
        "ip link set eth1 master br-fg",
        "ip link set eth1 up",
        "bridge vlan add dev eth1 vid 3 pvid untagged",
        "ip link add link br-fg name br-fg.3 type vlan id 3 2>/dev/null || true",
        "ip link set br-fg.3 up",
        "ip addr replace 192.168.3.1/24 dev br-fg.3",
    ]
    assert plan.save is False


def test_plan_merge_forced_modify_interface_ip_removes_before_first() -> None:
    diff = StateDiff(
        ops=[
            MergeOp(
                kind="modify",
                table="interface_ip",
                key="eth1",
                before="10.0.0.1/24",
                after="10.0.0.2/24",
            ),
        ]
    )
    plan = LinuxAdapter().plan_merge_commands(diff, _desired())
    assert plan.commands == [
        "ip addr del 10.0.0.1/24 dev eth1 || true",
        "ip addr replace 10.0.0.2/24 dev eth1",
    ]


def test_plan_merge_forced_modify_svi_removes_before_first() -> None:
    diff = StateDiff(
        ops=[
            MergeOp(
                kind="modify",
                table="svi",
                key="Vlan3",
                before="192.168.3.1/24",
                after="192.168.3.2/24",
            ),
        ]
    )
    plan = LinuxAdapter().plan_merge_commands(diff, _desired())
    assert plan.commands == [
        "ip link add link br-fg name br-fg.3 type vlan id 3 2>/dev/null || true",
        "ip link set br-fg.3 up",
        "ip addr del 192.168.3.1/24 dev br-fg.3 || true",
        "ip addr replace 192.168.3.2/24 dev br-fg.3",
    ]


def test_teardown_reverse_order() -> None:
    applied = [
        MergeOp(kind="create", table="vlan", key="3", after="present"),
        MergeOp(kind="create", table="vlan_member", key="3|eth1", after="untagged"),
        MergeOp(kind="create", table="svi", key="Vlan3", after="192.168.3.1/24"),
    ]
    plan = LinuxAdapter().generate_teardown_commands(applied, baseline={})
    assert plan.commands == [
        "ip link del br-fg.3 || true",
        "bridge vlan del dev eth1 vid 3 || true",
        "ip link set eth1 nomaster",
        "ip link del br-fg || true",
    ]


def test_teardown_forced_modify_interface_ip_removes_after_before_replace() -> None:
    applied = [
        MergeOp(
            kind="modify",
            table="interface_ip",
            key="eth1",
            before="10.0.0.1/24",
            after="10.0.0.2/24",
        ),
    ]
    plan = LinuxAdapter().generate_teardown_commands(applied, baseline={})
    assert plan.commands == [
        "ip addr del 10.0.0.2/24 dev eth1 || true",
        "ip addr replace 10.0.0.1/24 dev eth1",
    ]


def test_counters_always_present_and_qos_rejected() -> None:
    adapter = LinuxAdapter()
    assert adapter.counters_present(FakeExecutor(), ["eth1"]) is True  # type: ignore[arg-type]
    diff = StateDiff(ops=[MergeOp(kind="create", table="qos", key="X|y", after="{}")])
    with pytest.raises(ValueError, match="qos"):
        adapter.plan_merge_commands(diff, _desired())
