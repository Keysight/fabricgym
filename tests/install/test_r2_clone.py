"""Route 2, a clone's lifecycle: `just setup`, `bin/fabricgym` from elsewhere, the wizard again, `just setup` again.

The tests share one container and run in file order, each starting where the
one before it left the clone.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import yaml

from ._checks import (
    HOME,
    LOCAL_HEADER,
    assert_found,
    nos_workspace_files,
    questions_from_guide,
)
from ._container import Container
from ._wizard import BOOTSTRAP_ANSWER, REPETITIONS, answer_questions
from .conftest import CLONE

BOOTSTRAP = f"{CLONE}/.fabricgym"
LOCAL = f"{CLONE}/config/fabricgym.local.yaml"
WRAPPER = f"{CLONE}/bin/fabricgym"
WORKSPACE_ANSWER = "Workspace directory"
# configuration.md, "A bootstrap directory outside ~": the warning's first line, the
# profile block's first marker and the profile question (bash, no profile file present).
# A clone's own bootstrap directory gets none of them (D19).
OUTSIDE_HOME = (
    f"WARNING: this installation's bootstrap directory is {BOOTSTRAP}.",
    "# >>> fabricgym bootstrap directory >>>",
    f"Write them to {HOME}/.profile?",
)

# `just setup` installs every dependency; its first run in a session downloads them.
SETUP_TIMEOUT = 1200


def found_from_elsewhere(c: Container, version: str) -> None:
    """``bin/fabricgym`` passes the clone's own bootstrap directory (docs/site/contributing/design/installation.md#discovery)."""
    assert_found(
        c, version=version, bootstrap=BOOTSTRAP, workspace=CLONE, rule="env", command=WRAPPER
    )


def test_just_setup_makes_a_portable_installation_in_the_clone(
    clone: Container, version: str, snapshot: Path
) -> None:
    home_before = clone.tree("~"), clone.ok("ls -A ~").out
    done = clone.ok(f"cd {CLONE} && just setup", timeout=SETUP_TIMEOUT)
    out = done.out
    assert not [t for t in OUTSIDE_HOME if t in out + done.err]
    record = yaml.safe_load(clone.read(f"{BOOTSTRAP}/fabricgym.yaml"))
    # A relative pointer to the clone; an editable core. The payload is the clone
    # itself, so none of it is copied or hashed; only the NOS packages' files are,
    # from their package data to their (git-ignored) workspace paths.
    assert record["workspace"] == "."
    assert record["fabricgym"]["editable"] is True
    assert set(record["files"]) == nos_workspace_files(snapshot)
    assert clone.read(LOCAL) == LOCAL_HEADER + "config_version: 1\n"
    # `just setup` is quiet: it reports what it created, and the installation block only
    # when a later command would not find it, so ask a later command from the clone.
    assert f"Bootstrap directory: {BOOTSTRAP}" in out.splitlines()
    assert_found(
        clone,
        version=version,
        bootstrap=BOOTSTRAP,
        workspace=CLONE,
        rule="cwd",
        cwd=CLONE,
        command=f"{CLONE}/.venv/bin/fabricgym",
    )
    assert (clone.tree("~"), clone.ok("ls -A ~").out) == home_before
    found_from_elsewhere(clone, version)


def test_bin_fabricgym_from_an_unrelated_directory(clone: Container, version: str) -> None:
    listed = clone.run(f"{WRAPPER} results list", cwd="/tmp")
    assert listed.code == 0, f"--- stdout\n{listed.out}--- stderr\n{listed.err}"
    found_from_elsewhere(clone, version)


def test_the_wizard_in_a_clone_writes_a_changed_answer(
    clone: Container, snapshot: Path, version: str
) -> None:
    # The rerun offers the installation's own answers (configuration.md, "Setting up"),
    # so the first prompt is `Workspace directory (/work/fabricgym): `.
    current = {WORKSPACE_ANSWER: CLONE, BOOTSTRAP_ANSWER: BOOTSTRAP}
    questions = [
        replace(
            q, default=next((a for s, a in current.items() if q.prompt.startswith(s)), q.default)
        )
        for q in questions_from_guide(snapshot)
    ]
    s = clone.pty("bin/fabricgym setup", cwd=CLONE, timeout=120)
    answer_questions(s, questions, {REPETITIONS: "3"})
    assert s.wait() == 0, s.transcript
    assert not [t for t in OUTSIDE_HOME if t in s.transcript]
    assert not clone.exists("~/.profile")
    text = clone.read(LOCAL)
    assert text.startswith(LOCAL_HEADER)
    assert yaml.safe_load(text) == {"config_version": 1, "workload_defaults": {"repetitions": 3}}
    lines = s.transcript.splitlines()
    assert f"Bootstrap directory: {BOOTSTRAP} (found by: env)" in lines
    assert f"Updated {LOCAL}:" in lines
    assert "  workload_defaults.repetitions: 1 -> 3" in lines
    found_from_elsewhere(clone, version)


def test_just_setup_again_is_idempotent_and_keeps_the_answer(
    clone: Container, version: str, snapshot: Path
) -> None:
    before = clone.read(LOCAL), clone.tree(BOOTSTRAP)
    clone.ok(f"cd {CLONE} && just setup", timeout=SETUP_TIMEOUT)
    assert (clone.read(LOCAL), clone.tree(BOOTSTRAP)) == before
    files = yaml.safe_load(clone.read(f"{BOOTSTRAP}/fabricgym.yaml"))["files"]
    assert set(files) == nos_workspace_files(snapshot)
    found_from_elsewhere(clone, version)
