"""Route 1, the profile block: ``--add-to-profile`` for a bootstrap directory outside ``~``."""

from __future__ import annotations

import pytest

from ._checks import HOME, assert_found
from ._container import Container
from .conftest import Wheels

BOOTSTRAP = "/work/lab/.fabricgym"

# docs/site/contributing/design/installation.md#d16 (the WARNING text).
WARNING = [
    "WARNING: this installation's bootstrap directory is /work/lab/.fabricgym.",
    "FabricGym finds it only when run from /work/lab, or when",
    "FABRICGYM_BOOTSTRAP_DIR=/work/lab/.fabricgym is set. There is no other search.",
]

# docs/site/contributing/design/installation.md#d16: the block between the marker comments.
BLOCK = [
    "# >>> fabricgym bootstrap directory >>>",
    f'export FABRICGYM_BOOTSTRAP_DIR="{BOOTSTRAP}"',
    "# <<< fabricgym bootstrap directory <<<",
]

# configuration.md, profile paragraph (D32.2).
D32_2_UNSET = (
    "--add-to-profile cannot choose a profile file: SHELL is not set. Run setup again with "
    "SHELL=/bin/bash or SHELL=/bin/zsh, or add the lines above to your shell's profile yourself."
)


def _non_empty(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


@pytest.mark.parametrize(
    "shell, profile, login",
    [("/bin/bash", "~/.profile", "bash -lc"), ("/usr/bin/zsh", "~/.zshenv", "zsh -c")],
)
def test_outside_home_with_add_to_profile(
    installed: Container, wheels: Wheels, shell: str, profile: str, login: str
) -> None:
    r = installed.run(
        "mkdir -p /work/lab && fabricgym setup --non-interactive "
        "--bootstrap-dir /work/lab --add-to-profile",
        env={"SHELL": shell},
    )
    assert r.code == 0, r.err
    err = r.err.splitlines()
    start = err.index(WARNING[0])
    assert err[start : start + len(WARNING)] == WARNING
    assert _non_empty(installed.read(profile)) == BLOCK

    v = installed.run(f"{login} 'cd /tmp && fabricgym setup verify'", env={"SHELL": shell})
    assert f"Bootstrap directory: {BOOTSTRAP} (found by: env)" in v.out.splitlines()
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=BOOTSTRAP,
        workspace=f"{HOME}/fabricgym",
        rule="env",
        env={"FABRICGYM_BOOTSTRAP_DIR": BOOTSTRAP},
    )


def test_add_to_profile_with_shell_unset(installed: Container) -> None:
    r = installed.run(
        "mkdir -p /work/lab && env -u SHELL fabricgym setup --non-interactive "
        "--bootstrap-dir /work/lab --add-to-profile"
    )
    assert r.code == 1
    assert D32_2_UNSET in r.err.splitlines()
    for path in ("~/.profile", "~/.zshenv", "~/.bash_profile", "~/.bash_login"):
        assert not installed.exists(path), path
