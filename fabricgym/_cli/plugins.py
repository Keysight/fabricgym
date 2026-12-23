"""`fabricgym plugins`: the installed plugin packages, their namespaces, and the pin record."""

from __future__ import annotations

import typer
from packaging.utils import canonicalize_name
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from fabricgym._cli._exit_codes import EXIT_PLUGIN_NAMESPACE_CHANGED
from fabricgym._config.installation.api import current
from fabricgym._infrastructure.plugin_packages import installed_plugin_packages
from fabricgym._infrastructure.plugin_pins import PIN_FILE, PinRecordError, accept, forget
from fabricgym._utils.plugin_namespaces import namespace_refusals, namespace_table

plugins_app = typer.Typer(
    help="Installed plugin packages and the namespace each is pinned to.",
    short_help="Plugin packages and namespaces.",
    context_settings={"help_option_names": ["-h", "--help"]},
)
console = Console()


def _pin_path():
    return current().bootstrap_dir / PIN_FILE


def _fail(message: str, code: int = 1) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(code)


def _discover_into_fresh_registries() -> list[str]:
    """Run every seam's discovery into throwaway registries so refusals are recorded.

    Discovery writes no pin state and the process-default registries are untouched.
    Returns one line per seam whose discovery raised (it should not; per-entry errors
    are already isolated).
    """
    from fabricgym._domain.fabric.templates.registry import TemplateRegistry
    from fabricgym._domain.impairments.registry import ImpairmentRegistry
    from fabricgym._domain.workloads.registry import WorkloadRegistry
    from fabricgym._methodologies.registry import MethodologyRegistry, discover_methodologies
    from fabricgym._reporting import discovery as reporting_discovery
    from fabricgym._reporting import panels

    seams = {
        "reports, roles and sources": lambda: reporting_discovery.discover(
            report_registry=reporting_discovery.ReportRegistry(),
            role_registry=reporting_discovery.RoleRegistry(),
            source_registry=reporting_discovery.SourceRegistry(),
        ),
        "panels": lambda: panels.discover_panels(panels.PanelRegistry()),
        "methodologies": lambda: discover_methodologies(MethodologyRegistry()),
        "workloads": lambda: WorkloadRegistry().discover_plugins(),
        "impairments": lambda: ImpairmentRegistry().discover_plugins(),
        "fabric templates": lambda: TemplateRegistry().discover_plugins(),
    }
    failures = []
    for seam, run in seams.items():
        try:
            run()
        except Exception as exc:  # noqa: BLE001 - list must work whatever a plugin does
            failures.append(f"discovery of {seam} failed: {type(exc).__name__}: {exc}")
    return failures


@plugins_app.command("list")
def list_plugins() -> None:
    """List installed plugin packages with their namespaces, and refused packages.

    Runs every seam's discovery into throwaway registries to find what is refused.
    """
    failures = _discover_into_fresh_registries()
    namespaces = namespace_table().namespaces
    table = Table("Package", "Version", "Namespace")
    packages = installed_plugin_packages()
    for package in packages:
        namespace = namespaces.get(canonicalize_name(package.name))
        table.add_row(escape(package.name), escape(package.version), namespace or "none")
    console.print(table)
    refusals = namespace_refusals()
    for package in packages:
        key = canonicalize_name(package.name)
        if key not in namespaces and key not in namespace_table().refusals:
            refusals.setdefault(key, []).insert(
                0, "declares no namespace, so everything it registers is refused"
            )
    if refusals:
        console.print("Refused:")
        for refused, reasons in sorted(refusals.items()):
            console.print(f"  {escape(refused)}", highlight=False, soft_wrap=True)
            for reason in reasons:
                console.print(f"    {escape(reason)}", highlight=False, soft_wrap=True)
    for line in failures:
        console.print(escape(line), highlight=False, soft_wrap=True)


@plugins_app.command("accept")
def accept_plugin(
    package: str = typer.Argument(..., help="Plugin package whose declared namespace to accept."),
) -> None:
    """Pin a package's currently declared namespace, replacing the recorded one."""
    key = canonicalize_name(package)
    if key not in {canonicalize_name(p.name) for p in installed_plugin_packages()}:
        raise _fail(f"error: {key} is not installed.")
    namespaces = namespace_table().namespaces
    namespace = namespaces.get(key)
    if namespace is None:
        raise _fail(f"error: {key} declares no namespace (or its declaration was refused).")
    path = _pin_path()
    try:
        accept(key, namespaces, path)
    except PinRecordError as exc:
        raise _fail(str(exc), EXIT_PLUGIN_NAMESPACE_CHANGED) from None
    console.print(f"Accepted namespace {escape(namespace)!r} for {escape(key)}.", highlight=False)


@plugins_app.command("forget")
def forget_plugin(
    package: str = typer.Argument(..., help="Plugin package whose recorded namespace to remove."),
) -> None:
    """Remove a package's recorded namespace; it is pinned again on next sight."""
    key = canonicalize_name(package)
    try:
        removed = forget(key, _pin_path())
    except PinRecordError as exc:
        raise _fail(str(exc), EXIT_PLUGIN_NAMESPACE_CHANGED) from None
    if removed:
        console.print(f"Removed the recorded namespace of {escape(key)}.", highlight=False)
    else:
        console.print(f"No record for {escape(key)}; nothing to remove.", highlight=False)
