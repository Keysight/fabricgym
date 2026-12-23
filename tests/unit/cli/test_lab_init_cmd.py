"""`fabricgym lab init --type`."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from fabricgym._application.lab_status import lab_status
from fabricgym._cli._installation_description import described_kinds
from fabricgym._cli.fabric import _bound_status, _paths
from fabricgym._cli.lab import _results_root
from fabricgym._cli.main import app

pytestmark = pytest.mark.unit
runner = CliRunner()
MakeLab = Callable[[str], Path]


def invoke(args: list[str]):  # type: ignore[no-untyped-def]
    return runner.invoke(app, args)


def _status(root: Path):  # type: ignore[no-untyped-def]
    return lab_status(
        root,
        results_root=_results_root(),
        kinds=described_kinds(),
        bound_status=lambda path: _bound_status(path, root, _paths()),
    )


def tree_snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_init_containerlab_writes_spec_only(make_lab: MakeLab):
    root = make_lab("empty")
    r = invoke(["lab", "init", "--type", "containerlab+linux-host", "--lab-dir", str(root)])
    assert r.exit_code == 0, r.output
    assert (root / "fabric/specs/clos-containerlab-linux-host.yaml").exists()
    assert not list((root / "fabric/sites").glob("*.yaml"))
    assert f"Next: fabricgym lab status --lab-dir {root}" in r.output
    assert _status(root).pipelines[0].lab_type == "containerlab+linux-host"


def test_init_physical_writes_spec_and_site(make_lab: MakeLab):
    root = make_lab("empty")
    r = invoke(["lab", "init", "--type", "physical+linux-host", "--lab-dir", str(root)])
    assert r.exit_code == 0, r.output
    # The spec is named for its shape and type, the site for its place (the lab directory).
    assert (root / "fabric/specs/clos-physical-linux-host.yaml").exists()
    assert (root / "fabric/sites" / f"{root.name}.yaml").exists()
    (pipeline,) = _status(root).pipelines
    assert (pipeline.fabric, pipeline.site) == ("clos-physical-linux-host", root.name)
    assert pipeline.lab_type == "physical+linux-host"


def test_init_spec_and_site_name_options(make_lab: MakeLab):
    root = make_lab("empty")
    r = invoke(
        [
            "lab", "init", "--type", "physical+linux-host",
            "--spec-name", "leafspine", "--site-name", "rack7", "--lab-dir", str(root),
        ]
    )  # fmt: skip
    assert r.exit_code == 0, r.output
    assert (root / "fabric/specs/leafspine.yaml").exists()
    assert (root / "fabric/sites/rack7.yaml").exists()
    assert len(_status(root).pipelines) == 1


def test_init_refuses_a_site_name_for_a_type_that_writes_no_site(make_lab: MakeLab):
    root = make_lab("empty")
    before = tree_snapshot(root.parent)
    r = invoke(
        [
            "lab", "init", "--type", "containerlab+linux-host",
            "--site-name", "rack7", "--lab-dir", str(root),
        ]
    )  # fmt: skip
    assert r.exit_code == 1, r.output
    assert "✗ containerlab+linux-host writes no site; drop --site-name" in r.output
    assert tree_snapshot(root.parent) == before


def test_init_refuses_a_typed_lab_and_writes_nothing(make_lab: MakeLab):
    clab_min = make_lab("clab-min")
    before = tree_snapshot(clab_min)
    r = invoke(["lab", "init", "--type", "containerlab+linux-host", "--lab-dir", str(clab_min)])
    assert r.exit_code == 1 and "already has a lab type" in r.output
    assert tree_snapshot(clab_min) == before


def test_init_refuses_while_a_file_is_unused(make_lab: MakeLab):
    root = make_lab("stray-clab-site")
    before = tree_snapshot(root)
    r = invoke(["lab", "init", "--type", "containerlab+linux-host", "--lab-dir", str(root)])
    assert r.exit_code == 1 and "sites/clab.yaml is not used in any pipeline" in r.output
    assert tree_snapshot(root) == before


def test_init_twice_refuses_the_second(make_lab: MakeLab):
    root = make_lab("empty")
    args = ["lab", "init", "--type", "containerlab+linux-host", "--lab-dir", str(root)]
    assert invoke(args).exit_code == 0 and invoke(args).exit_code == 1


def test_init_unknown_type_lists_the_offered(make_lab: MakeLab):
    root = make_lab("empty")
    before = tree_snapshot(root)
    r = invoke(["lab", "init", "--type", "moon+rover", "--lab-dir", str(root)])
    assert r.exit_code == 1 and "unknown lab type moon+rover" in r.output
    assert "containerlab+linux-host" in r.output
    assert tree_snapshot(root) == before


def test_site_step_failure_removes_the_spec(make_lab: MakeLab, monkeypatch: pytest.MonkeyPatch):
    root = make_lab("empty")

    def _refuse_site(*args: object, **kwargs: object) -> None:
        raise typer.Exit(code=1)

    monkeypatch.setattr("fabricgym._cli.lab._init_site", _refuse_site)
    r = invoke(["lab", "init", "--type", "physical+linux-host", "--lab-dir", str(root)])
    assert r.exit_code == 1
    assert not list((root / "fabric/specs").glob("*.yaml"))
    assert "Wrote" not in r.output


def _renamed_lab(make_lab: MakeLab, monkeypatch: pytest.MonkeyPatch, dir_name: str) -> Path:
    """The empty lab, its root directory renamed to ``dir_name``."""
    from tests.fabric_paths_helpers import pin, pinned_paths

    root = make_lab("empty")
    renamed = root.rename(root.parent / dir_name)
    pin(monkeypatch, pinned_paths(root.parent / "library" / "fabric", renamed / "fabric"))
    return renamed


def test_init_refuses_a_dotted_lab_directory_name(
    make_lab: MakeLab, monkeypatch: pytest.MonkeyPatch
):
    root = _renamed_lab(make_lab, monkeypatch, "lab.v2")
    before = tree_snapshot(root.parent)
    r = invoke(["lab", "init", "--type", "physical+linux-host", "--lab-dir", str(root)])
    assert r.exit_code == 1, r.output
    assert (
        "✗ `lab.v2` cannot name a site (no `/`, `@` or `.`, and no leading `-`); "
        "pass --site-name" in r.output
    )
    assert tree_snapshot(root.parent) == before


@pytest.mark.parametrize("name", ["me@x", "../x", "-x"])
@pytest.mark.parametrize("kind", ["spec", "site"])
def test_init_refuses_a_name_that_cannot_name_a_file(make_lab: MakeLab, name: str, kind: str):
    root = make_lab("empty")
    before = tree_snapshot(root.parent)
    r = invoke(
        [
            "lab", "init", "--type", "physical+linux-host",
            f"--{kind}-name", name, "--lab-dir", str(root),
        ]
    )  # fmt: skip
    assert r.exit_code == 1, r.output
    assert f"✗ `{name}` cannot name a {kind}" in r.output
    assert "Wrote" not in r.output
    assert tree_snapshot(root.parent) == before


def test_init_checks_the_type_before_the_name(make_lab: MakeLab):
    root = make_lab("empty")
    r = invoke(
        ["lab", "init", "--type", "moon+rover", "--spec-name", "a.b", "--lab-dir", str(root)]
    )
    assert r.exit_code == 1 and "unknown lab type moon+rover" in r.output
    assert "cannot name" not in r.output


def test_init_checks_the_name_before_the_blockers(make_lab: MakeLab):
    root = make_lab("stray-clab-site")
    r = invoke(
        [
            "lab",
            "init",
            "--type",
            "containerlab+linux-host",
            "--spec-name",
            "a.b",
            "--lab-dir",
            str(root),
        ]
    )
    assert r.exit_code == 1 and "cannot name a spec" in r.output
    assert "not used in any pipeline" not in r.output
