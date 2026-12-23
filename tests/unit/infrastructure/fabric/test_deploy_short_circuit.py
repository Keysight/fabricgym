from unittest.mock import MagicMock, patch

from fabricgym._domain.fabric.desired import DesiredInterface, LiveNodeState
from tests.platform_helpers import ROLE_DEFAULTS
from tests.unit.infrastructure.fabric.helpers import (
    bound_two_node,
    matching_adapter,
    with_sonic_apply,
)


class TestDeployShortCircuit:
    def test_no_diff_no_commands_pushed(self):
        from fabricgym._domain.fabric.platform import AddressingConfig, PlatformMapping
        from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer

        bound = bound_two_node()
        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="physical",
            addressing=AddressingConfig(source="adopt"),
            kind_mappings={},
        )
        cred_store = MagicMock()
        deployer = PhysicalPlatformDeployer(platform, cred_store)

        spine_ex = MagicMock()
        leaf_ex = MagicMock()
        # Mock executors + adapter so probe_all returns the same bound (no diff)
        with (
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.build_node_executors"
            ) as mock_be,
            patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker") as mock_dc,
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
                return_value=bound,
            ),
        ):
            mock_be.return_value = (
                {"spine1": spine_ex, "leaf1": leaf_ex},
                {"spine1": matching_adapter(), "leaf1": matching_adapter()},
            )
            mock_dc.return_value.verify.return_value = {}

            deployed = deployer.deploy(bound)

        # Verify NO ssh_run_command-style mutations were dispatched on the executors.
        spine_ex.execute_batch.assert_not_called()
        leaf_ex.execute_batch.assert_not_called()
        assert deployed.state.value == "deployed"
        assert deployed.platform == "physical"
        # Both nodes should be in the deployed topology
        assert {n.name for n in deployed.nodes} == {"spine1", "leaf1"}
        # The bound's L3 should be reflected in the deployed nodes
        assert any(i.ip == "10.0.0.0" for n in deployed.nodes for i in n.interfaces)


class TestMergeDiffPreventsFalseShortCircuit:
    """Fix 3: an empty L3 diff on an adopt/allocate platform must not mask a
    non-empty merge-mode (L2/QoS) diff -- the widened short-circuit only
    fires when BOTH are empty."""

    def test_l3_diff_empty_but_merge_diff_nonempty_does_not_short_circuit(self):
        from fabricgym._domain.fabric.platform import AddressingConfig, PlatformMapping
        from fabricgym._infrastructure.fabric.nos_adapter import MergeCommandPlan
        from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer

        bound = bound_two_node()
        # Give spine1 a desired MTU -- the merge-mode diff has something to
        # reconcile even though L3 (ip/prefix_len, checked by compute_adopt_diff)
        # is already an exact match (probe_all returns this same bound below).
        bound = bound.model_copy(
            update={
                "nodes": [
                    bound.nodes[0].model_copy(update={"defaults": {"mtu": 9000}}),
                    bound.nodes[1],
                ]
            }
        )

        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="physical",
            addressing=AddressingConfig(source="adopt"),
            kind_mappings={},
        )
        deployer = PhysicalPlatformDeployer(platform, MagicMock())

        spine_ex = MagicMock()
        leaf_ex = MagicMock()

        # First discover_desired_scope call (pass 1) sees mtu=1500 (diverges
        # from desired 9000); the second (post-apply verify) sees 9000, as
        # if plan_merge_commands's push worked.
        spine_mtu_calls = iter([1500, 9000])

        def _spine_live(executor: object, desired) -> LiveNodeState:  # type: ignore[no-untyped-def]
            return LiveNodeState(
                interfaces={
                    i.name: DesiredInterface(
                        name=i.name,
                        mtu=next(spine_mtu_calls),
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

        spine_adapter = with_sonic_apply(MagicMock())
        spine_adapter.wrap_session.side_effect = lambda cmds: cmds
        spine_adapter.fetch_config_snapshot.return_value = {}
        spine_adapter.discover_desired_scope.side_effect = _spine_live
        spine_adapter.plan_merge_commands.return_value = MergeCommandPlan(
            pre_commands=[], commands=["sudo config interface mtu Eth0 9000"], native=None
        )
        # leaf1 has no mtu authored -- its merge diff is empty regardless.
        leaf_adapter = matching_adapter()

        with (
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.build_node_executors"
            ) as mock_be,
            patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker") as mock_dc,
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
                return_value=bound,
            ),
            # Routing ("bgp") isn't under test here -- avoid loading the real
            # config template, same as test_force_proceeds_with_diff.
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.PhysicalRenderer.render_routing_only",
                return_value=[],
            ),
        ):
            mock_be.return_value = (
                {"spine1": spine_ex, "leaf1": leaf_ex},
                {"spine1": spine_adapter, "leaf1": leaf_adapter},
            )
            mock_dc.return_value.verify.return_value = {}

            deployed = deployer.deploy(bound, force=True)

        # The old (pre-Fix-3) code would have short-circuited here on the
        # empty L3 diff alone and never called plan_merge_commands at all.
        spine_adapter.plan_merge_commands.assert_called_once()
        spine_ex.execute_batch.assert_any_call(["sudo config interface mtu Eth0 9000"])
        assert deployed.state.value == "deployed"


import pytest  # noqa: E402 (already imported at top; re-export makes test collection happy)


class TestDeployHaltOnAdoptDrift:
    def test_halts_with_diff_on_source_adopt(self):
        from fabricgym._domain.fabric.platform import AddressingConfig, PlatformMapping
        from fabricgym._infrastructure.fabric.physical_deployer import (
            DeployDriftHalt,
            PhysicalPlatformDeployer,
        )

        bound = bound_two_node()
        # Build "discovered" with diverged spine1.Eth0 IP
        new_spine = bound.nodes[0].model_copy(
            update={
                "interfaces": [
                    bound.nodes[0]
                    .interfaces[0]
                    .model_copy(update={"ip": "32.0.0.0", "prefix_len": 24})
                ],
            }
        )
        discovered = bound.model_copy(update={"nodes": [new_spine, bound.nodes[1]]})

        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="physical",
            addressing=AddressingConfig(source="adopt"),
            kind_mappings={},
        )
        deployer = PhysicalPlatformDeployer(platform, MagicMock())

        spine_ex = MagicMock()
        leaf_ex = MagicMock()
        with (
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.build_node_executors"
            ) as mock_be,
            patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker"),
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
                return_value=discovered,
            ),
        ):
            mock_be.return_value = (
                {"spine1": spine_ex, "leaf1": leaf_ex},
                {"spine1": MagicMock(), "leaf1": MagicMock()},
            )
            with pytest.raises(DeployDriftHalt) as exc_info:
                deployer.deploy(bound)
        assert "spine1" in str(exc_info.value)
        spine_ex.execute_batch.assert_not_called()
        leaf_ex.execute_batch.assert_not_called()

    def test_force_proceeds_with_diff(self):
        from fabricgym._domain.fabric.platform import AddressingConfig, PlatformMapping
        from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer
        from fabricgym._infrastructure.fabric.physical_renderer import NodeCommandPlan

        bound = bound_two_node()
        new_spine = bound.nodes[0].model_copy(
            update={
                "interfaces": [
                    bound.nodes[0]
                    .interfaces[0]
                    .model_copy(update={"ip": "32.0.0.0", "prefix_len": 24})
                ],
            }
        )
        discovered = bound.model_copy(update={"nodes": [new_spine, bound.nodes[1]]})

        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="physical",
            addressing=AddressingConfig(source="adopt"),
            kind_mappings={},
        )
        deployer = PhysicalPlatformDeployer(platform, MagicMock())

        spine_ex = MagicMock()
        leaf_ex = MagicMock()

        # Merge-mode desired state matches live exactly on this fixture --
        # this test exercises the (unrelated) L3 adopt force-apply path, not
        # the merge-mode diff, so the merge loop should be a no-op.
        spine_adapter = matching_adapter()
        leaf_adapter = matching_adapter()

        fake_cmd_plans = [
            NodeCommandPlan(
                node_name="spine1",
                credential_ref="x",
                control_address="rv",
                commands=["configure terminal", "ip address 10.0.0.0/31"],
                save_command="write memory",
            ),
        ]
        with (
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.build_node_executors"
            ) as mock_be,
            patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker") as mock_dc_cls,
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
                return_value=discovered,
            ),
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.PhysicalRenderer.render_routing_only",
                return_value=fake_cmd_plans,
            ),
        ):
            mock_be.return_value = (
                {"spine1": spine_ex, "leaf1": leaf_ex},
                {"spine1": spine_adapter, "leaf1": leaf_adapter},
            )
            mock_dc_cls.return_value.verify.return_value = {}
            deployed = deployer.deploy(bound, force=True)
            assert deployed.state.value == "deployed"
            # execute_batch was called (mutating commands pushed) on at least one executor
            assert spine_ex.execute_batch.called or leaf_ex.execute_batch.called


class TestDeployRecordsBoundSourceHash:
    def test_physical_deploy_records_hash(self):
        from fabricgym._domain.fabric.platform import AddressingConfig, PlatformMapping
        from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer

        bound = bound_two_node()
        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="physical",
            addressing=AddressingConfig(source="adopt"),
            kind_mappings={},
        )
        deployer = PhysicalPlatformDeployer(platform, MagicMock())

        with (
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.build_node_executors"
            ) as mock_be,
            patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker") as mock_dc_cls,
            patch(
                "fabricgym._infrastructure.fabric.physical_deployer.probe_all",
                return_value=bound,
            ),
        ):
            mock_be.return_value = (
                {"spine1": MagicMock(), "leaf1": MagicMock()},
                {"spine1": matching_adapter(), "leaf1": matching_adapter()},
            )
            mock_dc_cls.return_value.verify.return_value = {}
            deployed = deployer.deploy(bound)
        assert deployed.bound_source_hash == bound.content_hash()
