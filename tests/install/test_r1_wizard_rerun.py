"""Route 1, the wizard run again (D30), and the profile prompt for a bootstrap directory outside ``~``."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from ._checks import (
    HOME,
    NOT_FOUND_HINT,
    assert_found,
    prompt_line,
    questions_from_guide,
)
from ._container import Container
from ._wizard import BOOTSTRAP_ANSWER, QUIET, REPETITIONS, answer_questions, find_question
from .conftest import Wheels

LOCAL = f"{HOME}/fabricgym/config/fabricgym.local.yaml"
BOOTSTRAP = "/work/lab/.fabricgym"

# configuration.md, "A bootstrap directory outside ~" paragraph (the profile prompt's wording).
PROFILE_PROMPT = f"Write them to {HOME}/.zshenv? [y/n] (n): "

# docs/site/contributing/design/installation.md#d16: the block between the marker comments.
BLOCK = [
    "# >>> fabricgym bootstrap directory >>>",
    f'export FABRICGYM_BOOTSTRAP_DIR="{BOOTSTRAP}"',
    "# <<< fabricgym bootstrap directory <<<",
]


def test_run_again_and_change_one_answer(
    installed: Container, wheels: Wheels, snapshot: Path
) -> None:
    questions = questions_from_guide(snapshot)
    first = {REPETITIONS: "3", QUIET: "yes"}
    s = installed.pty("fabricgym setup")
    answer_questions(s, questions, first)
    assert s.wait() == 0, s.transcript
    before = yaml.safe_load(installed.read(LOCAL))
    assert before["workload_defaults"] == {"repetitions": 3, "quiet": True}

    # The second run offers the first run's answers (configuration.md, "Setting up").
    shown = [
        replace(
            q,
            default=next(
                (a for start, a in first.items() if q.prompt.startswith(start)), q.default
            ),
        )
        for q in questions
    ]
    s = installed.pty("fabricgym setup")
    answer_questions(s, shown, {REPETITIONS: "5"})
    assert s.wait() == 0, s.transcript
    assert prompt_line(find_question(shown, REPETITIONS)) == "Repetitions per size (3): "
    local = yaml.safe_load(installed.read(LOCAL))
    assert local == {**before, "workload_defaults": {"repetitions": 5, "quiet": True}}
    lines = s.transcript.splitlines()
    assert f"Updated {LOCAL}:" in lines
    assert "  workload_defaults.repetitions: 3 -> 5" in lines
    assert not [line for line in lines if line.startswith("  workload_defaults.quiet")]
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
    )


@pytest.mark.parametrize("reply, written", [("y", True), ("n", False)])
def test_the_profile_prompt_outside_home(
    installed: Container, wheels: Wheels, snapshot: Path, reply: str, written: bool
) -> None:
    installed.ok("mkdir -p /work/lab")
    env = {"SHELL": "/usr/bin/zsh"}
    s = installed.pty("fabricgym setup", env=env)
    answer_questions(s, questions_from_guide(snapshot), {BOOTSTRAP_ANSWER: "/work/lab"})
    s.expect_text(PROFILE_PROMPT)
    s.answer(reply)
    assert s.wait() == 0, s.transcript
    lines = s.transcript.splitlines()
    # Nothing in this process names the bootstrap directory: setup says so (configuration.md).
    assert f"Bootstrap directory: {BOOTSTRAP} (found by: none)" in lines
    assert NOT_FOUND_HINT in lines
    assert installed.exists("~/.zshenv") is written
    if written:
        profile = installed.read("~/.zshenv")
        assert [line for line in profile.splitlines() if line.strip()] == BLOCK
        found = installed.run("zsh -c 'cd /tmp && fabricgym setup verify'", env=env)
        assert f"Bootstrap directory: {BOOTSTRAP} (found by: env)" in found.out.splitlines()
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=BOOTSTRAP,
        workspace=f"{HOME}/fabricgym",
        rule="env",
        env={"FABRICGYM_BOOTSTRAP_DIR": BOOTSTRAP},
    )
