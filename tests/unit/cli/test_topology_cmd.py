import pytest
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app as topology_app
from tests.fabric_paths_helpers import library_only


@pytest.fixture(autouse=True)
def _hermetic_fabric_paths(monkeypatch):
    """Don't let a developer's real config/labs.yaml leak into these tests."""
    library_only(monkeypatch)


runner = CliRunner()


class TestBuildPositionalSpec:
    def test_build_from_positional_spec(self, tmp_path):
        out = tmp_path / "out.yaml"
        result = runner.invoke(
            topology_app,
            ["build", "fabric/examples/p2p-linux.yaml", "--output", str(out)],
        )
        assert result.exit_code == 0, result.output
        assert out.exists()

    def test_legacy_template_flag_rejected(self, tmp_path):
        result = runner.invoke(
            topology_app,
            ["build", "--template", "clos", "--params", "hosts=2"],
        )
        # Typer reports an unknown option for the removed flag.
        assert result.exit_code != 0
        assert "No such option" in result.output or "--template" in result.output


class TestTopologyListCLI:
    def test_list_succeeds(self):
        result = runner.invoke(topology_app, ["list", "templates"])
        assert result.exit_code == 0, result.output
        assert "clos" in result.output

    def test_list_referenced_by_build_help_exists(self):
        build_help = runner.invoke(topology_app, ["build", "--help"])
        assert build_help.exit_code == 0
        if "topology list" in build_help.output:
            assert runner.invoke(topology_app, ["list", "templates"]).exit_code == 0, (
                "build --help references 'topology list' but the command does not work"
            )
