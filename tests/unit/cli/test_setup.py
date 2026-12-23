"""Tests for the `setup` Typer group."""

import sys
from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console
from typer.testing import CliRunner


def test_setup_app_has_wizard_and_verify_subcommands():
    from fabricgym._cli.setup import setup_app

    runner = CliRunner()
    result = runner.invoke(setup_app, ["--help"])
    assert result.exit_code == 0
    assert "wizard" in result.stdout
    assert "verify" in result.stdout


@pytest.mark.no_installation
def test_bare_setup_invokes_wizard():
    """`fabricgym setup` (no subcommand) runs the wizard, here as a dry run."""
    from fabricgym._cli.setup import setup_app

    runner = CliRunner()
    result = runner.invoke(setup_app, ["--non-interactive", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "Dry run: nothing was written." in result.stdout


def test_verify_runs_environment_check():
    """`setup verify` runs the env health check non-interactively."""
    from fabricgym._cli.setup import setup_app

    runner = CliRunner()
    result = runner.invoke(setup_app, ["verify"])
    # Verify should always be runnable; exit code 0 = healthy, 1 = unhealthy.
    # Both indicate it ran. Anything else is wrong.
    assert result.exit_code in (0, 1)


def _guidance_output(monkeypatch, *, editable: bool, workspace=None) -> str:
    """What `_run_verify_checks` prints when every check passes."""
    from fabricgym._cli import setup as setup_cli
    from fabricgym._cli.setup import ValidationResult
    from fabricgym._config.installation import payload

    def passing(name: str):
        return lambda: ValidationResult(name=name, passed=True, message="ok")

    for check in (
        "check_uv",
        "check_virtualenv",
        "check_docker",
        "check_docker_compose",
        "check_containerlab",
        "check_python_deps",
        "check_completion",
    ):
        monkeypatch.setattr(setup_cli, check, passing(check))
    monkeypatch.setattr(payload, "is_editable", lambda: editable)
    out = StringIO()
    monkeypatch.setattr(setup_cli, "console", Console(file=out, width=200))

    assert setup_cli._run_verify_checks(workspace=workspace) is True
    return out.getvalue()


def test_guidance_names_fabricgym_for_an_installed_package(monkeypatch):
    out = _guidance_output(monkeypatch, editable=False)

    assert "fabricgym setup verify --smoke-test" in out
    assert "bin/fabricgym" not in out
    assert "uv run" not in out


def test_guidance_names_bin_fabricgym_in_a_clone(monkeypatch):
    out = _guidance_output(monkeypatch, editable=True)

    assert "bin/fabricgym setup verify --smoke-test" in out


def test_guidance_names_fabrics_by_label_and_the_workspace_by_absolute_path(monkeypatch, tmp_path):
    """An installed package runs from anywhere, so no suggestion is relative to a workspace."""
    out = _guidance_output(monkeypatch, editable=False, workspace=tmp_path / "ws")

    assert "fabricgym fabric build p2p-linux && fabricgym run traffic -t p2p-linux" in out
    assert f"ls {tmp_path / 'ws' / 'fabric' / 'examples'}/" in out
    assert "fabric/bound/" not in out


def test_guidance_without_a_workspace_says_where_the_examples_are(monkeypatch):
    out = _guidance_output(monkeypatch, editable=False)

    assert "fabric/examples/ in your workspace" in out


@pytest.mark.parametrize(("editable", "expected"), [(True, "bin/fabricgym"), (False, "fabricgym")])
def test_the_command_name_follows_where_the_code_runs_from(monkeypatch, editable, expected):
    from fabricgym._cli import setup as setup_cli
    from fabricgym._config.installation import payload

    monkeypatch.setattr(payload, "is_editable", lambda: editable)

    assert setup_cli._command_name() == expected


def test_the_virtualenv_fix_names_no_clone_command_outside_a_clone(monkeypatch):
    from fabricgym._cli import setup as setup_cli
    from fabricgym._config.installation import payload

    monkeypatch.setattr(payload, "is_editable", lambda: False)
    monkeypatch.setattr(setup_cli.sys, "prefix", setup_cli.sys.base_prefix)
    monkeypatch.delattr(setup_cli.sys, "real_prefix", raising=False)

    assert (
        setup_cli.check_virtualenv().fix
        == "Install fabricgym with uv tool install fabricgym, or pip install it into a virtual environment."
    )


def test_the_virtualenv_fix_in_a_clone_is_uv_sync(monkeypatch):
    from fabricgym._cli import setup as setup_cli
    from fabricgym._config.installation import payload

    monkeypatch.setattr(payload, "is_editable", lambda: True)
    monkeypatch.setattr(setup_cli.sys, "prefix", setup_cli.sys.base_prefix)
    monkeypatch.delattr(setup_cli.sys, "real_prefix", raising=False)

    assert setup_cli.check_virtualenv().fix == "Run with uv:\n  uv sync\n  bin/fabricgym setup"


def test_the_smoke_test_runs_this_interpreter_not_uv(monkeypatch, tmp_path):
    from fabricgym._cli import setup as setup_cli
    from fabricgym._config import fabric_paths

    (tmp_path / "examples").mkdir()
    (tmp_path / "examples" / "p2p-linux.yaml").write_text("{}\n")
    monkeypatch.setattr(
        fabric_paths,
        "load_fabric_paths",
        lambda: SimpleNamespace(library=SimpleNamespace(fabric_dir=tmp_path)),
    )
    monkeypatch.setattr(setup_cli, "console", Console(file=StringIO(), width=200))
    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(setup_cli.subprocess, "run", fake_run)

    setup_cli.run_smoke_test()

    assert len(calls) == 2
    assert all(argv[:3] == [sys.executable, "-m", "fabricgym"] for argv in calls)
