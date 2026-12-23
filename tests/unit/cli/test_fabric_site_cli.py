"""Tests for `fabric init --site`, `fabric list sites`, and build's binding table.

Task 4 of the fabric/site split: sites are per-deployment-target authoring
files (SiteSpec), scaffolded via `init --site` and paired with a fabric spec
at build time via `--site`. `list sites` spans `sites/` across every fabric
read root (the `_enumerate_catalog` pattern `list platforms`/`list profiles`
use), so both the shipped example pairs under `fabric/examples/sites/`
(task 3) and user-authored sites written by `init --site` show up — and
both are resolvable via `build --site <label>`. `sites/<x>.discovered.yaml`
machine files (written by a later task) are excluded from the catalog.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app
from fabricgym._domain.fabric.site import SiteSpec
from tests.fabric_paths_helpers import library_only, pinned_paths


@pytest.fixture(autouse=True)
def _hermetic_fabric_paths(monkeypatch):
    """Don't let a developer's real config/labs.yaml leak into these tests."""
    library_only(monkeypatch)


# Repo's shipped ./fabric tree (parents[3] == repo root from tests/unit/cli/).
REPO_FABRIC = Path(__file__).resolve().parents[3] / "fabric"

runner = CliRunner()


def _pin_lab_dir(monkeypatch, tmp_path: Path) -> Path:
    """Point init's lab dir at a temp fabric/ tree; return that fabric dir."""
    fabric_dir = tmp_path / "fabric"
    paths = pinned_paths(fabric_dir)
    monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)
    return fabric_dir


class TestInitSite:
    def test_init_site_scaffolds_site_file(self, tmp_path, monkeypatch):
        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init", "mylab", "--site"])
        assert result.exit_code == 0, result.output
        text = (fabric_dir / "sites" / "mylab.yaml").read_text()
        assert "site: mylab" in text
        assert "where: physical" in text
        # The active body is a real, valid SiteSpec (not just matching strings).
        SiteSpec.model_validate(yaml.safe_load(text))

    def test_init_site_hint_points_at_build(self, tmp_path, monkeypatch):
        _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init", "mylab", "--site"])
        assert result.exit_code == 0, result.output
        assert "--site mylab" in result.output

    def test_init_site_overwrites_pristine_scaffold(self, tmp_path, monkeypatch):
        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        assert runner.invoke(fabric_app, ["init", "dup", "--site"]).exit_code == 0
        written = fabric_dir / "sites" / "dup.yaml"
        result = runner.invoke(fabric_app, ["init", "dup", "--site"])
        assert result.exit_code == 0, result.output
        assert "untouched scaffold" in result.output
        assert "site: dup" in written.read_text()

    def test_init_site_refuses_to_clobber_modified_file(self, tmp_path, monkeypatch):
        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        assert runner.invoke(fabric_app, ["init", "dup", "--site"]).exit_code == 0
        written = fabric_dir / "sites" / "dup.yaml"
        written.write_text(written.read_text() + "\nssh_host: extra.example.com\n")
        before = written.read_text()
        result = runner.invoke(fabric_app, ["init", "dup", "--site"])
        assert result.exit_code == 1
        assert "already exists" in result.output
        assert written.read_text() == before  # untouched


class TestListSites:
    def _pin(self, monkeypatch, read_dirs):
        paths = pinned_paths(read_dirs[-1], *read_dirs[:-1])
        monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)

    def test_list_sites_shows_shipped_examples(self, monkeypatch):
        # Pinned (Minor from review): don't depend on the developer's real
        # config/labs.yaml lab_dirs for a passing assertion.
        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "sites"])
        assert result.exit_code == 0, result.output
        assert "example-lab" in result.output

    def test_list_sites_json_has_where(self, monkeypatch):
        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "sites", "--json"])
        assert result.exit_code == 0, result.output
        rows = json.loads(result.output)
        row = next(r for r in rows if r["name"] == "example-lab")
        assert row["where"] == "physical"
        assert row["source"] == "shipped"

    def test_list_sites_shows_user_authored_site_from_init(self, tmp_path, monkeypatch):
        """Coherence: `init <name> --site` writes into a read root, and
        `list sites` (spanning all read roots, not just examples/) then
        shows it — this is the Finding 1 contract."""
        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        result = runner.invoke(fabric_app, ["init", "mylab", "--site"])
        assert result.exit_code == 0, result.output
        assert (fabric_dir / "sites" / "mylab.yaml").is_file()

        result = runner.invoke(fabric_app, ["list", "sites"])
        assert result.exit_code == 0, result.output
        assert "mylab" in result.output

    def test_list_sites_skips_discovered_files(self, tmp_path, monkeypatch):
        """Finding 2: sites/<x>.discovered.yaml is a machine file (written
        next to user sites by a later task) and must never surface as a
        bogus `<x>.discovered` catalog entry."""
        fabric_dir = _pin_lab_dir(monkeypatch, tmp_path)
        sites_dir = fabric_dir / "sites"
        sites_dir.mkdir(parents=True)
        (sites_dir / "x.discovered.yaml").write_text("site: x\nwhere: physical\n")

        result = runner.invoke(fabric_app, ["list", "sites"])
        assert result.exit_code == 0, result.output
        assert "x.discovered" not in result.output


class TestBuildDefaultOutput:
    def test_build_without_output_lands_in_spec_hierarchy(self, tmp_path, monkeypatch):
        """No --output → <spec's hierarchy>/bound/<name>.yaml. The spec lives in the
        lab dir, so the bound lands there; REPO_FABRIC stays the library so shipped
        profiles/platforms resolve."""
        fabric_dir = tmp_path / "fabric"
        (fabric_dir / "specs").mkdir(parents=True)
        text = (REPO_FABRIC / "examples" / "containerlab-sonic-frr.yaml").read_text()
        (fabric_dir / "specs" / "lab-clab-frr.yaml").write_text(
            text.replace("fabric: containerlab-sonic-frr", "fabric: lab-clab-frr")
        )
        paths = pinned_paths(REPO_FABRIC, fabric_dir)
        monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)
        result = runner.invoke(fabric_app, ["build", "lab-clab-frr"])
        assert result.exit_code == 0, result.output
        assert (fabric_dir / "bound" / "lab-clab-frr.yaml").is_file()


class TestBuildBindingTable:
    def test_physical_build_prints_binding_table(self, tmp_path):
        out = tmp_path / "out.yaml"
        result = runner.invoke(
            fabric_app,
            [
                "build",
                "fabric/examples/physical-sonic-frr.yaml",
                "--site",
                "fabric/examples/sites/example-lab.yaml",
                "--output",
                str(out),
            ],
        )
        assert result.exit_code == 0, result.output
        assert "Binding:" in result.output
        assert "spine1 → spine-a.example.com" in result.output
        assert "leaf2 → leaf-b.example.com (gnmi: mtls-verify)" in result.output

    def test_containerlab_build_prints_no_binding_table(self, tmp_path):
        out = tmp_path / "out.yaml"
        result = runner.invoke(
            fabric_app,
            [
                "build",
                "fabric/examples/containerlab-sonic-frr.yaml",
                "--output",
                str(out),
            ],
        )
        assert result.exit_code == 0, result.output
        assert "Binding:" not in result.output
