"""Tests for strict deploy, convergence-aware destroy, and round-trip
verification in PhysicalPlatformDeployer.

See docs/site/contributing/design/desired-state-deploy.md (#appliers, #teardown, #readiness-gate).
Fixture style follows tests/unit/infrastructure/fabric/test_physical_deploy_modes.py.
"""

from __future__ import annotations

import base64
import json
from typing import Any, Literal
from unittest.mock import MagicMock, patch

import pytest
import structlog.testing

from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
from fabricgym._domain.fabric.desired import (
    DesiredInterface,
    DesiredVlanMember,
    LiveNodeState,
    NodeDesiredState,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.spec import L2Config
from fabricgym._infrastructure.fabric.attestation import linux_scoped_diff
from fabricgym._infrastructure.fabric.nos_adapter import MergeCommandPlan
from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer
from fabricgym._infrastructure.fabric.physical_renderer import NodeCommandPlan
from fabricgym.sonic.attest import scoped_configdb_diff
from tests.unit.infrastructure.fabric.helpers import (
    LIVE_EMPTY,
    LIVE_MATCH,
    POST_APPLY_L2,
    fake_merge_adapter,
    make_bound_l2,
    make_credential_store,
    physical_platform,
    ssh_session_opener,
    with_sonic_apply,
)

# --------------------------------------------------------------------------
# Shared fixtures
# --------------------------------------------------------------------------


def _make_bound(
    convergence: Literal["strict", "permissive"] = "permissive", kind: str = "sonic"
) -> BoundTopology:
    """Single-node source:none bound, mtu-only ownership (mirrors
    test_physical_deploy_modes.py's fixture)."""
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
        defaults={"mtu": 9000},
        credential_ref="host-cred",
        host="leaf1.test.local",
        convergence=convergence,
    )
    return BoundTopology(
        name="t", template="flat", params={}, platform="physical", nodes=[node], links=[]
    )


def _make_bound_addressed(
    convergence: Literal["strict", "permissive"] = "permissive", kind: str = "linux"
) -> BoundTopology:
    """Single-node source:none bound carrying a declared host-leaf link IP
    plus an l2 SVI gateway -- exercises `declared_addressing_from_bound`
    end-to-end through `deploy()` (not just the pure helper)."""
    node = BoundNode(
        name="leaf1",
        role=NodeRole.LEAF,
        tier=1,
        profile="p",
        kind=kind,
        nos_version="1",
        interfaces=[
            BoundInterface(
                name="eth1",
                port_index=1,
                peer="host1",
                peer_port="eth1",
                ip="192.168.3.2",
                prefix_len=24,
            ),
        ],
        defaults={},
        credential_ref="host-cred",
        host="leaf1.test.local",
        convergence=convergence,
        l2=L2Config(vlan=3, svi_ip="192.168.3.1/24", tagged=False, member_links="all"),
    )
    return BoundTopology(
        name="t", template="flat", params={}, platform="physical", nodes=[node], links=[]
    )


def _live_with_mtu(desired: NodeDesiredState, mtu: int | None) -> LiveNodeState:
    """A LiveNodeState mirroring `desired` exactly except for interface mtu."""
    return LiveNodeState(
        interfaces={
            i.name: DesiredInterface(
                name=i.name, mtu=mtu, admin_up=i.admin_up, ip=i.ip, prefix_len=i.prefix_len
            )
            for i in desired.interfaces
        },
        vlans=list(desired.vlans),
        vlan_members=list(desired.vlan_members),
        svis=list(desired.svis),
        qos_live={},
    )


def _fake_adapter(
    *,
    live_mtu_sequence: list[int | None],
    baseline: dict | None = None,
    snapshot_sequence: list[dict[str, Any]] | None = None,
) -> MagicMock:
    """A MagicMock adapter whose discover_desired_scope returns a LiveNodeState
    with the given mtu on each successive call, mirroring `desired` on every
    other field so only mtu can diverge. `snapshot_sequence`, when given,
    scripts each successive `fetch_config_snapshot` return value (pass-1
    capture, post-apply attestation, post-reload re-attestation)."""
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
    if snapshot_sequence is not None:
        snaps = iter(snapshot_sequence)
        adapter.fetch_config_snapshot.side_effect = lambda executor: next(snaps)
    else:
        adapter.fetch_config_snapshot.return_value = (
            baseline if baseline is not None else {"cfg": {"v": "1"}}
        )
    calls = iter(live_mtu_sequence)

    def _discover(executor: object, desired: NodeDesiredState) -> LiveNodeState:
        return _live_with_mtu(desired, next(calls))

    adapter.discover_desired_scope.side_effect = _discover
    return with_sonic_apply(adapter)


# --------------------------------------------------------------------------
# Deploy populates DeclaredAddressing (source:none)
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestDeployPopulatesDeclaredAddressing:
    """End-to-end through `deploy()` (not the pure `declared_addressing_from_bound`
    helper): the physical deployer must stamp the deployed topology's
    `addressing` block with the declared link IP and SVI gateway carried on
    the bound topology, on a source:none platform."""

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_deploy_stamps_link_and_svi_addressing(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()

        # Live mirrors desired exactly (via _live_with_mtu) -- an idempotent
        # merge deploy needs no plan_merge_commands mocking.
        adapter = _fake_adapter(live_mtu_sequence=[None])
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(_make_bound_addressed())

        assert deployed.addressing is not None
        link = deployed.addressing.link_for("leaf1", "eth1")
        assert link is not None
        assert link.ip == "192.168.3.2"
        assert link.prefix_len == 24
        assert deployed.addressing.svis[0].ip == "192.168.3.1"


# --------------------------------------------------------------------------
# Strict deploy: attestation fallback contract (docs/site/contributing/design/desired-state-deploy.md#attestation)
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestReplaceSonicDeploy:
    """Strict SONiC nodes converge incrementally like everyone else; the
    config reload is ONLY the fallback when full-file attestation finds the
    switch differing from the rendered target -- and what gets reloaded is
    the rendered target, never the raw desired state."""

    _TARGET: dict[str, Any] = {
        "PORT": {"eth1": {"mtu": "9000", "admin_status": "up"}},
        "SNMP": {"cfg": {"x": "1"}},
    }
    _CAPTURE: dict[str, Any] = {
        "PORT": {"eth1": {"mtu": "1500", "admin_status": "up"}},
        "SNMP": {"cfg": {"x": "1"}},
    }
    # Push landed (mtu now 9000) but an out-of-scope table appeared that the
    # rendered target doesn't carry -- full attestation must catch it.
    _POST_APPLY_DRIFTED: dict[str, Any] = {
        "PORT": {"eth1": {"mtu": "9000", "admin_status": "up"}},
        "SNMP": {"cfg": {"x": "1"}},
        "ACL_TABLE": {"JUNK": {"policy_desc": "unrelated"}},
    }

    @patch("fabricgym._infrastructure.fabric.physical_deployer.await_node_ready")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_clean_converge_does_not_reload(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_await_ready: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        # Live converges via the planner; post-apply snapshot == target.
        adapter = _fake_adapter(
            live_mtu_sequence=[1500], snapshot_sequence=[self._CAPTURE, self._TARGET]
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            pre_commands=[], commands=["sudo config interface mtu eth1 9000"], native=None
        )
        adapter.render_replace_config.return_value = self._TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployer.deploy(_make_bound(convergence="strict", kind="sonic"))

        pushed = [cmd for call in mock_exec.execute_batch.call_args_list for cmd in call.args[0]]
        assert "config reload -y" not in pushed
        mock_await_ready.assert_not_called()

    @patch("fabricgym._infrastructure.fabric.physical_deployer.PhysicalRenderer")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.await_node_ready")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_attestation_failure_reloads_rendered_target_then_reattests(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_await_ready: MagicMock,
        mock_renderer_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        events: list[str] = []

        def _batch_side_effect(cmds: list[str]) -> bool:
            if any(c == "config reload -y" for c in cmds):
                events.append("reload")
            if any("routing-marker" in c for c in cmds):
                events.append("routing")
            return True

        mock_exec.execute_batch.side_effect = _batch_side_effect
        mock_executor_cls.return_value = mock_exec

        def _ready_side_effect(
            executor: object, adapter: object, desired: NodeDesiredState
        ) -> float:
            events.append("ready")
            return 12.3

        mock_await_ready.side_effect = _ready_side_effect

        # Post-apply snapshot carries out-of-scope drift -> fallback reload
        # of the rendered target; the post-reload snapshot matches.
        adapter = _fake_adapter(
            live_mtu_sequence=[1500],
            snapshot_sequence=[self._CAPTURE, self._POST_APPLY_DRIFTED, self._TARGET],
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            pre_commands=[], commands=["sudo config interface mtu eth1 9000"], native=None
        )
        adapter.render_replace_config.return_value = self._TARGET
        mock_get_adapter.return_value = adapter

        mock_renderer_cls.return_value.render_routing_only.return_value = [
            NodeCommandPlan(
                node_name="leaf1",
                credential_ref="host-cred",
                control_address="leaf1.test.local",
                commands=["routing-marker"],
                save_command=None,
            )
        ]
        mock_renderer_cls.return_value.render_host_routes_only.return_value = []

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(_make_bound(convergence="strict", kind="sonic"))

        # Ordering: fallback reload, THEN the readiness gate, THEN routing is
        # rendered/pushed (FRR is not config_db -- the reload doesn't touch
        # it -- but the box must be reachable again first).
        assert events == ["reload", "ready", "routing"]

        reload_calls = [
            call.args[0]
            for call in mock_exec.execute_batch.call_args_list
            if any(c == "config reload -y" for c in call.args[0])
        ]
        assert len(reload_calls) == 1
        cmds = reload_calls[0]
        cp_idx = next(
            i for i, c in enumerate(cmds) if c.startswith("cp") and "/etc/sonic/config_db.json" in c
        )
        reload_idx = next(i for i, c in enumerate(cmds) if c == "config reload -y")
        assert cp_idx < reload_idx

        # The reloaded document is the RENDERED TARGET (baseline (+) law),
        # not the raw baseline and not some desired-state fragment.
        write_cmd = next(c for c in cmds if "base64 -d" in c)
        encoded = write_cmd.split("echo ")[1].split(" | base64")[0]
        decoded = json.loads(base64.b64decode(encoded).decode("utf-8"))
        assert decoded == self._TARGET

        mock_await_ready.assert_called_once()
        # Post-reload re-attestation is stashed clean.
        att = deployed.platform_stash["physical"]["attestations"]["leaf1"]
        assert att["scope"] == "full" and att["diff_lines"] == []


@pytest.mark.unit
class TestLinuxStrictForcesConvergence:
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_linux_strict_is_forced_merge(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        # Live diverges (mtu=1500 vs desired 9000) on BOTH calls -- pass 1
        # and the post-apply verify are both mocked identically here since
        # what's under test is that the divergence is overwritten and
        # journaled without --force: Linux strict convergence is merge with
        # total ownership (docs/site/contributing/design/desired-state-deploy.md#appliers).
        adapter = _fake_adapter(live_mtu_sequence=[1500, 9000])
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            commands=["ip link set eth1 mtu 9000"], save=False
        )
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(_make_bound(convergence="strict", kind="linux"))

        adapter.plan_merge_commands.assert_called_once()
        mock_exec.execute_batch.assert_any_call(["ip link set eth1 mtu 9000"])

        stash = deployed.platform_stash["physical"]
        assert stash["convergence_policies"] == {"leaf1": "strict"}
        ops = stash["applied_ops"]["leaf1"]
        assert ops[0]["table"] == "interface_mtu"
        assert ops[0]["kind"] == "modify"
        assert ops[0]["before"] == "1500"
        assert ops[0]["after"] == "9000"


# --------------------------------------------------------------------------
# Destroy: strict teardown (inverse ops + attestation, reload only on mismatch)
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestDestroyStrictAttestsThenReloadsOnlyOnMismatch:
    """Strict destroy is evidence-based (docs/site/contributing/design/desired-state-deploy.md#teardown): undo exactly what
    was applied, snapshot, attest the whole file against the stashed
    pre-deploy baseline, and reload that baseline ONLY if the round trip
    didn't land. A clean round trip is zero-disruption."""

    _BASELINE: dict[str, Any] = {"VLAN": {}, "VLAN_MEMBER": {}}

    @staticmethod
    def _teardown_adapter(snapshot_sequence: list[dict[str, Any]]) -> MagicMock:
        adapter = fake_merge_adapter(
            live_sequence=[LIVE_EMPTY, LIVE_MATCH],
            snapshot_sequence=snapshot_sequence,
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan add 3", "sudo config vlan member add 3 eth1"], save=True
        )
        adapter.render_replace_config.return_value = POST_APPLY_L2
        adapter.generate_teardown_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan member del 3 eth1", "sudo config vlan del 3"], save=True
        )
        return adapter

    @patch("fabricgym._infrastructure.fabric.physical_deployer.await_node_ready")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_clean_roundtrip_no_reload(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_await_ready: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec
        mock_await_ready.return_value = 5.0

        # deploy-time capture, post-apply attestation, post-teardown snapshot
        # (== baseline: the inverse ops landed).
        adapter = self._teardown_adapter([self._BASELINE, POST_APPLY_L2, self._BASELINE])
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2(convergence="strict", kind="sonic"))

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec
        mock_await_ready.reset_mock()

        deployer.destroy(deployed)

        # Inverse ops ran...
        adapter.generate_teardown_commands.assert_called_once()
        mock_exec.execute_batch.assert_any_call(
            ["sudo config vlan member del 3 eth1", "sudo config vlan del 3"]
        )
        # ...and because the round trip attested clean, the switch was never
        # reloaded and no readiness gate was needed.
        pushed = [cmd for call in mock_exec.execute_batch.call_args_list for cmd in call.args[0]]
        assert "config reload -y" not in pushed
        mock_await_ready.assert_not_called()

    @patch("fabricgym._infrastructure.fabric.physical_deployer.await_node_ready")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_mismatch_reloads_baseline(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_await_ready: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec
        mock_await_ready.return_value = 5.0

        # The inverse ops didn't fully land -- Vlan3 survives post-teardown.
        post_bad: dict[str, Any] = {"VLAN": {"Vlan3": {"vlanid": "3"}}, "VLAN_MEMBER": {}}
        adapter = self._teardown_adapter([self._BASELINE, POST_APPLY_L2, post_bad])
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2(convergence="strict", kind="sonic"))

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec
        mock_await_ready.reset_mock()

        with structlog.testing.capture_logs() as captured:
            deployer.destroy(deployed)

        reload_calls = [
            call.args[0]
            for call in mock_exec.execute_batch.call_args_list
            if any(c == "config reload -y" for c in call.args[0])
        ]
        assert len(reload_calls) == 1
        write_cmd = next(c for c in reload_calls[0] if "base64 -d" in c)
        encoded = write_cmd.split("echo ")[1].split(" | base64")[0]
        decoded = json.loads(base64.b64decode(encoded).decode("utf-8"))
        # The pre-deploy baseline is restored, NOT the deploy-time render target.
        assert decoded == self._BASELINE
        mock_await_ready.assert_called_once()

        events = {e.get("event") for e in captured}
        assert "destroy_strict_attestation_mismatch_reloading" in events
        assert "destroy_strict_reload_recovered" in events

        # The count alone is mysterious: the surviving key must be named.
        diff_events = [e for e in captured if e.get("event") == "destroy_strict_attestation_diff"]
        assert [e["diff"] for e in diff_events] == [
            "VLAN|Vlan3: live={'vlanid': '3'} intended=None"
        ]
        assert all(e["node"] == "leaf1" for e in diff_events)
        assert all(e["log_level"] == "warning" for e in diff_events)

    @patch("fabricgym._infrastructure.fabric.physical_deployer.await_node_ready")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_untouched_node_skips_silently(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_await_ready: MagicMock,
    ) -> None:
        """An idempotent strict deploy pushes nothing, so no baseline is
        stashed for the node even though `convergence_policies` names it.
        Destroy must touch the switch zero times -- no teardown, no reload."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        # Live already matches desired -> empty diff -> no push; the capture
        # doubles as the attestation input and equals the render target.
        adapter = self._teardown_adapter([POST_APPLY_L2])
        adapter.discover_desired_scope.side_effect = lambda executor, desired: LIVE_MATCH
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2(convergence="strict", kind="sonic"))

        stash = deployed.platform_stash["physical"]
        assert stash["convergence_policies"] == {"leaf1": "strict"}
        assert "leaf1" not in stash["config_baselines"]

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec
        adapter.generate_teardown_commands.reset_mock()

        with structlog.testing.capture_logs() as captured:
            deployer.destroy(deployed)

        mock_exec.execute_batch.assert_not_called()
        adapter.generate_teardown_commands.assert_not_called()
        mock_await_ready.assert_not_called()
        assert not [e for e in captured if e.get("event") == "destroy_skip_unknown_mode"]

    @patch("fabricgym._infrastructure.fabric.physical_deployer.await_node_ready")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_strict_verification_exception_is_hard_failure(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_await_ready: MagicMock,
    ) -> None:
        """A strict verification-phase exception (e.g. SSH drops right after
        the inverse ops) must land in the final round-trip RuntimeError like
        the permissive branch's, not be swallowed into the generic per-node
        `destroy_node_failed` best-effort handler (which would let destroy
        exit 0 with the switch possibly still configured)."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        # deploy-time capture + post-apply attestation succeed; the
        # post-teardown fetch is the one that fails (side_effect below).
        adapter = self._teardown_adapter([self._BASELINE, POST_APPLY_L2])
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2(convergence="strict", kind="sonic"))

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec

        # Post-teardown snapshot fetch fails outright.
        adapter.fetch_config_snapshot.side_effect = ConnectionError("ssh dropped")

        with structlog.testing.capture_logs() as captured:
            with pytest.raises(RuntimeError) as exc_info:
                deployer.destroy(deployed)

        assert "leaf1" in str(exc_info.value)
        assert "strict round-trip verification/heal errored" in str(exc_info.value)
        # Teardown was still attempted before the failure surfaced.
        adapter.generate_teardown_commands.assert_called_once()
        mock_await_ready.assert_not_called()
        # Must not be swallowed into the generic best-effort catch-all.
        assert not any(e.get("event") == "destroy_node_failed" for e in captured)

    @patch("fabricgym._infrastructure.fabric.physical_deployer.await_node_ready")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_strict_heal_reload_exception_is_hard_failure(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_await_ready: MagicMock,
    ) -> None:
        """The heal path failing (baseline reload push errors after a
        round-trip mismatch) is worse than a mismatch alone -- the switch is
        provably NOT back at baseline. It must raise, not warn-and-exit-0."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        # The inverse ops didn't fully land -- Vlan3 survives post-teardown,
        # so destroy attempts the baseline heal reload...
        post_bad: dict[str, Any] = {"VLAN": {"Vlan3": {"vlanid": "3"}}, "VLAN_MEMBER": {}}
        adapter = self._teardown_adapter([self._BASELINE, POST_APPLY_L2, post_bad])
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2(convergence="strict", kind="sonic"))

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_await_ready.reset_mock()

        # ...and the reload push is what fails.
        def _batch_side_effect(cmds: list[str]) -> bool:
            if any(c == "config reload -y" for c in cmds):
                raise ConnectionError("ssh dropped mid-reload")
            return True

        mock_exec.execute_batch.side_effect = _batch_side_effect
        mock_executor_cls.return_value = mock_exec

        with structlog.testing.capture_logs() as captured:
            with pytest.raises(RuntimeError) as exc_info:
                deployer.destroy(deployed)

        assert "leaf1" in str(exc_info.value)
        assert "strict round-trip verification/heal errored" in str(exc_info.value)
        # The reload never completed, so no readiness gate ran.
        mock_await_ready.assert_not_called()
        # Must not be swallowed into the generic best-effort catch-all.
        assert not any(e.get("event") == "destroy_node_failed" for e in captured)


# --------------------------------------------------------------------------
# Destroy: merge-mode teardown + round-trip verification
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestDestroyMergeTeardown:
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_destroy_merge_executes_inverse_ops(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        baseline: dict[str, Any] = {"VLAN": {}, "VLAN_MEMBER": {}}
        adapter = fake_merge_adapter(
            live_sequence=[LIVE_EMPTY, LIVE_MATCH],
            # deploy-time capture, post-apply attestation, post-teardown
            snapshot_sequence=[baseline, POST_APPLY_L2, baseline],
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan add 3", "sudo config vlan member add 3 eth1"], save=True
        )
        adapter.render_replace_config.return_value = POST_APPLY_L2
        adapter.generate_teardown_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan member del 3 eth1", "sudo config vlan del 3"], save=True
        )
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2())

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec

        deployer.destroy(deployed)  # must not raise

        adapter.generate_teardown_commands.assert_called_once()
        teardown_ops, teardown_baseline = adapter.generate_teardown_commands.call_args.args
        assert [op.table for op in teardown_ops] == ["vlan", "vlan_member"]
        assert teardown_baseline == baseline
        mock_exec.execute_batch.assert_any_call(
            ["sudo config vlan member del 3 eth1", "sudo config vlan del 3"]
        )


@pytest.mark.unit
class TestRoundtripVerification:
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_roundtrip_owned_mismatch_raises(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        baseline: dict[str, Any] = {"VLAN": {}, "VLAN_MEMBER": {}}
        # Teardown "succeeded" per our bookkeeping, but the owned key is
        # still present post-teardown -- our bookkeeping was wrong.
        post_bad: dict[str, Any] = {
            "VLAN": {"Vlan3": {"vlanid": "3"}},
            "VLAN_MEMBER": {"Vlan3|eth1": {"tagging_mode": "untagged"}},
        }
        adapter = fake_merge_adapter(
            live_sequence=[LIVE_EMPTY, LIVE_MATCH],
            snapshot_sequence=[baseline, POST_APPLY_L2, post_bad],
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan add 3", "sudo config vlan member add 3 eth1"], save=True
        )
        adapter.render_replace_config.return_value = POST_APPLY_L2
        adapter.generate_teardown_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan member del 3 eth1", "sudo config vlan del 3"], save=True
        )
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2())

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec

        with pytest.raises(RuntimeError) as exc_info:
            deployer.destroy(deployed)
        assert "leaf1" in str(exc_info.value)
        assert "VLAN" in str(exc_info.value)
        # Teardown was still attempted before the failure was raised.
        adapter.generate_teardown_commands.assert_called_once()

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_roundtrip_unowned_diff_is_informational(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        baseline: dict[str, Any] = {"VLAN": {}, "VLAN_MEMBER": {}}
        # A table this desired state never touches changed underneath us --
        # another operator's legitimate change on a shared switch.
        post_drift: dict[str, Any] = {
            "VLAN": {},
            "VLAN_MEMBER": {},
            "ACL_TABLE": {"SOME_ACL": {"policy_desc": "unrelated"}},
        }
        adapter = fake_merge_adapter(
            live_sequence=[LIVE_EMPTY, LIVE_MATCH],
            snapshot_sequence=[baseline, POST_APPLY_L2, post_drift],
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan add 3", "sudo config vlan member add 3 eth1"], save=True
        )
        adapter.render_replace_config.return_value = POST_APPLY_L2
        adapter.generate_teardown_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan member del 3 eth1", "sudo config vlan del 3"], save=True
        )
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2())

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec

        deployer.destroy(deployed)  # must NOT raise

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_roundtrip_verification_exception_is_hard_failure(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        """A verification-phase exception (e.g. SSH drops right after the
        restore commands) must be treated as loudly as an owned-key mismatch
        -- it must land in the final RuntimeError, not be caught by the
        generic per-node `destroy_node_failed` best-effort handler."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        baseline: dict[str, Any] = {"VLAN": {}, "VLAN_MEMBER": {}}
        adapter = fake_merge_adapter(
            live_sequence=[LIVE_EMPTY, LIVE_MATCH],
            # deploy-time capture + post-apply attestation succeed; the
            # post-teardown fetch is the one that fails (side_effect below).
            snapshot_sequence=[baseline, POST_APPLY_L2],
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan add 3", "sudo config vlan member add 3 eth1"], save=True
        )
        adapter.render_replace_config.return_value = POST_APPLY_L2
        adapter.generate_teardown_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan member del 3 eth1", "sudo config vlan del 3"], save=True
        )
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2())

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec

        # Post-teardown snapshot fetch fails outright.
        adapter.fetch_config_snapshot.side_effect = ConnectionError("ssh dropped")

        with structlog.testing.capture_logs() as captured:
            with pytest.raises(RuntimeError) as exc_info:
                deployer.destroy(deployed)

        assert "leaf1" in str(exc_info.value)
        assert "round-trip verification errored" in str(exc_info.value)
        # Teardown was still attempted before the failure surfaced.
        adapter.generate_teardown_commands.assert_called_once()
        # Must not be swallowed into the generic best-effort catch-all.
        assert not any(e.get("event") == "destroy_node_failed" for e in captured)


# --------------------------------------------------------------------------
# Destroy: legacy/unknown-mode stashes
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestDestroySkipsUnknownMode:
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_node_absent_from_convergence_policies_warns_and_skips(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        """A node with no entry in `convergence_policies` at all (a stash produced by
        a deployer version that predates this feature) must be skipped
        loudly, not silently -- distinct from a node that IS present but has
        an empty diff, which is a legitimate silent no-op."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        baseline: dict[str, Any] = {"VLAN": {}, "VLAN_MEMBER": {}}
        adapter = fake_merge_adapter(
            live_sequence=[LIVE_EMPTY, LIVE_MATCH],
            snapshot_sequence=[baseline, POST_APPLY_L2],
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan add 3", "sudo config vlan member add 3 eth1"], save=True
        )
        adapter.render_replace_config.return_value = POST_APPLY_L2
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2())

        # Simulate a legacy stash: no `convergence_policies` entry for this node at
        # all (a DeployedTopology produced before this feature existed).
        del deployed.platform_stash["physical"]["convergence_policies"]["leaf1"]

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec

        with structlog.testing.capture_logs() as captured:
            deployer.destroy(deployed)  # must NOT raise

        skip_events = [e for e in captured if e.get("event") == "destroy_skip_unknown_mode"]
        assert len(skip_events) == 1
        assert skip_events[0]["node"] == "leaf1"
        assert skip_events[0]["log_level"] == "warning"
        adapter.generate_teardown_commands.assert_not_called()

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_pre_rename_deploy_modes_stash_still_destroys(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        """A DeployedTopology stashed before the deploy_mode -> convergence
        rename carries `deploy_modes: {node: merge|replace}`. It must still
        tear down through the migration map, not fall into the loud
        unknown-mode skip."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        baseline: dict[str, Any] = {"VLAN": {}, "VLAN_MEMBER": {}}
        adapter = fake_merge_adapter(
            live_sequence=[LIVE_EMPTY, LIVE_MATCH],
            snapshot_sequence=[baseline, POST_APPLY_L2, baseline],
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan add 3", "sudo config vlan member add 3 eth1"], save=True
        )
        adapter.render_replace_config.return_value = POST_APPLY_L2
        adapter.generate_teardown_commands.return_value = MergeCommandPlan(
            commands=["sudo config vlan member del 3 eth1", "sudo config vlan del 3"], save=True
        )
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=physical_platform(), credential_store=make_credential_store()
        )
        deployed = deployer.deploy(make_bound_l2())

        # Rewrite the stash the way a pre-rename deployer would have written it.
        stash = deployed.platform_stash["physical"]
        del stash["convergence_policies"]
        stash["deploy_modes"] = {"leaf1": "merge"}

        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec

        with structlog.testing.capture_logs() as captured:
            deployer.destroy(deployed)

        assert not [e for e in captured if e.get("event") == "destroy_skip_unknown_mode"]
        adapter.generate_teardown_commands.assert_called_once()


# --------------------------------------------------------------------------
# Pure round-trip report functions (no executors)
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestRoundtripReportPure:
    def test_owned_mismatch_and_unowned_diff_are_partitioned(self) -> None:
        desired = NodeDesiredState(
            node="sw1",
            kind="sonic",
            interfaces=[DesiredInterface(name="Ethernet0")],
            vlans=[3],
            vlan_members=[DesiredVlanMember(vlan=3, port="Ethernet0")],
        )
        baseline: dict[str, Any] = {"VLAN_MEMBER": {}, "DEVICE_METADATA": {"localhost": {"a": "1"}}}
        post: dict[str, Any] = {
            "VLAN_MEMBER": {"Vlan3|Ethernet0": {"tagging_mode": "untagged"}},
            "DEVICE_METADATA": {"localhost": {"a": "2"}},
        }
        owned_mismatches, unowned_diffs = scoped_configdb_diff(baseline, post, desired)
        assert any("VLAN_MEMBER|Vlan3|Ethernet0" in m for m in owned_mismatches)
        assert any("DEVICE_METADATA|localhost" in d for d in unowned_diffs)

    def test_linux_owned_device_mismatch_and_unowned_diff_are_partitioned(self) -> None:
        desired = NodeDesiredState(
            node="host1", kind="linux", interfaces=[DesiredInterface(name="eth1")]
        )
        baseline: dict[str, Any] = {
            "links": [{"ifname": "eth1", "flags": ["UP"]}, {"ifname": "eth9", "flags": ["UP"]}],
            "addrs": [],
            "bridge_vlan": [],
        }
        post: dict[str, Any] = {
            "links": [{"ifname": "eth1", "flags": []}, {"ifname": "eth9", "flags": ["UP"]}],
            "addrs": [],
            "bridge_vlan": [],
        }
        owned_mismatches, unowned_diffs = linux_scoped_diff(baseline, post, desired)
        assert any("links|eth1" in m for m in owned_mismatches)
        assert not unowned_diffs
