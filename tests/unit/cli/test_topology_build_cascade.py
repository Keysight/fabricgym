import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from tests.fabric_paths_helpers import library_only


@pytest.fixture(autouse=True)
def _hermetic_fabric_paths(monkeypatch):
    """Don't let a developer's real config/labs.yaml leak into these tests."""
    library_only(monkeypatch)


runner = CliRunner()


class TestBuildAllocatesL3:
    """topology build for source: allocate platforms must populate L3 inline."""

    def test_switch_interfaces_have_ip(self, tmp_path):
        out = tmp_path / "out.yaml"
        r = runner.invoke(
            app,
            [
                "fabric",
                "build",
                "fabric/examples/containerlab-sonic-frr.yaml",
                "--output",
                str(out),
            ],
        )
        assert r.exit_code == 0, r.output
        from fabricgym._domain.fabric.bound import BoundTopology
        from fabricgym._domain.fabric.graph import NodeRole

        bound = BoundTopology.load_yaml(out)
        switch_nodes = [n for n in bound.nodes if n.role != NodeRole.HOST]
        assert switch_nodes, "Expected switch nodes in the built topology"
        for node in switch_nodes:
            for iface in node.interfaces:
                assert iface.ip is not None, (
                    f"{node.name}:{iface.name} missing ip after source: allocate build"
                )
                assert iface.prefix_len is not None, (
                    f"{node.name}:{iface.name} missing prefix_len after source: allocate build"
                )

    def test_bgp_nodes_have_asn_and_router_id(self, tmp_path):
        out = tmp_path / "out.yaml"
        r = runner.invoke(
            app,
            [
                "fabric",
                "build",
                "fabric/examples/containerlab-sonic-frr.yaml",
                "--output",
                str(out),
            ],
        )
        assert r.exit_code == 0, r.output
        from fabricgym._domain.fabric.bound import BoundTopology
        from fabricgym._domain.fabric.graph import NodeRole

        bound = BoundTopology.load_yaml(out)
        bgp_nodes = [
            n
            for n in bound.nodes
            if n.role != NodeRole.HOST and n.routing and "bgp" in " ".join(n.routing)
        ]
        assert bgp_nodes, "Expected BGP-running nodes with all-sonic-frr binding"
        for node in bgp_nodes:
            assert node.bgp_asn is not None, (
                f"{node.name} missing bgp_asn after source: allocate build"
            )
            assert node.router_id is not None, (
                f"{node.name} missing router_id after source: allocate build"
            )
        # ASNs must be unique (each node gets a distinct ASN)
        asns = [n.bgp_asn for n in bgp_nodes]
        assert len(set(asns)) == len(asns), f"BGP ASNs not unique: {asns}"

    def test_l3_validates_clean(self, tmp_path):
        """validate_bound_l3 must not raise after inline-allocate build."""
        out = tmp_path / "out.yaml"
        r = runner.invoke(
            app,
            [
                "fabric",
                "build",
                "fabric/examples/containerlab-sonic-frr.yaml",
                "--output",
                str(out),
            ],
        )
        assert r.exit_code == 0, r.output
        from fabricgym._domain.fabric.bound import BoundTopology
        from fabricgym._infrastructure.fabric.bound_validation import validate_bound_l3

        bound = BoundTopology.load_yaml(out)
        # Should not raise BoundL3Incomplete
        validate_bound_l3(bound)
