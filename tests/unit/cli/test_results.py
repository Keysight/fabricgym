"""Tests for the expanded `results` Typer group."""

from typer.testing import CliRunner


def test_results_has_check_and_generate_subcommands():
    from fabricgym._cli.results import results_app

    runner = CliRunner()
    result = runner.invoke(results_app, ["--help"])
    assert result.exit_code == 0
    for sub in (
        "list",
        "show",
        "latest",
        "query",
        "path",
        "protect",
        "unprotect",
        "retag",
        "clean",
        "check",
        "generate",
    ):
        assert sub in result.stdout, f"missing subcommand: {sub}"


def test_results_check_takes_report_id_then_run_id():
    """`results check <report-id> <run-id>` — the report is the first argument.

    Asserts on the parsed arguments rather than on `--help` exiting 0:
    every argument spelling, including the retired `check exp1 <run-id>`,
    exits 0 under `--help`, so that would pass whatever the signature was.
    """
    import inspect

    from fabricgym._cli.results import results_check

    # Typer reads the command's argument order off the signature, so the
    # signature is where the ordering claim lives.
    assert list(inspect.signature(results_check).parameters)[:2] == ["report_id", "run_id"]


def test_results_generate_and_check_are_commands_not_subtrees():
    """Both take a report id, and neither is a sub-typer any more.

    The absence half is the point and is asserted structurally: a `generate`
    that had both a REPORT_ID argument *and* a surviving `exp1` sub-typer
    would satisfy a presence-only check, so "is not a group" is the narrowest
    way to say the subtree is gone.
    """
    from fabricgym._cli._tree import command_tree
    from fabricgym._cli.results import results_app

    runner = CliRunner()
    group = command_tree(results_app)
    assert group.is_group

    for verb in ("generate", "check"):
        command = group.commands.get(verb)
        assert command is not None, f"{verb} is not registered"
        assert not command.is_group, f"{verb} still has subcommands"
        assert "report_id" in [p.name for p in command.params]

        result = runner.invoke(results_app, [verb, "--help"])
        assert result.exit_code == 0
        # typer 0.26 prints an argument's name in lower case: REPORT_ID, then report_id.
        assert "REPORT_ID" in result.stdout.upper(), result.stdout
        assert "exp1" not in result.stdout, result.stdout
