"""Per-run plugin artifact inspection and cross-run diffing.

The command is generic — dispatch is driven by ``WorkloadDefinition.diff_specs``
declared on each registered plugin. fabricgym knows nothing about plugin column
names; the plugin declares which CSV holds which metric and how to group it.
"""

from __future__ import annotations

from typing import Optional

import typer

artifacts_app = typer.Typer(
    help="Inspect and diff plugin-emitted run artifacts.",
    short_help="Plugin artifact inspection.",
    context_settings={"help_option_names": ["-h", "--help"]},
)


@artifacts_app.callback(invoke_without_command=True)
def _artifacts_callback(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(0)


@artifacts_app.command("diff")
def artifacts_diff(
    id_a: int = typer.Argument(..., help="Run ID for baseline."),
    id_b: Optional[int] = typer.Argument(
        None, help="Run ID for comparison. Required unless --list-extras is given."
    ),
    metric: Optional[str] = typer.Option(
        None, "--metric", help="Metric column to diff. Required unless --list-extras is given."
    ),
    by_extra: Optional[str] = typer.Option(
        None,
        "--by-extra",
        help="Additional grouping slug declared by the plugin "
        "(e.g. 'data-size'). Use --list-extras on a run to enumerate.",
    ),
    list_extras_flag: bool = typer.Option(
        False,
        "--list-extras",
        help="Print the plugin's --by-extra slug → column map for run "
        "id_a and exit; the diff is not computed.",
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit JSON."),
) -> None:
    """Per-group delta of a metric between two runs of the same plugin."""
    from fabricgym._cli import resolve_run_by_id
    from fabricgym._cli.artifacts_diff_impl import (
        compute_diff,
        list_extras,
        render_diff,
        render_extras,
    )

    run_a = resolve_run_by_id(id_a)

    if list_extras_flag:
        extras = list_extras(run_a.path)
        typer.echo(render_extras(extras, as_json=json_output))
        raise typer.Exit(0)

    if id_b is None or metric is None:
        raise typer.BadParameter(
            "a comparison run ID and --metric are required (omit both only with --list-extras)"
        )

    run_b = resolve_run_by_id(id_b)
    diff = compute_diff(run_a.path, run_b.path, metric=metric, by_extra=by_extra)
    typer.echo(render_diff(diff, metric=metric, ids=(id_a, id_b), as_json=json_output))
