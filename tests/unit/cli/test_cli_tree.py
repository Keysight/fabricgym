"""The command tree read from the Typer apps matches the CLI typer builds from them.

``fabricgym/_cli/_tree.py`` follows typer's rules for turning commands and
signatures into a CLI; the docs site and the command-list tests rely on it.
Each command's ``--help`` is the CLI's own account, so the tree is checked
against it: a rule that drifted from typer's would list an option, a name or a
requiredness the help does not show.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
import typer
from typer.testing import CliRunner

from fabricgym._cli._tree import Command, command_tree
from fabricgym._cli.main import app

pytestmark = pytest.mark.unit


def _commands(
    cmd: Command, path: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], Command]]:
    yield path, cmd
    for name, sub in cmd.commands.items():
        yield from _commands(sub, (*path, name))


def _row(help_text: str, first: str) -> str | None:
    """The help-table row that starts with ``first`` (after a required marker), if any."""
    pattern = rf"^│ [ *]*{re.escape(first)}(?![\w-]).*$"
    match = re.search(pattern, help_text, re.MULTILINE | re.IGNORECASE)
    return match.group(0) if match else None


def _mismatches(cmd: Command, help_text: str) -> list[str]:
    found = []
    for p in cmd.params:
        names = p.opts if p.kind == "option" else (p.name,)
        longest = max(names, key=len)
        row = _row(help_text, longest)
        if row is None and p.kind == "argument" and p.metavar:
            # typer 0.27 labels an argument's row with its metavar, earlier ones with its name.
            row = _row(help_text, p.metavar)
            names = (p.metavar,)
        if p.hidden:
            if row is not None:
                found.append(f"hidden {longest} is listed")
            continue
        if row is None:
            found.append(f"{longest} is not listed")
            continue
        for other in (*names, *p.secondary_opts):
            if not re.search(rf"(?<![\w-]){re.escape(other)}(?![\w-])", row, re.IGNORECASE):
                found.append(f"{other} is not in the row for {longest}")
        if row.startswith("│ *") != p.required:
            found.append(f"{longest} required={p.required}, help says otherwise")
    for name, sub in cmd.commands.items():
        if (_row(help_text, name) is None) != sub.hidden:
            found.append(f"subcommand {name} hidden={sub.hidden}, help says otherwise")
    return found


def test_every_command_in_the_tree_matches_its_help() -> None:
    runner = CliRunner()
    problems = []
    for path, cmd in _commands(command_tree(app, "fabricgym")):
        result = runner.invoke(app, [*path, "--help"], env={"COLUMNS": "400"})
        where = " ".join(("fabricgym", *path))
        if result.exit_code != 0:
            problems.append(f"{where}: --help exited {result.exit_code}")
            continue
        problems += [f"{where}: {m}" for m in _mismatches(cmd, result.output)]
    assert problems == [], "\n".join(problems)


def test_the_check_catches_a_tree_that_drifted() -> None:
    # A check that matched anything would pass on any tree.
    demo = typer.Typer()

    @demo.command()
    def go(
        size: int = typer.Option(1, "-s", "--size"),
        color: bool = typer.Option(True, "--color/--no-color"),
        secret: str = typer.Option("", hidden=True),
    ) -> None:
        pass

    @demo.command(hidden=True)
    def other() -> None:
        pass

    @demo.command()
    def show(run: int = typer.Argument(..., metavar="ID")) -> None:
        pass

    @demo.command()
    def dry_run(fast_mode: bool = False, max_items: int = typer.Option(...)) -> None:
        # typer's own names: dry-run, --fast-mode/--no-fast-mode, and a required --max-items.
        pass

    tree = command_tree(demo)
    leaf = tree.commands["go"]
    help_text = CliRunner().invoke(demo, ["go", "--help"], env={"COLUMNS": "400"}).output
    assert _mismatches(leaf, help_text) == []
    derived = tree.commands["dry-run"]
    derived_help = CliRunner().invoke(demo, ["dry-run", "--help"], env={"COLUMNS": "400"})
    assert derived_help.exit_code == 0, derived_help.output
    assert [(p.opts, p.secondary_opts, p.required) for p in derived.params] == [
        (("--fast-mode",), ("--no-fast-mode",), False),
        (("--max-items",), (), True),
    ]
    assert _mismatches(derived, derived_help.output) == []

    size, color, secret = leaf.params
    drifted = Command(
        "go", "", False, False,
        [
            type(size)(**{**size.__dict__, "opts": ("--sizes",)}),
            type(color)(**{**color.__dict__, "secondary_opts": ("--no-colour",)}),
            type(secret)(**{**secret.__dict__, "hidden": False}),
            type(size)(**{**size.__dict__, "required": True}),
        ],
    )  # fmt: skip
    assert len(_mismatches(drifted, help_text)) == 4

    # An argument's row is labelled with its name or, from typer 0.27, its metavar.
    shown = tree.commands["show"]
    show_help = CliRunner().invoke(demo, ["show", "--help"], env={"COLUMNS": "400"}).output
    assert _mismatches(shown, show_help) == []
    (run,) = shown.params
    renamed = type(run)(**{**run.__dict__, "name": "runs", "metavar": "IDS"})
    assert _mismatches(Command("show", "", False, False, [renamed]), show_help) == [
        "runs is not listed"
    ]

    group_help = CliRunner().invoke(demo, ["--help"], env={"COLUMNS": "400"}).output
    assert _mismatches(tree, group_help) == []
    tree.commands["other"].hidden = False
    assert _mismatches(tree, group_help) == ["subcommand other hidden=False, help says otherwise"]
