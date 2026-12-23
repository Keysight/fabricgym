"""Tests for the top-level cleanup Typer app, built from the registry."""

from unittest.mock import patch

from typer.testing import CliRunner


def test_top_level_cleanup_has_one_subcommand_per_registry_entry():
    from fabricgym._cli._cleanup_registry import all_cleanup_actions
    from fabricgym._cli.cleanup import cleanup_app

    runner = CliRunner()
    result = runner.invoke(cleanup_app, ["--help"])
    assert result.exit_code == 0

    expected = {action.name for action in all_cleanup_actions()}
    for name in expected:
        assert name in result.stdout, f"cleanup subcommand missing: {name}"

    # `all` is added by cleanup.py itself, not from the registry
    assert "all" in result.stdout


def test_cleanup_all_iterates_every_registry_entry(monkeypatch):
    """The `all` orchestrator should reference every registered handler."""
    from fabricgym._cli._cleanup_registry import all_cleanup_actions
    from fabricgym._cli.cleanup import cleanup_app
    from tests.unit.fake_docker import FakeDocker

    # The dry run prints each action's plan, which reads Docker: an empty fake
    # host, so the test never reads the real one.
    FakeDocker.of([]).install(monkeypatch)
    monkeypatch.setattr("fabricgym._cli._teardown_helpers.detect_port_forwards", lambda: [])
    runner = CliRunner()
    result = runner.invoke(cleanup_app, ["all", "--dry-run"])
    assert result.exit_code == 0
    for action in all_cleanup_actions():
        assert action.name in result.stdout


def test_cleanup_all_yes_flag_propagates_to_handlers():
    """`cleanup all --yes` should pass yes=True to handlers that accept it,
    so they don't prompt for confirmation."""
    from fabricgym._cli.cleanup import cleanup_app

    with (
        # fabric.py binds this name at import, so patch it where it is used.
        patch("fabricgym._cli.fabric._cleanup_installation_labs") as cleanup_labs,
        patch("fabricgym._cli._teardown_helpers.detect_collector", return_value=[]),
        patch("fabricgym._cli._teardown_helpers.detect_telemetry", return_value=[]),
        patch("fabricgym._cli._teardown_helpers.detect_port_forwards", return_value=[]),
    ):
        runner = CliRunner()
        result = runner.invoke(cleanup_app, ["all", "--yes"])
        assert result.exit_code == 0, result.stdout
    cleanup_labs.assert_called_once_with(yes=True)


def test_cleanup_all_continues_after_handler_failure():
    """A failing handler should not abort the rest of `cleanup all`; the
    orchestrator should continue and exit with code 1 if any handler failed."""
    from fabricgym._cli._cleanup_registry import CleanupAction
    from fabricgym._cli.cleanup import cleanup_app

    successes: list[bool] = []

    def failing_handler() -> None:
        raise RuntimeError("boom")

    def succeeding_handler() -> None:
        successes.append(True)

    fake_actions = [
        CleanupAction(name="fails", summary="x", handler=failing_handler),
        CleanupAction(name="works", summary="y", handler=succeeding_handler),
    ]

    with patch("fabricgym._cli.cleanup.all_cleanup_actions", return_value=fake_actions):
        runner = CliRunner()
        result = runner.invoke(cleanup_app, ["all", "--yes"])

    assert "fails" in result.stdout
    assert "works" in result.stdout
    assert successes == [True], "second handler should run after the first one fails"
    assert result.exit_code == 1
