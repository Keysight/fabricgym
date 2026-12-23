"""Route 1, plugins: one with no setup component, one with a component, one whose step fails."""

from __future__ import annotations

from pathlib import Path

import yaml

from ._checks import (
    HOME,
    assert_bare_non_interactive,
    assert_found,
    questions_from_guide,
    shipped_manifest,
)
from ._container import Container
from ._wizard import answer_questions
from .conftest import Wheels

COMPONENT = "fabricgym-fake-component"
FAILING = "fabricgym-fake-failing"
# The fake component's payload, in its source tree (tests/install/fake_plugins/).
COMPONENT_PAYLOAD = Path("tests/install/fake_plugins/fabricgym-fake-component/_payload")

# The fake component's question, as the wizard shows it (configuration.md, "The setup
# questions": a plugin's questions come after core's, in the same form).
GREETING_PROMPT = "Greeting for the fake plugin (hello): "


def initializing(title: str) -> str:
    """The notice before setup runs a plugin's initialize (seams/setup.md, "Notices")."""
    return f"NOTICE: {title} plugin initializing, this may take a while"


# seams/setup.md, `initialize`: the error naming the plugin (D32.1).
INITIALIZE_FAILED = f"Plugin {FAILING}: initialize failed: fake initialize failed"


def test_a_plugin_with_no_setup_component_changes_nothing(
    installed: Container, wheels: Wheels, snapshot: Path, plugin_wheels: dict[str, str]
) -> None:
    installed.install(plugin_wheels["plain"])
    manifest = shipped_manifest(installed)
    s = installed.pty("fabricgym setup")
    # Exactly the guide's questions: another prompt after the last would block until wait() fails.
    answer_questions(s, questions_from_guide(snapshot), {})
    assert s.wait() == 0, s.transcript
    assert_bare_non_interactive(installed, manifest, s.transcript)
    assert yaml.safe_load(installed.read("~/.fabricgym/fabricgym.yaml"))["plugins"] == {}
    # The refresh is unchanged by it too: the next command writes nothing and notices nothing.
    before = installed.tree("~")
    again = installed.ok("fabricgym config show", cwd="/tmp")
    assert not [line for line in again.err.splitlines() if line.startswith("NOTICE:")], again.err
    assert installed.tree("~") == before
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
    )


def test_a_plugin_with_a_setup_component(
    installed: Container, wheels: Wheels, snapshot: Path, plugin_wheels: dict[str, str]
) -> None:
    installed.install(plugin_wheels["component"])
    s = installed.pty("fabricgym setup")
    answer_questions(s, questions_from_guide(snapshot), {})
    # The plugin's question comes straight after core's last (docs/site/contributing/testing.md#install, route 1).
    before = s.expect_text(GREETING_PROMPT)
    assert not [line for line in before.splitlines() if line.endswith(": ")], before
    s.answer("hi")
    s.expect_text(initializing("fake"))
    assert s.wait() == 0, s.transcript
    assert initializing("fake") in s.transcript.splitlines(), s.transcript

    tracking = yaml.safe_load(installed.read("~/.fabricgym/fabricgym.yaml"))
    rec = tracking["plugins"][COMPONENT]
    assert rec["version"] == "1.0.0" and rec["initialized"] is True
    payload = {
        p.relative_to(snapshot / COMPONENT_PAYLOAD).as_posix(): p.read_text()
        for p in (snapshot / COMPONENT_PAYLOAD).rglob("*.yaml")
    }
    assert set(rec["files"]) == set(payload) == {"fake/hello.yaml", "fake/sub/two.yaml"}
    for path, text in payload.items():
        assert installed.read(f"~/fabricgym/{path}") == text, path
    # A plugin's files are recorded under the plugin, not with core's (docs/site/contributing/design/installation.md#model).
    assert not set(tracking["files"]) & set(payload)
    local = yaml.safe_load(installed.read("~/fabricgym/config/fabricgym.local.yaml"))
    assert local["fake"] == {"greeting": "hi"}

    verify = installed.run("fabricgym setup verify", cwd="/tmp")
    assert f"  {COMPONENT}: recorded 1.0.0, installed 1.0.0" in verify.out.splitlines()
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
    )


def test_a_failing_initialize_names_the_plugin(
    installed: Container, wheels: Wheels, plugin_wheels: dict[str, str]
) -> None:
    installed.install(plugin_wheels["failing"])
    r = installed.run("fabricgym setup --non-interactive")
    assert r.code == 1
    assert initializing("failing") in r.err.splitlines()
    assert INITIALIZE_FAILED in r.err.splitlines()
    assert "Traceback" not in r.out + r.err
    # The next setup tries the step again (seams/setup.md, `initialize`).
    again = installed.run("fabricgym setup --non-interactive")
    assert again.code == 1
    assert initializing("failing") in again.err.splitlines()
    assert INITIALIZE_FAILED in again.err.splitlines()
    # The installation is still found; only the plugin whose step failed is flagged.
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
        not_initialized=[FAILING],
    )
