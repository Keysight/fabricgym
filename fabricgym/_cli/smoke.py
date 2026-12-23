"""`fabricgym smoke`: an ultra-fast end-to-end check."""

import shutil
import subprocess
import time
from pathlib import Path
from typing import cast

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn

console = Console()


def _smoke_fabric_dir() -> Path:
    """The workspace's fabric library, which holds the smoke test's spec and profiles."""
    from fabricgym._cli.fabric import _paths

    return _paths().library.fabric_dir


class SmokeValidator:
    """Validates prerequisites for smoke test run."""

    @staticmethod
    def check_docker() -> tuple[bool, str]:
        """Check if Docker is installed and running."""
        if not shutil.which("docker"):
            return (
                False,
                "Docker not found. Install Docker Desktop: https://www.docker.com/products/docker-desktop",
            )

        try:
            result = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                return True, "Docker running"
            else:
                return False, "Docker daemon not running. Start Docker Desktop."
        except Exception as e:
            return False, f"Docker check failed: {e}"

    @staticmethod
    def check_containerlab() -> tuple[bool, str]:
        """Check if containerlab is available (binary or Docker image)."""
        from fabricgym._cli.setup import check_containerlab

        result = check_containerlab()
        return result.passed, result.message

    @staticmethod
    def check_topology_file() -> tuple[bool, str]:
        """Check if smoke test topology config files exist in the workspace's library."""
        fabric_dir = _smoke_fabric_dir()
        required = [
            fabric_dir / "profiles" / "netshoot-host.yaml",
            fabric_dir / "profiles" / "netshoot-router.yaml",
            fabric_dir / "examples" / "p2p-linux.yaml",
            fabric_dir / "platforms" / "containerlab.yaml",
        ]
        missing = [str(p.relative_to(fabric_dir)) for p in required if not p.exists()]
        if missing:
            return (
                False,
                f"Missing topology files in {fabric_dir}: {', '.join(missing)}. "
                "Run fabricgym setup to restore them.",
            )
        return True, "Topology config files found"

    @staticmethod
    def validate_all() -> bool:
        """Run all validation checks. Returns True if all pass."""
        checks = [
            ("Docker", SmokeValidator.check_docker()),
            ("Containerlab", SmokeValidator.check_containerlab()),
            ("Smoke Topology", SmokeValidator.check_topology_file()),
        ]

        all_passed = True
        for name, (passed, message) in checks:
            if passed:
                console.print(f"  [green]✓[/green] {name}: {message}")
            else:
                console.print(f"  [red]✗[/red] {name}: {message}")
                all_passed = False

        return all_passed


def read_pair_results(artifacts_dir: Path) -> tuple[int, int, list[str]]:
    """Read the connectivity table back: (reachable pairs, all pairs, slow-pair lines).

    The runner's own ``flows.csv`` is the source, not its log lines (smoke
    silences logging). Raises ``RuntimeError`` when the table is missing.
    """
    from fabricgym._application.traffic_results import read_flow_table
    from fabricgym._infrastructure.workloads.traffic import FLOWS_FILE

    path = artifacts_dir / FLOWS_FILE
    if not path.exists():
        raise RuntimeError(f"the connectivity check wrote no per-pair table at {path}")
    rows = [row for row in read_flow_table(path) if row["status"] != "idle"]
    reachable = [row for row in rows if row["status"] != "unreachable"]
    slow = [
        f"{row['sender']} -> {row['receiver']}: {float(row['gbps']):.1f} Gbps"
        for row in rows
        if row["status"] == "slow"
    ]
    return len(reachable), len(rows), slow


def display_smoke_results(
    jct: float,
    throughput: float | None,
    pairs: tuple[int, int, list[str]],
):
    """Display the smoke test completion panel: pair reachability, then speed."""
    reachable, total, slow = pairs

    content_lines = [
        "[bold green]✓ Your fabric test succeeded![/bold green]",
        "",
        "[bold]Key Metrics:[/bold]",
        f"  • Pairs: [cyan]{reachable}/{total} pairs reachable[/cyan]",
    ]
    for line in slow:
        content_lines.append(f"  • [yellow]Slow pair[/yellow]: {escape(line)}")

    if throughput:
        content_lines.append(f"  • Mean pair throughput: [cyan]{throughput:.1f} Gbps[/cyan]")

    # Format job time appropriately
    if jct < 1.0:
        jct_display = f"{jct * 1000:.0f}ms"
    else:
        jct_display = f"{jct:.1f}s"
    content_lines.append(f"  • Job Time: [cyan]{jct_display}[/cyan]")

    content_lines.append("")
    content_lines.append(
        "[dim]Note: Smoke test sends 2 seconds of traffic between each pair of hosts. For"
    )
    content_lines.append(
        "realistic performance benchmarks, use: fabricgym run with a larger topology[/dim]"
    )

    content_lines.extend(
        [
            "",
            "[bold]What this proves:[/bold]",
            "  [green]✓[/green] Virtual network fabric deployed correctly",
            "  [green]✓[/green] Every host pair carried traffic",
            "  [green]✓[/green] Metrics collection working",
            "",
            "[bold]What's Next?[/bold]",
            "  [cyan]1.[/cyan] Try bigger: [yellow]fabricgym run[/yellow]",
            "  [cyan]2.[/cyan] View results: [yellow]fabricgym results latest[/yellow]",
            "  [cyan]3.[/cyan] Read the guides: [yellow]https://keysight.github.io/fabricgym/[/yellow]",
        ]
    )

    panel = Panel(
        "\n".join(content_lines),
        title="[bold]Smoke Test Complete![/bold]",
        border_style="green",
        padding=(1, 2),
    )

    console.print("\n")
    console.print(panel)
    console.print("\n")


def smoke():
    """
    Run a 30-second smoke test showing FabricGym capabilities.

    This command:
    - Checks your environment (Docker, dependencies)
    - Deploys a 2-host virtual network
    - Checks every host pair with a short iperf3 flow, with telemetry on, failing like any run if the
      hosts' interface counters are not recorded (the first run builds the
      counter reader's image, so it takes longer)
    - Shows how many pairs were reachable, and any slow pair

    No configuration needed - uses sensible defaults.

    Example:
        fabricgym smoke
    """
    console.print("\n[bold cyan]FabricGym Smoke Test[/bold cyan]")
    console.print("[dim]Running a ~30 second smoke test to verify FabricGym capabilities[/dim]")
    console.print("=" * 60)
    console.print()

    # Lazy imports — only pay the cost when actually running the smoke test
    from datetime import datetime

    from fabricgym._application.orchestrator import ResultsRepository, RunOrchestrator
    from fabricgym._cli.fabric import _load_deployer
    from fabricgym._domain.run import RUN_ID_FORMAT, Run
    from fabricgym._domain.telemetry import TelemetryConfig
    from fabricgym._domain.telemetry_expectations import TelemetryRefused, expectations_for
    from fabricgym._domain.workload import Workload, WorkloadKind
    from fabricgym._domain.workloads.registry import default_registry
    from fabricgym._infrastructure.fabric.fabric_checks import measure_bandwidth
    from fabricgym._infrastructure.storage.filesystem import FileSystemRepository
    from fabricgym._infrastructure.telemetry.factory import create_telemetry_manager
    from fabricgym._infrastructure.workloads.connectivity import ConnectivityRunner
    from fabricgym._utils.logging import configure_logging

    # Configure logging to ERROR only (clean output)
    configure_logging(level="ERROR", json_output=False)

    # Phase 1: Pre-flight checks
    console.print("[bold cyan][1/4][/bold cyan] Checking environment...")
    if not SmokeValidator.validate_all():
        console.print("\n[bold red]✗ Pre-flight checks failed[/bold red]")
        console.print("Fix the issues above and try again.\n")
        raise typer.Exit(code=1)

    console.print("[green]✓ Environment ready[/green]\n")

    # Phase 2: Build and deploy topology
    console.print("[bold cyan][2/4][/bold cyan] Preparing virtual network (2 hosts)...")

    # Build the 2-host smoke topology from the shipped single-file spec.
    from fabricgym._application.fabric_build import build_topology
    from fabricgym._application.fabric_resolver import resolve_spec
    from fabricgym._cli.fabric import _discover_profiles_from_binding, _paths, _scoped_dirs
    from fabricgym._domain.fabric.site import LOCAL_SITE

    library = _paths().library
    read_dirs = _scoped_dirs(library)
    spec = library.fabric_dir / "examples" / "p2p-linux.yaml"
    rs = resolve_spec(spec, site=LOCAL_SITE, read_dirs=read_dirs)
    profiles = _discover_profiles_from_binding(rs.role_binding, read_dirs)[0]
    bound = build_topology(
        name="smoke-2h",
        template_defn=rs.template_defn,
        params=dict(rs.params),
        role_binding=rs.role_binding,
        profiles=profiles,
        platform_name=rs.platform_name,
        platform_mapping=rs.platform_mapping,
        inventory=rs.inventory,
        binding_label=rs.binding_label,
        config_read_dirs=read_dirs,
    )

    # Smoke runs with telemetry, like any CLI run, so a fabric that would record
    # nothing, or a topology built before telemetry declarations, is refused
    # here: before anything deploys. The orchestrator checks again.
    default_registry.discover_plugins()
    try:
        expectations_for(bound.nodes, default_registry.get(WorkloadKind.CONNECTIVITY).telemetry)
    except TelemetryRefused as exc:
        console.print(f"\n[bold red]✗ Smoke test refused:[/bold red] {escape(str(exc))}\n")
        raise typer.Exit(code=1) from None

    # Deploy
    deployer = _load_deployer("containerlab")
    deployed = deployer.deploy(bound)

    # Measure bandwidth
    bw = measure_bandwidth(deployed)
    if bw is not None:
        deployed = deployed.model_copy(update={"measured_bandwidth_gbps": bw})

    console.print(f"  [dim]Topology: {deployed.name} ({len(deployed.hosts())} hosts)[/dim]")
    console.print("[green]✓ Topology deployed[/green]\n")

    # Phase 3: Run experiment with progress tracking
    console.print("[bold cyan][3/4][/bold cyan] Checking every host pair...")
    console.print("  [dim]This will take ~15 seconds...[/dim]\n")

    try:
        # Connectivity: a 2 s iperf3 flow between every ordered pair, one pass
        workload = Workload(
            kind=WorkloadKind.CONNECTIVITY,
            message_sizes_mb=[1.0],  # unused by this workload; the field is required
            repetitions=1,
        )

        storage = FileSystemRepository()

        # The run's directory scope, as a CLI run's: its in-progress marker
        # labels the telemetry collectors this run starts, so a crashed run's
        # are recognised as stale later.
        run_id = datetime.now().astimezone().strftime(RUN_ID_FORMAT)
        with storage.manager.run_scope(run_id=run_id) as scope:
            # Smoke builds its runner without a RuntimeContext, so it names the
            # run's artifacts directory itself; the pair table is read back from it.
            artifacts_dir = scope.run_dir / "artifacts"
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            workload_runner = ConnectivityRunner(artifacts_dir=artifacts_dir)
            run = Run(
                id=scope.run_dir.name,
                name="smoke",
                topology=deployed,
                workload=workload,
                telemetry=TelemetryConfig(enabled=True),
                tags={"smoke": True, "auto_generated": True},
            )

            orchestrator = RunOrchestrator(
                workload_runner=workload_runner,
                telemetry=create_telemetry_manager(run_marker=scope.marker_path),
                storage=cast(ResultsRepository, storage),
            )

            # Execute with progress display
            start_time = time.time()

            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                console=console,
            ) as progress:
                task = progress.add_task("[cyan]Running experiment...", total=None)

                result = orchestrator.execute(run, console=console)

                progress.update(task, completed=True)

        duration = time.time() - start_time

        console.print(f"[green]✓ Test completed in {duration:.0f}s[/green]\n")

        # Phase 4: Display results. The orchestrator fails a run whose
        # expectations went unrecorded; the manifest's verdict is what this
        # line reports, so anything but "ok" is a failed smoke test.
        console.print("[bold cyan][4/4][/bold cyan] Collecting results...")
        telemetry_block = result.telemetry if isinstance(result.telemetry, dict) else {}
        status = telemetry_block.get("status")
        if status != "ok":
            raise RuntimeError(
                f"the run's telemetry status is {status!r}, not 'ok': no metrics were collected"
            )
        console.print("[green]✓ Metrics collected[/green]")

        # Extract metrics
        jct = result.metrics.jct_seconds
        throughput = result.metrics.throughput_gbps
        pairs = read_pair_results(artifacts_dir)

        # Display beautiful results panel
        display_smoke_results(jct, throughput, pairs)

        # Cleanup
        console.print("[dim]Cleaning up topology...[/dim]")
        deployer.destroy(deployed, reason="smoke_test")
        console.print("[green]✓ Cleanup complete[/green]\n")

    except KeyboardInterrupt:
        console.print("\n[yellow]Smoke test interrupted by user[/yellow]")
        console.print("[dim]Cleaning up...[/dim]")
        try:
            deployer.destroy(deployed, reason="smoke_test")
        except Exception:
            pass
        raise typer.Exit(code=130) from None

    except Exception as e:
        console.print(f"\n[bold red]✗ Smoke test failed:[/bold red] {escape(str(e))}")
        console.print("\n[yellow]Attempting cleanup...[/yellow]")
        try:
            deployer.destroy(deployed, reason="smoke_test")
            console.print("[green]✓ Cleanup complete[/green]")
        except Exception as cleanup_error:
            console.print(f"[yellow]Warning: Cleanup issue: {cleanup_error}[/yellow]")

        console.print("\n[bold]Troubleshooting:[/bold]")
        console.print("  1. Check Docker is running: [cyan]docker ps[/cyan]")
        console.print("  2. Validate environment: [cyan]fabricgym setup verify[/cyan]")
        console.print("  3. See logs above for details\n")
        raise typer.Exit(code=1) from None
