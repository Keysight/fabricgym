"""`fabricgym credentials`: author the credential stores a lab's sites name."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
import yaml
from rich.console import Console

from fabricgym._cli.fabric import _write_target
from fabricgym._domain.fabric.layout import kind_named
from fabricgym._domain.fabric.site import SiteSpec
from fabricgym._domain.fabric.site_logins import login_labels
from fabricgym._validation.topology_lint import TopologyLinter

credentials_app = typer.Typer(
    name="credentials",
    help="Author credential stores.",
    no_args_is_help=True,
)
console = Console()


@credentials_app.callback()
def _credentials() -> None:
    """Author credential stores."""


def _logins_named_by_sites(sites_dir: Path, store: str) -> list[str]:
    """Login labels of every site in ``sites_dir`` whose ``credentials`` is ``store``."""
    labels: set[str] = set()
    for path in sorted(sites_dir.glob("*.yaml")):
        if path.name.endswith(".discovered.yaml"):
            continue
        try:
            site = SiteSpec.model_validate(yaml.safe_load(path.read_text()))
        except Exception:
            # A site that does not load names nothing we can list. Its error would
            # quote the file, which can hold secrets, so only its name is said.
            console.print(f"  [dim]skipped {path}: it does not load[/dim]")
            continue
        if site.credentials == store:
            labels |= login_labels(site)
    return sorted(labels)


@credentials_app.command("init")
def init(
    name: str = typer.Argument(..., help="Store name; becomes credentials/<name>.yaml."),
    lab_dir: Optional[Path] = typer.Option(
        None,
        "--lab-dir",
        help="Lab repo root to write into (required when several lab_dirs are configured).",
    ),
) -> None:
    """Scaffold credentials/<name>.yaml with the logins this lab's sites name.

    One password entry per login label that a site naming this store uses, with
    an empty username and password to fill in; a login not set yet (empty, or
    the site scaffold's placeholder) gets none. With no such site the store is
    empty: `credentials:` with nothing under it. The file starts with the schema modeline
    and `file_kind: credentials`, as `fabric lint` expects. Refuses to overwrite an existing
    file.
    """
    target = _write_target(lab_dir)
    out_path = target.fabric_dir / kind_named("credentials").path(name=name)
    if out_path.exists():
        console.print(
            f"[bold red]✗ {out_path} already exists; refusing to overwrite.[/bold red] "
            f"Pick a new name or remove the file."
        )
        raise typer.Exit(code=1)
    labels = _logins_named_by_sites(target.fabric_dir / kind_named("site").dir, name)
    entries = {label: {"method": "password", "username": "", "password": ""} for label in labels}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # The modeline and `file_kind` that `fabric lint` checks for, then the entries. With no
    # entry, `credentials:` alone (an empty store, block YAML): safe_dump would write the flow
    # `credentials: {}`, which an editor cannot add entries under.
    body = (
        yaml.safe_dump({"credentials": entries}, sort_keys=False) if entries else "credentials:\n"
    )
    text = TopologyLinter().with_modeline(
        "file_kind: credentials\n" + body, "credentials", out_path
    )
    out_path.write_text(text)
    out_path.chmod(0o600)
    console.print(f"[green]✓ Wrote {out_path}[/green]")
    console.print("  [dim]Fill in each entry's username and password.[/dim]")
