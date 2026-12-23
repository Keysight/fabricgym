from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app

pytestmark = pytest.mark.usefixtures("cwd_workspace")

runner = CliRunner()


def _make_minimal_bound(path: Path) -> None:
    path.write_text("""\
file_kind: bound_topology
name: t
template: clos
params: {}
platform: physical
credentials: stub
nodes: []
links: []
""")


def _make_minimal_creds(path: Path) -> None:
    path.write_text(
        "file_kind: credentials\ncredentials:\n  x: {method: password, username: a, password: b}\n"
    )


class TestTopologyAdoptShortLabel:
    def test_topology_resolves_against_bound_dir(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "fabric" / "bound").mkdir(parents=True)
        (tmp_path / "fabric" / "credentials").mkdir(parents=True)

        bound_path = tmp_path / "fabric" / "bound" / "test.yaml"
        _make_minimal_bound(bound_path)
        creds_path = tmp_path / "fabric" / "credentials" / "stub.yaml"
        _make_minimal_creds(creds_path)

        from fabricgym._domain.fabric.bound import BoundTopology

        bound_obj = BoundTopology.load_yaml(bound_path)

        with (
            patch(
                "fabricgym._cli.fabric.build_node_executors",
                return_value=({}, {}),
            ),
            patch(
                "fabricgym._infrastructure.fabric.adopt.probe_all",
                return_value=bound_obj,
            ),
        ):
            r = runner.invoke(
                app,
                [
                    "fabric",
                    "adopt",
                    "--topology",
                    "test",  # bare label
                ],
            )
        assert r.exit_code == 0, r.output


class TestResolveOutput:
    def test_bare_label_resolves_to_canonical_dir(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        from fabricgym._cli.fabric import _resolve_output
        from fabricgym._config.fabric_paths import Hierarchy

        h = Hierarchy(tmp_path / "fabric", is_library=True)
        result = _resolve_output("my-topo", "bound", h)
        assert result == tmp_path / "fabric" / "bound" / "my-topo.yaml"

    def test_path_with_slash_returned_as_is(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        from fabricgym._cli.fabric import _resolve_output
        from fabricgym._config.fabric_paths import Hierarchy

        h = Hierarchy(tmp_path / "fabric", is_library=True)
        result = _resolve_output("/tmp/explicit.yaml", "bound", h)
        assert result == Path("/tmp/explicit.yaml")

    def test_yaml_extension_returned_as_is(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        from fabricgym._cli.fabric import _resolve_output
        from fabricgym._config.fabric_paths import Hierarchy

        h = Hierarchy(tmp_path / "fabric", is_library=True)
        result = _resolve_output("local.yaml", "bound", h)
        assert result == Path("local.yaml")
