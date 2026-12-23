"""The real startup path with no installation and a lived-in HOME.

The other startup tests silence the shell-completion check; these leave it on, with a
completion script installed in HOME, because the check runs on every invocation,
before the setup/help/version exemption (docs/site/contributing/design/installation.md#discovery).
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from typer.testing import CliRunner

from fabricgym._cli import setup as setup_cli
from fabricgym._cli.main import app
from fabricgym._config.installation.locate import BOOTSTRAP_ENV

pytestmark = [pytest.mark.unit, pytest.mark.no_installation]


@pytest.fixture
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    home = tmp_path / "home"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    completion = home / ".zfunc" / "_fabricgym"
    completion.parent.mkdir(parents=True)
    completion.write_text("#compdef fabricgym\n# an older script\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.chdir(cwd)
    monkeypatch.delenv(BOOTSTRAP_ENV, raising=False)
    monkeypatch.delenv("FABRICGYM_DISABLE_COMPLETION_CHECK", raising=False)
    monkeypatch.setattr(setup_cli, "_run_verify_checks", lambda *a, **k: True)
    return SimpleNamespace(tmp=tmp_path, home=home, cwd=cwd)


def invoke(*args: str):  # type: ignore[no-untyped-def]
    # The top level reads its subcommand's arguments from sys.argv, as the command line
    # gives them (main._command_line_args); test_help_on_a_subcommand_needs_no_installation
    # checks that through the real script.
    with mock.patch.object(sys, "argv", ["fabricgym", *args]):
        return CliRunner().invoke(app, list(args))


@pytest.mark.parametrize(
    "args",
    [
        ["setup", "--dry-run", "--non-interactive"],
        ["--version"],
        ["version"],
        ["--help"],
        ["run", "--help"],
    ],
)
def test_exempt_commands_run_with_a_completion_file_and_no_installation(place, args):
    result = invoke(*args)

    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 0, result.output


def test_exempt_commands_run_with_a_state_only_home_bootstrap_dir(place):
    # Plugin state written before the installation existed: a directory, no record.
    (place.home / ".fabricgym" / "state").mkdir(parents=True)

    for args in (["setup", "--dry-run", "--non-interactive"], ["--version"], ["run", "--help"]):
        result = invoke(*args)
        assert result.exit_code == 0, (args, result.output)


def test_a_command_that_needs_one_still_reports_no_installation(place):
    result = invoke("fabric", "list")

    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_stale_completion_is_still_reported_with_an_installation(place):
    bootstrap = place.tmp / "elsewhere" / ".fabricgym"
    setup = invoke(
        "setup", "--non-interactive", "--dir", str(place.tmp / "ws"), "--bootstrap-dir",
        str(bootstrap),
    )  # fmt: skip
    assert setup.exit_code == 0, setup.output

    result = invoke("--bootstrap-dir", str(bootstrap), "fabric", "list")

    assert "Shell completion is out of date" in result.stderr


def test_global_bootstrap_dir_then_setup_verify(place):
    bootstrap = place.tmp / "elsewhere" / ".fabricgym"
    setup = invoke(
        "setup", "--non-interactive", "--dir", str(place.tmp / "ws"), "--bootstrap-dir",
        str(bootstrap),
    )  # fmt: skip
    assert setup.exit_code == 0, setup.output

    result = invoke("--bootstrap-dir", str(bootstrap), "setup", "verify")

    assert result.exit_code == 0, result.output
    assert f"Bootstrap directory: {bootstrap}" in result.output


def test_a_tilde_bootstrap_dir_is_expanded_from_the_flag_and_the_env(place, monkeypatch):
    bootstrap = place.home / "x" / ".fabricgym"
    setup = invoke("setup", "--non-interactive", "--bootstrap-dir", str(bootstrap))
    assert setup.exit_code == 0, setup.output

    flag = invoke("--bootstrap-dir", "~/x/.fabricgym", "setup", "verify")
    assert flag.exit_code == 0, flag.output
    assert f"Bootstrap directory: {bootstrap}" in flag.output

    monkeypatch.setenv(BOOTSTRAP_ENV, "~/x/.fabricgym")
    env = invoke("fabric", "list")
    assert env.exit_code == 0, env.output


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_the_completion_path_is_where_typer_installs_it(place, shell):
    from fabricgym._cli._completion import install

    _, path = install(shell=shell, prog_name="fabricgym", complete_var="_FABRICGYM_COMPLETE")

    assert setup_cli._completion_install_path(shell) == path


def test_install_completion_touches_only_its_own_file(place):
    """Installing writes the fabricgym script and leaves every other file in the
    completion directory alone, even one whose name or content looks related."""
    neighbour = place.home / ".config" / "fish" / "completions" / "fg.fish"
    neighbour.parent.mkdir(parents=True)
    neighbour.write_text("# not fabricgym's file, though it mentions fabricgym\n")

    result = invoke("setup", "install-completion", "--shell", "fish")

    assert result.exit_code == 0, result.output
    assert (place.home / ".config" / "fish" / "completions" / "fabricgym.fish").is_file()
    assert neighbour.read_text() == "# not fabricgym's file, though it mentions fabricgym\n"


def test_a_stale_bash_completion_is_reported(place, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/bash")
    bootstrap = place.tmp / "elsewhere" / ".fabricgym"
    setup = invoke(
        "setup", "--non-interactive", "--dir", str(place.tmp / "ws"), "--bootstrap-dir",
        str(bootstrap),
    )  # fmt: skip
    assert setup.exit_code == 0, setup.output
    installed = invoke("setup", "install-completion", "--shell", "bash")
    assert installed.exit_code == 0, installed.output
    completion = place.home / ".bash_completions" / "fabricgym.sh"
    with completion.open("a") as f:
        f.write("# stale\n")

    result = invoke("--bootstrap-dir", str(bootstrap), "fabric", "list")

    assert "Regenerate: fabricgym setup install-completion --shell bash" in result.stderr


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["run", "--help"], 0),
        (["results", "list", "--help"], 0),
        (["fabric", "list", "-h"], 0),
        (["fabric", "list"], 1),  # the control: without --help it needs one
    ],
)
def test_help_on_a_subcommand_needs_no_installation(place, args, code):
    """Through the installed script, so sys.argv is the real command line."""
    env = {**os.environ, "COLUMNS": "200"}
    env.pop("FORCE_COLOR", None)
    command = Path(sys.executable).parent / "fabricgym"
    result = subprocess.run(
        [str(command), *args], env=env, cwd=place.cwd, capture_output=True, text=True
    )
    assert result.returncode == code, result.stdout + result.stderr
    if code == 0:
        assert "Usage:" in result.stdout
    else:
        assert "No FabricGym installation found" in result.stderr
