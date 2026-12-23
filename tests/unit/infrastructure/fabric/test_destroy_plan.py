"""Destroy is "plan the steps, then execute exactly those steps".

`plan_destroy` is pure (no SSH, no subprocess, no network); `destroy` runs
the planned steps and nothing else, so the plan a calling tool's cleanup dialog
shows (`cleanup fabric -t X --plan`) cannot drift from what cleanup does.
The existing destroy tests stay the behaviour contract; these pin the split.
"""

from __future__ import annotations

import socket
import subprocess
from contextlib import ExitStack, contextmanager
from typing import Any, Iterator
from unittest.mock import MagicMock, patch

import paramiko
import pytest
import structlog.testing

from fabricgym._domain.fabric.credentials import (
    CredentialStore,
    GnmiMtlsCredential,
    PasswordCredential,
)
from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.fabric.containerlab_deployer import NewContainerlabDeployer
from fabricgym._infrastructure.fabric.destroy_plan import DestroyStep
from fabricgym._infrastructure.fabric.drift_checker import DriftError
from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer
from fabricgym._infrastructure.fabric.nos_adapter import MergeCommandPlan
from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer
from fabricgym._infrastructure.fabric.protocols import TeardownFailed
from tests.unit.infrastructure.fabric.helpers import (
    LIVE_EMPTY,
    LIVE_MATCH,
    POST_APPLY_L2,
    fake_merge_adapter,
    make_bound_l2,
    make_credential_store,
    physical_platform,
    ssh_session_opener,
    with_real_hostname,
    with_sonic_apply,
)
from tests.unit.infrastructure.fabric.helpers import clab_platform as _clab_platform

_MSE = "fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor"
_PD = "fabricgym._infrastructure.fabric.physical_deployer"
_NOS_LINUX = "fabricgym._infrastructure.fabric.nos.linux"
_TEARDOWN = MergeCommandPlan(
    commands=["sudo config vlan member del 3 eth1", "sudo config vlan del 3"], save=True
)
_BASELINE: dict[str, Any] = {"VLAN": {}, "VLAN_MEMBER": {}}


@contextmanager
def _record_executed(cls: type) -> Iterator[list[DestroyStep]]:
    """Wrap `cls._execute_step` to record every step destroy runs, in order."""
    seen: list[DestroyStep] = []
    original = cls._execute_step  # type: ignore[attr-defined]

    def spy(self: Any, step: DestroyStep, *args: Any, **kwargs: Any) -> Any:
        seen.append(step)
        return original(self, step, *args, **kwargs)

    with patch.object(cls, "_execute_step", spy):
        yield seen


def _teardown_adapter(snapshot_sequence: list[dict[str, Any]]) -> MagicMock:
    adapter = fake_merge_adapter(
        live_sequence=[LIVE_EMPTY, LIVE_MATCH], snapshot_sequence=snapshot_sequence
    )
    adapter.plan_merge_commands.return_value = MergeCommandPlan(
        commands=["sudo config vlan add 3", "sudo config vlan member add 3 eth1"], save=True
    )
    adapter.render_replace_config.return_value = POST_APPLY_L2
    adapter.generate_teardown_commands.return_value = _TEARDOWN
    return adapter


# --------------------------------------------------------------------------
# Physical
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestPlanMatchesExecutionPhysical:
    @pytest.mark.parametrize("convergence", ["strict", "permissive"])
    @patch(f"{_PD}.await_node_ready")
    @patch(f"{_PD}.DriftChecker")
    @patch(f"{_PD}.get_adapter")
    @patch(_MSE)
    def test_plan_matches_execution_physical(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_await_ready: MagicMock,
        convergence: str,
    ) -> None:
        """`_execute_step` receives exactly `plan_destroy`'s steps, in order.
        That the strings reach the device is the separate commands == pushed
        assertion below, not the step equality."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()
        # deploy-time capture, post-apply attestation, post-teardown snapshot
        adapter = _teardown_adapter([_BASELINE, POST_APPLY_L2, _BASELINE])
        mock_get_adapter.return_value = adapter
        store = make_credential_store()
        deployer = PhysicalPlatformDeployer(mapping=physical_platform(), credential_store=store)
        deployed = deployer.deploy(make_bound_l2(convergence=convergence, kind="sonic"))  # type: ignore[arg-type]

        mock_executor_cls.return_value.reset_mock()
        planned = deployer.plan_destroy(deployed, store)
        with _record_executed(PhysicalPlatformDeployer) as executed:
            deployer.destroy(deployed)

        assert executed == planned
        expected_last = "attest-or-reload" if convergence == "strict" else "roundtrip-check"
        assert [s.action for s in planned] == ["undo-ops", expected_last]
        # `commands` are the exact strings destroy pushes, taken from the
        # adapter's teardown plan (wrap_session is the identity here).
        assert planned[0].commands == tuple(_TEARDOWN.commands)
        pushed = [
            c
            for call in mock_executor_cls.return_value.execute_batch.call_args_list
            for c in call.args[0]
        ]
        assert list(planned[0].commands) == pushed

    def test_plan_matches_execution_physical_mixed(self) -> None:
        """`_execute_step` receives exactly `plan_destroy`'s steps, in order, for
        a stash covering every branch. Proves the plan is what destroy is
        handed, not what it sends: see the commands-vs-pushed tests."""
        deployed, store = _mixed_deployed()
        deployer = PhysicalPlatformDeployer(mapping=physical_platform(), credential_store=store)

        with _mixed_io() as (exec_, _adapter):
            planned = deployer.plan_destroy(deployed, store)
            with _record_executed(PhysicalPlatformDeployer) as executed:
                deployer.destroy(deployed)

        assert executed == planned
        assert [(s.node, s.action) for s in planned] == [
            ("sw1", "verify-hostname"),
            ("sw1", "undo-ops"),
            ("sw1", "attest-or-reload"),
            ("nocred", "skip"),
            ("mtls", "skip"),
            ("idle", "skip"),
            ("host1", "undo-ops"),
            ("host1", "roundtrip-check"),
            ("legacy", "skip"),
            ("noops", "skip"),
            # The adapter double plans a teardown for any kind; the real ixos
            # refusal is covered by test_ixos_skip_is_planned_and_still_logged.
            ("chassis", "undo-ops"),
        ]
        sw1_undo = planned[1]
        assert sw1_undo.commands == (*_TEARDOWN.commands, "sudo config save -y")

    def test_plan_is_pure(self) -> None:
        deployed, store = _mixed_deployed(real_ops=True)
        deployer = PhysicalPlatformDeployer(mapping=physical_platform(), credential_store=store)
        with _network_forbidden():
            steps = deployer.plan_destroy(deployed, store)
        assert steps  # real SONiC/Linux adapters planned the teardown offline
        assert any(s.action == "undo-ops" and s.commands for s in steps)

    def test_skip_reasons_match_logged_reasons(self) -> None:
        """Every skip whose node the current code warns about names the same
        reason in its summary, and destroy still logs that warning."""
        deployed, store = _mixed_deployed()
        deployer = PhysicalPlatformDeployer(mapping=physical_platform(), credential_store=store)
        steps = {s.node: s for s in deployer.plan_destroy(deployed, store) if s.action == "skip"}
        assert "no credentials" in steps["nocred"].summary
        assert "gNMI mTLS" in steps["mtls"].summary
        assert "no baseline" in steps["idle"].summary
        assert "no convergence policy" in steps["legacy"].summary
        assert "no applied operations" in steps["noops"].summary
        assert (
            "read-only; the traffic generator's controller owns the chassis"
            in steps["chassis"].summary
        )

        with _mixed_io(), structlog.testing.capture_logs() as captured:
            deployer.destroy(deployed)
        logged = [(e["event"], e.get("node")) for e in captured if e["log_level"] == "warning"]
        assert ("destroy_skip_no_cred", "nocred") in logged
        assert ("destroy_skip_gnmi_mtls_cred", "mtls") in logged
        assert ("destroy_skip_unknown_mode", "legacy") in logged

    def test_ixos_skip_is_planned_logged_and_fails_the_cleanup(self) -> None:
        deployed, store = _mixed_deployed(real_ops=True)
        deployed = deployed.model_copy(
            update={"nodes": [n for n in deployed.nodes if n.name == "chassis"]}
        )
        deployer = PhysicalPlatformDeployer(mapping=physical_platform(), credential_store=store)
        [chassis] = deployer.plan_destroy(deployed, store)
        assert chassis.action == "skip"
        assert (
            "ixos nodes are read-only; the traffic generator's controller owns the chassis"
            in chassis.summary
        )
        with (
            patch(_MSE) as mock_executor_cls,
            structlog.testing.capture_logs() as captured,
            pytest.raises(TeardownFailed, match="chassis: ixos nodes are read-only"),
        ):
            deployer.destroy(deployed)
        mock_executor_cls.return_value.execute_batch.assert_not_called()
        failed = [e for e in captured if e["event"] == "destroy_node_failed"]
        # A record of ops on an ixos node (real deploys journal none) cannot
        # be undone: the adapter's NotImplementedError lands in the per-node
        # catch-all, with its traceback, and fails the cleanup.
        assert [e["node"] for e in failed] == ["chassis"]
        assert deployed.state != DeploymentState.DESTROYED

    def test_hostname_step_says_refuse_or_override(self) -> None:
        deployed, store = _mixed_deployed()
        deployer = PhysicalPlatformDeployer(mapping=physical_platform(), credential_store=store)
        step = deployer.plan_destroy(deployed, store)[0]
        assert step.action == "verify-hostname"
        assert "refuses" in step.summary and "--force" in step.summary
        forced = deployer.plan_destroy(deployed, store, force=True)[0]
        assert "overridden" in forced.summary

    def test_hostname_mismatch_still_refuses_before_any_node_step(self) -> None:
        deployed, store = _mixed_deployed()
        deployer = PhysicalPlatformDeployer(mapping=physical_platform(), credential_store=store)
        with _mixed_io(reported_hostname="someone-else") as (exec_, _adapter):
            with _record_executed(PhysicalPlatformDeployer) as executed:
                with pytest.raises(DriftError, match="Recorded-hostname mismatch"):
                    deployer.destroy(deployed)
        assert [s.action for s in executed] == ["verify-hostname"]
        exec_.execute_batch.assert_not_called()

    def test_failed_undo_leaves_the_rest_of_that_node_unattempted(self) -> None:
        """A node whose teardown push raises is logged by the per-node
        catch-all and its verification is not attempted; the other nodes
        still run, and the cleanup then fails naming every failed node."""
        deployed, store = _mixed_deployed()
        deployer = PhysicalPlatformDeployer(mapping=physical_platform(), credential_store=store)
        with (
            _mixed_io() as (exec_, adapter),
            structlog.testing.capture_logs() as captured,
            pytest.raises(TeardownFailed) as exc_info,
        ):
            exec_.execute_batch.side_effect = ConnectionError("ssh dropped")
            deployer.destroy(deployed)
        failed = [e["node"] for e in captured if e["event"] == "destroy_node_failed"]
        assert failed == ["sw1", "host1", "chassis"]
        assert "teardown failed on 3 node(s)" in str(exc_info.value)
        assert "  sw1: ssh dropped" in str(exc_info.value)
        assert "  host1: ssh dropped" in str(exc_info.value)
        adapter.fetch_config_snapshot.assert_not_called()
        assert deployed.state != DeploymentState.DESTROYED

    def test_plan_without_credentials_skips_every_node(self) -> None:
        deployed, store = _mixed_deployed()
        deployer = PhysicalPlatformDeployer(mapping=physical_platform(), credential_store=store)
        steps = deployer.plan_destroy(deployed, None)
        assert {s.action for s in steps} == {"skip"}
        assert all("no credentials" in s.summary for s in steps)


def _node(
    name: str, kind: str, index: int, *, hostname: str | None = None, exec_type: str = "ssh"
) -> DeployedNode:
    return DeployedNode(
        name=name,
        role=NodeRole.LEAF if kind != "linux" else NodeRole.HOST,
        tier=1,
        profile="p",
        kind=kind,
        nos_version="1",
        fabric_ip=None,
        hostname=hostname,
        control_address=f"192.0.2.{index}",
        interfaces=[
            DeployedInterface(name="eth1", ip=None, prefix_len=None, peer="x", peer_port="eth1")
        ],
        executor=ExecutorConfig.model_validate({"type": exec_type, "host": f"192.0.2.{index}"}),
    )


def _mixed_deployed(*, real_ops: bool = False) -> tuple[DeployedTopology, CredentialStore]:
    """One node per destroy branch: hostname-checked strict SONiC, no
    credential, gNMI mTLS credential, strict without a baseline, permissive
    Linux, a pre-policy node, permissive with no ops, and an ixos chassis."""
    store = CredentialStore(
        {
            "pw": PasswordCredential(username="admin", password="secret"),
            "tls": GnmiMtlsCredential(client_cert_path="/x/c.pem", client_key_path="/x/k.pem"),
        }
    )
    vlan_ops = [
        {"kind": "create", "table": "vlan", "key": "3", "after": "3"},
        {"kind": "create", "table": "vlan_member", "key": "3|eth1", "after": "untagged"},
    ]
    mtu_ops = [
        {
            "kind": "modify",
            "table": "interface_mtu",
            "key": "eth1",
            "before": "1500",
            "after": "9000",
        }
    ]
    nodes = [
        _node("sw1", "sonic", 1, hostname="sw1"),
        _node("nocred", "sonic", 2),
        _node("mtls", "sonic", 3),
        _node("idle", "sonic", 4),
        _node("host1", "linux", 5),
        _node("legacy", "sonic", 6),
        _node("noops", "sonic", 7),
        _node("chassis", "ixos", 8, exec_type="ixos"),
    ]
    stash = {
        "credential_refs": {
            "sw1": "pw",
            "mtls": "tls",
            "idle": "pw",
            "host1": "pw",
            "legacy": "pw",
            "noops": "pw",
            "chassis": "pw",
        },
        "convergence_policies": {
            "sw1": "strict",
            "nocred": "strict",
            "mtls": "strict",
            "idle": "strict",
            "host1": "permissive",
            "noops": "permissive",
            "chassis": "permissive",
        },
        "config_baselines": {
            "sw1": _BASELINE,
            "host1": {"interfaces": {}},
            "legacy": _BASELINE,
            "noops": _BASELINE,
            "chassis": {},
        },
        "applied_ops": {
            "sw1": vlan_ops,
            "host1": mtu_ops if real_ops else vlan_ops,
            "legacy": vlan_ops,
            "chassis": vlan_ops,
        },
        "desired_states": {
            "sw1": {"node": "sw1", "kind": "sonic", "vlans": [3]},
            "host1": {"node": "host1", "kind": "linux"},
        },
    }
    deployed = DeployedTopology(
        name="mixed",
        state=DeploymentState.DEPLOYED,
        platform="physical",
        nodes=nodes,
        links=[],
        platform_stash={"physical": stash},
    )
    return deployed, store


@contextmanager
def _mixed_io(reported_hostname: str = "sw1") -> Iterator[tuple[MagicMock, MagicMock]]:
    """Node I/O doubles for `_mixed_deployed`: every executor reports
    `reported_hostname`; every adapter tears down with `_TEARDOWN` (plus a
    save) and snapshots back to the baseline; the round trip is clean."""
    exec_ = MagicMock()
    exec_.execute_single.return_value = MagicMock(stdout=f"{reported_hostname}\n")
    adapter = with_real_hostname(with_sonic_apply(MagicMock()))
    adapter.open_session.side_effect = ssh_session_opener
    adapter.wrap_session.side_effect = lambda cmds: cmds
    adapter.save_command.return_value = "sudo config save -y"
    adapter.generate_teardown_commands.return_value = _TEARDOWN
    adapter.fetch_config_snapshot.return_value = _BASELINE
    with (
        patch(_MSE, return_value=exec_),
        patch(f"{_PD}.get_adapter", return_value=adapter),
        patch(f"{_NOS_LINUX}.linux_scoped_diff", return_value=([], [])),
    ):
        yield exec_, adapter


@contextmanager
def _network_forbidden() -> Iterator[None]:
    """Every SSH / subprocess / socket entry point raises."""

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"plan_destroy did I/O: {args!r} {kwargs!r}")

    with ExitStack() as stack:
        for target in (
            _MSE,
            "fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec",
            "fabricgym._infrastructure.fabric.nic_host_deployer.get_interface_ip",
            "fabricgym._infrastructure.fabric.nic_host_deployer.get_validator",
        ):
            stack.enter_context(patch(target, side_effect=_boom))
        stack.enter_context(patch.object(paramiko, "SSHClient", side_effect=_boom))
        stack.enter_context(patch.object(subprocess, "run", side_effect=_boom))
        stack.enter_context(patch.object(subprocess, "Popen", side_effect=_boom))
        stack.enter_context(patch.object(socket, "create_connection", side_effect=_boom))
        yield


# --------------------------------------------------------------------------
# Containerlab + nic-host
# --------------------------------------------------------------------------


def _clab_deployed(stash: dict[str, Any]) -> DeployedTopology:
    return DeployedTopology(
        name="lab1",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=[],
        links=[],
        platform_stash=stash,
    )


@pytest.mark.unit
class TestPlanMatchesExecutionContainerlab:
    def test_plan_matches_execution_containerlab(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """`_execute_step` receives exactly `plan_destroy`'s steps; the owner
        lookup and the single containerlab call are the I/O check."""
        from tests.unit.fake_docker import FakeDocker

        fake = FakeDocker.of([]).install(monkeypatch)
        deployed = _clab_deployed(
            {
                "containerlab": {
                    "lab_name": "lab1",
                    "topo_file": "/tmp/lab1.clab.yaml",
                    "containers": [{"name": "clab-lab1-s1"}, {"name": "clab-lab1-h1"}],
                }
            }
        )
        deployer = NewContainerlabDeployer(mapping=_clab_platform())
        planned = deployer.plan_destroy(deployed, None)
        with _record_executed(NewContainerlabDeployer) as executed:
            deployer.destroy(deployed)
        assert executed == planned
        assert [s.action for s in planned] == ["verify-owner", "remove-lab"]
        assert "lab1" in planned[0].summary
        assert "clab-lab1-s1" in planned[1].summary and "clab-lab1-h1" in planned[1].summary
        # One owner lookup, then one containerlab destroy (binary or image).
        assert len(fake.calls) == 2 and fake.calls[0][:2] == ["docker", "ps"]
        assert fake.destroyed_topo_files == ["/tmp/lab1.clab.yaml"]

    def test_containers_named_from_nodes_when_the_stash_list_is_empty(self) -> None:
        node = _node("s1", "linux", 1).model_copy(
            update={
                "executor": ExecutorConfig.model_validate(
                    {"type": "docker", "container_id": "clab-lab1-s1"}
                )
            }
        )
        deployed = _clab_deployed(
            {"containerlab": {"topo_file": "/tmp/lab1.clab.yaml", "containers": []}}
        ).model_copy(update={"nodes": [node]})
        _, step = NewContainerlabDeployer(mapping=_clab_platform()).plan_destroy(deployed, None)
        assert step.action == "remove-lab"
        assert "clab-lab1-s1" in step.summary

    def test_plan_is_pure(self) -> None:
        deployer = NewContainerlabDeployer(mapping=_clab_platform())
        deployed = _clab_deployed({"containerlab": {"topo_file": "/tmp/x.clab.yaml"}})
        with _network_forbidden():
            assert deployer.plan_destroy(deployed, None)

    @patch("fabricgym._infrastructure.fabric.containerlab_deployer.subprocess")
    def test_empty_stash_plans_a_skip_and_destroy_still_does_nothing(
        self, mock_subprocess: MagicMock
    ) -> None:
        deployer = NewContainerlabDeployer(mapping=_clab_platform())
        deployed = _clab_deployed({})
        planned = deployer.plan_destroy(deployed, None)
        # Not `refuse`: destroy does not stop here, it removes nothing and
        # marks the file destroyed, and the plan must say exactly that.
        assert [(s.node, s.action) for s in planned] == [(None, "skip")]
        assert "nothing will be removed" in planned[0].summary
        assert "marks this deployed file destroyed" in planned[0].summary
        with _record_executed(NewContainerlabDeployer) as executed:
            deployer.destroy(deployed)  # unchanged: nothing to remove, no raise
        assert executed == planned
        mock_subprocess.run.assert_not_called()


@pytest.mark.unit
class TestPlanMatchesExecutionNicHost:
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.ssh_exec")
    @patch("fabricgym._infrastructure.fabric.nic_host_deployer.get_validator")
    def test_plan_matches_execution_nic_host(
        self, mock_validator: MagicMock, mock_ssh_exec: MagicMock
    ) -> None:
        """`_execute_step` receives exactly `plan_destroy`'s steps; the
        commands == sent-to-ssh_exec assertion is the I/O check."""
        mock_validator.return_value.settings.get_ssh_target.return_value = "user@testhost"
        deployed = DeployedTopology(
            name="sr",
            state=DeploymentState.DEPLOYED,
            platform="nic-host",
            nodes=[
                DeployedNode(
                    name="host0",
                    role=NodeRole.HOST,
                    tier=0,
                    profile="p",
                    kind="linux",
                    nos_version="1",
                    fabric_ip=None,
                    control_address="",
                    interfaces=[
                        DeployedInterface(name=n, ip=None, prefix_len=None, peer="h1", peer_port=n)
                        for n in ("eth1", "eth2")
                    ],
                    executor=ExecutorConfig.model_validate({"type": "ssh", "host": "testhost"}),
                )
            ],
            links=[],
            platform_stash={"nic-host": {"ssh_host": "testhost"}},
        )
        deployer = NicHostDeployer(ssh_host="testhost")
        with _network_forbidden():
            planned = deployer.plan_destroy(deployed, None)
        with _record_executed(NicHostDeployer) as executed:
            deployer.destroy(deployed)
        assert executed == planned
        assert [(s.node, s.action) for s in planned] == [
            ("host0", "flush-interface"),
            ("host0", "flush-interface"),
        ]
        assert [s.commands for s in planned] == [
            ("sudo ip addr flush dev eth1",),
            ("sudo ip addr flush dev eth2",),
        ]
        sent = [c.args[1] for c in mock_ssh_exec.call_args_list]
        assert sent == [s.commands[0] for s in planned]


@pytest.mark.unit
def test_step_to_json() -> None:
    step = DestroyStep(node="sw1", action="undo-ops", summary="s", commands=("a", "b"))
    assert step.to_json() == {
        "node": "sw1",
        "action": "undo-ops",
        "summary": "s",
        "commands": ["a", "b"],
    }
