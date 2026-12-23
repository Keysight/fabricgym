"""The commit under test and the wheels built from it, all outside the checkout."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path


def snapshot_tree(repo: Path, dest: Path) -> Path:
    """Copy the working tree's tracked and untracked-not-ignored files into ``dest``.

    Files git lists but the working tree has deleted are left out. Nothing is
    written in ``repo`` or its ``.git`` (no index refresh, no lock).
    """
    listed = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-co", "--exclude-standard", "-z"],
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    for rel in sorted(set(filter(None, listed.split("\0")))):
        source = repo / rel
        if not os.path.lexists(source):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target, follow_symlinks=False)
    return dest


def build_wheel(source: Path, out: Path) -> Path:
    """Build the wheel of the project at ``source`` into ``out``; returns its path."""
    out.mkdir(parents=True, exist_ok=True)
    before = set(out.glob("*.whl"))
    result = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out), str(source)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, f"uv build failed:\n{result.stdout}{result.stderr}"
    (wheel,) = set(out.glob("*.whl")) - before
    return wheel


UPGRADED_FILE = "fabric/examples/p2p-linux.yaml"
EDITED_FILE = "config/port_forward.yaml"


def upgrade_source(snapshot: Path, dest: Path) -> tuple[Path, str]:
    """A copy of ``snapshot`` one patch version higher, with ``UPGRADED_FILE`` changed.

    Returns the copy and its version.
    """
    shutil.copytree(snapshot, dest, symlinks=True)
    pyproject = dest / "pyproject.toml"
    text = pyproject.read_text()
    # A development version between releases (0.17.0.dev0) upgrades to its next
    # patch release too: 0.17.1 sorts above it.
    match = re.search(r'^version = "(\d+)\.(\d+)\.(\d+)(?:\.dev\d+)?"$', text, re.MULTILINE)
    assert match, "pyproject.toml has no [project] version of the form X.Y.Z or X.Y.Z.devN"
    major, minor, patch = map(int, match.groups())
    version = f"{major}.{minor}.{patch + 1}"
    pyproject.write_text(text.replace(match.group(0), f'version = "{version}"', 1))
    with (dest / UPGRADED_FILE).open("a") as f:
        f.write("# changed in the upgrade test\n")
    return dest, version
