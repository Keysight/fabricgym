"""Drivers own scoped diffs, owned-scope attestation and snapshot scoping.

Destroy's round-trip check asks the node's driver for its scoped diff, with
no default: a kind that used to fall through to SONiC's differ now gets its
own driver's, or a `NotSupportedByDriver` failure. Permissive deploy
attestation and strict drift's bundle resolution ask the driver too. The
SONiC bodies are today's, moved.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from fabricgym._domain.fabric.deployed import DeployedInterface, DeployedNode, ExecutorConfig
from fabricgym._domain.fabric.desired import (
    DesiredBundle,
    DesiredInterface,
    DesiredVlanMember,
    NodeDesiredState,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric import attestation, drift_checker, physical_deployer
from fabricgym._infrastructure.fabric.attestation import AttestationResult, linux_scoped_diff
from fabricgym._infrastructure.fabric.drift_checker import DriftChecker
from fabricgym._infrastructure.fabric.nos.ixos import IxOSAdapter
from fabricgym._infrastructure.fabric.nos.linux import LinuxAdapter
from fabricgym._infrastructure.fabric.nos_adapter import NotSupportedByDriver
from fabricgym._infrastructure.fabric.physical_deployer import (
    PhysicalPlatformDeployer,
    _DestroyRun,
    _NodeWork,
)
from fabricgym.sonic import attest as sonic_attest
from fabricgym.sonic import state as sonic_state
from fabricgym.sonic.driver import SONiCDriver

pytestmark = pytest.mark.unit


def _sonic_desired() -> NodeDesiredState:
    return NodeDesiredState(
        node="sw1",
        kind="sonic",
        interfaces=[DesiredInterface(name="Ethernet0", mtu=9100)],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0")],
    )


_SONIC_BASELINE: dict[str, Any] = {
    "VLAN_MEMBER": {},
    "PORT": {"Ethernet0": {"mtu": "1500", "lanes": "1"}},
    "DEVICE_METADATA": {"localhost": {"a": "1"}},
}
_SONIC_POST: dict[str, Any] = {
    "VLAN_MEMBER": {"Vlan3|Ethernet0": {"tagging_mode": "untagged"}},
    "PORT": {"Ethernet0": {"mtu": "9100", "lanes": "2"}},
    "DEVICE_METADATA": {"localhost": {"a": "2"}},
}


# --------------------------------------------------------------------------
# The drivers
# --------------------------------------------------------------------------


def test_sonic_scoped_diff_is_todays_config_differ() -> None:
    desired = _sonic_desired()
    assert SONiCDriver().scoped_diff(
        _SONIC_BASELINE, _SONIC_POST, desired
    ) == sonic_attest.scoped_configdb_diff(_SONIC_BASELINE, _SONIC_POST, desired)


def test_sonic_attest_owned_is_todays_owned_attestation() -> None:
    desired = _sonic_desired()
    got = SONiCDriver().attest_owned(_SONIC_POST, _SONIC_BASELINE, desired)
    assert got == sonic_attest.attest_owned(_SONIC_POST, _SONIC_BASELINE, desired)
    assert isinstance(got, AttestationResult) and got.scope == "owned"


def test_sonic_owned_snapshot_keys_are_the_ownership_set() -> None:
    desired = _sonic_desired()
    assert SONiCDriver().owned_snapshot_keys(desired) == sonic_state.owned_configdb_keys(desired)


def test_sonic_scope_from_snapshot_projects_the_snapshot() -> None:
    desired = _sonic_desired()
    assert SONiCDriver().scope_from_snapshot(
        _SONIC_POST, desired
    ) == sonic_state.discover_desired_scope(_SONIC_POST, desired)


def test_linux_scoped_diff_is_todays_linux_differ() -> None:
    desired = NodeDesiredState(
        node="host1", kind="linux", interfaces=[DesiredInterface(name="eth1")]
    )
    baseline = {"links": [{"ifname": "eth1", "flags": ["UP"]}], "addrs": [], "bridge_vlan": []}
    post = {"links": [{"ifname": "eth1", "flags": []}], "addrs": [], "bridge_vlan": []}
    assert LinuxAdapter().scoped_diff(baseline, post, desired) == linux_scoped_diff(
        baseline, post, desired
    )


@pytest.mark.parametrize(
    ("adapter", "method", "args"),
    [
        (LinuxAdapter, "attest_owned", ({}, {}, None)),
        (LinuxAdapter, "scope_from_snapshot", ({}, None)),
        (LinuxAdapter, "owned_snapshot_keys", (None,)),
        (IxOSAdapter, "scoped_diff", ({}, {}, None)),
        (IxOSAdapter, "attest_owned", ({}, {}, None)),
        (IxOSAdapter, "scope_from_snapshot", ({}, None)),
        (IxOSAdapter, "owned_snapshot_keys", (None,)),
    ],
)
def test_drivers_without_the_method_refuse_it(adapter, method, args) -> None:
    with pytest.raises(NotSupportedByDriver) as exc:
        getattr(adapter(), method)(*args)
    assert exc.value.method == method


# --------------------------------------------------------------------------
# Destroy's round-trip check: the driver's diff, no default
# --------------------------------------------------------------------------


def _work(kind: str, adapter: Any, desired: NodeDesiredState) -> _NodeWork:
    node = DeployedNode(
        name="sw1",
        role=NodeRole.LEAF,
        tier=1,
        profile="p",
        kind=kind,
        nos_version="1",
        fabric_ip=None,
        control_address="192.0.2.1",
        interfaces=[
            DeployedInterface(name="eth1", ip=None, prefix_len=None, peer="x", peer_port="eth1")
        ],
        executor=ExecutorConfig.model_validate({"type": "ssh", "host": "192.0.2.1"}),
    )
    return _NodeWork(node=node, adapter=adapter, baseline={"B": {}}, desired=desired)


def test_roundtrip_check_uses_the_drivers_scoped_diff_for_any_kind(acme_registry) -> None:
    """A non-Linux kind used to get SONiC's differ silently; now its driver's."""
    adapter = MagicMock()
    adapter.fetch_config_snapshot.return_value = {"P": {}}
    adapter.scoped_diff.return_value = (["acme|owned: before=1 after=2"], ["acme|other"])
    desired = NodeDesiredState(node="sw1", kind="acme")
    run = _DestroyRun(force=False)
    executor = MagicMock()

    PhysicalPlatformDeployer._roundtrip_check(executor, _work("acme", adapter, desired), run)

    adapter.scoped_diff.assert_called_once_with({"B": {}}, {"P": {}}, desired)
    assert run.roundtrip_failures == ["sw1: acme|owned: before=1 after=2"]


def test_roundtrip_check_reports_a_driver_without_a_scoped_diff() -> None:
    adapter = MagicMock()
    adapter.fetch_config_snapshot.return_value = {}
    adapter.scoped_diff.side_effect = NotSupportedByDriver("scoped_diff")
    run = _DestroyRun(force=False)

    PhysicalPlatformDeployer._roundtrip_check(
        MagicMock(), _work("acme", adapter, NodeDesiredState(node="sw1", kind="acme")), run
    )

    assert run.roundtrip_failures == [
        "sw1: round-trip verification errored: this driver does not support scoped_diff"
    ]


# --------------------------------------------------------------------------
# Strict drift resolves bundles through the driver
# --------------------------------------------------------------------------


def test_strict_drift_resolves_bundles_through_scope_from_snapshot() -> None:
    from tests.unit.infrastructure.fabric.test_drift_desired import _bundled_bound

    bound = _bundled_bound()
    bound.nodes[0] = bound.nodes[0].model_copy(update={"convergence": "strict"})
    live = {"PORT": {"Ethernet40": {"mtu": "9100"}, "Ethernet44": {"mtu": "9100"}}}
    adapter = MagicMock()
    adapter.fetch_config_snapshot.return_value = live
    adapter.scope_from_snapshot.side_effect = sonic_state.discover_desired_scope
    adapter.render_replace_config.return_value = live

    DriftChecker().verify_attestation(
        bound, {"leaf1": MagicMock()}, {"leaf1": adapter}, {"leaf1": live}
    )

    adapter.scope_from_snapshot.assert_called_once()
    snapshot, desired = adapter.scope_from_snapshot.call_args.args
    assert snapshot == live
    assert [b.members for b in desired.bundles] == [["Ethernet40", "Ethernet44"]]
    assert isinstance(desired.bundles[0], DesiredBundle)


# --------------------------------------------------------------------------
# Core reaches no SONiC attestation code directly
# --------------------------------------------------------------------------


@pytest.mark.parametrize("module", [attestation, drift_checker, physical_deployer])
def test_core_does_not_import_sonic_state_or_sonic_attest(module) -> None:
    source = Path(module.__file__).read_text()
    assert not re.search(r"\bsonic_(state|attest)\b", source)


@pytest.mark.parametrize("name", ["scoped_configdb_diff", "PORT_OWNED_FIELDS", "attest_owned"])
def test_sonic_attestation_left_the_core_module(name: str) -> None:
    assert not hasattr(attestation, name)
    assert hasattr(sonic_attest, name)


def test_physical_deployer_names_no_differ_by_kind() -> None:
    source = Path(physical_deployer.__file__).read_text()
    assert "linux_scoped_diff" not in source
    assert "scoped_configdb_diff" not in source
