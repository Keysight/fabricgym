"""Telemetry CLI commands."""

from pathlib import Path
from typing import TYPE_CHECKING, Optional

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from fabricgym._cli._cleanup_registry import register_cleanup
from fabricgym._cli._teardown_helpers import _workspace_telemetry
from fabricgym._cli.fabric import _LAB_DIR_HELP
from fabricgym._config.installation.errors import InstallationError
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._infrastructure.telemetry import TelemetryStackManager

if TYPE_CHECKING:
    from fabricgym._application.telemetry_gate import StartedSource
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.telemetry_expectations import Expectations

console = Console()

telemetry_app = typer.Typer(
    help="Telemetry stack management", context_settings={"help_option_names": ["-h", "--help"]}
)

otel_app = typer.Typer(help="Per-run OTLP collector utilities.", no_args_is_help=True)
telemetry_app.add_typer(otel_app, name="otel")


@otel_app.command("ddl")
def otel_ddl(
    database: str = typer.Option(
        "otel", "--database", help="ClickHouse database to create tables in"
    ),
) -> None:
    """Print FabricGym's OTel table DDL, to apply to a ClickHouse sink."""
    from fabricgym._infrastructure.telemetry.otel.schema import render_ddl

    try:
        typer.echo(render_ddl(database), nl=False)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


@telemetry_app.callback(invoke_without_command=True)
def telemetry_callback(ctx: typer.Context):
    """Show help when telemetry called without subcommand."""
    if ctx.invoked_subcommand is None:
        console.print(ctx.get_help())
        raise typer.Exit(0)


@telemetry_app.command("start")
def telemetry_start(
    project_dir: Optional[Path] = typer.Option(
        None,
        "--project-dir",
        "-d",
        help="Directory containing docker-compose.yml [default: <workspace>/telemetry]",
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose output"),
):
    """
    Start the telemetry stack (Prometheus and the results exporter).

    Example:
        fabricgym telemetry start
        fabricgym telemetry start --project-dir /path/to/telemetry
    """
    from fabricgym._config.settings import get_settings
    from fabricgym._utils.logging import configure_logging

    configure_logging(level="DEBUG" if verbose else "INFO", json_output=False)

    from fabricgym._infrastructure.telemetry import DockerComposeManager, TelemetryError

    settings = get_settings().telemetry

    console.print("\n[bold cyan]Starting telemetry stack...[/bold cyan]")
    project_dir = project_dir or _workspace_telemetry()
    console.print(f"  Project dir: [yellow]{project_dir}[/yellow]\n")

    # Another installation's stack holds the fixed ports: name its owner
    # before the port check reports only a busy port.
    try:
        manager = DockerComposeManager(project_dir)
        manager.refuse_foreign()
    except (ValueError, TelemetryError, InstallationError) as e:
        console.print(f"[bold red]✗ Failed to start telemetry:[/bold red] {e}")
        raise typer.Exit(code=1) from None

    # Pre-flight port conflict check
    port_map = settings.get_port_map()
    conflicts = DockerComposeManager.check_ports(port_map)
    if conflicts:
        for conflict in conflicts:
            console.print(f"[bold red]✗ {conflict}[/bold red]")
        console.print(
            "\nConfigure alternative ports in [cyan]config/fabricgym.local.yaml[/cyan]:\n"
        )
        console.print("  telemetry:")
        for service, port in port_map.items():
            if any(f"({service})" in c for c in conflicts):
                console.print(f"    {service}_port: {port + 1}")
        raise typer.Exit(code=1) from None

    try:
        manager.up(env=settings.get_port_env())
        console.print("[bold green]✓ Telemetry stack started[/bold green]")

        # Show service URLs using configured ports
        console.print("\nServices:")
        console.print(f"  Prometheus: [cyan]{settings.prometheus_url}[/cyan]")

    except (ValueError, TelemetryError, InstallationError) as e:
        console.print(f"[bold red]✗ Failed to start telemetry:[/bold red] {e}")
        raise typer.Exit(code=1) from None


@telemetry_app.command("verify")
def telemetry_verify(
    topology: str = typer.Option(
        ...,
        "--topology",
        "-t",
        help="Deployed topology label (resolves against fabric/deployed/) or path",
    ),
    credentials: Optional[str] = typer.Option(
        None,
        "--credentials",
        "-c",
        help="Credentials label (resolves against fabric/credentials/) or path. "
        "Overrides the topology's embedded credentials label.",
    ),
    timeout: float = typer.Option(
        45.0,
        "--timeout",
        help="Seconds to wait for every node's data before declaring failure "
        "(must clear the longest sample-interval, ≥30s for SONiC)",
    ),
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Show debug/info logs (suppressed by default)"
    ),
    lab_dir: Optional[Path] = typer.Option(None, "--lab-dir", help=_LAB_DIR_HELP),
):
    """
    Run the same pre-flight checks as `fabricgym run` without launching a workload.

    Starts the telemetry stack, starts each telemetry source the deployed
    topology's nodes declare, and waits until every node shows fresh data for
    each of its sources, naming each node's sources as fresh or stale. The
    sources' collectors are removed again afterwards, pass or fail, so no gNMI
    subscription outlives the check; the stack keeps running. Useful for
    debugging telemetry on a shared lab without disturbing other users.

    Example:
        fabricgym telemetry verify --topology my-lab-fabric
        fabricgym telemetry verify -t <bootstrap-dir>/last-deployed.yaml
    """
    from rich.markup import escape

    from fabricgym._application import telemetry_gate
    from fabricgym._application.telemetry_gate import StartedSource
    from fabricgym._cli.fabric import _resolve_in_scope, _resolve_primary
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.telemetry_expectations import TelemetryRefused, expectations_for
    from fabricgym._utils.logging import configure_logging

    # The console.print lines below already cover everything a user needs.
    # Library-level structlog (loaded_*, prometheus_instant_query, ...) is
    # just noise unless the user opts in.
    configure_logging(level="DEBUG" if verbose else "WARNING", json_output=False)

    topology_path, h = _resolve_primary(topology, "deployed", "topology", lab_dir=lab_dir)
    deployed = DeployedTopology.load_yaml(topology_path)

    # CLI override beats the embedded label on the deployed YAML — same
    # precedence as `fabricgym run --credentials`.
    cred_label = credentials or deployed.credentials
    cred_store = None
    if cred_label:
        cred_path = _resolve_in_scope(cred_label, "credentials", "credentials", h)
        cred_store = CredentialStore.load_yaml(cred_path)

    console.print("\n[bold cyan]Pre-flight: verifying telemetry...[/bold cyan]")

    # The nodes' declarations, as a run reads them; no workload, so only node
    # sources. A topology built before declarations is refused as a run is.
    try:
        expectations = expectations_for(deployed.nodes, [])
    except TelemetryRefused as e:
        if all(node.telemetry is not None for node in deployed.nodes):
            console.print(
                "\n[bold green]✓ Nothing to verify[/bold green]: every node declares "
                "`telemetry: none`"
            )
            return
        console.print(f"[bold red]✗ {escape(str(e))}[/bold red]")
        raise typer.Exit(code=1) from None

    from fabricgym._infrastructure.telemetry import TelemetryError

    # Stack up/down/status is inherently managed-mode; attached mode never composes.
    manager = TelemetryStackManager()
    try:
        started = manager.ensure_running()
    except TelemetryError as e:
        # E.g. another workspace's stack holds the fixed ports: a refusal, not a crash.
        console.print(f"[bold red]✗ Failed to start telemetry:[/bold red] {e}")
        raise typer.Exit(code=1) from None
    console.print(f"  Stack: [green]{'started' if started else 'already running'}[/green]")

    # Every source verify starts is stopped again whatever the outcome: a
    # pre-flight check must not leave gNMI subscriptions open on the switches.
    # On failure the diagnosis is printed first. A failed stop is a warning:
    # it must not replace the check's own result.
    sources: list[StartedSource] = []
    try:
        _verify_sources(manager, deployed, expectations, cred_store, timeout, sources)
    finally:
        telemetry_gate.stop_sources(sources)


def _verify_sources(
    manager: TelemetryStackManager,
    deployed: DeployedTopology,
    expectations: "Expectations",
    cred_store: "CredentialStore | None",
    timeout: float,
    started: "list[StartedSource]",
) -> None:
    from rich.markup import escape

    from fabricgym._application import telemetry_gate
    from fabricgym._domain.telemetry_expectations import TelemetryRefused
    from fabricgym._infrastructure.telemetry import TelemetryError

    try:
        telemetry_gate.start_sources(manager, expectations, deployed, cred_store, started)
    except (TelemetryRefused, TelemetryError) as e:
        console.print(f"[bold red]✗ {escape(str(e))}[/bold red]")
        raise typer.Exit(code=1) from None
    for s in started:
        console.print(f"  {s.source.name}: [green]started[/green] for {', '.join(s.nodes)}")
    console.print(f"  Polling Prometheus for {timeout:.0f}s...\n")

    stale = telemetry_gate.stale_nodes(started, timeout)
    by_node: dict[str, list[str]] = {}
    for source, nodes in sorted(expectations.by_source.items()):
        for node in nodes:
            by_node.setdefault(node, []).append(source)
    for node, node_sources in sorted(by_node.items()):
        states = ", ".join(
            f"{source} [red]stale[/red]"
            if node in stale.get(source, ())
            else f"{source} [green]fresh[/green]"
            for source in node_sources
        )
        console.print(f"  {node}: {states}")

    if not stale:
        console.print("\n[bold green]✓ Telemetry is flowing from every node[/bold green]")
        return

    console.print("\n[bold red]✗ No fresh telemetry from every node[/bold red]")
    console.print("\n[dim]Diagnostic:[/dim]")
    console.print(telemetry_gate.diagnose_sources(started, stale), markup=False)
    raise typer.Exit(code=1)


@telemetry_app.command("stop")
def telemetry_stop(
    project_dir: Optional[Path] = typer.Option(
        None,
        "--project-dir",
        "-d",
        help="Directory containing docker-compose.yml [default: <workspace>/telemetry]",
    ),
    remove_volumes: bool = typer.Option(
        False, "--remove-volumes", "-v", help="Remove data volumes (deletes metrics history)"
    ),
):
    """
    Stop the telemetry stack and this installation's gNMI collector and netdev reader.

    Another installation's collectors are left running.

    Example:
        fabricgym telemetry stop
        fabricgym telemetry stop --remove-volumes
    """
    from fabricgym._infrastructure.telemetry import (
        DockerComposeManager,
        TelemetryError,
        netdev_source,
    )
    from fabricgym._infrastructure.telemetry.managed_collector import ManagedCollector

    console.print("\n[bold cyan]Stopping telemetry stack...[/bold cyan]")

    try:
        directory = project_dir or _workspace_telemetry()
        manager = DockerComposeManager(directory)
        # The netdev reader is on the stack's network, which Compose cannot
        # remove while a container uses it: the reader goes first.
        for name in netdev_source.stop_netdev(directory):
            console.print(f"  Removed netdev reader {name}")
        manager.down(remove_volumes=remove_volumes)
        for name in ManagedCollector(directory).stop():
            console.print(f"  Removed gNMI collector {name}")
        console.print("[bold green]✓ Telemetry stack stopped[/bold green]")

    except (ValueError, TelemetryError) as e:
        console.print(f"[bold red]✗ Failed to stop telemetry:[/bold red] {e}")
        raise typer.Exit(code=1) from None


@telemetry_app.command("status")
def telemetry_status(
    project_dir: Optional[Path] = typer.Option(
        None,
        "--project-dir",
        "-d",
        help="Directory containing docker-compose.yml [default: <workspace>/telemetry]",
    ),
):
    """
    Show telemetry stack status.

    Example:
        fabricgym telemetry status
    """
    from fabricgym._infrastructure.telemetry import DockerComposeManager, TelemetryError

    try:
        manager = DockerComposeManager(project_dir or _workspace_telemetry())
        services = manager.ps()

        if not services:
            console.print("[yellow]No telemetry services running[/yellow]")
            return

        table = Table(title="Telemetry Services")
        table.add_column("Service", style="cyan")
        table.add_column("State", style="green")
        table.add_column("Health")

        for svc in services:
            name = svc.get("Name", svc.get("Service", "unknown"))
            state = svc.get("State", "unknown")
            health = svc.get("Health", "-")

            state_color = "green" if state == "running" else "red"
            table.add_row(name, f"[{state_color}]{state}[/{state_color}]", health)

        console.print(table)

    except (ValueError, TelemetryError) as e:
        console.print(f"[bold red]✗ Failed to get status:[/bold red] {e}")
        raise typer.Exit(code=1) from None


@telemetry_app.command("export")
def telemetry_export(
    run_id_arg: Optional[int] = typer.Argument(
        None, metavar="ID", help="Run ID from `fabricgym results list`"
    ),
    id: Optional[int] = typer.Option(  # noqa: A002
        None, "--id", help="Run ID (alias for positional)"
    ),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Output parquet file (default: <run_path>/timeseries.parquet)"
    ),
    prometheus_url: Optional[str] = typer.Option(
        None, "--prometheus-url", "-p", help="Prometheus server URL (default: from settings)"
    ),
    step: str = typer.Option("1s", "--step", "-s", help="Query resolution step (e.g., 1s, 15s)"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose output"),
):
    """
    Export Prometheus metrics for a run to Parquet format.

    Queries all fabric metrics over the run duration and exports to
    columnar Parquet format for efficient offline analysis.

    Example:
        fabricgym telemetry export 42
        fabricgym telemetry export --id 42                  # same, explicit form
        fabricgym telemetry export 42 --output /tmp/metrics.parquet
        fabricgym telemetry export 42 --step 15s
    """
    from fabricgym._utils.logging import configure_logging

    configure_logging(level="DEBUG" if verbose else "INFO", json_output=False)

    # Resolve positional vs --id; require exactly one.
    if id is not None and run_id_arg is not None:
        console.print(
            "[bold red]Error:[/bold red] Provide either a positional ID or --id, not both"
        )
        raise typer.Exit(code=1)
    resolved_id = id if id is not None else run_id_arg
    if resolved_id is None:
        console.print("[bold red]Error:[/bold red] Run ID required (e.g., `telemetry export 42`)")
        raise typer.Exit(code=1)

    if prometheus_url is None:
        from fabricgym._config.settings import get_settings

        prometheus_url = get_settings().telemetry.prometheus_url

    from fabricgym._cli import resolve_run_by_id
    from fabricgym._infrastructure.telemetry import ExportError, TimeseriesExporter

    run = resolve_run_by_id(resolved_id)
    run_path = run.run_dir
    console.print(f"\n[bold cyan]Exporting metrics for run {resolved_id}[/bold cyan]")

    try:
        metrics = _export_catalog(run_path)
        exporter = TimeseriesExporter(prometheus_url=prometheus_url, step=step)

        with Progress(
            SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console
        ) as progress:
            task = progress.add_task("Querying Prometheus...", total=None)

            result = exporter.export_experiment(
                run_path=run_path, output_path=output, metrics=metrics
            )

            progress.update(task, completed=True)

        console.print("\n[bold green]✓ Export complete[/bold green]")
        console.print(f"  Output: [cyan]{result.output_path}[/cyan]")
        console.print(f"  Rows: [yellow]{result.rows_exported:,}[/yellow]")
        console.print(f"  Metrics: [yellow]{result.metrics_exported}[/yellow]")
        console.print(f"  Size: [yellow]{result.file_size_bytes / 1024 / 1024:.2f} MB[/yellow]")
        console.print(f"  Duration: [yellow]{result.duration_seconds:.2f}s[/yellow]")

    except ExportError as e:
        console.print(f"[bold red]✗ Export failed:[/bold red] {e}")
        raise typer.Exit(code=1) from None


def _export_catalog(run_dir: Path) -> list[str]:
    """The union of the metric catalogs of the node sources the run started.

    Read from the manifest's `telemetry` block, the same catalog the run's
    own export queried. Raises ExportError when the run has none to export.
    """
    import json

    from fabricgym._domain.telemetry_sources import health_metrics
    from fabricgym._infrastructure.telemetry import ExportError
    from fabricgym._infrastructure.telemetry.factory import create_telemetry_manager

    manifest = json.loads((run_dir / "manifest.json").read_text())
    block = manifest.get("telemetry") or {}
    if block.get("status") == "disabled":
        raise ExportError("The run had telemetry disabled, so it has nothing to export.")
    names = sorted(block.get("recorded") or {})
    if not names:
        raise ExportError(
            "The run's manifest records no node telemetry source, so it has no Prometheus "
            "series to export."
        )
    from fabricgym._domain.telemetry_expectations import TelemetryRefused

    try:
        sources = create_telemetry_manager().node_sources(names)
    except TelemetryRefused as e:
        raise ExportError(str(e)) from e
    return sorted(
        {metric for source in sources for metric in source.metric_catalog}
        | set(health_metrics(source.name for source in sources))
    )


@telemetry_app.command("port-forward")
def telemetry_port_forward(
    action: str = typer.Argument(..., help="Action: start, stop, status, restart, validate"),
    config_file: Optional[Path] = typer.Option(None, "--config", "-c", help="Custom config file"),
):
    """
    Manage SSH port forwarding for telemetry services.

    Example:
        fabricgym telemetry port-forward start
        fabricgym telemetry port-forward status
        fabricgym telemetry port-forward stop
    """
    import os
    import time

    from fabricgym._infrastructure.telemetry.port_forward import (
        PortForwardError,
        PortForwardManager,
    )

    # Check if inside devpod
    if os.environ.get("DEVPOD_WORKSPACE_ID") and action in ("start", "stop", "restart"):
        workspace_id = os.environ["DEVPOD_WORKSPACE_ID"]
        console.print(f"\n[yellow]Running inside devpod '{workspace_id}'[/yellow]")
        console.print("\n[dim]Services in this devpod are already accessible locally.")
        console.print("Port forwarding is only needed when accessing from outside.")
        console.print("\nTo use port forwarding:")
        console.print("  1. Exit the devpod (or use a terminal on your Mac)")
        console.print("  2. Run: fabricgym telemetry port-forward start[/dim]\n")
        raise typer.Exit(code=1) from None

    try:
        manager = PortForwardManager(config_path=config_file)

        # Check for devpod auto-add
        if manager.check_devpod_auto_add():
            # Config was updated, show status
            action = "status"

        if action == "start":
            console.print("\n[bold cyan]Starting port forwards...[/bold cyan]\n")
            results = manager.start_all()

            success_count = sum(1 for v in results.values() if v)
            fail_count = len(results) - success_count

            if fail_count == 0:
                console.print(
                    f"\n[bold green]✓ All {len(results)} port forward(s) started[/bold green]\n"
                )
                _print_service_urls(manager)
            else:
                console.print(f"\n[yellow]⚠ {success_count} started, {fail_count} failed[/yellow]")
                raise typer.Exit(code=1) from None

        elif action == "stop":
            console.print("\n[bold cyan]Stopping port forwards...[/bold cyan]\n")
            count = manager.stop_all()
            console.print(f"[green]✓ Stopped {count} tunnel(s)[/green]\n")

        elif action == "status":
            statuses = manager.status()

            if not statuses:
                console.print("[yellow]No port forwards configured[/yellow]")
                return

            from rich.table import Table

            table = Table(title="Port Forward Status")
            table.add_column("Host", style="cyan")
            table.add_column("Service", style="blue")
            table.add_column("Ports", style="yellow")
            table.add_column("Status")

            for tunnel, running, message in statuses:
                status_color = "green" if running else "dim"
                status_icon = "✓" if running else "✗"
                table.add_row(
                    tunnel.host,
                    tunnel.service,
                    f"{tunnel.local_port}→{tunnel.remote_port}",
                    f"[{status_color}]{status_icon} {message}[/{status_color}]",
                )

            console.print(table)

            if any(running for _, running, _ in statuses):
                console.print()
                _print_service_urls(manager)

        elif action == "restart":
            console.print("\n[bold cyan]Restarting port forwards...[/bold cyan]\n")
            manager.stop_all()
            time.sleep(1)
            results = manager.start_all()

            success_count = sum(1 for v in results.values() if v)
            console.print(f"[green]✓ Restarted {success_count} tunnel(s)[/green]\n")

        elif action == "validate":
            console.print("\n[bold cyan]Validating port forward configuration...[/bold cyan]\n")
            success, errors = manager.validate()

            if success:
                console.print("[green]✓ Configuration is valid[/green]")

                tunnels = manager.generate_tunnels()
                console.print(f"\n[dim]Will forward {len(tunnels)} service(s):[/dim]")
                for tunnel in tunnels:
                    console.print(f"  {tunnel.display}")
            else:
                console.print("[red]✗ Configuration has errors:[/red]\n")
                for error in errors:
                    console.print(f"  • {error}")

                # Suggest offset if port conflicts
                if any("already in use" in e for e in errors):
                    console.print("\n[yellow]💡 Try adding an offset to avoid conflicts[/yellow]")
                    console.print(
                        "[dim]Edit config/port_forward.local.yaml and add 'offset: 100'[/dim]"
                    )

                raise typer.Exit(code=1) from None

        else:
            console.print(f"[red]Unknown action: {action}[/red]")
            console.print("Valid actions: start, stop, status, restart, validate")
            raise typer.Exit(code=1) from None

    except PortForwardError as e:
        console.print(f"[bold red]✗ Error:[/bold red] {e}")
        raise typer.Exit(code=1) from None


def _telemetry_cleanup_plan_lines() -> list[str]:
    """`cleanup all --dry-run`: what `cleanup telemetry` would stop, from the same detectors."""
    from fabricgym._cli import _teardown_helpers as helpers
    from fabricgym._infrastructure.telemetry import DockerComposeManager, TelemetryError

    lines = []
    collectors = helpers.detect_collector()
    if collectors:
        lines.append(f"Removes this installation's collectors: {', '.join(collectors)}")
    else:
        lines.append("No gNMI collector or netdev reader of this installation's is running.")
    try:
        compose = DockerComposeManager(helpers._workspace_telemetry())
        project = compose.project_name
        services = compose.ps()
    except (ValueError, TelemetryError) as e:
        lines.append(f"No telemetry stack to stop: {e}")
    else:
        if services:
            names = ", ".join(str(s.get("Name", s.get("Service", "?"))) for s in services)
            lines.append(f"Stops the telemetry stack, Compose project {project}: {names}")
        else:
            lines.append(f"No telemetry stack running (Compose project {project}).")
    forwards = [t for t, running, _ in helpers.detect_port_forwards() if running]
    if forwards:
        summary = ", ".join(f"{t.service}:{t.local_port}" for t in forwards)
        lines.append(f"Stops port forwards: {summary}")
    return lines


@telemetry_app.command("cleanup")
@register_cleanup(
    name="telemetry",
    summary=(
        "Stop the telemetry stack and this installation's gNMI collector and netdev "
        "reader, and clean up port forwards"
    ),
    plan=_telemetry_cleanup_plan_lines,
)
def telemetry_cleanup(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompts"),
    volumes: bool = typer.Option(False, "--volumes", help="Also remove telemetry data volumes"),
    project_dir: Optional[Path] = typer.Option(
        None,
        "--project-dir",
        "-d",
        help="Directory containing docker-compose.yml [default: <workspace>/telemetry]",
    ),
):
    """
    Clean up the telemetry stack, the gNMI collector and port forwards.

    Removes this installation's managed gNMI collector and netdev reader
    (another installation's stay), stops the telemetry Docker Compose stack,
    and stops any running SSH port forward tunnels.

    Example:
        fabricgym telemetry cleanup
        fabricgym telemetry cleanup --yes --volumes
    """
    from fabricgym._cli._teardown_helpers import (
        cleanup_collector,
        cleanup_port_forwards,
        cleanup_telemetry,
        detect_collector,
        detect_port_forwards,
        detect_telemetry,
    )

    collectors = detect_collector(project_dir)
    telemetry_services = detect_telemetry(project_dir)
    port_forward_statuses = detect_port_forwards()
    running_forwards = [(t, r, m) for t, r, m in port_forward_statuses if r]

    if not collectors and not telemetry_services and not running_forwards:
        console.print("[green]No telemetry resources running.[/green]")
        raise typer.Exit(0)

    if collectors:
        console.print(f"\n[cyan]Collectors:[/cyan] {', '.join(collectors)}")

    if telemetry_services:
        svc_names = ", ".join(s.get("Name", s.get("Service", "?")) for s in telemetry_services)
        console.print(f"\n[cyan]Telemetry services:[/cyan] {svc_names}")

    if running_forwards:
        fwd_summary = ", ".join(f"{t.service}:{t.local_port}" for t, _, _ in running_forwards)
        console.print(f"[cyan]Port forwards:[/cyan] {fwd_summary}")

    console.print()

    if collectors:
        if yes or typer.confirm("Remove the collectors?", default=False):
            cleanup_collector(project_dir)

    if telemetry_services:
        label = f"Stop telemetry stack? ({len(telemetry_services)} services)"
        if volumes:
            label += " [volumes will be removed]"
        if yes or typer.confirm(label, default=False):
            cleanup_telemetry(project_dir, remove_volumes=volumes)

    if running_forwards:
        if yes or typer.confirm(
            f"Stop port forwards? ({len(running_forwards)} tunnels)", default=False
        ):
            cleanup_port_forwards()

    console.print("\n[bold green]Telemetry cleanup complete.[/bold green]")


def _print_service_urls(manager):
    """Print service URLs after starting tunnels."""
    console.print("[bold]Service URLs:[/bold]")

    # Get running tunnels grouped by host
    statuses = manager.status()
    running_by_host: dict[str, dict[str, int]] = {}

    for tunnel, is_running, _ in statuses:
        if is_running:
            if tunnel.host not in running_by_host:
                running_by_host[tunnel.host] = {}
            running_by_host[tunnel.host][tunnel.service] = tunnel.local_port

    # Print URLs grouped by host
    for host, services in sorted(running_by_host.items()):
        # Show host label if multiple hosts
        if len(running_by_host) > 1:
            console.print(f"\n[dim]{host}:[/dim]")
            indent = "  "
        else:
            indent = ""

        if "prometheus" in services:
            console.print(
                f"{indent}  Prometheus: [cyan]http://localhost:{services['prometheus']}[/cyan]"
            )
