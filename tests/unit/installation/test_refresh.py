"""Refreshing a workspace's shipped files by hash (docs/site/contributing/design/installation.md#versions)."""

import os
import stat
from pathlib import Path

import pytest

from fabricgym._config.fabric_paths import FabricNameNotFound, resolve_named
from fabricgym._config.installation.payload import file_hash
from fabricgym._config.installation.refresh import RefreshReport, refresh_files

pytestmark = pytest.mark.unit

PROFILE = "fabric/profiles/lab.yaml"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    path = tmp_path / "workspace"
    path.mkdir()
    return path


@pytest.fixture
def src(tmp_path: Path) -> Path:
    path = tmp_path / "source"
    path.mkdir()
    return path


def put(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def hashes(root: Path, shipped: dict[str, Path]) -> dict[str, str]:
    return {rel: file_hash(path) for rel, path in shipped.items()}


def test_fresh_workspace_copies_everything(ws: Path, src: Path) -> None:
    shipped = {
        PROFILE: put(src, PROFILE, "a: 1\n"),
        "config/port_forward.yaml": put(src, "config/port_forward.yaml", "{}\n"),
    }
    files, report = refresh_files(ws, {}, shipped)
    assert (ws / PROFILE).read_text() == "a: 1\n"
    assert (ws / "config/port_forward.yaml").read_text() == "{}\n"
    assert files == hashes(src, shipped)
    assert sorted(report.added) == sorted(shipped)
    assert report.updated == report.removed == report.kept_modified == []
    assert report.skipped_collisions == report.unchanged == []


def test_copy_keeps_source_mode(ws: Path, src: Path) -> None:
    script = put(src, "telemetry/run.sh", "#!/bin/sh\n")
    script.chmod(0o755)
    refresh_files(ws, {}, {"telemetry/run.sh": script})
    assert stat.S_IMODE((ws / "telemetry/run.sh").stat().st_mode) == 0o755


def test_unmodified_file_is_replaced(ws: Path, src: Path) -> None:
    old = put(src, "old/x.yaml", "v: 1\n")
    files, _ = refresh_files(ws, {}, {PROFILE: old})
    new = put(src, "new/x.yaml", "v: 2\n")
    files2, report = refresh_files(ws, files, {PROFILE: new})
    assert (ws / PROFILE).read_text() == "v: 2\n"
    assert files2 == {PROFILE: file_hash(new)}
    assert report.updated == [PROFILE]
    assert not (ws / f"{PROFILE}.shipped").exists()


def test_unmodified_and_unchanged_shipped_is_unchanged(ws: Path, src: Path) -> None:
    shipped = {PROFILE: put(src, PROFILE, "v: 1\n")}
    files, _ = refresh_files(ws, {}, shipped)
    files2, report = refresh_files(ws, files, shipped)
    assert files2 == files
    assert report.unchanged == [PROFILE]
    assert report.updated == report.added == []


def test_modified_file_is_kept_and_shipped_written_beside(ws: Path, src: Path) -> None:
    files, _ = refresh_files(ws, {}, {PROFILE: put(src, "old/x.yaml", "v: 1\n")})
    (ws / PROFILE).write_bytes(b"mine: true\n")
    new = put(src, "new/x.yaml", "v: 2\n")
    files2, report = refresh_files(ws, files, {PROFILE: new})
    assert (ws / PROFILE).read_bytes() == b"mine: true\n"
    assert (ws / f"{PROFILE}.shipped").read_text() == "v: 2\n"
    assert report.kept_modified == [PROFILE]
    assert report.updated == []
    # The recorded hash stays the one as copied, so the file is still seen as modified.
    assert files2[PROFILE] == files[PROFILE]


def test_current_equal_to_new_shipped_is_up_to_date(ws: Path, src: Path) -> None:
    files, _ = refresh_files(ws, {}, {PROFILE: put(src, "old/x.yaml", "v: 1\n")})
    new = put(src, "new/x.yaml", "v: 2\n")
    (ws / PROFILE).write_text("v: 2\n")  # the developer already made the same change
    files2, report = refresh_files(ws, files, {PROFILE: new})
    assert report.unchanged == [PROFILE]
    assert report.kept_modified == []
    assert files2 == {PROFILE: file_hash(new)}
    assert not (ws / f"{PROFILE}.shipped").exists()


def test_new_shipped_file_added(ws: Path, src: Path) -> None:
    old = {PROFILE: put(src, PROFILE, "v: 1\n")}
    files, _ = refresh_files(ws, {}, old)
    extra = "fabric/profiles/other.yaml"
    shipped = {**old, extra: put(src, extra, "o: 1\n")}
    files2, report = refresh_files(ws, files, shipped)
    assert report.added == [extra]
    assert (ws / extra).read_text() == "o: 1\n"
    assert extra in files2


def test_new_shipped_file_colliding_with_lab_dir_file_is_skipped_and_reported(
    ws: Path, src: Path, tmp_path: Path
) -> None:
    lab = tmp_path / "lab" / "fabric"
    mine = put(lab, "profiles/lab.yaml", "mine: 1\n")
    shipped = {PROFILE: put(src, PROFILE, "v: 1\n")}
    files, report = refresh_files(ws, {}, shipped, lab_fabric_dirs=[lab])
    assert mine.read_bytes() == b"mine: 1\n"
    assert not (ws / PROFILE).exists()
    assert PROFILE not in files
    assert report.added == []
    assert report.skipped_collisions == [(PROFILE, str(mine))]
    # Nothing was added, so the resolver sees one file and does not raise a conflict.
    assert resolve_named("profiles", "lab", [ws / "fabric", lab]) == mine


def test_collision_is_resolved_by_adding_nothing_when_names_differ(
    ws: Path, src: Path, tmp_path: Path
) -> None:
    lab = tmp_path / "lab" / "fabric"
    put(lab, "profiles/other.yaml", "mine: 1\n")
    put(lab, "configs/lab.yaml", "mine: 1\n")  # same name, other kind
    _, report = refresh_files(ws, {}, {PROFILE: put(src, PROFILE, "v: 1\n")}, lab_fabric_dirs=[lab])
    assert report.added == [PROFILE]
    assert resolve_named("profiles", "lab", [ws / "fabric", lab]) == ws / PROFILE


def test_nested_user_file_of_same_name_is_not_a_collision(ws: Path, src: Path) -> None:
    mine = put(ws, "fabric/profiles/mine/lab.yaml", "mine: 1\n")
    _, report = refresh_files(ws, {}, {PROFILE: put(src, PROFILE, "v: 1\n")})
    assert report.added == [PROFILE]
    assert mine.read_bytes() == b"mine: 1\n"


def test_deleted_recorded_file_is_not_restored_over_a_lab_collision(
    ws: Path, src: Path, tmp_path: Path
) -> None:
    shipped = {PROFILE: put(src, PROFILE, "v: 1\n")}
    files, _ = refresh_files(ws, {}, shipped)
    (ws / PROFILE).unlink()
    lab = tmp_path / "lab" / "fabric"
    mine = put(lab, "profiles/lab.yaml", "mine: 1\n")
    files2, report = refresh_files(ws, files, shipped, lab_fabric_dirs=[lab])
    assert not (ws / PROFILE).exists()
    assert mine.read_bytes() == b"mine: 1\n"
    assert report.skipped_collisions == [(PROFILE, str(mine))]
    assert report.added == []
    assert PROFILE not in files2


def test_deleted_recorded_file_is_restored(ws: Path, src: Path) -> None:
    shipped = {PROFILE: put(src, PROFILE, "v: 1\n")}
    files, _ = refresh_files(ws, {}, shipped)
    (ws / PROFILE).unlink()
    _, report = refresh_files(ws, files, shipped)
    assert (ws / PROFILE).read_text() == "v: 1\n"
    assert report.added == [PROFILE]


def test_new_shipped_file_at_users_path_is_skipped_and_untouched(ws: Path, src: Path) -> None:
    mine = put(ws, PROFILE, "mine: 1\n")
    files, report = refresh_files(ws, {}, {PROFILE: put(src, PROFILE, "v: 1\n")})
    assert mine.read_bytes() == b"mine: 1\n"
    assert not (ws / f"{PROFILE}.shipped").exists()
    assert files == {}
    assert report.skipped_collisions == [(PROFILE, PROFILE)]


def test_untracked_file_equal_to_shipped_is_adopted(ws: Path, src: Path) -> None:
    put(ws, PROFILE, "v: 1\n")
    shipped = {PROFILE: put(src, PROFILE, "v: 1\n")}
    files, report = refresh_files(ws, {}, shipped)
    assert files == hashes(src, shipped)
    assert report.unchanged == [PROFILE]
    assert report.skipped_collisions == []


def test_dropped_file_removed_when_unmodified(ws: Path, src: Path) -> None:
    files, _ = refresh_files(ws, {}, {PROFILE: put(src, PROFILE, "v: 1\n")})
    files2, report = refresh_files(ws, files, {})
    assert not (ws / PROFILE).exists()
    assert files2 == {}
    assert report.removed == [PROFILE]


def test_dropped_file_kept_when_modified(ws: Path, src: Path) -> None:
    files, _ = refresh_files(ws, {}, {PROFILE: put(src, PROFILE, "v: 1\n")})
    (ws / PROFILE).write_bytes(b"mine: true\n")
    files2, report = refresh_files(ws, files, {})
    assert (ws / PROFILE).read_bytes() == b"mine: true\n"
    assert report.removed == []
    assert report.kept_modified == [PROFILE]
    assert PROFILE not in files2


def test_dropped_file_already_gone_is_forgotten(ws: Path, src: Path) -> None:
    files, _ = refresh_files(ws, {}, {PROFILE: put(src, PROFILE, "v: 1\n")})
    (ws / PROFILE).unlink()
    files2, report = refresh_files(ws, files, {})
    assert files2 == {}
    assert report == RefreshReport([], [], [], [], [], [])


def test_clone_identity_is_neither_copied_nor_hashed(tmp_path: Path) -> None:
    clone = tmp_path / "clone"
    source = put(clone, PROFILE, "dev: edit\n")
    shipped = {
        PROFILE: source,
        "config/port_forward.yaml": put(clone, "config/port_forward.yaml", "{}\n"),
    }
    files, report = refresh_files(clone, {}, shipped)
    assert files == {}
    assert source.read_text() == "dev: edit\n"
    assert report == RefreshReport([], [], [], [], [], [])


def test_clone_identity_through_symlink_is_not_recorded(ws: Path, src: Path) -> None:
    source = put(src, PROFILE, "v: 1\n")
    (ws / PROFILE).parent.mkdir(parents=True)
    (ws / PROFILE).symlink_to(source)
    files, report = refresh_files(ws, {}, {PROFILE: source})
    assert files == {}
    assert report.added == report.unchanged == []
    assert source.read_text() == "v: 1\n"


def test_clone_identity_is_dropped_from_a_stale_record(tmp_path: Path) -> None:
    clone = tmp_path / "clone"
    source = put(clone, PROFILE, "dev: edit\n")
    files, _ = refresh_files(clone, {PROFILE: "stale"}, {PROFILE: source})
    assert files == {}
    assert source.read_text() == "dev: edit\n"


def test_replacing_a_symlink_does_not_write_through_it(ws: Path, src: Path) -> None:
    files, _ = refresh_files(ws, {}, {PROFILE: put(src, "old/x.yaml", "v: 1\n")})
    target = put(ws, "elsewhere.yaml", "v: 1\n")  # same content: "unmodified"
    (ws / PROFILE).unlink()
    (ws / PROFILE).symlink_to(target)
    refresh_files(ws, files, {PROFILE: put(src, "new/x.yaml", "v: 2\n")})
    assert target.read_text() == "v: 1\n"
    assert (ws / PROFILE).read_text() == "v: 2\n"


@pytest.mark.parametrize(
    "rel",
    [
        "config/fabricgym.local.yaml",
        "config/port_forward.local.yaml",
        "fabric/profiles/a.local.yaml",
    ],
)
def test_local_files_never_written(ws: Path, src: Path, rel: str) -> None:
    shipped = {
        rel: put(src, rel, "x\n"),
        "config/port_forward.yaml": put(src, "config/port_forward.yaml", "{}\n"),
    }
    files, report = refresh_files(ws, {}, shipped)
    assert not (ws / rel).exists()
    assert rel not in files
    assert report.added == ["config/port_forward.yaml"]


def test_local_file_is_never_overwritten_or_removed(ws: Path, src: Path) -> None:
    rel = "config/fabricgym.local.yaml"
    mine = put(ws, rel, "mine: 1\n")
    # Even a stale record naming it, with a matching hash, must not delete it.
    files, report = refresh_files(ws, {rel: file_hash(mine)}, {rel: put(src, rel, "x\n")})
    assert mine.read_bytes() == b"mine: 1\n"
    assert report.removed == report.updated == report.added == []
    assert rel not in files
    files, _ = refresh_files(ws, {rel: file_hash(mine)}, {})
    assert mine.read_bytes() == b"mine: 1\n"


def test_local_example_template_is_shipped(ws: Path, src: Path) -> None:
    rel = "config/fabricgym.local.yaml.example"
    _, report = refresh_files(ws, {}, {rel: put(src, rel, "# t\n")})
    assert report.added == [rel]


def test_dry_run_writes_nothing_and_reports(ws: Path, src: Path, tmp_path: Path) -> None:
    modified = "fabric/profiles/modified.yaml"
    colliding = "fabric/profiles/clash.yaml"
    gone = "fabric/profiles/gone.yaml"
    old = {
        PROFILE: put(src, "old/x.yaml", "v: 1\n"),
        modified: put(src, "old/m.yaml", "m: 1\n"),
        gone: put(src, gone, "g: 1\n"),
    }
    files, _ = refresh_files(ws, {}, old)
    (ws / modified).write_text("mine\n")
    lab = tmp_path / "lab" / "fabric"
    put(lab, "profiles/clash.yaml", "mine: 1\n")
    before = snapshot(ws)
    new = put(src, "new/x.yaml", "v: 2\n")
    added = "fabric/profiles/added.yaml"
    shipped = {
        PROFILE: new,
        modified: put(src, "new/m.yaml", "m: 2\n"),
        added: put(src, added, "a: 1\n"),
        colliding: put(src, colliding, "c: 1\n"),
    }
    new_files, report = refresh_files(ws, files, shipped, lab_fabric_dirs=[lab], dry_run=True)
    assert snapshot(ws) == before
    assert not (ws / f"{modified}.shipped").exists()
    assert report.updated == [PROFILE]
    assert report.added == [added]
    assert report.removed == [gone]
    assert report.kept_modified == [modified]
    assert report.skipped_collisions == [(colliding, str(lab / "profiles/clash.yaml"))]
    assert new_files[PROFILE] == file_hash(new)


def test_stale_shipped_beside_file_is_removed_when_up_to_date(ws: Path, src: Path) -> None:
    files, _ = refresh_files(ws, {}, {PROFILE: put(src, "old/x.yaml", "v: 1\n")})
    (ws / PROFILE).write_text("mine\n")
    new = {PROFILE: put(src, "new/x.yaml", "v: 2\n")}
    files, _ = refresh_files(ws, files, new)
    assert (ws / f"{PROFILE}.shipped").exists()
    (ws / PROFILE).write_text("v: 2\n")  # the user adopts the shipped content
    refresh_files(ws, files, new)
    assert not (ws / f"{PROFILE}.shipped").exists()


def test_stale_shipped_beside_file_is_removed_on_update_and_removal(ws: Path, src: Path) -> None:
    files, _ = refresh_files(ws, {}, {PROFILE: put(src, "old/x.yaml", "v: 1\n")})
    (ws / PROFILE).write_text("mine\n")
    new = {PROFILE: put(src, "new/x.yaml", "v: 2\n")}
    files, _ = refresh_files(ws, files, new)
    (ws / PROFILE).write_text("v: 1\n")  # back to the recorded content: unmodified again
    files, report = refresh_files(ws, files, new)
    assert report.updated == [PROFILE]
    assert not (ws / f"{PROFILE}.shipped").exists()
    put(ws, f"{PROFILE}.shipped", "v: 2\n")
    _, report = refresh_files(ws, files, {})
    assert report.removed == [PROFILE]
    assert not (ws / f"{PROFILE}.shipped").exists()


def test_users_own_shipped_beside_file_is_left(ws: Path, src: Path) -> None:
    files, _ = refresh_files(ws, {}, {PROFILE: put(src, "old/x.yaml", "v: 1\n")})
    mine = put(ws, f"{PROFILE}.shipped", "my notes\n")
    refresh_files(ws, files, {PROFILE: put(src, "new/x.yaml", "v: 2\n")})
    assert mine.read_bytes() == b"my notes\n"
    refresh_files(ws, {PROFILE: file_hash(ws / PROFILE)}, {})
    assert mine.read_bytes() == b"my notes\n"


def file_path(root: Path, rel: str) -> Path:
    return root / rel


def snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_shipped_beside_file_is_ignored_by_name_lookup(ws: Path, src: Path) -> None:
    files, _ = refresh_files(ws, {}, {PROFILE: put(src, "old/x.yaml", "v: 1\n")})
    (ws / PROFILE).write_text("mine\n")
    refresh_files(ws, files, {PROFILE: put(src, "new/x.yaml", "v: 2\n")})
    assert (ws / f"{PROFILE}.shipped").exists()
    assert resolve_named("profiles", "lab", [ws / "fabric"]).name == "lab.yaml"
    (ws / PROFILE).unlink()
    with pytest.raises(FabricNameNotFound):
        resolve_named("profiles", "lab", [ws / "fabric"])
    assert os.path.exists(ws / f"{PROFILE}.shipped")
