"""SONiC's workspace files ship from its package, at the workspace paths they always had."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from fabricgym._config.installation.components import SetupContext, core_component, run_install
from fabricgym._config.installation.payload import nos_shipped_files
from fabricgym._config.installation.refresh import refresh_files

pytestmark = pytest.mark.unit

# Captured from the tree before the files moved: workspace path to sha256.
EXPECTED: dict[str, str] = {
    "fabric/configs/frr-bgp.conf.tmpl": "3e3b1f7c2c0d0af2638171827aaa8074880a5ffa74d190fb780fc4977ab06bb8",
    "fabric/configs/sonic-rocev2-lossless.md": "6de7dbae6f15e5796c723125df57b65fb0d12f87ebc99bf510201edfd50280f5",
    "fabric/profiles/sonic-leaf-bgp.yaml": "c81cc3f0873a1a503f71a3285504d5b5daea02bc7f09de4705ce7130656e1e17",
    "fabric/profiles/sonic-leaf-frr.yaml": "85970d39a078ea9ad4f6fc5c2a8cd61ff100e38f0ef1901658d741c2d1dd1175",
    "fabric/profiles/sonic-leaf.yaml": "c52f50a5c49481a84b4a0584bdcf79508f3037f6de16524093cda81fce132f57",
    "fabric/profiles/sonic-spine-bgp.yaml": "7a7d3214c5a6562145f5d0115ad3716ea3b156240abb36e86d791d4c6dcc76b9",
    "fabric/profiles/sonic-spine-frr.yaml": "a6a9e7522d7273192dd11039ab3db2ff62925f5ad753a796ebb63cc5013e0444",
    "fabric/profiles/sonic-spine.yaml": "55c9271485fce1ad7bfdf81d5c19ef53eecc19f390f09365d4a8c4ef2ed9b1a6",
    "fabric/profiles/sonic-vm-leaf-frr.yaml": "1abc501d21e6c8eda65c061f89a38454027cc6a9281e26391970fbb27be1ebbc",
    "fabric/profiles/sonic-vm-spine-frr.yaml": "e7363d5a91a2d38c3e16bad59c3dc4630c9cbcb188dfebfc03f33bb75cb41a54",
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_sonic_definition_ships_exactly_the_files_it_always_did() -> None:
    from fabricgym._infrastructure.fabric.nos_registry import default_nos_registry

    (sonic,) = [d for d in default_nos_registry().definitions() if d.name == "sonic"]
    assert sonic.shipped_files is not None
    shipped = sonic.shipped_files()
    assert {rel: _sha(p) for rel, p in shipped.items()} == EXPECTED
    assert all("fabricgym/sonic/data/" in p.as_posix() for p in shipped.values())


def test_core_setup_component_includes_the_nos_files() -> None:
    shipped = core_component().shipped
    assert shipped is not None
    files = shipped()
    assert {rel: _sha(files[rel]) for rel in EXPECTED} == EXPECTED
    assert "fabric/profiles/nxos-leaf-roce.yaml" in files


def test_setup_lands_the_files_at_the_same_workspace_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(tmp_path / "bootstrap"))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    ctx = SetupContext("fabricgym", tmp_path / "bootstrap", workspace)
    run_install(core_component(), ctx)
    assert {rel: _sha(workspace / rel) for rel in EXPECTED} == EXPECTED


def test_an_existing_workspace_refreshes_the_moved_files_as_unchanged(tmp_path: Path) -> None:
    """A workspace set up before the move records the same hashes at the same paths."""
    base_payload = tmp_path / "base"
    for rel, source in nos_shipped_files().items():
        (base_payload / rel).parent.mkdir(parents=True, exist_ok=True)
        (base_payload / rel).write_bytes(source.read_bytes())
    workspace = tmp_path / "ws"
    workspace.mkdir()
    base_shipped = {rel: base_payload / rel for rel in EXPECTED}
    files, first = refresh_files(workspace, {}, base_shipped)
    assert sorted(first.added) == sorted(EXPECTED)

    shipped = core_component().shipped
    assert shipped is not None
    _, report = refresh_files(workspace, files, shipped())
    assert set(EXPECTED) <= set(report.unchanged)
    assert not set(EXPECTED) & {
        *report.added,
        *report.updated,
        *report.removed,
        *report.kept_modified,
    }
    assert not report.skipped_collisions


def test_the_entry_point_group_is_the_registrys() -> None:
    from fabricgym._config.installation import payload
    from fabricgym._infrastructure.fabric.nos_registry import ENTRY_POINT_GROUP

    assert payload.NOS_GROUP == ENTRY_POINT_GROUP


def test_a_core_nos_package_that_fails_to_load_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.metadata as md

    class _Dist:
        name = "fabricgym"

    class _Broken:
        name = "sonic"
        dist = _Dist()

        def load(self) -> object:
            raise ImportError("boom")

    monkeypatch.setattr(md, "entry_points", lambda **_: [_Broken()])
    with pytest.raises(RuntimeError, match="'sonic' failed to load: boom"):
        nos_shipped_files()


def test_every_nos_shipped_workspace_path_and_its_shipped_sibling_is_git_ignored() -> None:
    import shutil
    import subprocess

    repo = Path(__file__).resolve().parents[3]
    if shutil.which("git") is None or not (repo / ".git").exists():
        pytest.skip("not a git checkout")
    paths = [p for rel in nos_shipped_files() for p in (rel, f"{rel}.shipped")]
    out = subprocess.run(
        ["git", "-C", str(repo), "check-ignore", *paths], capture_output=True, text=True
    ).stdout.split()
    assert sorted(out) == sorted(paths)


def _package_file(tmp_path: Path, text: str) -> dict[str, Path]:
    source = tmp_path / "pkg" / "sonic-leaf.yaml"
    source.parent.mkdir(exist_ok=True)
    source.write_text(text)
    return {"fabric/profiles/sonic-leaf.yaml": source}


def test_sync_copies_a_missing_file(tmp_path: Path) -> None:
    from tests._nos_workspace_files import sync_nos_files

    repo = tmp_path / "repo"
    shipped = _package_file(tmp_path, "new\n")
    sync_nos_files(repo, shipped, {})
    assert (repo / "fabric/profiles/sonic-leaf.yaml").read_text() == "new\n"


def test_sync_updates_an_unmodified_stale_copy(tmp_path: Path) -> None:
    from fabricgym._config.installation.payload import file_hash
    from tests._nos_workspace_files import sync_nos_files

    repo = tmp_path / "repo"
    dest = repo / "fabric/profiles/sonic-leaf.yaml"
    dest.parent.mkdir(parents=True)
    dest.write_text("old\n")
    shipped = _package_file(tmp_path, "new\n")
    sync_nos_files(repo, shipped, {"fabric/profiles/sonic-leaf.yaml": file_hash(dest)})
    assert dest.read_text() == "new\n"


def test_sync_refuses_an_edited_copy_and_leaves_it(tmp_path: Path) -> None:
    from tests._nos_workspace_files import sync_nos_files

    repo = tmp_path / "repo"
    dest = repo / "fabric/profiles/sonic-leaf.yaml"
    dest.parent.mkdir(parents=True)
    dest.write_text("mine\n")
    shipped = _package_file(tmp_path, "new\n")
    for recorded in ({}, {"fabric/profiles/sonic-leaf.yaml": "0" * 64}):
        with pytest.raises(pytest.UsageError, match=r"(?s)sonic-leaf\.yaml.*fabricgym/sonic/data/"):
            sync_nos_files(repo, shipped, recorded)
        assert dest.read_text() == "mine\n"


def test_recorded_hashes_find_the_record_through_the_bootstrap_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fabricgym._config.installation.record import CoreRecord, InstallRecord, write_record
    from tests._nos_workspace_files import recorded_hashes, sync_nos_files

    repo = tmp_path / "repo"
    repo.mkdir()
    bootstrap = tmp_path / "elsewhere" / ".fabricgym"
    bootstrap.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(bootstrap))
    rel = "fabric/profiles/sonic-leaf.yaml"
    old = repo / rel
    old.parent.mkdir(parents=True)
    old.write_text("old\n")
    from fabricgym._config.installation.payload import file_hash

    write_record(
        bootstrap,
        InstallRecord(
            workspace=str(repo), fabricgym=CoreRecord(version="1"), files={rel: file_hash(old)}
        ),
    )
    recorded = recorded_hashes(repo)
    assert recorded == {rel: file_hash(old)}
    sync_nos_files(repo, _package_file(tmp_path, "new\n"), recorded)
    assert old.read_text() == "new\n"

    # A record for another workspace is not this repo's.
    other = tmp_path / "other"
    other.mkdir()
    assert recorded_hashes(other) == {}


def _fake_nos_eps(monkeypatch: pytest.MonkeyPatch, shipped: dict[str, dict[str, Path]]) -> None:
    import importlib.metadata as md
    from types import SimpleNamespace

    eps = [
        SimpleNamespace(
            name=name,
            dist=SimpleNamespace(name="fabricgym"),
            load=lambda files=files: SimpleNamespace(shipped_files=lambda: files),
        )
        for name, files in shipped.items()
    ]
    monkeypatch.setattr(md, "entry_points", lambda **_: eps)


def test_two_core_nos_packages_shipping_one_path_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _package_file(tmp_path, "x")
    _fake_nos_eps(monkeypatch, {"one": files, "two": files})
    with pytest.raises(
        RuntimeError, match="'one' and 'two' both ship 'fabric/profiles/sonic-leaf.yaml'"
    ):
        nos_shipped_files()


@pytest.mark.parametrize(
    ("kind", "tracked_only", "raises"),
    [("tree", False, False), ("tree", True, True), ("package", False, True)],
)
def test_a_path_the_payload_and_a_nos_package_both_ship(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    tracked_only: bool,
    raises: bool,
) -> None:
    from fabricgym._config.installation import payload

    nos_file = _package_file(tmp_path, "from the package")
    copy = tmp_path / "root" / "fabric/profiles/sonic-leaf.yaml"
    copy.parent.mkdir(parents=True)
    copy.write_text("the clone's copy")
    _fake_nos_eps(monkeypatch, {"sonic": nos_file})
    monkeypatch.setattr(
        payload,
        "shipped_files",
        lambda source, *, tracked_only=False: {"fabric/profiles/sonic-leaf.yaml": copy},
    )
    source = payload.PayloadSource(tmp_path / "root", kind)  # type: ignore[arg-type]
    if raises:
        with pytest.raises(RuntimeError, match="sonic-leaf.yaml"):
            payload.core_shipped_files(source, tracked_only=tracked_only)
    else:
        files = payload.core_shipped_files(source, tracked_only=tracked_only)
        assert (
            files["fabric/profiles/sonic-leaf.yaml"] == nos_file["fabric/profiles/sonic-leaf.yaml"]
        )
