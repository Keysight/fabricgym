"""Tests for the desired-state deploy path in PhysicalPlatformDeployer.

See docs/site/contributing/design/desired-state-deploy.md.
Fixture style follows tests/unit/infrastructure/fabric/test_physical_deployer.py.
"""

from __future__ import annotations

import base64
import json
from typing import Literal
from unittest.mock import MagicMock, patch

import pytest
import structlog.testing

from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
from fabricgym._domain.fabric.credentials import CredentialStore, PasswordCredential
from fabricgym._domain.fabric.deployed import DeploymentState
from fabricgym._domain.fabric.desired import DesiredInterface, LiveNodeState, NodeDesiredState
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
from fabricgym._infrastructure.fabric.nos_adapter import MergeCommandPlan
from fabricgym._infrastructure.fabric.physical_deployer import (
    DeployBundlesDown,
    DeployPartialFailure,
    PhysicalPlatformDeployer,
)
from tests.platform_helpers import ROLE_DEFAULTS
from tests.unit.infrastructure.fabric.helpers import ssh_session_opener, with_sonic_apply


def _make_platform() -> PlatformMapping:
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="physical",
        addressing=AddressingConfig(source="none"),
        kind_mappings={
            "linux": KindMapping(config_method="exec", telemetry="none"),
            "sonic": KindMapping(config_method="ssh", telemetry="none"),
        },
    )


def _make_credential_store() -> CredentialStore:
    return CredentialStore({"host-cred": PasswordCredential(username="admin", password="secret")})


def _make_bound(
    convergence: Literal["strict", "permissive"] = "permissive",
    kind: str = "linux",
    routing: list[str] | None = None,
    initial_config: str | None = None,
) -> BoundTopology:
    """Single-node source:none bound. No L3 authored (validate_bound_l3 skips
    for source:none), so `mtu` (from `defaults`) is the only desired-state
    field this fixture exercises -- deliberately simple and controllable."""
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
        routing=routing,
        initial_config=initial_config,
    )
    return BoundTopology(
        name="t",
        template="flat",
        params={},
        platform="physical",
        nodes=[node],
        links=[],
    )


def _make_multi_bound(names: list[str], *, kind: str = "linux") -> BoundTopology:
    """N-node source:none merge-mode bound, same shape as `_make_bound` but
    with one node per name in `names` so tests can drive per-node behavior
    (via the shared adapter mock's ordered side_effect) independently."""
    nodes = [
        BoundNode(
            name=name,
            role=NodeRole.LEAF,
            tier=1,
            profile="p",
            kind=kind,
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer=name, peer_port="eth1"),
            ],
            defaults={"mtu": 9000},
            credential_ref="host-cred",
            host=f"{name}.test.local",
            convergence="permissive",
        )
        for name in names
    ]
    return BoundTopology(
        name="t",
        template="flat",
        params={},
        platform="physical",
        nodes=nodes,
        links=[],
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
    snapshot_sequence: list[dict] | None = None,
) -> MagicMock:
    """A MagicMock adapter whose discover_desired_scope returns a LiveNodeState
    with the given mtu on each successive call (pass-1 diff, then post-apply
    verify), mirroring `desired` on every other field so only mtu can diverge.

    `snapshot_sequence`, when given, scripts each successive
    `fetch_config_snapshot` return value (pass-1 capture, post-apply
    attestation, post-reload re-attestation); otherwise every call returns
    `baseline` (or a placeholder)."""
    adapter = MagicMock()
    adapter.open_session.side_effect = ssh_session_opener
    adapter.wrap_session.side_effect = lambda cmds: cmds
    adapter.save_command.return_value = None
    adapter.detect_version.return_value = "1"
    adapter.validate_version.return_value = []
    adapter.discover_interfaces.return_value = [{"name": "eth1"}]
    adapter.capture_interface_config.return_value = {}
    adapter.capture_global_config.return_value = {}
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


def _fake_executor() -> MagicMock:
    """MagicMock executor plus a `saw_command_containing` helper over every
    `execute_batch` call -- for reload/no-reload assertions."""
    mock_exec = MagicMock()

    def saw_command_containing(needle: str) -> bool:
        return any(
            needle in cmd for call in mock_exec.execute_batch.call_args_list for cmd in call.args[0]
        )

    mock_exec.saw_command_containing = saw_command_containing
    return mock_exec


# config_db-shaped snapshots for the SONiC attestation tests. `desired` for
# these bounds owns PORT|eth1|mtu (defaults mtu 9000) + PORT|eth1|admin_status;
# NTP is a shared, unowned table; SYSLOG_SERVER stands in for out-of-scope
# drift a full-file attestation must catch.
_SONIC_BASELINE: dict = {
    "PORT": {"eth1": {"mtu": "1500", "admin_status": "up"}},
    "NTP": {"global": {"server": "10.9.9.9"}},
}
_SONIC_TARGET: dict = {
    "PORT": {"eth1": {"mtu": "9000", "admin_status": "up"}},
    "NTP": {"global": {"server": "10.9.9.9"}},
}
_SONIC_DRIFTED: dict = {
    "PORT": {"eth1": {"mtu": "9000", "admin_status": "up"}},
    "NTP": {"global": {"server": "10.9.9.9"}},
    "SYSLOG_SERVER": {"10.8.8.8": {}},
}


@pytest.mark.unit
class TestLawOverwritesWithoutForce:
    """Design D4: the spec is unconditional law over the owned scope.
    A live value differing from desired is overwritten WITHOUT --force, and
    the prior value is journaled for teardown."""

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_differing_owned_value_applies_without_force(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        # First discover_desired_scope call (pass 1) sees the old mtu; the
        # second (post-apply verify) sees the new one, as if the push worked.
        adapter = _fake_adapter(live_mtu_sequence=[1500, 9000])
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            pre_commands=[], commands=["sudo config interface mtu eth1 9000"], native=None
        )
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_bound(), force=False)

        adapter.plan_merge_commands.assert_called_once()
        mock_exec.execute_batch.assert_any_call(["sudo config interface mtu eth1 9000"])

        ops = deployed.platform_stash["physical"]["applied_ops"]["leaf1"]
        modify = [op for op in ops if op["kind"] == "modify"]
        assert modify, "differing owned value must become a modify op, not a halt"
        assert all(op["before"] is not None for op in modify)
        assert modify[0]["table"] == "interface_mtu"
        assert modify[0]["before"] == "1500"
        assert modify[0]["after"] == "9000"

    def test_no_conflict_halt_exception_exists(self) -> None:
        import fabricgym._infrastructure.fabric.physical_deployer as pd

        assert not hasattr(pd, "DeployConflictHalt")


@pytest.mark.unit
class TestMergeEmptyDiffShortCircuit:
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_merge_empty_diff_short_circuits_and_omits_baseline_from_stash(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        """A genuinely idempotent re-deploy (live already matches desired)
        must NOT populate `config_baselines`/`applied_ops` for the untouched
        node -- otherwise Task 14's stale-deploy guard would refuse every
        subsequent idempotent re-deploy of this bound (I3). `convergence_policies`
        still carries the node regardless, so destroy can tell "genuinely
        never touched" apart from "predates this feature entirely"."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        # Live already matches desired (mtu=9000) -- idempotent re-deploy.
        adapter = _fake_adapter(live_mtu_sequence=[9000], baseline={"cfg": "already-applied"})
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_bound())

        mock_exec.execute_batch.assert_not_called()
        adapter.plan_merge_commands.assert_not_called()

        stash = deployed.platform_stash["physical"]
        assert stash["config_baselines"] == {}
        assert stash["applied_ops"] == {}
        assert stash["convergence_policies"] == {"leaf1": "permissive"}

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_second_idempotent_deploy_does_not_trip_stale_deploy_guard(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        """Regression for I3: the returned topology's stash must read as
        "nothing was touched" so `_refuse_stale_deploy` (which keys off a
        truthy `config_baselines`) does not block a second, equally
        idempotent, deploy call over the same bound."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()

        adapter = _fake_adapter(live_mtu_sequence=[9000, 9000], baseline={"cfg": "already-applied"})
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        first = deployer.deploy(_make_bound())
        second = deployer.deploy(_make_bound())

        for deployed in (first, second):
            baselines = deployed.platform_stash["physical"]["config_baselines"]
            assert not baselines  # falsy -- _refuse_stale_deploy would not block on this


@pytest.mark.unit
class TestMergeStashShape:
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_stash_carries_modes_baselines_and_ops(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()

        adapter = _fake_adapter(
            live_mtu_sequence=[1500, 9000], baseline={"cfg": "pre-deploy-snapshot"}
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            pre_commands=[], commands=["sudo config interface mtu eth1 9000"], native=None
        )
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_bound(), force=True)

        stash = deployed.platform_stash["physical"]
        assert stash["convergence_policies"] == {"leaf1": "permissive"}
        assert stash["config_baselines"] == {"leaf1": {"cfg": "pre-deploy-snapshot"}}
        assert "leaf1" in stash["applied_ops"]
        assert stash["applied_ops"]["leaf1"][0]["table"] == "interface_mtu"


@pytest.mark.unit
class TestSourceNoneNowDeploysDesiredState:
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_source_none_platform_now_deploys_l2(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()

        adapter = _fake_adapter(live_mtu_sequence=[9000])
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_bound())

        # The old source:none path never called any adapter discovery method
        # (it returned before build_node_executors' adapters were touched at
        # all). The desired-state merge path now runs unconditionally.
        assert adapter.discover_desired_scope.called
        assert deployed.platform_stash["physical"]["convergence_policies"] == {
            "leaf1": "permissive"
        }


@pytest.mark.unit
class TestIdempotentRedeploySkipsSave:
    """Regression: `save_command()` must not be invoked (SONiC: `config save
    -y`, which persists the switch's ENTIRE live runtime config, including
    any other operator's unsaved changes) when a re-deploy is a genuine
    no-op -- zero merge writes, zero routing changes."""

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_idempotent_sonic_redeploy_executes_nothing_and_does_not_save(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        # Live already matches desired (mtu=9000): idempotent re-deploy, no
        # routing configured either, so nothing at all should be pushed. The
        # rendered target mirrors the capture so attestation is clean.
        adapter = _fake_adapter(live_mtu_sequence=[9000], baseline=_SONIC_TARGET)
        adapter.render_replace_config.return_value = _SONIC_TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployer.deploy(_make_bound(kind="sonic"))

        mock_exec.execute_batch.assert_not_called()
        adapter.plan_merge_commands.assert_not_called()
        adapter.save_command.assert_not_called()


@pytest.mark.unit
class TestPostApplyVerifyFailsLoudly:
    def test_silently_failed_push_raises_partial_failure(self) -> None:
        """If the push didn't actually land (live still diverges from desired
        on the second discover_desired_scope call, post-apply), deploy must
        raise rather than report success -- a silently-failed push is fatal.
        Since the node's commands DID execute (its `plan_merge_commands`
        push happened) before the verify caught the mismatch, this is now a
        DeployPartialFailure (I2) wrapping the original RuntimeError, not a
        bare RuntimeError -- the node's `before` value must not be lost."""
        with (
            patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker") as mock_dc,
            patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter") as mock_ga,
            patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor") as mock_ex_cls,
        ):
            mock_dc.return_value.verify.return_value = {}
            mock_ex_cls.return_value = MagicMock()

            # Live still reports mtu=1500 on BOTH calls -- pass 1 (diff) and
            # the post-apply re-verify -- as if `plan_merge_commands`'s
            # commands never actually took effect on the device.
            adapter = _fake_adapter(
                live_mtu_sequence=[1500, 1500], baseline={"cfg": "pre-deploy-snapshot"}
            )
            adapter.plan_merge_commands.return_value = MergeCommandPlan(
                pre_commands=[], commands=["sudo config interface mtu eth1 9000"], native=None
            )
            mock_ga.return_value = adapter

            deployer = PhysicalPlatformDeployer(
                mapping=_make_platform(), credential_store=_make_credential_store()
            )
            with pytest.raises(DeployPartialFailure) as exc_info:
                deployer.deploy(_make_bound(), force=True)

        assert "leaf1" in str(exc_info.value)
        assert "post-apply verify failed" in str(exc_info.value)
        assert isinstance(exc_info.value.__cause__, RuntimeError)

        partial = exc_info.value.partial_topology
        assert partial.state == DeploymentState.FAILED
        stash = partial.platform_stash["physical"]
        assert stash["config_baselines"]["leaf1"] == {"cfg": "pre-deploy-snapshot"}
        assert stash["applied_ops"]["leaf1"][0]["table"] == "interface_mtu"


@pytest.mark.unit
class TestWriteOverlayPath:
    def test_overlay_write_executes_encoded_write_to_db(self) -> None:
        """`plan_merge_commands` returning a non-None overlay must actually
        reach the device: base64-encode + write the file + `sonic-cfggen -j
        ... --write-to-db`, through execute_batch/wrap_session."""
        overlay = {"BUFFER_POOL": {"ingress_lossy_pool": {"mode": "dynamic"}}}
        with (
            patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker") as mock_dc,
            patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter") as mock_ga,
            patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor") as mock_ex_cls,
        ):
            mock_dc.return_value.verify.return_value = {}
            mock_exec = MagicMock()
            mock_ex_cls.return_value = mock_exec

            adapter = _fake_adapter(live_mtu_sequence=[1500, 9000])
            adapter.plan_merge_commands.return_value = MergeCommandPlan(
                pre_commands=[], commands=[], native=overlay, save=False
            )
            # Rendered target mirrors the (unchanging) snapshot so the SONiC
            # post-apply attestation is clean -- the overlay write is what's
            # under test here.
            adapter.render_replace_config.return_value = {"cfg": {"v": "1"}}
            mock_ga.return_value = adapter

            deployer = PhysicalPlatformDeployer(
                mapping=_make_platform(), credential_store=_make_credential_store()
            )
            deployer.deploy(_make_bound(kind="sonic"), force=True)

        overlay_calls = [
            call.args[0]
            for call in mock_exec.execute_batch.call_args_list
            if any("write-to-db" in cmd for cmd in call.args[0])
        ]
        assert len(overlay_calls) == 1
        write_cmds = overlay_calls[0]
        assert write_cmds[1] == "sudo sonic-cfggen -j /tmp/fabricgym_overlay.json --write-to-db"

        encoded = write_cmds[0].split("echo ")[1].split(" | base64")[0]
        decoded = json.loads(base64.b64decode(encoded).decode("utf-8"))
        assert decoded == overlay


@pytest.mark.unit
class TestTouchedNodesOnlyStash:
    """I3: with a mix of touched and untouched merge nodes in the same
    deploy call, only the touched one's applied_ops/config_baselines reach
    the final stash. `convergence_policies` still carries both."""

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_only_touched_node_appears_in_baselines_and_ops(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        # discover_desired_scope is called in node order: pass 1 sees
        # leafA=1500 (diverges from desired 9000 -> real diff) then
        # leafB=9000 (already matches desired -> empty diff, skipped in pass
        # 2 entirely); pass 2 then applies only leafA, whose post-apply
        # verify sees 9000 (success).
        adapter = _fake_adapter(live_mtu_sequence=[1500, 9000, 9000])
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            pre_commands=[], commands=["sudo config interface mtu eth1 9000"], native=None
        )
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_multi_bound(["leafA", "leafB"]), force=True)

        stash = deployed.platform_stash["physical"]
        assert stash["convergence_policies"] == {"leafA": "permissive", "leafB": "permissive"}
        assert set(stash["config_baselines"]) == {"leafA"}
        assert set(stash["applied_ops"]) == {"leafA"}


@pytest.mark.unit
class TestHostRoutesPushedAlongsideRouting:
    """I4: physical linux-host `host_link_config` route lines (`ip route
    del/add default`) must still reach the device even though desired-state
    interface config now flows through the merge path instead of `render`.
    Peer-IP resolution correctness is covered separately at the renderer
    level (test_physical_renderer.py::TestRenderHostRoutesOnly) -- this test
    is about deploy()'s wiring: the route lines are pushed via
    execute_batch, and the non-idempotent `ip addr add` line never is."""

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_route_lines_pushed_and_ip_addr_add_dropped(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        # Idempotent merge diff (live already matches desired) so the only
        # commands pushed for this node are the host-routes ones under test.
        adapter = _fake_adapter(live_mtu_sequence=[9000], baseline={"cfg": "already-applied"})
        mock_get_adapter.return_value = adapter

        bound = _make_bound(kind="linux")
        bound.nodes[0].interface_config = {
            "eth1": [
                "ip addr add {ip}/{prefix_len} dev eth1",
                "ip route del default",
                "ip route add default via {peer_ip}",
            ],
        }

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployer.deploy(bound)

        pushed_batches = [call.args[0] for call in mock_exec.execute_batch.call_args_list]
        pushed_commands = [cmd for batch in pushed_batches for cmd in batch]

        assert "ip route del default" in pushed_commands
        assert any(cmd.startswith("ip route add default via") for cmd in pushed_commands)
        assert not any("ip addr add" in cmd for cmd in pushed_commands)


@pytest.mark.unit
class TestPartialFailurePersistsProgress:
    """I2: a mid-loop failure on one node must not discard an EARLIER node's
    already-applied applied_ops/config_baselines, nor the failing node's own
    push (its commands did land -- only its post-apply verify caught the
    mismatch). A node whose turn never came (because the loop aborted first)
    must NOT appear in the stash at all -- it was never touched. deploy()
    raises DeployPartialFailure, carrying a state=FAILED DeployedTopology
    with exactly that shape."""

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_second_node_failure_preserves_first_nodes_stash(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()

        # Pass 1 (node order leaf1, leaf2, leaf3): all three diverge
        # (live=1500 vs desired=9000). Pass 2: leaf1's post-apply verify
        # sees 9000 (success); leaf2's post-apply verify still sees 1500 (as
        # if the push didn't fully land) -- raises before leaf3 gets a turn
        # at all.
        adapter = _fake_adapter(
            live_mtu_sequence=[1500, 1500, 1500, 9000, 1500],
            baseline={"cfg": "pre-deploy-snapshot"},
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            pre_commands=[], commands=["sudo config interface mtu eth1 9000"], native=None
        )
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        with pytest.raises(DeployPartialFailure) as exc_info:
            deployer.deploy(_make_multi_bound(["leaf1", "leaf2", "leaf3"]), force=True)

        assert "leaf2" in str(exc_info.value)
        assert "post-apply verify failed" in str(exc_info.value)

        partial = exc_info.value.partial_topology
        assert partial.state == DeploymentState.FAILED
        stash = partial.platform_stash["physical"]
        assert stash["convergence_policies"] == {
            "leaf1": "permissive",
            "leaf2": "permissive",
            "leaf3": "permissive",
        }
        # leaf1 (earlier, succeeded) and leaf2 (the failing node -- its
        # commands still executed before the verify caught the mismatch)
        # both kept their stash; leaf3 (never reached) has none.
        assert set(stash["config_baselines"]) == {"leaf1", "leaf2"}
        assert set(stash["applied_ops"]) == {"leaf1", "leaf2"}
        assert stash["config_baselines"]["leaf1"] == {"cfg": "pre-deploy-snapshot"}


@pytest.mark.unit
class TestSonicPermissiveAttestation:
    """Spec 2026-07-28 workflow step 3: every SONiC deploy renders target =
    baseline (+) law and ends with export-and-diff attestation. Permissive =
    owned scope, loud failure, NEVER a config reload."""

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_deploy_stashes_owned_attestation_and_target(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = _fake_executor()

        # Pass 1 sees mtu=1500 (real diff -> push); the post-apply snapshot
        # matches the rendered target exactly.
        adapter = _fake_adapter(
            live_mtu_sequence=[1500], snapshot_sequence=[_SONIC_BASELINE, _SONIC_TARGET]
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            pre_commands=[], commands=["sudo config interface mtu eth1 9000"], native=None
        )
        adapter.render_replace_config.return_value = _SONIC_TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_bound(kind="sonic"), force=False)

        stash = deployed.platform_stash["physical"]
        att = stash["attestations"]["leaf1"]
        assert att["scope"] == "owned" and att["diff_lines"] == []
        assert "leaf1" in stash["rendered_targets"]
        assert stash["rendered_targets"]["leaf1"] == _SONIC_TARGET
        assert "leaf1" in stash["deploy_baselines"]
        assert stash["deploy_baselines"]["leaf1"] == _SONIC_BASELINE

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_owned_attestation_mismatch_fails_loudly_never_reloads(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        fake_executor = _fake_executor()
        mock_executor_cls.return_value = fake_executor

        # The planner's discovered scope claims convergence (live mtu=9000 ->
        # empty diff, nothing pushed), but the config_db snapshot still
        # carries mtu=1500 -- an owned key differing from the rendered
        # target. Permissive must fail loudly and never reach for a reload.
        adapter = _fake_adapter(live_mtu_sequence=[9000], snapshot_sequence=[_SONIC_BASELINE])
        adapter.render_replace_config.return_value = _SONIC_TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        with pytest.raises(RuntimeError, match="attestation"):
            deployer.deploy(_make_bound(kind="sonic"), force=False)
        assert not fake_executor.saw_command_containing("config reload")


@pytest.mark.unit
class TestSonicStrictFallback:
    """Strict = full-file attestation; config reload of the rendered target
    ONLY as attestation fallback, readiness-gated, then re-attested."""

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_clean_incremental_converge_does_not_reload(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        fake_executor = _fake_executor()
        mock_executor_cls.return_value = fake_executor

        # Live state converges via the planner; the post-apply snapshot
        # equals the rendered target, so no fallback fires.
        adapter = _fake_adapter(
            live_mtu_sequence=[1500], snapshot_sequence=[_SONIC_BASELINE, _SONIC_TARGET]
        )
        adapter.plan_merge_commands.return_value = MergeCommandPlan(
            pre_commands=[], commands=["sudo config interface mtu eth1 9000"], native=None
        )
        adapter.render_replace_config.return_value = _SONIC_TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_bound(convergence="strict", kind="sonic"), force=False)

        assert not fake_executor.saw_command_containing("config reload")
        assert deployed.platform_stash["physical"]["attestations"]["leaf1"]["scope"] == "full"

    @patch("fabricgym._infrastructure.fabric.physical_deployer.await_node_ready")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_full_attestation_failure_triggers_target_reload_then_reattests(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_await_ready: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        fake_executor = _fake_executor()
        mock_executor_cls.return_value = fake_executor
        mock_await_ready.return_value = 3.0

        # Owned scope already converged (empty diff, nothing pushed) but the
        # capture has an out-of-scope table (SYSLOG_SERVER) differing from
        # the target; the snapshot AFTER the reload matches the target.
        adapter = _fake_adapter(
            live_mtu_sequence=[9000], snapshot_sequence=[_SONIC_DRIFTED, _SONIC_TARGET]
        )
        adapter.render_replace_config.return_value = _SONIC_TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        with structlog.testing.capture_logs() as captured:
            deployed = deployer.deploy(_make_bound(convergence="strict", kind="sonic"), force=False)

        assert fake_executor.saw_command_containing("config reload")
        mock_await_ready.assert_called_once()
        assert deployed.platform_stash["physical"]["attestations"]["leaf1"]["diff_lines"] == []

        # The stash only records the (clean) post-reload re-attestation, so the
        # triggering diff must be in the log or the cause is unrecoverable.
        diff_events = [e for e in captured if e.get("event") == "strict_attestation_diff"]
        assert [e["diff"] for e in diff_events] == ["SYSLOG_SERVER|10.8.8.8: live={} intended=None"]
        assert all(e["node"] == "leaf1" for e in diff_events)
        assert all(e["log_level"] == "warning" for e in diff_events)

    @patch("fabricgym._infrastructure.fabric.physical_deployer.await_node_ready")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_reattestation_failure_after_reload_raises(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_await_ready: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = _fake_executor()
        mock_await_ready.return_value = 3.0

        # Both the post-apply and the post-reload snapshots mismatch the
        # target. The fallback reload already touched the node, so the
        # RuntimeError arrives wrapped in DeployPartialFailure (the baseline
        # must survive for destroy) -- match against the cause's message.
        adapter = _fake_adapter(
            live_mtu_sequence=[9000], snapshot_sequence=[_SONIC_DRIFTED, _SONIC_DRIFTED]
        )
        adapter.render_replace_config.return_value = _SONIC_TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        with pytest.raises(DeployPartialFailure, match="after config reload") as exc_info:
            deployer.deploy(_make_bound(convergence="strict", kind="sonic"), force=False)

        assert isinstance(exc_info.value.__cause__, RuntimeError)
        partial_stash = exc_info.value.partial_topology.platform_stash["physical"]
        assert partial_stash["config_baselines"]["leaf1"] == _SONIC_DRIFTED

    @patch("fabricgym._infrastructure.fabric.physical_deployer.await_node_ready")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.probe_all")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_strict_out_of_scope_drift_defeats_global_short_circuit(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
        mock_await_ready: MagicMock,
    ) -> None:
        """On a source:adopt platform with an empty L3 diff AND an empty
        owned diff, the deploy used to short-circuit outright. A strict
        node's pass-1 attestation finding out-of-scope drift must defeat
        that short-circuit and fall through to the fallback reload."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        fake_executor = _fake_executor()
        mock_executor_cls.return_value = fake_executor
        mock_await_ready.return_value = 3.0

        adopt_platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="physical",
            addressing=AddressingConfig(source="adopt"),
            kind_mappings={"sonic": KindMapping(config_method="ssh", telemetry="none")},
        )
        node = BoundNode(
            name="leaf1",
            role=NodeRole.LEAF,
            tier=1,
            profile="p",
            kind="sonic",
            nos_version="1",
            interfaces=[
                BoundInterface(
                    name="eth1",
                    port_index=1,
                    peer="leaf1",
                    peer_port="eth1",
                    ip="10.0.0.0",
                    prefix_len=31,
                ),
            ],
            defaults={"mtu": 9000},
            credential_ref="host-cred",
            host="leaf1.test.local",
            convergence="strict",
        )
        bound = BoundTopology(
            name="t", template="flat", params={}, platform="physical", nodes=[node], links=[]
        )
        # probe_all returns the bound itself -> adopt diff is empty.
        mock_probe_all.return_value = bound

        # Live mirrors desired exactly -> owned diff empty too. Only the
        # pass-1 capture's unowned SYSLOG_SERVER table diverges from target.
        adapter = _fake_adapter(
            live_mtu_sequence=[9000], snapshot_sequence=[_SONIC_DRIFTED, _SONIC_TARGET]
        )
        adapter.render_replace_config.return_value = _SONIC_TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=adopt_platform, credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(bound, force=False)

        # Must NOT have short-circuited: the fallback reload ran and the
        # post-reload re-attestation is stashed clean.
        assert fake_executor.saw_command_containing("config reload")
        assert deployed.platform_stash["physical"]["attestations"]["leaf1"]["diff_lines"] == []


@pytest.mark.unit
class TestFrozenDeployBaseline:
    """`deploy_baselines` freeze at first capture and persist across
    re-deploys; --rebless-baseline re-captures."""

    _PRIOR: dict = {
        "PORT": {"eth1": {"mtu": "9000", "admin_status": "up"}},
        "AAA": {"authentication": {"login": "tacacs+"}},
    }

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_prior_baseline_is_reused(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = _fake_executor()

        # Fresh capture == rendered target (attestation clean, no reload);
        # the prior stash's baseline differs from the capture (AAA table).
        adapter = _fake_adapter(live_mtu_sequence=[9000], snapshot_sequence=[_SONIC_TARGET])
        adapter.render_replace_config.return_value = _SONIC_TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(
            _make_bound(convergence="strict", kind="sonic"),
            prior_baselines={"leaf1": self._PRIOR},
        )

        assert deployed.platform_stash["physical"]["deploy_baselines"]["leaf1"] == self._PRIOR
        # The target was rendered from the frozen prior baseline, not the capture.
        assert adapter.render_replace_config.call_args.args[0] == self._PRIOR

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_rebless_recaptures(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = _fake_executor()

        adapter = _fake_adapter(live_mtu_sequence=[9000], snapshot_sequence=[_SONIC_TARGET])
        adapter.render_replace_config.return_value = _SONIC_TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(
            _make_bound(convergence="strict", kind="sonic"),
            prior_baselines={"leaf1": self._PRIOR},
            rebless_baseline=True,
        )

        stash = deployed.platform_stash["physical"]
        assert stash["deploy_baselines"]["leaf1"] != self._PRIOR
        assert stash["deploy_baselines"]["leaf1"] == _SONIC_TARGET
        assert adapter.render_replace_config.call_args.args[0] == _SONIC_TARGET


def _render_file_plus_law(baseline: dict, desired: object) -> dict:
    """Stand-in for the real SONiC `render_replace_config`: the baseline with
    the owned law overlaid (PORT mtu from `defaults`, plus a spec VLAN), so
    the recorded baseline's provenance is observable in the result."""
    merged = {k: dict(v) for k, v in baseline.items()}
    merged["PORT"] = {"eth1": {"mtu": "9000", "admin_status": "up"}}
    merged["VLAN"] = {"Vlan3": {"vlanid": "3"}}
    return merged


@pytest.mark.unit
class TestInitialConfigBaseline:
    """Spec 2026-07-28 `initial_config:` — a user-supplied first-deploy
    baseline. Resolution order: prior deploy stash (unless --rebless-baseline)
    > the supplied file (first deploy only) > fresh capture."""

    _SUPPLIED: dict = {
        "AAA": {"authentication": {"login": "tacacs+"}},
        "PORT": {"eth1": {"mtu": "1500", "admin_status": "up"}},
    }
    _PRIOR: dict = {
        "NTP": {"global": {"server": "10.9.9.9"}},
        "PORT": {"eth1": {"mtu": "9000", "admin_status": "up"}},
    }
    # The live switch: owned scope already converged, no trace of the file.
    _CAPTURE: dict = {"PORT": {"eth1": {"mtu": "9000", "admin_status": "up"}}}

    @staticmethod
    def _write(tmp_path, supplied: dict) -> str:
        cfg = tmp_path / "golden.json"
        cfg.write_text(json.dumps(supplied))
        return str(cfg)

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_strict_first_deploy_uses_supplied_file(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        tmp_path,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        fake_executor = _fake_executor()
        mock_executor_cls.return_value = fake_executor

        target = _render_file_plus_law(self._SUPPLIED, None)
        # Owned scope converged and the capture already equals target, so
        # attestation is clean -- the file's role as the render anchor is
        # what's under test, not the fallback reload.
        adapter = _fake_adapter(live_mtu_sequence=[9000], snapshot_sequence=[target])
        adapter.render_replace_config.side_effect = _render_file_plus_law
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(
            _make_bound(
                convergence="strict",
                kind="sonic",
                initial_config=self._write(tmp_path, self._SUPPLIED),
            ),
            force=False,
        )

        stash = deployed.platform_stash["physical"]
        assert stash["deploy_baselines"]["leaf1"] == self._SUPPLIED
        # The target was rendered from the file, not the switch's own config.
        assert adapter.render_replace_config.call_args.args[0] == self._SUPPLIED

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_prior_stash_beats_initial_config(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        tmp_path,
    ) -> None:
        """`initial_config` is a FIRST-deploy seed: once a deploy stash exists
        the frozen anchor wins, or every re-deploy would thaw back to the file."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = _fake_executor()

        target = _render_file_plus_law(self._PRIOR, None)
        adapter = _fake_adapter(live_mtu_sequence=[9000], snapshot_sequence=[target])
        adapter.render_replace_config.side_effect = _render_file_plus_law
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(
            _make_bound(
                convergence="strict",
                kind="sonic",
                initial_config=self._write(tmp_path, self._SUPPLIED),
            ),
            prior_baselines={"leaf1": self._PRIOR},
        )

        assert deployed.platform_stash["physical"]["deploy_baselines"]["leaf1"] == self._PRIOR
        assert adapter.render_replace_config.call_args.args[0] == self._PRIOR

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_rebless_recaptures_over_initial_config(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        tmp_path,
    ) -> None:
        """--rebless-baseline means "the switch is right now": it discards the
        prior anchor AND ignores the supplied file (which only ever seeds a
        first deploy) in favour of a fresh capture."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = _fake_executor()

        target = _render_file_plus_law(self._CAPTURE, None)
        adapter = _fake_adapter(live_mtu_sequence=[9000], snapshot_sequence=[target])
        adapter.render_replace_config.side_effect = _render_file_plus_law
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(
            _make_bound(
                convergence="strict",
                kind="sonic",
                initial_config=self._write(tmp_path, self._SUPPLIED),
            ),
            prior_baselines={"leaf1": self._PRIOR},
            rebless_baseline=True,
        )

        stash = deployed.platform_stash["physical"]
        assert stash["deploy_baselines"]["leaf1"] == target  # the fresh capture
        assert "AAA" not in stash["deploy_baselines"]["leaf1"]

    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_permissive_initial_config_records_file_plus_law_no_reload(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        tmp_path,
    ) -> None:
        """Permissive + initial_config (CLI already warned + confirmed): the
        recorded baseline is file ⊕ law, and NOTHING is applied or reloaded --
        the node is otherwise an ordinary permissive node."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        fake_executor = _fake_executor()
        mock_executor_cls.return_value = fake_executor

        # The live switch has never seen the file (no AAA, no Vlan3): owned
        # scope matches, so permissive attestation passes with the file's
        # remainder reported informationally only.
        adapter = _fake_adapter(live_mtu_sequence=[9000], snapshot_sequence=[self._CAPTURE])
        adapter.render_replace_config.side_effect = _render_file_plus_law
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(
            _make_bound(
                convergence="permissive",
                kind="sonic",
                initial_config=self._write(tmp_path, self._SUPPLIED),
            ),
            force=False,
        )

        recorded = deployed.platform_stash["physical"]["deploy_baselines"]["leaf1"]
        assert recorded["AAA"] == self._SUPPLIED["AAA"]  # file remainder kept
        assert "Vlan3" in recorded.get("VLAN", {})  # law overlaid
        assert not fake_executor.saw_command_containing("config reload")
        assert not fake_executor.saw_command_containing("config_db.json")
        adapter.plan_merge_commands.assert_not_called()


@pytest.mark.unit
class TestShortCircuitStashPersistence:
    """The global no-op short-circuit must still stamp the pass-1 stash:
    the CLI unconditionally overwrites the deployed YAML, so a return
    without extra_stash would erase `deploy_baselines` (the frozen render
    anchor) and the NEXT deploy would re-capture -- freezing whatever
    drifted in the interim, exactly what the frozen baseline prevents."""

    _PRIOR: dict = {
        "PORT": {"eth1": {"mtu": "9000", "admin_status": "up"}},
        "AAA": {"authentication": {"login": "tacacs+"}},
    }

    @patch("fabricgym._infrastructure.fabric.physical_deployer.probe_all")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_short_circuit_re_stamps_frozen_baseline(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
    ) -> None:
        """Fully converged adopt-platform re-deploy: empty adopt diff, empty
        owned diff, clean strict pass-1 attestation. Nothing is pushed, yet
        the returned stash must carry the prior frozen baseline (the freeze
        survives the no-op) with `config_baselines`/`applied_ops` empty so
        destroy still treats every node as untouched."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        fake_executor = _fake_executor()
        mock_executor_cls.return_value = fake_executor

        adopt_platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="physical",
            addressing=AddressingConfig(source="adopt"),
            kind_mappings={"sonic": KindMapping(config_method="ssh", telemetry="none")},
        )
        node = BoundNode(
            name="leaf1",
            role=NodeRole.LEAF,
            tier=1,
            profile="p",
            kind="sonic",
            nos_version="1",
            interfaces=[
                BoundInterface(
                    name="eth1",
                    port_index=1,
                    peer="leaf1",
                    peer_port="eth1",
                    ip="10.0.0.0",
                    prefix_len=31,
                ),
            ],
            defaults={"mtu": 9000},
            credential_ref="host-cred",
            host="leaf1.test.local",
            convergence="strict",
        )
        bound = BoundTopology(
            name="t", template="flat", params={}, platform="physical", nodes=[node], links=[]
        )
        # probe_all returns the bound itself -> adopt diff is empty.
        mock_probe_all.return_value = bound

        # Live mirrors desired (owned diff empty); the single pass-1 capture
        # equals the rendered target (strict pass-1 attestation clean). The
        # target renders from the PRIOR frozen baseline, not the capture.
        adapter = _fake_adapter(live_mtu_sequence=[9000], snapshot_sequence=[_SONIC_TARGET])
        adapter.render_replace_config.return_value = _SONIC_TARGET
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=adopt_platform, credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(bound, force=True, prior_baselines={"leaf1": self._PRIOR})

        # Short-circuit fired: nothing was pushed to the node.
        assert not fake_executor.saw_command_containing("config reload")
        adapter.plan_merge_commands.assert_not_called()

        stash = deployed.platform_stash["physical"]
        # THE point: the frozen render anchor survives the no-op re-deploy.
        assert stash["deploy_baselines"]["leaf1"] == self._PRIOR
        assert adapter.render_replace_config.call_args.args[0] == self._PRIOR
        # Nothing was touched -- destroy must see every node as untouched.
        assert stash["config_baselines"] == {}
        assert stash["applied_ops"] == {}
        # Pass-1 evidence carried along: strict full attestation + policies.
        assert stash["attestations"]["leaf1"]["scope"] == "full"
        assert stash["convergence_policies"] == {"leaf1": "strict"}
        assert stash["rendered_targets"]["leaf1"] == _SONIC_TARGET
        assert "leaf1" in stash["desired_states"]
        assert deployed.state is DeploymentState.DEPLOYED


# --- Failed-batch journal ----------------------------------------------------

# A bundle deploy on one leaf: Ethernet0 carried a router interface and an
# untagged Vlan7 membership; PortChannel5 is created with Ethernet0/Ethernet4
# and joins Vlan3 untagged -- which SONiC refuses when the bundle already has
# another untagged VLAN (the spec's loud-failure case).
_FAILING_BUNDLE_OPS = [
    {
        "kind": "delete",
        "table": "router_interface",
        "key": "Ethernet0",
        "before": '{"cidrs": ["10.0.0.1/31"], "fields": {}}',
        "after": "absent",
    },
    {
        "kind": "delete",
        "table": "vlan_member",
        "key": "7|Ethernet0",
        "before": "untagged",
        "after": "absent",
    },
    {
        "kind": "create",
        "table": "bundle",
        "key": "PortChannel5",
        "after": '{"mtu": "9100", "admin_status": "up"}',
    },
    {
        "kind": "modify",
        "table": "interface_mtu",
        "key": "Ethernet0",
        "before": "1500",
        "after": "9100",
    },
    {
        "kind": "create",
        "table": "bundle_member",
        "key": "PortChannel5|Ethernet0",
        "after": "present",
    },
    {
        "kind": "create",
        "table": "bundle_member",
        "key": "PortChannel5|Ethernet4",
        "after": "present",
    },
    {"kind": "create", "table": "vlan_member", "key": "3|PortChannel5", "after": "untagged"},
]


@pytest.mark.unit
@patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
@patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
@patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
def test_failed_batch_journals_every_op_and_teardown_undoes_what_ran(
    mock_executor_cls: MagicMock,
    mock_get_adapter: MagicMock,
    mock_drift_checker_cls: MagicMock,
) -> None:
    """The executor cannot say how far a batch got, so a failed push
    journals every op of the plan -- the creates and modifies that ran before
    the refusal included -- and every undo is guarded, so teardown undoes
    exactly what happened and skips what never ran."""
    from fabricgym._domain.fabric.desired import MergeOp, StateDiff
    from fabricgym.sonic import state as sonic_state

    mock_drift_checker_cls.return_value.verify.return_value = {}
    executor = MagicMock()
    executor.execute_batch.side_effect = RuntimeError(
        "sudo config vlan member add -u 3 PortChannel5 failed"
    )
    mock_executor_cls.return_value = executor
    adapter = _fake_adapter(live_mtu_sequence=[1500], baseline={"cfg": "pre"})
    adapter.plan_merge_commands.return_value = MergeCommandPlan(
        pre_commands=[], commands=["sudo config vlan member add -u 3 PortChannel5"], native=None
    )
    mock_get_adapter.return_value = adapter
    diff = StateDiff(ops=[MergeOp.model_validate(op) for op in _FAILING_BUNDLE_OPS])

    deployer = PhysicalPlatformDeployer(
        mapping=_make_platform(), credential_store=_make_credential_store()
    )
    with (
        patch(
            "fabricgym._infrastructure.fabric.physical_deployer.compute_state_diff",
            return_value=diff,
        ),
        pytest.raises(DeployPartialFailure) as exc_info,
    ):
        deployer.deploy(_make_bound(), force=False)

    stash = exc_info.value.partial_topology.platform_stash["physical"]
    assert stash["applied_ops"] == {"leaf1": [op.model_dump() for op in diff.ops]}
    assert stash["config_baselines"]["leaf1"] == {"cfg": "pre"}

    journal = [MergeOp.model_validate(op) for op in stash["applied_ops"]["leaf1"]]
    teardown = sonic_state.generate_teardown_commands(journal, baseline={})
    assert teardown.commands == [
        # The VLAN (reused, so never deleted) has its MACs flushed first.
        sonic_state.vlan_fdb_flush_command("3"),
        # The refused membership never landed: its undo is skipped.
        "sonic-db-cli CONFIG_DB EXISTS 'VLAN_MEMBER|Vlan3|PortChannel5' | grep -qx 0"
        " || sudo config vlan member del 3 PortChannel5",
        # Members that joined leave; any that never joined are skipped.
        "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel5|Ethernet4' | grep -qx 0"
        " || sudo config portchannel member del PortChannel5 Ethernet4",
        "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL_MEMBER|PortChannel5|Ethernet0' | grep -qx 0"
        " || sudo config portchannel member del PortChannel5 Ethernet0",
        # The member port's MTU back (only if it changed), now it is free.
        "sonic-db-cli CONFIG_DB HGET 'PORT|Ethernet0' mtu | grep -qx 1500"
        " || sudo config interface mtu Ethernet0 1500",
        # The created bundle goes.
        "sonic-db-cli CONFIG_DB EXISTS 'PORTCHANNEL|PortChannel5' | grep -qx 0"
        " || sudo config portchannel del PortChannel5",
        # Only then the port's own VLAN membership and router interface.
        "sonic-db-cli CONFIG_DB EXISTS 'VLAN_MEMBER|Vlan7|Ethernet0' | grep -qx 1"
        " || sudo config vlan member add -u 7 Ethernet0",
        "sonic-db-cli CONFIG_DB HSET 'INTERFACE|Ethernet0' NULL NULL",
        "sudo config interface ip add Ethernet0 10.0.0.1/31 || true",
    ]


# --- Bundles: resolved names and the LACP check ------------------------------


def _bundle_desired(node: str) -> NodeDesiredState:
    from fabricgym._domain.fabric.desired import DesiredBundle, DesiredVlanMember

    return NodeDesiredState(
        node=node,
        kind="sonic",
        interfaces=[
            DesiredInterface(name="Ethernet0", mtu=9100),
            DesiredInterface(name="Ethernet4", mtu=9100),
        ],
        vlans=[3],
        vlan_members=[DesiredVlanMember(vlan=3, port="PortChannel0")],
        bundles=[DesiredBundle(name="PortChannel0", members=["Ethernet0", "Ethernet4"])],
    )


class _FakeClock:
    """Injected clock + sleep: sleeping advances time, nothing really waits."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _bundle_deploy(
    names: list[str],
    *,
    live: LiveNodeState | None = None,
    diff_ops: list[dict] | None = None,
    bundle_problems: object = None,
    lacp_timeout_s: float = 60.0,
    desired_states: dict[str, NodeDesiredState] | None = None,
    adopt: bool = False,
) -> tuple[PhysicalPlatformDeployer, MagicMock, MagicMock, _FakeClock, list[str]]:
    """Wire a SONiC multi-node deploy whose desired states carry one bundle
    each. `events` records every push and every LACP poll, in order.
    `adopt`: a source:adopt platform whose probe finds the bound unchanged,
    so an empty diff takes the global no-op short circuit."""
    from fabricgym._domain.fabric.desired import MergeOp, StateDiff

    events: list[str] = []
    executor = _fake_executor()

    def _push(cmds: list[str], *args: object, **kwargs: object) -> bool:
        events.append("push")
        return True

    executor.execute_batch.side_effect = _push
    adapter = _fake_adapter(live_mtu_sequence=[], baseline=_SONIC_TARGET)
    adapter.discover_desired_scope.side_effect = lambda ex, desired: live or LiveNodeState()
    adapter.render_replace_config.return_value = _SONIC_TARGET
    adapter.plan_merge_commands.return_value = MergeCommandPlan(
        pre_commands=[], commands=["sudo config portchannel add PortChannel0"], native=None
    )

    def _problems(ex: object, bundles: dict[str, list[str]]) -> list[str]:
        events.append("lacp")
        if callable(bundle_problems):
            return bundle_problems(events)  # type: ignore[no-any-return]
        return []

    adapter.bundle_problems.side_effect = _problems
    clock = _FakeClock()
    mapping = (
        PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="physical",
            addressing=AddressingConfig(source="adopt"),
            kind_mappings={"sonic": KindMapping(config_method="ssh", telemetry="none")},
        )
        if adopt
        else _make_platform()
    )
    deployer = PhysicalPlatformDeployer(
        mapping=mapping,
        credential_store=_make_credential_store(),
        lacp_timeout_s=lacp_timeout_s,
        sleep=clock.sleep,
        clock=clock.clock,
    )
    diff = StateDiff(ops=[MergeOp.model_validate(op) for op in (diff_ops or [])])
    deployer._test_patches = [  # type: ignore[attr-defined]
        patch(
            "fabricgym._infrastructure.fabric.physical_deployer.build_desired_states",
            return_value=desired_states or {n: _bundle_desired(n) for n in names},
        ),
        patch(
            "fabricgym._infrastructure.fabric.physical_deployer.compute_state_diff",
            return_value=diff,
        ),
        patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker"),
        patch(
            "fabricgym._infrastructure.fabric.physical_deployer.get_adapter",
            return_value=adapter,
        ),
        patch(
            "fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor",
            return_value=executor,
        ),
    ]
    if adopt:
        deployer._test_patches.append(  # type: ignore[attr-defined]
            patch("fabricgym._infrastructure.fabric.physical_deployer.probe_all")
        )
    return deployer, adapter, executor, clock, events


def _run(deployer: PhysicalPlatformDeployer, names: list[str]) -> object:
    from contextlib import ExitStack

    bound = _make_multi_bound(names, kind="sonic")
    if any(p.attribute == "probe_all" for p in deployer._test_patches):  # type: ignore[attr-defined]
        # source:adopt needs complete L3 in the bound.
        bound = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(
                        update={
                            "interfaces": [
                                i.model_copy(update={"ip": f"10.0.0.{2 * k}", "prefix_len": 31})
                                for i in n.interfaces
                            ]
                        }
                    )
                    for k, n in enumerate(bound.nodes)
                ]
            }
        )
    with ExitStack() as stack:
        for p in deployer._test_patches:  # type: ignore[attr-defined]
            mocked = stack.enter_context(p)
            if p.attribute == "DriftChecker":
                mocked.return_value.verify.return_value = {}
            if p.attribute == "probe_all":
                mocked.return_value = bound
        return deployer.deploy(bound, force=False)


_CREATE_OP = {
    "kind": "create",
    "table": "bundle",
    "key": "PortChannel0",
    "after": '{"admin_status": "up"}',
}


@pytest.mark.unit
class TestBundleDeploy:
    def test_lacp_checked_only_after_every_node_applied(self) -> None:
        def problems(events: list[str]) -> list[str]:
            if events.count("push") < 2:
                return ["PortChannel0 oper_status=down; members not selected: Ethernet0"]
            return []

        deployer, adapter, _, _, events = _bundle_deploy(
            ["leaf1", "leaf2"], diff_ops=[_CREATE_OP], bundle_problems=problems
        )
        deployed = _run(deployer, ["leaf1", "leaf2"])

        assert deployed.state is DeploymentState.DEPLOYED  # type: ignore[attr-defined]
        pushes = [i for i, e in enumerate(events) if e == "push"]
        assert len(pushes) == 2
        assert events.index("lacp") > pushes[1]
        assert all(
            call.args[1] == {"PortChannel0": ["Ethernet0", "Ethernet4"]}
            for call in adapter.bundle_problems.call_args_list
        )

    def test_lacp_timeout_fails_loudly(self) -> None:
        deployer, _, executor, clock, _ = _bundle_deploy(
            ["leaf1", "leaf2"],
            diff_ops=[_CREATE_OP],
            bundle_problems=lambda events: [
                "PortChannel0 oper_status=down; members not selected: Ethernet4 (disabled)"
            ],
            lacp_timeout_s=10.0,
        )
        with pytest.raises(DeployPartialFailure) as exc_info:
            _run(deployer, ["leaf1", "leaf2"])

        message = str(exc_info.value)
        assert "leaf1" in message and "leaf2" in message
        assert "PortChannel0" in message and "Ethernet4" in message
        assert not executor.saw_command_containing("config reload")
        # Polled until the injected timeout, never really sleeping.
        assert 10.0 <= clock.now < 20.0 and clock.sleeps
        partial = exc_info.value.partial_topology
        assert set(partial.platform_stash["physical"]["applied_ops"]) == {"leaf1", "leaf2"}

    def test_lacp_down_on_no_op_redeploy_fails_bare(self) -> None:
        """Nothing to push still checks the bundles; a bundle that stays down
        fails as DeployBundlesDown itself (no node was touched, so there is
        no partial topology and no stash to write)."""
        deployer, adapter, executor, clock, events = _bundle_deploy(
            ["leaf1", "leaf2"],
            diff_ops=[],
            bundle_problems=lambda events: [
                "PortChannel0 oper_status=down; members not selected: Ethernet4 (disabled)"
            ],
            lacp_timeout_s=10.0,
            adopt=True,
        )
        with pytest.raises(DeployBundlesDown) as exc_info:
            _run(deployer, ["leaf1", "leaf2"])

        assert type(exc_info.value) is DeployBundlesDown
        assert "PortChannel0" in str(exc_info.value) and "Ethernet4" in str(exc_info.value)
        assert "push" not in events  # the no-op short circuit, not the apply loop
        adapter.plan_merge_commands.assert_not_called()
        assert not executor.saw_command_containing("config reload")
        assert 10.0 <= clock.now < 20.0

    def test_no_lacp_check_without_bundles(self) -> None:
        plain = NodeDesiredState(
            node="leaf1", kind="sonic", interfaces=[DesiredInterface(name="Ethernet0")]
        )
        deployer, adapter, _, _, _ = _bundle_deploy(
            ["leaf1"], diff_ops=[_CREATE_OP], desired_states={"leaf1": plain}
        )
        _run(deployer, ["leaf1"])
        adapter.bundle_problems.assert_not_called()

    def test_stash_holds_resolved_bundle_name(self) -> None:
        live = LiveNodeState(
            port_bundles={"Ethernet0": "PortChannel5", "Ethernet4": "PortChannel5"},
            bundle_names=["PortChannel5"],
        )
        deployer, adapter, _, _, _ = _bundle_deploy(["leaf1"], live=live, diff_ops=[_CREATE_OP])
        deployed = _run(deployer, ["leaf1"])

        stashed = deployed.platform_stash["physical"]["desired_states"]["leaf1"]  # type: ignore[attr-defined]
        assert stashed["bundles"][0]["name"] == "PortChannel5"
        assert stashed["vlan_members"][0]["port"] == "PortChannel5"
        # Strict render, merge planning and the LACP check all saw the resolved name.
        assert adapter.render_replace_config.call_args.args[1].bundles[0].name == "PortChannel5"
        assert adapter.plan_merge_commands.call_args.args[1].bundles[0].name == "PortChannel5"
        assert adapter.bundle_problems.call_args.args[1] == {
            "PortChannel5": ["Ethernet0", "Ethernet4"]
        }
