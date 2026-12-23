"""Tests for top-level fabricgym CLI shape after redesign."""

import re

import pytest
import structlog
from typer.testing import CliRunner

from fabricgym._utils.logging import configure_logging, quiet_by_default


@pytest.fixture
def structlog_defaults():
    """Leave structlog unconfigured afterwards, whatever the test configured."""
    structlog.reset_defaults()
    yield
    structlog.reset_defaults()


def _row(name: str, help_text: str) -> bool:
    """Whether the help lists ``name`` as a row of its own (a command or an option)."""
    return re.search(rf"^│ {re.escape(name)}(?![\w-])", help_text, re.MULTILINE) is not None


_BANNER_TAG = "Data Center Network Benchmarking Framework  ·  v"


@pytest.mark.parametrize("args", [["--help"], ["-h"], [], ["help"], ["--help-all"]])
def test_the_top_level_help_starts_with_the_banner_and_hides_its_help_option(args):
    from fabricgym._cli.main import app

    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert result.stdout.index(_BANNER_TAG) < result.stdout.index("Usage:")
    assert not re.search(r"^│ +--help\b", result.stdout, re.MULTILINE)
    assert _row("--bootstrap-dir", result.stdout)  # the option rows are there


def test_a_subcommand_keeps_its_help_option_and_no_banner():
    from fabricgym._cli.main import app

    runner = CliRunner()
    for args in (
        ["results", "--help"],
        ["results", "-h"],
        ["version", "--help"],
        ["help", "--help"],
    ):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, (args, result.output)
        assert re.search(r"^│ --help +-h ", result.stdout, re.MULTILINE), args
        assert _BANNER_TAG not in result.stdout, args


def test_user_journey_groups_present_in_help():
    """Default --help shows the four user-journey panels."""
    from fabricgym._cli.main import app

    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for group in ("setup", "fabric", "run", "smoke", "results", "cleanup"):
        assert group in result.stdout, f"missing top-level group: {group}"


def test_advanced_groups_hidden_from_default_help():
    """config / telemetry / version are hidden until --help-all."""
    from fabricgym._cli.main import app

    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for group in ("config", "telemetry", "version"):
        pattern = re.compile(rf"^\s*{re.escape(group)}\s", re.MULTILINE)
        assert not pattern.search(result.stdout), f"advanced group leaked into --help: {group}"


def test_advanced_groups_visible_in_help_all():
    """--help-all surfaces config / telemetry / version."""
    from fabricgym._cli.main import app

    runner = CliRunner()
    result = runner.invoke(app, ["--help-all"])
    assert result.exit_code == 0
    # A row each, not a mention: the help text itself names all three.
    for group in ("config", "telemetry", "version"):
        assert _row(group, result.stdout), f"--help-all should list: {group}"
    assert not _row("help", result.stdout), "the help typo-helper stays hidden"


def test_help_all_short_alias_works():
    """`-H` works as the short alias for --help-all."""
    from fabricgym._cli.main import app

    runner = CliRunner()
    result = runner.invoke(app, ["-H"])
    assert result.exit_code == 0
    assert result.stdout == runner.invoke(app, ["--help-all"]).stdout


def test_old_groups_are_gone():
    from fabricgym._cli.main import app

    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for old in (
        "init",
        "validate",
        "topology",
        "inventory",
        "deploy",
        "report",
        "web",
        "smoke",
    ):
        pattern = re.compile(rf"^\s*{re.escape(old)}\s", re.MULTILINE)
        assert not pattern.search(result.stdout), f"old group still present: {old}"


def test_panels_are_used_in_help():
    from fabricgym._cli.main import app

    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    for panel in ("Setup", "Run", "Results", "Cleanup"):
        assert panel in result.stdout, f"panel heading missing: {panel}"


def test_an_ordinary_command_prints_no_debug_lines(capfd, structlog_defaults):
    from fabricgym._cli.main import app

    result = CliRunner().invoke(app, ["results", "list"])
    captured = capfd.readouterr()
    assert "[debug" not in result.output + captured.out + captured.err


def test_configure_logging_after_the_default_still_sets_its_level(capfd, structlog_defaults):
    quiet_by_default()
    configure_logging(level="DEBUG")
    structlog.get_logger().debug("probe_event")
    assert "probe_event" in capfd.readouterr().out


def test_a_usage_error_hints_at_help_below_the_top_level_only():
    """The top level's -h/--help is its own option, so click prints no hint for it
    (user, 2026-11-02); every command below keeps click's."""
    from fabricgym._cli.main import app

    runner = CliRunner()
    top = runner.invoke(app, ["nosuch"])
    assert top.exit_code == 2
    assert "No such command" in top.output
    assert "for help." not in top.output

    below = runner.invoke(app, ["results", "nosuch"])
    assert below.exit_code == 2
    assert re.search(r"Try '\S+ results -h' for help\.", below.output), below.output
