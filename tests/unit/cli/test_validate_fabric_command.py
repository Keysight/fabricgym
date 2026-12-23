"""
Tests for the validate fabric CLI subcommand.
"""

from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from tests.fabric_paths_helpers import library_only

runner = CliRunner()


@pytest.fixture(autouse=True)
def _library_only(monkeypatch):
    """Path inputs outside every hierarchy fall to the write target; ignore the real config."""
    library_only(monkeypatch)


DEPLOYED_TOPOLOGY_YAML = """\
file_kind: deployed_topology
name: test-fabric
state: deployed
platform: containerlab
nodes:
  - name: host1
    role: host
    tier: 0
    profile: linux
    kind: linux
    nos_version: latest
    fabric_ip: 10.0.0.1
    control_address: 172.20.0.1
    interfaces:
      - name: eth1
        ip: 10.0.0.1
        prefix_len: 24
        peer: spine1
        peer_port: eth1
    executor:
      type: docker
      container_id: clab-test-host1
  - name: host2
    role: host
    tier: 0
    profile: linux
    kind: linux
    nos_version: latest
    fabric_ip: 10.0.0.2
    control_address: 172.20.0.2
    interfaces:
      - name: eth1
        ip: 10.0.0.2
        prefix_len: 24
        peer: spine1
        peer_port: eth2
    executor:
      type: docker
      container_id: clab-test-host2
links: []
"""


class TestValidateFabric:
    """Tests for fabricgym validate fabric."""

    def test_valid_topology_exit_0(self, tmp_path):
        """Valid DeployedTopology should exit 0."""
        topo_file = tmp_path / "test_topo.yaml"
        topo_file.write_text(DEPLOYED_TOPOLOGY_YAML)

        result = runner.invoke(
            app,
            ["fabric", "precheck", "--topology", str(topo_file)],
        )
        assert result.exit_code == 0
        assert "FABRIC OK" in result.stdout

    def test_nonexistent_topology_exit_1(self, tmp_path):
        """Nonexistent topology file should exit 1."""
        result = runner.invoke(
            app,
            ["fabric", "precheck", "--topology", str(tmp_path / "nonexistent.yaml")],
        )
        assert result.exit_code != 0

    def test_check_pfc_flag(self, tmp_path):
        """--check-pfc flag should be accepted."""
        topo_file = tmp_path / "topo.yaml"
        topo_file.write_text(DEPLOYED_TOPOLOGY_YAML)

        result = runner.invoke(
            app,
            ["fabric", "precheck", "--topology", str(topo_file), "--check-pfc"],
        )
        assert result.exit_code == 0

    def test_legacy_topology_rejected(self, tmp_path):
        """Legacy (non-deployed) topology should be rejected with guidance."""
        yaml_content = """\
name: test-fabric
topology:
  nodes:
    host1:
      kind: linux
"""
        topo_file = tmp_path / "legacy_topo.yaml"
        topo_file.write_text(yaml_content)

        result = runner.invoke(
            app,
            ["fabric", "precheck", "--topology", str(topo_file)],
        )
        assert result.exit_code == 1
        assert "DeployedTopology" in result.stdout

    def test_valid_with_warnings(self, tmp_path):
        """Topology with warnings should show FABRIC OK (with warnings)."""
        topo_file = tmp_path / "warn_topo.yaml"
        topo_file.write_text(DEPLOYED_TOPOLOGY_YAML)

        mock_result = Mock()
        mock_result.valid = True
        mock_result.errors = []
        mock_result.warnings = ["MTU mismatch: host1=9000, host2=1500"]

        with patch(
            "fabricgym._validation.fabric.FabricValidator.validate", return_value=mock_result
        ):
            result = runner.invoke(
                app,
                ["fabric", "precheck", "--topology", str(topo_file)],
            )

        assert result.exit_code == 0
        assert "with warnings" in result.stdout
        assert "MTU mismatch" in result.stdout

    def test_invalid_yaml_topology(self, tmp_path):
        """Malformed YAML should exit 1 with error message."""
        topo_file = tmp_path / "bad.yaml"
        topo_file.write_text("{invalid yaml: [unclosed")

        result = runner.invoke(
            app,
            ["fabric", "precheck", "--topology", str(topo_file)],
        )
        assert result.exit_code == 1
