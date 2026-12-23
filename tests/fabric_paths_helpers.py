"""Pin a synthetic FabricPaths for CLI tests (bypasses labs.yaml)."""

from __future__ import annotations

from pathlib import Path

from fabricgym._config.fabric_paths import FabricPaths, Hierarchy

_REPO_ROOT = Path(__file__).resolve().parents[1]


def pinned_paths(library_fabric: Path, *lab_fabrics: Path) -> FabricPaths:
    """A FabricPaths whose library and labs are the given fabric/ dirs."""
    return FabricPaths(
        library=Hierarchy(library_fabric, is_library=True),
        labs=tuple(Hierarchy(d) for d in lab_fabrics),
    )


def shipped_platforms_library(tmp_path: Path) -> Path:
    """A tmp library fabric/ dir holding a copy of the shipped platform files.

    For tests of commands that read the platforms a lab can use (``init``)
    but must never write into the repo's own fabric/ tree.
    """
    import shutil

    library = tmp_path / "library" / "fabric"
    shutil.copytree(_REPO_ROOT / "fabric" / "platforms", library / "platforms")
    return library


def pin(monkeypatch, paths: FabricPaths) -> FabricPaths:
    """Make both the loader and the CLI's cached accessor return ``paths``."""
    monkeypatch.setattr("fabricgym._config.fabric_paths.load_fabric_paths", lambda cwd=None: paths)
    monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)
    return paths


def library_only(monkeypatch) -> None:
    """Ignore any real labs.yaml: no labs, library = ``<cwd>/fabric``.

    Evaluated lazily so tests that ``monkeypatch.chdir`` still see their own tree.
    """

    def _paths(cwd: Path | None = None) -> FabricPaths:
        return pinned_paths((cwd or Path.cwd()) / "fabric")

    monkeypatch.setattr("fabricgym._config.fabric_paths.load_fabric_paths", _paths)
    monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", _paths)


def cwd_is_workspace(monkeypatch) -> None:
    """Make the working directory the workspace, read when ``load_fabric_paths`` runs.

    For tests that build a scratch repo (``fabric/``, ``config/labs.yaml``) and
    ``monkeypatch.chdir`` into it; evaluated lazily so each test's own tree is seen.
    The bootstrap directory stays the test installation's, which exists (a run's locks
    live there).
    """
    from fabricgym import installation
    from fabricgym._config.installation.record import CoreRecord, InstallRecord

    bootstrap = installation.current().bootstrap_dir

    def _current() -> installation.Installation:
        here = Path.cwd()
        # The clone's own workspace files (config/labs.yaml, .fabricgym/) are
        # developer-local and untracked; a test that forgot to chdir or pin
        # paths must fail here, not read them.
        assert here.resolve() != _REPO_ROOT, (
            "test treated the repo clone as its workspace; chdir to tmp_path or pin paths"
        )
        return installation.Installation(
            bootstrap_dir=bootstrap,
            workspace=here,
            rule="env",
            record=InstallRecord(workspace=str(here), fabricgym=CoreRecord(version="0")),
        )

    monkeypatch.setattr("fabricgym._config.installation.api.current", _current)


def workspace_is(monkeypatch, root: Path) -> None:
    """Make ``root`` the installation's workspace, whatever the working directory.

    For tests that build ``fabric/`` (and ``config/labs.yaml``) under ``root``; the
    bootstrap directory and record stay those of the test's own installation.
    """
    import dataclasses

    from fabricgym._config.installation import api

    inst = dataclasses.replace(api.current(), workspace=root)
    monkeypatch.setattr("fabricgym._config.installation.api.current", lambda: inst)
