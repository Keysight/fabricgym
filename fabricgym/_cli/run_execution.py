"""Shared execution logic for workload run commands.

Extracted from main.py:run() so that both the current flat command
and the future registry-driven subcommands can share it.
"""

from __future__ import annotations

import os
import shlex
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, cast

import typer
import yaml
from rich.console import Console

from fabricgym._application.progress import ProgressBroker
from fabricgym._cli.fabric import _load_deployer
from fabricgym._cli.progress_renderer import select_renderer
from fabricgym._infrastructure.fabric.fabric_checks import measure_bandwidth

if TYPE_CHECKING:
    from fabricgym._application.impairments.ledger import Ledger, LedgerEntry
    from fabricgym._application.impairments.session import ImpairmentSession
    from fabricgym._config.fabric_paths import Hierarchy
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.spec import ImpairmentSpec
    from fabricgym._domain.otel import OtelRun
    from fabricgym._domain.workloads.registry import WorkloadDefinition


def validate_l3_addressing(deployed, workload_def, workload: str) -> None:  # noqa: ANN001
    """Refuse to launch an IP-based workload against an L2-only topology.

    Every WorkloadDefinition declares ``requires_l3_addressing``; the default
    is True so IP-based runners (traffic/connectivity) gate
    automatically. Runners that own chassis addressing at runtime (e.g. a
    chassis-driven traffic generator) opt out by setting it False.

    An unmanaged interface omits ip/prefix_len entirely (None); has_l3() is
    the single check. source: none platforms write no interface L3 at all.
    """
    if not workload_def.requires_l3_addressing:
        return
    missing_l3 = [
        f"{n.name}:{iface.name}"
        for n in deployed.nodes
        for iface in n.interfaces
        if not iface.has_l3()
    ]
    if missing_l3:
        raise typer.BadParameter(
            f"Workload '{workload}' requires L3 addressing, but the "
            f"deployed topology has {len(missing_l3)} interface(s) without "
            f"an IP/prefix (first few: {missing_l3[:5]}). "
            "This usually means the platform is `addressing.source: none` "
            "(L2-only). Either pick a workload that doesn't need IPs "
            "(e.g. a traffic generator that owns its own addressing) or "
            "rebuild against a `source: allocate`/"
            "`source: adopt` platform."
        )


def _topology_hierarchy(topology: str | Path | DeployedTopology) -> Hierarchy:
    """The hierarchy a run's topology file belongs to.

    A path outside every lab dir uses the library when no labs are configured
    and the only lab when there is one; with several it is an error, since
    `run` has no --lab-dir. A built-in topology (no file) is treated like a
    path outside every lab dir.
    """
    from fabricgym._cli.fabric import _paths, console
    from fabricgym._config.fabric_paths import LabDirError
    from fabricgym._domain.fabric.deployed import DeployedTopology

    paths = _paths()
    if isinstance(topology, (str, Path)):
        h = paths.hierarchy_of(Path(topology))
        if h is not None:
            return h
    try:
        return paths.write_target_without_input(None)
    except LabDirError:
        if isinstance(topology, DeployedTopology):
            # A built-in reaches here only with --credentials (impairments on it
            # are refused earlier); any --credentials, label or path, needs a lab.
            console.print(
                f"[bold red]✗ the built-in {topology.name} is in no lab, and several lab "
                f"dirs are configured, so this run cannot pick one to resolve --credentials "
                f"in. {topology.name} needs no credentials (its executor runs locally): drop "
                f"--credentials, or configure a single lab dir.[/bold red]"
            )
            raise typer.Exit(code=1) from None
        shown = topology
        console.print(
            f"[bold red]✗ {shown} is outside every lab dir and several are configured "
            f"(a run keeps its impairment ledger in its lab, and resolves credentials and "
            f"deploy inputs there); move it into a lab's fabric/ tree, or pass its "
            f"label.[/bold red]"
        )
        raise typer.Exit(code=1) from None


def run_needs_lab(
    *,
    impairments_file: Optional[Path],
    ignore_dangling: bool,
    cred_label: Optional[str],
    topo_kind: str,
) -> bool:
    """Whether a run must resolve its lab (docs/site/contributing/design/fabric-model.md).

    A run resolves its lab only when it needs one: its impairment ledger
    (declared impairments, or ignored dangling entries the run records), a
    credentials label, or deploy inputs for a bound topology. Every run, lab
    or not, still checks the fabric's ledger in every configured hierarchy.
    """
    return bool(impairments_file or ignore_dangling or cred_label or topo_kind == "bound")


def detect_topology_type(path: Path) -> str:
    """Detect the topology file type from its YAML content.

    Returns:
        "deployed" if file_kind == "deployed_topology"
        "bound" if file_kind == "bound_topology"
        "legacy" otherwise (a plain topology YAML with no file_kind)
    """
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        return "legacy"
    file_kind = data.get("file_kind")
    if file_kind == "deployed_topology":
        return "deployed"
    if file_kind == "bound_topology":
        return "bound"
    return "legacy"


def _refuse(console: Console, exc: Exception) -> typer.Exit:
    """Print a refusal and return the exit to raise (the text may hold brackets)."""
    from rich.markup import escape

    console.print(f"[bold red]✗ {escape(str(exc))}[/bold red]")
    return typer.Exit(code=1)


def impairments_before_deploy(
    impairments_file: Optional[Path],
    *,
    ledger: Optional[Ledger],
    ignore_dangling: bool,
    workload_def: WorkloadDefinition,
    console: Console,
    preflight_ledgers: Sequence[Ledger] = (),
) -> tuple[list[LedgerEntry], list[ImpairmentSpec]]:
    """Refuse the run before anything deploys: dangling entries, or a bad declaration.

    The ledger check runs on every run, with or without ``--impairments``: an
    entry an earlier run left applied blocks the fabric unless ignored. It
    reads ``ledger`` (where this run writes; None when the run resolved no
    lab) plus ``preflight_ledgers`` (the fabric's ledger in every configured
    hierarchy), so an entry a ``trials.run()`` left in another hierarchy
    blocks too, and a run with no lab still sees every lab's entries. The
    declarations get every check that needs no deployed topology, so a
    mistyped kind never deploys; the target checks run after the deploy.
    Returns the ignored dangling entries and the parsed declarations.
    """
    from fabricgym._application.impairments.ledger import LedgerCorruptError
    from fabricgym._application.impairments.session import DanglingImpairments, preflight
    from fabricgym._application.impairments.validation import (
        ImpairmentValidationError,
        validate_impairments,
    )
    from fabricgym._domain.impairments.registry import default_registry as impairment_registry
    from fabricgym._domain.impairments.spec import load_impairments_file

    try:
        ignored = preflight(
            [*([ledger] if ledger else []), *preflight_ledgers], ignore=ignore_dangling
        )
        specs = load_impairments_file(impairments_file) if impairments_file else []
        if specs:
            impairment_registry.discover_plugins()
            validate_impairments(
                specs,
                topology=None,
                registry=impairment_registry,
                event_fidelity=workload_def.event_fidelity,
                callback_run=False,
                workload_name=workload_def.name,
            )
    except (DanglingImpairments, LedgerCorruptError, ImpairmentValidationError, ValueError) as exc:
        raise _refuse(console, exc) from None
    return ignored, specs


def impairment_session(
    specs: list[ImpairmentSpec],
    *,
    ignored_dangling: list[LedgerEntry],
    ignore_dangling: bool,
    deployed: DeployedTopology,
    ledger: Optional[Ledger],
    run_id: str,
    workload_def: WorkloadDefinition,
    credential_store: Optional[CredentialStore],
    console: Console,
    otel: Optional[OtelRun],
) -> ImpairmentSession:
    """This run's session, with the full checks against the deployed topology done.

    The ledger was already checked before the deploy
    (``impairments_before_deploy``); its result is carried over rather than
    read again, so what was ignored is exactly what the manifest records.
    ``check_targets`` is read-only and runs before the workload starts.
    ``ledger`` is None when the run resolved no lab, which only a run with
    nothing to record does.
    """
    from fabricgym._application.impairments.session import ImpairmentSession
    from fabricgym._application.impairments.validation import ImpairmentValidationError

    if ledger is None:
        assert not specs and not ignored_dangling, (
            "internal: a session with impairments needs a lab's ledger"
        )
    session = ImpairmentSession(
        specs,
        topology=deployed,
        ledger=ledger,
        run_id=run_id,
        event_fidelity=workload_def.event_fidelity,
        callback_run=False,
        credential_store=credential_store,
        ignore_dangling=ignore_dangling,
        workload_name=workload_def.name,
        otel=otel,
    )
    session.ignored_dangling = ignored_dangling  # what preflight() would set
    try:
        session.validate()
        session.check_targets()
    except ImpairmentValidationError as exc:
        raise _refuse(console, exc) from None
    return session


def last_deployed_path() -> Path:
    """The just-deployed topology saved for partial-failure cleanup, in the bootstrap directory."""
    from fabricgym._config.installation.api import current

    return current().bootstrap_dir / "last-deployed.yaml"


def default_report_dir(results_root: Path, run_id: str) -> Path:
    """Where a run's generated report goes: ``reports/<run>`` in the results root."""
    from fabricgym.reporting import run_reports_dir

    return run_reports_dir(results_root, run_id)


def report_target(results_root: Path, run_id: str, output_dir: Path | None) -> Path:
    """``--output-dir`` if given, else the run's ``reports/<run>`` in the results root."""
    return output_dir or default_report_dir(results_root, run_id)


def _log_invocation() -> None:
    """Record the exact CLI invocation at the top of the run log.

    A finished log must be self-describing: reconstructing flags after the
    fact from trial artifacts is error-prone, and some (e.g. --credentials)
    leave no artifact at all.
    """
    from fabricgym._utils.logging import get_logger

    get_logger(__name__).info("cli_invocation", argv=shlex.join(sys.argv))


def execute_workload(  # noqa: C901, PLR0912, PLR0913, PLR0915
    *,
    console: Console,
    topology: Optional[Path | DeployedTopology],
    workload: str,
    message_sizes: str,
    repetitions: int,
    tags: str,
    fresh_telemetry: bool,
    cicd: bool,
    destroy: bool = False,
    generate_report: bool,
    report: Optional[str] = None,  # report id override for --generate-report
    adaptive_sampling: bool,
    cv_threshold: float,
    max_repetitions: int,
    output_dir: Optional[Path],
    save_process_logs: bool,
    quiet: bool,
    verbose: bool,
    progress: str = "auto",
    credentials: Optional[str] = None,  # CLI override label for credential store
    ssh_host: Optional[str] = None,  # CLI override for the bound's ssh_host (deploy target)
    measured_bandwidth_gbps: Optional[float] = None,  # CLI override for the
    # per-link bandwidth denominator used in bandwidth_utilization_pct.
    # Plugin params (every workload) arrive packed under their qualified name;
    # merged into ``Workload.extra`` below.
    extra: Optional[dict[str, dict[str, Any]]] = None,
    impairments_file: Optional[Path] = None,  # --impairments
    ignore_dangling_impairments: bool = False,  # --ignore-dangling-impairments
    workload_owns_sizes: bool = False,  # the workload hides the shared --message-sizes
) -> None:
    """Execute a workload run with the given parameters.

    Routes topology loading through the fabric abstraction layer:
    - DeployedTopology YAML -> load directly
    - BoundTopology YAML -> deploy via PlatformDeployer, then run
    - Legacy YAML -> error with guidance
    """
    # Lazy imports — only pay the cost when actually running an experiment
    from fabricgym._application.orchestrator import ResultsRepository, RunOrchestrator
    from fabricgym._domain.run import RUN_ID_FORMAT, Run
    from fabricgym._domain.run import descriptive_name as make_descriptive_name
    from fabricgym._domain.telemetry import TelemetryConfig
    from fabricgym._domain.workload import Workload
    from fabricgym._domain.workloads.registry import default_registry
    from fabricgym._domain.workloads.runtime import RuntimeContext, ignore_cancel_hook
    from fabricgym._infrastructure.storage.filesystem import FileSystemRepository
    from fabricgym._infrastructure.telemetry.factory import create_telemetry_manager
    from fabricgym._utils.logging import configure_logging

    # Ensure built-in and third-party workloads are discovered (entry points).
    # `fabricgym run` already calls this via cli/run.py, but execute_workload()
    # is also invoked directly from tests and may be called after run_trials()
    # registers additional workloads. discover_plugins() is idempotent.
    default_registry.discover_plugins()
    try:
        default_registry.get(workload)
    except (KeyError, ValueError) as exc:
        raise typer.BadParameter(f"Unknown workload '{workload}': {exc}") from exc

    # Which report to render is configuration, not code: `--report` overrides
    # `reporting.default_report` from config/fabricgym.yaml, and both are
    # report *ids* resolved through the `fabricgym.reports` entry-point group.
    # Nothing here imports a report module, so an installed package's report
    # can be named in either place.
    #
    # Resolved *before* the workload runs, and loudly. An unresolvable id is a
    # configuration error; discovering it afterwards would either waste the
    # run or -- worse -- quietly produce no report at all, which is the silent
    # fallback this repo forbids. `UnknownReportError` names every registered
    # id, the same help the CLI gives for an unknown one.
    report_definition = None
    if generate_report:
        from fabricgym._config.settings import get_settings
        from fabricgym._reporting.discovery import load_report, report_ids
        from fabricgym._reporting.report import UnknownReportError

        wanted = report or get_settings().reporting.default_report
        if wanted is None:
            # Core ships no default report: which one suits a run depends on
            # what is installed, so there is nothing to fall back to.
            installed = ", ".join(sorted(report_ids()))
            raise typer.BadParameter(
                "No report to generate: pass --report <id> or set "
                f"reporting.default_report. Installed reports: {installed}."
            )
        try:
            report_definition = load_report(wanted)
        except UnknownReportError as exc:
            raise typer.BadParameter(str(exc)) from exc

    # Configure logging based on verbosity level
    if quiet:
        log_level = "ERROR"
    elif verbose:
        log_level = "DEBUG"
    else:
        log_level = "INFO"
    configure_logging(level=log_level, json_output=False)
    _log_invocation()

    from fabricgym._version import __version__

    console.print(f"\n[bold cyan]FabricGym v{__version__}[/bold cyan]")

    # Auto-detect CI environment
    ci_detected = os.getenv("CI", "").lower() in ("true", "1", "yes")
    effective_cicd = cicd or ci_detected

    if ci_detected and not cicd:
        console.print("[dim]CI environment detected (CI env var set)[/dim]")

    # There is no first-run wizard here: the startup check refuses every command
    # without an installation, and `fabricgym setup` writes the local settings.
    from fabricgym._config.settings import get_settings

    settings = get_settings()

    # Warn if config is outdated (skip in CI/CD)
    if not effective_cicd and settings.needs_upgrade():
        version_info = settings.get_version_info()
        console.print(
            f"\n[yellow]⚠ Your config is outdated (v{version_info['current']} → v{version_info['latest']} available)[/yellow]"
        )
        console.print("[dim]Run [cyan]fabricgym config upgrade[/cyan] to add new settings.[/dim]\n")

    # Set once this run has deployed a topology, so `--destroy` tears it down
    # however the run ends; `run_ok` says whether a teardown failure is the
    # run's only error.
    deployer = None
    deployed_here: DeployedTopology | None = None
    deploy_hint = ""
    run_ok = False
    try:
        # Apply config defaults if CLI flags not explicitly set
        if message_sizes == "256":  # Typer default
            default_sizes = settings.workload_defaults.message_sizes_mb
            message_sizes = ",".join(str(int(x)) for x in default_sizes)
            if default_sizes != [256.0]:  # Only show if non-default
                console.print(f"[dim]Using config default message sizes: {message_sizes} MB[/dim]")

        if repetitions == 1 and settings.workload_defaults.repetitions != 1:
            repetitions = settings.workload_defaults.repetitions
            console.print(f"[dim]Using config default repetitions: {repetitions}[/dim]")

        # Apply config quiet setting if --quiet not explicitly passed on CLI
        if not quiet and settings.workload_defaults.quiet:
            quiet = True
            configure_logging(level="ERROR", json_output=False)
            console.print("[dim]Using config default quiet mode[/dim]")

        # Apply config progress setting only when the CLI default (auto)
        # is in effect — an explicit CLI value always wins.
        if progress == "auto" and settings.workload_defaults.progress != "auto":
            progress = settings.workload_defaults.progress

        # Workload progress subsystem (silent for plugins that don't opt in).
        renderer = select_renderer(
            mode=progress,
            quiet=quiet,
            isatty=sys.stderr.isatty(),
        )
        progress_broker = ProgressBroker(renderer)

        # Parse message sizes
        msg_sizes = [float(x.strip()) for x in message_sizes.split(",")]

        # Parse tags (key=value,key2=value2)
        tags_dict: dict[str, Any] = {}
        if tags:
            for tag_pair in tags.split(","):
                if "=" in tag_pair:
                    key, value = tag_pair.split("=", 1)
                    key = key.strip()
                    value = value.strip()
                    if value.lower() in ("true", "false"):
                        tags_dict[key] = value.lower() == "true"
                    else:
                        try:
                            tags_dict[key] = float(value)
                        except ValueError:
                            tags_dict[key] = value

        # Auto-add workload-specific tags
        tags_dict["workload"] = workload

        # Build workload_params (rendered into the manifest's "workload" block)
        workload_params: dict[str, Any] = {}

        if workload == "traffic":
            traffic_params = (extra or {}).get("fabricgym.traffic", {})
            tags_dict["traffic_pattern"] = traffic_params.get("pattern") or "pairs"

        # Topology is always required
        if topology is None:
            console.print("[bold red]✗ Error: --topology is required[/bold red]")
            raise typer.Exit(code=1)

        from fabricgym._domain.fabric.bound import BoundTopology
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        if isinstance(topology, DeployedTopology):  # a built-in (localhost)
            if impairments_file or ignore_dangling_impairments:
                console.print(
                    "[bold red]✗ impairments need a topology in a lab; localhost is for smoke "
                    "runs[/bold red]"
                )
                raise typer.Exit(code=1)
            topo_kind = "deployed"
            deployed = topology
            console.print(f"Using built-in topology: [cyan]{topology.name}[/cyan]")
        else:
            topo_kind = detect_topology_type(topology)
            console.print(f"Loading topology: [cyan]{topology}[/cyan] (type: {topo_kind})")

        if destroy and topo_kind != "bound":
            console.print(
                "[bold red]✗ --destroy can only be used with bound topologies[/bold red]\n"
                "  For deployed topologies, use: bin/fabricgym fabric cleanup -t <file>"
            )
            raise typer.Exit(code=1)

        # Resolve cred_label up-front so the bound→deploy path can thread it
        # into the deployer (physical platform requires a store at deploy time).
        # CLI override beats the embedded label on either bound or deployed YAML.
        embedded_cred_label: str | None = None
        if topo_kind == "deployed":
            if not isinstance(topology, DeployedTopology):
                deployed = DeployedTopology.load_yaml(topology)
            if deployed.state != DeploymentState.DEPLOYED:
                if deployed.state == DeploymentState.DESTROYED:
                    destroyed_at = deployed.destroyed_at or "unknown time"
                    console.print(
                        f"[bold red]✗ Topology was destroyed at {destroyed_at}[/bold red]\n"
                        "  Re-deploy from a bound topology to create a new one."
                    )
                else:
                    console.print(
                        f"[bold red]✗ Topology is in '{deployed.state.value}' state[/bold red]\n"
                        "  Only deployed topologies can be used for workloads."
                    )
                raise typer.Exit(code=1)
            embedded_cred_label = deployed.credentials
        elif topo_kind == "bound" and not isinstance(topology, DeployedTopology):
            bound = BoundTopology.load_yaml(topology)
            embedded_cred_label = bound.credentials
        else:
            console.print(
                f"[bold red]✗ Unsupported topology type: {topo_kind}[/bold red]\n"
                "  Use 'fabricgym fabric build' to create a BoundTopology YAML."
            )
            raise typer.Exit(code=1)

        # A run resolves its lab only when it needs one: impairments (or ignored
        # dangling entries) record in the lab's ledger, and a credentials label
        # or a bound topology's deploy inputs resolve there
        # (docs/site/contributing/design/fabric-model.md). Before anything deploys, every run
        # checks the fabric's ledger in every hierarchy, lab or not
        # (docs/site/contributing/design/impairments.md#ledger). The ledger is keyed by the topology
        # name, which a deploy keeps (the deployed name is the bound's).
        from fabricgym._application.impairments.ledger import Ledger
        from fabricgym._application.impairments.recovery import fabric_ledgers
        from fabricgym._cli.fabric import _paths

        workload_def = default_registry.get(workload)
        fabric_name = deployed.name if topo_kind == "deployed" else bound.name

        # The workload's own can-it-run-at-all check (missing vendor packages,
        # say), before anything deploys: runner_factory is only called after.
        if workload_def.preflight is not None:
            from fabricgym._application.exceptions import WorkloadError

            try:
                workload_def.preflight()
            except WorkloadError as exc:
                raise _refuse(console, exc) from None

        # A CLI run always has telemetry, so a run that would record nothing, or
        # whose topology predates telemetry declarations, is refused here: before
        # anything deploys. The orchestrator checks again for API callers.
        from fabricgym._domain.telemetry_expectations import TelemetryRefused, expectations_for

        try:
            expectations_for(
                deployed.nodes if topo_kind == "deployed" else bound.nodes,
                workload_def.telemetry,
            )
        except TelemetryRefused as exc:
            raise _refuse(console, exc) from None
        # CLI override beats embedded label.
        cred_label = credentials or embedded_cred_label
        needs_lab = run_needs_lab(
            impairments_file=impairments_file,
            ignore_dangling=ignore_dangling_impairments,
            cred_label=cred_label,
            topo_kind=topo_kind,
        )
        topo_h = _topology_hierarchy(topology) if needs_lab else None
        ledger = Ledger(topo_h.fabric_dir, fabric_name) if topo_h is not None else None
        ignored_dangling, impairment_specs = impairments_before_deploy(
            impairments_file,
            ledger=ledger,
            # Preflight reads every hierarchy's ledger for this fabric; the
            # write stays in topo_h. trials.run() may have written elsewhere.
            preflight_ledgers=fabric_ledgers(_paths(), fabric_name),
            ignore_dangling=ignore_dangling_impairments,
            workload_def=workload_def,
            console=console,
        )

        cred_store = None
        if cred_label:
            from fabricgym._cli.fabric import _resolve_in_scope
            from fabricgym._domain.fabric.credentials import CredentialStore

            assert topo_h is not None  # needs_lab
            cred_path = _resolve_in_scope(cred_label, "credentials", "credentials", topo_h)
            cred_store = CredentialStore.load_yaml(cred_path)
            if credentials and embedded_cred_label and credentials != embedded_cred_label:
                console.print(
                    f"[dim]cred_store_override: embedded={embedded_cred_label}, cli={credentials}[/dim]"
                )

        # Now perform the deploy step (bound) with cred_store available, so
        # physical-platform deploys don't fail at _load_deployer.
        if topo_kind == "bound":
            from fabricgym._cli.fabric import _scoped_dirs, _validate_deploy_inputs

            assert topo_h is not None  # needs_lab
            deploy_ssh_host = ssh_host or bound.ssh_host
            _validate_deploy_inputs(bound, deploy_ssh_host, _scoped_dirs(topo_h))
            deployer = _load_deployer(
                bound.platform,
                credential_store=cred_store,
                ssh_host=deploy_ssh_host,
                read_dirs=_scoped_dirs(topo_h),
            )
            try:
                deployed = deployer.deploy(bound)
            except Exception as exc:
                from fabricgym._cli.fabric import _deploy_failure_hint

                # Printed by the run's error handler below, after the error.
                deploy_hint = _deploy_failure_hint(exc, bound.platform, _scoped_dirs(topo_h))
                raise
            deployed_here = deployed
            # Save immediately for partial-failure cleanup
            fallback_path = last_deployed_path()
            fallback_path.parent.mkdir(parents=True, exist_ok=True)
            deployed.save_yaml(fallback_path)
            from fabricgym._validation.topology_lint import TopologyLinter

            TopologyLinter().fix_modeline(fallback_path, "deployed_topology")
            console.print(f"  [dim]Deploy snapshot: {fallback_path}[/dim]")
            # Measure bandwidth via iperf3 only if the user hasn't supplied
            # an explicit value — the CLI override always wins (see below).
            if measured_bandwidth_gbps is None:
                bw = measure_bandwidth(deployed, credential_store=cred_store)
                if bw is not None:
                    deployed = deployed.model_copy(update={"measured_bandwidth_gbps": bw})
                    console.print(f"  Bandwidth: [yellow]{bw:.1f} Gbps[/yellow]")

        # Unified override path. Applies to both the bound→deploy branch
        # (overriding any iperf3 measurement) and the pre-deployed branch
        # (where the deployed YAML on disk may carry None — e.g. a hardware
        # traffic generator against an AresONE chassis has no SSH-iperf3 path,
        # so the field stays None and bandwidth_utilization_pct can't be
        # computed without this).
        if measured_bandwidth_gbps is not None:
            deployed = deployed.model_copy(
                update={"measured_bandwidth_gbps": measured_bandwidth_gbps}
            )
            console.print(
                f"  Bandwidth: [yellow]{measured_bandwidth_gbps:.1f} Gbps[/yellow] "
                "[dim](from --measured-bandwidth-gbps)[/dim]"
            )

        console.print(f"  Platform: [yellow]{deployed.platform}[/yellow]")
        console.print(f"  Hosts: [yellow]{len(deployed.hosts())}[/yellow]\n")

        # Validation gate: if any executor has credential_ref but no store was loaded, fail clearly.
        if cred_store is None:
            for n in deployed.nodes:
                if n.executor.credential_ref:
                    raise typer.BadParameter(
                        f"deployed topology has executor.credential_ref='{n.executor.credential_ref}' "
                        f"on node '{n.name}' but no top-level credentials label; pass --credentials <label> "
                        "or re-deploy."
                    )

        # Create workload. `kind` is the registered short name; runners read
        # plugin-specific params (iperf3 duration, traffic pattern, ...) from
        # ``Workload.extra[qualified_name]``. Built-ins follow the same plugin
        # pattern as third-party workloads.
        extra_params: dict[str, Any] = {}
        if extra:
            extra_params.update(extra)

        workload_obj = Workload(
            kind=workload,
            message_sizes_mb=msg_sizes,
            repetitions=repetitions,
            adaptive_sampling=adaptive_sampling,
            cv_threshold=cv_threshold,
            max_repetitions=max_repetitions,
            extra=extra_params,
        )

        # Auto-generate descriptive name. A workload that owns its sizes never
        # sees the shared --message-sizes value (only its 256 MB default), so
        # its name starts without sizes and the orchestrator appends the ones
        # it actually swept when the results are saved.
        topo_name = deployed.name.replace("_", "-")
        descriptive_name = make_descriptive_name(
            f"{topo_name}_{workload}", [] if workload_owns_sizes else msg_sizes
        )

        tags_dict["descriptive_name"] = descriptive_name

        console.print(f"Run: [cyan]{descriptive_name}[/cyan]")
        if tags_dict:
            console.print(f"Tags: [yellow]{tags_dict}[/yellow]")
        console.print()

        # A CLI run always has telemetry: no result is worth having without it.
        telemetry_config = TelemetryConfig(enabled=True, fresh_start=fresh_telemetry)

        # Pre-generate the run_id so the per-run artifacts path is known
        # before runner_factory is called. Run.id's default_factory
        # uses the same format; setting id=run_id explicitly keeps them
        # synchronized.
        run_id = datetime.now().astimezone().strftime(RUN_ID_FORMAT)

        # Storage first — it owns the results root resolution (env vars, defaults).
        storage = FileSystemRepository()

        # RunScope owns the per-run directory lifecycle. If the body raises
        # before manifest.json is written, an empty <run_id>/ is rmdir'd and
        # a non-empty one is moved to results/debug/<run_id>/ for triage.
        with storage.manager.run_scope(run_id=run_id) as scope:
            # run_scope claims the directory and may have advanced past a
            # second another run already owns, so take the granted id back
            # — Run.id below must name the directory we own.
            run_id = scope.run_dir.name

            # Validate before mkdir so a validation failure leaves the scope
            # empty and gets cleanly rmdir'd, not routed to results/debug/.
            validate_l3_addressing(deployed, workload_def, workload)

            # Per-run OTLP collector, always on for CLI runs
            # (docs/site/contributing/design/otel-collection.md#lifecycle). Constructing it
            # validates sink config and credentials before any workload code, and
            # before the mkdirs below so a bad config leaves the scope empty.
            # Built ahead of the impairment session, which emits its firings
            # through it; construction writes nothing, so a refused run below
            # still leaves the scope empty.
            from fabricgym._config.settings import get_settings
            from fabricgym._infrastructure.telemetry.otel import OtelCollection

            otel = OtelCollection(
                run_dir=scope.run_dir,
                run_id=run_id,
                settings=get_settings().telemetry.otel,
                credential_store=cred_store,
            )

            # The impairment checks that need the deployed topology, and the
            # read-only live target checks: after any auto-deploy, before the
            # workload, and before the mkdirs below for the same reason.
            impairments = impairment_session(
                impairment_specs,
                ignored_dangling=ignored_dangling,
                ignore_dangling=ignore_dangling_impairments,
                deployed=deployed,
                ledger=ledger,
                run_id=run_id,
                workload_def=workload_def,
                credential_store=cred_store,
                console=console,
                otel=otel,
            )
            impairments.set_run_dir(scope.run_dir)
            # Nothing declared and nothing ignored: the run is exactly what it
            # was before impairments existed (no session, no tee, no record).
            impairments_active = impairments.active

            artifacts_dir = scope.run_dir / "artifacts"
            artifacts_dir.mkdir(parents=True, exist_ok=True)

            # Plugin-private namespace under <run_dir>/plugins/<qualified_name>/.
            # The CLI owns the path so the plugin can't drift from its
            # declared qualified_name; the plugin only needs to write into
            # this pre-created directory. Removed after the run if empty.
            plugin_dir = scope.run_dir / "plugins" / workload_def.qualified_name
            plugin_dir.mkdir(parents=True, exist_ok=True)

            # Create components. Every WorkloadDefinition.runner_factory accepts
            # a single RuntimeContext, so the CLI dispatches generically via the
            # registry and any registered third-party plugin works without
            # changes here.
            ctx = RuntimeContext(
                credential_store=cred_store,
                save_process_logs=save_process_logs,
                artifacts_dir=artifacts_dir,
                plugin_dir=plugin_dir,
                progress=(
                    impairments.events.tee(progress_broker.emit)
                    if impairments_active
                    else progress_broker.emit
                ),
                otel=otel,
                run_id=run_id,
                # A failed firing stops the workload early, through the hook
                # the runner registers (docs/site/contributing/design/impairments.md#failures).
                on_cancel=(
                    impairments.add_cancel_hook if impairments_active else ignore_cancel_hook
                ),
            )
            workload_runner: Any = workload_def.runner_factory(ctx)

            telemetry_manager = None
            if telemetry_config and telemetry_config.enabled:
                telemetry_manager = create_telemetry_manager(run_marker=scope.marker_path)

            orchestrator = RunOrchestrator(
                workload_runner=workload_runner,
                telemetry=telemetry_manager,
                storage=cast(ResultsRepository, storage),
                credential_store=cred_store,
                progress_broker=progress_broker,
                otel=otel,
                impairments=impairments if impairments_active else None,
            )

            source = None
            if not isinstance(topology, DeployedTopology):
                from fabricgym._application.topology_source import topology_source

                source = topology_source(topology, _paths(), deployed.deployed_at)

            run = Run(
                id=run_id,
                name=descriptive_name,
                topology=deployed,
                topology_source=source,
                workload=workload_obj,
                telemetry=telemetry_config,
                tags=tags_dict,
                workload_params=workload_params,
                name_sizes_from_results=workload_owns_sizes,
            )

            result = orchestrator.execute(run, console=console)

            # Plugins that produce no side-artifacts leave artifacts/ empty;
            # remove it so the run dir doesn't carry a meaningless subdir.
            try:
                if artifacts_dir.exists() and not any(artifacts_dir.iterdir()):
                    artifacts_dir.rmdir()
            except OSError:
                # Concurrent writer or unusual filesystem state — leave it.
                pass

            # Same cleanup for the plugin-private directory + its parent.
            # Most plugins won't write here (only those with provenance /
            # debug payloads to dump), so empty rmdir is the common path.
            try:
                if plugin_dir.exists() and not any(plugin_dir.iterdir()):
                    plugin_dir.rmdir()
                plugins_parent = plugin_dir.parent
                if plugins_parent.exists() and not any(plugins_parent.iterdir()):
                    plugins_parent.rmdir()
            except OSError:
                pass

        console.print("\n[bold green]✓ Run completed![/bold green]")
        console.print(f"  Run ID: [cyan]{result.run_id}[/cyan]")

        # For multi-size sweeps, render JCT / Throughput as a min–max range
        # across message sizes — the scalar `result.metrics.jct_seconds` is
        # the cross-sample mean and is misleading once sizes span an order
        # of magnitude (matches `fabricgym results list / show` behaviour).
        from fabricgym._cli.results import _format_metrics_for_summary

        jct_str, tput_str = _format_metrics_for_summary(
            result.metrics.sweep_results or [],
            result.metrics.jct_seconds,
            result.metrics.throughput_gbps,
        )
        console.print(f"  JCT: [yellow]{jct_str}s[/yellow]")
        if tput_str != "-":
            console.print(f"  Bandwidth: [yellow]{tput_str} GB/s[/yellow]")

        if isinstance(result.artifacts, dict) and "process_logs" in result.artifacts:
            logs_path = storage.manager.runs_dir / result.run_id / "logs"
            console.print(f"  Process logs: [dim]{logs_path}[/dim]")

        if result.metrics.sweep_results and len(result.metrics.sweep_results) > 1:
            console.print(
                f"\n[dim]Sweep completed with {len(result.metrics.sweep_results)} message sizes[/dim]"
            )
            console.print(
                "[dim]Use 'bin/fabricgym results show' for per-message-size details[/dim]"
            )

        # A failed telemetry export never reaches here: the orchestrator raises
        # TelemetryError (reason + recovery command), and the handler below
        # prints it and exits 1.

        # Generate report if requested. `report_definition` was resolved and
        # validated before the run started.
        if report_definition is not None:
            from fabricgym._reporting.generate import ReportRefused, generate
            from fabricgym._reporting.resolve import StoredRun

            report_output = report_target(storage.manager.results_root, result.run_id, output_dir)
            manifest_path = storage.manager.runs_dir / result.run_id / "manifest.json"

            if not manifest_path.exists():
                console.print("[yellow]Could not generate report: manifest not found[/yellow]")
            else:
                console.print(f"\n[dim]Generating report to {report_output}...[/dim]")
                # The run *directory* is what the report reads, not the
                # manifest dict: every artifact path (timeseries.parquet
                # included) resolves against it, and a report handed only a
                # manifest would silently collapse every table that depends
                # on telemetry.
                #
                # A refusal is reported, not raised past here: the workload
                # ran and its results are stored, so a report that does not
                # apply to this run must not read as the run having failed.
                # The run's acceptance verdict is inside the report itself.
                try:
                    report_path = generate(
                        report_definition,
                        [StoredRun.from_dir(manifest_path.parent)],
                        output_dir=report_output,
                    ).html_path
                except ReportRefused as refused:
                    console.print(
                        f"[yellow]No report: {report_definition.id} does not apply "
                        "to this run[/yellow]"
                    )
                    for reason in refused.refusals:
                        console.print(f"  [yellow]![/yellow] {reason}")
                else:
                    console.print(f"[dim]Report: {report_path}[/dim]")

        run_ok = True

    except typer.Exit as e:
        run_ok = e.exit_code == 0
        raise
    except typer.BadParameter:
        # Let typer print its structured usage error and exit code — our
        # generic handler below would otherwise flatten it to a plain string
        # and drop the parameter-name/options hints.
        raise
    except Exception as e:
        # soft_wrap: no hard line breaks, so a command or URL in the message
        # (a halt's recovery steps) survives copy and paste.
        console.print(f"\n[bold red]✗ Run failed:[/bold red] {e}", soft_wrap=True)
        if deploy_hint:
            console.print(f"[yellow]{deploy_hint}[/yellow]")
        raise typer.Exit(code=1) from None
    finally:
        # `--destroy` tears down what this run deployed, whether it succeeded,
        # failed, exited or was interrupted.
        if destroy and deployer is not None and deployed_here is not None:
            _destroy_deployed(console, deployer, deployed_here, run_ok=run_ok)


def _destroy_deployed(
    console: Console, deployer: Any, deployed: DeployedTopology, *, run_ok: bool
) -> None:
    """Tear down the topology a `run --destroy` deployed.

    A teardown failure is reported with the file and command that finish the
    job. It fails a run that otherwise succeeded; after a failed run, the
    run's own error and exit code stand.
    """
    console.print("\n[dim]Destroying topology...[/dim]")
    snapshot = last_deployed_path()
    try:
        deployer.destroy(
            deployed,
            reason="run_destroy_flag",
            topology_path=snapshot if snapshot.exists() else None,
        )
    except Exception as e:  # noqa: BLE001 - reported, then the run's outcome decides
        console.print(
            f"[bold red]✗ Teardown failed:[/bold red] {e}\n"
            f"  The topology is still deployed: {snapshot}\n"
            f"  Tear it down with: fabricgym cleanup fabric -t {snapshot}"
        )
        if run_ok:
            raise typer.Exit(code=1) from None
        return
    console.print("[green]✓ Topology destroyed[/green]")
