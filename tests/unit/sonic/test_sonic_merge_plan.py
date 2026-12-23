import subprocess
from pathlib import Path

import pytest

from fabricgym._domain.fabric.desired import (
    DesiredBundle,
    DesiredInterface,
    DesiredQos,
    DesiredSvi,
    DesiredVlanMember,
    LiveBundle,
    LiveNodeState,
    MergeOp,
    NodeDesiredState,
    StateDiff,
)
from fabricgym._infrastructure.fabric.state_diff import compute_state_diff
from fabricgym.sonic.driver import SONiCDriver
from fabricgym.sonic.state import (
    vlan_delete_command,
    vlan_fdb_flush_command,
)

pytestmark = pytest.mark.unit

# The guarded VLAN delete, preceded by the wait for the VLAN to drain
# (orchagent crashes when a VLAN delete arrives while it still has members
# or learned MACs).
_VLAN3_DEL = vlan_delete_command("3")
# The VLAN's MACs flushed while its ports are still members, before the
# first member leaves (stale FDB entries otherwise block the VLAN delete).
_VLAN3_FLUSH = vlan_fdb_flush_command("3")


def _desired() -> NodeDesiredState:
    return NodeDesiredState(
        node="leaf1",
        kind="sonic",
        interfaces=[DesiredInterface(name="Ethernet0", mtu=9100, ip="10.0.0.1", prefix_len=31)],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0")],
        svis=[DesiredSvi(vlan=3, ip="192.168.3.1", prefix_len=24)],
        qos=DesiredQos(profile="roce-lossless", ports=["Ethernet0"], speed_mbps=100000),
    )


def test_create_ops_render_ordered_cli() -> None:
    diff = StateDiff(
        ops=[
            MergeOp(kind="create", table="svi", key="Vlan3", after="192.168.3.1/24"),
            MergeOp(kind="create", table="vlan_member", key="3|Ethernet0", after="untagged"),
            MergeOp(kind="create", table="vlan", key="3", after="present"),
            MergeOp(kind="create", table="interface_ip", key="Ethernet0", after="10.0.0.1/31"),
            MergeOp(kind="create", table="interface_mtu", key="Ethernet0", after="9100"),
        ]
    )
    plan = SONiCDriver().plan_merge_commands(diff, _desired())
    assert plan.commands == [
        "sudo config vlan add 3",
        "sudo config vlan member add -u 3 Ethernet0",
        "sudo config interface mtu Ethernet0 9100",
        "sudo config interface ip add Ethernet0 10.0.0.1/31",
        "sudo config interface ip add Vlan3 192.168.3.1/24",
    ]
    assert plan.save is True and plan.native is None


def test_modify_ip_removes_old_first() -> None:
    diff = StateDiff(
        ops=[
            MergeOp(
                kind="modify",
                table="interface_ip",
                key="Ethernet0",
                before="10.9.9.9/24",
                after="10.0.0.1/31",
            ),
        ]
    )
    plan = SONiCDriver().plan_merge_commands(diff, _desired())
    assert plan.commands == [
        "sudo config interface ip remove Ethernet0 10.9.9.9/24 || true",
        "sudo config interface ip add Ethernet0 10.0.0.1/31",
    ]


def test_qos_ops_go_to_overlay_with_pre_deletes() -> None:
    diff = StateDiff(
        ops=[
            MergeOp(
                kind="create",
                table="qos",
                key="BUFFER_QUEUE|Ethernet0|3-4",
                after='{"profile": "egress_lossless_profile"}',
            ),
            MergeOp(
                kind="create",
                table="qos",
                key="PORT_QOS_MAP|Ethernet0",
                after='{"pfc_enable": "3,4"}',
            ),
        ]
    )
    plan = SONiCDriver().plan_merge_commands(diff, _desired())
    assert plan.pre_commands == ["sonic-db-cli CONFIG_DB DEL 'BUFFER_QUEUE|Ethernet0|0-9'"]
    assert plan.native == {
        "BUFFER_QUEUE": {"Ethernet0|3-4": {"profile": "egress_lossless_profile"}},
        "PORT_QOS_MAP": {"Ethernet0": {"pfc_enable": "3,4"}},
    }


def test_teardown_inverts_creates_in_reverse_order() -> None:
    applied = [
        MergeOp(kind="create", table="vlan", key="3", after="present"),
        MergeOp(kind="create", table="vlan_member", key="3|Ethernet0", after="untagged"),
        MergeOp(kind="create", table="interface_ip", key="Ethernet0", after="10.0.0.1/31"),
        MergeOp(kind="modify", table="interface_mtu", key="Ethernet0", before="1500", after="9100"),
    ]
    plan = SONiCDriver().generate_teardown_commands(applied, baseline={})
    assert plan.commands == [
        "sudo config interface ip remove Ethernet0 10.0.0.1/31 || true",
        "sonic-db-cli CONFIG_DB HGET 'PORT|Ethernet0' mtu | grep -qx 1500"
        " || sudo config interface mtu Ethernet0 1500",
        _VLAN3_FLUSH,
        "sonic-db-cli CONFIG_DB EXISTS 'VLAN_MEMBER|Vlan3|Ethernet0' | grep -qx 0"
        " || sudo config vlan member del 3 Ethernet0",
        _VLAN3_DEL,
    ]


def test_teardown_deletes_created_mtu_and_admin_fields() -> None:
    applied = [
        MergeOp(kind="create", table="interface_mtu", key="Ethernet0", after="9100"),
        MergeOp(kind="create", table="interface_admin", key="Ethernet0", after="up"),
    ]
    plan = SONiCDriver().generate_teardown_commands(applied, baseline={})
    assert plan.commands == [
        "sonic-db-cli CONFIG_DB HDEL 'PORT|Ethernet0' admin_status",
        "sonic-db-cli CONFIG_DB HDEL 'PORT|Ethernet0' mtu",
    ]


def test_teardown_qos_restores_baseline_range_key() -> None:
    applied = [
        MergeOp(
            kind="create",
            table="qos",
            key="BUFFER_QUEUE|Ethernet0|3-4",
            after='{"profile": "egress_lossless_profile"}',
        ),
    ]
    baseline = {"BUFFER_QUEUE": {"Ethernet0|0-9": {"profile": "egress_lossy_profile"}}}
    plan = SONiCDriver().generate_teardown_commands(applied, baseline=baseline)
    assert "sonic-db-cli CONFIG_DB DEL 'BUFFER_QUEUE|Ethernet0|3-4'" in plan.pre_commands
    assert plan.native == {"BUFFER_QUEUE": {"Ethernet0|0-9": {"profile": "egress_lossy_profile"}}}


_RIF_DELETE = MergeOp(
    kind="delete",
    table="router_interface",
    key="Ethernet0",
    before='{"cidrs": ["10.0.0.1/31", "fc00::1/126"], "fields": {}}',
    after="absent",
)


def test_router_interface_delete_runs_before_vlan_member_add() -> None:
    diff = StateDiff(
        ops=[
            MergeOp(kind="create", table="vlan_member", key="3|Ethernet0", after="untagged"),
            _RIF_DELETE,
            MergeOp(kind="create", table="vlan", key="3", after="present"),
        ]
    )
    plan = SONiCDriver().plan_merge_commands(diff, _desired())
    assert plan.commands == [
        "sudo config vlan add 3",
        "sudo config interface ip remove Ethernet0 10.0.0.1/31",
        "sudo config interface ip remove Ethernet0 fc00::1/126",
        "sonic-db-cli CONFIG_DB DEL 'INTERFACE|Ethernet0'",
        "sudo config vlan member add -u 3 Ethernet0",
    ]


def test_bare_router_interface_delete_is_a_single_del() -> None:
    bare = _RIF_DELETE.model_copy(update={"before": '{"cidrs": [], "fields": {}}'})
    plan = SONiCDriver().plan_merge_commands(StateDiff(ops=[bare]), _desired())
    assert plan.commands == ["sonic-db-cli CONFIG_DB DEL 'INTERFACE|Ethernet0'"]


def test_teardown_restores_router_interface_after_member_removed() -> None:
    applied = [  # deploy (diff) order
        MergeOp(kind="create", table="vlan", key="3", after="present"),
        _RIF_DELETE,
        MergeOp(kind="create", table="vlan_member", key="3|Ethernet0", after="untagged"),
    ]
    plan = SONiCDriver().generate_teardown_commands(applied, baseline={})
    assert plan.commands == [
        _VLAN3_FLUSH,
        "sonic-db-cli CONFIG_DB EXISTS 'VLAN_MEMBER|Vlan3|Ethernet0' | grep -qx 0"
        " || sudo config vlan member del 3 Ethernet0",
        "sonic-db-cli CONFIG_DB HSET 'INTERFACE|Ethernet0' NULL NULL",
        "sudo config interface ip add Ethernet0 10.0.0.1/31 || true",
        "sudo config interface ip add Ethernet0 fc00::1/126 || true",
        _VLAN3_DEL,
    ]


def test_teardown_restores_router_interface_fields() -> None:
    vrf = _RIF_DELETE.model_copy(
        update={"before": '{"cidrs": [], "fields": {"vrf_name": "Vrf1", "mac_addr": "aa:bb"}}'}
    )
    plan = SONiCDriver().generate_teardown_commands([vrf], baseline={})
    assert plan.commands == [
        "sonic-db-cli CONFIG_DB HSET 'INTERFACE|Ethernet0' mac_addr aa:bb vrf_name Vrf1"
    ]


# A takeover of PortChannel5 (IP, foreign member, mtu 1500, admin_status
# absent; Ethernet44 moves in from PortChannel7, Ethernet48 leaves VLAN 7)
# plus a new PortChannel40, in the diff (journal) order compute_state_diff
# produces.
_BUNDLE_OPS = [
    MergeOp(kind="create", table="interface_mtu", key="Ethernet41", after="9100"),
    MergeOp(kind="create", table="interface_mtu", key="Ethernet48", after="9100"),
    # The moved port's own MTU (a forced modify): restored only once it is
    # out of PortChannel5, and before it rejoins PortChannel7.
    MergeOp(kind="modify", table="interface_mtu", key="Ethernet44", before="1500", after="9100"),
    MergeOp(kind="create", table="vlan", key="3", after="present"),
    MergeOp(
        kind="delete",
        table="router_interface",
        key="Ethernet41",
        before='{"cidrs": ["10.0.0.1/31"], "fields": {}}',
        after="absent",
    ),
    MergeOp(
        kind="delete", table="vlan_member", key="7|Ethernet48", before="tagged", after="absent"
    ),
    MergeOp(
        kind="delete",
        table="bundle_interface",
        key="PortChannel5",
        before='{"cidrs": ["10.1.1.1/31"], "fields": {"vrf_name": "Vrf1"}}',
        after="absent",
    ),
    MergeOp(
        kind="delete",
        table="bundle_member",
        key="PortChannel5|Ethernet99",
        before="PortChannel5",
        after="absent",
    ),
    MergeOp(
        kind="delete",
        table="bundle_member",
        key="PortChannel7|Ethernet44",
        before="PortChannel7",
        after="absent",
    ),
    MergeOp(kind="modify", table="bundle", key="PortChannel5|mtu", before="1500", after="9100"),
    MergeOp(
        kind="modify",
        table="bundle",
        key="PortChannel5|admin_status",
        before="absent",
        after="up",
    ),
    MergeOp(
        kind="create",
        table="bundle",
        key="PortChannel40",
        after='{"mtu": "9100", "admin_status": "up"}',
    ),
    MergeOp(kind="create", table="bundle_member", key="PortChannel5|Ethernet44", after="present"),
    MergeOp(kind="create", table="bundle_member", key="PortChannel5|Ethernet48", after="present"),
    MergeOp(kind="create", table="bundle_member", key="PortChannel40|Ethernet40", after="present"),
    MergeOp(kind="create", table="bundle_member", key="PortChannel40|Ethernet41", after="present"),
    MergeOp(kind="create", table="vlan_member", key="3|PortChannel5", after="untagged"),
    MergeOp(kind="create", table="vlan_member", key="3|PortChannel40", after="untagged"),
    MergeOp(kind="create", table="svi", key="Vlan3", after="192.168.3.1/24"),
]


def test_bundle_apply_order() -> None:
    plan = SONiCDriver().plan_merge_commands(StateDiff(ops=_BUNDLE_OPS), _desired())
    assert plan.commands == [
        # 1. VLAN
        "sudo config vlan add 3",
        # 2. member ports' router interfaces and VLAN memberships
        "sudo config interface ip remove Ethernet41 10.0.0.1/31",
        "sonic-db-cli CONFIG_DB DEL 'INTERFACE|Ethernet41'",
        "sudo config vlan member del 7 Ethernet48",
        # 3. the reused bundle's IPs and bare entry
        "sudo config interface ip remove PortChannel5 10.1.1.1/31",
        "sonic-db-cli CONFIG_DB DEL 'PORTCHANNEL_INTERFACE|PortChannel5'",
        # 4. foreign member out, our port out of another bundle
        "sudo config portchannel member del PortChannel5 Ethernet99",
        "sudo config portchannel member del PortChannel7 Ethernet44",
        # 5. bundle modify / create
        "sonic-db-cli CONFIG_DB HSET 'PORTCHANNEL|PortChannel5' mtu 9100",
        "sudo config interface startup PortChannel5",
        "sudo config portchannel add PortChannel40",
        "sonic-db-cli CONFIG_DB HSET 'PORTCHANNEL|PortChannel40' mtu 9100",
        "sudo config interface startup PortChannel40",
        # 6. joining member ports match the bundle
        "sudo config interface mtu Ethernet41 9100",
        "sudo config interface mtu Ethernet48 9100",
        "sudo config interface mtu Ethernet44 9100",
        # 7. members join
        "sudo config portchannel member add PortChannel5 Ethernet44",
        "sudo config portchannel member add PortChannel5 Ethernet48",
        "sudo config portchannel member add PortChannel40 Ethernet40",
        "sudo config portchannel member add PortChannel40 Ethernet41",
        # 8. bundles join the VLAN
        "sudo config vlan member add -u 3 PortChannel5",
        "sudo config vlan member add -u 3 PortChannel40",
        # 9. SVI
        "sudo config interface ip add Vlan3 192.168.3.1/24",
    ]


def test_bundle_teardown_restores_in_reverse() -> None:
    plan = SONiCDriver().generate_teardown_commands(_BUNDLE_OPS, baseline={})
    assert plan.commands == _BUNDLE_TEARDOWN


_BUNDLE_TEARDOWN = [
    "sudo config interface ip remove Vlan3 192.168.3.1/24 || true",
    # the VLAN's MACs flushed, then bundle VLAN membership off
    _VLAN3_FLUSH,
    "sonic-db-cli CONFIG_DB EXISTS 'VLAN_MEMBER|Vlan3|PortChannel40' | grep -qx 0"
    " || sudo config vlan member del 3 PortChannel40",
    "sonic-db-cli CONFIG_DB EXISTS 'VLAN_MEMBER|Vlan3|PortChannel5' | grep -qx 0"
    " || sudo config vlan member del 3 PortChannel5",
    # our members out
    "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel40|Ethernet41' | grep -qx 0"
    " || sudo config portchannel member del PortChannel40 Ethernet41",
    "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel40|Ethernet40' | grep -qx 0"
    " || sudo config portchannel member del PortChannel40 Ethernet40",
    "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel5|Ethernet48' | grep -qx 0"
    " || sudo config portchannel member del PortChannel5 Ethernet48",
    "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel5|Ethernet44' | grep -qx 0"
    " || sudo config portchannel member del PortChannel5 Ethernet44",
    # joining ports' own MTU back, now that they are out of the bundle
    "sonic-db-cli CONFIG_DB HGET 'PORT|Ethernet44' mtu | grep -qx 1500"
    " || sudo config interface mtu Ethernet44 1500",
    "sonic-db-cli CONFIG_DB HDEL 'PORT|Ethernet48' mtu",
    "sonic-db-cli CONFIG_DB HDEL 'PORT|Ethernet41' mtu",
    # created bundle deleted, reused bundle's fields restored
    "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL|PortChannel40' | grep -qx 0"
    " || sudo config portchannel del PortChannel40",
    "sonic-db-cli CONFIG_DB HDEL 'PORTCHANNEL|PortChannel5' admin_status",
    "sonic-db-cli CONFIG_DB HSET 'PORTCHANNEL|PortChannel5' mtu 1500",
    # moved port and foreign member back into their bundles
    "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel7|Ethernet44' | grep -qx 1"
    " || sudo config portchannel member add PortChannel7 Ethernet44",
    "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel5|Ethernet99' | grep -qx 1"
    " || sudo config portchannel member add PortChannel5 Ethernet99",
    # the reused bundle's interface
    "sonic-db-cli CONFIG_DB HSET 'PORTCHANNEL_INTERFACE|PortChannel5' vrf_name Vrf1",
    "sudo config interface ip add PortChannel5 10.1.1.1/31 || true",
    # member ports' VLAN memberships and router interfaces
    "sonic-db-cli CONFIG_DB EXISTS 'VLAN_MEMBER|Vlan7|Ethernet48' | grep -qx 1"
    " || sudo config vlan member add 7 Ethernet48",
    "sonic-db-cli CONFIG_DB HSET 'INTERFACE|Ethernet41' NULL NULL",
    "sudo config interface ip add Ethernet41 10.0.0.1/31 || true",
    _VLAN3_DEL,
]


def test_teardown_of_a_real_diff_restores_moved_port_mtu_before_it_rejoins() -> None:
    """Feeds compute_state_diff output (the journal, in diff order) straight
    to teardown, so the order cannot drift from what the diff emits."""
    desired = NodeDesiredState(
        node="leaf1",
        kind="sonic",
        interfaces=[
            DesiredInterface(name="Ethernet40", mtu=9100),
            DesiredInterface(name="Ethernet44", mtu=9100),
        ],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="PortChannel5")],
        bundles=[
            DesiredBundle(name="PortChannel5", members=["Ethernet40", "Ethernet44"], mtu=9100)
        ],
    )
    live = LiveNodeState(
        interfaces={
            "Ethernet40": DesiredInterface(name="Ethernet40", mtu=9100),
            "Ethernet44": DesiredInterface(name="Ethernet44", mtu=1500),
        },
        vlans=[3],
        port_bundles={"Ethernet40": "PortChannel5", "Ethernet44": "PortChannel7"},
        bundles={
            "PortChannel5": LiveBundle(
                fields={"mtu": "1500"}, members=["Ethernet40", "Ethernet99"]
            ),
            "PortChannel7": LiveBundle(fields={"mtu": "1500"}, members=["Ethernet44"]),
        },
        bundle_names=["PortChannel5", "PortChannel7"],
    )
    diff = compute_state_diff(desired, live, force=True)
    assert not diff.conflicts
    # Deploy journals diff.ops in diff order (physical_deployer).
    plan = SONiCDriver().generate_teardown_commands(diff.ops, baseline={})
    assert plan.commands == [
        _VLAN3_FLUSH,
        "sonic-db-cli CONFIG_DB EXISTS 'VLAN_MEMBER|Vlan3|PortChannel5' | grep -qx 0"
        " || sudo config vlan member del 3 PortChannel5",
        "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel5|Ethernet44' | grep -qx 0"
        " || sudo config portchannel member del PortChannel5 Ethernet44",
        "sonic-db-cli CONFIG_DB HGET 'PORT|Ethernet44' mtu | grep -qx 1500"
        " || sudo config interface mtu Ethernet44 1500",
        "sonic-db-cli CONFIG_DB HDEL 'PORTCHANNEL|PortChannel5' admin_status",
        "sonic-db-cli CONFIG_DB HSET 'PORTCHANNEL|PortChannel5' mtu 1500",
        "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel7|Ethernet44' | grep -qx 1"
        " || sudo config portchannel member add PortChannel7 Ethernet44",
        "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel5|Ethernet99' | grep -qx 1"
        " || sudo config portchannel member add PortChannel5 Ethernet99",
    ]


def test_teardown_restores_modified_bundle_field() -> None:
    applied = [
        MergeOp(kind="modify", table="bundle", key="PortChannel5|mtu", before="1500", after="9100"),
        MergeOp(
            kind="modify",
            table="bundle",
            key="PortChannel5|admin_status",
            before="down",
            after="up",
        ),
    ]
    plan = SONiCDriver().generate_teardown_commands(applied, baseline={})
    assert plan.commands == [
        "sudo config interface shutdown PortChannel5",
        "sonic-db-cli CONFIG_DB HSET 'PORTCHANNEL|PortChannel5' mtu 1500",
    ]


def test_created_bundle_admin_down_is_shut() -> None:
    op = MergeOp(
        kind="create", table="bundle", key="PortChannel40", after='{"admin_status": "down"}'
    )
    plan = SONiCDriver().plan_merge_commands(StateDiff(ops=[op]), _desired())
    assert plan.commands == [
        "sudo config portchannel add PortChannel40",
        "sudo config interface shutdown PortChannel40",
    ]


def test_plain_port_mtu_keeps_its_slot_beside_bundle_ops() -> None:
    """Only ports joining a bundle move ahead of the member adds."""
    ops = [
        MergeOp(kind="create", table="interface_mtu", key="Ethernet0", after="9100"),
        MergeOp(kind="create", table="interface_mtu", key="Ethernet48", after="9100"),
        MergeOp(
            kind="create",
            table="bundle_member",
            key="PortChannel5|Ethernet48",
            after="present",
        ),
        MergeOp(kind="create", table="vlan_member", key="3|Ethernet0", after="untagged"),
    ]
    plan = SONiCDriver().plan_merge_commands(StateDiff(ops=ops), _desired())
    assert plan.commands == [
        "sudo config interface mtu Ethernet48 9100",
        "sudo config portchannel member add PortChannel5 Ethernet48",
        "sudo config vlan member add -u 3 Ethernet0",
        "sudo config interface mtu Ethernet0 9100",
    ]


_STUB_DB_CLI = """#!/bin/bash
# EXISTS answers from $STATE/exists; the member KEYS query shows
# $STATE/members for the next $STATE/left polls, then nothing.
case "$2" in
  EXISTS) cat "$STATE/exists" ;;
  KEYS)
    case "$3" in
      VLAN_MEMBER_TABLE*)
        n=$(cat "$STATE/left")
        if [ "$n" -gt 0 ]; then echo $((n-1)) > "$STATE/left"; cat "$STATE/members"; fi ;;
    esac ;;
esac
exit 0
"""


def _run_vlan_delete(
    tmp_path: Path, *, exists: str, polls_left: int, timeout_s: int = 60
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the emitted line under bash with `sonic-db-cli` and `sudo` stubbed."""
    state = tmp_path / "state"
    state.mkdir()
    (state / "exists").write_text(exists + "\n")
    (state / "left").write_text(str(polls_left))
    (state / "members").write_text("VLAN_MEMBER_TABLE|Vlan3|PortChannel40\n")
    stub = tmp_path / "sonic-db-cli"
    stub.write_text(_STUB_DB_CLI)
    stub.chmod(0o755)
    sudo = tmp_path / "sudo"
    sudo.write_text(f'#!/bin/bash\necho "sudo $*" >> "{state}/ran"\n')
    sudo.chmod(0o755)
    done = subprocess.run(
        ["bash", "-c", vlan_delete_command("3", interval_s=1, timeout_s=timeout_s)],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "STATE": str(state)},
        capture_output=True,
        text=True,
        check=False,
    )
    ran = state / "ran"
    return done, ran.read_text() if ran.exists() else ""


def test_vlan_delete_queries_the_state_db_keys_vlanmgr_and_fdb_leave() -> None:
    line = vlan_delete_command("3")
    assert "sonic-db-cli STATE_DB KEYS 'VLAN_MEMBER_TABLE|Vlan3|*'" in line
    assert "sonic-db-cli STATE_DB KEYS 'FDB_TABLE|Vlan3:*'" in line
    assert line.index("KEYS") < line.index("sudo config vlan del 3")


def test_vlan_delete_waits_for_drain_then_deletes(tmp_path: Path) -> None:
    done, ran = _run_vlan_delete(tmp_path, exists="1", polls_left=2)
    assert done.returncode == 0, done.stderr
    assert ran == "sudo config vlan del 3\n"


def test_vlan_delete_timeout_fails_and_never_deletes(tmp_path: Path) -> None:
    done, ran = _run_vlan_delete(tmp_path, exists="1", polls_left=999, timeout_s=1)
    assert done.returncode != 0
    assert "Vlan3" in done.stderr
    assert "VLAN_MEMBER_TABLE|Vlan3|PortChannel40" in done.stderr
    assert ran == ""


def test_vlan_delete_of_an_absent_vlan_neither_waits_nor_deletes(tmp_path: Path) -> None:
    done, ran = _run_vlan_delete(tmp_path, exists="0", polls_left=999, timeout_s=1)
    assert done.returncode == 0
    assert ran == ""


# STATE_DB holds a stale Vlan3 FDB entry while $FLUSH/fdb is 1; sudo logs
# every call, and `fdbclear -v Vlan3` (exactly) clears the entry when
# $FLUSH/clears is 1, or fails when $FLUSH/fails is 1.
_FLUSH_STUB_DB_CLI = """#!/bin/bash
echo "$*" >> "$FLUSH/calls"
case "$1 $2 $3" in
  "CONFIG_DB EXISTS VLAN|Vlan3") cat "$FLUSH/exists" ;;
  "STATE_DB KEYS FDB_TABLE|Vlan3:*")
    [ "$(cat "$FLUSH/fdb")" = 1 ] && echo 'FDB_TABLE|Vlan3:00:11:22:33:44:55' ;;
  *) echo "unexpected $*" >&2; exit 1 ;;
esac
exit 0
"""

_FLUSH_STUB_SUDO = """#!/bin/bash
echo "sudo $*" >> "$FLUSH/ran"
if [ "$1" = fdbclear ]; then
  [ "$(cat "$FLUSH/fails")" = 1 ] && exit 1
  [ "$*" = "fdbclear -v Vlan3" ] && [ "$(cat "$FLUSH/clears")" = 1 ] && echo 0 > "$FLUSH/fdb"
fi
exit 0
"""


def _run_flush_then_member_del(
    tmp_path: Path, *, exists: str = "1", clears: bool = True, fails: bool = False
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the flush line, then (as the SSH batch does, only if it succeeded)
    a member removal, with `sonic-db-cli` and `sudo` stubbed."""
    state = tmp_path / "flush"
    state.mkdir()
    for name, value in {
        "exists": exists,
        "fdb": "1",
        "clears": "1" if clears else "0",
        "fails": "1" if fails else "0",
    }.items():
        (state / name).write_text(value)
    for name, body in {"sonic-db-cli": _FLUSH_STUB_DB_CLI, "sudo": _FLUSH_STUB_SUDO}.items():
        stub = tmp_path / name
        stub.write_text(body)
        stub.chmod(0o755)
    line = vlan_fdb_flush_command("3", interval_s=1, timeout_s=1)
    done = subprocess.run(
        ["bash", "-c", f"{line} && sudo config vlan member del 3 Ethernet0"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "FLUSH": str(state)},
        capture_output=True,
        text=True,
        check=False,
    )
    ran = state / "ran"
    return done, ran.read_text() if ran.exists() else ""


def test_fdb_flush_clears_then_member_removal_proceeds(tmp_path: Path) -> None:
    done, ran = _run_flush_then_member_del(tmp_path)
    assert done.returncode == 0, done.stderr
    assert ran == "sudo fdbclear -v Vlan3\nsudo config vlan member del 3 Ethernet0\n"


def test_fdb_flush_argument_is_exactly_the_vlan_alias() -> None:
    line = vlan_fdb_flush_command("3")
    assert "sudo fdbclear -v Vlan3 >/dev/null" in line
    # Never a switch-wide flush: every fdbclear names the VLAN.
    assert line.count("fdbclear") == line.count("fdbclear -v Vlan3")


def test_fdb_that_survives_the_flush_times_out_before_member_removal(tmp_path: Path) -> None:
    done, ran = _run_flush_then_member_del(tmp_path, clears=False)
    assert done.returncode != 0
    assert "Vlan3 FDB still in STATE_DB 1s after fdbclear -v Vlan3" in done.stderr
    assert "FDB_TABLE|Vlan3:00:11:22:33:44:55" in done.stderr
    assert ran == "sudo fdbclear -v Vlan3\n"


def test_failed_fdbclear_fails_the_line(tmp_path: Path) -> None:
    done, ran = _run_flush_then_member_del(tmp_path, fails=True)
    assert done.returncode != 0
    assert "Vlan3: fdbclear -v Vlan3 failed" in done.stderr
    assert ran == "sudo fdbclear -v Vlan3\n"


def test_fdb_flush_of_an_absent_vlan_does_nothing(tmp_path: Path) -> None:
    done, ran = _run_flush_then_member_del(tmp_path, exists="0")
    assert done.returncode == 0, done.stderr
    # Only the member removal (itself guarded in real teardown) ran.
    assert ran == "sudo config vlan member del 3 Ethernet0\n"


def test_teardown_flushes_each_vlan_once_before_its_first_member_leaves() -> None:
    applied = [
        MergeOp(kind="create", table="vlan", key="3", after="present"),
        MergeOp(kind="create", table="vlan_member", key="3|Ethernet0", after="untagged"),
        MergeOp(kind="create", table="vlan_member", key="3|Ethernet4", after="untagged"),
        # A reused VLAN: members removed, VLAN kept, still flushed.
        MergeOp(kind="create", table="vlan_member", key="4|Ethernet8", after="tagged"),
    ]
    cmds = SONiCDriver().generate_teardown_commands(applied, baseline={}).commands
    flush3, flush4 = vlan_fdb_flush_command("3"), vlan_fdb_flush_command("4")
    assert cmds.count(flush3) == 1 and cmds.count(flush4) == 1
    first_del3 = next(i for i, c in enumerate(cmds) if "vlan member del 3 " in c)
    first_del4 = next(i for i, c in enumerate(cmds) if "vlan member del 4 " in c)
    assert cmds.index(flush3) == first_del3 - 1
    assert cmds.index(flush4) == first_del4 - 1
    assert cmds.index(vlan_delete_command("3")) > first_del3
    assert vlan_delete_command("4") not in cmds
