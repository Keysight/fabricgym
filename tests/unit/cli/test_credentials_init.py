"""Tests for `fabricgym credentials init`."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym._cli.credentials import credentials_app
from fabricgym._domain.fabric.credentials import CredentialStore
from tests.fabric_paths_helpers import library_only, pinned_paths

runner = CliRunner()


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    library_only(monkeypatch)


def _lab(monkeypatch, tmp_path: Path) -> Path:
    fabric_dir = tmp_path / "fabric"
    paths = pinned_paths(fabric_dir)
    monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)
    return fabric_dir


def _site(fabric_dir: Path, name: str, body: dict) -> None:
    (fabric_dir / "sites").mkdir(parents=True, exist_ok=True)
    (fabric_dir / "sites" / f"{name}.yaml").write_text(yaml.safe_dump({"site": name, **body}))


def test_init_lists_the_logins_sites_name(monkeypatch, tmp_path):
    fabric_dir = _lab(monkeypatch, tmp_path)
    _site(
        fabric_dir,
        "s1",
        {
            "credentials": "st1",
            "nodes": {"leaf1": {"credential_ref": "sw-admin"}},
            "inventory": {
                "chassis": {"kind": "ares", "host": "10.0.0.1", "credentials": "tgen-admin"}
            },
        },
    )
    _site(fabric_dir, "s2", {"credentials": "other", "nodes": {"x": {"credential_ref": "nope"}}})
    result = runner.invoke(credentials_app, ["init", "st1"])
    assert result.exit_code == 0, result.output
    data = yaml.safe_load((fabric_dir / "credentials" / "st1.yaml").read_text())
    assert data == {
        "file_kind": "credentials",
        "credentials": {
            "sw-admin": {"method": "password", "username": "", "password": ""},
            "tgen-admin": {"method": "password", "username": "", "password": ""},
        },
    }


def test_init_refuses_existing(monkeypatch, tmp_path):
    fabric_dir = _lab(monkeypatch, tmp_path)
    (fabric_dir / "credentials").mkdir(parents=True)
    path = fabric_dir / "credentials" / "st1.yaml"
    path.write_text("mine\n")
    result = runner.invoke(credentials_app, ["init", "st1"])
    assert result.exit_code == 1
    assert "already exists; refusing to overwrite" in result.output
    assert path.read_text() == "mine\n"


def test_init_without_sites_writes_empty_store(monkeypatch, tmp_path):
    """An empty store is block YAML, `credentials:` with nothing under it, not the flow
    `credentials: {}`: an editor adds entries on the indented lines below it."""
    fabric_dir = _lab(monkeypatch, tmp_path)
    result = runner.invoke(credentials_app, ["init", "st1"])
    assert result.exit_code == 0, result.output
    path = fabric_dir / "credentials" / "st1.yaml"
    assert path.read_text().endswith("\nfile_kind: credentials\ncredentials:\n")
    assert len(CredentialStore.load_yaml(path)) == 0


def test_init_writes_what_lint_expects(monkeypatch, tmp_path):
    """The store carries the modeline and `file_kind` that `fabric lint` checks for, so a new
    store lints clean (and an editor finds its schema)."""
    from fabricgym._validation.topology_lint import MODELINE_PREFIX, TopologyLinter

    fabric_dir = _lab(monkeypatch, tmp_path)
    _site(
        fabric_dir, "s1", {"credentials": "st1", "nodes": {"leaf1": {"credential_ref": "sw-admin"}}}
    )
    for name in ("st1", "st2"):  # with entries, and empty
        assert runner.invoke(credentials_app, ["init", name]).exit_code == 0
        path = fabric_dir / "credentials" / f"{name}.yaml"
        linter = TopologyLinter()
        assert linter._check_file_kind_field(path, "credentials") is None
        assert linter.check_modeline(path, "credentials") is None
        assert path.read_text().startswith(MODELINE_PREFIX)
        assert yaml.safe_load(path.read_text())["file_kind"] == "credentials"


def test_written_store_loads(monkeypatch, tmp_path):
    fabric_dir = _lab(monkeypatch, tmp_path)
    _site(
        fabric_dir, "s1", {"credentials": "st1", "nodes": {"leaf1": {"credential_ref": "sw-admin"}}}
    )
    runner.invoke(credentials_app, ["init", "st1"])
    store = CredentialStore.load_yaml(fabric_dir / "credentials" / "st1.yaml")
    assert store.names() == {"sw-admin"}


def test_init_skips_empty_and_placeholder_logins(monkeypatch, tmp_path):
    from fabricgym._domain.fabric.site_logins import PLACEHOLDER_LOGIN

    fabric_dir = _lab(monkeypatch, tmp_path)
    _site(
        fabric_dir,
        "s1",
        {
            "credentials": "st1",
            "where": "physical-l2",
            "inventory": {
                "credentials": PLACEHOLDER_LOGIN,
                "chassis": {"kind": "ares", "host": "", "credentials": ""},
            },
            "nodes": {"leaf1": {"credential_ref": "sw-admin"}},
        },
    )
    result = runner.invoke(credentials_app, ["init", "st1"])
    assert result.exit_code == 0, result.output
    data = yaml.safe_load((fabric_dir / "credentials" / "st1.yaml").read_text())
    assert list(data["credentials"]) == ["sw-admin"]


def test_init_says_which_site_it_skipped(monkeypatch, tmp_path):
    fabric_dir = _lab(monkeypatch, tmp_path)
    (fabric_dir / "sites").mkdir(parents=True)
    (fabric_dir / "sites" / "bad.yaml").write_text("site: bad\nwhere: [secret-value\n")
    result = runner.invoke(credentials_app, ["init", "st1"])
    assert result.exit_code == 0, result.output
    assert "skipped" in result.output and "bad.yaml" in result.output
    assert "secret-value" not in result.output
