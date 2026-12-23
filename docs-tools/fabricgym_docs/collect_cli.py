"""The CLI as the Typer apps declare it: every command ``--help-all`` lists, and its options.

The advanced top-level groups (``config``, ``telemetry``, ``version``) are
hidden from ``fabricgym --help`` and shown by ``--help-all``; they get pages
too, marked ``advanced``. What stays hidden even under ``--help-all``, such as
the ``help`` command and hidden options, is left out."""

from __future__ import annotations

from dataclasses import dataclass, field

from rich.text import Text

from fabricgym._cli import _tree


def _plain(text: str | None) -> str:
    """Help text with Rich markup ([bold]...[/bold]) reduced to plain text."""
    return Text.from_markup(text or "").plain.strip()


@dataclass
class Option:
    names: tuple[str, ...]
    type: str
    default: str | None
    help: str
    required: bool


@dataclass
class Command:
    path: str
    help: str
    options: list[Option] = field(default_factory=list)
    commands: list[Command] = field(default_factory=list)
    advanced: bool = False
    """Hidden from ``fabricgym --help``, listed by ``fabricgym --help-all``."""


def _walk(cmd: _tree.Command, path: str) -> Command:
    out = Command(path, _plain(cmd.help))
    for p in cmd.params:
        if p.hidden:
            continue
        names = p.opts + p.secondary_opts if p.kind == "option" else (p.name.upper(),)
        default = None if p.default in (None, ()) or callable(p.default) else str(p.default)
        out.options.append(Option(names, p.type_name, default, _plain(p.help), p.required))
    for name, sub in cmd.commands.items():  # registration order, as `--help` lists them
        if not sub.hidden:
            out.commands.append(_walk(sub, f"{path} {name}"))
    return out


def collect_cli() -> Command:
    from fabricgym._cli.main import _build_app, app

    default = _tree.command_tree(app, "fabricgym")
    root = _walk(_tree.command_tree(_build_app(show_all=True), "fabricgym"), "fabricgym")
    for cmd in root.commands:
        name = cmd.path.removeprefix("fabricgym ")
        cmd.advanced = default.commands[name].hidden
    # The advanced ones last, as --help-all lists them after the panels.
    root.commands.sort(key=lambda c: c.advanced)
    return root
