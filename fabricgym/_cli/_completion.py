"""Shell completion: the one place the CLI uses typer's private modules.

Typer has no public API for completion scripts. The app is built with
``add_completion=False`` (``setup install-completion`` and ``setup
show-completion`` replace typer's own options), which also skips registering
typer's completion classes, so this module registers them itself; without
that, click's own would answer a shell's request in a format the installed
scripts do not read (bash would insert ``plain,setup``). See
docs/site/contributing/design/installation.md#non-goals.
``tests/unit/cli/test_shell_completion.py`` checks the format a shell gets, and
``tests/unit/cli/test_typer_public_api.py`` keeps these imports here.
"""

from __future__ import annotations

from pathlib import Path

import typer
import typer._completion_shared as _shared
from typer._completion_classes import completion_init

PROG_NAME = "fabricgym"
COMPLETE_VAR = "_FABRICGYM_COMPLETE"

_typer_get_shell_name = _shared._get_shell_name


def _get_shell_name_with_help() -> str | None:
    """Typer's shell detection, with a hint at --shell instead of "Shell None is not supported"."""
    result = _typer_get_shell_name()
    if result is None:
        typer.echo(
            "Could not auto-detect your shell. Specify it explicitly:\n"
            "\n"
            "  fabricgym setup install-completion --shell bash\n"
            "  fabricgym setup install-completion --shell zsh\n"
            "  fabricgym setup install-completion --shell fish\n"
            "  fabricgym setup install-completion --shell powershell\n",
            err=True,
        )
        raise SystemExit(1)
    return result


def register() -> None:
    """Register typer's completion classes and the friendlier shell detection."""
    # typer's install() looks the function up in its module, so replace it there.
    _shared._get_shell_name = _get_shell_name_with_help
    completion_init()


def shell_name() -> str | None:
    """The shell this process runs in, as typer detects it."""
    return _shared._get_shell_name()


def completion_script(
    shell: str, prog_name: str = PROG_NAME, complete_var: str = COMPLETE_VAR
) -> str:
    """The completion script typer writes for ``shell``."""
    return _shared.get_completion_script(
        prog_name=prog_name, complete_var=complete_var, shell=shell
    )


def install(
    shell: str | None = None, prog_name: str | None = None, complete_var: str | None = None
) -> tuple[str, Path]:
    """Install the completion script for ``shell`` (detected when None) where typer puts it."""
    return _shared.install(shell=shell, prog_name=prog_name, complete_var=complete_var)
