"""
Tests for TopologyLinter layers 1-2: YAML parse + Pydantic model validation.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from fabricgym._validation.topology_lint import LintDiagnostic, LintResult, TopologyLinter
from tests.unit.validation.helpers import make_minimal_bound, write_containerlab_platform


@pytest.fixture(autouse=True)
def _library_is_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests build their ``fabric/`` library under tmp_path; lint reads the library
    of the installation, so make tmp_path its workspace."""
    from tests.fabric_paths_helpers import workspace_is

    workspace_is(monkeypatch, tmp_path)


# ---------------------------------------------------------------------------
# LintDiagnostic
# ---------------------------------------------------------------------------


class TestLintDiagnostic:
    def test_fields_required(self):
        d = LintDiagnostic(file=Path("foo.yaml"), severity="error", message="bad")
        assert d.file == Path("foo.yaml")
        assert d.severity == "error"
        assert d.message == "bad"
        assert d.line is None

    def test_optional_line(self):
        d = LintDiagnostic(file=Path("foo.yaml"), severity="warning", message="hmm", line=42)
        assert d.line == 42


# ---------------------------------------------------------------------------
# LintResult
# ---------------------------------------------------------------------------


class TestLintResult:
    def _error(self, msg: str = "e") -> LintDiagnostic:
        return LintDiagnostic(file=Path("f.yaml"), severity="error", message=msg)

    def _warning(self, msg: str = "w") -> LintDiagnostic:
        return LintDiagnostic(file=Path("f.yaml"), severity="warning", message=msg)

    def test_ok_empty(self):
        r = LintResult(diagnostics=[])
        assert r.ok is True

    def test_ok_warnings_only(self):
        r = LintResult(diagnostics=[self._warning()])
        assert r.ok is True

    def test_not_ok_with_error(self):
        r = LintResult(diagnostics=[self._error()])
        assert r.ok is False

    def test_errors_property(self):
        r = LintResult(diagnostics=[self._error("e1"), self._warning(), self._error("e2")])
        assert len(r.errors) == 2
        assert all(d.severity == "error" for d in r.errors)

    def test_warnings_property(self):
        r = LintResult(diagnostics=[self._error(), self._warning("w1"), self._warning("w2")])
        assert len(r.warnings) == 2
        assert all(d.severity == "warning" for d in r.warnings)

    def test_merge_combines_diagnostics(self):
        a = LintResult(diagnostics=[self._error("a")])
        b = LintResult(diagnostics=[self._warning("b")])
        merged = a.merge(b)
        assert len(merged.diagnostics) == 2
        messages = {d.message for d in merged.diagnostics}
        assert messages == {"a", "b"}

    def test_merge_returns_new_instance(self):
        a = LintResult(diagnostics=[self._error()])
        b = LintResult(diagnostics=[])
        merged = a.merge(b)
        assert merged is not a
        assert merged is not b


# ---------------------------------------------------------------------------
# Fixtures for valid YAML content
# ---------------------------------------------------------------------------

VALID_PROFILE_DATA = {
    "name": "sonic-vs",
    "kind": "sonic",
    "nos_version": "4.2.0",
    "nos_interface_naming": {"format": "Ethernet{n}", "start": 0, "stride": 1},
}

VALID_BINDING_DATA = {
    "defaults": {"spine": "sonic-vs", "leaf": "sonic-vs"},
}

VALID_PLATFORM_DATA = {
    "name": "clos",
    "addressing": {
        "source": "allocate",
        "fabric_base": "10.0.0.0/16",
        "host_base": "10.1.0.0/16",
    },
    "role_defaults": {
        "spine": {"nos": "linux"},
        "leaf": {"nos": "linux"},
        "host": {"nos": "linux"},
    },
    "kind_mappings": {
        "sonic": {
            "config_method": "frr",
            "telemetry": "none",
        }
    },
}

VALID_CREDENTIALS_DATA = {
    "credentials": {
        "default": {
            "method": "password",
            "username": "admin",
            "password": "secret",
        }
    }
}


# ---------------------------------------------------------------------------
# TopologyLinter — helpers
# ---------------------------------------------------------------------------


def _write_yaml(tmp_path: Path, name: str, data: object) -> Path:
    p = tmp_path / name
    p.write_text(yaml.dump(data))
    return p


def _write_raw(tmp_path: Path, name: str, content: str) -> Path:
    p = tmp_path / name
    p.write_text(content)
    return p


# ---------------------------------------------------------------------------
# TopologyLinter.lint_profile
# ---------------------------------------------------------------------------


class TestLintProfile:
    def test_valid_profile(self, tmp_path):
        path = _write_yaml(tmp_path, "profile.yaml", VALID_PROFILE_DATA)
        result = TopologyLinter().lint_profile(path)
        assert result.ok
        assert result.diagnostics == []

    def test_invalid_yaml(self, tmp_path):
        path = _write_raw(tmp_path, "profile.yaml", "key: [unclosed")
        result = TopologyLinter().lint_profile(path)
        assert not result.ok
        assert len(result.errors) == 1
        assert "profile.yaml" in str(result.errors[0].file)

    def test_invalid_model_missing_field(self, tmp_path):
        data = {k: v for k, v in VALID_PROFILE_DATA.items() if k != "name"}
        path = _write_yaml(tmp_path, "profile.yaml", data)
        result = TopologyLinter().lint_profile(path)
        assert not result.ok
        assert len(result.errors) >= 1

    def test_invalid_model_wrong_type(self, tmp_path):
        data = {**VALID_PROFILE_DATA, "nos_version": None}
        path = _write_yaml(tmp_path, "profile.yaml", data)
        result = TopologyLinter().lint_profile(path)
        assert not result.ok

    def test_error_references_file(self, tmp_path):
        path = _write_raw(tmp_path, "profile.yaml", ": bad")
        result = TopologyLinter().lint_profile(path)
        assert result.errors[0].file == path


# ---------------------------------------------------------------------------
# TopologyLinter.lint_binding
# ---------------------------------------------------------------------------


class TestLintBinding:
    def test_valid_binding(self, tmp_path):
        path = _write_yaml(tmp_path, "binding.yaml", VALID_BINDING_DATA)
        result = TopologyLinter().lint_binding(path)
        assert result.ok

    def test_invalid_yaml(self, tmp_path):
        path = _write_raw(tmp_path, "binding.yaml", "key: [unclosed")
        result = TopologyLinter().lint_binding(path)
        assert not result.ok

    def test_invalid_model_missing_defaults(self, tmp_path):
        path = _write_yaml(tmp_path, "binding.yaml", {"overrides": {}})
        result = TopologyLinter().lint_binding(path)
        assert not result.ok

    def test_error_references_file(self, tmp_path):
        path = _write_raw(tmp_path, "binding.yaml", ": bad")
        result = TopologyLinter().lint_binding(path)
        assert result.errors[0].file == path


# ---------------------------------------------------------------------------
# TopologyLinter.lint_platform
# ---------------------------------------------------------------------------


class TestLintPlatform:
    def test_valid_platform(self, tmp_path):
        path = _write_yaml(tmp_path, "platform.yaml", VALID_PLATFORM_DATA)
        result = TopologyLinter().lint_platform(path)
        assert result.ok

    def test_invalid_yaml(self, tmp_path):
        path = _write_raw(tmp_path, "platform.yaml", "key: [unclosed")
        result = TopologyLinter().lint_platform(path)
        assert not result.ok

    def test_invalid_model_missing_addressing(self, tmp_path):
        data = {k: v for k, v in VALID_PLATFORM_DATA.items() if k != "addressing"}
        path = _write_yaml(tmp_path, "platform.yaml", data)
        result = TopologyLinter().lint_platform(path)
        assert not result.ok

    def test_missing_role_defaults_is_an_actionable_error(self, tmp_path):
        data = {k: v for k, v in VALID_PLATFORM_DATA.items() if k != "role_defaults"}
        path = _write_yaml(tmp_path, "platform.yaml", data)
        result = TopologyLinter().lint_platform(path)
        assert not result.ok
        msg = result.errors[0].message
        assert msg.startswith("Value error, platform 'clos' has no role_defaults:")
        assert "host: {nos: linux}" in msg

    def test_error_references_file(self, tmp_path):
        path = _write_raw(tmp_path, "platform.yaml", ": bad")
        result = TopologyLinter().lint_platform(path)
        assert result.errors[0].file == path


# ---------------------------------------------------------------------------
# TopologyLinter.lint_credentials
# ---------------------------------------------------------------------------


class TestLintCredentials:
    def test_valid_credentials(self, tmp_path):
        path = _write_yaml(tmp_path, "credentials.yaml", VALID_CREDENTIALS_DATA)
        result = TopologyLinter().lint_credentials(path)
        assert result.ok

    def test_invalid_yaml(self, tmp_path):
        path = _write_raw(tmp_path, "credentials.yaml", "key: [unclosed")
        result = TopologyLinter().lint_credentials(path)
        assert not result.ok

    def test_invalid_credential_method(self, tmp_path):
        data = {
            "credentials": {
                "bad": {"method": "unknown_method", "username": "admin", "password": "x"}
            }
        }
        path = _write_yaml(tmp_path, "credentials.yaml", data)
        result = TopologyLinter().lint_credentials(path)
        assert not result.ok
        assert len(result.errors) >= 1

    def test_missing_username(self, tmp_path):
        data = {"credentials": {"bad": {"method": "password", "password": "x"}}}
        path = _write_yaml(tmp_path, "credentials.yaml", data)
        result = TopologyLinter().lint_credentials(path)
        assert not result.ok

    def test_empty_credentials_ok(self, tmp_path):
        path = _write_yaml(tmp_path, "credentials.yaml", {"credentials": {}})
        result = TopologyLinter().lint_credentials(path)
        assert result.ok

    def test_error_references_file(self, tmp_path):
        path = _write_raw(tmp_path, "credentials.yaml", ": bad")
        result = TopologyLinter().lint_credentials(path)
        assert result.errors[0].file == path


# ---------------------------------------------------------------------------
# Cross-reference helpers
# ---------------------------------------------------------------------------


def _make_fabric_root(tmp_path: Path) -> Path:
    """Create a fabric root with valid YAML files in the expected subdirs."""
    root = tmp_path / "fabric"
    for sub in ("profiles", "bindings", "platforms", "credentials"):
        (root / sub).mkdir(parents=True)
    return root


def _write_profile(root: Path, name: str = "sonic-vs", kind: str = "sonic") -> Path:
    data = {
        "name": name,
        "kind": kind,
        "nos_version": "4.2.0",
        "nos_interface_naming": {"format": "Ethernet{n}", "start": 0, "stride": 1},
    }
    p = root / "profiles" / f"{name}.yaml"
    p.write_text(yaml.dump(data))
    return p


def _write_binding(
    root: Path,
    defaults: dict | None = None,
    overrides: dict | None = None,
    credentials: str | None = None,
    filename: str = "binding.yaml",
) -> Path:
    """Write a raw binding YAML for lint testing.

    When ``credentials`` is passed, emits the LEGACY (invalid) top-level
    ``credentials`` field — used to exercise the migration-error path in
    ``RoleBinding.model_validate``.
    """
    data: dict = {"defaults": defaults or {"spine": "sonic-vs", "leaf": "sonic-vs"}}
    if overrides:
        data["overrides"] = overrides
    if credentials:
        data["credentials"] = credentials
    p = root / "bindings" / filename
    p.write_text(yaml.dump(data))
    return p


def _write_platform(
    root: Path,
    kind_mappings: dict | None = None,
    filename: str = "platform.yaml",
) -> Path:
    data = {
        "name": "clos",
        "addressing": {
            "source": "allocate",
            "fabric_base": "10.0.0.0/16",
            "host_base": "10.1.0.0/16",
        },
        "role_defaults": {
            "spine": {"nos": "linux"},
            "leaf": {"nos": "linux"},
            "host": {"nos": "linux"},
        },
        "kind_mappings": kind_mappings or {"sonic": {"config_method": "frr", "telemetry": "none"}},
    }
    p = root / "platforms" / filename
    p.write_text(yaml.dump(data))
    return p


def _write_credentials(
    root: Path,
    cred_names: list[str] | None = None,
    filename: str = "credentials.yaml",
) -> Path:
    cred_names = cred_names or ["default"]
    creds = {
        name: {"method": "password", "username": "admin", "password": "secret"}
        for name in cred_names
    }
    data = {"credentials": creds}
    p = root / "credentials" / filename
    p.write_text(yaml.dump(data))
    return p


# ---------------------------------------------------------------------------
# TopologyLinter.lint_all — Layer 3 cross-reference checks
# ---------------------------------------------------------------------------


class TestLintAll:
    def test_all_valid_no_errors(self, tmp_path: Path):
        root = _make_fabric_root(tmp_path)
        _write_profile(root)
        _write_binding(root)
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert result.ok
        assert result.errors == []

    def test_binding_references_nonexistent_profile(self, tmp_path: Path):
        root = _make_fabric_root(tmp_path)
        _write_profile(root, name="sonic-vs", kind="sonic")
        # binding defaults reference a profile name that doesn't exist
        _write_binding(root, defaults={"spine": "sonic-vs", "leaf": "nonexistent"})
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert not result.ok
        errors = result.errors
        assert any("nonexistent" in e.message for e in errors)

    def test_binding_override_references_nonexistent_profile(self, tmp_path: Path):
        root = _make_fabric_root(tmp_path)
        _write_profile(root, name="sonic-vs", kind="sonic")
        _write_binding(
            root,
            overrides={"node1": {"profile": "missing-profile", "defaults": {}}},
        )
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert not result.ok
        assert any("missing-profile" in e.message for e in result.errors)

    def test_binding_with_legacy_credentials_rejected_at_load(self, tmp_path: Path):
        """A binding with top-level 'credentials:' is rejected with a migration error
        pointing users at the PhysicalInventory (not a cross-ref error)."""
        root = _make_fabric_root(tmp_path)
        _write_profile(root)
        _write_binding(root, credentials="no-such-cred")
        _write_platform(root)
        _write_credentials(root, cred_names=["default"])

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert not result.ok
        assert any("inventory" in e.message.lower() for e in result.errors)

    def test_binding_override_with_legacy_credentials_rejected_at_load(self, tmp_path: Path):
        """A binding override with 'credentials:' is rejected with a migration error."""
        root = _make_fabric_root(tmp_path)
        _write_profile(root)
        _write_binding(
            root,
            overrides={"node1": {"profile": "sonic-vs", "defaults": {}, "credentials": "ghost"}},
        )
        _write_platform(root)
        _write_credentials(root, cred_names=["default"])

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert not result.ok
        assert any("credentials" in e.message for e in result.errors)

    def test_profile_kind_missing_from_platform_is_warning(self, tmp_path: Path):
        root = _make_fabric_root(tmp_path)
        _write_profile(root, name="sonic-vs", kind="sonic")
        _write_profile(root, name="ceos", kind="ceos")
        _write_binding(root, defaults={"spine": "sonic-vs", "leaf": "ceos"})
        # platform only has 'sonic', not 'ceos'
        _write_platform(
            root, kind_mappings={"sonic": {"config_method": "frr", "telemetry": "none"}}
        )
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        # warnings, not errors
        assert result.ok
        assert len(result.warnings) >= 1
        assert any("ceos" in w.message for w in result.warnings)

    def test_layer12_errors_short_circuit(self, tmp_path: Path):
        """If layer 1-2 has errors, lint_all returns immediately without cross-ref checks."""
        root = _make_fabric_root(tmp_path)
        # Write invalid profile YAML
        (root / "profiles" / "bad.yaml").write_text(": bad")
        _write_binding(root)
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert not result.ok
        # Should only have the YAML parse error, no cross-ref diagnostics
        assert len(result.errors) == 1
        assert "YAML" in result.errors[0].message or "bad" in result.errors[0].message

    def test_empty_dirs_ok(self, tmp_path: Path):
        """Empty fabric root with no files should lint clean."""
        root = _make_fabric_root(tmp_path)
        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert result.ok


# ---------------------------------------------------------------------------
# Helper: write a profile with template fields
# ---------------------------------------------------------------------------


def _write_profile_with_templates(
    root: Path,
    name: str = "sonic-vs",
    kind: str = "sonic",
    fabric_link_config: list[str] | None = None,
    host_link_config: list[str] | None = None,
    global_config: list[str] | None = None,
    startup_config: str | None = None,
    defaults: dict | None = None,
) -> Path:
    data: dict = {
        "name": name,
        "kind": kind,
        "nos_version": "4.2.0",
        "nos_interface_naming": {"format": "Ethernet{n}", "start": 0, "stride": 1},
    }
    if fabric_link_config is not None:
        data["fabric_link_config"] = fabric_link_config
    if host_link_config is not None:
        data["host_link_config"] = host_link_config
    if global_config is not None:
        data["global_config"] = global_config
    if startup_config is not None:
        data["startup_config"] = startup_config
    if defaults is not None:
        data["defaults"] = defaults
    p = root / "profiles" / f"{name}.yaml"
    p.write_text(yaml.dump(data))
    return p


# ---------------------------------------------------------------------------
# TopologyLinter.lint_all — Layer 4 template variable checks
# ---------------------------------------------------------------------------


class TestLintAllTemplateVars:
    def test_valid_builtin_vars_ok(self, tmp_path: Path):
        """Templates using builtin vars (interface, node_name, peer_name) are valid."""
        root = _make_fabric_root(tmp_path)
        _write_profile_with_templates(
            root,
            fabric_link_config=[
                "interface {interface}",
                "description link to {peer_name} on {node_name}",
            ],
        )
        _write_binding(root)
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert result.ok
        assert result.errors == []

    def test_valid_deploy_time_vars_ok(self, tmp_path: Path):
        """Templates using deploy-time vars (ip, prefix_len, peer_ip) are valid."""
        root = _make_fabric_root(tmp_path)
        _write_profile_with_templates(
            root,
            fabric_link_config=[
                "ip address {ip}/{prefix_len}",
                "neighbor {peer_ip} remote-as 65000",
            ],
        )
        _write_binding(root)
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert result.ok
        assert result.errors == []

    def test_valid_custom_default_key_ok(self, tmp_path: Path):
        """A template var that matches a key in profile.defaults is valid."""
        root = _make_fabric_root(tmp_path)
        _write_profile_with_templates(
            root,
            defaults={"asn": 65001},
            fabric_link_config=["router bgp {asn}"],
        )
        _write_binding(root)
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert result.ok
        assert result.errors == []

    def test_unknown_var_is_error(self, tmp_path: Path):
        """An unknown template variable produces an error."""
        root = _make_fabric_root(tmp_path)
        _write_profile_with_templates(
            root,
            fabric_link_config=["interface {iface}"],
        )
        _write_binding(root)
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert not result.ok
        assert any("iface" in e.message for e in result.errors)

    def test_unknown_var_suggests_close_match(self, tmp_path: Path):
        """An unknown var that is close to a known var includes a suggestion."""
        root = _make_fabric_root(tmp_path)
        _write_profile_with_templates(
            root,
            fabric_link_config=["interface {iface}"],  # typo for 'interface'
        )
        _write_binding(root)
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        errors = [e for e in result.errors if "iface" in e.message]
        assert len(errors) >= 1
        # Should suggest 'interface' as a close match
        assert any("interface" in e.message for e in errors)

    def test_profile_with_no_templates_ok(self, tmp_path: Path):
        """Profile with no template fields (only required fields) lints clean."""
        root = _make_fabric_root(tmp_path)
        _write_profile(root)  # uses the minimal profile writer (no templates)
        _write_binding(root)
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert result.ok
        assert result.errors == []

    def test_startup_config_unknown_var_is_error(self, tmp_path: Path):
        """Unknown var in startup_config (single string) produces an error."""
        root = _make_fabric_root(tmp_path)
        _write_profile_with_templates(
            root,
            startup_config="hostname {hostname_typo}",
        )
        _write_binding(root)
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert not result.ok
        assert any("hostname_typo" in e.message for e in result.errors)

    def test_all_template_fields_checked(self, tmp_path: Path):
        """Unknown vars in host_link_config and global_config are also detected."""
        root = _make_fabric_root(tmp_path)
        _write_profile_with_templates(
            root,
            host_link_config=["ip address {bad_var1}"],
            global_config=["set system {bad_var2}"],
        )
        _write_binding(root)
        _write_platform(root)
        _write_credentials(root)

        result = TopologyLinter().lint_all(root, auto_fix=False)
        assert not result.ok
        messages = " ".join(e.message for e in result.errors)
        assert "bad_var1" in messages
        assert "bad_var2" in messages


# ---------------------------------------------------------------------------
# TopologyLinter.lint_bound
# ---------------------------------------------------------------------------


def _write_netshoot_profile(root: Path) -> Path:
    """Profile fixture for the host nodes used by make_minimal_bound."""
    data = {
        "name": "netshoot-host",
        "kind": "linux",
        "nos_version": "latest",
        "nos_interface_naming": {"format": "eth{n}", "start": 1, "stride": 1},
    }
    p = root / "profiles" / "netshoot-host.yaml"
    p.write_text(yaml.dump(data))
    return p


class TestLintBound:
    def test_clean_bound_lints_clean(self, tmp_path: Path, monkeypatch):
        """Happy path: a fully-allocated bound with valid sources produces no errors."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path)

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        assert result.ok, [d.message for d in result.errors]

    def test_link_with_unknown_node_errors(self, tmp_path: Path, monkeypatch):
        """A link referencing a node not in nodes is an error."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path)
        # Corrupt the link's dst_node to a non-existent name.
        import yaml as _yaml

        data = _yaml.safe_load(bound_path.read_text())
        data["links"][0]["dst_node"] = "ghost"
        bound_path.write_text(_yaml.dump(data))

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        assert not result.ok
        assert any("ghost" in d.message for d in result.errors)

    def test_link_endpoint_not_in_node_interfaces_errors(self, tmp_path: Path, monkeypatch):
        """A link referencing a port not declared on its node is an error."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path)
        import yaml as _yaml

        data = _yaml.safe_load(bound_path.read_text())
        data["links"][0]["src_port"] = "Ethernet999"
        bound_path.write_text(_yaml.dump(data))

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        assert not result.ok
        assert any("Ethernet999" in d.message for d in result.errors)

    def test_node_interface_peer_disagrees_with_link_errors(self, tmp_path: Path, monkeypatch):
        """When the per-node peer record diverges from the top-level link, that's an error."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path)
        import yaml as _yaml

        data = _yaml.safe_load(bound_path.read_text())
        # host1.eth1.peer says 'host2', but mutate it to a third (nonexistent) name.
        data["nodes"][0]["interfaces"][0]["peer"] = "elsewhere"
        bound_path.write_text(_yaml.dump(data))

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        assert not result.ok
        msgs = " ".join(d.message for d in result.errors)
        assert "elsewhere" in msgs or "peer" in msgs.lower()

    def test_orphan_interface_warns(self, tmp_path: Path, monkeypatch):
        """An interface declared on a node but not used by any link is a warning, not error."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path)
        import yaml as _yaml

        data = _yaml.safe_load(bound_path.read_text())
        # Add an extra interface to host1 that no link references.
        data["nodes"][0]["interfaces"].append(
            {
                "name": "eth99",
                "port_index": 99,
                "peer": "nowhere",
                "peer_port": "x",
                "ip": None,
                "prefix_len": None,
            }
        )
        bound_path.write_text(_yaml.dump(data))

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        # Orphan should be a warning, but the orphan iface's peer 'nowhere' is also unknown,
        # which is itself an error from the symmetric peer check. So we just confirm the
        # warning appears for the orphan.
        warning_msgs = " ".join(d.message for d in result.warnings)
        assert "eth99" in warning_msgs and (
            "not used" in warning_msgs or "orphan" in warning_msgs.lower()
        )

    def test_null_ip_with_allocate_platform_errors(self, tmp_path: Path, monkeypatch):
        """Allocate platform + null IP = error (allocator should have populated it)."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)  # source: allocate
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path, full_l3=False)

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        assert not result.ok
        msgs = " ".join(d.message for d in result.errors)
        assert "no IP" in msgs and "allocate" in msgs

    def test_null_ip_with_adopt_platform_warns(self, tmp_path: Path, monkeypatch):
        """Adopt platform + null IP = warning, with hint to run topology adopt."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        # Write a physical platform file with addressing.source=adopt
        platform_data = {
            "name": "physical",
            "addressing": {"source": "adopt"},
            "role_defaults": {
                "spine": {"nos": "linux"},
                "leaf": {"nos": "linux"},
                "host": {"nos": "linux"},
            },
            "kind_mappings": {"linux": {"config_method": "ssh", "telemetry": "none"}},
        }
        (root / "platforms" / "physical.yaml").write_text(yaml.dump(platform_data))
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path, platform="physical", full_l3=False)

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        # Addressing diagnostics under adopt are warnings; result.ok stays True
        # for these (other checks still run).
        warnings_msgs = " ".join(d.message for d in result.warnings)
        assert "no IP" in warnings_msgs
        assert "fabric adopt" in warnings_msgs
        # No addressing-related errors.
        addressing_errors = [d for d in result.errors if "no IP" in d.message]
        assert addressing_errors == []

    def test_null_ip_follows_the_site_mode_not_the_platform(self, tmp_path: Path, monkeypatch):
        """A bound built with a site `mode: none` over an allocate platform has
        no IPs on purpose; the recorded mode, not the platform's, sets severity."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)  # source: allocate
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path, full_l3=False)
        data = yaml.safe_load(bound_path.read_text())
        data["addressing_source"] = "none"
        bound_path.write_text(yaml.dump(data))

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        assert [d.message for d in result.errors if "no IP" in d.message] == []
        assert any("site addressing.mode = none" in d.message for d in result.warnings)

    def test_no_credentials_field_skips_check(self, tmp_path: Path, monkeypatch):
        """credentials=None: no diagnostic from this check."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path, credentials=None)

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        creds_diags = [d for d in result.diagnostics if "credentials" in d.message.lower()]
        assert creds_diags == [], creds_diags

    def test_credentials_label_resolves_to_existing_file(self, tmp_path: Path, monkeypatch):
        """credentials='lab-creds' + lab-creds.yaml exists: no error from this check."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        _write_credentials(root, cred_names=["lab-creds"], filename="lab-creds.yaml")
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path, credentials="lab-creds")

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        # No credentials-resolution errors.
        cred_errors = [
            d
            for d in result.errors
            if "credentials" in d.message.lower() and "lab-creds" in d.message
        ]
        assert cred_errors == [], cred_errors

    def test_credentials_label_unresolved_errors(self, tmp_path: Path, monkeypatch):
        """credentials='ghost' but no fabric/credentials/ghost.yaml: error."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path, credentials="ghost")

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        assert not result.ok
        msgs = " ".join(d.message for d in result.errors)
        assert "ghost" in msgs

    def test_interface_name_matches_profile_naming(self, tmp_path: Path, monkeypatch):
        """Profile says 'eth{n}' start=1 → port_index=1 → 'eth1'. Happy path: no errors."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)  # format='eth{n}', start=1
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path)

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        naming_errors = [d for d in result.errors if "nos_interface_naming" in d.message]
        assert naming_errors == [], naming_errors

    def test_interface_name_mismatch_errors(self, tmp_path: Path, monkeypatch):
        """Profile says 'eth1', bound has 'Ethernet0/0' for port_index=1: error."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path)
        import yaml as _yaml

        data = _yaml.safe_load(bound_path.read_text())
        data["nodes"][0]["interfaces"][0]["name"] = "Ethernet0/0"
        # Keep the link's port name in sync so the graph check doesn't also fire.
        data["links"][0]["src_port"] = "Ethernet0/0"
        # Update the peer record on host2 so peer-disagreement check stays quiet.
        data["nodes"][1]["interfaces"][0]["peer_port"] = "Ethernet0/0"
        bound_path.write_text(_yaml.dump(data))

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        assert not result.ok
        msgs = " ".join(d.message for d in result.errors)
        assert "Ethernet0/0" in msgs and "eth1" in msgs

    def test_missing_profile_skips_naming_check(self, tmp_path: Path, monkeypatch):
        """If the profile YAML is missing, naming check is silently skipped."""
        root = _make_fabric_root(tmp_path)
        # Deliberately do NOT write netshoot-host profile.
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path)

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        # No naming-related error (transitive lint will warn about missing profile,
        # but that's a different diagnostic).
        naming_errors = [d for d in result.errors if "nos_interface_naming" in d.message]
        assert naming_errors == []

    def test_transitive_lint_includes_binding(self, tmp_path: Path, monkeypatch):
        """When bound.binding is set, the binding YAML is linted as part of --bound."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        # Write a binding that references a nonexistent profile — that's a cross-ref error.
        _write_binding(
            root,
            defaults={"host": "ghost-profile"},
            filename="all-linux.yaml",
        )
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path, binding="all-linux")

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        # The binding error surfaces somewhere in the result.
        all_msgs = " ".join(d.message for d in result.diagnostics)
        assert "ghost-profile" in all_msgs

    def test_legacy_bound_without_binding_field_warns(self, tmp_path: Path, monkeypatch):
        """Bound with binding=None: warning that prompts a rebuild."""
        root = _make_fabric_root(tmp_path)
        _write_netshoot_profile(root)
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path, binding=None)

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        warning_msgs = " ".join(d.message for d in result.warnings)
        assert "no 'binding' field" in warning_msgs
        assert "rebuild" in warning_msgs

    def test_missing_referenced_profile_warns(self, tmp_path: Path, monkeypatch):
        """Bound references a profile whose YAML doesn't exist: warning, not error."""
        root = _make_fabric_root(tmp_path)
        # No profile file written
        write_containerlab_platform(root)
        monkeypatch.chdir(tmp_path)

        bound_path = tmp_path / "bound.yaml"
        make_minimal_bound(bound_path)

        result = TopologyLinter().lint_bound(bound_path, auto_fix=False)
        warning_msgs = " ".join(d.message for d in result.warnings)
        assert "netshoot-host" in warning_msgs and "transitive lint skipped" in warning_msgs
