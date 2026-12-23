"""Tests for file_kind discriminator: mismatch detection, auto-fix, directory checks."""

from __future__ import annotations

from pathlib import Path

import yaml

from fabricgym._validation.topology_lint import TopologyLinter


def _write_yaml(path: Path, data: dict) -> Path:
    path.write_text(yaml.dump(data))
    return path


# ---------------------------------------------------------------------------
# Valid file data for each type
# ---------------------------------------------------------------------------

PROFILE_DATA = {
    "file_kind": "profile",
    "name": "test",
    "kind": "linux",
    "nos_version": "latest",
    "nos_interface_naming": "eth{n}",
}

BINDING_DATA = {
    "file_kind": "binding",
    "defaults": {"spine": "test", "leaf": "test"},
}

PLATFORM_DATA = {
    "file_kind": "platform",
    "name": "test",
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
    "kind_mappings": {"linux": {"config_method": "exec", "telemetry": "none"}},
}


# ---------------------------------------------------------------------------
# file_kind mismatch detection
# ---------------------------------------------------------------------------


class TestFileKindMismatch:
    """Lint methods reject files whose file_kind doesn't match the expected type."""

    def test_bound_topology_rejected_as_binding(self, tmp_path: Path):
        path = _write_yaml(tmp_path / "f.yaml", {"file_kind": "bound_topology", "name": "x"})
        result = TopologyLinter().lint_binding(path)
        assert not result.ok
        assert "BoundTopology" in result.errors[0].message
        assert "binding" in result.errors[0].message

    def test_deployed_topology_rejected_as_profile(self, tmp_path: Path):
        path = _write_yaml(tmp_path / "f.yaml", {"file_kind": "deployed_topology", "name": "x"})
        result = TopologyLinter().lint_profile(path)
        assert not result.ok
        assert "DeployedTopology" in result.errors[0].message

    def test_profile_rejected_as_platform(self, tmp_path: Path):
        path = _write_yaml(tmp_path / "f.yaml", PROFILE_DATA)
        result = TopologyLinter().lint_platform(path)
        assert not result.ok
        assert "DeviceProfile" in result.errors[0].message

    def test_binding_rejected_as_credentials(self, tmp_path: Path):
        path = _write_yaml(tmp_path / "f.yaml", BINDING_DATA)
        result = TopologyLinter().lint_credentials(path)
        assert not result.ok
        assert "RoleBinding" in result.errors[0].message

    def test_no_file_kind_passes_through(self, tmp_path: Path):
        """Files without file_kind are not rejected by the mismatch check."""
        data = {k: v for k, v in PROFILE_DATA.items() if k != "file_kind"}
        path = _write_yaml(tmp_path / "f.yaml", data)
        result = TopologyLinter().lint_profile(path)
        assert result.ok

    def test_correct_file_kind_passes(self, tmp_path: Path):
        path = _write_yaml(tmp_path / "f.yaml", PROFILE_DATA)
        result = TopologyLinter().lint_profile(path)
        assert result.ok


# ---------------------------------------------------------------------------
# file_kind auto-fix
# ---------------------------------------------------------------------------


class TestFileKindAutoFix:
    def test_missing_file_kind_gets_inserted(self, tmp_path: Path):
        """lint_all auto-fixes missing file_kind fields."""
        root = tmp_path / "root"
        (root / "profiles").mkdir(parents=True)
        data = {k: v for k, v in PROFILE_DATA.items() if k != "file_kind"}
        _write_yaml(root / "profiles" / "test.yaml", data)

        # Also need binding/platform/credentials for lint_all
        (root / "bindings").mkdir()
        (root / "platforms").mkdir()
        (root / "credentials").mkdir()

        TopologyLinter().lint_all(root, auto_fix=True)

        fixed = yaml.safe_load((root / "profiles" / "test.yaml").read_text())
        assert fixed.get("file_kind") == "profile"

    def test_no_fix_mode_preserves_file(self, tmp_path: Path):
        """With auto_fix=False, files are not modified."""
        root = tmp_path / "root"
        (root / "profiles").mkdir(parents=True)
        (root / "bindings").mkdir()
        (root / "platforms").mkdir()
        (root / "credentials").mkdir()
        data = {k: v for k, v in PROFILE_DATA.items() if k != "file_kind"}
        _write_yaml(root / "profiles" / "test.yaml", data)

        result = TopologyLinter().lint_all(root, auto_fix=False)

        fixed = yaml.safe_load((root / "profiles" / "test.yaml").read_text())
        assert "file_kind" not in fixed
        # Should still report the warning
        assert any("file_kind" in w.message for w in result.warnings)

    def test_fix_inserts_after_modeline(self, tmp_path: Path):
        """file_kind is inserted after the modeline, not before it."""
        root = tmp_path / "root"
        (root / "profiles").mkdir(parents=True)
        (root / "bindings").mkdir()
        (root / "platforms").mkdir()
        (root / "credentials").mkdir()
        content = "# yaml-language-server: $schema=../schemas/profile.json\nname: test\nkind: linux\nnos_version: latest\nnos_interface_naming: 'eth{n}'\n"
        (root / "profiles" / "test.yaml").write_text(content)

        TopologyLinter().lint_all(root, auto_fix=True)

        lines = (root / "profiles" / "test.yaml").read_text().split("\n")
        assert lines[0].startswith("# yaml-language-server")
        assert lines[1] == "file_kind: profile"


# ---------------------------------------------------------------------------
# Directory placement check
# ---------------------------------------------------------------------------


class TestDirectoryPlacement:
    def test_file_in_wrong_directory_warns(self, tmp_path: Path):
        """A profile in a non-profiles/ directory produces a warning."""
        path = _write_yaml(tmp_path / "test.yaml", PROFILE_DATA)
        linter = TopologyLinter()
        result = linter._check_file_kinds([(path, "profile")], auto_fix=False)
        dir_warnings = [w for w in result.warnings if "expected in" in w.message]
        assert len(dir_warnings) == 1
        assert "profiles/" in dir_warnings[0].message

    def test_file_in_correct_directory_no_warning(self, tmp_path: Path):
        """A profile in profiles/ does not produce a directory warning."""
        profiles_dir = tmp_path / "profiles"
        profiles_dir.mkdir()
        path = _write_yaml(profiles_dir / "test.yaml", PROFILE_DATA)
        linter = TopologyLinter()
        result = linter._check_file_kinds([(path, "profile")], auto_fix=False)
        dir_warnings = [w for w in result.warnings if "expected in" in w.message]
        assert len(dir_warnings) == 0


# ---------------------------------------------------------------------------
# detect_file_type with file_kind
# ---------------------------------------------------------------------------


class TestDetectFileType:
    def test_detects_profile(self, tmp_path: Path):
        path = _write_yaml(tmp_path / "f.yaml", PROFILE_DATA)
        assert TopologyLinter.detect_file_type(path) == "profile"

    def test_detects_binding(self, tmp_path: Path):
        path = _write_yaml(tmp_path / "f.yaml", BINDING_DATA)
        assert TopologyLinter.detect_file_type(path) == "binding"

    def test_detects_bound_topology(self, tmp_path: Path):
        path = _write_yaml(tmp_path / "f.yaml", {"file_kind": "bound_topology", "name": "x"})
        assert TopologyLinter.detect_file_type(path) == "bound_topology"

    def test_detects_deployed_topology(self, tmp_path: Path):
        path = _write_yaml(tmp_path / "f.yaml", {"file_kind": "deployed_topology", "name": "x"})
        assert TopologyLinter.detect_file_type(path) == "deployed_topology"

    def test_falls_back_to_directory(self, tmp_path: Path):
        """Without file_kind, infers type from parent directory name."""
        profiles_dir = tmp_path / "profiles"
        profiles_dir.mkdir()
        data = {"name": "test", "kind": "linux", "nos_version": "latest"}
        path = _write_yaml(profiles_dir / "test.yaml", data)
        assert TopologyLinter.detect_file_type(path) == "profile"

    def test_unknown_returns_none(self, tmp_path: Path):
        path = _write_yaml(tmp_path / "f.yaml", {"random": "data"})
        assert TopologyLinter.detect_file_type(path) is None


# ---------------------------------------------------------------------------
# Cross-ref: kind unsupported by any platform
# ---------------------------------------------------------------------------


class TestCrossRefKindSupport:
    def test_kind_supported_by_one_platform_no_warning(self, tmp_path: Path):
        """A kind supported by at least one platform should not warn."""
        root = tmp_path / "root"
        for sub in ("profiles", "bindings", "platforms", "credentials"):
            (root / sub).mkdir(parents=True)

        # Profile with kind=sonic
        _write_yaml(
            root / "profiles" / "sonic.yaml",
            {
                "name": "sonic",
                "kind": "sonic",
                "nos_version": "latest",
                "nos_interface_naming": "eth{n}",
            },
        )
        # Two platforms: one supports sonic, one doesn't
        _write_yaml(
            root / "platforms" / "clab.yaml",
            {
                "name": "clab",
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
                "kind_mappings": {"sonic": {"config_method": "exec", "telemetry": "none"}},
            },
        )
        _write_yaml(
            root / "platforms" / "rig-a.yaml",
            {
                "name": "rig-a",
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
                "kind_mappings": {"linux": {"config_method": "exec", "telemetry": "none"}},
            },
        )
        _write_yaml(root / "bindings" / "b.yaml", {"defaults": {"spine": "sonic"}})
        _write_yaml(
            root / "credentials" / "c.yaml",
            {"credentials": {"default": {"method": "password", "username": "a", "password": "b"}}},
        )

        result = TopologyLinter().lint_all(root, auto_fix=False)
        kind_warnings = [w for w in result.warnings if "not supported by any platform" in w.message]
        assert len(kind_warnings) == 0

    def test_kind_unsupported_by_all_platforms_warns(self, tmp_path: Path):
        """A kind not supported by any platform should warn."""
        root = tmp_path / "root"
        for sub in ("profiles", "bindings", "platforms", "credentials"):
            (root / sub).mkdir(parents=True)

        _write_yaml(
            root / "profiles" / "exotic.yaml",
            {
                "name": "exotic",
                "kind": "exotic_os",
                "nos_version": "1.0",
                "nos_interface_naming": "eth{n}",
            },
        )
        _write_yaml(
            root / "platforms" / "clab.yaml",
            {
                "name": "clab",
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
                "kind_mappings": {"linux": {"config_method": "exec", "telemetry": "none"}},
            },
        )
        _write_yaml(root / "bindings" / "b.yaml", {"defaults": {"spine": "exotic"}})
        _write_yaml(
            root / "credentials" / "c.yaml",
            {"credentials": {"default": {"method": "password", "username": "a", "password": "b"}}},
        )

        result = TopologyLinter().lint_all(root, auto_fix=False)
        kind_warnings = [w for w in result.warnings if "exotic_os" in w.message]
        assert len(kind_warnings) == 1
        assert "not supported by any platform" in kind_warnings[0].message
