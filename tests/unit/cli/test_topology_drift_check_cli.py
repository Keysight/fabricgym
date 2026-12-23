"""Unit tests for `fabricgym fabric drift` (formerly `topology drift-check`)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from tests.fabric_paths_helpers import library_only


@pytest.fixture(autouse=True)
def _hermetic_fabric_paths(monkeypatch):
    """Don't let a developer's real config/labs.yaml leak into these tests."""
    library_only(monkeypatch)


runner = CliRunner()


def _write_credentials(path: Path) -> None:
    path.write_text(
        """\
file_kind: credentials
credentials:
  sonic-admin:
    method: password
    username: admin
    password: changeme
"""
    )


def _write_deployed(path: Path, *, key: str = "deploy_baselines") -> None:
    """A minimal deployed topology carrying a stashed render anchor for leaf-a."""
    path.write_text(
        f"""\
file_kind: deployed_topology
name: drift-test
state: deployed
platform: physical
nodes: []
links: []
platform_stash:
  physical:
    {key}:
      leaf-a:
        AAA:
          authentication:
            login: local
"""
    )


def _make_bound() -> BoundTopology:
    """Two-node bound: one spine + one leaf with a single cable between them.

    Interfaces are populated with L3 so validate_bound_l3 passes.
    """
    return BoundTopology(
        name="drift-test",
        template="clos",
        params={},
        platform="physical",
        nodes=[
            BoundNode(
                name="spine-a",
                role=NodeRole.SPINE,
                tier=1,
                profile="p",
                kind="sonic",
                nos_version="1",
                host="spine-a.test.local",
                credential_ref="sonic-admin",
                interfaces=[
                    BoundInterface(
                        name="Ethernet96",
                        port_index=1,
                        peer="leaf-a",
                        peer_port="Ethernet96",
                        ip="10.0.0.0",
                        prefix_len=31,
                    )
                ],
            ),
            BoundNode(
                name="leaf-a",
                role=NodeRole.LEAF,
                tier=2,
                profile="p",
                kind="sonic",
                nos_version="1",
                host="leaf-a.test.local",
                credential_ref="sonic-admin",
                interfaces=[
                    BoundInterface(
                        name="Ethernet96",
                        port_index=1,
                        peer="spine-a",
                        peer_port="Ethernet96",
                        ip="10.0.0.1",
                        prefix_len=31,
                    )
                ],
            ),
        ],
        links=[
            BoundLink(
                src_node="spine-a",
                src_port="Ethernet96",
                dst_node="leaf-a",
                dst_port="Ethernet96",
            )
        ],
    )


class TestTopologyDriftCheckCLI:
    def test_drift_check_passes_returns_zero(self, tmp_path):
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                ],
            )

        assert result.exit_code == 0, f"stdout: {result.stdout}\nexc: {result.exception}"
        # verify must have been called
        drift_cls.return_value.verify.assert_called_once()

    def test_drift_check_leaves_bundle_validation_to_build_and_deploy(self, tmp_path):
        """drift is read-only: a bound the deployer accepts is never refused
        for bundles here (a custom-named physical platform has a deployer
        name drift cannot derive from the platform name)."""
        from fabricgym._cli.fabric import fabric_app as topology_app
        from fabricgym._infrastructure.fabric.bound_validation import BundleUnsupported

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
            patch(
                "fabricgym._infrastructure.fabric.bound_validation.validate_bundles",
                side_effect=BundleUnsupported("would bundle"),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            result = runner.invoke(
                topology_app,
                ["drift", "--topology", str(bound_path), "--credentials", str(creds_path)],
            )

        assert result.exit_code == 0, f"stdout: {result.stdout}\nexc: {result.exception}"

    def test_drift_check_fails_returns_one_with_message(self, tmp_path):
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
        ):
            drift_cls.return_value.verify.side_effect = ValueError(
                "LLDP drift on 2 endpoint(s):\n  - leaf-a:Ethernet96 has no LLDP neighbor\n"
            )
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                ],
            )

        assert result.exit_code != 0
        combined = (result.stdout or "") + (result.stderr or "")
        assert "drift" in combined.lower()

    def test_missing_credential_in_store_errors(self, tmp_path):
        """A bound with credential_ref not in the credential store fails with a clear message."""
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        bound = _make_bound()
        # Inject a bogus credential ref on one node.
        bound = bound.model_copy(
            update={
                "nodes": [
                    bound.nodes[0].model_copy(update={"credential_ref": "not-in-store"}),
                    bound.nodes[1],
                ]
            }
        )
        bound.save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        result = runner.invoke(
            topology_app,
            [
                "drift",
                "--topology",
                str(bound_path),
                "--credentials",
                str(creds_path),
            ],
        )

        assert result.exit_code != 0
        combined = (result.stdout or "") + (result.stderr or "")
        if result.exception is not None:
            combined += repr(result.exception)
        assert "not-in-store" in combined or "credential" in combined.lower()

    def test_topology_arg_is_required(self):
        from fabricgym._cli.fabric import fabric_app as topology_app

        result = runner.invoke(topology_app, ["drift"])
        assert result.exit_code != 0

    def test_platform_flag_removed_rejects_unknown_option(self, tmp_path):
        """--platform flag has been removed; passing it must fail with 'No such option'."""
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        result = runner.invoke(
            topology_app,
            [
                "drift",
                "--topology",
                str(bound_path),
                "--credentials",
                str(creds_path),
                "--platform",
                "some-platform",
            ],
        )

        assert result.exit_code != 0
        combined = (result.stdout or "") + (result.stderr or "")
        assert "no such option" in combined.lower() or "platform" in combined.lower()

    def test_desired_flag_clean_passes_and_reports_check(self, tmp_path):
        """--desired with no drift exits 0 and mentions desired-state in the summary."""
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            drift_cls.return_value.verify_desired.return_value = []
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                    "--desired",
                ],
            )

        assert result.exit_code == 0, f"stdout: {result.stdout}\nexc: {result.exception}"
        drift_cls.return_value.verify_desired.assert_called_once()
        assert "desired-state" in result.stdout

    def test_desired_flag_drift_exits_nonzero_with_lines(self, tmp_path):
        """--desired with drift lines exits non-zero and prints every line."""
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            drift_cls.return_value.verify_desired.return_value = [
                "leaf-a: vlan_member 3|Ethernet0 live=absent desired=untagged"
            ]
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                    "--desired",
                ],
            )

        assert result.exit_code != 0
        assert "vlan_member 3|Ethernet0" in result.stdout

    def test_deployed_surfaces_attestation_lines_and_exits_nonzero(self, tmp_path):
        """--desired --deployed appends full-file attestation drift to the report."""
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)
        deployed_path = tmp_path / "deployed.yaml"
        _write_deployed(deployed_path)

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            drift_cls.return_value.verify_desired.return_value = []
            drift_cls.return_value.verify_attestation.return_value = [
                "leaf-a: AAA|authentication: live={'login': 'tacacs+'} intended={'login': 'local'}"
            ]
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                    "--desired",
                    "--deployed",
                    str(deployed_path),
                ],
            )

        assert result.exit_code != 0
        assert "AAA|authentication" in result.stdout
        # The stashed render anchors must be handed straight through.
        baselines = drift_cls.return_value.verify_attestation.call_args.args[3]
        assert baselines == {"leaf-a": {"AAA": {"authentication": {"login": "local"}}}}

    def test_deployed_clean_attestation_passes(self, tmp_path):
        """--deployed with no attestation drift exits 0 and names the check."""
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)
        deployed_path = tmp_path / "deployed.yaml"
        # Legacy stash key must still be honored.
        _write_deployed(deployed_path, key="config_baselines")

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            drift_cls.return_value.verify_desired.return_value = []
            drift_cls.return_value.verify_attestation.return_value = []
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                    "--desired",
                    "--deployed",
                    str(deployed_path),
                ],
            )

        assert result.exit_code == 0, f"stdout: {result.stdout}\nexc: {result.exception}"
        assert "attestation" in result.stdout
        baselines = drift_cls.return_value.verify_attestation.call_args.args[3]
        assert baselines == {"leaf-a": {"AAA": {"authentication": {"login": "local"}}}}

    def test_without_deployed_attestation_is_not_run(self, tmp_path):
        """Default --desired behavior is unchanged: owned scope only."""
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            drift_cls.return_value.verify_desired.return_value = []
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                    "--desired",
                ],
            )

        assert result.exit_code == 0, f"stdout: {result.stdout}\nexc: {result.exception}"
        drift_cls.return_value.verify_attestation.assert_not_called()
        assert "attestation" not in result.stdout

    def test_unrenderable_baseline_reports_cleanly(self, tmp_path):
        """A stashed anchor the bound outgrew must fail as a check error, not a traceback."""
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)
        deployed_path = tmp_path / "deployed.yaml"
        _write_deployed(deployed_path)

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            drift_cls.return_value.verify_desired.return_value = []
            drift_cls.return_value.verify_attestation.side_effect = ValueError(
                "desired interface 'Ethernet96' not in baseline PORT table on leaf-a"
            )
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                    "--desired",
                    "--deployed",
                    str(deployed_path),
                ],
            )

        assert result.exit_code == 1
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "not in baseline PORT table" in result.stdout

    def test_deployed_without_desired_is_rejected(self, tmp_path):
        """--deployed only means something inside the --desired branch; a
        silently-ignored flag would hide the fact that no attestation ran."""
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)
        deployed_path = tmp_path / "deployed.yaml"
        _write_deployed(deployed_path)

        result = runner.invoke(
            topology_app,
            [
                "drift",
                "--topology",
                str(bound_path),
                "--credentials",
                str(creds_path),
                "--deployed",
                str(deployed_path),
            ],
        )

        assert result.exit_code != 0
        combined = (result.stdout or "") + (result.stderr or "")
        assert "requires --desired" in combined

    def test_l3_read_from_bound_not_allocator(self, tmp_path):
        """drift-check reads L3 directly from bound interfaces; the allocator is never invoked."""
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound_path = tmp_path / "bound.yaml"
        _make_bound().save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        with (
            patch("fabricgym._infrastructure.fabric.addressing.AddressAllocator") as alloc_cls,
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                ],
            )

        assert result.exit_code == 0, f"stdout: {result.stdout}\nexc: {result.exception}"
        # The allocator must never be instantiated — L3 comes from bound.
        alloc_cls.assert_not_called()
        # DriftChecker.verify must have been called with a non-None address_plan.
        drift_cls.return_value.verify.assert_called_once()
        kwargs = drift_cls.return_value.verify.call_args.kwargs
        assert kwargs.get("address_plan") is not None

    def test_desired_check_receives_full_bound_not_filtered(self, tmp_path):
        """verify_desired must be called with the FULL bound, not bound_for_check.

        A host peer with no host/credential_ref gets filtered out of the
        iteration set, but build_desired_states still needs it present to
        resolve L2 VLAN-member peer-role classification (member_links="host").
        Passing the filtered bound would silently drop that member, masking
        real drift.
        """
        from fabricgym._cli.fabric import fabric_app as topology_app
        from fabricgym._domain.fabric.spec import L2Config

        bound = _make_bound()
        # Give leaf-a an L2 config whose only member is the host-facing port.
        leaf = bound.nodes[1].model_copy(
            update={"l2": L2Config(vlan=3, member_links="host", tagged=False)}
        )
        unbound_host = BoundNode(
            name="host1",
            role=NodeRole.HOST,
            tier=3,
            profile="netshoot-host",
            kind="linux",
            nos_version="latest",
            host=None,
            credential_ref=None,
            interfaces=[
                BoundInterface(
                    name="eth1",
                    port_index=1,
                    peer="leaf-a",
                    peer_port="Ethernet32",
                )
            ],
        )
        host_link = BoundLink(
            src_node="leaf-a", src_port="Ethernet32", dst_node="host1", dst_port="eth1"
        )
        leaf = leaf.model_copy(
            update={
                "interfaces": [
                    *leaf.interfaces,
                    BoundInterface(
                        name="Ethernet32",
                        port_index=2,
                        peer="host1",
                        peer_port="eth1",
                        ip="10.0.1.0",
                        prefix_len=31,
                    ),
                ]
            }
        )
        bound = bound.model_copy(
            update={
                "nodes": [bound.nodes[0], leaf, unbound_host],
                "links": [*bound.links, host_link],
            }
        )
        bound_path = tmp_path / "bound.yaml"
        bound.save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine-a": object(), "leaf-a": object()}, {}),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            drift_cls.return_value.verify_desired.return_value = []
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                    "--desired",
                ],
            )

        assert result.exit_code == 0, f"stdout: {result.stdout}\nexc: {result.exception}"
        drift_cls.return_value.verify_desired.assert_called_once()
        args = drift_cls.return_value.verify_desired.call_args.args
        passed_bound = args[0]
        # The unbound host must still be present in the bound handed to
        # verify_desired, even though it was filtered out of the iteration
        # set (executors only has spine-a/leaf-a).
        assert "host1" in [n.name for n in passed_bound.nodes]

    def test_unbound_nodes_skipped_with_warning(self, tmp_path):
        """Hosts with host=None / credential_ref=None must be skipped (not abort the run)
        and links touching them must be filtered from the verify input.
        """
        from fabricgym._cli.fabric import fabric_app as topology_app

        bound = _make_bound()
        # Append a host node with no host/credential_ref + a link to it.
        unbound_host = BoundNode(
            name="host1",
            role=NodeRole.HOST,
            tier=3,
            profile="netshoot-host",
            kind="linux",
            nos_version="latest",
            host=None,
            credential_ref=None,
            interfaces=[
                BoundInterface(
                    name="eth1",
                    port_index=1,
                    peer="leaf-a",
                    peer_port="Ethernet32",
                )
            ],
        )
        host_link = BoundLink(
            src_node="leaf-a", src_port="Ethernet32", dst_node="host1", dst_port="eth1"
        )
        bound = bound.model_copy(
            update={
                "nodes": [*bound.nodes, unbound_host],
                "links": [*bound.links, host_link],
            }
        )
        bound_path = tmp_path / "bound.yaml"
        bound.save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)

        captured: dict = {}

        def _capture(b, store):
            captured["nodes"] = [n.name for n in b.nodes]
            captured["links"] = [(lk.src_node, lk.dst_node) for lk in b.links]
            return ({"spine-a": object(), "leaf-a": object()}, {})

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch("fabricgym._cli.fabric.build_node_executors", side_effect=_capture),
        ):
            drift_cls.return_value.verify.return_value = None
            result = runner.invoke(
                topology_app,
                [
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                ],
            )

        assert result.exit_code == 0, f"stdout: {result.stdout}\nexc: {result.exception}"
        # The unbound host was filtered before build_node_executors ran.
        assert "host1" not in captured["nodes"]
        assert ("leaf-a", "host1") not in captured["links"]
        # And the warning surfaced.
        assert "host1" in result.stdout and "skip" in result.stdout.lower()


class TestDriftCheckReadsL3FromBound:
    def test_no_platform_flag_required(self, tmp_path):
        """drift-check works without --platform flag, reading L3 directly from bound."""
        from unittest.mock import patch

        from typer.testing import CliRunner

        from fabricgym._cli.main import app

        runner = CliRunner()

        bound_path = tmp_path / "b.yaml"
        bound_path.write_text("""\
file_kind: bound_topology
name: t
template: clos
params: {}
platform: physical
credentials: physical-lab
nodes:
- {name: spine1, role: spine, tier: 1, profile: sonic-spine-frr, kind: sonic, nos_version: '202012',
   interfaces: [{name: Eth0, port_index: 1, peer: leaf1, peer_port: Eth0, ip: 10.0.0.0, prefix_len: 31}],
   bgp_asn: 65001, router_id: 10.0.0.1, host: spine-a, credential_ref: sonic-admin}
- {name: leaf1, role: leaf, tier: 2, profile: sonic-leaf-frr, kind: sonic, nos_version: '202012',
   interfaces: [{name: Eth0, port_index: 1, peer: spine1, peer_port: Eth0, ip: 10.0.0.1, prefix_len: 31}],
   bgp_asn: 65002, router_id: 10.0.0.2, host: leaf-a, credential_ref: sonic-admin}
links:
- {src_node: spine1, src_port: Eth0, dst_node: leaf1, dst_port: Eth0}
""")
        creds_path = tmp_path / "creds.yaml"
        creds_path.write_text(
            "file_kind: credentials\ncredentials:\n  sonic-admin: {method: password, username: a, password: b}\n"
        )

        with (
            patch("fabricgym._cli.fabric.DriftChecker") as mock_dc,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({"spine1": None, "leaf1": None}, {"spine1": None, "leaf1": None}),
            ),
        ):
            mock_dc.return_value.verify.return_value = None
            r = runner.invoke(
                app,
                [
                    "fabric",
                    "drift",
                    "--topology",
                    str(bound_path),
                    "--credentials",
                    str(creds_path),
                ],
            )

        assert r.exit_code == 0, r.output
        # Verify DriftChecker.verify was called with an address_plan derived from bound (not None).
        assert mock_dc.return_value.verify.call_count == 1
        kwargs = mock_dc.return_value.verify.call_args.kwargs
        plan = kwargs.get("address_plan")
        assert plan is not None
        # The plan should know about the bound's interface IPs:
        assert plan.get_ip("spine1", "Eth0") == "10.0.0.0"
        assert plan.get_ip("leaf1", "Eth0") == "10.0.0.1"


def _unaddressed(bound: BoundTopology) -> BoundTopology:
    nodes = [
        n.model_copy(
            update={
                "interfaces": [
                    i.model_copy(update={"ip": None, "prefix_len": None}) for i in n.interfaces
                ]
            }
        )
        for n in bound.nodes
    ]
    return bound.model_copy(update={"nodes": nodes})


class TestDriftSiteAddressingMode:
    """The bound's recorded `addressing_source` (the site's `mode:`) wins
    over the platform file's `source` (`physical` says `adopt`)."""

    def _drift(self, tmp_path: Path, bound: BoundTopology):
        from fabricgym._cli.fabric import fabric_app

        bound_path = tmp_path / "bound.yaml"
        bound.save_yaml(bound_path)
        creds_path = tmp_path / "creds.yaml"
        _write_credentials(creds_path)
        adapter = type("A", (), {"discover_all_interface_l3": lambda self, ex: {}})()
        with (
            patch("fabricgym._cli.fabric.DriftChecker") as drift_cls,
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=(
                    {"spine-a": object(), "leaf-a": object()},
                    {"spine-a": adapter, "leaf-a": adapter},
                ),
            ),
        ):
            drift_cls.return_value.verify.return_value = None
            result = runner.invoke(
                fabric_app,
                ["drift", "--topology", str(bound_path), "--credentials", str(creds_path)],
            )
        return result, drift_cls

    def test_site_mode_none_skips_l3(self, tmp_path):
        bound = _unaddressed(_make_bound()).model_copy(update={"addressing_source": "none"})
        result, drift_cls = self._drift(tmp_path, bound)
        assert result.exit_code == 0, f"stdout: {result.stdout}\nexc: {result.exception}"
        assert drift_cls.return_value.verify.call_args.kwargs.get("address_plan") is None

    def test_site_mode_allocate_checks_l3(self, tmp_path):
        bound = _make_bound().model_copy(update={"addressing_source": "allocate"})
        result, drift_cls = self._drift(tmp_path, bound)
        assert result.exit_code == 0, f"stdout: {result.stdout}\nexc: {result.exception}"
        assert drift_cls.return_value.verify.call_args.kwargs.get("address_plan") is not None

    def test_without_a_site_mode_the_platform_source_applies(self, tmp_path):
        result, _ = self._drift(tmp_path, _unaddressed(_make_bound()))
        assert result.exit_code == 1
        assert "missing IP/prefix_len" in result.stdout
