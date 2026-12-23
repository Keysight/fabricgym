"""`fabricgym lab`: what a lab's files can say, and where a lab stands."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from fabricgym._application.lab_choices import resolve_choices
from fabricgym._application.lab_status import (
    LabStatus,
    PipelineStatus,
    lab_status,
    lab_type_blockers,
)
from fabricgym._cli._installation_description import described_kinds, file_choice_kinds
from fabricgym._cli.fabric import (
    _bound_status,
    _init_site,
    _init_spec,
    _paths,
    _write_target,
)
from fabricgym._domain.fabric.layout import LOCAL_SITE, PART_PATTERN, kind_named
from fabricgym._domain.fabric.shapes import Shape

lab_app = typer.Typer(name="lab", help="Inspect a lab.", no_args_is_help=True)
console = Console()


@lab_app.callback()
def _lab() -> None:
    """Inspect a lab."""


@lab_app.command("choices")
def choices(
    lab_dir: Optional[Path] = typer.Option(
        None,
        "--lab-dir",
        help="Lab repo root (required when several lab_dirs are configured).",
    ),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List every choice source's current values.

    Platforms, NOS names, NOS kinds, chassis kinds, templates, workloads, lab
    shapes (each with the installed workloads that fit it), the files a field
    may name and each credential store's entries (names only), resolved now, so
    a plugin installed after setup appears.
    """
    target = _write_target(lab_dir)
    doc = resolve_choices(target.root, file_kinds=file_choice_kinds())
    if json_out:
        print(json.dumps(doc, indent=2, sort_keys=True))
        return
    for name, rows in doc["sources"].items():
        table = Table("Value", "Origin", "Description", title=name)
        for row in rows:
            table.add_row(row["value"], row["origin"], row["description"])
        console.print(table)
    for store, rows in doc["entries"]["credentials"].items():
        table = Table("Entry", "Origin", "Method", title=f"credentials: {store}")
        for row in rows:
            table.add_row(row["value"], row["origin"], row["description"])
        console.print(table)


_MARKS = {"done": "✓", "next": "→", "blocked": "·", "not-needed": "–"}  # blocked is not failed


def _argv(argv: list[str]) -> str:
    return " ".join(["fabricgym", *argv])


def _print_pipeline(p: PipelineStatus) -> None:
    name = (
        f"{p.fabric} (built-in {LOCAL_SITE} site)"
        if p.site == LOCAL_SITE
        else f"{p.fabric}@{p.site}"
    )
    typer.echo(f"{name}: {p.platform}, {p.endpoint} endpoints")
    typer.echo(f"  lab type: {p.lab_type_title or p.lab_type}")
    for s in p.steps:
        note = {
            "blocked": f"  (after {s.blocked_by})",
            "not-needed": "  (not needed on this platform)",
        }.get(s.state, "")
        why = f": {s.reason}" if s.reason and s.state in ("next", "blocked") else ""
        typer.echo(f"  {_MARKS[s.state]} {s.id}{note}{why}")
    if any(s.id == "smoke" and s.state == "next" for s in p.steps):
        for fit in p.first_test:
            if fit.smoke_argv is not None:
                typer.echo(f"    run: {_argv(fit.smoke_argv)}")
    open_needs = [n for n in p.needs if n.state != "present"]
    if open_needs:
        typer.echo("  needs:")
    for n in open_needs:
        where = n.path or n.kind
        at = f" `{n.field}`" if n.field else ""
        typer.echo(f"    {n.state} {where}{at}: {n.reason}")
        if n.scaffold:
            typer.echo(f"      fix: {_argv(n.scaffold)}")
    site_need = next((n for n in p.needs if n.kind == "site" and n.field is None), None)
    if site_need is not None and site_need.state == "broken":
        typer.echo(f"  first test: site {site_need.path} does not load, so no workload is offered")
    elif not p.first_test:
        typer.echo(
            f"  first test: no installed workload drives {p.endpoint} endpoints on {p.platform}"
        )
    for fit in p.first_test:
        if fit.ready:
            typer.echo(f"  first test: {fit.workload} (ready)")
        else:
            fields = ", ".join(m.field or "?" for m in fit.missing)
            typer.echo(f"  first test: {fit.workload} (needs {fields})")


def _offered(target_root: Path) -> list[Shape]:
    """The lab types offered to the lab at ``target_root``."""
    from fabricgym._application.lab_types import offered_shapes
    from fabricgym._infrastructure.fabric.nos_registry import NosRegistry

    paths = _paths()
    registry = NosRegistry()
    registry.discover_plugins()
    read_dirs = list(paths.scoped_read_dirs(paths.write_target_without_input(target_root)))
    return offered_shapes(read_dirs, registry)


def _featured_titles(target_root: Path) -> list[str]:
    """Titles of the featured lab types offered to the lab at ``target_root``."""
    return [s.title for s in _offered(target_root) if s.featured]


def _print_status(status: LabStatus, featured: list[str]) -> None:
    if status.no_lab_type is not None:
        offered = f" ({', '.join(featured)}…)" if featured else ""
        typer.echo(f"No lab type yet{offered}: {status.no_lab_type.reason}.")
    elif not status.pipelines:
        typer.echo("No pipeline: the lab has no spec yet.")
    for p in status.pipelines:
        _print_pipeline(p)
    for n in status.unpaired:
        typer.echo(f"in no pipeline: {n.path} ({n.reason})")
        if n.why:
            typer.echo(f"  why: {n.why}")
    for w in status.warnings:
        typer.echo(f"warning: {w}")


def _results_root() -> Path | None:
    """The installation's results root, or None where there is no installation."""
    from fabricgym._config.installation.errors import NoInstallationError
    from fabricgym._results.manager import ResultManager

    try:
        return ResultManager().results_root
    except NoInstallationError:
        return None


@lab_app.command("status")
def status(
    lab_dir: Optional[Path] = typer.Option(
        None,
        "--lab-dir",
        help="Lab repo root (required when several lab_dirs are configured).",
    ),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Say what a lab still needs and what to do next, per pipeline.

    For each fabric/site pair: the files it needs (present, missing or broken,
    with the reason and the command that creates a missing one), its steps
    (shape, first-test, details, discover, build, deploy, smoke) and the
    workloads that fit it. Writes nothing; exits 0 whatever the lab's state,
    and 1 only when the lab cannot be read.
    """
    target = _write_target(lab_dir)
    paths = _paths()
    result = lab_status(
        target.root,
        results_root=_results_root(),
        kinds=described_kinds(),
        bound_status=lambda path: _bound_status(path, target.root, paths),
    )
    if json_out:
        print(json.dumps(result.model_dump(mode="json"), indent=2))
        return
    _print_status(result, _featured_titles(target.root) if result.no_lab_type is not None else [])


def _refuse(lines: list[str]) -> None:
    for line in lines:
        typer.echo(f"✗ {line}")
    raise typer.Exit(code=1)


@lab_app.command("init")
def init(
    lab_type: str = typer.Option(
        ..., "--type", help="The lab type to start (a `value` from `lab choices`' shapes)."
    ),
    spec_name: Optional[str] = typer.Option(
        None,
        "--spec-name",
        help="Name of the spec, for its shape (default: clos-<type>, e.g. clos-physical-linux-host).",
    ),
    site_name: Optional[str] = typer.Option(
        None,
        "--site-name",
        help="Name of the site, for its place (default: the lab directory's name).",
    ),
    lab_dir: Optional[Path] = typer.Option(
        None,
        "--lab-dir",
        help="Lab repo root (required when several lab_dirs are configured).",
    ),
) -> None:
    """Start a lab of one lab type: write its spec, and its site when the type needs one.

    The spec is named for its shape and the site for its place, so the two
    never share a name: the spec `clos-<type>` (the type's `+` as `-`), the
    site the lab directory's name, unless `--spec-name` or `--site-name` says
    otherwise. They pair as the lab's only unbuilt spec and site.

    Refuses, writing nothing, when the type is not offered, when `--site-name`
    is given for a type that writes no site, when a name cannot name a spec or
    site, when the lab already has a lab type, or while a spec or site is in no
    pipeline; checked in that order. Prints `✓ Wrote <path>` for each file
    written and a `Next:` line.
    """
    from fabricgym._application.lab_status.needs import deployer_of
    from fabricgym._application.lab_types import recipe

    target = _write_target(lab_dir)
    offered = _offered(target.root)
    shape = next((s for s in offered if s.id == lab_type), None)
    if shape is None:
        _refuse([f"unknown lab type {lab_type}; one of: {', '.join(s.id for s in offered)}"])
    assert shape is not None
    paths = _paths()
    read_dirs = list(paths.scoped_read_dirs(target))
    deployer = deployer_of(shape.platform, read_dirs)
    writes_site = "site" in recipe(shape, deployer, (), frozenset()).creates
    if site_name is not None and not writes_site:
        _refuse([f"{shape.id} writes no site; drop --site-name"])
    names = {"spec": spec_name or "clos-" + shape.id.replace("+", "-")}
    if writes_site:
        names["site"] = site_name or target.root.name
    for kind, value in names.items():
        if re.fullmatch(PART_PATTERN, value) is None:
            _refuse(
                [
                    f"`{value}` cannot name a {kind} (no `/`, `@` or `.`, "
                    f"and no leading `-`); pass --{kind}-name"
                ]
            )
    blockers = lab_type_blockers(
        lab_status(
            target.root,
            results_root=_results_root(),
            kinds=described_kinds(),
            bound_status=lambda path: _bound_status(path, target.root, paths),
        )
    )
    if blockers:
        _refuse(blockers)

    # The blockers refuse a lab with a spec of its own, so the spec is this run's.
    spec = names["spec"]
    spec_path = target.fabric_dir / kind_named("fabric-spec").path(fabric=spec)
    written = [_init_spec(spec, target, "clos", None, shape.platform, report=False)]
    if writes_site:
        try:
            written.append(
                _init_site(
                    names["site"],
                    target,
                    shape.platform,
                    shape.endpoints,
                    shaped=True,
                    report=False,
                )
            )
        except (typer.Exit, OSError):
            spec_path.unlink(missing_ok=True)
            raise typer.Exit(code=1) from None
    for path in written:
        typer.echo(f"✓ Wrote {path}")
    typer.echo(f"Next: fabricgym lab status --lab-dir {target.root}")


@lab_app.command("remove")
def remove(
    path: str = typer.Argument(
        ..., help="The spec or site file, relative to the lab's fabric/ (as `lab status` names it)."
    ),
    lab_dir: Optional[Path] = typer.Option(
        None,
        "--lab-dir",
        help="Lab repo root (required when several lab_dirs are configured).",
    ),
) -> None:
    """Delete one spec or site file that `lab status` lists as in no pipeline.

    Refuses, deleting nothing, for a file a pipeline uses and for anything that
    is not such a file of this lab's own fabric/ (other paths, symlinks, files
    from the workspace). Prints `✓ Removed <path>`.
    """
    import os

    target = _write_target(lab_dir)
    paths = _paths()
    result = lab_status(
        target.root,
        results_root=_results_root(),
        kinds=described_kinds(),
        bound_status=lambda p: _bound_status(p, target.root, paths),
    )
    listed = {n.path for n in result.unpaired if n.kind in ("fabric-spec", "site")}
    if path not in listed:
        used = any(
            n.path == path and n.kind in ("fabric-spec", "site")
            for p in result.pipelines
            for n in p.needs
        )
        if used:
            _refuse(
                [
                    f"{path} is used in pipelines; only a file not used in any pipeline can be removed"
                ]
            )
        _refuse([f"{path} is not a spec or site file of this lab"])
    fabric_dir = Path(target.fabric_dir)
    file = fabric_dir / path
    own = os.path.realpath(fabric_dir)
    real = os.path.realpath(file)
    if (
        os.path.islink(file)
        or not os.path.isfile(file)
        or os.path.commonpath([own, real]) != own
        or real == own
    ):
        _refuse([f"{path} is not a spec or site file of this lab"])
    try:
        file.unlink()
    except OSError as exc:
        _refuse([f"could not remove {path}: {exc.strerror}"])
    typer.echo(f"✓ Removed {path}")
