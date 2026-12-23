"""Tests for `fabricgym fabric init` — scaffold helpers and the CLI command."""

from __future__ import annotations

from pathlib import Path

import yaml
from typer.testing import CliRunner

from fabricgym._domain.fabric.spec import FabricSpec
from tests.fabric_paths_helpers import pinned_paths, shipped_platforms_library

# Repo's shipped ./fabric tree, used to pin shipped-blob resolution in the
# round-trip test (parents[3] == repo root from tests/unit/cli/).
REPO_FABRIC = Path(__file__).resolve().parents[3] / "fabric"


class TestScaffoldDefaultSize:
    def test_clos_curated_default(self):
        from fabricgym._cli.fabric import _scaffold_default_size, _template_registry

        size = _scaffold_default_size(_template_registry.get("clos"))
        assert size == {"spines": 2, "leaves": 2, "hosts_per_leaf": 2}

    def test_flat_is_single_switch(self):
        from fabricgym._cli.fabric import _scaffold_default_size, _template_registry

        size = _scaffold_default_size(_template_registry.get("flat"))
        assert size == {"switches": 1, "hosts_per_switch": 2}

    def test_point_to_point_default(self):
        from fabricgym._cli.fabric import _scaffold_default_size, _template_registry

        size = _scaffold_default_size(_template_registry.get("point_to_point"))
        assert size == {"hosts": 2}

    def test_rail_optimized_default(self):
        from fabricgym._cli.fabric import _scaffold_default_size, _template_registry

        size = _scaffold_default_size(_template_registry.get("rail_optimized"))
        assert size == {"rails": 2, "hosts": 2}


class TestRenderScaffold:
    def test_containerlab_is_minimal_valid_fabricspec(self):
        from fabricgym._cli.fabric import _render_fabric_scaffold

        text = _render_fabric_scaffold(
            "my-clos", "clos", {"spines": 2, "leaves": 2, "hosts_per_leaf": 2}, "containerlab"
        )
        data = yaml.safe_load(text)
        # Active body never carries `where`/`inventory` — those moved to SiteSpec.
        # Its switches are Linux, which needs no image a registry lacks (the
        # platform's own default, sonic, does).
        assert data == {
            "fabric": "my-clos",
            "topology": "clos",
            "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
            "roles": {"spine": {"nos": "linux"}, "leaf": {"nos": "linux"}},
        }
        spec = FabricSpec.model_validate(data)
        assert spec.fabric == "my-clos"
        # Commented deviation hints are present (as comments, not active keys).
        assert "# where: physical" in text
        assert "nos: sonic" in text
        assert "# addressing:" in text
        assert "--site" in text

    def test_only_containerlab_scaffolds_active_roles(self):
        """Physical switches are real SONiC (or another NOS): the scaffold
        leaves their NOS to the platform's defaults."""
        from fabricgym._cli.fabric import _render_fabric_scaffold

        for where in ("physical", "physical-l2"):
            text = _render_fabric_scaffold(
                "lab", "clos", {"spines": 2, "leaves": 2, "hosts_per_leaf": 2}, where
            )
            assert "roles" not in yaml.safe_load(text)

    def test_physical_has_no_active_where_and_commented_inventory(self):
        from fabricgym._cli.fabric import _render_fabric_scaffold

        text = _render_fabric_scaffold(
            "lab", "clos", {"spines": 2, "leaves": 2, "hosts_per_leaf": 2}, "physical"
        )
        data = yaml.safe_load(text)
        assert "where" not in data  # where now lives in the site file
        assert "inventory" not in data  # commented skeleton, not an active key
        assert "# where: physical" in text
        assert "# inventory:" in text
        assert "#   credentials:" in text
        FabricSpec.model_validate(data)  # still valid

    def test_physical_scaffolds_commented_roles_before_inventory(self):
        from fabricgym._cli.fabric import _render_fabric_scaffold

        for where in ("physical", "physical-l2"):
            text = _render_fabric_scaffold(
                "lab", "clos", {"spines": 2, "leaves": 2, "hosts_per_leaf": 2}, where
            )
            # Commented roles skeleton, including the gNMI/mTLS wiring example.
            assert "# roles:" in text
            assert "credential_ref:" in text
            # Roles is authored before inventory, so it appears first.
            assert text.index("# roles:") < text.index("# inventory:")
            # Everything new is commented; the active body still validates.
            FabricSpec.model_validate(yaml.safe_load(text))

    def test_physical_l2_mentions_chassis(self):
        from fabricgym._cli.fabric import _render_fabric_scaffold

        text = _render_fabric_scaffold("lab", "clos", {"spines": 2, "leaves": 2}, "physical-l2")
        assert "where" not in yaml.safe_load(text)
        assert "# where: physical-l2" in text
        assert "#   chassis:" in text

    def test_nic_host_has_no_active_where_and_hints_ssh_host(self):
        from fabricgym._cli.fabric import _render_fabric_scaffold

        text = _render_fabric_scaffold("nh", "point_to_point", {"hosts": 2}, "nic-host")
        assert "where" not in yaml.safe_load(text)
        assert "# where: nic-host" in text
        assert "# ssh_host: <host>" in text

    def test_hint_follows_the_deployer_not_the_platform_name(self):
        from fabricgym._cli.fabric import _render_fabric_scaffold
        from fabricgym._infrastructure.fabric.deployers import DEPLOYERS

        text = _render_fabric_scaffold(
            "lab", "clos", {"spines": 2, "leaves": 2}, "rack-a", hint=DEPLOYERS["physical"]
        )
        assert "# where: rack-a" in text
        assert "# inventory:" in text
        assert "fabricgym fabric discover lab --site <site>" in text

    def test_no_hint_for_a_platform_with_no_known_deployer(self):
        from fabricgym._cli.fabric import _render_fabric_scaffold

        text = _render_fabric_scaffold("x", "point_to_point", {"hosts": 2}, "rig", hint=None)
        assert text == "fabric: x\ntopology: point_to_point\nsize: { hosts: 2 }\n"


runner = CliRunner()


def _pin_lab_dir(monkeypatch, tmp_path: Path) -> Path:
    """Point init's lab dir at a temp fabric/ tree; return that fabric dir.

    The library is a tmp copy of the shipped platform files: init offers the
    platforms on the lab's read path.
    """
    fabric_dir = tmp_path / "fabric"
    paths = pinned_paths(shipped_platforms_library(tmp_path), fabric_dir)
    monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)
    return fabric_dir


class TestInitCommand:
    def test_writes_scaffold_to_specs_dir(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init", "my-clos"])
        assert result.exit_code == 0, result.output
        written = fabric_dir / "specs" / "my-clos.yaml"
        assert written.exists()
        data = yaml.safe_load(written.read_text())
        assert data["fabric"] == "my-clos"
        assert data["topology"] == "clos"
        # Next-step hint surfaced to the user (positional spec, no --spec flag).
        assert "fabric build " in result.output
        assert "--spec" not in result.output

    def test_bare_init_shows_help_not_missing_argument(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init"])
        # No name given: show the command's help, exit cleanly (not Typer's
        # usage error for a missing required argument).
        assert result.exit_code == 0, result.output
        assert "Missing argument" not in result.output
        assert "Scaffold a minimal single-file fabric YAML" in result.output

    def test_default_scaffold_round_trips_to_bound_topology(self, tmp_path, monkeypatch):
        from fabricgym._application.fabric_build import build_topology
        from fabricgym._application.fabric_resolver import resolve_spec
        from fabricgym._cli.fabric import _discover_profiles_from_binding, fabric_app
        from fabricgym._domain.fabric.site import LOCAL_SITE

        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init", "my-clos"])
        assert result.exit_code == 0, result.output
        written = fabric_dir / "specs" / "my-clos.yaml"

        # Pin shipped-blob resolution to the repo's ./fabric (hermetic, no Docker).
        rs = resolve_spec(written, site=LOCAL_SITE, read_dirs=[REPO_FABRIC])
        assert rs.name == "my-clos"
        assert rs.template_defn.name == "clos"
        profiles, _ = _discover_profiles_from_binding(rs.role_binding, [REPO_FABRIC])
        bound = build_topology(
            name=rs.name,
            template_defn=rs.template_defn,
            params=dict(rs.params),
            role_binding=rs.role_binding,
            profiles=profiles,
            platform_name=rs.platform_name,
            platform_mapping=rs.platform_mapping,
            inventory=rs.inventory,
            binding_label=rs.binding_label,
            config_read_dirs=[REPO_FABRIC],
        )
        assert bound.nodes  # a real BoundTopology was produced

    def test_overwrites_pristine_scaffold(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        assert runner.invoke(fabric_app, ["init", "dup"]).exit_code == 0
        written = fabric_dir / "specs" / "dup.yaml"
        # Re-run with different options against the untouched scaffold: allowed.
        result = runner.invoke(fabric_app, ["init", "dup", "--topology", "flat"])
        assert result.exit_code == 0, result.output
        assert "untouched scaffold" in result.output
        assert yaml.safe_load(written.read_text())["topology"] == "flat"

    def test_refuses_to_clobber_modified_file(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        assert runner.invoke(fabric_app, ["init", "dup"]).exit_code == 0
        written = fabric_dir / "specs" / "dup.yaml"
        # User customized the scaffold; it is no longer pristine.
        written.write_text(written.read_text() + "\nroles:\n  leaf: { mtu: 9216 }\n")
        before = written.read_text()
        result = runner.invoke(fabric_app, ["init", "dup"])
        assert result.exit_code == 1
        assert "already exists" in result.output
        assert written.read_text() == before  # untouched

    def test_flat_topology_and_size(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(
            fabric_app,
            ["init", "f", "--topology", "flat", "--size", "switches=1,hosts_per_switch=2"],
        )
        assert result.exit_code == 0, result.output
        data = yaml.safe_load((fabric_dir / "specs" / "f.yaml").read_text())
        assert data["topology"] == "flat"
        assert data["size"] == {"switches": 1, "hosts_per_switch": 2}

    def test_partial_size_merges_onto_flat_default(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        # Only hosts_per_switch given: switches=1 is retained from the default
        # rather than dropped, so the spec stays buildable.
        result = runner.invoke(
            fabric_app,
            ["init", "f", "--topology", "flat", "--size", "hosts_per_switch=4"],
        )
        assert result.exit_code == 0, result.output
        data = yaml.safe_load((fabric_dir / "specs" / "f.yaml").read_text())
        assert data["size"] == {"switches": 1, "hosts_per_switch": 4}

    def test_partial_size_merges_onto_clos_default(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(
            fabric_app, ["init", "c", "--topology", "clos", "--size", "spines=4"]
        )
        assert result.exit_code == 0, result.output
        data = yaml.safe_load((fabric_dir / "specs" / "c.yaml").read_text())
        assert data["size"] == {"spines": 4, "leaves": 2, "hosts_per_leaf": 2}

    def test_unknown_size_key_error_points_to_templates(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(
            fabric_app, ["init", "f", "--topology", "flat", "--size", "hosts_per_leaf=4"]
        )
        assert result.exit_code == 1
        # Names differ per topology; point the user at the discovery command.
        assert "fabric list templates" in result.output

    def test_size_help_notes_params_vary_by_topology(self):
        import re

        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(fabric_app, ["init", "--help"])
        assert result.exit_code == 0, result.output
        # Collapse rich's box-drawing + line wrapping before matching the phrase.
        normalized = re.sub(r"[│\s]+", " ", result.output)
        assert "fabric list templates" in normalized

    def test_rejects_unknown_size_key(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(
            fabric_app, ["init", "f", "--topology", "flat", "--size", "spines=2"]
        )
        assert result.exit_code == 1
        assert "spines" in result.output  # the offending key
        assert "switches" in result.output  # valid params listed

    def test_rejects_unknown_topology(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init", "f", "--topology", "mesh"])
        assert result.exit_code == 1

    def test_rejects_unknown_where(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init", "f", "--where", "cloud"])
        assert result.exit_code == 1
        assert "cloud" in result.output

    def test_physical_scaffold_shape(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init", "lab", "--where", "physical"])
        assert result.exit_code == 0, result.output
        text = (fabric_dir / "specs" / "lab.yaml").read_text()
        data = yaml.safe_load(text)
        assert "where" not in data  # where now lives in the paired site file
        assert "# inventory:" in text
        FabricSpec.model_validate(data)

    def test_rejects_malformed_size(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init", "f", "--size", "spines"])
        assert result.exit_code == 1
        assert "size" in result.output.lower()


class TestInitPlatforms:
    """`--where` takes the platform files on the lab's read path."""

    def test_lab_platform_gets_its_deployers_hint(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        (fabric_dir / "platforms").mkdir(parents=True)
        nic_host = (REPO_FABRIC / "platforms" / "nic-host.yaml").read_text()
        (fabric_dir / "platforms" / "rig-a.yaml").write_text(
            nic_host.replace("name: nic-host", "name: rig-a")
        )
        result = runner.invoke(fabric_app, ["init", "r", "--where", "rig-a"])
        assert result.exit_code == 0, result.output
        text = (fabric_dir / "specs" / "r.yaml").read_text()
        assert "# where: rig-a" in text
        assert "# ssh_host: <host>" in text
        # Re-running on the untouched scaffold replaces it (pristine check
        # renders against the same platforms).
        again = runner.invoke(fabric_app, ["init", "r", "--where", "rig-a"])
        assert again.exit_code == 0, again.output
        assert "Replaced untouched scaffold" in again.output

    def test_unknown_where_lists_the_installed_platforms(self, tmp_path, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init", "f", "--where", "nope"], env={"COLUMNS": "300"})
        assert result.exit_code == 1
        for name in ("containerlab", "nic-host", "physical", "physical-l2"):
            assert name in result.output
