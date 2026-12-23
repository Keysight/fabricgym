"""Workload subcommands for 'fabricgym run'.

Generated from the WorkloadRegistry. Each registered workload becomes a typer
command with its own options plus the shared ones; its function's signature is
built from the workload's definition, which is how typer learns its options.
"""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, Optional

import typer
from rich.console import Console

from fabricgym._config.fabric_paths import FabricLabelAmbiguous, FabricPathsError
from fabricgym._domain.run import RUN_ID_FORMAT
from fabricgym._domain.workloads.registry import (
    _UNSET,
    ParamOverride,
    WorkloadDefinition,
    default_registry,
)

if TYPE_CHECKING:
    from fabricgym._domain.fabric.deployed import DeployedTopology

console = Console()

# Label shown in the help-table type column for bool toggle params.
# Change here and both _flag and _workload_params pick it up.
_BOOL_METAVAR = "FLAG"


class RunTopologyConflict(Exception):
    """`fabricgym run --topology X` matched both bound and deployed; bound has been
    modified since deployed was produced.
    """


@contextlib.contextmanager
def held_for_run(run_id: str) -> Iterator[None]:
    """Hold the installation while a top-level run lasts; refuse if another run holds it.

    A process a run started is part of that run and is not refused. See
    docs/site/contributing/design/installation.md#upgrade-during-run.
    """
    from fabricgym._config.installation import api
    from fabricgym._config.installation.locks import RunInProgressError

    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(api.held_for_run(api.current(), run_id))
        except RunInProgressError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(code=1) from None
        yield


def resolve_run_topology(label_or_path: str) -> Path | DeployedTopology:
    """Resolve a --topology argument for `fabricgym run`, considering both
    fabric/deployed/ and fabric/bound/.

    A bare label is resolved by uniqueness across the configured ``lab_dirs``
    and the library; a label found in two places raises
    ``FabricLabelAmbiguous``. A bound partner is looked up in the deployed
    file's own hierarchy. ``localhost`` is the built-in topology
    (docs/site/contributing/design/fabric-model.md#localhost), returned in memory.

    See docs/site/contributing/design/addressing.md#stale-pairs.
    """
    from fabricgym._config.fabric_paths import (
        FabricNameNotFound,
        check_reserved_names,
        load_fabric_paths,
        resolve_label,
    )
    from fabricgym._domain.fabric.builtin import LOCALHOST, localhost_topology

    paths = load_fabric_paths()
    if label_or_path == LOCALHOST:  # before the file check: a ./localhost never shadows it
        check_reserved_names(paths)
        return localhost_topology()

    p = Path(label_or_path)
    if p.is_file():
        return p
    deployed_path: Path | None
    try:
        deployed_path = resolve_label(paths, label_or_path, "deployed")
    except FabricNameNotFound:
        deployed_path = None

    bound_path: Path | None = None
    if deployed_path is not None:
        h = paths.hierarchy_of(deployed_path)
        candidate = (
            (h.fabric_dir if h else deployed_path.parent.parent) / "bound" / deployed_path.name
        )
        bound_path = candidate if candidate.is_file() else None
    else:
        try:
            bound_path = resolve_label(paths, label_or_path, "bound")
        except FabricNameNotFound:
            bound_path = None

    if deployed_path is not None and bound_path is not None:
        from fabricgym._domain.fabric.bound import BoundTopology
        from fabricgym._domain.fabric.deployed import DeployedTopology

        deployed = DeployedTopology.load_yaml(deployed_path)
        if deployed.bound_source_hash is None:
            import sys

            print(
                f"[warn] {deployed_path} has no bound_source_hash; using deployed.",
                file=sys.stderr,
            )
            return deployed_path
        bound = BoundTopology.load_yaml(bound_path)
        if deployed.bound_source_hash == bound.content_hash():
            return deployed_path
        # A deploy over an undestroyed one is refused (physical) or finds the lab already
        # there (containerlab), so the way out is a cleanup first.
        deployed_label = deployed_path.stem
        raise RunTopologyConflict(
            f"{bound_path} has been modified since {deployed_path} was produced. "
            f"Choose: (1) clean up the old deploy with `fabricgym cleanup fabric -t "
            f"{deployed_label}`, then deploy the new one with `fabricgym fabric deploy -t "
            f"{label_or_path} -o {deployed_label}`, or (2) pass an explicit --topology "
            f"<full-path> to disambiguate."
        )

    if deployed_path is not None:
        return deployed_path
    if bound_path is not None:
        return bound_path
    raise FileNotFoundError(f"could not resolve {label_or_path} as bound or deployed")


def _complete_topology(ctx, param, incomplete: str) -> list[str]:
    """Complete topology file paths from the installation's fabric hierarchies.

    Lists the spec, bound and deployed YAML of the library and every lab dir.
    Completion must never raise, so no installation (or any other failure)
    yields no candidates.
    """
    try:
        from fabricgym._config.fabric_paths import load_fabric_paths

        results: list[str] = []
        for h in load_fabric_paths().hierarchies:
            for kind in ("specs", "bound", "deployed"):
                for f in sorted((h.fabric_dir / kind).glob("*.yaml")):
                    name = str(f)
                    if not incomplete or name.startswith(incomplete):
                        results.append(name)
        return results
    except Exception:
        return []


def _map_workload_params(defn: WorkloadDefinition, params: dict) -> dict:
    """Map workload-specific params to execute_workload() keyword arguments.

    Every workload — built-ins and third-party plugins — routes its params
    through ``Workload.extra`` keyed by the plugin's qualified name. The
    runner reads them from there.
    """
    return {"extra": {defn.qualified_name: dict(params)}}


def _owns_message_sizes(defn: WorkloadDefinition) -> bool:
    """Whether the workload hides the shared --message-sizes because it takes its
    sizes from its own options (a plugin's own size flag, say); the run is then
    named from the sizes it actually swept, not the shared option's unused default."""
    override = defn.shared_overrides.get("message_sizes")
    return bool(override and override.hidden)


def _override_default(override: ParamOverride | None, default: Any) -> Any:
    """The override's replacement default, or `default` when it sets none."""
    if override is None or override.default is _UNSET:
        return default
    return override.default


_EMPTY = inspect.Parameter.empty


def _option(
    name: str, annotation: Any, *decls: str, default: Any = _EMPTY, **info: Any
) -> inspect.Parameter:
    """A keyword parameter typer reads as an option: ``name: Annotated[annotation, Option]``.

    No default makes the option required. The run options have never shown
    their defaults in the help (as click options built by hand, typer's help
    left them out), so typer, which shows them unless told not to, is told not to.
    """
    return inspect.Parameter(
        name,
        inspect.Parameter.KEYWORD_ONLY,
        default=default,
        annotation=Annotated[annotation, typer.Option(*decls, show_default=False, **info)],
    )


def _flag(name: str, *decls: str, help: str) -> inspect.Parameter:
    """A ``--flag`` boolean option with a consistent FLAG metavar.

    A boolean flag has no type to show, which would leave the help table's
    type column blank for it while int/str options fill theirs. FLAG keeps the
    column populated and visually consistent.
    """
    return _option(name, bool, *decls, default=False, help=help, metavar=_BOOL_METAVAR)


def _shared_params(defn: WorkloadDefinition) -> list[inspect.Parameter]:
    """The options every workload takes, respecting per-workload overrides."""
    overrides = defn.shared_overrides
    params = []

    topo_override = overrides.get("topology")
    if not (topo_override and topo_override.hidden):
        required = defn.requires_topology
        if topo_override and topo_override.required is not None:
            required = topo_override.required
        topo_default = _override_default(topo_override, None)
        params.append(
            _option(
                "topology",
                Optional[str],
                "-t",
                "--topology",
                # No default makes it required; an override's default satisfies it.
                default=_EMPTY if required and topo_default is None else topo_default,
                help="Bound or deployed topology label (resolved by uniqueness across lab_dirs and the library) or path",
            )
        )

    ms_override = overrides.get("message_sizes")
    if not (ms_override and ms_override.hidden):
        params.append(
            _option(
                "message_sizes",
                str,
                "-m",
                "--message-sizes",
                default=_override_default(ms_override, "256"),
                help="Comma-separated MB",
            )
        )

    params += [
        _option(
            "repetitions", int, "-r", "--repetitions", default=1,
            help="Repetitions per size",
        ),
        _option(
            "tags", str, "--tags", default="",
            help="Tags as key=value pairs (e.g., 'run=baseline,version=v2')",
        ),
        _flag(
            "fresh_telemetry", "--fresh-telemetry",
            help="Restart telemetry stack (clears metrics history)",
        ),
        _flag("cicd", "--cicd", help="CI/CD mode: fail if containers exist before/after"),
        _flag(
            "destroy", "--destroy",
            help="Destroy topology after experiment (only for bound topologies)",
        ),
        _flag(
            "generate_report", "--generate-report",
            help="Generate HTML report after experiment completes",
        ),
        _option(
            "report", Optional[str], "--report", default=None,
            help=(
                "Report id to render with --generate-report "
                "(default: reporting.default_report from config; required if unset)"
            ),
        ),
        _flag(
            "adaptive_sampling", "--adaptive-sampling",
            help="Enable adaptive sampling (stop when CV < threshold)",
        ),
        _option(
            "cv_threshold", float, "--cv-threshold", default=10.0,
            help="CV%% threshold for adaptive sampling",
        ),
        _option(
            "max_repetitions", int, "--max-repetitions", default=50,
            help="Max repetitions for adaptive sampling",
        ),
        _option(
            "output_dir", Optional[Path], "--output-dir", default=None,
            help="Output directory for report",
        ),
        _flag(
            "save_process_logs", "--save-process-logs",
            help="Save per-rank stdout/stderr to results directory",
        ),
        _option(
            "credentials", Optional[str], "--credentials", default=None,
            help="Credentials label (resolves against fabric/credentials/) or path; "
            "overrides the credentials embedded in the deployed topology",
        ),
        _option(
            "ssh_host", Optional[str], "--ssh-host", default=None,
            help="SSH target (user@host or host) for a platform whose deployer drives one "
            "host (such as nic-host), when --topology resolves to a bound topology; "
            "overrides the site's ssh_host",
        ),
        _option(
            "measured_bandwidth_gbps", Optional[float], "--measured-bandwidth-gbps", default=None,
            help="Per-link bandwidth in Gbps used as the denominator for "
            "bandwidth_utilization_pct. Overrides the iperf3-measured "
            "value at deploy time, and provides a value for topologies "
            "where the bandwidth probe can't run (e.g. a hardware traffic "
            "generator against an AresONE chassis: no SSH-iperf3 path "
            "exists, so this field stays None and utilization can't be "
            "computed).",
        ),
        _option(
            "impairments", Optional[Path], "--impairments", default=None,
            exists=True, dir_okay=False,
            help="YAML file of impairments (declared, timed fabric changes) to apply "
            "during the run; see https://keysight.github.io/fabricgym/guides/impairments.html.",
        ),
        _option(
            "ignore_dangling_impairments", bool, "--ignore-dangling-impairments", default=False,
            help="Run even though an earlier run left impairments applied on this "
            "fabric; the manifest records what was ignored.",
        ),
        _option(
            "progress", Literal["auto", "bar", "log", "off"], "--progress", default="auto",
            help=(
                "Progress display: auto (TTY→bar, pipe→log line), "
                "bar (force bar), log (force log line), off. "
                "-q/--quiet overrides to off."
            ),
        ),
        _flag("quiet", "-q", "--quiet", help="Quiet mode: suppress progress messages, show only errors"),
        _flag("verbose", "-v", "--verbose", help="Verbose output (show DEBUG logs)"),
    ]  # fmt: skip
    return params


SHARED_RUN_OPTIONS: frozenset[str] = frozenset(
    p.name
    for p in _shared_params(
        WorkloadDefinition(
            vendor="shared",
            name="options",
            description="",
            provides=[],
            params=[],
            runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
        )
    )
)
"""Names of the options every ``fabricgym run`` subcommand takes, as ``run``
builds them (its Python parameter names). A workload's smoke preset may use
these beside its own params. Derived from ``_shared_params`` so it cannot
drift."""


def _workload_params(defn: WorkloadDefinition) -> list[inspect.Parameter]:
    """The workload's own options, from its definition's params."""
    params = []
    for param in defn.params:
        dashed = param.name.replace("_", "-")
        info: dict[str, Any] = {"help": param.help}
        if param.default is not ...:
            info["default"] = param.default  # none makes the option required

        if param.type is bool:
            # A `--flag/--no-flag` toggle, so users don't type 'true'/'false'.
            # FLAG fills the help table's type column, which a toggle leaves blank.
            info["metavar"] = _BOOL_METAVAR
            params.append(_option(param.name, bool, f"--{dashed}/--no-{dashed}", **info))
            continue

        annotation: Any
        if param.choices:
            annotation = Literal[tuple(param.choices)]
        elif param.type in (int, float):
            annotation = param.type
        elif param.type is dict:
            # A dict-valued param takes a YAML file path on the CLI; the
            # callback loads and validates it, so the plugin still receives
            # a plain dict (matching the programmatic workload_params= path).
            # The annotation stays str: typer would convert a Path one's return value.
            annotation = str
            info.update(callback=_load_yaml_mapping, metavar="FILE")
        else:
            annotation = str
        params.append(_option(param.name, annotation, f"--{dashed}", **info))
    return params


def _load_yaml_mapping(value: Optional[str]) -> dict | None:
    """Callback for dict-valued WorkloadParams: load the given YAML file and
    require it to parse to a mapping.

    The file checks say what click's ``Path(exists=True, dir_okay=False)`` said.
    """
    if value is None:
        return None
    path = Path(value)
    if not path.exists():
        raise typer.BadParameter(f"File {value!r} does not exist.")
    if path.is_dir():
        raise typer.BadParameter(f"File {value!r} is a directory.")

    import yaml

    try:
        loaded = yaml.safe_load(path.read_text())
    except yaml.YAMLError as exc:
        raise typer.BadParameter(f"{value}: not valid YAML: {exc}") from exc
    if not isinstance(loaded, dict):
        raise typer.BadParameter(f"{value}: must contain a YAML mapping")
    return loaded


def _workload_command(defn: WorkloadDefinition) -> Callable[..., None]:
    """The command function for a workload: its own options, then the shared ones.

    typer reads a command's options from its signature, so the function's
    ``__signature__`` is built from the definition.
    """
    workload_param_names = {p.name for p in defn.params}

    def command(**kwargs: Any) -> None:
        from fabricgym._cli.run_execution import execute_workload

        workload_specific = {k: v for k, v in kwargs.items() if k in workload_param_names}
        shared = {k: v for k, v in kwargs.items() if k not in workload_param_names}
        extra_kwargs = _map_workload_params(defn, workload_specific)

        # The run's own id is chosen once its directory is claimed, after any deploy; the
        # lock is held from here, so it records when this command started, in that format.
        with held_for_run(datetime.now().astimezone().strftime(RUN_ID_FORMAT)):
            topology_label = shared.get("topology")
            topology_path: Path | DeployedTopology | None = None
            if topology_label is not None:
                try:
                    topology_path = resolve_run_topology(topology_label)
                except (RunTopologyConflict, FabricLabelAmbiguous) as exc:
                    console.print(f"[bold red]✗ {exc}[/bold red]")
                    raise typer.Exit(code=1) from None
                except (FileNotFoundError, FabricPathsError) as exc:
                    console.print(f"[bold red]✗ {exc}[/bold red]")
                    raise typer.Exit(code=1) from None

            execute_workload(
                console=console,
                workload=defn.name,
                topology=topology_path,
                message_sizes=shared.get("message_sizes", "256"),
                repetitions=shared.get("repetitions", 1),
                tags=shared.get("tags", ""),
                fresh_telemetry=shared.get("fresh_telemetry", False),
                cicd=shared.get("cicd", False),
                destroy=shared.get("destroy", False),
                generate_report=shared.get("generate_report", False),
                report=shared.get("report"),
                adaptive_sampling=shared.get("adaptive_sampling", False),
                cv_threshold=shared.get("cv_threshold", 10.0),
                max_repetitions=shared.get("max_repetitions", 50),
                output_dir=shared.get("output_dir"),
                save_process_logs=shared.get("save_process_logs", False),
                quiet=shared.get("quiet", False),
                verbose=shared.get("verbose", False),
                progress=shared.get("progress", "auto"),
                credentials=shared.get("credentials"),
                ssh_host=shared.get("ssh_host"),
                measured_bandwidth_gbps=shared.get("measured_bandwidth_gbps"),
                impairments_file=shared.get("impairments"),
                ignore_dangling_impairments=shared.get("ignore_dangling_impairments", False),
                workload_owns_sizes=_owns_message_sizes(defn),
                **extra_kwargs,
            )

    command.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [*_workload_params(defn), *_shared_params(defn)]
    )
    command.__doc__ = defn.description
    return command


def _failed_plugin_command(name: str, error: str) -> Callable[..., None]:
    """The command for a plugin whose entry point failed to load.

    Without this, the plugin's subcommand simply doesn't exist and users hit
    a baffling "No such command" instead of the actual load error, which
    only appears as a warning that scrolled past on stderr. It takes any
    arguments, so a run with the plugin's options still reaches the error.
    """

    def command(
        args: Annotated[Optional[list[str]], typer.Argument(hidden=True)] = None,
    ) -> None:
        typer.echo(f"Error: workload plugin '{name}' failed to load: {error}", err=True)
        raise typer.Exit(code=1)

    return command


_RUN_HELP = """
Run a workload benchmark. Each subcommand below is an independent, plugin-registered workload — pick one based on what you want to measure (see Commands for the live registry).

Every run takes [cyan]--topology[/cyan] (a bound or deployed fabric YAML) and emits a manifest under [cyan]results/[/cyan]. Inspect with [cyan]fabricgym results latest[/cyan]; render the HTML report with [cyan]fabricgym results generate <report-id> --id <run-id>[/cyan].
"""


def run_callback(ctx: typer.Context) -> None:
    """Run a workload benchmark. Choose a workload subcommand below."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(0)


def build_run_app() -> typer.Typer:
    """The `run` command group, with a command per registered workload plugin.

    Plugins are discovered here, so the commands are those of the registry at
    the time of the call: the CLI builds it once at import, and a test that
    registers a workload builds its own.
    """
    app = typer.Typer(
        help=_RUN_HELP,
        short_help="Run a workload benchmark. Choose a workload subcommand below.",
        rich_markup_mode="rich",
    )
    app.callback(invoke_without_command=True)(run_callback)

    default_registry.discover_plugins()
    loaded_names = set()
    for cli_name, defn in default_registry.cli_names().items():
        # A workload with no arguments shows its help instead of a missing-option error.
        app.command(cli_name, help=defn.description, no_args_is_help=True)(_workload_command(defn))
        loaded_names.add(cli_name)
        if cli_name != defn.qualified_name:
            # The qualified name always works too (as Workload.kind accepts
            # either), so a script can name its workload unambiguously. Hidden,
            # so --help lists each workload once.
            app.command(
                defn.qualified_name, help=defn.description, no_args_is_help=True, hidden=True
            )(_workload_command(defn))
            loaded_names.add(defn.qualified_name)

    for plugin_name, error in default_registry.load_failures.items():
        if plugin_name in loaded_names:
            continue
        app.command(
            plugin_name,
            help=rf"\[unavailable] failed to load: {error}",
            context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
        )(_failed_plugin_command(plugin_name, error))
    return app


run_app = build_run_app()
