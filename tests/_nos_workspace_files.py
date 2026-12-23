"""Put the NOS packages' workspace files into a clone's workspace for a test run."""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from pathlib import Path

import pytest

from fabricgym._config.installation.errors import InstallationError, NoInstallationError
from fabricgym._config.installation.locate import locate
from fabricgym._config.installation.payload import file_hash
from fabricgym._config.installation.record import read_record, workspace_path


def recorded_hashes(repo: Path) -> dict[str, str]:
    """Core's recorded file hashes, from the installation record whose workspace is ``repo``.

    The record is found as the CLI finds it (``locate``: ``FABRICGYM_BOOTSTRAP_DIR``, the
    clone's own ``.fabricgym``, then ``~/.fabricgym``) and used only when it names this
    repo as its workspace. With none, nothing is recorded.
    """
    try:
        bootstrap = locate(cwd=repo).bootstrap_dir
        record = read_record(bootstrap)
        if workspace_path(bootstrap, record) != repo.resolve():
            return {}
        return dict(record.files)
    except (NoInstallationError, InstallationError):
        return {}


def sync_nos_files(repo: Path, shipped: Mapping[str, Path], recorded: Mapping[str, str]) -> None:
    """Copy each shipped file into ``repo`` when it is missing, or stale and unmodified.

    Unmodified means the copy's hash is the one the installation record holds for that
    path. A copy that differs from the package file and is not the recorded one is yours:
    nothing is written, and ``pytest.UsageError`` names every such file.
    """
    edited: list[str] = []
    for rel, source in sorted(shipped.items()):
        dest = repo / rel
        if dest.is_file():
            current = file_hash(dest)
            if current == file_hash(source):
                continue
            if recorded.get(rel) != current:
                edited.append(rel)
                continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    if edited:
        names = "\n  ".join(f"{rel}  (package file: {shipped[rel]})" for rel in edited)
        raise pytest.UsageError(
            "These workspace files differ from the package's and from the installation "
            "record, so they look edited and were left alone:\n  "
            f"{names}\nThe NOS packages' shipped files live in their package's data/ "
            "directory (fabricgym/sonic/data/, fabricgym/nxos/data/). Move your edits "
            "there, or delete the copy so the test run replaces it."
        )
