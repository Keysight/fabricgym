import json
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
from fabricgym.sonic import state as sonic_state
from fabricgym.sonic.driver import SONiCDriver

pytestmark = pytest.mark.unit

CONFIG_DB = {
    "PORT": {
        "Ethernet0": {"mtu": "9100", "admin_status": "up", "speed": "100000"},
        "Ethernet4": {"mtu": "1500", "admin_status": "down", "speed": "100000"},
        "Ethernet8": {"mtu": "9100", "admin_status": "up"},  # NOT in desired scope
    },
    "INTERFACE": {"Ethernet0": {}, "Ethernet0|10.0.0.1/31": {}},
    "VLAN": {"Vlan3": {"vlanid": "3"}, "Vlan99": {"vlanid": "99"}},  # 99 not ours
    "VLAN_MEMBER": {
        "Vlan3|Ethernet0": {"tagging_mode": "untagged"},
        "Vlan99|Ethernet8": {"tagging_mode": "untagged"},
    },
    "VLAN_INTERFACE": {"Vlan3": {}, "Vlan3|192.168.3.1/24": {}},
    "PORT_QOS_MAP": {"Ethernet0": {"pfc_enable": "3,4"}},
}


class FakeExecutor:
    host = "test-node"

    def execute_single(self, command: str, timeout: int = 30) -> Any:
        class R:
            stdout = json.dumps(CONFIG_DB)
            stderr = ""
            returncode = 0

        if "COUNTERS_PORT_NAME_MAP" in command:
            R.stdout = json.dumps({"Ethernet0": "oid:0x1", "Ethernet4": "oid:0x2"})
        return R()

    def execute_batch(self, commands: list[str], timeout: int = 60) -> bool:
        return True


def _desired() -> NodeDesiredState:
    return NodeDesiredState(
        node="leaf1",
        kind="sonic",
        interfaces=[
            DesiredInterface(name="Ethernet0", mtu=9100, ip="10.0.0.1", prefix_len=31),
            DesiredInterface(name="Ethernet4", mtu=9100),
        ],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0")],
        svis=[DesiredSvi(vlan=3, ip="192.168.3.1", prefix_len=24)],
        qos=DesiredQos(profile="roce-lossless", ports=["Ethernet0"], speed_mbps=100000),
    )


def test_discover_scoped_to_desired() -> None:
    live = SONiCDriver().discover_desired_scope(FakeExecutor(), _desired())  # type: ignore[arg-type]
    assert set(live.interfaces) == {"Ethernet0", "Ethernet4"}  # never Ethernet8
    assert live.interfaces["Ethernet0"].ip == "10.0.0.1"
    assert live.interfaces["Ethernet4"].mtu == 1500
    assert live.interfaces["Ethernet4"].admin_up is False
    assert live.vlans == [3]  # Vlan99 invisible
    assert [(m.vlan, m.port) for m in live.vlan_members] == [(3, "Ethernet0")]
    assert [(s.ip, s.prefix_len) for s in live.svis] == [("192.168.3.1", 24)]


def test_discover_qos_live_restricted_to_overlay_keys() -> None:
    live = SONiCDriver().discover_desired_scope(FakeExecutor(), _desired())  # type: ignore[arg-type]
    # PORT_QOS_MAP|Ethernet0 exists live and is an overlay key -> captured
    assert "PORT_QOS_MAP|Ethernet0" in live.qos_live
    # No BUFFER_POOL in the fake db -> absent from qos_live
    assert not any(k.startswith("BUFFER_POOL") for k in live.qos_live)


def test_fetch_config_snapshot_returns_full_dict() -> None:
    snap = SONiCDriver().fetch_config_snapshot(FakeExecutor())  # type: ignore[arg-type]
    assert snap == CONFIG_DB


def test_counters_present() -> None:
    adapter = SONiCDriver()
    assert adapter.counters_present(FakeExecutor(), ["Ethernet0", "Ethernet4"]) is True  # type: ignore[arg-type]
    assert adapter.counters_present(FakeExecutor(), ["Ethernet0", "Ethernet64"]) is False  # type: ignore[arg-type]


def test_owned_configdb_keys_covers_ownership_set() -> None:
    owned = sonic_state.owned_configdb_keys(_desired())
    assert owned == {
        "VLAN|Vlan3",
        "VLAN_MEMBER|Vlan3|Ethernet0",
        "VLAN_INTERFACE|Vlan3",
        "VLAN_INTERFACE|Vlan3|192.168.3.1/24",
        "INTERFACE|Ethernet0",
        "INTERFACE|Ethernet0|10.0.0.1/31",
        "PORT|Ethernet0|mtu",
        "PORT|Ethernet0|admin_status",
        "PORT|Ethernet4|mtu",
        "PORT|Ethernet4|admin_status",
        "BUFFER_QUEUE|Ethernet0|0-9",
        "PORT_QOS_MAP|Ethernet0",
        "BUFFER_PG|Ethernet0|3-4",
        "BUFFER_QUEUE|Ethernet0|0-2",
        "BUFFER_QUEUE|Ethernet0|3-4",
        "BUFFER_QUEUE|Ethernet0|5-9",
        "QUEUE|Ethernet0|0",
        "QUEUE|Ethernet0|1",
        "QUEUE|Ethernet0|2",
        "QUEUE|Ethernet0|3",
        "QUEUE|Ethernet0|4",
        "QUEUE|Ethernet0|5",
        "QUEUE|Ethernet0|6",
        "QUEUE|Ethernet0|7",
        "QUEUE|Ethernet0|8",
        "QUEUE|Ethernet0|9",
        "BUFFER_POOL|ingress_lossy_pool",
        "BUFFER_PROFILE|pg_lossless_100000_profile",
        "BUFFER_PROFILE|egress_lossless_profile",
        "WRED_PROFILE|WRED_LOSSLESS_Q3",
        "WRED_PROFILE|WRED_LOSSLESS_Q4",
        "SCHEDULER|SCHEDULER_DEFAULT",
        "SCHEDULER|SCHEDULER_Q1",
        "SCHEDULER|SCHEDULER_Q3",
        "SCHEDULER|SCHEDULER_Q4",
        "SCHEDULER|SCHEDULER_Q6",
    }


def _members_desired(*ports: str) -> NodeDesiredState:
    return NodeDesiredState(
        node="spine1",
        kind="sonic",
        interfaces=[DesiredInterface(name=p) for p in ports],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port=p) for p in ports],
    )


def test_discover_router_interfaces_for_member_ports_only() -> None:
    data = {
        "PORT": {p: {"mtu": "9100"} for p in ("Ethernet0", "Ethernet4", "Ethernet8")},
        "INTERFACE": {
            "Ethernet0": {},
            "Ethernet4": {"vrf_name": "Vrf1"},
            "Ethernet4|10.0.0.1/31": {},
            "Ethernet8": {},  # another user's routed port: never read
            "Ethernet12|10.0.0.3/31": {},  # CIDR key with no bare key
        },
    }
    desired = _members_desired("Ethernet0", "Ethernet4", "Ethernet12")
    live = sonic_state.discover_desired_scope(data, desired)
    assert {p: r.model_dump() for p, r in live.router_interfaces.items()} == {
        "Ethernet0": {"fields": {}, "cidrs": []},
        "Ethernet4": {"fields": {"vrf_name": "Vrf1"}, "cidrs": ["10.0.0.1/31"]},
        "Ethernet12": {"fields": {}, "cidrs": ["10.0.0.3/31"]},
    }


def test_owned_keys_include_member_port_router_interface() -> None:
    owned = sonic_state.owned_configdb_keys(_members_desired("Ethernet0"))
    assert "INTERFACE|Ethernet0" in owned


def _bundle_desired(*members: str) -> NodeDesiredState:
    return NodeDesiredState(
        node="leaf1",
        kind="sonic",
        interfaces=[DesiredInterface(name=p) for p in members],
        vlans=[3],
        bundles=[
            DesiredBundle(
                name=f"PortChannel{members[0].removeprefix('Ethernet')}", members=list(members)
            )
        ],
        vlan_members=[
            DesiredVlanMember(vlan=3, port=f"PortChannel{members[0].removeprefix('Ethernet')}")
        ],
    )


def test_discover_bundles_holding_our_ports_only() -> None:
    data = {
        "PORT": {p: {"mtu": "9100"} for p in ("Ethernet40", "Ethernet44", "Ethernet99")},
        "PORTCHANNEL": {
            "PortChannel5": {"min_links": "2", "mtu": "9100"},
            "PortChannel80": {"min_links": "9"},
        },
        "PORTCHANNEL_MEMBER": {
            "PortChannel5|Ethernet40": {},
            "PortChannel5|Ethernet99": {},
            "PortChannel80|Ethernet200": {},
        },
        "PORTCHANNEL_INTERFACE": {
            "PortChannel5|10.1.1.1/31": {},
            "PortChannel80": {"vrf_name": "Vrf9"},
        },
    }
    live = sonic_state.discover_desired_scope(data, _bundle_desired("Ethernet40", "Ethernet44"))
    assert live.port_bundles == {"Ethernet40": "PortChannel5"}
    assert set(live.bundles) == {"PortChannel5"}
    bundle = live.bundles["PortChannel5"]
    assert bundle.members == ["Ethernet40", "Ethernet99"]
    assert bundle.fields["min_links"] == "2"
    assert bundle.interface is not None and bundle.interface.cidrs == ["10.1.1.1/31"]
    assert live.bundle_names == ["PortChannel5", "PortChannel80"]
    # the unrelated bundle's interface is never read
    assert "PortChannel80" not in live.router_interfaces


def test_discover_member_port_vlan_memberships_any_vlan() -> None:
    data = {
        "PORT": {"Ethernet40": {}, "Ethernet44": {}},
        "VLAN_MEMBER": {
            "Vlan3|Ethernet40": {"tagging_mode": "untagged"},
            "Vlan9|Ethernet40": {"tagging_mode": "tagged"},
            "Vlan9|Ethernet8": {"tagging_mode": "tagged"},
        },
    }
    live = sonic_state.discover_desired_scope(data, _bundle_desired("Ethernet40", "Ethernet44"))
    assert sorted((m.vlan, m.tagged) for m in live.port_vlans["Ethernet40"]) == [
        (3, False),
        (9, True),
    ]
    assert "Ethernet8" not in live.port_vlans


def test_discover_router_interfaces_for_bundle_member_ports() -> None:
    data = {
        "PORT": {p: {"mtu": "9100"} for p in ("Ethernet40", "Ethernet44", "Ethernet8")},
        "INTERFACE": {
            "Ethernet40": {"vrf_name": "Vrf1"},
            "Ethernet40|10.0.0.1/31": {},
            "Ethernet8": {},  # not one of our ports: never read
            "Ethernet8|10.0.0.9/31": {},
        },
    }
    live = sonic_state.discover_desired_scope(data, _bundle_desired("Ethernet40", "Ethernet44"))
    assert {p: r.model_dump() for p, r in live.router_interfaces.items()} == {
        "Ethernet40": {"fields": {"vrf_name": "Vrf1"}, "cidrs": ["10.0.0.1/31"]},
    }


def test_owned_keys_cover_bundle() -> None:
    desired = _bundle_desired("Ethernet40", "Ethernet44")
    desired = desired.model_copy(
        update={
            "bundles": [
                desired.bundles[0].model_copy(update={"name": "PortChannel5", "mtu": 9100})
            ],
            "vlan_members": [DesiredVlanMember(vlan=3, port="PortChannel5")],
        }
    )
    owned = sonic_state.owned_configdb_keys(desired)
    assert {
        "PORTCHANNEL|PortChannel5|mtu",
        "PORTCHANNEL|PortChannel5|admin_status",
        "PORTCHANNEL_MEMBER|PortChannel5|Ethernet40",
        "PORTCHANNEL_MEMBER|PortChannel5|Ethernet44",
        "VLAN_MEMBER|Vlan3|PortChannel5",
        "PORTCHANNEL_INTERFACE|PortChannel5",
        "INTERFACE|Ethernet40",
        "INTERFACE|Ethernet44",
    } <= owned
    # a member port's other VLAN memberships are not derivable from the spec
    assert "VLAN_MEMBER|Vlan3|Ethernet40" not in owned


class AppDbExecutor:
    """Answers one batched read: each `HGET '<key>' <field>` in the command,
    in order, prints one line (empty when the key or field is absent)."""

    def __init__(self, appl_db: dict[str, dict[str, str]]) -> None:
        self.appl_db = appl_db
        self.commands: list[str] = []

    def execute_single(self, command: str, timeout: int = 30) -> Any:
        import re

        self.commands.append(command)
        lines = [
            self.appl_db.get(key, {}).get(field, "")
            for key, field in re.findall(r"APPL_DB HGET '([^']+)' (\w+)", command)
        ]

        class R:
            stdout = "\n".join(lines) + "\n"
            stderr = ""
            returncode = 0

        return R()


def test_bundle_problems_reads_appl_db() -> None:
    executor = AppDbExecutor(
        {
            "LAG_TABLE:PortChannel5": {"oper_status": "up"},
            "LAG_MEMBER_TABLE:PortChannel5:Ethernet0": {"status": "enabled"},
            "LAG_MEMBER_TABLE:PortChannel5:Ethernet4": {"status": "disabled"},
            "LAG_TABLE:PortChannel40": {"oper_status": "up"},
            "LAG_MEMBER_TABLE:PortChannel40:Ethernet40": {"status": "enabled"},
        }
    )
    problems = SONiCDriver().bundle_problems(
        executor,  # type: ignore[arg-type]
        {"PortChannel5": ["Ethernet0", "Ethernet4"], "PortChannel40": ["Ethernet40"]},
    )
    assert len(problems) == 1
    assert "PortChannel5" in problems[0] and "Ethernet4" in problems[0]
    assert "Ethernet0" not in problems[0]
    # One SSH round trip per poll, whatever the number of bundles.
    assert len(executor.commands) == 1


def test_bundle_problems_names_a_down_bundle_and_missing_members() -> None:
    executor = AppDbExecutor({"LAG_TABLE:PortChannel5": {"oper_status": "down"}})
    problems = SONiCDriver().bundle_problems(
        executor,  # type: ignore[arg-type]
        {"PortChannel5": ["Ethernet0", "Ethernet4"]},
    )
    assert len(problems) == 1
    assert "PortChannel5" in problems[0] and "down" in problems[0]
    assert "Ethernet0" in problems[0] and "Ethernet4" in problems[0]


def test_bundle_problems_none_when_every_member_enabled() -> None:
    executor = AppDbExecutor(
        {
            "LAG_TABLE:PortChannel5": {"oper_status": "up"},
            "LAG_MEMBER_TABLE:PortChannel5:Ethernet0": {"status": "enabled"},
        }
    )
    assert (
        SONiCDriver().bundle_problems(executor, {"PortChannel5": ["Ethernet0"]})  # type: ignore[arg-type]
        == []
    )


def test_owned_keys_leave_bundle_member_port_mtu_to_the_bundle() -> None:
    desired = _bundle_desired("Ethernet40", "Ethernet44")
    desired = desired.model_copy(
        update={
            "interfaces": [
                DesiredInterface(name="Ethernet40", mtu=9000),
                DesiredInterface(name="Ethernet44", mtu=9000),
                DesiredInterface(name="Ethernet0", mtu=9000),
            ],
            "bundles": [desired.bundles[0].model_copy(update={"mtu": 9000})],
        }
    )
    owned = sonic_state.owned_configdb_keys(desired)
    assert "PORTCHANNEL|PortChannel40|mtu" in owned
    assert "PORT|Ethernet40|mtu" not in owned
    assert "PORT|Ethernet44|mtu" not in owned
    assert "PORT|Ethernet0|mtu" in owned  # not a bundle member
    assert "PORT|Ethernet40|admin_status" in owned
