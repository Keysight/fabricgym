"""
CLI layer - Command-line interface using Typer.

Thin wrapper around application layer providing user-facing commands.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import typer
from rich.console import Console

if TYPE_CHECKING:
    from fabricgym._results import ResultRun

_console = Console()


def resolve_run_by_id(run_id: int) -> ResultRun:
    """Look up a single run by its numeric ID.

    Uses the advisory ``.id_index.json`` for an O(1) hit. On miss or
    stale entry, falls back to a full scan, warns if multiple runs
    share the ID (e.g. one rsynced in from a sibling machine whose
    counter overlapped), and rewrites the index with the newest match
    before returning it. Prints an error and exits if not found.

    Note: when the index hits, duplicate detection is skipped on
    purpose. The warning fires on the scan path — which is exactly
    when newly-arrived duplicates first surface (post-rsync, before
    the index knows about them).
    """
    from fabricgym._results import ResultManager

    manager = ResultManager()

    # Fast path: trust a fresh index entry and return without scanning.
    indexed = manager.lookup_by_id_indexed_only(run_id)
    if indexed is not None:
        return indexed

    # Slow path: full scan. Collect every match so we can warn on
    # duplicates, then rewrite the index entry with the newest.
    matches: list[ResultRun] = []
    for r in manager.list_runs():
        r.load_metadata()
        if r.metadata.get("id") == run_id:
            matches.append(r)

    if not matches:
        _console.print(f"[bold red]Error:[/bold red] No run found with ID {run_id}")
        _console.print("[dim]Use 'fabricgym results list' to see available IDs[/dim]")
        raise typer.Exit(code=1)

    if len(matches) > 1:
        # list_runs() returns newest-first; matches preserves that order.
        _console.print(
            f"[bold yellow]Warning:[/bold yellow] {len(matches)} runs share ID {run_id}:"
        )
        for m in matches:
            _console.print(f"  - {m.run_dir.name}")
        _console.print(
            f"[dim]Returning the newest ({matches[0].run_dir.name}); "
            "older duplicates are unreachable by ID until renamed.[/dim]"
        )

    manager.refresh_index_entry(run_id, matches[0].run_dir.name)
    return matches[0]
