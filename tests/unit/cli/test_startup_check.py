"""Every command needs an installation (docs/site/contributing/design/installation.md#discovery).

Each test makes its own installation (or none) under ``tmp_path``, with HOME, the
working directory and ``FABRICGYM_BOOTSTRAP_DIR`` isolated, so the developer's own
``~/.fabricgym`` is never found.
"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym import installation
from fabricgym._cli import setup as setup_cli
from fabricgym._cli.main import app
from fabricgym._config.installation import reconcile
from fabricgym._config.installation.errors import NO_INSTALLATION_MESSAGE
from fabricgym._config.installation.locate import BOOTSTRAP_ENV
from fabricgym._version import __version__

pytestmark = [pytest.mark.unit, pytest.mark.no_installation]


@pytest.fixture
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    home = tmp_path / "home"
    cwd = tmp_path / "cwd"
    home.mkdir()
    cwd.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(cwd)
    monkeypatch.delenv(BOOTSTRAP_ENV, raising=False)
    monkeypatch.setenv("FABRICGYM_DISABLE_COMPLETION_CHECK", "1")
    monkeypatch.setattr(setup_cli, "_run_verify_checks", lambda *a, **k: True)
    return SimpleNamespace(tmp=tmp_path, home=home, cwd=cwd)


def invoke(*args: str, **kwargs: object):  # type: ignore[no-untyped-def]
    # The top level reads its subcommand's arguments from sys.argv, as the command line
    # gives them (main._command_line_args).
    with mock.patch.object(sys, "argv", ["fabricgym", *args]):
        return CliRunner().invoke(app, list(args), **kwargs)  # type: ignore[arg-type]


def make_installation(place: SimpleNamespace) -> Path:
    """An installation outside HOME and cwd, found only by flag or env; returns it."""
    bootstrap: Path = place.tmp / "elsewhere" / ".fabricgym"
    result = invoke(
        "setup",
        "--non-interactive",
        "--dir",
        str(place.tmp / "ws"),
        "--bootstrap-dir",
        str(bootstrap),
    )
    assert result.exit_code == 0, result.output
    return bootstrap


def test_any_command_without_installation_prints_the_message_and_exits_nonzero(place):
    result = invoke("fabric", "list")

    assert result.exit_code == 1
    assert result.stderr == NO_INSTALLATION_MESSAGE + "\n"
    assert result.stdout == ""


@pytest.mark.parametrize(
    "args",
    [
        ["--help"],
        ["-h"],
        [],
        ["fabric", "--help"],
        ["fabric", "list", "-h"],
        ["run", "traffic", "--help"],
        ["--version"],
        ["version"],
        ["help"],
        ["setup", "--help"],
        ["setup", "show-completion", "--shell", "zsh"],
    ],
)
def test_setup_help_version_completion_work_without_installation(place, args):
    result = invoke(*args)

    assert result.exit_code == 0, result.output
    assert "No FabricGym installation found" not in result.output


def test_version_option_prints_the_version(place):
    result = invoke("--version")

    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_shell_completion_works_without_installation(place):
    result = CliRunner().invoke(
        app,
        [],
        prog_name="fabricgym",
        env={
            "_FABRICGYM_COMPLETE": "complete_bash",
            "COMP_WORDS": "fabricgym fab",
            "COMP_CWORD": "1",
        },
    )

    assert result.exit_code == 0, result.output
    assert "fabric" in result.stdout
    assert "No FabricGym installation found" not in result.output


def test_setup_verify_reports_no_installation_without_crashing(place):
    result = invoke("setup", "verify")

    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "No FabricGym installation found" in result.output


def test_global_bootstrap_dir_option(place, monkeypatch):
    bootstrap = make_installation(place)
    seen: list[str | None] = []
    real_open = installation.open

    def spy(**kwargs):  # type: ignore[no-untyped-def]
        seen.append(os.environ.get(BOOTSTRAP_ENV))
        return real_open(**kwargs)

    monkeypatch.setattr(installation, "open", spy)

    without = invoke("fabric", "list")
    with_flag = invoke("--bootstrap-dir", str(bootstrap), "fabric", "list")
    verify = invoke("--bootstrap-dir", str(bootstrap), "setup", "verify")

    assert without.exit_code == 1
    assert with_flag.exit_code == 0, with_flag.output
    assert "No FabricGym installation found" not in with_flag.output
    # While the command runs, later lookups in the process (and its children) see the
    # flag as the variable.
    assert seen[1] == str(bootstrap)
    assert "(found by: flag)" in verify.stdout
    assert str(bootstrap) in verify.stdout


def test_bootstrap_dir_env_is_found(place, monkeypatch):
    bootstrap = make_installation(place)
    monkeypatch.setenv(BOOTSTRAP_ENV, str(bootstrap))

    result = invoke("fabric", "list")

    assert result.exit_code == 0, result.output


def test_global_bootstrap_dir_naming_no_installation_fails(place):
    missing = place.tmp / "nothing" / ".fabricgym"

    result = invoke("--bootstrap-dir", str(missing), "fabric", "list")

    assert result.exit_code == 1
    assert f"No FabricGym installation at {missing} (from --bootstrap-dir)." in result.stderr


def _record_version(bootstrap: Path, version: str) -> None:
    path = bootstrap / "fabricgym.yaml"
    text = path.read_text()
    data = yaml.safe_load(text)
    path.write_text(text.replace(f"version: {data['fabricgym']['version']}", f"version: {version}"))


def test_older_wheel_is_refused_at_startup(place, monkeypatch):
    bootstrap = make_installation(place)
    _record_version(bootstrap, "99.0.0")
    monkeypatch.setattr(reconcile, "editable", lambda name: False)

    result = invoke("--bootstrap-dir", str(bootstrap), "fabric", "list")

    assert result.exit_code == 1
    assert result.stderr == (
        f"This installation was set up by fabricgym 99.0.0; this is {__version__}. "
        "Upgrade fabricgym, or use another installation.\n"
    )


def test_older_editable_tree_warns_and_runs(place, monkeypatch):
    bootstrap = make_installation(place)
    _record_version(bootstrap, "99.0.0")
    monkeypatch.setattr(reconcile, "editable", lambda name: True)

    result = invoke("--bootstrap-dir", str(bootstrap), "fabric", "list")

    assert result.exit_code == 0, result.output
    assert (
        f"WARNING: this is fabricgym {__version__} but the installation was set up by "
        "99.0.0; behavior that looks wrong may come from that\n"
    ) in result.stderr
    assert "NOTICE: WARNING" not in result.stderr


def test_notices_are_printed_on_stderr(place):
    bootstrap = make_installation(place)
    ws = place.tmp / "ws"
    # Both lab-dirs files present: every invocation notices the old one is ignored.
    (ws / "fabric" / "fabric.local.yaml").write_text("lab_dirs: []\n")

    result = invoke("--bootstrap-dir", str(bootstrap), "fabric", "list")

    assert result.exit_code == 0, result.output
    notice_lines = [line for line in result.stderr.splitlines() if line.startswith("NOTICE: ")]
    assert notice_lines
    assert str(ws / "fabric" / "fabric.local.yaml") in "\n".join(notice_lines)


def test_startup_primes_the_per_process_installation(place, monkeypatch):
    bootstrap = make_installation(place)
    monkeypatch.setenv(BOOTSTRAP_ENV, str(bootstrap))
    assert invoke("fabric", "list").exit_code == 0
    from fabricgym._config.installation import api

    def refuse(**kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("current() looked the installation up again")

    monkeypatch.setattr(api, "open", refuse)
    assert installation.current().bootstrap_dir == bootstrap
