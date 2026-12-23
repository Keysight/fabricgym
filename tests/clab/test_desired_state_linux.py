"""containerlab-linux-static: desired-state round trips under both
convergence policies.

Drives `LinuxAdapter` directly against a live clab host container via the
`DockerExecExecutor` shim (real `docker exec`, no mocking).

Permissive: discover the scoped live state, diff against a fresh vlan+SVI
desired state (expect all creates), apply via `plan_merge_commands`,
re-discover and diff again (expect empty — convergence is idempotent), then
tear down via `generate_teardown_commands` and assert the node's vlan/link
state is back to exactly what it was before.

Strict: same mechanics with `force=True` — on Linux there is no reload
concept, so strict is forced convergence over the declared scope. A
pre-existing conflicting value inside the scope becomes a `modify` op that
journals the prior value instead of a conflict, and teardown restores it.
"""

from __future__ import annotations

import pytest

from fabricgym._domain.fabric.desired import (
    DesiredInterface,
    DesiredSvi,
    DesiredVlanMember,
    NodeDesiredState,
)
from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter
from fabricgym._infrastructure.fabric.state_diff import compute_state_diff

from .docker_exec import DockerExecExecutor

pytestmark = pytest.mark.clab

_VLAN = 3
_SVI_IP = "192.168.3.1"
_SVI_PREFIX = 24

# Strict case: the value some other party left behind vs. the value fabricgym
# declares. Both are valid /31 host addresses in unrelated /31s.
#
# The subject is a scratch dummy link rather than the host's fabric NIC: the
# lab is session-scoped, and the fabric NIC's default route (`default via
# <leaf> dev eth1`) is collateral of any address change on it — re-adding the
# address restores only the connected route, so later tests in this lab would
# lose off-subnet reachability. `ip link del` removes the scratch link, its
# address and its route together, leaving the node untouched.
_SCRATCH_IFACE = "fg-strict0"
_SEEDED_CIDR = "10.99.0.9/31"
_STRICT_IP = "10.99.0.1"
_STRICT_PREFIX = 31


def test_linux_permissive_apply_idempotent_teardown_round_trip(linux_static_lab):
    lab = linux_static_lab
    host = lab.deployed.hosts()[0]
    data_iface = host.interfaces[0].name
    executor = DockerExecExecutor(lab.container(host.name))
    adapter = LinuxAdapter()

    desired = NodeDesiredState(
        node=host.name,
        kind="linux",
        vlans=[_VLAN],
        vlan_members=[DesiredVlanMember(vlan=_VLAN, port=data_iface, tagged=False)],
        svis=[DesiredSvi(vlan=_VLAN, ip=_SVI_IP, prefix_len=_SVI_PREFIX)],
    )

    snapshot_before = adapter.fetch_config_snapshot(executor)  # type: ignore[arg-type]

    live_before = adapter.discover_desired_scope(executor, desired)  # type: ignore[arg-type]
    diff = compute_state_diff(desired, live_before)
    assert not diff.conflicts, f"unexpected conflicts before apply: {diff.conflicts}"
    assert {op.kind for op in diff.ops} == {"create"}
    assert {(op.table, op.key) for op in diff.ops} == {
        ("vlan", str(_VLAN)),
        ("vlan_member", f"{_VLAN}|{data_iface}"),
        ("svi", f"Vlan{_VLAN}"),
    }

    plan = adapter.plan_merge_commands(diff, desired)
    assert plan.save is False
    executor.execute_batch(adapter.wrap_session(plan.pre_commands + plan.commands))

    live_after_apply = adapter.discover_desired_scope(executor, desired)  # type: ignore[arg-type]
    diff_after_apply = compute_state_diff(desired, live_after_apply)
    assert diff_after_apply.is_empty(), f"merge is not idempotent: {diff_after_apply}"

    teardown_plan = adapter.generate_teardown_commands(diff.ops, baseline={})
    executor.execute_batch(
        adapter.wrap_session(teardown_plan.pre_commands + teardown_plan.commands)
    )

    snapshot_after = adapter.fetch_config_snapshot(executor)  # type: ignore[arg-type]
    assert snapshot_after["bridge_vlan"] == snapshot_before["bridge_vlan"]
    assert {link["ifname"] for link in snapshot_after["links"]} == {
        link["ifname"] for link in snapshot_before["links"]
    }


def test_linux_strict_overwrites_preexisting_state(linux_static_lab):
    """Strict on Linux is forced convergence over the declared scope: a
    pre-existing conflicting IP on an owned interface is replaced, with the
    prior value journaled, without any conflict/abort."""
    lab = linux_static_lab
    host = lab.deployed.hosts()[0]
    executor = DockerExecExecutor(lab.container(host.name))
    adapter = LinuxAdapter()

    desired = NodeDesiredState(
        node=host.name,
        kind="linux",
        interfaces=[
            DesiredInterface(name=_SCRATCH_IFACE, ip=_STRICT_IP, prefix_len=_STRICT_PREFIX)
        ],
    )

    # Inside the try: `execute_batch` raises on the first failing command
    # without undoing the earlier ones, so a half-created scratch link must
    # still reach the cleanup below.
    try:
        # Pre-seed a conflicting address on the owned interface, as some other
        # party would have left it.
        executor.execute_batch(
            [
                f"ip link add {_SCRATCH_IFACE} type dummy",
                f"ip link set {_SCRATCH_IFACE} up",
                f"ip addr replace {_SEEDED_CIDR} dev {_SCRATCH_IFACE}",
            ]
        )

        live_before = adapter.discover_desired_scope(executor, desired)  # type: ignore[arg-type]
        diff = compute_state_diff(desired, live_before, force=True)
        assert not diff.conflicts, f"strict must force, never conflict: {diff.conflicts}"
        assert [(op.kind, op.table, op.key, op.before, op.after) for op in diff.ops] == [
            (
                "modify",
                "interface_ip",
                _SCRATCH_IFACE,
                _SEEDED_CIDR,
                f"{_STRICT_IP}/{_STRICT_PREFIX}",
            )
        ]

        plan = adapter.plan_merge_commands(diff, desired)
        assert plan.save is False
        executor.execute_batch(adapter.wrap_session(plan.pre_commands + plan.commands))

        live_after_apply = adapter.discover_desired_scope(executor, desired)  # type: ignore[arg-type]
        applied = live_after_apply.interfaces[_SCRATCH_IFACE]
        assert (applied.ip, applied.prefix_len) == (_STRICT_IP, _STRICT_PREFIX)
        diff_after_apply = compute_state_diff(desired, live_after_apply, force=True)
        assert diff_after_apply.is_empty(), f"strict convergence incomplete: {diff_after_apply}"

        teardown_plan = adapter.generate_teardown_commands(diff.ops, baseline={})
        executor.execute_batch(
            adapter.wrap_session(teardown_plan.pre_commands + teardown_plan.commands)
        )

        live_after_teardown = adapter.discover_desired_scope(executor, desired)  # type: ignore[arg-type]
        restored = live_after_teardown.interfaces[_SCRATCH_IFACE]
        assert f"{restored.ip}/{restored.prefix_len}" == _SEEDED_CIDR, (
            "teardown did not restore the journaled before-value"
        )
    finally:
        executor.execute_batch([f"ip link del {_SCRATCH_IFACE} || true"])
