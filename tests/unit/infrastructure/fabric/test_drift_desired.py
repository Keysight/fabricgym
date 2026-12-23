"""Tests for DriftChecker.verify_desired / verify_attestation — read-only drift checks.

Fixture style follows tests/unit/infrastructure/fabric/test_physical_deploy_modes.py.
"""

from __future__ import annotations

import copy
from typing import Literal
from unittest.mock import MagicMock

import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.desired import (
    DesiredInterface,
    DesiredVlanMember,
    LiveBundle,
    LiveNodeState,
    NodeDesiredState,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.spec import L2Config
from fabricgym._infrastructure.fabric.drift_checker import DriftChecker
from tests.unit.infrastructure.fabric.helpers import with_real_attest


def _make_bound(convergence: Literal["strict", "permissive"] = "permissive") -> BoundTopology:
    """One sonic leaf with an all-member VLAN, wired to one linux host.

    Only "leaf1" gets an executor/adapter below — the host is present purely
    so the l2 generator's peer-role lookup (`member_links="all"`) has a real
    peer, matching how build_desired_states resolves BoundInterface.peer."""
    leaf = BoundNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=1,
        profile="p",
        kind="sonic",
        nos_version="1",
        interfaces=[
            BoundInterface(name="Ethernet0", port_index=1, peer="host1", peer_port="eth0"),
        ],
        credential_ref="host-cred",
        host="leaf1.test.local",
        convergence=convergence,
        l2=L2Config(vlan=3, member_links="all", tagged=False),
    )
    host = BoundNode(
        name="host1",
        role=NodeRole.HOST,
        tier=2,
        profile="hp",
        kind="linux",
        nos_version="1",
        interfaces=[
            BoundInterface(name="eth0", port_index=1, peer="leaf1", peer_port="Ethernet0"),
        ],
    )
    return BoundTopology(
        name="t",
        template="flat",
        params={},
        platform="physical",
        nodes=[leaf, host],
        links=[
            BoundLink(src_node="leaf1", src_port="Ethernet0", dst_node="host1", dst_port="eth0")
        ],
    )


def _fake_adapter(live: LiveNodeState) -> MagicMock:
    adapter = MagicMock()

    def _discover(executor: object, desired: NodeDesiredState) -> LiveNodeState:
        return live

    adapter.discover_desired_scope.side_effect = _discover
    return adapter


@pytest.mark.unit
class TestVerifyDesiredMatches:
    def test_matching_live_state_returns_no_drift(self):
        live = LiveNodeState(
            interfaces={
                "Ethernet0": DesiredInterface(name="Ethernet0", mtu=None, admin_up=True),
            },
            vlans=[3],
            vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0", tagged=False)],
            svis=[],
            qos_live={},
        )

        bound = _make_bound()
        executors = {"leaf1": MagicMock()}
        adapters = {"leaf1": _fake_adapter(live)}

        assert DriftChecker().verify_desired(bound, executors, adapters) == []


@pytest.mark.unit
class TestVerifyDesiredMissingVlanMember:
    def test_missing_vlan_member_returns_one_named_line(self):
        live = LiveNodeState(
            interfaces={
                "Ethernet0": DesiredInterface(name="Ethernet0", mtu=None, admin_up=True),
            },
            vlans=[3],
            vlan_members=[],  # missing the Ethernet0 member entirely
            svis=[],
            qos_live={},
        )

        bound = _make_bound()
        executors = {"leaf1": MagicMock()}
        adapters = {"leaf1": _fake_adapter(live)}

        drift = DriftChecker().verify_desired(bound, executors, adapters)

        assert len(drift) == 1
        assert "vlan_member 3|Ethernet0" in drift[0]
        assert drift[0].startswith("leaf1: ")
        assert "live=absent" in drift[0]


def _bundled_bound() -> BoundTopology:
    leaf = BoundNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=1,
        profile="p",
        kind="sonic",
        nos_version="1",
        defaults={"mtu": 9100},
        interfaces=[
            BoundInterface(name=n, port_index=i, peer="spine1", peer_port=f"Ethernet{i}")
            for i, n in enumerate(["Ethernet40", "Ethernet44"])
        ],
        credential_ref="host-cred",
        host="leaf1.test.local",
        l2=L2Config(vlan=3, member_links="all", tagged=False),
    )
    spine = BoundNode(
        name="spine1",
        role=NodeRole.SPINE,
        tier=2,
        profile="p",
        kind="sonic",
        nos_version="1",
        interfaces=[],
    )
    return BoundTopology(
        name="t", template="flat", params={}, platform="physical", nodes=[leaf, spine], links=[]
    )


@pytest.mark.unit
class TestVerifyDesiredBundles:
    def _live(self, name: str) -> LiveNodeState:
        return LiveNodeState(
            interfaces={
                p: DesiredInterface(name=p, mtu=9100, admin_up=True)
                for p in ("Ethernet40", "Ethernet44")
            },
            vlans=[3],
            vlan_members=[DesiredVlanMember(vlan=3, port=name, tagged=False)],
            port_bundles={"Ethernet40": name, "Ethernet44": name},
            bundles={
                name: LiveBundle(
                    fields={"mtu": "9100", "admin_status": "up"},
                    members=["Ethernet40", "Ethernet44"],
                )
            },
            bundle_names=[name],
            qos_live={},
        )

    def test_drift_uses_resolved_bundle_name(self):
        # The default name would be PortChannel40; the live bundle is PortChannel5.
        adapters = {"leaf1": _fake_adapter(self._live("PortChannel5"))}
        drift = DriftChecker().verify_desired(_bundled_bound(), {"leaf1": MagicMock()}, adapters)
        assert drift == []

    def test_missing_bundle_is_reported_under_its_default_name(self):
        live = self._live("PortChannel5").model_copy(
            update={"port_bundles": {}, "bundles": {}, "bundle_names": [], "vlan_members": []}
        )
        adapters = {"leaf1": _fake_adapter(live)}
        drift = DriftChecker().verify_desired(_bundled_bound(), {"leaf1": MagicMock()}, adapters)
        assert any("PortChannel40" in line for line in drift)


# --- verify_attestation (full-file, strict nodes only) ----------------------

# Minimal config_db anchor: PORT must carry every desired interface (the
# renderer raises otherwise), plus an unowned table (AAA) that full-file
# attestation covers but owned-scope diffing would ignore.
_BASELINE = {
    "PORT": {"Ethernet0": {"lanes": "1", "speed": "100000", "admin_status": "down"}},
    "AAA": {"authentication": {"login": "local"}},
}


def _rendered_target(bound: BoundTopology) -> dict:
    """The exact target the deploy path would render for leaf1."""
    from fabricgym._infrastructure.fabric.addressing import address_plan_from_bound
    from fabricgym._infrastructure.fabric.desired_state import build_desired_states
    from fabricgym.sonic import state as sonic_state

    desired = build_desired_states(bound, address_plan_from_bound(bound))["leaf1"]
    return sonic_state.render_replace_config(copy.deepcopy(_BASELINE), desired)


def _fake_full_adapter(live_snapshot: dict) -> MagicMock:
    from fabricgym.sonic import state as sonic_state

    adapter = MagicMock()
    adapter.fetch_config_snapshot.return_value = live_snapshot
    adapter.render_replace_config.side_effect = sonic_state.render_replace_config
    return with_real_attest(adapter)


@pytest.mark.unit
def test_strict_attestation_renders_live_bundle_name() -> None:
    bound = _bundled_bound()
    bound.nodes[0] = bound.nodes[0].model_copy(update={"convergence": "strict"})
    baseline = {
        "PORT": {
            "Ethernet40": {"mtu": "9100", "admin_status": "up"},
            "Ethernet44": {"mtu": "9100", "admin_status": "up"},
        },
        "PORTCHANNEL": {"PortChannel5": {"mtu": "9100", "admin_status": "up", "min_links": "2"}},
        "PORTCHANNEL_MEMBER": {"PortChannel5|Ethernet40": {}, "PortChannel5|Ethernet44": {}},
        "VLAN": {"Vlan3": {"vlanid": "3"}},
        "VLAN_MEMBER": {"Vlan3|PortChannel5": {"tagging_mode": "untagged"}},
    }
    lines = DriftChecker().verify_attestation(
        bound,
        {"leaf1": MagicMock()},
        {"leaf1": _fake_full_adapter(baseline)},
        {"leaf1": baseline},
    )
    assert lines == []  # not a PortChannel40 absent / PortChannel5 extra diff


@pytest.mark.unit
class TestVerifyAttestation:
    def test_reports_full_file_drift_for_strict_nodes(self):
        bound = _make_bound(convergence="strict")
        live = _rendered_target(bound)
        # Unowned table drift: invisible to owned-scope diffing, caught by full-file.
        live["AAA"] = {"authentication": {"login": "tacacs+"}}

        lines = DriftChecker().verify_attestation(
            bound,
            {"leaf1": MagicMock()},
            {"leaf1": _fake_full_adapter(live)},
            deploy_baselines={"leaf1": copy.deepcopy(_BASELINE)},
        )

        assert len(lines) == 1, lines
        assert lines[0].startswith("leaf1: ")
        assert "AAA|authentication" in lines[0]

    def test_clean_live_snapshot_returns_no_lines(self):
        bound = _make_bound(convergence="strict")
        lines = DriftChecker().verify_attestation(
            bound,
            {"leaf1": MagicMock()},
            {"leaf1": _fake_full_adapter(_rendered_target(bound))},
            deploy_baselines={"leaf1": copy.deepcopy(_BASELINE)},
        )
        assert lines == []

    def test_skips_permissive_nodes(self):
        bound = _make_bound(convergence="permissive")
        adapter = _fake_full_adapter({"AAA": {"authentication": {"login": "tacacs+"}}})

        assert (
            DriftChecker().verify_attestation(
                bound,
                {"leaf1": MagicMock()},
                {"leaf1": adapter},
                {"leaf1": copy.deepcopy(_BASELINE)},
            )
            == []
        )
        adapter.fetch_config_snapshot.assert_not_called()

    def test_skips_nodes_without_a_stashed_baseline(self):
        bound = _make_bound(convergence="strict")
        adapter = _fake_full_adapter({"AAA": {"authentication": {"login": "tacacs+"}}})

        assert (
            DriftChecker().verify_attestation(bound, {"leaf1": MagicMock()}, {"leaf1": adapter}, {})
            == []
        )
        adapter.fetch_config_snapshot.assert_not_called()

    def test_skips_nodes_without_an_executor(self):
        bound = _make_bound(convergence="strict")
        adapter = _fake_full_adapter({"AAA": {"authentication": {"login": "tacacs+"}}})

        assert (
            DriftChecker().verify_attestation(
                bound, {}, {"leaf1": adapter}, {"leaf1": copy.deepcopy(_BASELINE)}
            )
            == []
        )
        adapter.fetch_config_snapshot.assert_not_called()

    def test_is_read_only(self):
        """No push path may be touched — drift is diagnostic only."""
        bound = _make_bound(convergence="strict")
        live = _rendered_target(bound)
        live["AAA"] = {"authentication": {"login": "tacacs+"}}
        adapter = _fake_full_adapter(live)
        executor = MagicMock()

        DriftChecker().verify_attestation(
            bound,
            {"leaf1": executor},
            {"leaf1": adapter},
            {"leaf1": copy.deepcopy(_BASELINE)},
        )

        # The only adapter call that touches the switch is the snapshot fetch;
        # no command planning, no save, and nothing run through the executor
        # (the fake adapter stubs the fetch, so a live executor call here would
        # mean the checker itself is issuing commands).
        adapter.plan_merge_commands.assert_not_called()
        adapter.save_command.assert_not_called()
        adapter.generate_teardown_commands.assert_not_called()
        executor.execute.assert_not_called()
        executor.execute_single.assert_not_called()
