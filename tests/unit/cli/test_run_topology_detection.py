"""Tests for topology type detection in fabricgym run."""

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState


class TestTopologyDetection:
    def test_detect_bound_topology(self, tmp_path):
        bound = BoundTopology(
            name="test", template="clos", params={}, platform="containerlab", nodes=[], links=[]
        )
        path = tmp_path / "bound.yaml"
        bound.save_yaml(path)
        from fabricgym._cli.run_execution import detect_topology_type

        assert detect_topology_type(path) == "bound"

    def test_detect_deployed_topology(self, tmp_path):
        deployed = DeployedTopology(
            name="test",
            state=DeploymentState.DEPLOYED,
            platform="containerlab",
            nodes=[],
            links=[],
            platform_stash={},
        )
        path = tmp_path / "deployed.yaml"
        deployed.save_yaml(path)
        from fabricgym._cli.run_execution import detect_topology_type

        assert detect_topology_type(path) == "deployed"

    def test_detect_legacy_topology(self, tmp_path):
        path = tmp_path / "legacy.yaml"
        path.write_text("name: test\ntopology:\n  nodes: {}\n  links: []\n")
        from fabricgym._cli.run_execution import detect_topology_type

        assert detect_topology_type(path) == "legacy"

    def test_detect_legacy_when_no_kind(self, tmp_path):
        path = tmp_path / "nokind.yaml"
        path.write_text("type: containerlab\nname: test\n")
        from fabricgym._cli.run_execution import detect_topology_type

        assert detect_topology_type(path) == "legacy"

    def test_detect_legacy_for_non_dict_yaml(self, tmp_path):
        path = tmp_path / "list.yaml"
        path.write_text("- item1\n- item2\n")
        from fabricgym._cli.run_execution import detect_topology_type

        assert detect_topology_type(path) == "legacy"
