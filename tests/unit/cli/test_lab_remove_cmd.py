"""`fabricgym lab remove`."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.cli.test_lab_init_cmd import MakeLab, _status, invoke, tree_snapshot

pytestmark = pytest.mark.unit


def test_remove_deletes_an_unused_site(make_lab: MakeLab):
    root = make_lab("stray-clab-site")
    r = invoke(["lab", "remove", "sites/clab.yaml", "--lab-dir", str(root)])
    assert r.exit_code == 0
    assert "✓ Removed sites/clab.yaml" in r.output
    assert not (root / "fabric/sites/clab.yaml").exists()
    assert _status(root).unpaired == []


@pytest.mark.parametrize(
    "path", ["../config/labs.yaml", "/etc/hosts", "sites/../sites/clab.yaml/..", "bound/x@y.yaml"]
)
def test_remove_refuses_other_paths(make_lab: MakeLab, path: str):
    root = make_lab("stray-clab-site")
    before = tree_snapshot(root)
    r = invoke(["lab", "remove", path, "--lab-dir", str(root)])
    assert r.exit_code == 1
    assert f"✗ {path} is not a spec or site file of this lab" in r.output
    assert tree_snapshot(root) == before


def test_remove_matches_the_path_exactly(make_lab: MakeLab):
    root = make_lab("stray-clab-site")
    r = invoke(["lab", "remove", "sites/./clab.yaml", "--lab-dir", str(root)])
    assert r.exit_code == 1
    assert (root / "fabric/sites/clab.yaml").exists()


def test_remove_refuses_a_paired_spec(make_lab: MakeLab):
    clab_min = make_lab("clab-min")
    before = tree_snapshot(clab_min)
    r = invoke(["lab", "remove", "specs/lab1.yaml", "--lab-dir", str(clab_min)])
    assert r.exit_code == 1 and tree_snapshot(clab_min) == before
    assert (
        "✗ specs/lab1.yaml is used in pipelines; "
        "only a file not used in any pipeline can be removed" in r.output
    )


def test_remove_refuses_a_symlink_out(make_lab: MakeLab, tmp_path: Path):
    root = make_lab("empty")
    outside = tmp_path / "outside.yaml"
    outside.write_text("site: x\nwhere: containerlab\n")
    (root / "fabric/sites").mkdir(exist_ok=True)
    (root / "fabric/sites/x.yaml").symlink_to(outside)
    r = invoke(["lab", "remove", "sites/x.yaml", "--lab-dir", str(root)])
    assert r.exit_code == 1
    assert outside.exists() and (root / "fabric/sites/x.yaml").is_symlink()


def test_remove_refuses_a_file_behind_a_symlinked_directory(make_lab: MakeLab, tmp_path: Path):
    root = make_lab("empty")
    out_dir = tmp_path / "elsewhere"
    out_dir.mkdir()
    (out_dir / "x.yaml").write_text("site: x\nwhere: containerlab\n")
    sites = root / "fabric/sites"
    if sites.exists():
        sites.rmdir()
    sites.symlink_to(out_dir, target_is_directory=True)
    r = invoke(["lab", "remove", "sites/x.yaml", "--lab-dir", str(root)])
    assert r.exit_code == 1
    assert (out_dir / "x.yaml").exists()


def test_remove_refuses_a_file_that_is_not_in_the_labs_own_fabric(
    make_lab: MakeLab, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """A site only the workspace has is not the lab's to delete, even if status listed it."""
    import fabricgym._cli.lab as lab_cli
    from fabricgym._application.lab_status.models import Need

    root = make_lab("empty")
    workspace_site = tmp_path / "workspace" / "fabric" / "sites" / "ws.yaml"
    workspace_site.parent.mkdir(parents=True)
    workspace_site.write_text("site: ws\nwhere: containerlab\n")
    real = lab_cli.lab_status

    def listing(*a, **k):  # type: ignore[no-untyped-def]
        status = real(*a, **k)
        status.unpaired.append(Need(kind="site", path="sites/ws.yaml", state="present"))
        return status

    monkeypatch.setattr(lab_cli, "lab_status", listing)
    before = tree_snapshot(root)
    r = invoke(["lab", "remove", "sites/ws.yaml", "--lab-dir", str(root)])
    assert r.exit_code == 1
    assert workspace_site.exists() and tree_snapshot(root) == before


def test_remove_refuses_when_only_the_realpath_leaves_the_labs_fabric(
    make_lab: MakeLab, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """`sites` is a symlink out: the file is no symlink and is a file, only its real path betrays it."""
    import fabricgym._cli.lab as lab_cli
    from fabricgym._application.lab_status.models import Need

    root = make_lab("empty")
    out_dir = tmp_path / "elsewhere"
    out_dir.mkdir()
    outside = out_dir / "x.yaml"
    outside.write_text("site: x\nwhere: containerlab\n")
    (root / "fabric/sites").symlink_to(out_dir, target_is_directory=True)
    real = lab_cli.lab_status

    def listing(*a, **k):  # type: ignore[no-untyped-def]
        status = real(*a, **k)
        status.unpaired.append(Need(kind="site", path="sites/x.yaml", state="present"))
        return status

    monkeypatch.setattr(lab_cli, "lab_status", listing)
    r = invoke(["lab", "remove", "sites/x.yaml", "--lab-dir", str(root)])
    assert r.exit_code == 1
    assert "✗ sites/x.yaml is not a spec or site file of this lab" in r.output
    assert outside.exists()


def test_remove_says_why_a_delete_failed(make_lab: MakeLab, monkeypatch: pytest.MonkeyPatch):
    import errno

    root = make_lab("stray-clab-site")

    def _denied(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(errno.EACCES, "Permission denied", str(self))

    monkeypatch.setattr(Path, "unlink", _denied)
    r = invoke(["lab", "remove", "sites/clab.yaml", "--lab-dir", str(root)])
    assert r.exit_code == 1
    assert "✗ could not remove sites/clab.yaml: Permission denied" in r.output
    assert "Removed" not in r.output
    assert (root / "fabric/sites/clab.yaml").exists()


def test_remove_lets_lab_init_start_a_lab_a_stray_site_blocked(make_lab: MakeLab):
    """A stray containerlab site blocks `lab init` until `lab remove` deletes it."""
    root = make_lab("stray-clab-site")
    init = ["lab", "init", "--type", "containerlab+linux-host", "--lab-dir", str(root)]
    refused = invoke(init)
    assert refused.exit_code == 1
    assert "✗ sites/clab.yaml is not used in any pipeline; remove it or pair it first" in (
        refused.output
    )
    assert invoke(["lab", "remove", "sites/clab.yaml", "--lab-dir", str(root)]).exit_code == 0
    started = invoke(init)
    assert started.exit_code == 0, started.output
    (p,) = _status(root).pipelines
    assert (p.platform, p.lab_type) == ("containerlab", "containerlab+linux-host")
