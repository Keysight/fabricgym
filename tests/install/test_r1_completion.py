"""Route 1, shell completion: ``setup install-completion`` in bash and in zsh."""

from __future__ import annotations

import re
import time

import pytest

from ._checks import assert_found
from ._container import Container
from .conftest import Wheels

SHELLS = [("/bin/bash", "bash"), ("/usr/bin/zsh", "zsh")]
# Tab presses for the first completion. zsh loads the completion function on the first press
# (it rings the bell), and completes from the second.
TABS = {"bash": 1, "zsh": 2}

# configuration.md, "Shell completion": what install-completion prints, first line.
INSTALLED = re.compile(r"^(?P<shell>\w+) completion installed in (?P<path>\S+)$")


def _install_completion(c: Container, shell: str, name: str) -> str:
    """Set up, then type install-completion into ``shell`` as a person would.

    Typer finds the shell from the terminal's process tree, so this needs a real
    interactive shell. Returns the file install-completion reports.
    """
    env = {"SHELL": shell, "TERM": "xterm"}
    c.ok("fabricgym setup --non-interactive", env=env)
    # zsh offers its new-user wizard to a first interactive shell with no ~/.zshrc.
    c.ok("touch ~/.zshrc")
    s = c.pty(f"{shell} -i", env=env)
    s.answer("echo ready$((40 + 2))")
    s.expect_text("ready42")
    s.answer("fabricgym setup install-completion; echo done$((40 + 2))")
    s.expect_text("done42")
    found = [m for line in s.transcript.splitlines() if (m := INSTALLED.match(line))]
    assert [m["shell"] for m in found] == [name], s.transcript
    s.answer("exit")
    assert s.wait() == 0
    return found[0]["path"]


@pytest.mark.parametrize("shell, name", SHELLS)
def test_a_new_interactive_shell_completes_setup(
    installed: Container, wheels: Wheels, shell: str, name: str
) -> None:
    _install_completion(installed, shell, name)
    s = installed.pty(f"{shell} -i", env={"SHELL": shell, "TERM": "xterm"})
    # Wait for the prompt: the sum is in the output, not in the typed line.
    s.answer("cd /tmp && echo ready$((40 + 2))")
    s.expect_text("ready42")
    s.send("fabricgym se")
    for press in range(TABS[name]):
        if press:
            # zsh takes two Tabs: give the first one's completion (a CLI call)
            # time to finish before the second. After the last, expect_text polls.
            time.sleep(3)
        s.send("\t")
    s.expect_text("fabricgym setup")
    s.interrupt()
    assert_found(
        installed,
        version=wheels.version,
        bootstrap="/home/tester/.fabricgym",
        workspace="/home/tester/fabricgym",
        rule="home",
        env={"SHELL": shell},
    )


@pytest.mark.parametrize("shell, name", SHELLS)
def test_a_stale_completion_file_triggers_the_drift_warning(
    installed: Container, wheels: Wheels, shell: str, name: str
) -> None:
    path = _install_completion(installed, shell, name)
    installed.ok(f"echo '# stale' >> {path}", env={"SHELL": shell})
    r = installed.run("fabricgym results list", env={"SHELL": shell})
    assert r.code == 0, r.err
    # configuration.md, "Shell completion": the drift warning.
    assert (
        f"[fabricgym] Shell completion is out of date. "
        f"Regenerate: fabricgym setup install-completion --shell {name}"
    ) in r.err.splitlines()
    assert_found(
        installed,
        version=wheels.version,
        bootstrap="/home/tester/.fabricgym",
        workspace="/home/tester/fabricgym",
        rule="home",
        env={"SHELL": shell},
    )


def test_completion_files_without_an_installation(installed: Container, wheels: Wheels) -> None:
    installed.ok("fabricgym setup install-completion --shell bash")
    assert installed.run("fabricgym --version").code == 0
    installed.ok("fabricgym setup --non-interactive")
    assert_found(
        installed,
        version=wheels.version,
        bootstrap="/home/tester/.fabricgym",
        workspace="/home/tester/fabricgym",
        rule="home",
    )
