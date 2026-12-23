"""Lint, templates and completion read the installation's fabric hierarchies, not the cwd
(docs/site/contributing/design/fabric-model.md#lab-dirs)."""

from pathlib import Path

import pytest
import yaml

from fabricgym._config.installation.api import current
from fabricgym._validation.topology_lint import TopologyLinter
from tests.unit.validation.helpers import make_minimal_bound, write_containerlab_platform

pytestmark = pytest.mark.unit


def _lab(tmp_path: Path) -> Path:
    """A lab dir (``<root>/fabric/...``) configured in the workspace's labs.yaml."""
    lab = tmp_path / "lab"
    for kind in ("platforms", "profiles", "bound", "credentials", "bindings"):
        (lab / "fabric" / kind).mkdir(parents=True)
    config = current().workspace / "config" / "labs.yaml"
    config.parent.mkdir(exist_ok=True)
    config.write_text(yaml.dump({"lab_dirs": [str(lab)]}))
    return lab


def _library() -> Path:
    return current().workspace / "fabric"


def test_lint_sees_a_lab_only_platform(tmp_path: Path) -> None:
    lab = _lab(tmp_path)
    shipped = _library() / "platforms" / "containerlab.yaml"  # the library's own platform
    platform = yaml.safe_load(shipped.read_text())
    platform["name"] = "lab-only"
    (lab / "fabric" / "platforms" / "lab-only.yaml").write_text(yaml.dump(platform))
    bound_path = lab / "fabric" / "bound" / "p2p.yaml"
    make_minimal_bound(bound_path, platform="lab-only", full_l3=False)

    result = TopologyLinter().lint_bound(bound_path, auto_fix=False)

    assert not [d for d in result.diagnostics if "not found" in d.message], result.diagnostics
    # The lab's allocate platform is read, so the missing IPs are an error, not a skip.
    assert any("has no IP" in d.message for d in result.errors), result.diagnostics


def test_lint_reads_library_from_workspace_not_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoy = tmp_path / "decoy"
    (decoy / "fabric" / "platforms").mkdir(parents=True)
    write_containerlab_platform(decoy / "fabric")
    monkeypatch.chdir(decoy)
    bound_path = tmp_path / "outside.yaml"  # outside every hierarchy: checked against the library
    make_minimal_bound(bound_path, platform="no-such")

    result = TopologyLinter().lint_bound(bound_path, auto_fix=False)

    assert any(
        "platform 'no-such'" in d.message and str(_library()) in d.message
        for d in result.diagnostics
    ), result.diagnostics


def test_lint_reports_a_name_in_two_roots(tmp_path: Path) -> None:
    lab = _lab(tmp_path)
    write_containerlab_platform(lab / "fabric")  # also shipped in the library
    bound_path = lab / "fabric" / "bound" / "p2p.yaml"
    make_minimal_bound(bound_path)

    result = TopologyLinter().lint_bound(bound_path, auto_fix=False)

    assert any("resolves in multiple roots" in d.message for d in result.errors)


def test_examples_dir_is_workspace_fabric_examples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fabricgym._cli.fabric import _shipped_sites_examples_root

    monkeypatch.chdir(tmp_path)
    assert _shipped_sites_examples_root() == _library() / "examples"


def test_config_template_default_dirs_are_the_installations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fabricgym._domain.fabric.config_template import ConfigTemplate

    monkeypatch.chdir(tmp_path)
    shipped = sorted((_library() / "configs").glob("*.conf.tmpl"))[0]
    name = shipped.name.removesuffix(".conf.tmpl")
    assert ConfigTemplate.load_by_name(name).body


def test_clab_tmp_is_in_bootstrap_dir() -> None:
    from fabricgym._infrastructure.fabric.containerlab_deployer import deploy_tmp_dir

    assert deploy_tmp_dir() == current().bootstrap_dir / "tmp"
