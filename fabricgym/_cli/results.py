"""Results CLI commands."""

import json
import statistics
from pathlib import Path
from typing import Any, List, Optional, Union

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

console = Console()

# Prefix → (source name, description) for timeseries metric classification
_METRIC_SOURCE_MAP = {
    "gnmi_interface_": ("gnmic", "gNMI switch interface counters"),
}


def _build_timeseries_summary(run_path):
    """Build timeseries summary dict from parquet file, or None if unavailable."""
    ts_path = run_path / "timeseries.parquet"
    if not ts_path.exists():
        return None

    try:
        import pandas as pd
    except ImportError:
        return None

    try:
        df = pd.read_parquet(ts_path)
    except Exception:
        return None

    file_size = ts_path.stat().st_size
    row_count = len(df)

    # Classify metrics by source prefix
    sources: dict = {}
    if "metric" in df.columns:
        for metric_name in df["metric"].unique():
            source, description = "other", ""
            for prefix, (src, desc) in _METRIC_SOURCE_MAP.items():
                if metric_name.startswith(prefix):
                    source, description = src, desc
                    break
            if source not in sources:
                sources[source] = {"metrics": set(), "description": description}
            sources[source]["metrics"].add(metric_name)

    # Unique nodes (filter out empty strings)
    nodes = sorted(n for n in df["node"].unique() if n) if "node" in df.columns else []

    # Time span from timestamp column (epoch milliseconds as int64)
    time_span_seconds = None
    if "timestamp" in df.columns and len(df) > 0:
        span = df["timestamp"].max() - df["timestamp"].min()
        # Handle both numeric (epoch ms) and datetime timestamps
        time_span_seconds = (
            float(span) / 1000 if df["timestamp"].dtype.kind == "i" else span.total_seconds()
        )

    sources_summary = {}
    for src_name in sorted(sources.keys()):
        src_data = sources[src_name]
        sources_summary[src_name] = {
            "metric_count": len(src_data["metrics"]),
            "description": src_data["description"],
            "metrics": sorted(src_data["metrics"]),
        }

    return {
        "file": "timeseries.parquet",
        "rows": row_count,
        "file_size_bytes": file_size,
        "sources": sources_summary,
        "nodes": nodes,
        "time_span_seconds": time_span_seconds,
    }


_RESULTS_HELP = """
Experiment results management. Lifecycle:

[bold]Find[/bold] — [cyan]list[/cyan] / [cyan]query[/cyan] for filtered listings, [cyan]latest[/cyan] / [cyan]show <run-id>[/cyan] to inspect a single run, [cyan]path <run-id>[/cyan] for the run directory (for scripting).

[bold]Judge + report[/bold] — [cyan]check <report-id> <run-id>[/cyan] judges a run against that report's acceptance criteria without rendering it, [cyan]generate <report-id>[/cyan] renders the report as HTML plus a sidecar (run either with no report id to list the registered reports).

[bold]Organize + retain[/bold] [dim](situational)[/dim] — [cyan]retag <run-id>[/cyan] to add or update tags, [cyan]protect[/cyan] / [cyan]unprotect <run-id>[/cyan] to gate from deletion, [cyan]clean[/cyan] to delete (filtered or by run ID).
"""

results_app = typer.Typer(
    help=_RESULTS_HELP,
    short_help="Experiment results management.",
    rich_markup_mode="rich",
    context_settings={"help_option_names": ["-h", "--help"]},
)


# Bandwidth is stored in Gbps (throughput_gbps / effective_bandwidth_gbps)
# but surfaced to users in GB/s. Converting on read — rather than at write
# time — keeps every run, old or new, in one consistent stored unit.
_BITS_PER_BYTE = 8


def _format_metrics_for_summary(
    sweep_results: list[dict],
    jct_scalar: Optional[float],
    throughput_scalar: Optional[float],
    *,
    divisor: float = _BITS_PER_BYTE,
) -> tuple[str, str]:
    """Build (jct_str, bandwidth_str) display cells from a sweep_results
    list and scalar fallbacks.

    For multi-size sweep_results, returns the min–max range across per-size
    means — averaging across sizes is physically meaningless when the sweep
    spans an order of magnitude (e.g. 256 MiB vs 4 GiB JCT). Single-trial
    runs and degenerate single-point sweeps fall through to the scalars.

    Bandwidth is stored in Gbps (the `throughput_gbps` /
    `effective_bandwidth_gbps` fields) but displayed in GB/s, so bandwidth
    cells are divided by 8 here — the single read-side conversion point, so
    every run (regardless of when it was recorded) renders in the same unit.
    ``divisor=1`` keeps the stored Gbit/s instead.
    """

    def _fmt_single(val: Any) -> Optional[str]:
        return f"{val:.2f}" if val is not None else None

    def _fmt_range(vals: list[float]) -> Optional[str]:
        if not vals:
            return None
        lo, hi = min(vals), max(vals)
        if lo == hi:
            return f"{lo:.2f}"
        return f"{lo:.2f}–{hi:.2f}"

    def _bw(r: dict) -> Any:
        # Stored in Gbps; displayed in GB/s.
        val = r.get("effective_bandwidth_gbps") or r.get("throughput_gbps")
        return val / divisor if val is not None else None

    jct_str: Optional[str] = None
    tput_str: Optional[str] = None

    if len(sweep_results) > 1:
        jct_vals: list[float] = [
            r["jct_mean"] for r in sweep_results if r.get("jct_mean") is not None
        ]
        jct_str = _fmt_range(jct_vals)
        bw_vals: list[float] = [v for v in (_bw(r) for r in sweep_results) if v is not None]
        tput_str = _fmt_range(bw_vals)

    if jct_str is None:
        jct_str = _fmt_single(jct_scalar)
    if tput_str is None:
        # Gbps → GB/s, matching the per-size bandwidth conversion in _bw.
        tput_str = _fmt_single(
            throughput_scalar / divisor if throughput_scalar is not None else None
        )

    return jct_str or "-", tput_str or "-"


def _print_flow_spread(run_path: Path, manifest: dict) -> None:
    """Print min / median / max Gbit/s over the run's flows, plus idle hosts.

    Finds the per-flow CSV through the ``plugin_artifacts`` entry whose qualified
    slug ends in ``.flows``. A missing entry prints nothing; a missing or
    unreadable CSV prints one dim line saying why.
    """
    from rich.markup import escape

    from fabricgym._application.traffic_results import read_flow_table

    entries = manifest.get("plugin_artifacts") or {}
    for slug, entry in entries.items():
        if not slug.endswith(".flows") or not isinstance(entry, dict):
            continue
        value = entry.get("value")
        if not isinstance(value, str) or not value:
            continue
        try:
            rows = read_flow_table(run_path / value)
            rates = [float(row["gbps"]) for row in rows if row.get("receiver")]
            idle = [row["sender"] for row in rows if not row.get("receiver")]
        except (OSError, KeyError, ValueError) as exc:
            reason = f"{value} has no column {exc}" if isinstance(exc, KeyError) else str(exc)
            console.print(f"  [dim]per-flow table unreadable: {escape(reason)}[/dim]")
            return
        if rates:
            console.print(
                f"  Per-flow Gbit/s: min {min(rates):.2f}, "
                f"median {statistics.median(rates):.2f}, max {max(rates):.2f} "
                f"({len(rates)} flows)"
            )
        if idle:
            console.print(f"  Idle hosts: {', '.join(idle)}")
        return


def _format_metrics_for_listing(
    manifest: Optional[dict], *, divisor: float = _BITS_PER_BYTE
) -> tuple[str, str]:
    """Manifest-shaped wrapper around `_format_metrics_for_summary`.

    Extracts the sweep_results list and the scalar JCT / throughput fallbacks
    from the v3 manifest layout (raw_metrics → sweep_summary → flat legacy).
    For sweep manifests, sweep_results wins over the raw_metrics scalar — both
    are populated but raw_metrics carries the misleading cross-sample mean.
    """
    if not manifest:
        return "-", "-"
    metrics = manifest.get("metrics") or {}
    raw = metrics.get("raw_metrics") or {}
    sweep_results = metrics.get("sweep_results") or []
    summary = metrics.get("sweep_summary") or {}

    jct_scalar = raw.get("jct_seconds") or summary.get("jct_mean") or metrics.get("jct_seconds")
    throughput_scalar = (
        raw.get("throughput_gbps")
        or summary.get("throughput_mean_gbps")
        or metrics.get("throughput_gbps")
    )
    return _format_metrics_for_summary(
        sweep_results, jct_scalar, throughput_scalar, divisor=divisor
    )


@results_app.callback(invoke_without_command=True)
def results_callback(ctx: typer.Context):
    """Show help when results called without subcommand."""
    if ctx.invoked_subcommand is None:
        console.print(ctx.get_help())
        raise typer.Exit(0)


@results_app.command("list")
def results_list(
    limit: int = typer.Option(20, "--limit", "-n", help="Maximum number of runs to show"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """
    List runs.

    Use `results query -t key=value` for metadata-based filtering.

    Example:
        fabricgym results list
        fabricgym results list -n 10
    """
    from fabricgym._results import ResultManager
    from fabricgym._results.protection import ProtectionManager

    manager = ResultManager()
    protection_mgr = ProtectionManager(manager)

    # Index-driven: reconciles `.id_index.json` against disk and only
    # opens manifests for the top-N rows we actually render. With a
    # warm index, listing 20 of 5000 runs costs 20 manifest reads, not
    # 5000 — see ResultManager.top_runs_by_id.
    runs, total_count = manager.top_runs_by_id(limit=limit)

    if total_count == 0:
        console.print("[yellow]No runs found.[/yellow]")
        return

    # Get protected runs
    protected_runs = protection_mgr.get_all_protected_runs()
    shown_count = len(runs)

    if json_output:
        output = []
        for run in runs:
            key = run.run_dir.name
            is_protected = key in protected_runs
            tags = run.get_all_tags()
            entry = {
                "id": run.metadata.get("id"),
                "protected": is_protected,
                "timestamp": run.run_dir.name,
                "experiment": tags.get("experiment"),
                "path": str(run.path),
                "tags": tags,
            }
            manifest = run.load_manifest()
            if manifest and "metrics" in manifest:
                entry["metrics"] = manifest["metrics"]
            output.append(entry)
        print(json.dumps(output, indent=2, default=str))
        return

    # Create title showing count
    if shown_count < total_count:
        title = f"Runs ({shown_count} of {total_count} shown)"
    else:
        title = f"Runs ({shown_count} total)"

    table = Table(title=title)
    table.add_column("ID", style="blue", justify="right", width=5)
    table.add_column("Timestamp", style="cyan")
    table.add_column("JCT (s)", style="magenta", justify="right")
    table.add_column("Bandwidth (GB/s)", style="magenta", justify="right")
    table.add_column("Tags", style="yellow")

    for run in runs:
        # Protected runs share the numeric id space with everything
        # else; `unprotect` and `--id` both take the raw integer, so a
        # synthetic P-counter or P-prefix would just invent a second
        # identifier the user can't actually type.
        run_id_display = str(run.metadata.get("id", "?"))
        tags = run.get_all_tags()
        tags_str = ", ".join(f"{k}={v}" for k, v in sorted(tags.items())[:3]) if tags else "-"
        if len(tags) > 3:
            tags_str += "..."

        # Load manifest for metrics. For sweep runs, the JCT/throughput
        # cells render as a min–max range across message sizes; see
        # `_format_metrics_for_listing` for the precedence.
        manifest = run.load_manifest()
        jct_str, throughput_str = _format_metrics_for_listing(manifest)

        table.add_row(run_id_display, run.run_dir.name, jct_str, throughput_str, tags_str)

    console.print(table)


def _telemetry_summary_lines(manifest: dict | None) -> list[str]:
    """Plain lines for the manifest's ``telemetry`` block; empty for older manifests."""
    block = (manifest or {}).get("telemetry")
    if not isinstance(block, dict) or not block.get("status"):
        return []
    status = block["status"]
    if status == "disabled":
        return ["unmonitored (telemetry was disabled for this run)"]
    lines = [f"status: {status}"]
    error = block.get("error")
    if error:
        lines.append(f"error: {error}")
    expected = (block.get("expected") or {}).get("nodes") or {}
    recorded = block.get("recorded") or {}
    stopped = block.get("stopped_mid_run") or {}
    for source in sorted(set(expected) | set(recorded)):
        want = list(expected.get(source) or [])
        if error and source not in recorded:
            lines.append(f"{source}: {len(want)} expected nodes; not read back")
            continue
        got = list(recorded.get(source) or [])
        line = f"{source}: recorded {len(got)} of {len(want)} expected nodes"
        missing = sorted(set(want) - set(got))
        if missing:
            line += f"; unrecorded: {', '.join(missing)}"
        gone = list(stopped.get(source) or [])
        if gone:
            line += f"; stopped mid-run: {', '.join(gone)}"
        lines.append(line)
    workload = (block.get("expected") or {}).get("workload") or []
    workload_recorded = block.get("workload_recorded") or {}
    for source in workload:
        state = "recorded" if workload_recorded.get(source) else "not recorded"
        lines.append(f"{source} (workload): {state}")
    return lines


@results_app.command("show")
def results_show(
    timestamp: Optional[str] = typer.Argument(
        None, help="Run ID (integer) or timestamp (default: latest)"
    ),
    id: Optional[int] = typer.Option(None, "--id", help="Run ID (alias for positional int)"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """
    Show details of a specific run.

    If no arguments provided, shows the absolute latest run.

    Example:
        fabricgym results show                    # Show latest run
        fabricgym results show 42                 # Show run by ID
        fabricgym results show --id 42            # Same, explicit form
        fabricgym results show 2025-12-19T10-30-45
        fabricgym results show --json
    """
    from fabricgym._results import ResultManager
    from fabricgym._results.protection import ProtectionManager

    # Bare integer positional → --id N (matches protect/unprotect).
    if id is None and timestamp is not None:
        try:
            id = int(timestamp)
            timestamp = None
        except ValueError:
            pass

    manager = ResultManager()
    protection_mgr = ProtectionManager(manager)

    # Track if we auto-selected (no arguments specified)
    auto_selected = timestamp is None and id is None

    # Select run based on input
    run = None
    if id is not None:
        from fabricgym._cli import resolve_run_by_id

        run = resolve_run_by_id(id)
    elif timestamp:
        run = manager.get_run(timestamp)
    else:
        # No args - show absolute latest
        run = manager.get_latest_run()

    if not run:
        if timestamp:
            console.print(f"[red]Run not found: {timestamp}[/red]")
        else:
            console.print("[red]No runs found[/red]")
        raise typer.Exit(code=1)

    # Get the ID from manifest
    if not run.metadata:
        run.load_metadata()
    run_id = run.metadata.get("id", "?")

    # Check if protected
    protected_runs = protection_mgr.get_all_protected_runs()
    run_key = run.run_dir.name
    is_protected = run_key in protected_runs

    if json_output:
        # Output raw JSON
        tags = run.get_all_tags()
        output = {
            "id": run_id,
            "protected": is_protected,
            "timestamp": run.run_dir.name,
            "experiment": tags.get("experiment"),
            "path": str(run.path),
            "metadata": run.metadata,
            "tags": tags,
        }

        # Try to include manifest data
        manifest_path = run.path / "manifest.json"
        if manifest_path.exists():
            with open(manifest_path) as f:
                output["manifest"] = json.load(f)

        ts_summary = _build_timeseries_summary(run.path)
        if ts_summary:
            output["timeseries_summary"] = ts_summary

        print(json.dumps(output, indent=2, default=str))
        return

    console.print(f"\n[bold cyan]Run #{run_id}: {run.run_dir.name}[/bold cyan]")
    if is_protected:
        reasons = protected_runs[run_key]
        console.print(f"[yellow]⚡ Protected: {', '.join(reasons)}[/yellow]")

    # Show auto-selection message if we picked the latest automatically
    if auto_selected:
        # Count other runs
        all_runs = manager.list_runs()
        other_count = len(all_runs) - 1  # Exclude the current run we're showing

        if other_count > 0:
            console.print(
                f"[dim]Auto-selected latest run ({other_count} other run{'s' if other_count != 1 else ''} available - use 'fabricgym results list' to see all)[/dim]"
            )
        else:
            console.print("[dim]Auto-selected latest run (only run available)[/dim]")

    console.print(f"Path: [dim]{run.path}[/dim]")

    # Context (description, purpose, notes)
    manifest_path = run.path / "manifest.json"
    manifest = None
    if manifest_path.exists():
        with open(manifest_path) as f:
            manifest = json.load(f)
        context = manifest.get("context", {})
        if context:
            desc = context.get("description")
            purpose = context.get("purpose")
            notes = context.get("notes")
            if desc or purpose or notes:
                console.print()
                if desc:
                    console.print(f"[dim]{desc}[/dim]")
                if purpose:
                    console.print(f"Purpose: [dim]{purpose}[/dim]")
                if notes:
                    console.print(f"Notes: [dim]{notes}[/dim]")

    console.print()

    # Tags (categorical attributes)
    tags = run.get_all_tags()
    if tags:
        console.print("[bold]Tags:[/bold]")
        for key, value in sorted(tags.items()):
            console.print(f"  {key}: [yellow]{value}[/yellow]")
        console.print()

    # Workload parameters (performance/config specifics)
    if manifest and "workload_params" in manifest and manifest["workload_params"]:
        console.print("[bold]Workload Parameters:[/bold]")
        for key, value in sorted(manifest["workload_params"].items()):
            console.print(f"  {key}: [dim]{value}[/dim]")
        console.print()

    # Telemetry (the manifest's per-source expected vs recorded)
    telemetry_lines = _telemetry_summary_lines(manifest)
    if telemetry_lines:
        console.print("[bold]Telemetry:[/bold]")
        for line in telemetry_lines:
            console.print(f"  {escape(line)}")
        console.print()

    # Metadata
    console.print("[bold]Metadata:[/bold]")
    for key, value in sorted(run.metadata.items()):
        if key not in ("prometheus_start_ms", "prometheus_stop_ms"):
            console.print(f"  {key}: [dim]{value}[/dim]")

    # Prometheus time range
    timerange = run.get_prometheus_timerange()
    if timerange:
        console.print("\n[bold]Prometheus Time Range:[/bold]")
        console.print(f"  Start: {timerange[0]} ms")
        console.print(f"  Stop:  {timerange[1]} ms")
        duration = run.metadata.get("prometheus_duration_ms")
        if duration:
            console.print(f"  Duration: {duration} ms")

    # Timeseries data summary
    ts_summary = _build_timeseries_summary(run.path)
    if ts_summary:
        size_bytes = ts_summary["file_size_bytes"]
        if size_bytes >= 1024 * 1024:
            size_str = f"{size_bytes / (1024 * 1024):.1f} MB"
        elif size_bytes >= 1024:
            size_str = f"{size_bytes / 1024:.0f} KB"
        else:
            size_str = f"{size_bytes} B"

        console.print(
            f"\n[bold]Telemetry Data:[/bold]  {ts_summary['file']} "
            f"({ts_summary['rows']:,} rows, {size_str})"
        )
        if ts_summary["sources"]:
            console.print("  Sources:")
            for src_name, src_data in ts_summary["sources"].items():
                desc = f"  ({src_data['description']})" if src_data["description"] else ""
                console.print(f"    {src_name:<12} {src_data['metric_count']} metrics{desc}")
        if ts_summary["nodes"]:
            console.print(f"  Nodes: {', '.join(ts_summary['nodes'])}")
        if ts_summary["time_span_seconds"] is not None:
            console.print(f"  Time span: {ts_summary['time_span_seconds']:.0f}s")

    # Manifest summary
    if manifest:
        console.print("\n[bold]Results:[/bold]")
        if "metrics" in manifest:
            metrics = manifest["metrics"]

            # Display raw metrics. For sweep runs the JCT/throughput lines
            # render as a min–max range across message sizes (same helper
            # the list view uses). For single-trial runs the helper
            # collapses to the scalar raw_metrics.jct_seconds / throughput.
            jct_str, tput_str = _format_metrics_for_listing(manifest)
            if jct_str != "-":
                console.print(f"  JCT: [green]{jct_str}s[/green]")
            if tput_str != "-":
                # Both units: the per-flow spread below is in Gbit/s.
                _, gbit_str = _format_metrics_for_listing(manifest, divisor=1)
                console.print(f"  Bandwidth: [green]{tput_str} GB/s[/green] ({gbit_str} Gbit/s)")

            # Plugin-declared artifacts the manifest carries with
            # `show_in_results_show=True`. Each entry is self-describing
            # (value + label + flag are persisted together), so we don't
            # need to consult the plugin registry at read time — old
            # archives still render correctly even if the producing
            # plugin is no longer installed.
            for _qualified_slug, entry in (manifest.get("plugin_artifacts") or {}).items():
                if not isinstance(entry, dict) or not entry.get("show_in_results_show"):
                    continue
                value = entry.get("value")
                label = entry.get("name") or _qualified_slug
                if isinstance(value, str) and value:
                    console.print(f"  {label}: [cyan]{value}[/cyan]")

            _print_flow_spread(run.path, manifest)

            # Show per-message-size table if sweep results available
            sweep_results = metrics.get("sweep_results", [])
            if sweep_results and len(sweep_results) > 0:
                from rich.table import Table

                console.print("\n[bold]Per-Message-Size Results:[/bold]")
                sweep_table = Table()
                sweep_table.add_column("Message Size", style="cyan")
                sweep_table.add_column("JCT (s)", style="magenta", justify="right")
                sweep_table.add_column("Bandwidth (GB/s)", style="green", justify="right")
                sweep_table.add_column("Reps", style="dim", justify="right")

                for result in sweep_results:
                    msg_size = result.get("message_size_mb", 0)
                    jct_mean = result.get("jct_mean", 0)
                    # Stored in Gbps; displayed in GB/s.
                    throughput = result.get("throughput_gbps", 0)
                    bus_bw = throughput / _BITS_PER_BYTE if throughput else 0
                    reps = result.get("repetitions", 0)

                    sweep_table.add_row(
                        f"{int(msg_size)} MB",
                        f"{jct_mean:.3f}",
                        f"{bus_bw:.2f}" if bus_bw else "-",
                        str(reps),
                    )

                console.print(sweep_table)


@results_app.command("latest")
def results_latest() -> None:
    """
    Show the latest run.

    Example:
        fabricgym results latest
    """
    from fabricgym._results import ResultManager

    manager = ResultManager()
    run = manager.get_latest_run()

    if not run:
        console.print("[yellow]No runs found.[/yellow]")
        return

    console.print(f"[bold cyan]Latest: {run.run_dir.name}[/bold cyan]")
    console.print(f"Path: {run.path}")

    # Quick summary from manifest
    manifest_path = run.path / "manifest.json"
    if manifest_path.exists():
        with open(manifest_path) as f:
            manifest = json.load(f)

        if "metrics" in manifest:
            console.print()
            jct_str, tput_str = _format_metrics_for_listing(manifest)
            if jct_str != "-":
                console.print(f"  JCT: [green]{jct_str}s[/green]")
            if tput_str != "-":
                console.print(f"  Bandwidth: [green]{tput_str} GB/s[/green]")


@results_app.command("path")
def results_path(
    timestamp: Optional[str] = typer.Argument(
        None,
        help="Run ID (integer), timestamp, or 'latest' / omitted for absolute latest",
    ),
    id: Optional[int] = typer.Option(  # noqa: A002
        None, help="Run ID (alias for positional int)"
    ),
):
    """
    Print path to a run directory (for scripting / shell `cd`).

    With no arguments (or 'latest'), prints the absolute latest run.
    `cd $(...)` to jump there.

    Example:
        fabricgym results path                          # absolute latest
        fabricgym results path latest                   # same, explicit
        fabricgym results path 42                       # by ID
        fabricgym results path --id 42                  # same, explicit form
        fabricgym results path 2025-12-19T10-30-45
        cd $(fabricgym results path)
    """
    # Bare integer positional → --id N (matches protect/unprotect).
    if id is None and timestamp is not None and timestamp != "latest":
        try:
            id = int(timestamp)
            timestamp = None
        except ValueError:
            pass

    run = None
    if id is not None:
        from fabricgym._cli import resolve_run_by_id

        run = resolve_run_by_id(id)
    else:
        from fabricgym._results import ResultManager

        manager = ResultManager()
        if timestamp is None or timestamp == "latest":
            run = manager.get_latest_run()
        else:
            run = manager.get_run(timestamp)

    if not run:
        console.print("[bold red]Error:[/bold red] No matching run found")
        raise typer.Exit(code=1)

    # Print just the path (for scripting)
    print(run.path)


@results_app.command("protect")
def results_protect(
    id: int = typer.Argument(..., help="Run ID from results list"),
    reason: Optional[str] = typer.Option(None, "--reason", "-r", help="Reason for protection"),
):
    """
    Protect a run from deletion by ID.

    Protected runs are skipped during clean operations unless --all is specified.

    Example:
        fabricgym results protect 42
        fabricgym results protect 42 --reason "baseline run"
    """
    from fabricgym._results import ResultManager
    from fabricgym._results.protection import ProtectionManager

    manager = ResultManager()
    protection_mgr = ProtectionManager(manager)

    # Find run by ID
    all_runs = manager.list_runs()
    run = None
    for r in all_runs:
        r.load_metadata()
        if r.metadata.get("id") == id:
            run = r
            break

    if not run:
        console.print(f"[red]Run not found with ID: {id}[/red]")
        console.print("[dim]Use 'fabricgym results list' to see available IDs[/dim]")
        raise typer.Exit(code=1)

    protection_mgr.protect_run(run, reason=reason or "")
    console.print(f"[green]Protected run #{id}:[/green] {run.run_dir.name}")
    if reason:
        console.print(f"  Reason: [dim]{reason}[/dim]")


@results_app.command("unprotect")
def results_unprotect(
    id: int = typer.Argument(..., help="Run ID from results list"),
):
    """
    Remove protection from a run by ID.

    Example:
        fabricgym results unprotect 42
    """
    from fabricgym._results import ResultManager
    from fabricgym._results.protection import ProtectionManager

    manager = ResultManager()
    protection_mgr = ProtectionManager(manager)

    # Find run by ID
    all_runs = manager.list_runs()
    run = None
    for r in all_runs:
        r.load_metadata()
        if r.metadata.get("id") == id:
            run = r
            break

    if not run:
        console.print(f"[red]Run not found with ID: {id}[/red]")
        console.print("[dim]Use 'fabricgym results list' to see available IDs[/dim]")
        raise typer.Exit(code=1)

    if protection_mgr.unprotect_run(run):
        console.print(f"[green]Unprotected run #{id}:[/green] {run.run_dir.name}")
    else:
        console.print(f"[yellow]Run #{id} was not protected:[/yellow] {run.run_dir.name}")


@results_app.command("clean")
def results_clean(
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation prompt"),
    include_protected: bool = typer.Option(
        False, "--all", help="Delete all runs including protected ones"
    ),
):
    """
    Delete runs.

    By default, protected runs are skipped. Use --all to include them.

    Example:
        fabricgym results clean                # Delete all unprotected runs
        fabricgym results clean --force        # Skip confirmation
        fabricgym results clean --all          # Include protected runs
    """
    from fabricgym._results import ResultManager
    from fabricgym._results.protection import ProtectionManager

    manager = ResultManager()
    protection_mgr = ProtectionManager(manager)

    # Get runs to delete
    runs = manager.list_runs()

    if not runs:
        console.print("[yellow]No runs to delete.[/yellow]")
        return

    # Get protected runs
    protected_runs = protection_mgr.get_all_protected_runs()

    # Separate deletable and protected runs
    deletable = []
    protected = []

    for run in runs:
        key = run.run_dir.name
        if key in protected_runs and not include_protected:
            protected.append((run, protected_runs[key]))
        else:
            deletable.append(run)

    if deletable:
        console.print(f"\n[bold]Found {len(deletable)} run(s) to delete:[/bold]")
        for run in deletable:
            console.print(f"  [red]✗[/red] {run.run_dir.name}")

    if protected and not include_protected:
        console.print(
            f"\n[bold yellow]Protected {len(protected)} run(s) (will not be deleted):[/bold yellow]"
        )
        for run, reasons in protected:
            reasons_str = ", ".join(reasons) if reasons else "no reason"
            console.print(f"  [yellow]⚡[/yellow] {run.run_dir.name} - [dim]{reasons_str}[/dim]")
        console.print("\n[dim]Use --all to delete protected runs too.[/dim]")

    if not deletable:
        console.print("\n[yellow]No runs to delete.[/yellow]")
        return

    # Confirm deletion
    if not force:
        console.print()
        confirm = typer.confirm("Delete these runs?", default=False)
        if not confirm:
            console.print("[dim]Aborted.[/dim]")
            return

    # Delete runs
    count, skipped = manager.delete_all_runs(ignore_protection=include_protected)
    console.print(f"\n[green]Deleted {count} run(s).[/green]")
    if skipped:
        console.print(f"[yellow]Skipped {len(skipped)} protected run(s).[/yellow]")

    # Reset ID counter if --all was used and no runs remain
    if include_protected:
        remaining_runs = manager.list_runs()
        if not remaining_runs:
            manager.reset_id_counter()
            console.print("[dim]ID counter reset (no runs remaining)[/dim]")


def _tag_value(value_str: str) -> Union[str, bool, int]:
    if value_str.lower() in ("true", "1", "yes"):
        return True
    if value_str.lower() in ("false", "0", "no"):
        return False
    try:
        return int(value_str)
    except ValueError:
        return value_str


def _parse_tag_filters(tags: List[str]) -> dict[str, Any]:
    """``-t key=value`` / ``key__op=value`` filters as ``ResultQuery.filter_by_tags`` takes them.

    Values are coerced to bool or int where they look like one. ``__in``
    takes a comma-separated list, each item coerced the same way: the query
    tests membership in a list, so a raw ``"t1,t2"`` string would be a
    substring test. Raises ``ValueError`` on a filter with no ``=``.
    """
    filters: dict[str, Any] = {}
    for tag_str in tags:
        if "=" not in tag_str:
            raise ValueError(f"Invalid tag filter: {tag_str} (expected key=value)")
        key, value_str = tag_str.split("=", 1)
        if key.endswith("__in"):
            filters[key] = [_tag_value(v.strip()) for v in value_str.split(",") if v.strip()]
        else:
            filters[key] = _tag_value(value_str)
    return filters


@results_app.command("query")
def results_query(
    git_sha: Optional[str] = typer.Option(None, "--git-sha", "-g", help="Filter by git SHA"),
    with_prometheus: bool = typer.Option(
        False, "--with-prometheus", help="Only show runs with Prometheus data"
    ),
    tags: Optional[List[str]] = typer.Option(
        None,
        "--tag",
        "-t",
        help="Filter by tag (format: key=value or key__op=value). "
        "Examples: -t experiment=baseline, -t hosts=4, -t hosts__gte=8. "
        "Operators: gte, lte, gt, lt, in, contains, exists.",
    ),
    limit: int = typer.Option(50, "--limit", "-n", help="Maximum number of runs to show"),
):
    """
    Query runs with filters.

    Supports tag-based filtering with operators for flexible queries. Filter
    by experiment via `-t experiment=<name>`.

    Example:
        fabricgym results query -t experiment=baseline
        fabricgym results query -t fabric=clos -t hosts__gte=8
        fabricgym results query --with-prometheus -n 10
    """
    from fabricgym._results import ResultManager
    from fabricgym._results.query import ResultQuery

    manager = ResultManager()
    query = ResultQuery(manager)

    runs = manager.list_runs()

    if git_sha:
        runs = query.filter_by_git_sha(runs, git_sha)

    if with_prometheus:
        runs = query.filter_with_prometheus_data(runs)

    # Apply tag filters if specified
    if tags:
        try:
            tag_filters = _parse_tag_filters(tags)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from None
        runs = query.filter_by_tags(runs, **tag_filters)

    if not runs:
        console.print("[yellow]No runs matching criteria.[/yellow]")
        return

    # Sort by timestamp (newest first) and limit
    runs_sorted = sorted(runs, key=lambda r: r.run_dir.name, reverse=True)
    total_count = len(runs_sorted)
    runs_display = runs_sorted[:limit]
    shown_count = len(runs_display)

    # Create title
    if shown_count < total_count:
        title = f"Query Results ({shown_count} of {total_count} shown)"
    else:
        title = f"Query Results ({shown_count} total)"

    table = Table(title=title)
    table.add_column("Timestamp", style="cyan")
    table.add_column("Git SHA", style="dim")
    table.add_column("Tags", style="yellow")

    for run in runs_display:
        git = run.metadata.get("git_sha", "-")[:7] if run.metadata.get("git_sha") else "-"
        tags_dict = run.get_all_tags()
        tags_str = (
            ", ".join(f"{k}={v}" for k, v in sorted(tags_dict.items())[:3]) if tags_dict else "-"
        )
        if len(tags_dict) > 3:
            tags_str += "..."

        table.add_row(run.run_dir.name, git, tags_str)

    console.print(table)


@results_app.command("retag")
def results_retag(
    timestamp: Optional[str] = typer.Argument(None, help="Run ID (integer) or timestamp"),
    id: Optional[int] = typer.Option(  # noqa: A002
        None, help="Run ID (alias for positional int)"
    ),
    tags: str = typer.Option(
        ..., "--tags", "-t", help="Tags to add/update as key=value,key2=value2"
    ),
    merge: bool = typer.Option(
        True, "--merge/--replace", help="Merge with existing tags (default) or replace"
    ),
):
    """
    Add or update tags on an existing run.

    By default, merges new tags with existing ones. Use --replace to completely
    replace all tags.

    Example:
        fabricgym results retag 42 --tags "hosts=4,fabric=clos"
        fabricgym results retag --id 42 --tags "hosts=4,fabric=clos"
        fabricgym results retag 2026-01-02T19-01-03 --tags "hosts=4,fabric=clos"
    """
    import json

    # Bare integer positional → --id N (matches protect/unprotect).
    if id is None and timestamp is not None:
        try:
            id = int(timestamp)
            timestamp = None
        except ValueError:
            pass

    run = None
    if id is not None:
        from fabricgym._cli import resolve_run_by_id

        run = resolve_run_by_id(id)
    else:
        if timestamp is None:
            console.print("[bold red]Error:[/bold red] Provide --id or timestamp")
            raise typer.Exit(code=1)

        from fabricgym._results import ResultManager

        manager = ResultManager()
        run = manager.get_run(timestamp)

        if not run:
            console.print(f"[red]Run not found: {timestamp}[/red]")
            raise typer.Exit(code=1)

    # Parse new tags
    new_tags = {}
    if tags:
        for pair in tags.split(","):
            if "=" in pair:
                k, v_str = pair.split("=", 1)
                k = k.strip()
                v_str = v_str.strip()
                # Try to convert to int if it's a number
                v: Union[str, int]
                try:
                    v = int(v_str)
                except ValueError:
                    v = v_str
                new_tags[k] = v
            else:
                console.print(
                    f"[yellow]Warning:[/yellow] Skipping '{pair.strip()}' "
                    f"(expected key=value format)"
                )

    # Load manifest
    manifest_path = run.path / "manifest.json"
    if not manifest_path.exists():
        console.print(f"[red]Manifest not found: {manifest_path}[/red]")
        raise typer.Exit(code=1)

    with open(manifest_path, "r") as f:
        manifest = json.load(f)

    # Update tags
    old_tags = manifest.get("tags", {})
    if merge:
        updated_tags = {**old_tags, **new_tags}
        console.print("[dim]Merging tags[/dim]")
    else:
        updated_tags = new_tags
        console.print("[dim]Replacing all tags[/dim]")

    manifest["tags"] = updated_tags

    # Save manifest
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)

    console.print(f"[green]✓ Updated tags:[/green] {run.run_dir.name}")
    console.print(f"  Old: [dim]{old_tags}[/dim]")
    console.print(f"  New: [yellow]{updated_tags}[/yellow]")


# ---------------------------------------------------------------------------
# `results check` / `results generate` (both keyed by report id)
# ---------------------------------------------------------------------------
#
# One command each, taking the report's id. Reports reach the registry
# through the `fabricgym.reports` entry-point group, so neither command
# imports a report module and an installed package's report is reachable
# here without core knowing it exists -- which is the whole point of the
# id being the argument.


def _report_ids() -> list[str]:
    """Every registered report id, discovering installed packages first."""
    from fabricgym._reporting.discovery import discover
    from fabricgym._reporting.report import default_report_registry

    discover()
    return default_report_registry.names()


def _list_reports(verb: str) -> None:
    """Print the available report ids. Shown when no id is given."""
    console.print(f"[bold]Usage:[/bold] fabricgym results {verb} <report-id> ...")
    console.print("\n[bold]Available reports:[/bold]")
    for report_id in _report_ids():
        console.print(f"  [cyan]{report_id}[/cyan]")


def _resolve_report(report_id: str):
    """The registered report with ``report_id``, or exit naming the alternatives.

    Listing the registered ids in the error is what makes a typo
    recoverable without a second command: the set is installation-specific,
    so there is nowhere else the user could read it off.
    """
    from fabricgym._reporting.report import UnknownReportError, default_report_registry

    _report_ids()  # discovery
    try:
        return default_report_registry.get(report_id)
    except UnknownReportError:
        console.print(f"[bold red]Error:[/bold red] Unknown report '{report_id}'")
        console.print("[dim]Available reports:[/dim]")
        for known in default_report_registry.names():
            console.print(f"  [cyan]{known}[/cyan]")
        raise typer.Exit(code=1) from None


@results_app.command("check")
def results_check(
    report_id: Optional[str] = typer.Argument(
        None, help="Report id (omit to list the registered reports)"
    ),
    run_id: Optional[int] = typer.Argument(None, help="Run ID from results list"),
    manifest: Optional[Path] = typer.Option(
        None,
        "--manifest",
        "-m",
        help="Path to manifest.json file",
    ),
):
    """
    Judge a run against a report's acceptance criteria, without rendering it.

    Reports two distinct things, and the difference matters:

    - A refusal means the report does not apply to this run at all (its
      manifest records no sweep, say), so there is nothing to judge.
    - A criterion verdict judges a run the report does apply to. Falling
      short of one does not stop the report being generated -- the run is
      labeled, and the same verdicts appear in its Acceptance Summary.

    Exit code 0 = no criterion failed, 1 = refused or a criterion failed.

    Example:
        fabricgym results check fabricgym.workload_diagnostics 42
        fabricgym results check fabricgym.workload_diagnostics --manifest results/manifest.json
    """
    if report_id is None:
        _list_reports("check")
        raise typer.Exit(code=0)

    report = _resolve_report(report_id)

    if run_id is not None and manifest is not None:
        console.print("[bold red]Error:[/bold red] Use a run ID or --manifest, not both")
        raise typer.Exit(code=1)

    if run_id is not None:
        from fabricgym._cli import resolve_run_by_id

        run = resolve_run_by_id(run_id)
        manifest = run.run_dir / "manifest.json"
        if not manifest.exists():
            console.print(
                f"[bold red]Error:[/bold red] No manifest.json for run {run_id} at {manifest}"
            )
            raise typer.Exit(code=1)
    elif manifest is None:
        console.print("[bold red]Error:[/bold red] Provide a run ID or --manifest")
        raise typer.Exit(code=1)

    # The report reads the whole run *directory*, and the loader resolves
    # `<dir>/manifest.json` within it -- so a differently-named file would be
    # checked for syntax here and then quietly not be the file judged. Refuse
    # instead of reporting on a sibling the user did not name.
    if manifest.name != "manifest.json":
        console.print(
            f"[bold red]Error:[/bold red] --manifest must name a manifest.json file, "
            f"got '{manifest.name}'"
        )
        console.print(
            f"  [dim]The report reads the whole run directory, so it would judge "
            f"{manifest.parent / 'manifest.json'} rather than the file you named.[/dim]"
        )
        raise typer.Exit(code=1)

    # Read up front purely to give a JSON syntax error its own message:
    # the loader would otherwise surface the same failure much deeper in.
    try:
        with open(manifest) as f:
            json.load(f)
    except json.JSONDecodeError as e:
        console.print(f"[bold red]Error:[/bold red] Invalid JSON in {manifest}: {e}")
        raise typer.Exit(code=1) from None

    # `verdict` is the one place the pass/unevaluable/fail precedence is
    # decided, and the rendered report's Acceptance Summary reads the same
    # verdict off it. Restating the rule here is how the CLI and the page
    # would come to disagree about one run.
    from fabricgym._reporting.generate import verdict as report_verdict
    from fabricgym._reporting.resolve import StoredRun, check

    # The run *directory*, not the manifest dict: every source resolves
    # its artifacts against it (see the same note in `run_execution`).
    compat = check(report, [StoredRun.from_dir(manifest.parent)])

    if compat.refusals:
        console.print(f"[bold red]REPORT DOES NOT APPLY[/bold red] ({report.id})")
        for reason in compat.refusals:
            console.print(f"  [red]x[/red] {reason}")
        raise typer.Exit(code=1)

    verdict = report_verdict(compat.criteria)
    console.print(
        {
            "pass": "[bold green]ACCEPTED[/bold green]",
            "fail": "[bold red]NOT ACCEPTED[/bold red]",
            "unevaluable": "[bold yellow]NOT EVALUABLE[/bold yellow]",
            "no_criteria": "No acceptance criteria are declared by this report.",
        }[verdict]
    )

    for result in compat.criteria:
        marker = {
            "pass": "[green]v[/green]",
            "fail": "[red]x[/red]",
            "unevaluable": "[yellow]![/yellow]",
        }[result.status]
        measured = "n/a" if result.value is None else f"{result.value:g}"
        console.print(
            f"  {marker} {result.id}: {result.statement} "
            f"[dim](measured {measured}, needs {result.bound_statement})[/dim]"
        )
        if result.reason:
            console.print(f"      [dim]{result.reason}[/dim]")

    if not compat.criteria:
        console.print("[dim]This report declares no acceptance criteria.[/dim]")

    # Only a measured breach is an error. An unevaluable criterion is
    # reported above but does not fail the command: nothing was measured,
    # which is not the same as something having been measured and found
    # wanting -- and the retired validator likewise exited 0 for a run
    # whose CV or JCT data was simply absent.
    raise typer.Exit(code=1 if verdict == "fail" else 0)


@results_app.command("explain")
def results_explain(
    report_id: Optional[str] = typer.Argument(
        None, help="Report id (omit to list the registered reports)"
    ),
):
    """
    Print a report's structure: its requirements, acceptance criteria,
    sections and charts, and the columns each chart reads.

    Needs no run: this describes the report, not a result.

    Example:
        fabricgym results explain fabricgym.workload_diagnostics
    """
    if report_id is None:
        _list_reports("explain")
        raise typer.Exit(code=0)

    from fabricgym._reporting.explain import explain

    # Plain text, not console markup: section layouts print in brackets.
    typer.echo(explain(_resolve_report(report_id)), nl=False)


def _parse_ids(raw: str) -> list[int]:
    """Parse a comma-separated string of run IDs."""
    try:
        return [int(x.strip()) for x in raw.split(",")]
    except ValueError:
        console.print(f"[bold red]Error:[/bold red] Invalid ID list: {raw}")
        console.print("[dim]Expected comma-separated integers, e.g. --id 194,168[/dim]")
        raise typer.Exit(code=1) from None


def _resolve_manifests(
    id: Optional[str],  # noqa: A002
    manifests: Optional[list[Path]],
    tags: Optional[list[str]] = None,
) -> tuple[list[dict], list[Path]]:
    """Resolve manifest data from --id, --manifests and --tag options.

    ``--id`` and ``--manifests`` are exclusive; ``--tag`` filters the stored
    runs and may be given alone or alongside either, as a union. A tag filter
    that matches no run is an error naming the filters.
    Returns (manifest_data, resolved_paths).
    """
    has_ids = id is not None
    has_manifests = manifests is not None and len(manifests) > 0
    has_tags = bool(tags)

    if has_ids and has_manifests:
        console.print("[bold red]Error:[/bold red] Use --id or --manifests, not both")
        raise typer.Exit(code=1)

    if not has_ids and not has_manifests and not has_tags:
        console.print("[bold red]Error:[/bold red] Provide --id, --manifests or --tag")
        raise typer.Exit(code=1)

    data: list[dict] = []
    paths: list[Path] = []
    if has_ids:
        assert id is not None
        data, paths = _load_manifests_by_id(_parse_ids(id))
    elif has_manifests:
        assert manifests is not None
        data, paths = _load_manifests(manifests)
    if has_tags:
        assert tags is not None
        tagged_data, tagged_paths = _load_manifests_by_tags(tags)
        seen = set(paths)
        for manifest, path in zip(tagged_data, tagged_paths, strict=True):
            if path not in seen:
                data.append(manifest)
                paths.append(path)
                seen.add(path)
    return data, paths


def _load_manifests_by_tags(tags: list[str]) -> tuple[list[dict], list[Path]]:
    """Every stored run matching all of ``tags`` (``results query`` filters), oldest first."""
    from fabricgym._results import ResultManager
    from fabricgym._results.query import ResultQuery

    try:
        filters = _parse_tag_filters(tags)
    except ValueError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from None
    manager = ResultManager()
    runs = ResultQuery(manager).filter_by_tags(manager.list_runs(), **filters)
    if not runs:
        console.print(f"[bold red]Error:[/bold red] No stored run matches {' '.join(tags)}")
        raise typer.Exit(code=1)
    ordered = sorted(runs, key=lambda r: r.run_dir.name)
    return _load_manifests([run.run_dir / "manifest.json" for run in ordered])


def _load_manifests_by_id(
    ids: list[int],
) -> tuple[list[dict], list[Path]]:
    """Look up runs by ID and load their manifests."""
    from fabricgym._cli import resolve_run_by_id

    manifest_data = []
    resolved_paths = []
    for run_id in ids:
        run = resolve_run_by_id(run_id)

        manifest_path = run.run_dir / "manifest.json"
        if not manifest_path.exists():
            console.print(
                f"[bold red]Error:[/bold red] No manifest.json for run {run_id} at {manifest_path}"
            )
            raise typer.Exit(code=1)

        try:
            with open(manifest_path) as f:
                manifest_data.append(json.load(f))
            resolved_paths.append(manifest_path.resolve())
            console.print(f"  Run [cyan]{run_id}[/cyan] → {manifest_path}")
        except json.JSONDecodeError as e:
            console.print(f"[bold red]Error:[/bold red] Invalid JSON in {manifest_path}: {e}")
            raise typer.Exit(code=1) from None

    return manifest_data, resolved_paths


def _load_manifests(
    manifests: list[Path],
) -> tuple[list[dict], list[Path]]:
    """Load and validate manifest JSON files.

    Returns (manifest_data, resolved_paths).
    """
    manifest_data = []
    resolved_paths = []
    for path in manifests:
        if not path.exists():
            console.print(f"[bold red]Error:[/bold red] File not found: {path}")
            raise typer.Exit(code=1)
        try:
            with open(path) as f:
                manifest_data.append(json.load(f))
            resolved_paths.append(path.resolve())
        except json.JSONDecodeError as e:
            console.print(f"[bold red]Error:[/bold red] Invalid JSON in {path}: {e}")
            raise typer.Exit(code=1) from None
    return manifest_data, resolved_paths


@results_app.command("generate")
def results_generate(
    report_id: Optional[str] = typer.Argument(
        None, help="Report id (omit to list the registered reports)"
    ),
    id: Optional[str] = typer.Option(  # noqa: A002
        None,
        help="Comma-separated run IDs from 'results list' (e.g. 194,168)",
    ),
    manifests: Optional[list[Path]] = typer.Option(
        None,
        "--manifests",
        "-m",
        help="Paths to manifest.json files (one per fabric)",
    ),
    output_dir: Path = typer.Option(
        "report_output",
        "--output-dir",
        "-o",
        help="Output directory for the report",
    ),
    tags: Optional[List[str]] = typer.Option(
        None,
        "--tag",
        "-t",
        help="Select stored runs by tag, as `results query` does (key=value or "
        "key__op=value; __in takes a comma-separated list). Repeatable; all must match.",
    ),
    static: bool = typer.Option(
        False,
        "--static",
        help="Generate static PNG images instead of interactive Plotly charts",
    ),
):
    """
    Generate a report's HTML document over one or more runs.

    Writes `<report-id>.html` and its `.sidecar.json` into the output
    directory, with the id's dots flattened to dashes -- so two reports can
    share an output directory without overwriting each other.

    Example:
        fabricgym results generate fabricgym.workload_diagnostics --id 194,168
        fabricgym results generate fabricgym.workload_diagnostics \\
            -m results/clos-8h/manifest.json \\
            -m results/clos-16h/manifest.json
        fabricgym results generate fabricgym.workload_diagnostics -t fabric__in=clos,flat
    """
    if report_id is None:
        _list_reports("generate")
        raise typer.Exit(code=0)

    report = _resolve_report(report_id)
    manifest_data, resolved_paths = _resolve_manifests(id, manifests, tags)

    console.print(
        f"Generating [cyan]{report.id}[/cyan] for [cyan]{len(manifest_data)}[/cyan] fabric(s)..."
    )

    from fabricgym._reporting._common import build_loaders
    from fabricgym._reporting.generate import ReportRefused, generate
    from fabricgym._reporting.resolve import StoredRun

    # Manifests are handed over already loaded, alongside their paths:
    # `--manifests` accepts a manifest file under any name, so the file's
    # parent directory is where sibling artifacts resolve from but the
    # manifest itself has to be passed as loaded.
    loaders = build_loaders(manifest_data, resolved_paths)
    try:
        result = generate(
            report,
            [StoredRun(loader=loader) for loader in loaders],
            output_dir=output_dir,
            interactive=not static,
        )
    except ReportRefused as refused:
        # The filename stem is derived from the report id rather than
        # pinned, so nothing is written before this point and there is no
        # half-built document to clean up.
        console.print(f"[bold red]REPORT DOES NOT APPLY[/bold red] ({report.id})")
        for reason in refused.refusals:
            console.print(f"  [red]x[/red] {reason}")
        raise typer.Exit(code=1) from None

    console.print(f"[bold green]Report generated:[/bold green] {result.html_path}")
    raise typer.Exit(code=0)
