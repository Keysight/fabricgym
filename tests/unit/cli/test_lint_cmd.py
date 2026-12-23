"""
Tests for the 'fabricgym topology lint' CLI command.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app as topology_app
from tests.fabric_paths_helpers import library_only

runner = CliRunner()


@pytest.fixture(autouse=True)
def _library_only(monkeypatch):
    """Path inputs outside every hierarchy fall to the write target; ignore the real config."""
    library_only(monkeypatch)


# ---------------------------------------------------------------------------
# Fixture helpers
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
        "sonic": {"config_method": "frr", "telemetry": "none"},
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


def _make_fabric_root(tmp_path: Path) -> Path:
    """Create a fabric root with expected subdirectories."""
    root = tmp_path / "fabric"
    for sub in ("profiles", "bindings", "platforms", "credentials"):
        (root / sub).mkdir(parents=True)
    return root


def _write_yaml(directory: Path, filename: str, data: object) -> Path:
    p = directory / filename
    p.write_text(yaml.dump(data))
    return p


# ---------------------------------------------------------------------------
# Tests: fabricgym topology lint (no flags — lint_all)
# ---------------------------------------------------------------------------


class TestLintCommandNoFlags:
    def test_valid_fabric_exit_0(self, tmp_path: Path):
        root = _make_fabric_root(tmp_path)
        _write_yaml(root / "profiles", "sonic-vs.yaml", VALID_PROFILE_DATA)
        _write_yaml(root / "bindings", "binding.yaml", VALID_BINDING_DATA)
        _write_yaml(root / "platforms", "platform.yaml", VALID_PLATFORM_DATA)
        _write_yaml(root / "credentials", "creds.yaml", VALID_CREDENTIALS_DATA)

        # lint_all uses cwd; we need to mock cwd or use monkeypatch
        # Instead, use chdir via monkeypatch
        import os

        old_cwd = os.getcwd()
        try:
            os.chdir(tmp_path)
            result = runner.invoke(topology_app, ["lint"], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0, result.output
        assert "passed" in result.output.lower() or "0 errors" in result.output.lower()

    def test_invalid_profile_exit_1(self, tmp_path: Path):
        root = _make_fabric_root(tmp_path)
        # Write invalid profile (missing required 'name' field)
        _write_yaml(root / "profiles", "bad.yaml", {"kind": "sonic", "nos_version": "4.2.0"})
        _write_yaml(root / "bindings", "binding.yaml", VALID_BINDING_DATA)
        _write_yaml(root / "platforms", "platform.yaml", VALID_PLATFORM_DATA)
        _write_yaml(root / "credentials", "creds.yaml", VALID_CREDENTIALS_DATA)

        import os

        old_cwd = os.getcwd()
        try:
            os.chdir(tmp_path)
            result = runner.invoke(topology_app, ["lint"], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 1

    def test_empty_root_exit_0(self, tmp_path: Path):
        root = _make_fabric_root(tmp_path)

        import os

        old_cwd = os.getcwd()
        try:
            os.chdir(tmp_path)
            result = runner.invoke(topology_app, ["lint"], catch_exceptions=False)
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0


# ---------------------------------------------------------------------------
# Tests: fabricgym topology lint --profile <path>
# ---------------------------------------------------------------------------


class TestLintCommandWithProfileFlag:
    def test_valid_profile_flag_exit_0(self, tmp_path: Path):
        p = tmp_path / "sonic-vs.yaml"
        p.write_text(yaml.dump(VALID_PROFILE_DATA))

        result = runner.invoke(topology_app, ["lint", "--profile", str(p)], catch_exceptions=False)
        assert result.exit_code == 0, result.output

    def test_invalid_profile_flag_exit_1(self, tmp_path: Path):
        p = tmp_path / "bad.yaml"
        p.write_text(": invalid yaml")

        result = runner.invoke(topology_app, ["lint", "--profile", str(p)], catch_exceptions=False)
        assert result.exit_code == 1

    def test_multiple_profile_flags(self, tmp_path: Path):
        p1 = tmp_path / "good1.yaml"
        p1.write_text(yaml.dump(VALID_PROFILE_DATA))
        p2 = tmp_path / "good2.yaml"
        p2.write_text(yaml.dump({**VALID_PROFILE_DATA, "name": "sonic-vs2"}))

        result = runner.invoke(
            topology_app,
            ["lint", "--profile", str(p1), "--profile", str(p2)],
            catch_exceptions=False,
        )
        assert result.exit_code == 0, result.output


# ---------------------------------------------------------------------------
# Tests: other file-type flags
# ---------------------------------------------------------------------------


class TestLintCommandWithOtherFlags:
    def test_binding_flag(self, tmp_path: Path):
        p = tmp_path / "binding.yaml"
        p.write_text(yaml.dump(VALID_BINDING_DATA))

        result = runner.invoke(topology_app, ["lint", "--binding", str(p)], catch_exceptions=False)
        assert result.exit_code == 0, result.output

    def test_platform_flag(self, tmp_path: Path):
        p = tmp_path / "platform.yaml"
        p.write_text(yaml.dump(VALID_PLATFORM_DATA))

        result = runner.invoke(topology_app, ["lint", "--platform", str(p)], catch_exceptions=False)
        assert result.exit_code == 0, result.output

    def test_credentials_flag(self, tmp_path: Path):
        p = tmp_path / "creds.yaml"
        p.write_text(yaml.dump(VALID_CREDENTIALS_DATA))

        result = runner.invoke(
            topology_app, ["lint", "--credentials", str(p)], catch_exceptions=False
        )
        assert result.exit_code == 0, result.output

    def test_mixed_flags_with_error(self, tmp_path: Path):
        good_profile = tmp_path / "good.yaml"
        good_profile.write_text(yaml.dump(VALID_PROFILE_DATA))
        bad_binding = tmp_path / "bad.yaml"
        bad_binding.write_text(": invalid")

        result = runner.invoke(
            topology_app,
            ["lint", "--profile", str(good_profile), "--binding", str(bad_binding)],
            catch_exceptions=False,
        )
        assert result.exit_code == 1


# ---------------------------------------------------------------------------
# `topology lint --bound`
# ---------------------------------------------------------------------------


class TestLintBoundFlag:
    def test_bound_flag_routes_to_lint_bound(self, tmp_path, monkeypatch):
        """`topology lint --bound <path>` calls TopologyLinter.lint_bound exactly once."""
        from unittest.mock import patch

        from fabricgym._validation.topology_lint import LintResult

        bound_path = tmp_path / "bound.yaml"
        bound_path.write_text("file_kind: bound_topology\n")  # contents irrelevant; mocked

        called_with: dict = {}

        def _mock_lint_bound(self, path, *, auto_fix=True):
            called_with["path"] = path
            called_with["auto_fix"] = auto_fix
            return LintResult()

        with patch(
            "fabricgym._validation.topology_lint.TopologyLinter.lint_bound",
            new=_mock_lint_bound,
        ):
            result = runner.invoke(topology_app, ["lint", "--bound", str(bound_path)])

        assert result.exit_code == 0, result.stdout
        assert called_with["path"] == bound_path
        assert called_with["auto_fix"] is True

    def test_bound_flag_with_profile_flag_errors(self, tmp_path):
        """Mixing --bound with source-file flags exits non-zero with a clear message."""
        bound_path = tmp_path / "bound.yaml"
        bound_path.write_text("file_kind: bound_topology\n")
        profile_path = tmp_path / "profile.yaml"
        profile_path.write_text("name: x\n")

        result = runner.invoke(
            topology_app,
            ["lint", "--bound", str(bound_path), "--profile", str(profile_path)],
        )
        assert result.exit_code == 1
        assert "mutually exclusive" in result.stdout

    def test_bound_no_fix_propagates(self, tmp_path):
        """`--bound x --no-fix` calls lint_bound with auto_fix=False."""
        from unittest.mock import patch

        from fabricgym._validation.topology_lint import LintResult

        bound_path = tmp_path / "bound.yaml"
        bound_path.write_text("file_kind: bound_topology\n")

        called_with: dict = {}

        def _mock_lint_bound(self, path, *, auto_fix=True):
            called_with["auto_fix"] = auto_fix
            return LintResult()

        with patch(
            "fabricgym._validation.topology_lint.TopologyLinter.lint_bound",
            new=_mock_lint_bound,
        ):
            result = runner.invoke(topology_app, ["lint", "--bound", str(bound_path), "--no-fix"])

        assert result.exit_code == 0
        assert called_with["auto_fix"] is False
