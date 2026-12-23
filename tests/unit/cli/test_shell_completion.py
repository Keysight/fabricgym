"""A shell's completion request is answered in the format the installed script reads."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def _complete(shell: str, tmp_path: Path) -> str:
    """What the ``fabricgym`` command prints to a ``shell`` completing ``fabricgym se``."""
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "_FABRICGYM_COMPLETE": f"complete_{shell}",
        # bash reads COMP_WORDS and COMP_CWORD, zsh reads _TYPER_COMPLETE_ARGS.
        "COMP_WORDS": "fabricgym se",
        "COMP_CWORD": "1",
        "_TYPER_COMPLETE_ARGS": "fabricgym se",
        # Typer renders zsh help text through Rich at the terminal width (COLUMNS,
        # else the size of an inherited tty), so a narrow one splits an item over
        # two lines. Pin a wide one: this test is about the format, not the width.
        "COLUMNS": "2000",
    }
    env.pop("FABRICGYM_BOOTSTRAP_DIR", None)
    command = Path(sys.executable).parent / "fabricgym"
    result = subprocess.run(
        [str(command)], env=env, cwd=tmp_path, capture_output=True, text=True, check=True
    )
    return result.stdout


def test_bash_gets_bare_values(tmp_path: Path) -> None:
    # click's own bash format is "plain,setup", which the script Typer writes inserts as is.
    assert _complete("bash", tmp_path).splitlines() == ["setup"]


def test_zsh_gets_typers_format(tmp_path: Path) -> None:
    out = _complete("zsh", tmp_path)
    # Only the commands that start with "se", one item.
    lines = out.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith('_arguments \'*: :(("setup":"')
    assert lines[0].endswith("\"))'")
    assert lines[0].count('":"') == 1
