"""Tests for PhysicalPlatformDeployer."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.credentials import (
    CredentialStore,
    PasswordCredential,
    SSHKeyCredential,
)
from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedLink,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.desired import DesiredInterface, LiveNodeState, NodeDesiredState
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
from fabricgym._infrastructure.fabric.drift_checker import DriftError
from fabricgym._infrastructure.fabric.executor_factory import create_executor
from fabricgym._infrastructure.fabric.nos_adapter import MergeCommandPlan
from fabricgym._infrastructure.fabric.physical_deployer import (
    DeployDriftHalt,
    DeployValidationHalt,
    PhysicalPlatformDeployer,
    check_prior_hostnames,
)
from fabricgym._infrastructure.fabric.protocols import TeardownFailed
from tests.platform_helpers import ROLE_DEFAULTS
from tests.unit.infrastructure.fabric.helpers import physical_mock_adapter, ssh_session_opener


def _make_platform() -> PlatformMapping:
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="physical",
        addressing=AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=24,
        ),
        kind_mappings={
            "linux": KindMapping(config_method="exec", telemetry="none"),
        },
    )


def _make_credential_store() -> CredentialStore:
    return CredentialStore(
        {
            "host-cred": PasswordCredential(
                username="admin",
                password="secret",
            ),
        }
    )


def _make_bound(platform: str = "physical") -> BoundTopology:
    return BoundTopology(
        name="test-phys",
        template="flat",
        params={"hosts": 2},
        platform=platform,
        nodes=[
            BoundNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="22.04",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="host2", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={"eth1": ["ip addr add {ip}/{prefix_len} dev eth1"]},
                defaults={},
                credential_ref="host-cred",
                host="192.168.1.10",
            ),
            BoundNode(
                name="host2",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="22.04",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="host1", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={"eth1": ["ip addr add {ip}/{prefix_len} dev eth1"]},
                defaults={},
                credential_ref="host-cred",
                host="192.168.1.11",
            ),
        ],
        links=[
            BoundLink(src_node="host1", src_port="eth1", dst_node="host2", dst_port="eth1"),
        ],
    )


def _bound_with_mtu_default(bound: BoundTopology, mtu: int) -> BoundTopology:
    """Give every node an mtu default so merge-mode pass 1 sees a real diff
    instead of short-circuiting -- needed for the destroy tests below, which
    exercise deploy-mode-aware teardown (a no-op stash has nothing to tear
    down)."""
    return bound.model_copy(
        update={"nodes": [n.model_copy(update={"defaults": {"mtu": mtu}}) for n in bound.nodes]}
    )


def _merge_teardown_adapter(*, live_mtu_sequence: list[int]) -> MagicMock:
    """`physical_mock_adapter()` plus a controllable mtu mismatch sequence and
    merge-plan/teardown-plan returns, so deploy() actually applies a change
    (and destroy() has something real to tear down)."""
    adapter = physical_mock_adapter()
    calls = iter(live_mtu_sequence)

    def _discover(executor: object, desired: NodeDesiredState) -> LiveNodeState:
        return LiveNodeState(
            interfaces={
                i.name: DesiredInterface(
                    name=i.name,
                    mtu=next(calls),
                    admin_up=i.admin_up,
                    ip=i.ip,
                    prefix_len=i.prefix_len,
                )
                for i in desired.interfaces
            },
            vlans=list(desired.vlans),
            vlan_members=list(desired.vlan_members),
            svis=list(desired.svis),
            qos_live={},
        )

    adapter.discover_desired_scope.side_effect = _discover
    adapter.plan_merge_commands.return_value = MergeCommandPlan(
        commands=["ip link set eth1 mtu 9000"], save=False
    )
    adapter.generate_teardown_commands.return_value = MergeCommandPlan(
        commands=["ip link set eth1 mtu 1500"], save=False
    )
    return adapter


@pytest.mark.unit
class TestPhysicalPlatformDeployer:
    @patch(
        "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
        side_effect=lambda b, **kw: b,
    )
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_deploy_returns_correct_deployed_topology(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()
        mock_executor_cls.return_value.execute_batch.return_value = True
        mock_get_adapter.return_value = physical_mock_adapter()

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_bound())

        assert isinstance(deployed, DeployedTopology)
        assert deployed.state == DeploymentState.DEPLOYED
        assert deployed.platform == "physical"
        assert deployed.deployer == "physical"
        assert len(deployed.nodes) == 2

        # Verify SSH executor configs
        for node in deployed.nodes:
            assert node.executor.type == "ssh"

        # B16: executor must carry the fabric interface so create_executor()
        # does not fail under A4-sec's no-default-interface rule. Match the
        # node's first fabric interface (mirrors the nic-host deployer's pattern).
        # Use a key-based credential store here because create_executor() builds
        # an SSHExecutor which rejects PasswordCredential (subprocess SSH path).
        key_store = CredentialStore(
            {"host-cred": SSHKeyCredential(username="admin", key_path="/tmp/k")}
        )
        for node, bnode_iface in zip(deployed.nodes, ["eth1", "eth1"], strict=True):
            extras = node.executor.model_extra or {}
            assert extras.get("interface") == bnode_iface
            # Proves the config is accepted by create_executor().
            create_executor(node.executor, credential_store=key_store)

        # Verify stash has before/after snapshots and credential_refs
        stash = deployed.platform_stash["physical"]
        assert "before_snapshots" in stash
        assert "after_snapshots" in stash
        assert "credential_refs" in stash

    @patch(
        "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
        side_effect=lambda b, **kw: b,
    )
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_deploy_succeeds_with_fqdn_host(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
    ) -> None:
        # Regression: BoundNode.host is an FQDN (now produced by the inventory
        # matcher) rather than an IP. Earlier code stuffed it into the
        # AddressAllocator's control_address override, which then tried IPv4Address(...)
        # on the FQDN and crashed.
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()
        mock_executor_cls.return_value.execute_batch.return_value = True
        mock_get_adapter.return_value = physical_mock_adapter()

        bound = _make_bound()
        bound = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(update={"host": f"{n.name}.test.local"}) for n in bound.nodes
                ]
            }
        )
        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(bound)
        assert deployed.state == DeploymentState.DEPLOYED
        assert deployed.nodes[0].control_address == "host1.test.local"

    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_deploy_rejects_wrong_platform(
        self, mock_executor_cls: MagicMock, mock_get_adapter: MagicMock
    ) -> None:
        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        with pytest.raises(ValueError, match="platform mismatch"):
            deployer.deploy(_make_bound(platform="containerlab"))

    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_deploy_rejects_verbatim_nodes(
        self, mock_executor_cls: MagicMock, mock_get_adapter: MagicMock
    ) -> None:
        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        bound = _make_bound()
        bound = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(
                        update={"config_mode": "verbatim", "config_source": "/abs/host1.cfg"}
                    )
                    if n.name == "host1"
                    else n
                    for n in bound.nodes
                ]
            }
        )
        with pytest.raises(ValueError, match="verbatim configs are not yet supported"):
            deployer.deploy(bound)

    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_deploy_refuses_a_kind_without_desired_state_support(
        self, mock_executor_cls: MagicMock
    ) -> None:
        """An adapter exists for the kind (so get_adapter would accept it), but
        the kind has no desired-state support: deploying would push routing and
        no interface config, so the deploy refuses before touching anything."""
        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        bound = _make_bound()
        bound = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(update={"kind": "fakeos"}) if n.name == "host1" else n
                    for n in bound.nodes
                ]
            }
        )
        with patch(
            "fabricgym._infrastructure.fabric.physical_deployer.get_adapter",
            return_value=MagicMock(),
        ) as mock_get_adapter:
            with pytest.raises(DeployValidationHalt) as exc_info:
                deployer.deploy(bound)
        message = str(exc_info.value)
        assert "host1 (fakeos)" in message
        assert "desired-state" in message
        assert "contributing/nos-adapters.html" in message
        mock_get_adapter.assert_not_called()
        mock_executor_cls.assert_not_called()

    def test_the_containerlab_sonic_vm_kind_is_refused_on_physical(self) -> None:
        from fabricgym._infrastructure.fabric.physical_deployer import _unsupported_kind_nodes

        bound = _make_bound()
        nodes = [bound.nodes[0].model_copy(update={"kind": "sonic-vm"}), *bound.nodes[1:]]
        assert _unsupported_kind_nodes(bound.model_copy(update={"nodes": nodes})) == [
            f"{bound.nodes[0].name} (sonic-vm)"
        ]

    def test_desired_state_and_chassis_kinds_pass_the_kind_check(self) -> None:
        from fabricgym._infrastructure.fabric.physical_deployer import _unsupported_kind_nodes

        bound = _make_bound()
        kinds = ["ixos", "linux", "sonic"]
        nodes = [
            n.model_copy(update={"kind": kinds[i % len(kinds)]}) for i, n in enumerate(bound.nodes)
        ]
        assert _unsupported_kind_nodes(bound.model_copy(update={"nodes": nodes})) == []

    def test_deploy_rejects_routing_on_addressing_source_none(self) -> None:
        """A routing template (BGP) can't render without fabric IPs, and a
        `source: none` platform never has any — with the old silent
        fallback this rendered `bgp router-id ` (blank) and pushed invalid
        config to the switch. Refuse up front, naming the mismatch."""
        mapping = _make_platform()
        mapping = mapping.model_copy(update={"addressing": AddressingConfig(source="none")})
        deployer = PhysicalPlatformDeployer(
            mapping=mapping, credential_store=_make_credential_store()
        )
        bound = _make_bound()
        bound = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(update={"routing": ["frr-bgp"]}) if n.name == "host1" else n
                    for n in bound.nodes
                ]
            }
        )
        with pytest.raises(DeployValidationHalt) as exc_info:
            deployer.deploy(bound)
        message = str(exc_info.value)
        assert "host1" in message
        assert "frr-bgp" in message
        assert "source: none" in message

    @patch(
        "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
        side_effect=lambda b, **kw: b,
    )
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_destroy_executes_merge_teardown(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
    ) -> None:
        """Regression for the desired-state deploy-modes rewrite: destroy
        restores state via merge-mode teardown, which undoes exactly the
        ops journaled at deploy time via `generate_teardown_commands`
        (the old restore-from-snapshot approach was removed as dead code)."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_exec.execute_batch.return_value = True
        mock_executor_cls.return_value = mock_exec

        # host1 + host2, mtu 1500 -> 9000 on pass 1, matching by the
        # post-apply verify -- a real (non-empty) merge diff, so applied_ops
        # is actually populated for destroy to tear down.
        adapter = _merge_teardown_adapter(live_mtu_sequence=[1500, 1500, 9000, 9000])
        mock_get_adapter.return_value = adapter

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_bound_with_mtu_default(_make_bound(), 9000), force=True)

        # Reset mocks for destroy
        mock_exec.reset_mock()
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = mock_exec

        deployer.destroy(deployed)

        assert adapter.generate_teardown_commands.called
        mock_exec.execute_batch.assert_any_call(["ip link set eth1 mtu 1500"])

    @patch(
        "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
        side_effect=lambda b, **kw: b,
    )
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_failed_node_teardown_fails_loudly_after_the_rest_and_keeps_the_record(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_exec = MagicMock()
        mock_exec.execute_batch.return_value = True
        mock_executor_cls.return_value = mock_exec
        # Non-empty merge diff -- applied_ops is populated, so destroy has a
        # real teardown push to attempt per node. Trailing values feed the
        # post-teardown checks of the destroys below.
        mock_get_adapter.return_value = _merge_teardown_adapter(
            live_mtu_sequence=[1500, 1500, 9000, 9000] + [1500] * 8
        )

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_bound_with_mtu_default(_make_bound(), 9000), force=True)
        bad, good = deployed.nodes[0], deployed.nodes[1]

        # The first node's undo push fails; the second's succeeds.
        executors = {bad.control_address: MagicMock(), good.control_address: MagicMock()}
        executors[bad.control_address].execute_batch.side_effect = RuntimeError("SSH failed")
        mock_executor_cls.reset_mock()
        mock_executor_cls.return_value = None
        mock_executor_cls.side_effect = lambda host, **kw: executors[host]

        with pytest.raises(TeardownFailed) as exc_info:
            deployer.destroy(deployed)
        assert f"{bad.name}: SSH failed" in str(exc_info.value)
        assert good.name not in str(exc_info.value)
        assert deployed.state != DeploymentState.DESTROYED
        # One bad node does not strand the rest.
        executors[good.control_address].execute_batch.assert_any_call(["ip link set eth1 mtu 1500"])

        # Operator fixes the switch; cleanup reruns and completes.
        executors[bad.control_address].execute_batch.side_effect = None
        executors[bad.control_address].execute_batch.return_value = True
        deployer.destroy(deployed)
        assert deployed.state == DeploymentState.DESTROYED
        executors[bad.control_address].execute_batch.assert_called_with(
            ["ip link set eth1 mtu 1500"]
        )


@pytest.mark.unit
class TestPhysicalDeployerDriftCheck:
    def test_deploy_raises_on_hostname_drift(self) -> None:
        """PhysicalPlatformDeployer.deploy calls DriftChecker; hostname mismatch aborts."""
        bound = BoundTopology(
            name="t",
            template="flat",
            params={},
            platform="physical",
            nodes=[
                BoundNode(
                    name="spine-a",
                    role=NodeRole.SPINE,
                    tier=1,
                    profile="p",
                    kind="linux",
                    nos_version="1",
                    host="spine-a.test.local",
                    credential_ref="host-cred",
                    interfaces=[
                        BoundInterface(
                            name="eth1",
                            port_index=1,
                            peer="other",
                            peer_port="eth1",
                            ip="10.0.0.0",
                            prefix_len=31,
                        ),
                    ],
                ),
            ],
            links=[],
        )
        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )

        class _Exec:
            def __init__(
                self,
                host: str,
                credential: object,
                vrf: object = None,
            ) -> None:
                self.host = host

            def execute_single(self, cmd: str) -> MagicMock:
                if cmd == "hostname":
                    r = MagicMock()
                    r.stdout = "wrong-hostname"  # mismatch forces drift
                    return r
                raise AssertionError(f"unexpected command: {cmd}")

            def execute_batch(self, cmds: list[str]) -> list:
                return []

        with patch(
            "fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor",
            new=_Exec,
        ):
            with pytest.raises(ValueError) as excinfo:
                deployer.deploy(bound)

        assert "Hostname mismatch" in str(excinfo.value)


def _minimal_platform_mapping() -> PlatformMapping:
    """A no-op PlatformMapping suitable for destroy/inspect tests where the
    deployer never actually consults the addressing or kind mappings."""
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="physical",
        kind_mappings={
            "sonic": KindMapping(config_method="ssh", telemetry="none"),
            "linux": KindMapping(config_method="ssh", telemetry="none"),
        },
        addressing=AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="32.0.0.0/16",
        ),
    )


def _bound_with_vrf_host() -> BoundTopology:
    return BoundTopology(
        name="vrf-bound",
        template="clos",
        params={},
        platform="physical",
        nodes=[
            BoundNode(
                name="leaf1",
                role=NodeRole.LEAF,
                tier=2,
                profile="p",
                kind="sonic",
                nos_version="1",
                host="leaf-a.test.local",
                credential_ref="sonic-admin",
                interfaces=[
                    BoundInterface(
                        name="Ethernet0",
                        port_index=1,
                        peer="host0",
                        peer_port="enp1s0",
                    ),
                ],
            ),
            BoundNode(
                name="host0",
                role=NodeRole.HOST,
                tier=3,
                profile="p",
                kind="linux",
                nos_version="1",
                host="host0.test.local",
                credential_ref="host-admin",
                vrf="vrf-fab1",
                interfaces=[
                    BoundInterface(
                        name="enp1s0",
                        port_index=1,
                        peer="leaf1",
                        peer_port="Ethernet0",
                    ),
                ],
            ),
        ],
        links=[
            BoundLink(
                src_node="leaf1",
                src_port="Ethernet0",
                dst_node="host0",
                dst_port="enp1s0",
            )
        ],
    )


def _vrf_credential_store() -> CredentialStore:
    """Password-based store for build_node_executors (ManagedSSHExecutor accepts passwords)."""
    return CredentialStore(
        credentials={
            "sonic-admin": PasswordCredential(username="admin", password="x"),
            "host-admin": PasswordCredential(username="u", password="y"),
        }
    )


def _vrf_agent_credential_store() -> CredentialStore:
    """Agent-based store for create_executor; subprocess SSHExecutor rejects PasswordCredential."""
    from fabricgym._domain.fabric.credentials import SSHAgentCredential

    return CredentialStore(
        credentials={
            "host-admin": SSHAgentCredential(username="u"),
        }
    )


@pytest.mark.unit
class TestBuildDeployedNodesPersistsVrf:
    """ExecutorConfig must carry vrf into the saved DeployedTopology."""

    def test_host_deployed_node_executor_has_vrf(self) -> None:
        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.executor_factory import create_executor
        from fabricgym._infrastructure.fabric.physical_deployer import (
            PhysicalPlatformDeployer,
            build_node_executors,
        )
        from fabricgym._utils.exec_wrap import wrap_with_isolation

        bound = _bound_with_vrf_host()
        executors, _ = build_node_executors(bound, _vrf_credential_store())
        # The live ManagedSSHExecutor built by build_node_executors must carry vrf.
        assert executors["host0"]._vrf == "vrf-fab1"
        assert executors["leaf1"]._vrf is None
        plan = AddressPlan()
        plan.set_ip("leaf1", "Ethernet0", "10.0.0.0", 31)
        plan.set_ip("host0", "enp1s0", "10.1.0.1", 24)
        deployed_nodes = PhysicalPlatformDeployer._build_deployed_nodes(
            bound, plan, executors, observed_hostnames={}
        )
        deployed_by_name = {n.name: n for n in deployed_nodes}

        # Host carries vrf through to deployed ExecutorConfig.
        host_executor = deployed_by_name["host0"].executor
        assert (host_executor.model_extra or {}).get("vrf") == "vrf-fab1"

        # Switch does NOT have a vrf key.
        leaf_executor = deployed_by_name["leaf1"].executor
        assert (leaf_executor.model_extra or {}).get("vrf") is None

        # The saved ExecutorConfig is accepted by create_executor() without errors.
        ex = create_executor(host_executor, credential_store=_vrf_agent_credential_store())
        assert getattr(ex, "vrf", None) == "vrf-fab1"

        # And the command wrapping produces the expected ip vrf exec invocation.
        wrapped = wrap_with_isolation("hostname", getattr(ex, "vrf", None))
        assert wrapped == "sudo -n ip vrf exec vrf-fab1 sh -c hostname"


@pytest.mark.unit
class TestBuildNodeExecutorsVrf:
    def test_host_executor_carries_vrf(self) -> None:
        from fabricgym._infrastructure.fabric.physical_deployer import build_node_executors

        bound = _bound_with_vrf_host()
        executors, _ = build_node_executors(bound, _vrf_credential_store())
        assert executors["host0"]._vrf == "vrf-fab1"
        # Switch executor unaffected.
        assert executors["leaf1"]._vrf is None


def _deployed_with_vrf_host() -> DeployedTopology:
    """A DeployedTopology mirroring _bound_with_vrf_host() shape with the
    host's ExecutorConfig carrying vrf. Drives destroy + inspect tests."""
    return DeployedTopology(
        name="vrf-deployed",
        state=DeploymentState.DEPLOYED,
        platform="physical",
        nodes=[
            DeployedNode(
                name="leaf1",
                role=NodeRole.LEAF,
                tier=2,
                profile="p",
                kind="sonic",
                nos_version="1",
                fabric_ip=None,
                control_address="leaf-a.test.local",
                interfaces=[
                    DeployedInterface(
                        name="Ethernet0",
                        ip="10.0.0.0",
                        prefix_len=31,
                        peer="host0",
                        peer_port="enp1s0",
                    ),
                ],
                executor=ExecutorConfig.model_validate(
                    {"type": "ssh", "host": "leaf-a.test.local", "interface": "Ethernet0"}
                ),
            ),
            DeployedNode(
                name="host0",
                role=NodeRole.HOST,
                tier=3,
                profile="p",
                kind="linux",
                nos_version="1",
                fabric_ip=None,
                control_address="host0.test.local",
                interfaces=[
                    DeployedInterface(
                        name="enp1s0",
                        ip="10.1.0.1",
                        prefix_len=24,
                        peer="leaf1",
                        peer_port="Ethernet0",
                    ),
                ],
                executor=ExecutorConfig.model_validate(
                    {
                        "type": "ssh",
                        "host": "host0.test.local",
                        "interface": "enp1s0",
                        "vrf": "vrf-fab1",
                    }
                ),
            ),
        ],
        links=[
            DeployedLink(
                src_node="leaf1",
                src_port="Ethernet0",
                dst_node="host0",
                dst_port="enp1s0",
            )
        ],
        platform_stash={
            "physical": {
                "before_snapshots": {
                    "leaf1": {
                        "interfaces": {"Ethernet0": {"ip": "10.0.0.0", "prefix_len": 31}},
                        "global": {},
                    },
                    "host0": {
                        "interfaces": {"enp1s0": {"ip": "10.1.0.1", "prefix_len": 24}},
                        "global": {},
                    },
                },
                "credential_refs": {"leaf1": "sonic-admin", "host0": "host-admin"},
            }
        },
    )


@pytest.mark.unit
class TestDestroyReadsVrfBack:
    """_platform_destroy reconstructs ManagedSSHExecutor from DeployedNode.executor;
    vrf must travel through that hop (parallel to TestDestroyReadsNetnsBack)."""

    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    def test_destroy_passes_vrf_to_executor(
        self, mock_get_adapter: MagicMock, mock_executor_cls: MagicMock
    ) -> None:
        from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer

        mock_adapter = MagicMock()
        mock_adapter.open_session.side_effect = ssh_session_opener
        mock_adapter.wrap_session.side_effect = lambda cmds: cmds
        mock_adapter.save_command.return_value = None
        mock_get_adapter.return_value = mock_adapter

        mock_exec = MagicMock()
        mock_executor_cls.return_value = mock_exec

        deployer = PhysicalPlatformDeployer(_minimal_platform_mapping(), _vrf_credential_store())
        deployer._platform_destroy(_deployed_with_vrf_host())

        host_call = None
        for call in mock_executor_cls.call_args_list:
            if call.kwargs.get("host") == "host0.test.local":
                host_call = call
                break
        assert host_call is not None, "ManagedSSHExecutor never built for host0"
        assert host_call.kwargs.get("vrf") == "vrf-fab1"

        switch_call = None
        for call in mock_executor_cls.call_args_list:
            if call.kwargs.get("host") == "leaf-a.test.local":
                switch_call = call
                break
        assert switch_call is not None, "ManagedSSHExecutor never built for leaf1"
        assert switch_call.kwargs.get("vrf") is None


def _deployed_with_one_node(hostname: str) -> DeployedTopology:
    """Single-node physical DeployedTopology carrying a recorded hostname;
    drives TestDestroyHostnameGuard."""
    return DeployedTopology(
        name="hostname-guard-deployed",
        state=DeploymentState.DEPLOYED,
        platform="physical",
        nodes=[
            DeployedNode(
                name="leaf1",
                role=NodeRole.LEAF,
                tier=2,
                profile="p",
                kind="sonic",
                nos_version="1",
                fabric_ip=None,
                hostname=hostname,
                control_address="leaf-a.test.local",
                interfaces=[],
                executor=ExecutorConfig.model_validate(
                    {"type": "ssh", "host": "leaf-a.test.local"}
                ),
            ),
        ],
        links=[],
        platform_stash={
            "physical": {
                "credential_refs": {"leaf1": "sonic-admin"},
            }
        },
    )


def _physical_deployer_with_creds() -> PhysicalPlatformDeployer:
    return PhysicalPlatformDeployer(_minimal_platform_mapping(), _vrf_credential_store())


@pytest.mark.unit
class TestDestroyHostnameFromDriver:
    def test_ownership_check_asks_the_driver_not_the_session(self, monkeypatch):
        deployed = _deployed_with_one_node(hostname="spine-x")
        deployer = _physical_deployer_with_creds()
        session = MagicMock()
        session.execute_single.side_effect = AssertionError("hostname asked of the session")
        adapter = physical_mock_adapter()
        adapter.open_session.side_effect = None
        adapter.open_session.return_value = session
        adapter.discover_hostname.return_value = "other-x"
        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.physical_deployer.get_adapter",
            lambda kind: adapter,
        )

        with pytest.raises(DriftError, match="spine-x"):
            deployer._platform_destroy(deployed)

        adapter.discover_hostname.assert_called_once_with(session)


@pytest.mark.unit
class TestDestroyHostnameGuard:
    def _deployed_with_recorded(self):
        return _deployed_with_one_node(hostname="recorded-name")

    def test_mismatch_refuses_before_restore(self, monkeypatch):
        deployed = self._deployed_with_recorded()
        deployer = _physical_deployer_with_creds()
        fake = MagicMock()
        fake.execute_single.return_value = MagicMock(stdout="other-name\n")
        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor",
            lambda **kw: fake,
        )
        with pytest.raises(DriftError, match="recorded-name"):
            deployer._platform_destroy(deployed)
        # nothing was restored: the restore-path adapter was never touched
        fake.execute_single.assert_called_once_with("hostname")

    def test_force_proceeds(self, monkeypatch):
        deployed = self._deployed_with_recorded()
        deployer = _physical_deployer_with_creds()
        fake = MagicMock()
        fake.execute_single.return_value = MagicMock(stdout="other-name\n")
        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor",
            lambda **kw: fake,
        )
        deployer._platform_destroy(deployed, force=True)  # no raise

    def test_ssh_failure_warns_and_continues(self, monkeypatch):
        deployed = self._deployed_with_recorded()
        deployer = _physical_deployer_with_creds()
        fake = MagicMock()
        fake.execute_single.side_effect = OSError("unreachable")
        monkeypatch.setattr(
            "fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor",
            lambda **kw: fake,
        )
        deployer._platform_destroy(deployed)  # best-effort: no raise from the guard


class TestHostFabricIP:
    @patch(
        "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
        side_effect=lambda b, **kw: b,
    )
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_host_fabric_ip_from_first_interface(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
    ) -> None:
        """For HOST nodes, fabric_ip should be populated from interfaces[0].ip,
        because the AddressAllocator does not produce host fabric IPs on physical
        platforms (the operator declares them via adopt or hand-edit)."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()
        mock_executor_cls.return_value.execute_batch.return_value = True
        mock_get_adapter.return_value = physical_mock_adapter()

        bound = _make_bound()
        bound = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(
                        update={
                            "interfaces": [
                                BoundInterface(
                                    name="eth1",
                                    port_index=1,
                                    peer="host2" if n.name == "host1" else "host1",
                                    peer_port="eth1",
                                    ip="32.0.7.1" if n.name == "host1" else "32.0.5.1",
                                    prefix_len=24,
                                ),
                            ]
                        }
                    )
                    for n in bound.nodes
                ]
            }
        )
        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(bound)

        host1 = next(n for n in deployed.nodes if n.name == "host1")
        host2 = next(n for n in deployed.nodes if n.name == "host2")
        assert host1.fabric_ip == "32.0.7.1"
        assert host2.fabric_ip == "32.0.5.1"

    @patch(
        "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
        side_effect=lambda b, **kw: b,
    )
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_host_fabric_ip_empty_when_interface_has_no_ip(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
    ) -> None:
        """If the first interface has no IP (unadopted bound), fabric_ip stays
        unset (None) rather than picking up an allocator value (allocator is
        not used for hosts on physical)."""
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()
        mock_executor_cls.return_value.execute_batch.return_value = True
        mock_get_adapter.return_value = physical_mock_adapter()

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_bound())

        host1 = next(n for n in deployed.nodes if n.name == "host1")
        assert host1.fabric_ip is None


class TestPhysicalDeployerCredentialRef:
    @patch(
        "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
        side_effect=lambda b, **kw: b,
    )
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_executor_credential_ref_populated(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()
        mock_executor_cls.return_value.execute_batch.return_value = True
        mock_get_adapter.return_value = physical_mock_adapter()

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_bound())

        for node in deployed.nodes:
            assert node.executor.credential_ref == "host-cred"


class TestPhysicalDeployerCredentialsLabel:
    @patch(
        "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
        side_effect=lambda b, **kw: b,
    )
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_credentials_label_propagates_from_bound(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()
        mock_executor_cls.return_value.execute_batch.return_value = True
        mock_get_adapter.return_value = physical_mock_adapter()

        bound = _make_bound().model_copy(update={"credentials": "physical-lab"})
        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(bound)
        assert deployed.credentials == "physical-lab"

    @patch(
        "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
        side_effect=lambda b, **kw: b,
    )
    @patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
    @patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
    @patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
    def test_credentials_label_null_when_bound_has_none(
        self,
        mock_executor_cls: MagicMock,
        mock_get_adapter: MagicMock,
        mock_drift_checker_cls: MagicMock,
        mock_probe_all: MagicMock,
    ) -> None:
        mock_drift_checker_cls.return_value.verify.return_value = {}
        mock_executor_cls.return_value = MagicMock()
        mock_executor_cls.return_value.execute_batch.return_value = True
        mock_get_adapter.return_value = physical_mock_adapter()

        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform(), credential_store=_make_credential_store()
        )
        deployed = deployer.deploy(_make_bound())  # bound.credentials is None
        assert deployed.credentials is None


@pytest.mark.unit
class TestBuildDeployedNodesPopulatesPeerIp:
    """peer_ip on each DeployedInterface comes from the address plan, not
    from workload-runner re-derivation."""

    def test_host_interface_carries_peer_ip(self) -> None:
        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.physical_deployer import (
            build_node_executors,
        )

        bound = _bound_with_vrf_host()
        executors, _ = build_node_executors(bound, _vrf_credential_store())
        plan = AddressPlan()
        # host0's enp1s0 sits on /31 with leaf1:Ethernet0 as peer.
        plan.set_ip("leaf1", "Ethernet0", "10.0.0.0", 31)
        plan.set_ip("host0", "enp1s0", "10.0.0.1", 31)

        deployed_nodes = PhysicalPlatformDeployer._build_deployed_nodes(
            bound, plan, executors, observed_hostnames={}
        )
        host = next(n for n in deployed_nodes if n.role == NodeRole.HOST)
        iface = host.interfaces[0]
        assert iface.ip == "10.0.0.1"
        # peer_ip must come from the address plan keyed by (peer, peer_port).
        assert iface.peer_ip == "10.0.0.0"
        assert iface.peer_ip != iface.ip
        # l1_speed_mode slot exists but is unpopulated until Task 6 cascade.
        assert iface.l1_speed_mode is None

    def test_peer_ip_is_none_when_peer_has_no_allocation(self) -> None:
        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.physical_deployer import (
            build_node_executors,
        )

        bound = _bound_with_vrf_host()
        executors, _ = build_node_executors(bound, _vrf_credential_store())
        plan = AddressPlan()
        # Only host has an IP; peer (leaf1:Ethernet0) is not in the plan.
        plan.set_ip("host0", "enp1s0", "10.0.0.1", 31)

        deployed_nodes = PhysicalPlatformDeployer._build_deployed_nodes(
            bound, plan, executors, observed_hostnames={}
        )
        host = next(n for n in deployed_nodes if n.role == NodeRole.HOST)
        assert host.interfaces[0].peer_ip is None


def _bound_with_ixos_chassis() -> BoundTopology:
    """A BoundTopology with one leaf (kind=sonic) cabled to one AresONE
    chassis port (kind=ixos)."""
    return BoundTopology(
        name="ixos-bound",
        template="flat",
        params={},
        platform="physical",
        nodes=[
            BoundNode(
                name="leaf1",
                role=NodeRole.LEAF,
                tier=2,
                profile="p",
                kind="sonic",
                nos_version="1",
                host="leaf-a.test.local",
                credential_ref="sonic-admin",
                interfaces=[
                    BoundInterface(
                        name="Ethernet0",
                        port_index=1,
                        peer="aresone1",
                        peer_port="1.1.1",
                    ),
                ],
            ),
            BoundNode(
                name="aresone1",
                role=NodeRole.HOST,
                tier=3,
                profile="p",
                kind="ixos",
                nos_version="26.1.0",
                host="aresone1.test.local",
                credential_ref="ixos-admin",
                interfaces=[
                    BoundInterface(
                        name="1.1.1",
                        port_index=1,
                        peer="leaf1",
                        peer_port="Ethernet0",
                    ),
                ],
            ),
        ],
        links=[
            BoundLink(
                src_node="leaf1",
                src_port="Ethernet0",
                dst_node="aresone1",
                dst_port="1.1.1",
            )
        ],
    )


def _ixos_credential_store() -> CredentialStore:
    return CredentialStore(
        credentials={
            "sonic-admin": PasswordCredential(username="admin", password="x"),
            "ixos-admin": PasswordCredential(username="u", password="y"),
        }
    )


@pytest.mark.unit
class TestDeployerSkipsIxosKind:
    """Phase 1 AresONE: kind=ixos nodes are skipped at executor/discovery time.
    The traffic generator's own controller owns the chassis at workload-run
    time, so fabricgym never SSHes to it at deploy time."""

    def test_build_node_executors_skips_ixos(self) -> None:
        """build_node_executors must not create a ManagedSSHExecutor for
        kind=ixos. The returned executors/adapters dicts skip those nodes."""
        from fabricgym._infrastructure.fabric.physical_deployer import build_node_executors

        bound = _bound_with_ixos_chassis()
        executors, adapters = build_node_executors(bound, _ixos_credential_store())

        assert "leaf1" in executors
        assert "aresone1" not in executors
        assert "aresone1" not in adapters

    def test_build_deployed_nodes_synthesizes_ixos_deployed_node(self) -> None:
        """_build_deployed_nodes must not crash when executors[ixos_name] is
        absent, and must produce a DeployedNode whose control_address comes
        from bnode.host and whose executor.type == 'ixos'."""
        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.physical_deployer import (
            PhysicalPlatformDeployer,
            build_node_executors,
        )

        bound = _bound_with_ixos_chassis()
        executors, _ = build_node_executors(bound, _ixos_credential_store())
        plan = AddressPlan()
        # Only leaf has an allocation; ixos chassis carries no IP.
        plan.set_ip("leaf1", "Ethernet0", "10.0.0.0", 31)

        deployed_nodes = PhysicalPlatformDeployer._build_deployed_nodes(
            bound, plan, executors, observed_hostnames={}
        )
        deployed_by_name = {n.name: n for n in deployed_nodes}

        # ixos node is still present in the deployed topology, with
        # control_address sourced from BoundNode.host.
        assert "aresone1" in deployed_by_name
        ixos_node = deployed_by_name["aresone1"]
        assert ixos_node.kind == "ixos"
        assert ixos_node.control_address == "aresone1.test.local"
        # Synthesized executor carries type="ixos" rather than "ssh".
        assert ixos_node.executor.type == "ixos"
        # And the chassis interface is present (port "1.1.1") so downstream
        # consumers can iterate logical ports without special-casing.
        assert [i.name for i in ixos_node.interfaces] == ["1.1.1"]

    def test_build_deployed_nodes_copies_telemetry_onto_every_node(self) -> None:
        """Both DeployedNode sites, the SSH node and the synthesized IxOS node,
        carry the bound node's telemetry declaration: a dropped copy would
        leave None, which the run refuses as built before declarations."""
        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.physical_deployer import (
            PhysicalPlatformDeployer,
            build_node_executors,
        )

        base = _bound_with_ixos_chassis()
        declared = {"leaf1": ["gnmi"], "aresone1": []}
        bound = base.model_copy(
            update={
                "nodes": [n.model_copy(update={"telemetry": declared[n.name]}) for n in base.nodes]
            }
        )
        executors, _ = build_node_executors(bound, _ixos_credential_store())
        plan = AddressPlan()
        plan.set_ip("leaf1", "Ethernet0", "10.0.0.0", 31)

        deployed_nodes = PhysicalPlatformDeployer._build_deployed_nodes(
            bound, plan, executors, observed_hostnames={}
        )

        assert [n.name for n in deployed_nodes] == [n.name for n in bound.nodes]
        for deployed, bnode in zip(deployed_nodes, bound.nodes, strict=True):
            assert deployed.telemetry == bnode.telemetry, deployed.name
        assert [n.telemetry for n in deployed_nodes] == [["gnmi"], []]

    def test_build_deployed_nodes_stamps_observed_hostname(self) -> None:
        """observed_hostnames flows into DeployedNode.hostname for SSH-reachable
        nodes; the ixos chassis node (never probed) stays None."""
        from fabricgym._infrastructure.fabric.addressing import AddressPlan
        from fabricgym._infrastructure.fabric.physical_deployer import (
            PhysicalPlatformDeployer,
            build_node_executors,
        )

        bound = _bound_with_ixos_chassis()
        executors, _ = build_node_executors(bound, _ixos_credential_store())
        plan = AddressPlan()
        plan.set_ip("leaf1", "Ethernet0", "10.0.0.0", 31)

        deployed_nodes = PhysicalPlatformDeployer._build_deployed_nodes(
            bound, plan, executors, observed_hostnames={"leaf1": "leaf-a"}
        )
        deployed_by_name = {n.name: n for n in deployed_nodes}

        assert deployed_by_name["leaf1"].hostname == "leaf-a"
        assert deployed_by_name["aresone1"].hostname is None


@pytest.mark.unit
class TestControlAddressDialing:
    """Executors must dial control_address when set, falling back to host otherwise."""

    def test_executor_dials_control_address_when_set(self) -> None:
        """When BoundNode.control_address is set, executor.host must be that address."""
        from fabricgym._infrastructure.fabric.physical_deployer import build_node_executors

        bound = _bound_with_vrf_host()
        bound.nodes[0].control_address = "192.0.2.10"
        executors, _ = build_node_executors(bound, _vrf_credential_store())
        assert executors[bound.nodes[0].name].host == "192.0.2.10"

    def test_executor_dials_host_when_no_control_address(self) -> None:
        """When BoundNode.control_address is None, executor.host must be the hostname."""
        from fabricgym._infrastructure.fabric.physical_deployer import build_node_executors

        bound = _bound_with_vrf_host()
        executors, _ = build_node_executors(bound, _vrf_credential_store())
        assert executors[bound.nodes[0].name].host == "leaf-a.test.local"


def _bound_with_one_switch(host: str) -> BoundTopology:
    return BoundTopology(
        name="one-switch-bound",
        template="clos",
        params={},
        platform="physical",
        nodes=[
            BoundNode(
                name="switch1",
                role=NodeRole.LEAF,
                tier=2,
                profile="p",
                kind="sonic",
                nos_version="1",
                host=host,
                credential_ref="sonic-admin",
                interfaces=[],
            ),
        ],
        links=[],
    )


@pytest.mark.unit
class TestPriorHostnameCheck:
    """Compares live hostnames of IP-only-bound nodes against the previous
    deploy's record; name-bound nodes are excluded (already covered by the
    live hostname validation in DriftChecker)."""

    def test_ip_only_node_mismatch_raises(self):
        bound = _bound_with_one_switch(host="192.0.2.10")
        with pytest.raises(DriftError, match="reported 'old-name' .* reports 'new-name'"):
            check_prior_hostnames(
                bound, observed={"switch1": "new-name"}, prior={"switch1": "old-name"}, force=False
            )

    def test_force_overrides(self):
        bound = _bound_with_one_switch(host="192.0.2.10")
        check_prior_hostnames(
            bound, observed={"switch1": "new-name"}, prior={"switch1": "old-name"}, force=True
        )

    def test_name_bound_node_is_not_checked_here(self):
        # Named nodes are covered by the live hostname validation, not the record.
        bound = _bound_with_one_switch(host="leaf-a.example.com")
        check_prior_hostnames(
            bound, observed={"switch1": "other"}, prior={"switch1": "old"}, force=False
        )

    def test_matching_or_missing_prior_passes(self):
        bound = _bound_with_one_switch(host="192.0.2.10")
        check_prior_hostnames(bound, observed={"switch1": "n"}, prior={"switch1": "n"}, force=False)
        check_prior_hostnames(bound, observed={"switch1": "n"}, prior={}, force=False)


def _platform_with_source(source: str) -> PlatformMapping:
    """`_make_platform()` (pools included) with its `addressing.source` swapped."""
    mapping = _make_platform()
    return mapping.model_copy(
        update={"addressing": mapping.addressing.model_copy(update={"source": source})}
    )


@pytest.mark.unit
class TestSiteAddressingModeOnDeploy:
    """The bound's recorded `addressing_source` (the site's `mode:`) wins over
    the platform file's `source` (docs/site/contributing/design/addressing.md#sources)."""

    def _deploy(
        self, platform_source: str, bound_source: str | None, bound: BoundTopology | None = None
    ) -> MagicMock:
        """Deploy *bound* (default `_make_bound()`) with everything below the
        source decision mocked; return the probe_all mock."""
        bound = (bound or _make_bound()).model_copy(update={"addressing_source": bound_source})
        deployer = PhysicalPlatformDeployer(
            mapping=_platform_with_source(platform_source),
            credential_store=_make_credential_store(),
        )
        with (
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
                side_effect=lambda b, **kw: b,
            ) as probe,
            patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker") as drift,
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.get_adapter",
                return_value=physical_mock_adapter(),
            ),
            patch(
                "fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor"
            ) as executor_cls,
        ):
            drift.return_value.verify.return_value = {}
            executor_cls.return_value.execute_batch.return_value = True
            self.deployed = deployer.deploy(bound)
        return probe

    def test_site_mode_none_skips_the_l3_probe(self) -> None:
        probe = self._deploy("adopt", "none")
        probe.assert_not_called()

    def test_site_mode_adopt_probes_on_a_none_platform(self) -> None:
        probe = self._deploy("none", "adopt")
        probe.assert_called_once()

    def test_no_site_mode_keeps_the_platform_source(self) -> None:
        self._deploy("none", None).assert_not_called()
        self._deploy("adopt", None).assert_called_once()

    def test_site_mode_none_refuses_routing_on_an_adopt_platform(self) -> None:
        """Without the override this bound fails the null-L3 gate instead
        (host1 runs BGP with no ASN): the platform's `adopt` was used."""
        bound = _make_bound().model_copy(update={"addressing_source": "none"})
        bound = bound.model_copy(
            update={
                "nodes": [
                    n.model_copy(update={"routing": ["frr-bgp"]}) if n.name == "host1" else n
                    for n in bound.nodes
                ]
            }
        )
        deployer = PhysicalPlatformDeployer(
            mapping=_platform_with_source("adopt"), credential_store=_make_credential_store()
        )
        with pytest.raises(DeployValidationHalt, match="source: none"):
            deployer.deploy(bound)

    def test_site_mode_none_declares_addressing(self) -> None:
        """The deployed file's declared-addressing block follows the site's
        mode too: present on `none`, never on the platform's `adopt`."""
        bound = _make_bound()
        nodes = [
            n.model_copy(
                update={
                    "interfaces": [
                        i.model_copy(update={"ip": f"198.51.100.{k + 1}", "prefix_len": 24})
                        for i in n.interfaces
                    ]
                }
            )
            for k, n in enumerate(bound.nodes)
        ]
        self._deploy("adopt", "none", bound.model_copy(update={"nodes": nodes}))
        assert self.deployed.addressing is not None
        assert {(link.node, link.ip) for link in self.deployed.addressing.links} == {
            ("host1", "198.51.100.1"),
            ("host2", "198.51.100.2"),
        }

    def test_site_mode_allocate_deploys_without_platform_pools(self) -> None:
        """A site `mode: allocate` over spec-carried pools builds with every
        interface stamped; the platform file has no pools, and deploy must
        take the plan from the bound instead of re-reading them."""
        base = _make_bound()
        stamped = {}
        nodes = []
        k = 0
        for n in base.nodes:
            ifaces = []
            for i in n.interfaces:
                k += 1
                stamped[(n.name, i.name)] = f"198.51.100.{k}"
                ifaces.append(i.model_copy(update={"ip": f"198.51.100.{k}", "prefix_len": 31}))
            nodes.append(n.model_copy(update={"interfaces": ifaces}))
        bound = base.model_copy(update={"nodes": nodes, "addressing_source": "allocate"})
        mapping = _make_platform().model_copy(
            update={"addressing": AddressingConfig(source="adopt")}
        )
        deployer = PhysicalPlatformDeployer(
            mapping=mapping, credential_store=_make_credential_store()
        )
        with (
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
                side_effect=lambda b, **kw: b,
            ),
            patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker") as drift,
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.get_adapter",
                return_value=physical_mock_adapter(),
            ),
            patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor"),
        ):
            drift.return_value.verify.return_value = {}
            deployed = deployer.deploy(bound)
        assert {(n.name, i.name): i.ip for n in deployed.nodes for i in n.interfaces} == stamped
        hosts = {n.name: n for n in deployed.nodes if n.name.startswith("host")}
        # Satisfied by _build_deployed_nodes reading the host's interfaces[0].ip;
        # host seeding in address_plan_from_bound is covered by
        # test_address_plan_from_bound_seeds_host_fabric_ip.
        assert {name: n.fabric_ip for name, n in hosts.items()} == {
            "host1": stamped[("host1", "eth1")],
            "host2": stamped[("host2", "eth1")],
        }


class TestAllocateGuard:
    """An allocate deploy refuses to configure the bound's addresses over a
    device whose live L3 differs (docs/site/contributing/design/addressing.md#deploy-per-source)."""

    @staticmethod
    def _bound() -> BoundTopology:
        def node(name: str, role: NodeRole, tier: int, peer: str, k: int) -> BoundNode:
            return BoundNode(
                name=name,
                role=role,
                tier=tier,
                profile="p",
                kind="sonic",
                nos_version="202012",
                interfaces=[
                    BoundInterface(
                        name="Ethernet0",
                        port_index=1,
                        peer=peer,
                        peer_port="Ethernet0",
                        ip=f"198.51.100.{k}",
                        prefix_len=31,
                    ),
                    BoundInterface(
                        name="Ethernet4",
                        port_index=2,
                        peer=peer,
                        peer_port="Ethernet4",
                        ip=f"198.51.100.{k + 10}",
                        prefix_len=31,
                    ),
                ],
                global_config=[],
                interface_config={},
                defaults={},
                credential_ref="host-cred",
                host=f"192.168.1.{k}",
                bgp_asn=65000 + k,
                router_id=f"203.0.113.{k}",
            )

        return BoundTopology(
            name="test-phys",
            template="clos",
            params={},
            platform="physical",
            addressing_source="allocate",
            nodes=[
                node("leaf1", NodeRole.LEAF, 0, "spine1", 1),
                node("spine1", NodeRole.SPINE, 1, "leaf1", 2),
            ],
            links=[
                BoundLink(
                    src_node="leaf1", src_port="Ethernet0", dst_node="spine1", dst_port="Ethernet0"
                ),
                BoundLink(
                    src_node="leaf1", src_port="Ethernet4", dst_node="spine1", dst_port="Ethernet4"
                ),
            ],
        )

    @staticmethod
    def _live(bound: BoundTopology, edit) -> BoundTopology:
        """A probe result: *edit(node) -> BoundNode* applied to each node."""
        return bound.model_copy(update={"nodes": [edit(n) for n in bound.nodes]})

    def _adapter(self, live_edit) -> MagicMock:
        """A mock adapter whose desired-scope discovery reports the same live
        L3 the probe does, so the merge diff is non-empty exactly where the
        device lacks (or differs on) an address -- and a push gets planned."""
        live = {n.name: n for n in self._live(self._bound(), live_edit).nodes}

        def discover(executor: object, desired: NodeDesiredState) -> LiveNodeState:
            node = live[desired.node]
            ifaces = {i.name: i for i in node.interfaces}
            return LiveNodeState(
                interfaces={
                    i.name: DesiredInterface(
                        name=i.name,
                        mtu=i.mtu,
                        admin_up=i.admin_up,
                        ip=ifaces[i.name].ip,
                        prefix_len=ifaces[i.name].prefix_len,
                    )
                    for i in desired.interfaces
                },
                vlans=list(desired.vlans),
                vlan_members=list(desired.vlan_members),
                svis=list(desired.svis),
                qos_live={},
            )

        adapter = physical_mock_adapter()
        adapter.discover_desired_scope.side_effect = discover
        adapter.plan_merge_commands.return_value = MergeCommandPlan(commands=["true"], save=False)
        return adapter

    def _deploy(
        self,
        live_edit,
        *,
        force: bool = False,
        adapter: MagicMock | None = None,
        bound: BoundTopology | None = None,
    ):
        """Deploy the allocate bound against a probe built by *live_edit*;
        return the adapter so tests can check what was planned or written."""
        bound = bound or self._bound()
        adapter = adapter or self._adapter(live_edit)
        deployer = PhysicalPlatformDeployer(
            mapping=_make_platform().model_copy(
                update={"addressing": AddressingConfig(source="adopt")}
            ),
            credential_store=_make_credential_store(),
        )
        with (
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
                side_effect=lambda b, **kw: self._live(b, live_edit),
            ),
            patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker") as drift,
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.get_adapter",
                return_value=adapter,
            ),
            patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor"),
        ):
            drift.return_value.verify.return_value = {}
            deployer.deploy(bound, force=force)
        return adapter

    @staticmethod
    def _unset(node: BoundNode) -> BoundNode:
        return node.model_copy(
            update={
                "bgp_asn": None,
                "router_id": None,
                "interfaces": [
                    i.model_copy(update={"ip": None, "prefix_len": None}) for i in node.interfaces
                ],
            }
        )

    @staticmethod
    def _other_address(node: BoundNode) -> BoundNode:
        if node.name != "leaf1":
            return node
        first, *rest = node.interfaces
        return node.model_copy(
            update={
                "interfaces": [first.model_copy(update={"ip": "10.9.9.1", "prefix_len": 31}), *rest]
            }
        )

    def test_fresh_device_deploys(self) -> None:
        from structlog.testing import capture_logs

        with capture_logs() as logs:
            adapter = self._deploy(self._unset)
        # The diff is non-empty (every stamped interface and both BGP
        # identities differ from the unset live side) but carries no conflict.
        events = [e for e in logs if e["event"] == "deploy_apply_with_diff"]
        assert len(events) == 1
        assert events[0]["iface_changes"] == 4
        assert events[0]["bgp_changes"] == 2
        assert events[0]["forced"] is False
        # ...and the push was planned for both switches, adding every address.
        planned = {
            call.args[1].node: {
                (op.key, op.kind, op.before, op.after)
                for op in call.args[0].ops
                if op.table == "interface_ip"
            }
            for call in adapter.plan_merge_commands.call_args_list
        }
        assert planned == {
            "leaf1": {
                ("Ethernet0", "create", None, "198.51.100.1/31"),
                ("Ethernet4", "create", None, "198.51.100.11/31"),
            },
            "spine1": {
                ("Ethernet0", "create", None, "198.51.100.2/31"),
                ("Ethernet4", "create", None, "198.51.100.12/31"),
            },
        }

    def test_live_matches_bound_deploys(self) -> None:
        from structlog.testing import capture_logs

        with capture_logs() as logs:
            adapter = self._deploy(lambda n: n)
        # Nothing differs anywhere: no conflict, no warning, nothing to push --
        # the deploy ends in the no-change short circuit.
        assert [e for e in logs if e["event"] == "deploy_apply_with_diff"] == []
        assert [e["event"] for e in logs if e["event"].startswith("deploy_short_circuit")] == [
            "deploy_short_circuit_no_changes"
        ]
        adapter.plan_merge_commands.assert_not_called()

    def test_redeploy_of_a_build_stamped_bound_does_not_halt(self) -> None:
        # Build stamps router_id from the node's first interface (also after
        # addressing.links overrides), and deploy renders `bgp router-id` from
        # that same interface; a second deploy therefore observes exactly
        # (asn, interfaces[0].ip) live and must not see a conflict.
        base = self._bound()
        bound = base.model_copy(
            update={
                "nodes": [
                    n.model_copy(update={"router_id": n.interfaces[0].ip}) for n in base.nodes
                ]
            }
        )

        def as_deploy_rendered(node: BoundNode) -> BoundNode:
            return node.model_copy(update={"router_id": node.interfaces[0].ip})

        adapter = self._deploy(as_deploy_rendered, bound=bound)
        adapter.plan_merge_commands.assert_not_called()

    def test_differing_live_address_halts(self) -> None:
        with pytest.raises(DeployDriftHalt) as exc:
            self._deploy(self._other_address)
        msg = str(exc.value)
        assert "  ~ leaf1:Ethernet0  bound=('198.51.100.1', 31)  observed=('10.9.9.1', 31)" in msg
        assert "leaf1:Ethernet4" not in msg
        assert "spine1" not in msg
        assert "source: allocate" in msg
        assert "--force" in msg

    def test_differing_live_bgp_halts(self) -> None:
        def edit(n: BoundNode) -> BoundNode:
            return n.model_copy(update={"bgp_asn": 65099}) if n.name == "spine1" else n

        with pytest.raises(DeployDriftHalt) as exc:
            self._deploy(edit)
        msg = str(exc.value)
        assert (
            "  ~ spine1 bgp  bound=(65002, '203.0.113.2')  observed=(65099, '203.0.113.2')" in msg
        )
        assert "leaf1" not in msg
        assert "source: allocate" in msg
        # FRR rejects `router bgp <asn>` while another ASN runs, so --force
        # cannot fix an ASN difference; the message says to clear BGP first.
        assert "--force` cannot replace a running BGP ASN" in msg

    def test_router_id_only_bgp_conflict_omits_the_asn_line(self) -> None:
        def edit(n: BoundNode) -> BoundNode:
            return n.model_copy(update={"router_id": "10.9.9.2"}) if n.name == "spine1" else n

        with pytest.raises(DeployDriftHalt) as exc:
            self._deploy(edit)
        msg = str(exc.value)
        assert "  ~ spine1 bgp  bound=(65002, '203.0.113.2')  observed=(65002, '10.9.9.2')" in msg
        assert "--force" in msg
        assert "cannot replace a running BGP ASN" not in msg

    def test_halt_writes_nothing(self) -> None:
        adapter = self._adapter(self._other_address)
        with pytest.raises(DeployDriftHalt):
            self._deploy(self._other_address, adapter=adapter)
        adapter.plan_merge_commands.assert_not_called()
        adapter.fetch_config_snapshot.assert_not_called()

    def test_force_deploys_over_conflict(self) -> None:
        from structlog.testing import capture_logs

        with capture_logs() as logs:
            adapter = self._deploy(self._other_address, force=True)
        events = [e for e in logs if e["event"] == "deploy_apply_with_diff"]
        assert len(events) == 1
        assert events[0]["iface_changes"] == 1
        assert events[0]["forced"] is True
        # The push was planned: leaf1's differing address is overwritten.
        (call,) = adapter.plan_merge_commands.call_args_list
        diff, desired = call.args
        assert desired.node == "leaf1"
        assert [(o.key, o.kind, o.before, o.after) for o in diff.ops] == [
            ("Ethernet0", "modify", "10.9.9.1/31", "198.51.100.1/31")
        ]


def test_law_changes_log_deletes_with_their_before() -> None:
    import structlog.testing

    from fabricgym._domain.fabric.desired import MergeOp, StateDiff
    from fabricgym._infrastructure.fabric.physical_deployer import log_law_changes

    diff = StateDiff(
        ops=[
            MergeOp(kind="create", table="vlan", key="3", after="present"),
            MergeOp(
                kind="delete",
                table="router_interface",
                key="Ethernet0",
                before="bare",
                after="absent",
            ),
        ]
    )
    with structlog.testing.capture_logs() as captured:
        log_law_changes("spine1", diff)
    removes = [e for e in captured if e.get("event") == "deploy_law_remove"]
    assert [(e["node"], e["table"], e["key"], e["before"]) for e in removes] == [
        ("spine1", "router_interface", "Ethernet0", "bare")
    ]
    assert not [e for e in captured if e.get("event") == "deploy_law_overwrite"]
