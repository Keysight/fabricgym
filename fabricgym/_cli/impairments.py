"""fabricgym impairments: inspect and recover the per-fabric restore ledgers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import typer
from rich.console import Console
from rich.markup import escape

from fabricgym._application.impairments.ledger import Ledger, LedgerCorruptError, owner_state
from fabricgym._application.impairments.manager import ImpairmentError
from fabricgym._application.impairments.recovery import find_ledgers, forget, recover

if TYPE_CHECKING:
    from fabricgym._config.fabric_paths import FabricPaths

console = Console()
impairments_app = typer.Typer(help="Inspect and recover impairments left on a fabric.")


def _paths() -> "FabricPaths":
    from fabricgym._cli.fabric import _load_fabric_paths_or_exit

    return _load_fabric_paths_or_exit()


def _ledger_for(name: str) -> Ledger:
    matches = [led for led in find_ledgers(_paths()) if led.fabric_name == name]
    if not matches:
        console.print(f"[bold red]✗ No impairment ledger for '{escape(name)}'[/bold red]")
        raise typer.Exit(code=1)
    return matches[0]


@impairments_app.command("list")
def list_(name: Optional[str] = typer.Argument(None, help="Deployed topology name")) -> None:
    """Show ledger entries and whether each owner is live, dead or on another host."""
    ledgers = [led for led in find_ledgers(_paths()) if name is None or led.fabric_name == name]
    if not ledgers:
        console.print("No impairments recorded.")
        return
    failed = False
    for led in ledgers:
        console.print(f"[bold]{escape(led.fabric_name)}[/bold]  ({escape(str(led.path))})")
        try:
            entries = led.entries()
        except LedgerCorruptError as exc:
            console.print(f"  [bold red]✗ {escape(str(exc))}[/bold red]")
            failed = True
            continue
        for e in entries:
            console.print(
                f"  {escape(e.name)}  {escape(e.kind)}  owner={escape(e.owner.host)}:{e.owner.pid} "
                f"run={escape(e.owner.run_id)}  \\[{owner_state(e.owner)}]"
            )
    if failed:
        raise typer.Exit(code=1)


@impairments_app.command("recover")
def recover_(
    name: str = typer.Argument(..., help="Deployed topology name"),
    force: bool = typer.Option(False, "--force", help="Recover entries owned by another host."),
    credentials: Optional[str] = typer.Option(
        None,
        "--credentials",
        help="Credentials label for SSH adapters whose hosts use credential_ref.",
    ),
) -> None:
    """Restore and verify every entry not held by a live run, then clear it."""
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.impairments.registry import default_registry

    default_registry.discover_plugins()
    led = _ledger_for(name)
    store = None
    if credentials is not None:
        from fabricgym._cli.fabric import _resolve_in_scope

        h = _paths().hierarchy_of(led.path)
        assert h is not None  # find_ledgers only returns ledgers inside a hierarchy
        store = CredentialStore.load_yaml(
            _resolve_in_scope(credentials, "credentials", "credentials", h)
        )
    try:
        done = recover(led, default_registry, force=force, credential_store=store)
    except ImpairmentError as exc:
        console.print(f"[bold red]✗ {escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None
    console.print(f"Recovered: {', '.join(done) if done else '(nothing)'}")


@impairments_app.command("forget")
def forget_(
    name: str = typer.Argument(..., help="Deployed topology name"),
    impairment: str = typer.Argument(..., help="Impairment name"),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation."),
) -> None:
    """Clear one entry without touching the fabric (after restoring it by hand)."""
    led = _ledger_for(name)
    if not yes and not typer.confirm(
        f"Forget '{impairment}' on {name} without restoring it?", default=False
    ):
        raise typer.Exit(code=1)
    try:
        forget(led, impairment)
    except KeyError as exc:
        console.print(f"[bold red]✗ {escape(str(exc.args[0]))}[/bold red]")
        raise typer.Exit(code=1) from None
    except LedgerCorruptError as exc:
        console.print(f"[bold red]✗ {escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None
    console.print(f"Forgot {impairment}.")
