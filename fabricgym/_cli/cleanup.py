"""
Top-level `cleanup` Typer group, built dynamically from the CleanupAction registry.

This module is intentionally tiny. It contains no area-specific logic — every
teardown handler lives in its area's module and self-registers via
`@register_cleanup`. We import each area module here to trigger registration,
then build the Typer app by iterating the registry.
"""

from __future__ import annotations

import inspect
from typing import Any, Callable

import typer
from rich.console import Console

# Trigger registration by importing each area module.
import fabricgym._cli.fabric  # noqa: F401
import fabricgym._cli.telemetry  # noqa: F401
from fabricgym._cli._cleanup_registry import all_cleanup_actions

console = Console()

# What typer.Option() and typer.Argument() return as a parameter's default:
# typer exports the functions, not the classes.
_PARAMETER_INFO = (type(typer.Option()), type(typer.Argument()))


def _resolve_handler_kwargs(handler: Callable[..., Any], *, yes: bool) -> dict[str, Any]:
    """Resolve OptionInfo/ArgumentInfo sentinels to their real default values.

    When a Typer-decorated handler is invoked directly (not through the CLI),
    its parameter defaults are still OptionInfo/ArgumentInfo sentinels. Those
    sentinels are truthy, so passing them through would silently bypass `if yes`
    confirmation guards in handlers. Resolve each parameter to its real default
    and forward the orchestrator's --yes flag to handlers that accept one.
    """
    kwargs: dict[str, Any] = {}
    sig = inspect.signature(handler)
    for name, param in sig.parameters.items():
        default = param.default
        if isinstance(default, _PARAMETER_INFO):
            real_default = default.default
            if real_default is ...:
                continue
            kwargs[name] = real_default
        elif default is inspect.Parameter.empty:
            continue
        else:
            kwargs[name] = default
    if yes and "yes" in kwargs:
        kwargs["yes"] = True
    return kwargs


_CLEANUP_HELP = """
Tear down anything fabricgym started. Each named subcommand (see Commands below) targets a single subsystem; use [bold][cyan]fabricgym cleanup all[/cyan][/bold] to run every registered cleanup in dependency order — handy when you don't remember what's still running.
"""

cleanup_app = typer.Typer(
    help=_CLEANUP_HELP,
    short_help="Tear down anything fabricgym started.",
    rich_markup_mode="rich",
    context_settings={"help_option_names": ["-h", "--help"]},
)


def _build() -> None:
    """Add one subcommand per registered cleanup action."""
    for action in all_cleanup_actions():
        cleanup_app.command(action.name, help=action.summary)(action.handler)


_build()


def _print_plan(action: Any) -> None:
    """Print what ``action`` would remove and leave, from its planner; reads state only."""
    from rich.markup import escape

    if action.plan is None:
        return
    try:
        lines = action.plan()
    except Exception as exc:
        console.print(f"[red]  ✗ could not plan: {escape(f'{type(exc).__name__}: {exc}')}[/red]")
        return
    for line in lines:
        console.print(f"  {escape(line)}")


@cleanup_app.command("all")
def cleanup_all(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show what each action would remove and leave alone, and remove nothing",
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip per-action confirmation"),
) -> None:
    """Run every registered cleanup action in dependency order."""
    actions = all_cleanup_actions()
    # Stable topological sort by depends_on.
    ordered: list = []
    pending = list(actions)
    placed: set[str] = set()
    while pending:
        progress = False
        for action in list(pending):
            if all(dep in placed for dep in action.depends_on):
                ordered.append(action)
                placed.add(action.name)
                pending.remove(action)
                progress = True
        if not progress:
            remaining = ", ".join(a.name for a in pending)
            raise typer.BadParameter(f"Cleanup dependency cycle among: {remaining}")

    failed: list[str] = []
    for action in ordered:
        console.print(f"[cyan]→ {action.name}[/cyan]: {action.summary}")
        if dry_run:
            _print_plan(action)
            continue
        kwargs = _resolve_handler_kwargs(action.handler, yes=yes)
        try:
            action.handler(**kwargs)
        except typer.Exit as exit_:
            if exit_.exit_code:
                console.print(f"[red]✗ {action.name} exited with code {exit_.exit_code}[/red]")
                failed.append(action.name)
            continue
        except Exception as exc:
            console.print(f"[red]✗ {action.name} raised: {type(exc).__name__}: {exc}[/red]")
            failed.append(action.name)
            continue

    if failed and not dry_run:
        raise typer.Exit(code=1)
