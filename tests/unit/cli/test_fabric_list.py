"""Tests for `fabricgym fabric list` catalog introspection."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

# Repo's shipped ./fabric tree (parents[3] == repo root from tests/unit/cli/).
REPO_FABRIC = Path(__file__).resolve().parents[3] / "fabric"

runner = CliRunner()


class TestListTemplates:
    def test_bare_list_shows_help(self):
        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(fabric_app, ["list"])
        assert result.exit_code == 0, result.output
        # The templates subcommand exists at this point; later tasks add the
        # rest. The all-kinds-in-help assertion lives in TestListAll (Task 6).
        assert "templates" in result.output

    def test_templates_lists_registered_names(self):
        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(fabric_app, ["list", "templates"])
        assert result.exit_code == 0, result.output
        assert "clos" in result.output

    def test_templates_json_is_parseable_array(self):
        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(fabric_app, ["list", "templates", "--json"])
        assert result.exit_code == 0, result.output
        rows = json.loads(result.output)
        assert isinstance(rows, list)
        assert any(r["name"] == "clos" for r in rows)
        assert all({"name", "vendor", "description", "params"} <= r.keys() for r in rows)

    def test_templates_show_each_params_bounds_and_help(self):
        from fabricgym._cli.fabric import fabric_app

        rows = json.loads(runner.invoke(fabric_app, ["list", "templates", "--json"]).output)
        clos = next(r for r in rows if r["name"] == "clos")
        spines = next(d for d in clos["param_details"] if d["name"] == "spines")
        assert spines["required"] is True and spines["min"] == 1 and spines["help"]
        table = runner.invoke(fabric_app, ["list", "templates"]).output
        assert "spines=int (>=1)" in table


class TestEnumerateCatalog:
    def _pin(self, monkeypatch, read_dirs):
        from tests.fabric_paths_helpers import pinned_paths

        paths = pinned_paths(read_dirs[-1], *read_dirs[:-1])
        monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)

    def test_shipped_entries_from_repo_fabric(self, monkeypatch):
        from fabricgym._cli.fabric import _enumerate_catalog

        self._pin(monkeypatch, [REPO_FABRIC])
        entries = {e.name: e for e in _enumerate_catalog("fabric/profiles", ".yaml")}
        assert "sonic-leaf-bgp" in entries
        e = entries["sonic-leaf-bgp"]
        assert e.shipped is True
        assert e.conflict is False

    def test_custom_only_entry(self, monkeypatch, tmp_path):
        from fabricgym._cli.fabric import _enumerate_catalog

        custom = tmp_path / "custom"
        (custom / "profiles").mkdir(parents=True)
        (custom / "profiles" / "my-leaf.yaml").write_text("name: my-leaf\nkind: sonic\n")
        # custom first, shipped (REPO_FABRIC) last per load_fabric_paths' contract.
        self._pin(monkeypatch, [custom, REPO_FABRIC])
        entries = {e.name: e for e in _enumerate_catalog("fabric/profiles", ".yaml")}
        assert entries["my-leaf"].shipped is False
        assert entries["my-leaf"].conflict is False

    def test_conflict_when_name_in_two_roots(self, monkeypatch, tmp_path):
        from fabricgym._cli.fabric import _enumerate_catalog

        custom = tmp_path / "custom"
        (custom / "profiles").mkdir(parents=True)
        (custom / "profiles" / "sonic-leaf-bgp.yaml").write_text(
            "name: sonic-leaf-bgp\nkind: sonic\n"
        )
        self._pin(monkeypatch, [custom, REPO_FABRIC])
        entries = {e.name: e for e in _enumerate_catalog("fabric/profiles", ".yaml")}
        assert entries["sonic-leaf-bgp"].conflict is True
        assert len(entries["sonic-leaf-bgp"].roots) == 2

    def test_strips_compound_suffix(self, monkeypatch):
        from fabricgym._cli.fabric import _enumerate_catalog

        self._pin(monkeypatch, [REPO_FABRIC])
        names = {e.name for e in _enumerate_catalog("fabric/configs", ".conf.tmpl")}
        assert "bird-bgp" in names  # not "bird-bgp.conf"


class TestListProfiles:
    def _pin(self, monkeypatch, read_dirs):
        from tests.fabric_paths_helpers import pinned_paths

        paths = pinned_paths(read_dirs[-1], *read_dirs[:-1])
        monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)

    def test_profiles_table_shows_nos_and_routing(self, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "profiles"])
        assert result.exit_code == 0, result.output
        assert "sonic-leaf-bgp" in result.output
        assert "sonic" in result.output
        assert "bird-bgp" in result.output
        assert "shipped" in result.output

    def test_profiles_json_fields(self, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "profiles", "--json"])
        assert result.exit_code == 0, result.output
        rows = json.loads(result.output)
        row = next(r for r in rows if r["name"] == "sonic-leaf-bgp")
        assert row["nos"] == "sonic"
        assert row["routing"] == "bird-bgp"
        assert row["source"] == "shipped"

    def test_custom_profile_reports_custom(self, monkeypatch, tmp_path):
        from fabricgym._cli.fabric import fabric_app

        custom = tmp_path / "custom"
        (custom / "profiles").mkdir(parents=True)
        (custom / "profiles" / "my-leaf.yaml").write_text("name: my-leaf\nkind: sonic\n")
        self._pin(monkeypatch, [custom, REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "profiles", "--json"])
        rows = json.loads(result.output)
        assert next(r for r in rows if r["name"] == "my-leaf")["source"] == "custom"

    def test_malformed_profile_is_listed_unreadable(self, monkeypatch, tmp_path):
        from fabricgym._cli.fabric import fabric_app

        custom = tmp_path / "custom"
        (custom / "profiles").mkdir(parents=True)
        (custom / "profiles" / "broken.yaml").write_text(
            "name: broken\n"
        )  # missing required 'kind'
        self._pin(monkeypatch, [custom, REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "profiles"])
        assert result.exit_code == 0, result.output  # no crash
        assert "broken" in result.output
        assert "unreadable" in result.output

    def test_conflict_marker_in_table_and_json(self, monkeypatch, tmp_path):
        from fabricgym._cli.fabric import fabric_app

        custom = tmp_path / "custom"
        (custom / "profiles").mkdir(parents=True)
        (custom / "profiles" / "sonic-leaf-bgp.yaml").write_text(
            "name: sonic-leaf-bgp\nkind: sonic\n"
        )
        # custom first, in-repo (REPO_FABRIC) last — sonic-leaf-bgp now resolves
        # in both roots, which must surface as a non-fatal conflict.
        self._pin(monkeypatch, [custom, REPO_FABRIC])

        table = runner.invoke(fabric_app, ["list", "profiles"])
        assert table.exit_code == 0, table.output
        assert "conflict" in table.output

        as_json = runner.invoke(fabric_app, ["list", "profiles", "--json"])
        assert as_json.exit_code == 0, as_json.output
        row = next(r for r in json.loads(as_json.output) if r["name"] == "sonic-leaf-bgp")
        assert row["source"] == "conflict"
        assert len(row["conflict_roots"]) == 2


class TestListPlatforms:
    def _pin(self, monkeypatch, read_dirs):
        from tests.fabric_paths_helpers import pinned_paths

        paths = pinned_paths(read_dirs[-1], *read_dirs[:-1])
        monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)

    def test_platforms_lists_all_shipped(self, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "platforms"])
        assert result.exit_code == 0, result.output
        for name in ("containerlab", "physical", "physical-l2", "nic-host"):
            assert name in result.output

    def test_platforms_json(self, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "platforms", "--json"])
        rows = json.loads(result.output)
        names = {r["name"] for r in rows}
        assert {"containerlab", "physical", "physical-l2", "nic-host"} <= names
        assert all(r["source"] == "shipped" for r in rows)


class TestListPresets:
    def _pin(self, monkeypatch, read_dirs):
        from tests.fabric_paths_helpers import pinned_paths

        paths = pinned_paths(read_dirs[-1], *read_dirs[:-1])
        monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)

    def test_presets_list_config_templates(self, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "presets"])
        assert result.exit_code == 0, result.output
        assert "bird-bgp" in result.output
        assert "/etc/bird.conf" in result.output  # config_path meta

    def test_presets_json_has_config_path(self, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "presets", "--json"])
        rows = json.loads(result.output)
        names = {r["name"] for r in rows}
        assert {"bird-bgp", "frr-bgp", "nxos-bgp", "nxos-rocev2-qos"} <= names
        bird = next(r for r in rows if r["name"] == "bird-bgp")
        assert bird["config_path"] == "/etc/bird.conf"


class TestListAll:
    def _pin(self, monkeypatch, read_dirs):
        from tests.fabric_paths_helpers import pinned_paths

        paths = pinned_paths(read_dirs[-1], *read_dirs[:-1])
        monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)

    def test_bare_list_help_shows_all_kinds(self):
        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(fabric_app, ["list"])
        assert result.exit_code == 0, result.output
        for kind in ("templates", "profiles", "platforms", "presets"):
            assert kind in result.output

    def test_all_renders_every_catalog(self, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "--all"])
        assert result.exit_code == 0, result.output
        assert "clos" in result.output  # templates
        assert "sonic-leaf-bgp" in result.output  # profiles
        assert "containerlab" in result.output  # platforms
        assert "bird-bgp" in result.output  # presets

    def test_all_short_flag(self, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "-a"])
        assert result.exit_code == 0, result.output
        assert "clos" in result.output

    def test_all_json_is_keyed_object(self, monkeypatch):
        from fabricgym._cli.fabric import fabric_app

        self._pin(monkeypatch, [REPO_FABRIC])
        result = runner.invoke(fabric_app, ["list", "--all", "--json"])
        assert result.exit_code == 0, result.output
        obj = json.loads(result.output)
        assert list(obj.keys()) == ["templates", "platforms", "profiles", "presets"]
        assert any(r["name"] == "clos" for r in obj["templates"])
        assert any(r["name"] == "sonic-leaf-bgp" for r in obj["profiles"])

    def test_list_json_without_all_shows_help(self):
        from fabricgym._cli.fabric import fabric_app

        result = runner.invoke(fabric_app, ["list", "--json"])
        assert result.exit_code == 0, result.output
        for kind in ("templates", "profiles", "platforms", "presets"):
            assert kind in result.output
