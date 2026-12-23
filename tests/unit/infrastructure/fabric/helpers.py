"""Shared helpers for the fabric deployer tests: platforms, bound topologies, fake adapters."""

from __future__ import annotations

from typing import Any, Literal
from unittest.mock import MagicMock

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.credentials import CredentialStore, PasswordCredential
from fabricgym._domain.fabric.desired import (
    DesiredInterface,
    DesiredVlanMember,
    LiveNodeState,
    NodeDesiredState,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
from fabricgym._domain.fabric.spec import L2Config
from tests.platform_helpers import ROLE_DEFAULTS


def ssh_session_opener(**kwargs: Any) -> Any:
    """`open_session` for an adapter double: what the SSH drivers do, resolving
    `ManagedSSHExecutor` at call time so tests can patch it where it is defined."""
    from fabricgym._infrastructure.fabric import managed_ssh

    return managed_ssh.ManagedSSHExecutor(**kwargs)


def clab_platform() -> PlatformMapping:
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="containerlab",
        addressing=AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=24,
        ),
        kind_mappings={
            "sonic": KindMapping(
                image_template="docker-sonic-vs:{nos_version}",
                config_method="exec",
                telemetry="none",
            ),
            "linux": KindMapping(
                image_template="nicolaka/netshoot:latest", config_method="exec", telemetry="none"
            ),
        },
    )


def matching_live_state(executor: object, desired: NodeDesiredState) -> LiveNodeState:
    """Mirror `desired` exactly, so the merge-mode diff is empty.

    These tests exercise the L3 adopt path, not merge-mode reconciliation --
    Task 11's widened no-op short-circuit now runs pass 1 (baseline +
    discover_desired_scope + diff) unconditionally, so every adapter here
    needs a non-conflicting discover_desired_scope.
    """
    return LiveNodeState(
        interfaces={
            i.name: DesiredInterface(
                name=i.name, mtu=i.mtu, admin_up=i.admin_up, ip=i.ip, prefix_len=i.prefix_len
            )
            for i in desired.interfaces
        },
        vlans=list(desired.vlans),
        vlan_members=list(desired.vlan_members),
        svis=list(desired.svis),
        qos_live={},
    )


def matching_adapter() -> MagicMock:
    adapter = MagicMock()
    adapter.open_session.side_effect = ssh_session_opener
    adapter.wrap_session.side_effect = lambda cmds: cmds
    adapter.fetch_config_snapshot.return_value = {}
    adapter.discover_desired_scope.side_effect = matching_live_state
    return with_sonic_apply(adapter)


def bound_two_node():
    spine = BoundNode(
        name="spine1",
        role=NodeRole.SPINE,
        tier=1,
        profile="sonic-spine-frr",
        kind="sonic",
        nos_version="202012",
        interfaces=[
            BoundInterface(
                name="Eth0",
                port_index=1,
                peer="leaf1",
                peer_port="Eth0",
                ip="10.0.0.0",
                prefix_len=31,
            )
        ],
        bgp_asn=65001,
        router_id="10.0.0.1",
        host="rv",
        credential_ref="x",
        routing=["bgp"],
    )
    leaf = BoundNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=2,
        profile="sonic-leaf-frr",
        kind="sonic",
        nos_version="202012",
        interfaces=[
            BoundInterface(
                name="Eth0",
                port_index=1,
                peer="spine1",
                peer_port="Eth0",
                ip="10.0.0.1",
                prefix_len=31,
            )
        ],
        bgp_asn=65002,
        router_id="10.0.0.2",
        host="hh",
        credential_ref="x",
        routing=["bgp"],
    )
    return BoundTopology(
        name="t",
        template="clos",
        params={},
        platform="physical",
        credentials="physical-lab",
        nodes=[spine, leaf],
        links=[
            BoundLink(
                src_node="spine1",
                src_port="Eth0",
                dst_node="leaf1",
                dst_port="Eth0",
            )
        ],
    )


def physical_mock_adapter() -> MagicMock:
    adapter = MagicMock()
    adapter.open_session.side_effect = ssh_session_opener
    adapter.detect_version.return_value = "22.04"
    adapter.validate_version.return_value = []
    adapter.discover_interfaces.return_value = [{"name": "eth1"}]
    adapter.capture_interface_config.return_value = {"interface": "eth1", "ip": ""}
    adapter.capture_global_config.return_value = {"hostname": "test"}
    adapter.wrap_session.side_effect = lambda cmds: cmds
    adapter.save_command.return_value = None
    adapter.fetch_config_snapshot.return_value = {}
    adapter.discover_desired_scope.side_effect = matching_live_state
    return with_sonic_apply(adapter)


def physical_platform() -> PlatformMapping:
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="physical",
        addressing=AddressingConfig(source="none"),
        kind_mappings={
            "linux": KindMapping(config_method="exec", telemetry="none"),
            "sonic": KindMapping(config_method="ssh", telemetry="none"),
        },
    )


def make_credential_store() -> CredentialStore:
    return CredentialStore({"host-cred": PasswordCredential(username="admin", password="secret")})


def make_bound_l2(
    convergence: Literal["strict", "permissive"] = "permissive", kind: str = "sonic"
) -> BoundTopology:
    """Single-node source:none bound with VLAN 3 membership -- exercises the
    vlan/vlan_member ownership set (rather than mtu-only) for the
    destroy/round-trip tests."""
    node = BoundNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=1,
        profile="p",
        kind=kind,
        nos_version="1",
        interfaces=[
            BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
        ],
        defaults={},
        credential_ref="host-cred",
        host="leaf1.test.local",
        convergence=convergence,
        l2=L2Config(vlan=3, member_links="all"),
    )
    return BoundTopology(
        name="t", template="flat", params={}, platform="physical", nodes=[node], links=[]
    )


def fake_merge_adapter(
    *, live_sequence: list[LiveNodeState], snapshot_sequence: list[dict[str, Any]]
) -> MagicMock:
    """Adapter double for the merge-teardown/round-trip tests: full control
    over each successive `discover_desired_scope` (pass-1 diff, post-apply
    verify) and `fetch_config_snapshot` (deploy-time baseline, post-teardown)
    call. Independent of `_fake_adapter` above, which only varies mtu."""
    adapter = MagicMock()
    adapter.open_session.side_effect = ssh_session_opener
    adapter.wrap_session.side_effect = lambda cmds: cmds
    adapter.save_command.return_value = None
    adapter.detect_version.return_value = "1"
    adapter.validate_version.return_value = []
    adapter.discover_interfaces.return_value = [{"name": "eth1", "oper_state": "up"}]
    adapter.capture_interface_config.return_value = {}
    adapter.capture_global_config.return_value = {}
    adapter.counters_present.return_value = True
    live_calls = iter(live_sequence)
    adapter.discover_desired_scope.side_effect = lambda executor, desired: next(live_calls)
    snap_calls = iter(snapshot_sequence)
    adapter.fetch_config_snapshot.side_effect = lambda executor: next(snap_calls)
    return with_sonic_apply(adapter)


DESIRED_IFACE = DesiredInterface(name="eth1", mtu=None, admin_up=True, ip=None, prefix_len=None)


LIVE_EMPTY = LiveNodeState(
    interfaces={"eth1": DESIRED_IFACE}, vlans=[], vlan_members=[], svis=[], qos_live={}
)


LIVE_MATCH = LiveNodeState(
    interfaces={"eth1": DESIRED_IFACE},
    vlans=[3],
    vlan_members=[DesiredVlanMember(vlan=3, port="eth1", tagged=False)],
    svis=[],
    qos_live={},
)


# config_db snapshot after the L2 push landed -- doubles as the rendered
# target for the SONiC post-apply attestation the deploy now always runs.
POST_APPLY_L2: dict[str, Any] = {
    "VLAN": {"Vlan3": {"vlanid": "3"}},
    "VLAN_MEMBER": {"Vlan3|eth1": {"tagging_mode": "untagged"}},
}


def _real_driver(desired: NodeDesiredState) -> Any:
    """The real driver for `desired.kind` (Linux or SONiC), for the attestation
    hooks on an adapter double: the same differ deploy and destroy reached
    by kind before drivers owned it."""
    from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter
    from fabricgym.sonic.driver import SONiCDriver

    return LinuxAdapter() if desired.kind == "linux" else SONiCDriver()


def with_sonic_apply(adapter: MagicMock) -> MagicMock:
    """Give an adapter double the SONiC driver's real `plan_batches`,
    `apply_plan` and `apply_replace`, driven through the double's own
    `wrap_session` and `save_command`, so tests that assert on what reaches
    the executor see the batches the driver would send. The attestation
    hooks (`scoped_diff`, `attest_owned`, `scope_from_snapshot`,
    `owned_snapshot_keys`) are the real driver's for the desired state's
    kind (see `with_real_attest`)."""
    # Imported here so the module's other builders load without the SONiC
    # package (the fakenos scenario runs with no fabricgym.sonic loaded).
    from fabricgym.sonic import apply as sonic_apply

    with_real_attest(adapter)
    adapter.plan_batches.side_effect = lambda plan: sonic_apply.plan_batches(adapter, plan)
    adapter.apply_plan.side_effect = lambda session, plan: sonic_apply.apply_plan(
        session, adapter, plan
    )
    adapter.apply_replace.side_effect = lambda session, doc: sonic_apply.apply_replace(
        session, adapter, doc
    )
    return adapter


def with_real_attest(adapter: MagicMock) -> MagicMock:
    """Wire an adapter double's attestation hooks to the real Linux or SONiC
    driver, chosen by the desired state's kind."""
    adapter.scoped_diff.side_effect = lambda baseline, post, desired: _real_driver(
        desired
    ).scoped_diff(baseline, post, desired)
    adapter.attest_owned.side_effect = lambda post, target, desired: _real_driver(
        desired
    ).attest_owned(post, target, desired)
    adapter.scope_from_snapshot.side_effect = lambda snapshot, desired: _real_driver(
        desired
    ).scope_from_snapshot(snapshot, desired)
    adapter.owned_snapshot_keys.side_effect = lambda desired: _real_driver(
        desired
    ).owned_snapshot_keys(desired)
    return adapter


def with_real_hostname(adapter: MagicMock) -> MagicMock:
    """Give an adapter double the SSH drivers' real `discover_hostname`, so a
    session double that answers `execute_single("hostname")` still yields the
    normalised hostname (SONiC and Linux read it the same way)."""
    from fabricgym.sonic.driver import SONiCDriver

    adapter.discover_hostname.side_effect = SONiCDriver().discover_hostname
    return adapter
