"""`fabricgym methodology list` and `fabricgym experiment` (docs/site/contributing/design/experiments.md#cli)."""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional

import typer
import yaml
from rich.console import Console
from rich.table import Table

from fabricgym._methodologies import runner
from fabricgym._methodologies import step as step_mod
from fabricgym._methodologies.done import results_root
from fabricgym._methodologies.events import journal
from fabricgym._methodologies.record import (
    RECORD_FILE,
    LoadedExperiment,
    RecordError,
    build_record,
    load_record,
    read_impairments_file,
    record_defaults,
    write_record,
)
from fabricgym._methodologies.registry import (
    UnknownMethodologyError,
    default_methodology_registry,
    discover,
    methodology_source,
)
from fabricgym._methodologies.target import Target
from fabricgym._methodologies.values import Methodology
from fabricgym._utils.schema import strip_since

experiment_app = typer.Typer(
    help="Create, check, validate and run experiments by name", no_args_is_help=True
)
methodology_app = typer.Typer(
    help="List the installed methodologies and show what each preset sets", no_args_is_help=True
)


@methodology_app.callback()
def _methodology_callback() -> None:
    """List the installed methodologies and show what each preset sets."""


console = Console()
err = Console(stderr=True, highlight=False)

NAME_ARG = typer.Argument(help="The experiment's name, as `experiment create --name` gave it")
SUBJECT_ARG = typer.Argument(
    metavar="NAME",
    help="The experiment's name; with --dry-run, the methodology id, as `experiment create` takes it",
)
METHODOLOGY_ARG = typer.Argument(help="The methodology id, as `methodology list` shows it")
DRY_RUN_OPT = typer.Option(
    False,
    "--dry-run",
    help="Check the experiment `create`'s options describe, writing nothing",
)
PARAM_HELP = (
    "One of the methodology's parameters as key=value (a dotted key for a nested one); repeatable"
)
PARAMS_HELP = "A YAML file of the methodology's parameters; --param wins over it"
RUN_ARG_HELP = (
    "An extra flag for every workload step, such as --fresh-telemetry; repeatable; never --tags"
)
NAME_HELP = "The experiment's name: the `experiment` tag on every run"
TARGET_HELP = "A deployed fabric: a `fabricgym run --topology` label, or a path"


def build_target(loaded: LoadedExperiment) -> Target:
    """The record's target fabric, as `fabricgym run` resolves a topology label."""
    from fabricgym._cli.run import resolve_run_topology
    from fabricgym._cli.run_execution import detect_topology_type
    from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

    # A label resolves in the operator's lab dirs, as `fabricgym run` finds them; a path
    # was stored absolute by `create`.
    label = loaded.record.target
    try:
        resolved = resolve_run_topology(label)
    except Exception as exc:  # noqa: BLE001 - every resolver error names the label
        raise runner.Refused([f"target {label!r}: {exc}"]) from exc
    deployed: DeployedTopology
    if isinstance(resolved, DeployedTopology):  # a built-in (localhost)
        deployed = resolved
    elif detect_topology_type(resolved) == "deployed":
        deployed = DeployedTopology.load_yaml(resolved)
    else:
        raise runner.Refused(
            [f"target {label!r} is not deployed; deploy it first (`fabricgym fabric deploy`)"]
        )
    if deployed.state != DeploymentState.DEPLOYED:
        raise runner.Refused(
            [
                f"target {label!r} is in the {deployed.state.value!r} state; "
                "deploy it first (`fabricgym fabric deploy`)"
            ]
        )
    store, lab_dir = _credentials_and_lab(resolved, deployed)
    return Target(label, deployed, loaded.directory, lab_dir=lab_dir, credential_store=store)


def _credentials_and_lab(resolved: Any, deployed: Any) -> tuple[Any, Path | None]:
    """Mirror `fabricgym run`: the embedded credentials label resolves in the target's
    hierarchy; the ledger's lab dir is that hierarchy's root, the workspace for the
    library. Never None: with several labs configured, `trials.run` refuses a run that
    names no lab dir."""
    from fabricgym._cli.fabric import _resolve_in_scope
    from fabricgym._cli.run_execution import _topology_hierarchy
    from fabricgym._domain.fabric.credentials import CredentialStore

    try:
        hierarchy = _topology_hierarchy(resolved)
    except typer.Exit as exc:  # the helper has already printed why
        raise runner.Refused(
            [f"cannot pick the lab holding target {deployed.name!r} (see above)"]
        ) from exc
    store = None
    if deployed.credentials:
        store = CredentialStore.load_yaml(
            _resolve_in_scope(deployed.credentials, "credentials", "credentials", hierarchy)
        )
    return store, hierarchy.root


def _problems(exc: RecordError | runner.Refused) -> list[str]:
    return exc.problems if isinstance(exc, runner.Refused) else [str(exc)]


def _refuse(exc: RecordError | runner.Refused) -> typer.Exit:
    for problem in _problems(exc):
        err.print(f"error: {problem}", markup=False, soft_wrap=True)
    return typer.Exit(code=2)


@contextlib.contextmanager
def _refusals():
    try:
        yield
    except (RecordError, runner.Refused) as exc:
        raise _refuse(exc) from None


@dataclass(frozen=True)
class _Draft:
    """`create`'s options, which `check` and `validate` take with --dry-run."""

    name: str | None
    target: str | None
    params: list[str]
    params_file: Path | None
    run_args: list[str]
    impairments_file: Path | None = None
    preset: str | None = None

    def given(self) -> list[str]:
        flags = {
            "--name": self.name is not None,
            "--target": self.target is not None,
            "--param": bool(self.params),
            "--params": self.params_file is not None,
            "--run-arg": bool(self.run_args),
            "--impairments": self.impairments_file is not None,
            "--preset": self.preset is not None,
        }
        return [flag for flag, set_ in flags.items() if set_]


def _build(methodology: str, draft: _Draft, root: Path) -> LoadedExperiment:
    """The record `create` would write, built in memory; refuses a name that exists."""
    if draft.name is None or draft.target is None:
        raise runner.Refused(["--dry-run needs --name and --target, as `experiment create` does"])
    discover()
    return build_record(
        methodology,
        name=draft.name,
        target=draft.target,
        param_flags=draft.params,
        params_file=draft.params_file,
        run_args=draft.run_args,
        impairments=(
            read_impairments_file(draft.impairments_file)
            if draft.impairments_file is not None
            else None
        ),
        preset=draft.preset,
        root=root,
        cwd=Path.cwd(),
    )


def _subject(subject: str, dry_run: bool, draft: _Draft, root: Path) -> LoadedExperiment:
    """The named experiment's record or, with --dry-run, the one `create` would write."""
    if dry_run:
        return _build(subject, draft, root)
    if given := draft.given():
        raise runner.Refused(
            [f"{', '.join(given)}: only with --dry-run; an experiment's record is not edited here"]
        )
    discover()
    return load_record(root, subject)


def _validate(loaded: LoadedExperiment, root: Path) -> tuple[runner.Prepared, runner.Preview]:
    """The static checks, then the live ones and the preview, as `validate` and `create` do."""
    target = build_target(loaded)
    runner.check_static(loaded, target.topology)
    prepared = runner.prepare(loaded, target, root)
    return prepared, runner.preview(loaded, prepared, root)


def _append_plan(loaded: LoadedExperiment, prepared: runner.Prepared, shown: runner.Preview):
    runner.append_plan(
        journal(loaded), [step for step, _ in shown.rows], shown.complete, prepared.key
    )


def _warn(warnings: list[str]) -> None:
    for text in warnings:
        err.print(f"warning: {text}", markup=False, soft_wrap=True)


def _say_results(root: Path) -> None:
    """Which store decides what is done: FABRICGYM_RESULTS_ROOT, else the installation's
    results root, so an experiment run from two installations sees two stores."""
    console.print(f"results: {root}", markup=False, highlight=False, soft_wrap=True)


def _show(
    loaded: LoadedExperiment,
    prepared: runner.Prepared,
    shown: runner.Preview,
    root: Path,
    as_json: bool = False,
    record: Path | None = None,
) -> None:
    """The plan as a table, then (after `create`) where the record is, then the results root."""
    _warn(prepared.warnings)
    if as_json:
        steps = [
            {
                "name": step.name,
                "slot": step.slot.id,
                "label": step.slot.label,
                "run_id": done.run_id if done else None,
                "pending": done is None,
            }
            for step, done in shown.rows
        ]
        print(
            json.dumps(
                {
                    "experiment": loaded.name,
                    "methodology": loaded.methodology.id,
                    "complete": shown.complete,
                    "results_root": str(root),
                    "steps": steps,
                    "warnings": prepared.warnings,
                    "params_schema": strip_since(loaded.methodology.params.model_json_schema()),
                }
            )
        )
        return
    table = Table("step", "slot", "run", "state")
    for step, done in shown.rows:
        table.add_row(
            step.name,
            step.slot.id,
            done.run_id if done else "",
            "done" if done else "pending",
        )
    console.print(table)
    console.print("complete" if shown.complete else "more steps to come")
    if record is not None:
        console.print(f"record: {record}", markup=False, highlight=False, soft_wrap=True)
        console.print(
            f"  edit it before the first `run`, then `fabricgym experiment validate {loaded.name}`",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )
    _say_results(root)


@methodology_app.command("list")
def list_cmd() -> None:
    """List the installed methodologies."""
    discover()
    for exp in default_methodology_registry.all():
        report = f" (report {exp.report})" if exp.report else ""
        console.print(f"{exp.id}  {exp.title}{report}", markup=False, soft_wrap=True)
        for p in exp.presets:
            console.print(f"  preset {p.name}: {p.title}", markup=False, soft_wrap=True)


def _described(methodology: Methodology) -> dict[str, Any]:
    """What `methodology show` prints: the parameters a record must give, the defaults of
    the rest, and each preset as `--preset` would apply it."""
    defaults = record_defaults(methodology)
    source = methodology_source(methodology.id)
    return {
        "id": methodology.id,
        "title": methodology.title,
        "report": methodology.report,
        "source": str(source) if source else None,
        "required": [n for n in methodology.params.model_fields if n not in defaults],
        "defaults": defaults,
        "presets": [
            {
                "name": p.name,
                "title": p.title,
                "description": p.description,
                "fabric": p.fabric,
                "params": dict(p.params),
                "impairments": [dict(i) for i in p.impairments],
            }
            for p in methodology.presets
        ],
    }


@methodology_app.command("show")
def show_cmd(
    methodology: str = METHODOLOGY_ARG,
    as_json: bool = typer.Option(False, "--json", help="Print it as one JSON object"),
) -> None:
    """Show a methodology's parameters and what each of its presets sets.

    A preset's values are what `experiment create --preset` writes into the
    record, where they can be edited before the first run.
    """
    discover()
    try:
        found = default_methodology_registry.get(methodology)
    except UnknownMethodologyError as exc:
        err.print(f"error: {exc}", markup=False, soft_wrap=True)
        raise typer.Exit(code=2) from None
    shown = _described(found)
    if as_json:
        print(json.dumps(shown))
        return
    report = f" (report {found.report})" if found.report else ""
    console.print(f"{found.id}  {found.title}{report}", markup=False, soft_wrap=True)
    if shown["source"]:
        console.print(f"defined in: {shown['source']}", markup=False, soft_wrap=True)
    body = {k: shown[k] for k in ("required", "defaults", "presets")}
    print(yaml.safe_dump(body, sort_keys=False, default_flow_style=None, width=100), end="")


IMPAIRMENTS_HELP = (
    "YAML file {impairments: [...]}, the shape `fabricgym run --impairments` takes; "
    "recorded and added to every run of the experiment"
)
PRESET_HELP = (
    "Start from one of the methodology's presets (`methodology show` prints them): its params "
    "go under --params and --param, its impairments are used unless --impairments is given"
)


@experiment_app.command("create")
def create_cmd(
    methodology: str = METHODOLOGY_ARG,
    name: str = typer.Option(..., "--name", help=NAME_HELP),
    target: str = typer.Option(..., "--target", help=TARGET_HELP),
    param: Optional[list[str]] = typer.Option(None, "--param", help=PARAM_HELP),
    params_file: Optional[Path] = typer.Option(None, "--params", help=PARAMS_HELP),
    run_arg: Optional[list[str]] = typer.Option(None, "--run-arg", help=RUN_ARG_HELP),
    impairments_file: Optional[Path] = typer.Option(None, "--impairments", help=IMPAIRMENTS_HELP),
    preset: Optional[str] = typer.Option(None, "--preset", help=PRESET_HELP),
    discard_on_failure: bool = typer.Option(
        False,
        "--discard-on-failure",
        help="Write nothing when validation fails (default: keep the record to edit)",
    ),
) -> None:
    """Write an experiment's record, then validate it as `validate` does."""
    draft = _Draft(name, target, param or [], params_file, run_arg or [], impairments_file, preset)
    root = results_root()
    with _refusals():
        built = _build(methodology, draft, root)
    # Validated before it is written, so --discard-on-failure has nothing to undo.
    try:
        prepared, shown = _validate(built, root)
    except (RecordError, runner.Refused) as exc:
        refused = _refuse(exc)
        if not discard_on_failure:
            with _refusals():
                write_record(built)
            err.print(
                f"the record is kept in {built.directory}; edit it and run "
                f"`fabricgym experiment validate {built.name}`",
                markup=False,
                soft_wrap=True,
            )
        raise refused from None
    with _refusals():
        loaded = write_record(built)
        _append_plan(loaded, prepared, shown)
    _show(loaded, prepared, shown, root, record=loaded.directory / RECORD_FILE)


@experiment_app.command("check")
def check_cmd(
    subject: str = SUBJECT_ARG,
    dry_run: bool = DRY_RUN_OPT,
    name: Optional[str] = typer.Option(None, "--name", help=NAME_HELP + " (with --dry-run)"),
    target: Optional[str] = typer.Option(None, "--target", help=TARGET_HELP + " (with --dry-run)"),
    param: Optional[list[str]] = typer.Option(None, "--param", help=PARAM_HELP),
    params_file: Optional[Path] = typer.Option(None, "--params", help=PARAMS_HELP),
    run_arg: Optional[list[str]] = typer.Option(None, "--run-arg", help=RUN_ARG_HELP),
    impairments_file: Optional[Path] = typer.Option(
        None, "--impairments", help=IMPAIRMENTS_HELP + " (with --dry-run)"
    ),
    preset: Optional[str] = typer.Option(None, "--preset", help=PRESET_HELP + " (with --dry-run)"),
) -> None:
    """Check an experiment's parameters, its target and the methodology's requirements (no discovery, writes nothing)."""
    draft = _Draft(name, target, param or [], params_file, run_arg or [], impairments_file, preset)
    with _refusals():
        loaded = _subject(subject, dry_run, draft, results_root())
        fabric = build_target(loaded)
        runner.check_static(loaded, fabric.topology)
    console.print(
        f"ok: {loaded.record.methodology} / {loaded.name} on {loaded.record.target}",
        markup=False,
        highlight=False,
    )


@experiment_app.command("validate")
def validate_cmd(
    subject: str = SUBJECT_ARG,
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output"),
    dry_run: bool = DRY_RUN_OPT,
    name: Optional[str] = typer.Option(None, "--name", help=NAME_HELP + " (with --dry-run)"),
    target: Optional[str] = typer.Option(None, "--target", help=TARGET_HELP + " (with --dry-run)"),
    param: Optional[list[str]] = typer.Option(None, "--param", help=PARAM_HELP),
    params_file: Optional[Path] = typer.Option(None, "--params", help=PARAMS_HELP),
    run_arg: Optional[list[str]] = typer.Option(None, "--run-arg", help=RUN_ARG_HELP),
    impairments_file: Optional[Path] = typer.Option(
        None, "--impairments", help=IMPAIRMENTS_HELP + " (with --dry-run)"
    ),
    preset: Optional[str] = typer.Option(None, "--preset", help=PRESET_HELP + " (with --dry-run)"),
) -> None:
    """Check an experiment against the live target and show every step with the run that satisfies it."""
    draft = _Draft(name, target, param or [], params_file, run_arg or [], impairments_file, preset)
    root = results_root()
    with _refusals():
        loaded = _subject(subject, dry_run, draft, root)
        prepared, shown = _validate(loaded, root)
        if not dry_run:
            _append_plan(loaded, prepared, shown)
    _show(loaded, prepared, shown, root, as_json)


@experiment_app.command("run")
def run_cmd(
    name: str = NAME_ARG,
    on_failure: Literal["stop", "continue"] = typer.Option(
        "stop",
        "--on-failure",
        help="At a failed step, stop, or record it and go on to the next",
    ),
) -> None:
    """Validate the experiment, then run its pending steps and its report."""
    from fabricgym._cli.run import held_for_run

    root = results_root()
    with _refusals():
        discover()
        loaded = load_record(root, name)
    # Before discovery touches the target: a second experiment is refused while one runs.
    with held_for_run(loaded.name):
        with _refusals():
            fabric = build_target(loaded)
            runner.check_static(loaded, fabric.topology)
            prepared = runner.prepare(loaded, fabric, root)
        _warn(prepared.warnings)
        _say_results(root)
        rc = runner.run(
            loaded,
            fabric,
            prepared,
            root=root,
            on_failure=on_failure,
            execute=runner.default_execute,
            echo=lambda text: console.print(text, markup=False, highlight=False),
        )
    raise typer.Exit(code=rc)


@experiment_app.command("step", hidden=True)
def step_cmd(
    name: str = NAME_ARG,
    step: str = typer.Argument(help="Step name"),
    spec: Path = typer.Option(..., "--spec", help="The step's JSON spec"),
) -> None:
    """Run one callback-workload step in this process (spawned by `run`)."""
    with _refusals():
        discover()
        loaded = load_record(results_root(), name)
        target = build_target(loaded)
    # As `fabricgym run`: a run from the CLI always has telemetry.
    from fabricgym._domain.telemetry import TelemetryConfig
    from fabricgym._infrastructure.telemetry.factory import create_telemetry_manager

    rc = step_mod.run_step(
        loaded,
        target,
        spec,
        telemetry=TelemetryConfig(enabled=True),
        telemetry_manager=create_telemetry_manager(),
    )
    raise typer.Exit(code=rc)
