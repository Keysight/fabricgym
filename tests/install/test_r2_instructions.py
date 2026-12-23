"""Route 2, the clone instructions followed literally, and the completion they install.

Each test starts from a container with nothing cloned and runs the install page's
"A clone" commands as written, from ``~``, so the clone lands at ``~/fabricgym``.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from ._checks import HOME, assert_found, clone_instructions
from ._container import Container
from .conftest import SOURCE

CLONE = f"{HOME}/fabricgym"
WRAPPER = f"{CLONE}/bin/fabricgym"
# Tab presses for the first completion (configuration.md, "Shell completion": in zsh the
# first press loads the completion and the second completes).
TABS = {"/bin/bash": 1, "/usr/bin/zsh": 2}
# The URL the clone instructions give; the test clones the snapshot instead.
REPOSITORY_URL = "https://github.com/keysight/fabricgym.git"
# `just init` installs every dependency; its first run in a session downloads them.
INIT_TIMEOUT = 1800


def follow_the_instructions(
    c: Container, snapshot: Path, env: dict[str, str] | None = None
) -> None:
    """Run the clone instructions' commands in order, stopping at the first that fails.

    The health check's exit status reflects the environment checks, which fail in
    a container with no Docker, so it is replaced by ``true``; ``assert_found``
    runs it and checks the installation block.
    """
    blocks = clone_instructions(snapshot)
    script = "\n".join(b.replace(REPOSITORY_URL, SOURCE) for b in blocks)
    script = script.replace("bin/fabricgym setup verify", "true")
    r = c.run(f"set -e\n{script}", env=env, timeout=INIT_TIMEOUT)
    assert r.code == 0, f"--- stdout\n{r.out}--- stderr\n{r.err}"


def found_from_elsewhere(c: Container, version: str, env: dict[str, str] | None = None) -> None:
    """``bin/fabricgym`` passes the clone's own bootstrap directory (docs/site/contributing/design/installation.md#discovery)."""
    assert_found(
        c,
        version=version,
        bootstrap=f"{CLONE}/.fabricgym",
        workspace=CLONE,
        rule="env",
        command=WRAPPER,
        env=env,
    )


def test_the_clone_instructions_followed_literally(
    fresh_clone_container: Container, snapshot: Path, version: str
) -> None:
    c = fresh_clone_container
    lines = [line.strip() for b in clone_instructions(snapshot) for line in b.splitlines()]
    # D31: one step, `just init`, and never a bare `bin/fabricgym setup` to run.
    assert "just init" in lines
    assert not [line for line in lines if re.search(r"bin/fabricgym setup\s*$", line)]
    follow_the_instructions(c, snapshot)
    # D32.11: a bare `bin/fabricgym` needs only that the clone is an installation.
    bare = c.run(f"cd {CLONE} && bin/fabricgym")
    assert bare.code == 0, f"--- stdout\n{bare.out}--- stderr\n{bare.err}"
    listed = c.run(f"{WRAPPER} results list", cwd="/tmp")
    assert listed.code == 0, f"--- stdout\n{listed.out}--- stderr\n{listed.err}"
    found_from_elsewhere(c, version)


@pytest.mark.parametrize("shell", list(TABS))
def test_the_clones_completion_completes_setup(
    fresh_clone_container: Container, snapshot: Path, version: str, shell: str
) -> None:
    c = fresh_clone_container
    env = {"SHELL": shell, "TERM": "xterm"}
    follow_the_instructions(c, snapshot, env)
    s = c.pty(f"{shell} -i", cwd="/tmp", env=env)
    # Wait for the prompt: the sum is in the output, not in the typed line.
    s.answer("echo ready$((40 + 2))")
    s.expect_text("ready42")
    # Typed outside the clone: the clone's snippet registers the word bin/fabricgym.
    s.send("bin/fabricgym se")
    for press in range(TABS[shell]):
        if press:
            # zsh takes two Tabs: give the first one's completion (a CLI call)
            # time to finish before the second. After the last, expect_text polls.
            time.sleep(3)
        s.send("\t")
    s.expect_text("bin/fabricgym setup")
    s.interrupt()
    # The rc line names the clone absolutely, so loading it in /tmp finds the wrapper (D32.10).
    assert "no such file" not in s.transcript.lower(), s.transcript
    found_from_elsewhere(c, version, {"SHELL": shell})
