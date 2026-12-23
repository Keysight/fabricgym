import shutil
from pathlib import Path

import yaml
from typer.testing import CliRunner

from fabricgym._cli.main import app
from tests.fabric_paths_helpers import pinned_paths

runner = CliRunner()
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "clab"
REPO_FABRIC = Path(__file__).resolve().parents[3] / "fabric"


def _stage(tmp_path: Path) -> Path:
    src = tmp_path / "dc-lab.clab.yml"
    shutil.copy(FIXTURES / "dc-lab.clab.yml", src)
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "spine1.cfg").write_text("set system name spine1\n")
    return src


def test_import_writes_fabric_configs_and_report(tmp_path, monkeypatch):
    src = _stage(tmp_path)
    out = tmp_path / "out"
    result = runner.invoke(
        app, ["fabric", "import", str(src), "--directory", str(out), "--emit-site"]
    )
    assert result.exit_code == 0, result.output
    fabric = yaml.safe_load((out / "dc-lab.yaml").read_text())
    assert fabric["topology"] == "explicit"
    assert (out / "dc-lab.configs" / "spine1.cfg").read_text().startswith("set system")
    assert (out / "sites" / "dc-lab-clab.yaml").exists()
    assert f"site: dc-lab-clab scaffolded → {out / 'sites' / 'dc-lab-clab.yaml'}" in result.output
    assert "graphite" in result.output  # loss report printed
    assert "not carried over" in result.output or "skipped" in result.output
    # dc-lab's link IPs get lifted into a separate addressing.links section;
    # the graph and addressing sections must not share list objects, or
    # yaml.safe_dump would emit &id.../*id... anchors into a hand-edited file.
    fabric_text = (out / "dc-lab.yaml").read_text()
    assert "&id" not in fabric_text


def test_import_topology_data_json(tmp_path):
    src = tmp_path / "topology-data.json"
    shutil.copy(FIXTURES / "topology-data.json", src)
    out = tmp_path / "out"
    result = runner.invoke(app, ["fabric", "import", str(src), "--directory", str(out)])
    assert result.exit_code == 0, result.output
    assert (out / "dc-lab.yaml").exists()


def test_import_without_directory_writes_to_specs_dir_and_is_buildable(tmp_path, monkeypatch):
    """No --directory: import must land where `build` resolves bare labels.

    `init` writes specs under the lab dir's specs/;
    `build` resolves a bare label by searching each read root's specs/ dir.
    Import without --directory must use the same convention, or
    `fabric import x.clab.yml && fabric build <label>` never finds the spec.
    """
    src = _stage(tmp_path)
    fabric_dir = tmp_path / "fabric"
    # Mirrors load_fabric_paths's real hierarchy: one lab dir plus the
    # library (where the shipped `containerlab` platform lives).
    paths = pinned_paths(REPO_FABRIC, fabric_dir)
    monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)

    # --no-verbatim-config: this test is about output location + buildability,
    # not verbatim-config carryover (covered by
    # test_import_writes_fabric_configs_and_report).
    result = runner.invoke(app, ["fabric", "import", str(src), "--no-verbatim-config"])
    assert result.exit_code == 0, result.output
    assert (fabric_dir / "specs" / "dc-lab.yaml").exists()
    assert str(fabric_dir / "specs" / "dc-lab.yaml") in result.output

    build_result = runner.invoke(app, ["fabric", "build", "dc-lab"])
    assert build_result.exit_code == 0, build_result.output


# ---------------------------------------------------------------------------
# T10/M3: import CLI flag coverage
# ---------------------------------------------------------------------------


def test_import_dash_o_names_the_output_files(tmp_path):
    src = _stage(tmp_path)
    out = tmp_path / "out"
    result = runner.invoke(
        app, ["fabric", "import", str(src), "--directory", str(out), "-o", "custom-name"]
    )
    assert result.exit_code == 0, result.output
    assert (out / "custom-name.yaml").exists()
    fabric = yaml.safe_load((out / "custom-name.yaml").read_text())
    assert fabric["fabric"] == "custom-name"


def test_import_include_keeps_an_otherwise_skipped_sidecar(tmp_path):
    # graphite has no fabric links (only a mgmt-net link) and is skipped by
    # default; --include NODE=ROLE keeps it and classifies it explicitly.
    src = _stage(tmp_path)
    out = tmp_path / "out"
    result = runner.invoke(
        app,
        ["fabric", "import", str(src), "--directory", str(out), "--include", "graphite=host"],
    )
    assert result.exit_code == 0, result.output
    fabric = yaml.safe_load((out / "dc-lab.yaml").read_text())
    roles = {n["name"]: n["role"] for n in fabric["graph"]["nodes"]}
    assert roles["graphite"] == "host"


def test_import_role_override_classifies_an_unmatched_node(tmp_path):
    # "boxA" matches none of the importer's name patterns and has no clab
    # `group`, so it's unclassifiable without --role.
    src = tmp_path / "rolefix.clab.yml"
    src.write_text(
        "name: rolefix\n"
        "topology:\n"
        "  defaults: {kind: linux}\n"
        "  nodes:\n"
        "    boxA: {}\n"
        "    h1: {}\n"
        "  links:\n"
        '    - endpoints: ["boxA:eth1", "h1:eth1"]\n'
    )
    out = tmp_path / "out"
    result = runner.invoke(
        app, ["fabric", "import", str(src), "--directory", str(out), "--role", "boxA=leaf"]
    )
    assert result.exit_code == 0, result.output
    fabric = yaml.safe_load((out / "rolefix.yaml").read_text())
    roles = {n["name"]: n["role"] for n in fabric["graph"]["nodes"]}
    assert roles["boxA"] == "leaf"


def test_import_no_verbatim_config_drops_startup_config_with_loss_line(tmp_path):
    src = _stage(tmp_path)
    out = tmp_path / "out"
    result = runner.invoke(
        app, ["fabric", "import", str(src), "--directory", str(out), "--no-verbatim-config"]
    )
    assert result.exit_code == 0, result.output
    assert "startup-config for 'spine1' dropped (--no-verbatim-config)" in result.output
    assert not (out / "dc-lab.configs").exists()


def test_import_missing_source_fails_clearly(tmp_path):
    missing = tmp_path / "nope.clab.yml"
    result = runner.invoke(app, ["fabric", "import", str(missing)])
    assert result.exit_code == 1
    assert "source file not found" in result.output


def test_import_resolves_the_committed_fixture_startup_config(tmp_path):
    """Import the fixture IN PLACE, so the committed configs/spine1.cfg is read.

    Every other test here goes through `_stage`, which copies the clab file to
    tmp_path and writes its own configs/spine1.cfg — so the committed one is
    never touched and could go missing without turning CI red. It did: the file
    was absent from the repo while this suite stayed green, and importing the
    fixture failed with "startup-config not found". The importer resolves the
    reference against the clab file's own directory (`src.parent / ref` in
    `fabricgym/_cli/fabric.py`), so pointing at the real fixture is what forces
    the resolution.
    """
    src = FIXTURES / "dc-lab.clab.yml"
    out = tmp_path / "out"
    result = runner.invoke(app, ["fabric", "import", str(src), "--directory", str(out)])
    assert result.exit_code == 0, result.output
    assert (FIXTURES / "configs" / "spine1.cfg").is_file(), (
        "the fixture's startup-config is missing from the repo; "
        "dc-lab.clab.yml references configs/spine1.cfg"
    )
    copied = out / "dc-lab.configs" / "spine1.cfg"
    assert copied.read_text() == (FIXTURES / "configs" / "spine1.cfg").read_text()


def test_import_of_an_unsupported_kind_fails_naming_it(tmp_path):
    src = tmp_path / "srl.clab.yml"
    src.write_text(
        "name: srl\n"
        "topology:\n"
        "  nodes:\n"
        "    leaf1: {kind: nokia_srlinux}\n"
        "    h1: {kind: linux}\n"
        "  links:\n"
        "    - endpoints: ['leaf1:e1-1', 'h1:eth1']\n"
    )
    result = runner.invoke(app, ["fabric", "import", str(src), "--directory", str(tmp_path / "o")])
    assert result.exit_code != 0
    assert "'nokia_srlinux'" in result.output
    assert "supported kinds: cisco_n9kv, linux, sonic-vm, sonic-vs" in result.output
    assert not (tmp_path / "o" / "srl.yaml").exists()
