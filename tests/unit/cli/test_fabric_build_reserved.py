"""`fabricgym fabric build --name localhost` is a clean refusal, not a traceback."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app
from tests.fabric_paths_helpers import pin, pinned_paths
from tests.unit.cli.helpers import REPO_FABRIC, lab_with_spec

pytestmark = pytest.mark.unit
runner = CliRunner()


@pytest.mark.parametrize("name", ["localhost", "localhost@site"])
def test_build_refuses_the_reserved_name_cleanly(tmp_path, monkeypatch, name):
    monkeypatch.chdir(tmp_path)
    lab = lab_with_spec(tmp_path / "lab-a")
    pin(monkeypatch, pinned_paths(REPO_FABRIC, lab))
    result = runner.invoke(fabric_app, ["build", "lab-p2p", "--name", name], env={"COLUMNS": "300"})
    assert result.exit_code == 1, result.output
    assert "reserved for the built-in localhost topology" in result.output
    assert "Traceback" not in result.output
    assert not isinstance(result.exception, ValueError)  # handled, not escaped
    assert not (lab / "bound").exists(), "no bound file may be written"


def test_a_reserved_file_elsewhere_is_a_clean_exit_not_a_traceback(tmp_path, monkeypatch):
    """Every label resolution checks reserved names; the CLI reports that as a ✗ line."""
    monkeypatch.chdir(tmp_path)
    lab = lab_with_spec(tmp_path / "lab-a")
    (lab / "deployed").mkdir()
    (lab / "deployed" / "localhost.yaml").write_text("file_kind: deployed_topology\nname: x\n")
    pin(monkeypatch, pinned_paths(REPO_FABRIC, lab))
    result = runner.invoke(fabric_app, ["build", "lab-p2p"], env={"COLUMNS": "300"})
    assert result.exit_code == 1, result.output
    assert "✗ 'localhost' is the built-in topology's name and no file may use it" in result.output
    assert "localhost.yaml" in result.output
    assert "Traceback" not in result.output
    assert isinstance(result.exception, SystemExit)  # handled, not escaped
    assert not (lab / "bound").exists()


def test_build_refuses_a_spec_whose_fabric_is_localhost_even_with_name(tmp_path, monkeypatch):
    """--name renames the topology inside the file, but the file is named after the
    spec's fabric: a spec outside every hierarchy with `fabric: localhost` would write
    bound/localhost.yaml and poison every later command."""
    monkeypatch.chdir(tmp_path)
    lab = lab_with_spec(tmp_path / "lab-a")
    pin(monkeypatch, pinned_paths(REPO_FABRIC, lab))
    outside = tmp_path / "elsewhere" / "localhost.yaml"  # stem must match the fabric
    outside.parent.mkdir()
    outside.write_text(
        (lab / "specs" / "lab-p2p.yaml").read_text().replace("fabric: lab-p2p", "fabric: localhost")
    )
    result = runner.invoke(
        fabric_app, ["build", str(outside), "--name", "foo"], env={"COLUMNS": "300"}
    )
    assert result.exit_code == 1, result.output
    assert "reserved for the built-in localhost topology" in result.output
    assert "Traceback" not in result.output
    assert not (lab / "bound").exists(), "no bound file may be written"
    assert not (REPO_FABRIC / "bound" / "localhost.yaml").exists()
