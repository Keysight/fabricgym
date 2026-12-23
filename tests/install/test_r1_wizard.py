"""Route 1, the wizard's first run, typed at a pseudo-terminal."""

from __future__ import annotations

from pathlib import Path

import yaml

from ._checks import (
    HOME,
    assert_bare_non_interactive,
    assert_found,
    prompt_line,
    questions_from_guide,
    shipped_manifest,
)
from ._container import Container
from ._wizard import HOST, HOST_USER, REPETITIONS, RESULTS, answer_questions, find_question
from .conftest import Wheels

# configuration.md, "The setup questions" (D32.6): the error for a bad answer.
D32_6_REPETITIONS_0 = (
    "Setup answer workload_defaults.repetitions='0': give a whole number of at least 1."
)

# configuration.md, "The setup questions" (D32.5): standard input not a terminal.
D32_5_TEXT = [
    "fabricgym setup asks questions, but standard input is not a terminal.",
    "Run it in a terminal, or add --non-interactive to take the defaults.",
]


def test_accept_every_default(installed: Container, wheels: Wheels, snapshot: Path) -> None:
    manifest = shipped_manifest(installed)
    s = installed.pty("fabricgym setup")
    answer_questions(s, questions_from_guide(snapshot), {})
    assert s.wait() == 0, s.transcript
    assert_bare_non_interactive(installed, manifest, s.transcript)
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
    )


def test_custom_answers(installed: Container, wheels: Wheels, snapshot: Path) -> None:
    answers = {HOST: "switch-1", HOST_USER: "admin", RESULTS: "/work/results", REPETITIONS: "3"}
    s = installed.pty("fabricgym setup")
    answer_questions(s, questions_from_guide(snapshot), answers)
    assert s.wait() == 0, s.transcript
    local = yaml.safe_load(installed.read("~/fabricgym/config/fabricgym.local.yaml"))
    # Only the answers that differ from their defaults (docs/site/contributing/design/installation.md#setup).
    assert local == {
        "config_version": 1,
        "hosts": {"switch-1": {"user": "admin"}},
        "results": {"base_dir": "/work/results"},
        "workload_defaults": {"repetitions": 3},
    }
    for d in ("runs", "reports", "experiments"):
        assert installed.exists(f"/work/results/{d}"), d
    assert not installed.exists("~/fabricgym/results")
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
    )


def test_a_bad_answer_is_asked_again_at_once(
    installed: Container, wheels: Wheels, snapshot: Path
) -> None:
    questions = questions_from_guide(snapshot)
    reps = find_question(questions, REPETITIONS)
    s = installed.pty("fabricgym setup")
    answer_questions(s, questions, {}, until=REPETITIONS)
    s.answer("0")
    before = s.expect_text(prompt_line(reps))
    # The typed answer's echo, the error, then the same prompt: nothing else between.
    assert [line for line in before.splitlines() if line.strip()] == ["0", D32_6_REPETITIONS_0]
    s.answer("3")
    answer_questions(s, questions[questions.index(reps) + 1 :], {})
    assert s.wait() == 0, s.transcript
    local = yaml.safe_load(installed.read("~/fabricgym/config/fabricgym.local.yaml"))
    assert local["workload_defaults"] == {"repetitions": 3}
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
    )


def test_stdin_not_a_terminal(installed: Container) -> None:
    r = installed.run("fabricgym setup < /dev/null")
    assert r.code == 1
    assert r.err.splitlines() == D32_5_TEXT
    assert "Aborted" not in r.out + r.err
    assert installed.ok("ls -A ~").out == ""


def test_ctrl_c_in_the_wizard_leaves_nothing_and_no_traceback(
    installed: Container, snapshot: Path
) -> None:
    s = installed.pty("fabricgym setup")
    answer_questions(s, questions_from_guide(snapshot), {}, until=REPETITIONS)
    s.interrupt()
    assert s.wait() != 0
    assert "Traceback" not in s.transcript, s.transcript
    assert installed.ok("ls -A ~").out == ""
