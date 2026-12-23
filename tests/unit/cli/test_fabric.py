"""Tests for the `fabric` Typer group."""

from typer.testing import CliRunner


def test_fabric_subcommands_present():
    from fabricgym._cli.fabric import fabric_app

    runner = CliRunner()
    result = runner.invoke(fabric_app, ["--help"])
    assert result.exit_code == 0
    for sub in (
        "list",
        "build",
        "lint",
        "adopt",
        "discover",
        "precheck",
        "drift",
        "deploy",
        "cleanup",
    ):
        assert sub in result.stdout, f"missing subcommand: {sub}"


def test_fabric_cleanup_is_registered_in_cleanup_registry():
    """The fabric cleanup handler must be present in the registry."""
    from fabricgym._cli._cleanup_registry import all_cleanup_actions
    from fabricgym._cli.fabric import fabric_cleanup

    actions_by_name = {action.name: action for action in all_cleanup_actions()}
    assert "fabric" in actions_by_name
    assert actions_by_name["fabric"].handler is fabric_cleanup


def test_fabric_precheck_replaces_validate_fabric():
    """`fabric precheck` should run the fabric pre-flight validation."""
    from fabricgym._cli.fabric import fabric_app

    runner = CliRunner()
    result = runner.invoke(fabric_app, ["precheck", "--help"])
    assert result.exit_code == 0
    assert "precheck" in result.stdout
