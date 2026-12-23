from __future__ import annotations

import functools
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Final,
    Iterable,
    Literal,
    Optional,
    ParamSpec,
    TypeVar,
)

import typer
import yaml
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from fabricgym._config.fabric_paths import (
    FabricNameConflict,
    FabricNameCrossHierarchy,
    Hierarchy,
    ScopedReadDirs,
    resolve_named,
)

if TYPE_CHECKING:
    from fabricgym._config.fabric_paths import FabricPaths
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.fabric.inventory import PhysicalInventory
    from fabricgym._infrastructure.fabric.deployers import DeployerDefinition

from fabricgym._cli._cleanup_registry import register_cleanup
from fabricgym._cli._exit_codes import EXIT_NEEDS_ACCEPTANCE
from fabricgym._domain.fabric.binding import RoleBinding
from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.config_template import ConfigTemplate
from fabricgym._domain.fabric.credentials import (
    CredentialStore,
    GnmiMtlsCredential,
)
from fabricgym._domain.fabric.layout import LOCAL_SITE, kind_named
from fabricgym._domain.fabric.platform import PlatformMapping
from fabricgym._domain.fabric.profile import DeviceProfile
from fabricgym._domain.fabric.site_logins import PLACEHOLDER_LOGIN
from fabricgym._domain.fabric.templates.registry import default_registry as _template_registry
from fabricgym._infrastructure.fabric.cable_discovery import (
    discover_for_inventory,
    observed_chassis_ports,
    probe_all_lldp,
    resolve_to_links,
)
from fabricgym._infrastructure.fabric.drift_checker import DriftChecker
from fabricgym._infrastructure.fabric.fabric_checks import (
    check_fabric_connectivity as _check_connectivity,
)
from fabricgym._infrastructure.fabric.fabric_checks import (
    probe_bandwidth as _probe_bandwidth,
)
from fabricgym._infrastructure.fabric.host_discovery import probe_host_vrfs
from fabricgym._infrastructure.fabric.managed_ssh import ManagedSSHExecutor
from fabricgym._infrastructure.fabric.nos_registry import capabilities_for_kind
from fabricgym._infrastructure.fabric.physical_deployer import build_node_executors
from fabricgym._utils.tty import stdin_is_terminal as _stdin_is_terminal
from fabricgym._validation.topology_lint import LintResult, TopologyLinter

_FABRIC_HELP = """
Author, validate, and deploy the network fabric.

[bold]Core flow:[/bold]  [cyan]init[/cyan] → [cyan]build[/cyan] → [cyan]deploy[/cyan]   ([dim]physical fabrics add [/dim][cyan]discover[/cyan][dim] before build[/dim])

1. [bold][cyan]init <name>[/cyan][/bold] — scaffold a single-file fabric spec at [cyan]fabric/specs/<name>.yaml[/cyan]. [dim]Physical: also [/dim][cyan]init --site <site>[/cyan][dim] to scaffold a site file ([/dim][cyan]fabric/sites/<site>.yaml[/cyan][dim]) with its [/dim][cyan]inventory:[/cyan][dim] section, then [/dim][cyan]discover <name> --site <site>[/cyan][dim] to record the cable plant into [/dim][cyan]sites/<site>.discovered.yaml[/cyan][dim].[/dim]

2. [bold][cyan]build <spec>[/cyan][/bold] — resolve the spec into a bound topology ([cyan]fabric/bound/<name>.yaml[/cyan]).

3. [bold][cyan]deploy -t <name>[/cyan][/bold] — apply NOS config to the fabric; then run workloads with [cyan]fabricgym run -t <name>[/cyan].

[dim]Also: lint / precheck (validate before deploy) · drift / adopt (sync a physical bound with live hardware) · cleanup (tear down). See the command list below.[/dim]
"""

fabric_app = typer.Typer(
    name="fabric",
    help=_FABRIC_HELP,
    short_help="Author, validate, and deploy the network fabric.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)

console = Console()


@fabric_app.callback()
def _fabric_callback() -> None:
    """Author, validate, and deploy the network fabric."""


_template_registry.discover_plugins()


# ---------------------------------------------------------------------------
# Deploy helpers (moved from deploy_cmd.py)
# ---------------------------------------------------------------------------


def _deploy_failure_hint(exc: BaseException, platform_name: str, read_dirs: list[Path]) -> str:
    """The recovery hint for a deploy that raised ``exc`` ("" when there is none).

    A halt the deployers raise before writing anything leaves nothing to
    recover, so it gets no hint. Otherwise the deployer's definition says
    what may be left behind.
    """
    from fabricgym._config.settings import ConfigError
    from fabricgym._infrastructure.fabric.drift_checker import DriftError
    from fabricgym._infrastructure.fabric.managed_ssh import SSHConnectFailure
    from fabricgym._infrastructure.fabric.physical_deployer import (
        DeployAttestationHalt,
        DeployDriftHalt,
        DeployValidationHalt,
    )

    if isinstance(
        exc,
        (
            DeployAttestationHalt,
            DeployDriftHalt,
            DeployValidationHalt,
            ConfigError,
            DriftError,
            SSHConnectFailure,
        ),
    ):
        return ""
    try:
        return _deployer_definition(platform_name, read_dirs).deploy_failure_hint
    except (typer.BadParameter, OSError):
        return ""


def _echo_deploy_failure_hint(
    exc: BaseException, platform_name: str, read_dirs: list[Path]
) -> None:
    hint = _deploy_failure_hint(exc, platform_name, read_dirs)
    if hint:
        typer.echo(hint, err=True)


def _deployer_definition(
    platform_name: str, read_dirs: list[Path], *, recorded: Optional[str] = None
) -> DeployerDefinition:
    """The platform's deployer definition, with resolution errors as BadParameter.

    `recorded` is a deployed file's `deployer`, which wins over the platform
    file. Otherwise the platform file's `deployer:` decides; with no platform
    file, the default rule on the platform name does.
    """
    from fabricgym._infrastructure.fabric.deployers import deployer_for

    try:
        return deployer_for(platform_name, read_dirs, recorded=recorded)
    except FabricNameConflict as exc:
        raise typer.BadParameter(
            f"Platform '{platform_name}' found in multiple roots — {exc}"
        ) from None
    except FabricNameCrossHierarchy as exc:
        raise typer.BadParameter(f"Cannot deploy: {exc}") from None
    except ValueError as exc:  # DeployerNotFound, or an invalid platform file
        raise typer.BadParameter(str(exc)) from None


def _deployer_needs(
    platform_name: str, read_dirs: list[Path], *, recorded: Optional[str] = None
) -> frozenset[str]:
    """What the platform's deployer needs; empty when no deployer resolves,
    so a gate on one need leaves that error to the deploy or cleanup itself."""
    from fabricgym._infrastructure.fabric.deployers import DeployerNotFound, needs_for

    try:
        return frozenset(needs_for(platform_name, read_dirs, recorded=recorded))
    except DeployerNotFound:
        return frozenset()
    except FabricNameConflict as exc:
        raise typer.BadParameter(
            f"Platform '{platform_name}' found in multiple roots — {exc}"
        ) from None
    except FabricNameCrossHierarchy as exc:
        raise typer.BadParameter(str(exc)) from None
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None


def _validate_deploy_inputs(
    bound: BoundTopology, ssh_host: Optional[str], read_dirs: list[Path]
) -> None:
    """Validate deploy/run inputs against the bound topology's platform.

    Called from both `deploy` and `run_execution.execute_workload` (the
    auto-deploy path) before constructing a deployer. Centralized so the
    error/warning strings are identical at both call sites.

    Rules, by what the platform's deployer needs:
    - needs ssh_host, none given → BadParameter (hard error).
    - does not need ssh_host, one given (flag or site) → printed warning, non-fatal.
    - does not need ssh_host, no platforms/<name>.yaml → BadParameter (the
      deployer reads the PlatformMapping; one that only needs an SSH host
      does not).
    """
    defn = _deployer_definition(bound.platform, read_dirs)
    if "ssh_host" in defn.needs:
        if ssh_host is None:
            raise typer.BadParameter(
                f"{bound.platform} deploy requires an SSH host. Pass --ssh-host "
                "<user@host>, set ssh_host: in the site file and rebuild, or run against "
                "an already-deployed-topology label instead."
            )
        return

    if ssh_host is not None:
        typer.echo(
            f"⚠ SSH host ignored for platform '{bound.platform}' (its deployer, "
            f"'{defn.name}', does not use one)."
        )

    try:
        resolve_named("platforms", bound.platform, read_dirs)
    except FabricNameConflict as exc:
        raise typer.BadParameter(
            f"Cannot deploy: platform '{bound.platform}' found in multiple roots — {exc}"
        ) from None
    except FabricNameCrossHierarchy as exc:
        raise typer.BadParameter(f"Cannot deploy: {exc}") from None
    except FileNotFoundError:
        raise typer.BadParameter(
            f"Cannot deploy: the bound topology references platform '{bound.platform}' "
            f"but the repo has no definition for it. "
            f"Add a platforms/{bound.platform}.yaml to the command's hierarchy."
        ) from None


def _load_deployer(
    platform_name: str,
    *,
    deployer: Optional[str] = None,
    credential_store: Optional[CredentialStore] = None,
    ssh_host: Optional[str] = None,
    read_dirs: Optional[list[Path]] = None,
):
    """Construct the PlatformDeployer for a platform.

    The deployer is `deployer` (a deployed file's recorded name) when given,
    else the one the platform file names (`deployer:`, defaulting to the
    platform's name). Its definition says what it needs: `credential_store`
    and `ssh_host` are checked against that.

    The PlatformMapping is loaded via `resolve_named("platforms", ...)`
    across `read_dirs` (defaults to the shipped library) when the deployer
    reads it. Pass `read_dirs` explicitly to honor a command's hierarchy at
    deploy time. A deployer that only needs an SSH host never reads it.
    """
    from fabricgym._infrastructure.fabric.deployers import (
        DeployerContext,
        DeployerNeedMissing,
    )

    effective_read_dirs = read_dirs or _scoped_dirs(_paths().library)
    defn = _deployer_definition(platform_name, effective_read_dirs, recorded=deployer)
    ctx = DeployerContext(
        platform_name=platform_name,
        read_dirs=effective_read_dirs,
        credential_store=credential_store,
        ssh_host=ssh_host,
    )
    try:
        return defn.build(ctx)
    except DeployerNeedMissing as exc:
        raise typer.BadParameter(str(exc)) from None
    except FabricNameConflict as exc:
        raise typer.BadParameter(
            f"Platform '{platform_name}' found in multiple roots — {exc}"
        ) from None
    except FileNotFoundError as exc:
        console.print(f"[bold red]✗ platform '{platform_name}': {exc}[/bold red]")
        raise typer.Exit(code=1) from None


list_app = typer.Typer(
    name="list",
    help="List shipped catalogs (templates, profiles, platforms, presets).",
)
fabric_app.add_typer(list_app, name="list")


@list_app.callback(invoke_without_command=True)
def _list_callback(
    ctx: typer.Context,
    all_: bool = typer.Option(False, "--all", "-a", help="Show every catalog."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output (with --all)."),
) -> None:
    """List shipped catalogs (templates, profiles, platforms, presets)."""
    if ctx.invoked_subcommand is not None:
        return  # a subcommand was given; it renders itself
    if all_:
        _render_all(as_json=json_out)
        return
    # No subcommand and no --all: show help (covers bare `list` and `list --json`).
    console.print(ctx.get_help())
    raise typer.Exit()


def _templates_rows() -> list[dict]:
    """Registry-backed template catalog rows."""
    rows: list[dict] = []
    for cli_name, defn in sorted(_template_registry.cli_names().items(), key=lambda kv: kv[0]):
        params_repr: list[str] = []
        details: list[dict] = []
        for p in defn.params:
            required = p.default is ...
            params_repr.append(f"{p.name}={p.type.__name__ if required else p.default}")
            details.append(
                {
                    "name": p.name,
                    "type": p.type.__name__,
                    "default": None if required else p.default,
                    "required": required,
                    "help": p.help,
                    "min": p.min_value,
                    "max": p.max_value,
                }
            )
        rows.append(
            {
                "name": cli_name,
                "vendor": defn.vendor,
                "description": defn.description,
                "params": params_repr,
                "param_details": details,
            }
        )
    return rows


def _param_line(shown: str, detail: dict) -> str:
    """One catalog line per size param with its declared bounds: `spines=int (>=1)`.

    The help text is in the JSON rows' `param_details`; the table has no room.
    """
    lo, hi = detail["min"], detail["max"]
    if lo is not None and hi is not None:
        bounds = f" ({lo}..{hi})" if lo != hi else f" (={lo})"
    elif lo is not None:
        bounds = f" (>={lo})"
    elif hi is not None:
        bounds = f" (<={hi})"
    else:
        bounds = ""
    return shown + bounds


def _render_templates(as_json: bool) -> None:
    rows = _templates_rows()
    if as_json:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        console.print("[yellow]No templates registered[/yellow]")
        return
    table = Table(title="Topology Templates")
    table.add_column("Name", style="cyan")
    table.add_column("Vendor", style="dim")
    table.add_column("Description")
    table.add_column("Params", style="yellow")
    for r in rows:
        table.add_row(
            r["name"],
            r["vendor"],
            r["description"],
            "\n".join(map(_param_line, r["params"], r["param_details"])) if r["params"] else "—",
        )
    console.print(table)


@dataclass(frozen=True)
class CatalogEntry:
    """One enumerated catalog blob, deduped by name across read roots."""

    name: str
    primary: Path  # shipped file if present, else the first match
    roots: list[Path]  # every read root the name resolves in
    shipped: bool  # primary lives in the in-repo ./fabric (last read root)
    conflict: bool  # name resolves in more than one root


def _enumerate_catalog(
    subdir: str,
    suffix: str,
    *,
    extra_dirs: list[Path] | None = None,
    exclude_suffix: str | None = None,
) -> list[CatalogEntry]:
    """Enumerate <root>/<subdir>/*<suffix> across every lab dir and the library.

    Listing enumerates; it does not resolve. A name in more than one root is
    flagged ``conflict`` (non-fatal), never an error. The library is always
    listed; a file there marks the name ``shipped``.

    ``extra_dirs`` adds directories outside the normal read-root pattern
    (e.g. the shipped examples tree for the ``sites`` catalog); a match there
    also marks the name ``shipped``. ``exclude_suffix`` skips files whose
    name ends with it (e.g. ``.discovered.yaml`` machine files that must
    never surface as a bogus catalog entry).
    """
    paths = _paths()
    sub = subdir.removeprefix("fabric/")
    dirs = [(d / sub).resolve() for d in paths.fabric_dirs()]
    # The shipped catalog is the library's <subdir> tree. Detect "shipped" by
    # identity against that path, never by position.
    shipped_roots = {(paths.library.fabric_dir / sub).resolve()}
    for extra in extra_dirs or []:
        resolved = extra.resolve()
        dirs.append(resolved)
        shipped_roots.add(resolved)
    by_name: dict[str, list[Path]] = {}
    for d in dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob(f"*{suffix}")):
            if exclude_suffix and f.name.endswith(exclude_suffix):
                continue
            name = f.name[: -len(suffix)]
            by_name.setdefault(name, []).append(f.resolve())
    entries: list[CatalogEntry] = []
    for name in sorted(by_name):
        files = by_name[name]
        roots = [f.parent for f in files]
        shipped_file = next((f for f in files if f.parent in shipped_roots), None)
        entries.append(
            CatalogEntry(
                name=name,
                primary=shipped_file or files[0],
                roots=roots,
                shipped=shipped_file is not None,
                conflict=len(files) > 1,
            )
        )
    return entries


def _abbrev(path: Path) -> str:
    """Home-relative display string for a read root."""
    s = str(path)
    home = str(Path.home())
    return "~" + s[len(home) :] if s.startswith(home) else s


def _catalog_rows(
    subdir: str,
    suffix: str,
    meta_fn,  # Callable[[Path], tuple[dict, bool]]
    *,
    extra_dirs: list[Path] | None = None,
    exclude_suffix: str | None = None,
) -> list[dict]:
    """JSON-serializable rows for a filesystem catalog."""
    rows: list[dict] = []
    for e in _enumerate_catalog(
        subdir, suffix, extra_dirs=extra_dirs, exclude_suffix=exclude_suffix
    ):
        meta, unreadable = meta_fn(e.primary)
        row: dict = {"name": e.name, **meta}
        row["source"] = "conflict" if e.conflict else ("shipped" if e.shipped else "custom")
        row["root"] = str(e.primary.parent)
        if e.conflict:
            row["conflict_roots"] = [str(r) for r in e.roots]
        if unreadable:
            row["unreadable"] = True
        rows.append(row)
    return rows


def _source_cell(row: dict) -> str:
    """Table 'Source' cell from a catalog row."""
    if row["source"] == "conflict":
        roots = ", ".join(_abbrev(Path(r)) for r in row["conflict_roots"])
        return f"⚠ conflict: {roots}"
    if row["source"] == "shipped":
        return "shipped"
    return f"custom ({_abbrev(Path(row['root']))})"


def _render_catalog(
    title: str,
    subdir: str,
    suffix: str,
    meta_cols: list[tuple[str, str]],
    meta_fn,
    as_json: bool,
    *,
    extra_dirs: list[Path] | None = None,
    exclude_suffix: str | None = None,
) -> None:
    rows = _catalog_rows(
        subdir, suffix, meta_fn, extra_dirs=extra_dirs, exclude_suffix=exclude_suffix
    )
    if as_json:
        print(json.dumps(rows, indent=2))
        return
    table = Table(title=title)
    table.add_column("Name", style="cyan")
    for header, _key in meta_cols:
        table.add_column(header)
    table.add_column("Source", style="dim")
    for r in rows:
        cells = [r["name"]]
        for _header, key in meta_cols:
            val = str(r.get(key, "—"))
            cells.append(f"{val} (unreadable)" if r.get("unreadable") else val)
        cells.append(_source_cell(r))
        table.add_row(*cells)
    console.print(table)


def _profile_meta(path: Path) -> tuple[dict, bool]:
    try:
        prof = DeviceProfile.model_validate(yaml.safe_load(path.read_text()))
        return {"nos": prof.kind, "routing": ", ".join(prof.routing or []) or "—"}, False
    except Exception:
        return {"nos": "—", "routing": "—"}, True


def _render_profiles(as_json: bool) -> None:
    _render_catalog(
        "Device Profiles",
        "fabric/profiles",
        ".yaml",
        [("NOS", "nos"), ("Routing", "routing")],
        _profile_meta,
        as_json,
    )


@list_app.command("profiles")
def list_profiles(
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List shipped + custom device profiles resolvable across fabric read roots."""
    _render_profiles(as_json=json_out)


def _render_platforms(as_json: bool) -> None:
    _render_catalog(
        "Platforms",
        "fabric/platforms",
        ".yaml",
        [],
        lambda _path: ({}, False),
        as_json,
    )


@list_app.command("platforms")
def list_platforms(
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List shipped + custom platforms resolvable across fabric read roots."""
    _render_platforms(as_json=json_out)


def _preset_meta(path: Path) -> tuple[dict, bool]:
    try:
        ct = ConfigTemplate.load(path)
        return {"config_path": ct.config_path or "—"}, False
    except Exception:
        return {"config_path": "—"}, True


def _render_presets(as_json: bool) -> None:
    _render_catalog(
        "Presets (config templates)",
        "fabric/configs",
        ".conf.tmpl",
        [("Config path", "config_path")],
        _preset_meta,
        as_json,
    )


def _site_meta(path: Path) -> tuple[dict, bool]:
    from fabricgym._domain.fabric.site import SiteSpec

    try:
        site = SiteSpec.model_validate(yaml.safe_load(path.read_text()))
        return {"where": site.where}, False
    except Exception:
        return {"where": "—"}, True


def _shipped_sites_examples_root() -> Path:
    """In-repo fabric/examples/ tree: shipped reference site pairs live in
    <this>/sites/, distinct from fabric/sites/ (the per-deployment write
    directory `init --site` populates, like fabric/specs vs fabric/profiles).
    Site files carry real hostnames/credential refs, so shipped reference
    pairs are quarantined under examples/ rather than fabric/sites/ directly.

    Always the library's ``fabric/examples``, independent of the configured
    lab dirs — mirrors ``_enumerate_catalog``'s shipped-root detection for
    every other catalog (shipped == library, regardless of lab_dirs config).
    """
    from fabricgym._config.fabric_paths import load_fabric_paths

    return load_fabric_paths().library.fabric_dir / "examples"


def _render_sites(as_json: bool) -> None:
    # `sites/` spans every lab dir and the library — the same
    # `_enumerate_catalog` pattern `list platforms`/`list profiles` use — so
    # user-authored sites written by `init --site` show up here too. The
    # shipped example fabric/site pairs live under fabric/examples/sites/
    # instead, so they're added as an extra root; *.discovered.yaml machine
    # files (`discover` writes sites/<site>.discovered.yaml next to user
    # sites) are skipped.
    _render_catalog(
        "Sites",
        "fabric/sites",
        ".yaml",
        [("Where", "where")],
        _site_meta,
        as_json,
        extra_dirs=[_shipped_sites_examples_root() / "sites"],
        exclude_suffix=".discovered.yaml",
    )


@list_app.command("sites")
def list_sites(
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List shipped + custom sites across fabric read roots; pair one with a fabric spec via `build --site`."""
    _render_sites(as_json=json_out)


def _render_all(as_json: bool) -> None:
    if as_json:
        obj = {
            "templates": _templates_rows(),
            "platforms": _catalog_rows("fabric/platforms", ".yaml", lambda _p: ({}, False)),
            "profiles": _catalog_rows("fabric/profiles", ".yaml", _profile_meta),
            "presets": _catalog_rows("fabric/configs", ".conf.tmpl", _preset_meta),
        }
        print(json.dumps(obj, indent=2))
        return
    _render_templates(as_json=False)
    _render_platforms(as_json=False)
    _render_profiles(as_json=False)
    _render_presets(as_json=False)


@list_app.command("presets")
def list_presets(
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List shipped + custom presets (config templates) across fabric read roots."""
    _render_presets(as_json=json_out)


@list_app.command("templates")
def list_templates(
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List available topology templates and their parameters."""
    _render_templates(as_json=json_out)


@fabric_app.command("init")
def init(
    ctx: typer.Context,
    name: Optional[str] = typer.Argument(
        None, help="Fabric name; becomes the file stem and `fabric:` key."
    ),
    topology: str = typer.Option("clos", "--topology", help="Topology template short name."),
    size: Optional[str] = typer.Option(
        None,
        "--size",
        help=(
            "Template params, merged over the per-topology default; pass only "
            "what you want to change, e.g. spines=4 (clos) or hosts_per_switch=4 "
            "(flat). Param names vary by topology — see 'fabric list templates'."
        ),
    ),
    where: Optional[str] = typer.Option(
        None,
        "--where",
        help=(
            "Platform name: a platform file on the read path (fabricgym fabric list "
            "platforms). Default: containerlab for a fabric, physical for --site."
        ),
    ),
    site: bool = typer.Option(
        False, "--site", help="Scaffold a site file (fabric/sites/<name>.yaml) instead of a fabric."
    ),
    endpoints: Optional[str] = typer.Option(
        None,
        "--endpoints",
        help=(
            "With --site: the traffic endpoints, 'linux-host', 'nic-host' or a chassis "
            "kind (writes an inventory.chassis skeleton)."
        ),
    ),
    lab_dir: Optional[Path] = typer.Option(
        None,
        "--lab-dir",
        help=(
            "Lab repo root to write into, or the workspace root for the shipped library "
            "(required when several lab_dirs are configured)."
        ),
    ),
) -> None:
    """Scaffold a minimal single-file fabric YAML at fabric/specs/<name>.yaml.

    The default (containerlab clos) scaffold runs Linux switches: it builds
    offline and deploys with no extra files or images. Physical/physical-l2 scaffolds include a commented inventory
    skeleton and are shape-only (a real build needs live gear).

    Pass ``--site`` to scaffold a site file at fabric/sites/<name>.yaml instead
    (WHERE a fabric lands: inventory, credentials, gNMI wiring) — pair it with
    a fabric file at build time via ``fabric build <fabric> --site <name>``.
    ``--where`` and ``--endpoints`` shape the site file; ``--topology``/``--size``
    are ignored with ``--site``.
    """
    # Bare `init` (no name): show help rather than a missing-argument error.
    if name is None:
        console.print(ctx.get_help())
        raise typer.Exit()

    target = _write_target(lab_dir)

    if site:
        # A shaped site (Studio always passes both) names its credential store; the
        # bare scaffold stays the commented skeleton the guide's physical path edits.
        shaped = where is not None or endpoints is not None
        where = where or "physical"
        endpoints = endpoints or "linux-host"
        for label, value in (("--where", where), ("--endpoints", endpoints)):
            if not re.fullmatch(r"[a-z0-9-]+", value):
                console.print(f"[bold red]✗ Invalid {label} '{value}'.[/bold red]")
                raise typer.Exit(code=1)
        _init_site(name, target, where, endpoints, shaped=shaped)
        return

    _init_spec(name, target, topology, size, where or "containerlab")


def _init_spec(
    name: str,
    target: Hierarchy,
    topology: str,
    size: Optional[str],
    where: str,
    *,
    report: bool = True,
) -> Path:
    """Scaffold the fabric file at fabric/specs/<name>.yaml and return its path."""
    # Validate the platform name against the platform files this lab reads.
    hints = _scaffold_hints(target)
    if where not in hints:
        console.print(
            f"[bold red]✗ Unknown --where '{where}'.[/bold red] "
            f"Choose one of: {', '.join(sorted(hints))} "
            "(the platform files on this lab's read path)."
        )
        raise typer.Exit(code=1)

    # Validate the topology against the registry.
    try:
        template_defn = _template_registry.get(topology)
    except (KeyError, ValueError) as exc:
        available = sorted(_template_registry.cli_names().keys())
        console.print(f"[bold red]✗ {exc}[/bold red] Available topologies: {available}")
        raise typer.Exit(code=1) from None

    # Resolve size: parse + validate keys when given, else curated default.
    if size is not None:
        try:
            parsed = _parse_params(size)
        except ValueError as exc:
            console.print(
                f"[bold red]✗ Could not parse --size '{size}': {exc}[/bold red] "
                f"Expected comma-separated key=value pairs, e.g. spines=2,leaves=2."
            )
            raise typer.Exit(code=1) from None
        valid_keys = {p.name for p in template_defn.params}
        bad = set(parsed) - valid_keys
        if bad:
            console.print(
                f"[bold red]✗ Unknown --size key(s) {sorted(bad)} for topology "
                f"'{topology}'.[/bold red] Valid params: {sorted(valid_keys)}. "
                f"Param names vary by topology — run 'fabricgym fabric list templates' "
                f"to see each topology's params."
            )
            raise typer.Exit(code=1)
        # Merge over the curated default so a partial --size (e.g. just
        # hosts_per_switch=4) keeps the rest of a buildable shape.
        scaffold_size = {**_scaffold_default_size(template_defn), **parsed}
    else:
        scaffold_size = _scaffold_default_size(template_defn)

    # Refuse to clobber a customized file, but freely overwrite a pristine
    # scaffold (an init that was never edited has nothing to lose).
    out_path = target.fabric_dir / kind_named("fabric-spec").path(fabric=name)
    overwriting_pristine = False
    if out_path.exists():
        if not _is_pristine_scaffold(out_path, hints):
            console.print(
                f"[bold red]✗ {out_path} already exists; refusing to overwrite.[/bold red] "
                f"Pick a new name or remove the file."
            )
            raise typer.Exit(code=1)
        overwriting_pristine = True

    text = _render_fabric_scaffold(name, topology, scaffold_size, where, hint=hints[where])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text)
    if report and overwriting_pristine:
        console.print(f"[green]✓ Replaced untouched scaffold {out_path}[/green]")
    elif report:
        console.print(f"[green]✓ Wrote {out_path}[/green]")
    if report:
        console.print(f"  [dim]Next: fabricgym fabric build {out_path}[/dim]")
    return out_path


def _parse_params(raw: str) -> dict[str, int]:
    params: dict[str, int] = {}
    for pair in raw.split(","):
        key, value = pair.strip().split("=")
        params[key.strip()] = int(value.strip())
    return params


# Curated default `size:` per template short name. The template registry's
# declared param defaults are insufficient for a *useful* scaffold: required
# params (spines/leaves/switches/rails/hosts) carry no default and
# clos.hosts_per_leaf defaults to 0, so registry-derivation alone yields a
# hostless clos. A flat fabric is canonically a single switch.
_DEFAULT_SIZE: dict[str, dict[str, int]] = {
    "clos": {"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
    "flat": {"switches": 1, "hosts_per_switch": 2},
    "point_to_point": {"hosts": 2},
    "rail_optimized": {"rails": 2, "hosts": 2},
}


def _scaffold_hints(target: Hierarchy) -> dict[str, DeployerDefinition | None]:
    """Each platform `init` can scaffold for, with the deployer whose hint it shows.

    The platforms are the platform files on the target's read path (what a
    build there resolves); the hint is the deployer each one names, or None
    when that deployer is not installed or the file does not parse.
    """
    from fabricgym._infrastructure.fabric.deployers import DEPLOYERS

    hints: dict[str, DeployerDefinition | None] = {}
    for d in _scoped_dirs(target):
        for f in sorted((d / "platforms").glob("*.yaml")):
            try:
                mapping = PlatformMapping.model_validate(yaml.safe_load(f.read_text()))
                hints[f.stem] = DEPLOYERS.get(mapping.deployer_name)
            except Exception:  # an invalid file still names a platform; lint reports it
                hints.setdefault(f.stem, None)
    return hints


def _scaffold_default_size(template_defn) -> dict[str, int]:  # TemplateDefinition
    """Curated default `size:` for a template, else derived from its params.

    Curated entries (``_DEFAULT_SIZE``) guarantee a useful, buildable happy
    path. For any template not in the map, fall back to the registry's declared
    param defaults, filling required params (default is ``...``) with ``2``.
    """
    curated = _DEFAULT_SIZE.get(template_defn.name)
    if curated is not None:
        return dict(curated)
    derived: dict[str, int] = {}
    for p in template_defn.params:
        derived[p.name] = 2 if p.default is ... else p.default
    return derived


def _render_fabric_scaffold(
    name: str,
    topology: str,
    size: dict[str, int],
    where: str,
    *,
    hint: DeployerDefinition | None | Literal["default"] = "default",
) -> str:
    """Render the single-file fabric YAML: active body + commented hints.

    The active body always parses as a valid ``FabricSpec`` and never
    declares ``where:`` — the fabric/site split (docs/site/contributing/design/fabric-model.md) moved platform,
    inventory, credentials, and gNMI wiring into a separate site file.
    ``where`` only selects ``hint``, the deployer the platform file names (by
    default, the deployer the platform name implies): its ``scaffold_body``
    (active lines, such as containerlab's Linux ``roles:``) and its commented
    hints. Pair a fabric for anything but the local site with a
    site file and pass it via ``fabricgym fabric build <name> --site <site>``.
    """
    if hint == "default":
        from fabricgym._domain.fabric.platform import default_deployer_for
        from fabricgym._infrastructure.fabric.deployers import DEPLOYERS

        hint = DEPLOYERS.get(default_deployer_for(where))
    size_flow = "{ " + ", ".join(f"{k}: {v}" for k, v in size.items()) + " }"
    lines = [
        f"fabric: {name}",
        f"topology: {topology}",
        f"size: {size_flow}",
    ]
    if hint is not None and hint.scaffold_body:
        lines += hint.scaffold_body.splitlines()
    hint_lines = hint.render_site_hint(where=where, name=name) if hint is not None else []
    if hint_lines:
        lines += ["", *hint_lines]
    return "\n".join(lines) + "\n"


# Site scaffold: a pure function of (name, where, endpoints). Containerlab and
# nic-host sites need no inventory; physical platforms get an inventory
# skeleton, with a chassis block when the endpoints are a chassis kind.
_SITE_HEAD = """\
# Site file: WHERE a fabric lands. Pair with a fabric file at build time:
#   fabricgym fabric build <fabric>.yaml --site {name}
site: {name}
where: {where}{pad}# a platform name: fabricgym fabric list platforms
"""

_SITE_STORE = """\
credentials: {name}{pad}# its credential store: fabricgym credentials init {name}
"""

_SITE_INVENTORY = """\
inventory:
  credentials: {placeholder}   # name in your credentials store
  spines: []               # positional: binds spine1, spine2, ... in order
  leaves: {{}}               # or an explicit map: {{ leaf1: leaf-a.example.com }}
  cables: []               # endpoints use FABRIC node names; or run:
                           #   fabricgym fabric discover <fabric> --site {name}
"""

_SITE_CHASSIS = """\
  chassis:
    kind: {kind}
    host: ""               # chassis address
    credentials: ""        # name in your credentials store
"""

_SITE_TAIL = """\
# nodes:
#   leaf1: {{ gnmi: {{ port: 8080, tls_mode: mtls-verify, credential_ref: leaf1-gnmi }} }}
# addressing:
#   mode: adopt            # allocate | adopt | none (default comes from `where`)
"""


def _render_site_scaffold(
    name: str, where: str = "containerlab", endpoints: str = "linux-host", *, shaped: bool = False
) -> str:
    """The site scaffold. ``shaped`` (--where/--endpoints given): a site with an
    inventory also names its credential store, after the site."""
    text = _SITE_HEAD.format(name=name, where=where, pad=" " * max(1, 20 - len(where)))
    chassis = endpoints not in ("linux-host", "nic-host")
    if where == "nic-host":
        text += 'ssh_host: ""              # user@host of the machine with the NICs\n'
    elif where != "containerlab" or chassis:
        if shaped:
            text += _SITE_STORE.format(name=name, pad=" " * max(1, 14 - len(name)))
        text += _SITE_INVENTORY.format(name=name, placeholder=PLACEHOLDER_LOGIN)
        if chassis:
            text += _SITE_CHASSIS.format(kind=endpoints)
    return text + _SITE_TAIL.format()


def _init_site(
    name: str,
    target: Hierarchy,
    where: str,
    endpoints: str,
    *,
    shaped: bool = False,
    report: bool = True,
) -> Path:
    """Scaffold a minimal site file at fabric/sites/<name>.yaml.

    Mirrors the fabric scaffold's overwrite rule: refuses to clobber a
    customized file, freely overwrites an untouched one (the scaffold is a
    pure function of the arguments, so byte-equality is enough to detect "untouched").
    """
    out_path = target.fabric_dir / kind_named("site").path(site=name)
    text = _render_site_scaffold(name, where, endpoints, shaped=shaped)
    overwriting_pristine = False
    if out_path.exists():
        if out_path.read_text() != text:
            console.print(
                f"[bold red]✗ {out_path} already exists; refusing to overwrite.[/bold red] "
                f"Pick a new name or remove the file."
            )
            raise typer.Exit(code=1)
        overwriting_pristine = True

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text)
    if report and overwriting_pristine:
        console.print(f"[green]✓ Replaced untouched scaffold {out_path}[/green]")
    elif report:
        console.print(f"[green]✓ Wrote {out_path}[/green]")
    if report:
        console.print(f"  [dim]Next: fabricgym fabric build <fabric> --site {name}[/dim]")
    return out_path


def _is_pristine_scaffold(path: Path, hints: dict[str, DeployerDefinition | None]) -> bool:
    """True if ``path`` is byte-identical to a freshly rendered scaffold.

    The scaffold is a pure function of ``(fabric, topology, size)`` and the
    deployer of the ``--where`` a user passed to ``init``, which adds its
    ``scaffold_body`` and commented hints (FabricSpec no longer carries
    ``where``, so it can't be recovered from the file). Brute-force over the platforms ``init`` can
    scaffold for (``hints``): if any of them renders byte-identically, the
    file is untouched.
    """
    from fabricgym._domain.fabric.spec import FabricSpec

    try:
        current = path.read_text()
        spec = FabricSpec.model_validate(yaml.safe_load(current))
    except Exception:
        return False
    return any(
        current == _render_fabric_scaffold(spec.fabric, spec.topology, spec.size, w, hint=h)
        for w, h in hints.items()
    )


def _load_fabric_paths_or_exit() -> FabricPaths:
    """Load fabric paths config; surface malformed-config errors as CLI errors."""
    from fabricgym._config.fabric_paths import FabricPathsError, load_fabric_paths

    try:
        return load_fabric_paths()
    except FabricPathsError as exc:
        console.print(f"[bold red]✗ {exc}[/bold red]")
        raise typer.Exit(code=1) from exc


def _paths() -> FabricPaths:
    return _load_fabric_paths_or_exit()


def _scoped_dirs(h: Hierarchy) -> ScopedReadDirs:
    return _paths().scoped_read_dirs(h)


class _LookupFailed(Exception):
    """An input could not be found, or conflicts with its lab.

    ``str(exc)`` is the plain message; ``markup`` is the Rich line the commands print
    before exiting 1; ``brief`` is what ``build-status`` reports, ``str(exc)`` unless
    the full message is for a terminal (a not-found name's searched directories).
    """

    def __init__(self, plain: str, markup: str, brief: str | None = None) -> None:
        super().__init__(plain)
        self.markup = markup
        self.brief = plain if brief is None else brief


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _exits_on_lookup_failure(fn: Callable[_P, _R]) -> Callable[_P, _R]:
    """Wrap a raising lookup helper: print its message and exit 1, as commands expect."""

    @functools.wraps(fn)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return fn(*args, **kwargs)
        except _LookupFailed as exc:
            console.print(exc.markup)
            raise typer.Exit(code=1) from None

    return wrapper


def _red(plain: str) -> _LookupFailed:
    """A lookup failure printed as a bold red ✗ line."""
    return _LookupFailed(plain, f"[bold red]✗ {escape(plain)}[/bold red]")


def _lookup_write_target(lab_dir: Optional[Path]) -> Hierarchy:
    from fabricgym._config.fabric_paths import LabDirError

    try:
        return _paths().write_target_without_input(lab_dir)
    except LabDirError as exc:
        raise _red(str(exc)) from None


_write_target = _exits_on_lookup_failure(_lookup_write_target)


_LAB_DIR_HELP = (
    "Lab repo root, or the workspace root for the shipped library. An input "
    "inside a lab must match that lab. An input in the "
    "shipped library uses this lab to read and write. For a path outside every "
    "lab dir, or with several lab_dirs and nothing else to pick one, it chooses "
    "the write target."
)


def _lookup_label(
    paths: FabricPaths,
    value: str,
    kind: str,
    label: str,
    *,
    extra_dirs: Iterable[Path] = (),
) -> Path:
    """Resolve one named file; an ambiguous or missing label, or a file anywhere
    claiming a reserved topology name, is a ``_LookupFailed``."""
    from fabricgym._config.fabric_paths import (
        FabricLabelAmbiguous,
        FabricNameCrossHierarchy,
        FabricNameNotFound,
        ReservedTopologyName,
        resolve_label,
    )

    try:
        return resolve_label(paths, value, kind, extra_dirs=extra_dirs)
    except FabricLabelAmbiguous as exc:
        raise _LookupFailed(
            f"Ambiguous {label}: {exc}",
            f"[bold red]✗ Ambiguous {label}:[/bold red] {escape(str(exc))}",
        ) from None
    except FabricNameCrossHierarchy as exc:
        raise _red(f"Could not resolve {label}: {exc}") from None
    except FabricNameNotFound as exc:
        failed = _red(f"Could not resolve {label}: {exc}")
        failed.brief = f"no {label} named '{value}'"
        raise failed from None
    except ReservedTopologyName as exc:
        raise _LookupFailed(str(exc), f"[bold red]✗ {escape(str(exc))}[/bold red]") from None


_resolve_label_or_exit = _exits_on_lookup_failure(_lookup_label)


def _lookup_primary(
    value: str,
    kind: str,
    label: str,
    *,
    extra_dirs: Iterable[Path] = (),
    lab_dir: Optional[Path] = None,
) -> tuple[Path, Hierarchy]:
    """Resolve the command's primary input and the hierarchy it belongs to."""
    paths = _paths()
    path = _lookup_label(paths, value, kind, label, extra_dirs=extra_dirs)
    h = paths.hierarchy_of(path)
    if h is None:
        return path, _lookup_write_target(lab_dir)
    if lab_dir is None:
        return path, h
    chosen = _lookup_write_target(lab_dir)
    if h.is_library:
        # Explicit adoption: a library input read and written through lab L.
        return path, chosen
    if chosen.root != h.root:
        raise _red(f"{label} {path} lives in {h.root}, so --lab-dir {lab_dir} conflicts with it")
    return path, h


_resolve_primary = _exits_on_lookup_failure(_lookup_primary)


def _resolve_in_scope(value: str, kind: str, label: str, h: Hierarchy) -> Path:
    """Resolve a secondary input inside the command's hierarchy (lab + library)."""
    from fabricgym._config.fabric_paths import FabricNameNotFound

    exact = Path(value).expanduser()
    if exact.is_file():
        return exact
    try:
        return resolve_named(kind, value.removesuffix(".yaml"), _scoped_dirs(h))
    except FabricNameConflict as exc:
        console.print(f"[bold red]✗ {label} '{value}' found in multiple roots[/bold red]\n  {exc}")
        raise typer.Exit(code=1) from None
    except FabricNameNotFound as exc:
        console.print(f"[bold red]✗ Could not resolve {label}: {exc}[/bold red]")
        raise typer.Exit(code=1) from None


def _lookup_site_hierarchy(
    site_ref: Optional[str], h: Hierarchy, *, library_input: bool, lab_dir: Optional[Path] = None
) -> Hierarchy:
    """A library input takes the hierarchy of the lab its --site lives in.

    ``h`` is the hierarchy after ``--lab-dir`` was applied. With an explicit
    ``--lab-dir`` on a library input the lab is already chosen, so a site in a
    different lab is a conflict rather than an adoption. For any other input
    the hierarchy is fixed, and a --site path into a different lab dir is an
    error: one command never reads across two lab dirs.
    """
    from fabricgym._config.fabric_paths import FabricNameNotFound

    if not site_ref or site_ref == "local":
        return h
    paths = _paths()
    if not library_input:
        if "/" in site_ref or site_ref.endswith(".yaml"):
            found = paths.hierarchy_of(Path(site_ref))
            if found is not None and not found.is_library and found.root != h.root:
                raise _red(
                    f"site {site_ref} lives in {found.root}, but this command's "
                    f"hierarchy is {h.root}. One command never reads across two lab dirs; "
                    f"move or copy the site into the same lab."
                )
        return h
    if "/" in site_ref or site_ref.endswith(".yaml"):
        site_path = Path(site_ref)
    else:
        every = ScopedReadDirs([*paths.fabric_dirs(), _shipped_sites_examples_root()])
        try:
            site_path = resolve_named("sites", site_ref, every)
        except FabricNameConflict as exc:
            raise _LookupFailed(
                f"site '{site_ref}' found in multiple roots\n  {exc}",
                f"[bold red]✗ site '{site_ref}' found in multiple roots[/bold red]\n  {exc}",
            ) from None
        except FabricNameNotFound:
            return h  # load_site_spec reports the normal not-found error
    found = paths.hierarchy_of(site_path)
    if found is None or found.is_library:
        return h
    if lab_dir is not None and found.root != h.root:
        raise _red(
            f"--lab-dir {lab_dir} selects {h.root}, but site '{site_ref}' lives in {found.root}"
        )
    return found


_adopt_site_hierarchy = _exits_on_lookup_failure(_lookup_site_hierarchy)


def _site_read_dirs(read_dirs: ScopedReadDirs) -> ScopedReadDirs:
    """``read_dirs`` plus the shipped-examples root, for site label resolution.

    ``load_site_spec`` resolves a bare label via ``resolve_named("sites", ref,
    read_dirs)``, i.e. ``<root>/sites/<ref>.yaml`` for each root. Shipped
    example sites live under ``fabric/examples/sites/`` (see
    ``_shipped_sites_examples_root``), so the extra root passed here is
    ``fabric/examples`` (``resolve_named`` appends ``sites`` itself) — this
    must agree with ``_render_sites``'s ``extra_dirs`` so that anything
    ``list sites`` shows also resolves via ``--site <label>``. The scope's
    ``elsewhere`` is kept so a site living in another lab dir is reported as such.
    """
    examples_root = _shipped_sites_examples_root()
    dirs = list(read_dirs) if examples_root in read_dirs else [*read_dirs, examples_root]
    return ScopedReadDirs(dirs, elsewhere=read_dirs.elsewhere)


def _lookup_site(site_ref: str, site_read_dirs: ScopedReadDirs):
    """Load a site file; an ambiguous, missing or cross-lab site is a ``_LookupFailed``."""
    from fabricgym._domain.fabric.site import load_site_spec

    try:
        return load_site_spec(site_ref, read_dirs=site_read_dirs)
    except (FabricNameConflict, FileNotFoundError) as exc:
        raise _red(f"site '{site_ref}': {exc}") from None


_load_site_or_exit = _exits_on_lookup_failure(_lookup_site)


def _resolve_output(value: str, kind: str, h: Hierarchy) -> Path:
    """Resolve an --output argument: bare label → <h>/<kind>/<label>.yaml.

    Full paths (containing '/' or ending in '.yaml'), and absolute paths,
    are returned as-is. Bare labels are placed inside the hierarchy's
    ``kind`` directory with a .yaml extension.
    """
    p = Path(value)
    if p.is_absolute() or "/" in value or value.endswith(".yaml"):
        return p
    return h.fabric_dir / kind / f"{value}.yaml"


def _discover_profiles_from_binding(
    role_binding: RoleBinding, read_dirs: list[Path]
) -> tuple[dict[str, DeviceProfile], dict[str, Path]]:
    """Resolve each profile the binding references by name across read_dirs."""
    needed_names: set[str] = set(role_binding.defaults.values())
    for override in role_binding.overrides.values():
        needed_names.add(override.profile)

    profiles: dict[str, DeviceProfile] = {}
    profile_paths: dict[str, Path] = {}
    for name in sorted(needed_names):
        try:
            path = resolve_named("profiles", name, read_dirs)
        except FabricNameConflict as exc:
            console.print(
                f"[bold red]✗ Profile '{name}' found in multiple roots[/bold red]\n  {exc}\n"
                f"  Rename one — a custom variant takes a new name, it does not shadow another."
            )
            raise typer.Exit(code=1) from None
        except FileNotFoundError as exc:
            console.print(
                f"[bold red]✗ Could not find profile '{name}'[/bold red]\n  {exc}\n"
                f"  Hint: add the profile to a fabric/profiles/ dir (or a configured fabric read root)."
            )
            raise typer.Exit(code=1) from None
        data = yaml.safe_load(path.read_text())
        profiles[name] = DeviceProfile.model_validate(data)
        profile_paths[name] = path
    return profiles, profile_paths


def _unmanaged_addressing_note(
    link_addresses: list[Any], platform_mapping: "PlatformMapping", platform_name: str
) -> str | None:
    """Declared per-link IPs on a ``source: none`` platform stay in the bound
    topology as design intent but are never configured — endpoints own their
    addressing at run time. Say so at build time instead of letting the
    deploy stage discard them silently."""
    if not link_addresses or platform_mapping.addressing.source != "none":
        return None
    return (
        f"note: {len(link_addresses)} declared link IP(s) kept in the bound topology as "
        f"design intent; platform '{platform_name}' (addressing: none) will not configure "
        "them — endpoints own their addressing at run time"
    )


def _print_binding_table(inventory: "PhysicalInventory") -> None:
    """Print the fabric-name -> host binding table for a physical `build`.

    Called only when `resolve_spec` produced an inventory (a physical-family
    site); local/containerlab builds have no hosts to bind and print nothing.
    """
    rows = sorted(
        ((name, node) for name, node in inventory.nodes.items() if node.host),
        key=lambda r: r[0],
    )
    if not rows:
        return
    console.print("  Binding:")
    for name, node in rows:
        addr = f" ({node.control_address})" if node.control_address else ""
        suffix = f" (gnmi: {node.gnmi.tls_mode.value})" if node.gnmi is not None else ""
        console.print(f"    {name} → {node.host}{addr}{suffix}")


@fabric_app.command("import")
def import_(
    source: str = typer.Argument(..., help="clab topology YAML or a lab's topology-data.json"),
    output_name: Optional[str] = typer.Option(
        None, "-o", "--name", help="Fabric name (default: lab name)"
    ),
    emit_site: bool = typer.Option(False, "--emit-site", help="Also scaffold a containerlab site."),
    role: list[str] = typer.Option([], "--role", help="GLOB=ROLE classification override."),
    include: list[str] = typer.Option(
        [], "--include", help="NODE=ROLE: keep a node that would otherwise be skipped."
    ),
    no_verbatim_config: bool = typer.Option(
        False,
        "--no-verbatim-config",
        help="Drop startup-configs instead of preserving them verbatim.",
    ),
    directory: Optional[str] = typer.Option(
        None,
        "--directory",
        help="Output root directory (default: the lab dir chosen by --lab-dir).",
    ),
    lab_dir: Optional[Path] = typer.Option(
        None,
        "--lab-dir",
        help=(
            "Lab repo root to write into, or the workspace root for the shipped library "
            "(required when several lab_dirs are configured)."
        ),
    ),
) -> None:
    """Import a containerlab topology (clab.yml or topology-data.json) as a fabric spec.

    Converts nodes/links into an explicit-topology FabricSpec, classifying
    each node's role from its clab group, name pattern, or an explicit
    --role/--include override. Anything that can't be carried over
    losslessly (sidecar nodes, non-fabric links, remote startup-configs) is
    reported as a "skipped"/"not carried over" line rather than silently
    dropped.
    """
    from fabricgym._application.clab_importer import import_lab
    from fabricgym._infrastructure.clab_import.parser import (
        ClabImportError,
        parse_clab_yaml,
        parse_topology_data,
    )

    if directory and lab_dir is not None:
        console.print("[bold red]✗ --directory and --lab-dir are mutually exclusive[/bold red]")
        raise typer.Exit(code=1)

    src = Path(source)
    if not src.exists():
        typer.echo(f"error: source file not found: {src}", err=True)
        raise typer.Exit(1)
    text = src.read_text()
    try:
        lab = parse_topology_data(text) if src.suffix == ".json" else parse_clab_yaml(text)
    except ClabImportError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc

    def _pairs(items: list[str], flag: str) -> dict[str, str]:
        pairs: dict[str, str] = {}
        for item in items:
            if "=" not in item:
                spec = "NODE=ROLE" if flag == "--include" else "GLOB=ROLE"
                typer.echo(f"error: {flag} takes {spec}, got {item!r}", err=True)
                raise typer.Exit(1)
            k, v = item.split("=", 1)
            pairs[k] = v
        return pairs

    def _read_cfg(ref: str) -> str:
        if "://" in ref:
            raise FileNotFoundError(ref)
        cfg_path = src.parent / ref
        if not cfg_path.exists():
            raise FileNotFoundError(f"startup-config not found: {cfg_path}")
        return cfg_path.read_text()

    try:
        result = import_lab(
            lab,
            name=output_name,
            role_overrides=_pairs(role, "--role"),
            includes=_pairs(include, "--include"),
            keep_configs=not no_verbatim_config,
            read_startup_config=_read_cfg,
            emit_site=emit_site,
        )
    except (ValueError, FileNotFoundError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc

    # With --directory: flat layout (out/<name>.yaml, out/<name>.configs/,
    # out/sites/...) — pinned by existing tests. Without it: write into the
    # same specs/sites dirs `init` uses, so a bare-label `fabric build <name>`
    # can resolve what `import` just wrote.
    if directory:
        fabric_out_dir = Path(directory)
        site_out_dir = fabric_out_dir / kind_named("site").dir
    else:
        target = _write_target(lab_dir)
        fabric_out_dir = target.fabric_dir / kind_named("fabric-spec").dir
        site_out_dir = target.fabric_dir / kind_named("site").dir
    fabric_out_dir.mkdir(parents=True, exist_ok=True)
    fabric_name = result.fabric["fabric"]
    fabric_path = fabric_out_dir / f"{fabric_name}.yaml"
    fabric_text = yaml.safe_dump(result.fabric, sort_keys=False)
    for node, hint in result.hints.items():
        fabric_text = fabric_text.replace(f"- name: {node}\n", f"- name: {node}  # {hint}\n")
    for loss in result.losses:
        fabric_text += f"# not carried over: {loss}\n"
    # Self-check: the hint/loss comment post-processing must still parse.
    yaml.safe_load(fabric_text)
    fabric_path.write_text(fabric_text)

    for node, blob in result.configs.items():
        cfg_path = fabric_out_dir / f"{fabric_name}.configs" / f"{node}.cfg"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(blob)
    site_path: Path | None = None
    site_name = ""
    if result.site is not None:
        site_name = result.site["site"]
        site_path = site_out_dir / f"{site_name}.yaml"
        site_path.parent.mkdir(parents=True, exist_ok=True)
        site_path.write_text(yaml.safe_dump(result.site, sort_keys=False))

    graph = result.fabric["graph"]
    typer.echo(f"imported {len(graph['nodes'])} nodes, {len(graph['links'])} links → {fabric_path}")
    if result.configs:
        typer.echo(
            f"startup-configs: preserved verbatim for {len(result.configs)} node(s) "
            f"→ {fabric_name}.configs/"
        )
    if "addressing" in result.fabric:
        typer.echo(f"addressing: {len(result.fabric['addressing']['links'])} link IPs preserved")
    if site_path is not None:
        typer.echo(f"site: {site_name} scaffolded → {site_path}")
    for loss in result.losses:
        typer.echo(f"  skipped: {loss}")


class _BuildRefused(ValueError):
    """A build the spec's own content rules out (not a lookup failure)."""


def _build_bound_full(
    spec: str,
    site_label: str,
    *,
    name: Optional[str],
    lab_dir: Optional[Path],
    paths: FabricPaths,
    output: Optional[str] = None,
):
    """Resolve and build in memory; nothing is written.

    A missing, ambiguous or cross-lab input raises ``_LookupFailed``; a spec the
    resolver or builder rejects raises ``ValueError`` (``FabricNameConflict``,
    ``FileNotFoundError`` and ``_BuildRefused`` included).
    Returns ``(bound, out_path, resolved_spec)``.
    """
    from fabricgym._application.fabric_build import build_topology
    from fabricgym._application.fabric_resolver import (
        check_kinds_buildable,
        resolve_spec,
        stamp_addressing_source,
        stamp_convergence,
        stamp_credentials,
        stamp_plugins,
        stamp_ssh_host,
    )

    spec_path, h = _lookup_primary(
        spec,
        "specs",
        "spec",
        extra_dirs=[paths.library.fabric_dir / "examples"],
        lab_dir=lab_dir,
    )
    h = _lookup_site_hierarchy(
        site_label,
        h,
        library_input=paths.library.contains(spec_path),
        lab_dir=lab_dir,
    )
    read_dirs = _scoped_dirs(h)
    site_read_dirs = _site_read_dirs(read_dirs)
    site = _lookup_site(site_label, site_read_dirs)
    discovered = _existing_discovered(site.site, site_read_dirs)
    # A platform or profile the spec/site names that is missing, ambiguous or in
    # another lab dir, or a spec the resolver rejects (pydantic's ValidationError
    # is a ValueError), propagates to the caller.
    rs = resolve_spec(spec_path, site=site, read_dirs=read_dirs, discovered=discovered)
    from fabricgym._domain.fabric.builtin import is_reserved

    if is_reserved(rs.name):
        # The bound file is named after the spec's fabric even when --name renames
        # the topology inside it, so a reserved fabric name is refused either way.
        raise _BuildRefused(
            f"fabric '{rs.name}' in {spec_path} is reserved "
            "for the built-in localhost topology; rename the fabric (and its file)"
        )
    profiles, _profile_paths = _discover_profiles_from_binding(rs.role_binding, read_dirs)
    spec_params: dict[str, int | str] = dict(rs.params)

    bound = build_topology(
        name=name or rs.name,
        template_defn=rs.template_defn,
        params=spec_params,
        role_binding=rs.role_binding,
        profiles=profiles,
        platform_name=rs.platform_name,
        platform_mapping=rs.platform_mapping,
        inventory=rs.inventory,
        binding_label=rs.binding_label,
        config_read_dirs=read_dirs,
        link_addresses=rs.link_addresses,
    )
    bound = stamp_convergence(bound, site)
    bound = stamp_credentials(bound, site)
    bound = stamp_plugins(bound, site)
    bound = stamp_ssh_host(bound, site)
    bound = stamp_addressing_source(bound, site)
    bound = bound.model_copy(update={"site": None if site.site == LOCAL_SITE else site.site})
    from fabricgym._infrastructure.fabric.bound_validation import (
        check_kinds_mapped,
        validate_bundles,
        validate_counter_poll,
        validate_qos_vocabulary,
        validate_strict_convergence,
    )

    check_kinds_buildable((n.kind for n in bound.nodes), rs.platform_mapping)
    check_kinds_mapped(bound.nodes, rs.platform_mapping)
    validate_bundles(bound, deployer=rs.platform_mapping.deployer_name)
    validate_strict_convergence(bound)
    validate_qos_vocabulary(bound)
    validate_counter_poll(bound)
    bound_rel = kind_named("bound-topology").path(fabric=rs.name, site=site.site)
    out_path = _resolve_output(output, "bound", h) if output else h.fabric_dir / bound_rel
    return bound, out_path, rs


def _build_bound(
    spec: str,
    site_label: str,
    *,
    name: Optional[str],
    lab_dir: Optional[Path],
    paths: FabricPaths,
) -> tuple[BoundTopology, Path]:
    """The bound ``build`` would write for ``spec`` at ``site_label``, and its default path."""
    bound, out_path, _rs = _build_bound_full(
        spec, site_label, name=name, lab_dir=lab_dir, paths=paths
    )
    return bound, out_path


@fabric_app.command()
def build(
    spec: str = typer.Argument(
        ..., help="Single-file FabricSpec (path, or label resolved in fabric/specs/)."
    ),
    site_ref: str = typer.Option(
        "local", "--site", help="Site label (sites/<name>.yaml in a fabric path) or path."
    ),
    output: Optional[str] = typer.Option(None, help="Output label or path"),
    name: Optional[str] = typer.Option(None, help="Topology name (default: spec fabric name)"),
    lab_dir: Optional[Path] = typer.Option(None, "--lab-dir", help=_LAB_DIR_HELP),
    print_: bool = typer.Option(
        False, "--print", help="Print the bound file build would write; write nothing."
    ),
) -> None:
    """Build a BoundTopology from a fabric spec and a site file.

    Resolves the spec offline and writes the BoundTopology. For
    ``source: adopt`` physical fabrics, L3 is left unadopted — run
    ``fabricgym fabric adopt --topology <bound> --credentials <store> --apply``
    afterward to populate it from live devices.
    """
    from fabricgym._validation.topology_lint import TopologyLinter

    if print_ and output is not None:
        raise typer.BadParameter("--print writes nothing, so it cannot be combined with --output")
    # With --print stdout carries only the file, so errors go to stderr.
    out = Console(stderr=True) if print_ else console
    try:
        bound, out_path, rs = _build_bound_full(
            spec, site_ref, name=name, lab_dir=lab_dir, paths=_paths(), output=output
        )
    except _LookupFailed as exc:
        out.print(exc.markup)
        raise typer.Exit(code=1) from None
    except _BuildRefused as exc:
        out.print(f"[bold red]✗ {escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None
    except (FabricNameConflict, FileNotFoundError, ValueError) as exc:
        out.print(f"[bold red]✗ {escape(str(exc))}[/bold red]")
        raise typer.Exit(code=1) from None
    if print_:
        sys.stdout.write(
            TopologyLinter().with_modeline(bound.to_yaml_text(), "bound_topology", out_path)
        )
        return
    out_path.parent.mkdir(parents=True, exist_ok=True)
    bound.save_yaml(out_path)
    TopologyLinter().fix_modeline(out_path, "bound_topology")
    console.print(f"Built topology saved to {out_path}")
    note = _unmanaged_addressing_note(rs.link_addresses, rs.platform_mapping, rs.platform_name)
    if note:
        console.print(note)
    if rs.inventory is not None:
        _print_binding_table(rs.inventory)


def _has_l3(bound: BoundTopology) -> bool:
    """Whether any node carries addressing that ``build`` leaves empty for ``source: adopt``.

    The bound does not record the addressing source, so ``adopted`` means "has L3
    that a rebuild would drop". A hand-edited bound for a ``source: none`` site
    that gained addresses reads ``adopted`` too.
    """
    return any(
        n.bgp_asn is not None
        or n.router_id is not None
        or any(i.ip is not None or i.prefix_len is not None for i in n.interfaces)
        for n in bound.nodes
    )


def _without_absolute_paths(bound: BoundTopology) -> BoundTopology:
    """``bound`` with the fields a moved lab changes blanked (for comparison only)."""
    return bound.model_copy(
        update={
            "site_dir": None,
            "nodes": [
                n.model_copy(update={"initial_config": None, "config_source": None})
                for n in bound.nodes
            ],
        }
    )


def _bound_status(path: Path, lab_dir: Optional[Path], paths: FabricPaths) -> dict[str, Any]:
    """One ``build-status`` row: does rebuilding ``path`` reproduce it."""
    from fabricgym._domain.fabric.layout import parse_bound_label

    row: dict[str, Any] = {
        "path": str(path),
        "label": path.stem,
        "fabric": "",
        "site": "",
        "status": "unresolvable",
        "reason": None,
    }
    try:
        fabric, site = parse_bound_label(path.stem)
    except ValueError as exc:
        row["reason"] = str(exc)
        return row
    row["fabric"], row["site"] = fabric, site
    try:
        existing = BoundTopology.load_yaml(path)
    except Exception as exc:  # any unreadable or invalid file is a row, not a crash
        row.update(status="error", reason=str(exc))
        return row
    if (existing.site or LOCAL_SITE) != site:
        row["reason"] = (
            f"the file says site {existing.site or LOCAL_SITE!r}, its name says {site!r}"
        )
        return row
    home = paths.hierarchy_of(path)
    pick = lab_dir or (home.root if home is not None and not home.is_library else None)
    try:
        rebuilt, _out = _build_bound(fabric, site, name=existing.name, lab_dir=pick, paths=paths)
    except _LookupFailed as exc:
        row["reason"] = exc.brief
        return row
    except (FabricNameConflict, FileNotFoundError) as exc:
        row["reason"] = str(exc)
        return row
    except Exception as exc:  # the resolver or builder rejected the spec
        row.update(status="error", reason=str(exc))
        return row
    if _has_l3(existing) and not _has_l3(rebuilt):
        row["status"] = "adopted"
    elif existing.content_hash() == rebuilt.content_hash():
        row["status"] = "current"
    elif (
        _without_absolute_paths(existing).content_hash()
        == _without_absolute_paths(rebuilt).content_hash()
    ):
        row.update(status="stale", reason="absolute paths differ")
    else:
        row["status"] = "stale"
    return row


@fabric_app.command("build-status")
def build_status(
    bound: list[str] = typer.Argument(
        None, help="Bound files (path or label). Default: every bound file in the lab."
    ),
    lab_dir: Optional[Path] = typer.Option(None, "--lab-dir", help=_LAB_DIR_HELP),
) -> None:
    """Report whether each bound file is what `build` would write today.

    Prints JSON rows ``{path, label, fabric, site, status, reason}`` sorted by
    path. ``status`` is ``current``, ``stale`` (the spec, site or a template
    changed; ``reason`` is ``absolute paths differ`` when only the lab's
    location did), ``adopted`` (live L3 data that a rebuild would drop),
    ``unresolvable`` (no spec or site to rebuild from) or ``error``. Writes
    nothing; exits 0 whatever the statuses.
    """
    paths = _paths()
    if bound:
        files = []
        for value in bound:
            given = Path(value).expanduser()
            files.append(
                given
                if given.is_file()
                else _resolve_label_or_exit(paths, value, "bound", "bound file")
            )
    else:
        h = _write_target(lab_dir) if lab_dir is not None else paths.library
        files = list((h.fabric_dir / kind_named("bound-topology").dir).glob("*.yaml"))
    rows = [_bound_status(p, lab_dir, paths) for p in dict.fromkeys(files)]
    rows.sort(key=lambda r: r["path"])
    print(json.dumps(rows, indent=2))


@fabric_app.command(name="drift")
def drift_check(
    topology: str = typer.Option(
        ...,
        "--topology",
        "-t",
        help="Bound topology label (resolves against fabric/bound/) or path",
    ),
    credentials: str | None = typer.Option(
        None,
        "--credentials",
        help="Credentials name or path; defaults to bound.credentials",
    ),
    quiet: bool = typer.Option(
        False,
        "--quiet",
        "-q",
        help="Suppress informational warnings (e.g. unexpected switch-port IPs "
        "on a `source: none` platform).",
    ),
    desired: bool = typer.Option(
        False,
        "--desired",
        help="Also check desired-state (L2/QoS/interface) drift for sonic/linux nodes.",
    ),
    deployed: str | None = typer.Option(
        None,
        "--deployed",
        help="Deployed-topology label or path; enables full-file attestation drift "
        "for strict nodes using its stashed baselines.",
    ),
    lab_dir: Optional[Path] = typer.Option(None, "--lab-dir", help=_LAB_DIR_HELP),
) -> None:
    """Verify hostnames + LLDP neighbors + L3 IPs on physical hardware match the bound topology.

    Read-only. Runs the same DriftChecker that gates ``fabricgym fabric deploy``. Use this
    to confirm a bound still matches reality before pushing config, or to
    diagnose post-recabling issues. ``fabric discover`` covers a strict subset
    of these checks (cable plant only) and may be retired in favor of
    drift.

    ``--desired`` adds a separate, opt-in check: it rebuilds the L2/QoS/
    interface desired state (the same NodeDesiredState the deploy path
    would apply) and diffs it against live state, independent of the
    hostname/LLDP/L3 checks above. That check is owned-scope only.

    ``--deployed <label-or-path>`` widens it for ``convergence: strict``
    SONiC nodes: using the render anchors that deploy stashed in the given
    deployed topology, it re-renders each node's whole-file target and
    diffs it against the live config_db — the same renderer and differ the
    deploy path attests with, so drift and deploy can never disagree.
    """
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._infrastructure.fabric.addressing import address_plan_from_bound

    if deployed is not None and not desired:
        console.print(
            "[bold red]✗ --deployed requires --desired (it widens the "
            "desired-state check to full-file attestation).[/bold red]"
        )
        raise typer.Exit(code=1)

    topology_path, h = _resolve_primary(topology, "bound", "topology", lab_dir=lab_dir)
    bound = BoundTopology.load_yaml(topology_path)
    try:
        drift_needs = _deployer_needs(bound.platform, _scoped_dirs(h))
    except typer.BadParameter as exc:
        console.print(f"[bold red]✗ {exc.message}[/bold red]")
        raise typer.Exit(code=1) from None
    if "inventory" not in drift_needs:
        console.print(
            f"[bold red]✗ drift requires a physical platform; "
            f"bound has '{bound.platform}'[/bold red]"
        )
        raise typer.Exit(code=1)

    # The addressing source decides whether the L3 sub-check runs at all
    # (skipped on `source: none`, L2-only labs). The site's `mode:`, recorded
    # in the bound at build, wins; only without one is the platform file read.
    addressing_source: str | None = bound.addressing_source
    try:
        if addressing_source is None:
            platform_path = resolve_named("platforms", bound.platform, _scoped_dirs(h))
            addressing_block = yaml.safe_load(platform_path.read_text()).get("addressing", {})
            if isinstance(addressing_block, dict):
                addressing_source = addressing_block.get("source")
    except FabricNameConflict as exc:
        console.print(
            f"[bold red]✗ Platform '{bound.platform}' found in multiple roots — {exc}[/bold red]"
        )
        raise typer.Exit(code=1) from None
    except FileNotFoundError:
        # Do NOT fall through with addressing_source=None: that silently
        # assumes the platform manages L3, so an L2-only lab (source: none)
        # trips the L3 gate below and the error blames the bound file
        # instead of the unresolved platform. Say what actually happened.
        searched = ", ".join(str(d) for d in _scoped_dirs(h)) or "(none)"
        console.print(
            f"[bold red]✗ Platform '{bound.platform}' not found on the fabric "
            f"read path.[/bold red]\n"
            f"  Searched: {searched}\n"
            "  drift needs it to read `addressing.source`, which decides whether "
            "the L3 completeness check applies at all.\n"
            "  The shipped `fabric/platforms/` live in the workspace's `fabric/`; "
            "run `fabricgym setup verify` to see which workspace is in use "
            "(lab repos are reached via `lab_dirs` in its `config/labs.yaml`)."
        )
        raise typer.Exit(code=1) from None

    from fabricgym._infrastructure.fabric.bound_validation import (
        BoundL3Incomplete,
        validate_bound_l3,
    )

    # No bundle check here: drift is read-only, build and deploy already
    # refuse bundles core cannot deploy, and the deployer that decides it is
    # not derivable from a custom platform's name.
    try:
        validate_bound_l3(bound, addressing_source=addressing_source)
    except BoundL3Incomplete as exc:
        console.print(f"[bold red]✗ {exc}[/bold red]")
        raise typer.Exit(code=1) from None

    cred_label = credentials or bound.credentials
    if cred_label is None:
        console.print(
            "[bold red]✗ No credentials available: bound has none embedded "
            "and --credentials not passed.[/bold red]"
        )
        raise typer.Exit(code=1)
    cred_path = _resolve_in_scope(cred_label, "credentials", "credentials", h)
    cred_store = CredentialStore.load_yaml(cred_path)

    # Filter to nodes the matcher actually bound to physical gear. Hosts and any
    # other unresolved nodes get skipped with a warning — drift-check is a
    # read-only diagnostic, not a deploy gate, so partial binds shouldn't abort.
    bound_for_check, skipped = _filter_bound_for_drift_check(bound)
    for node_name, reason in skipped:
        console.print(f"  [yellow]⚠ Skipping {node_name}: {reason}[/yellow]")

    if not bound_for_check.nodes:
        console.print(
            "[bold red]✗ No bound nodes to check; "
            "every node was skipped for missing host or credential_ref.[/bold red]"
        )
        raise typer.Exit(code=1)

    try:
        executors, adapters = build_node_executors(bound_for_check, cred_store)
    except ValueError as exc:
        console.print(f"[bold red]✗ {exc}[/bold red]")
        raise typer.Exit(code=1) from None

    # Desired-state check is independent of addressing_source (it covers
    # L2/QoS/interface config, not the fabric L3 plan), so it runs once here
    # ahead of the source-specific branches below.
    #
    # Build the desired state from the FULL bound, mirroring the L3 plan
    # below: peer lookups (e.g. L2 VLAN-member classification by peer role)
    # must resolve across the full topology, not just the filtered iteration
    # set, or a filtered-out host peer causes a false-negative/phantom diff.
    # verify_desired only iterates nodes present in executors, so this is safe.
    if desired:
        checker = DriftChecker()
        desired_drift = list(checker.verify_desired(bound, executors, adapters))
        if deployed is not None:
            # Full-file attestation needs the frozen render anchors a prior
            # deploy stashed; without them there is no target to render, so
            # the operator must name the deployed topology explicitly.
            try:
                desired_drift.extend(
                    checker.verify_attestation(
                        bound, executors, adapters, _stashed_deploy_baselines(deployed, h)
                    )
                )
            except ValueError as exc:
                # The renderer refuses anchors the bound outgrew (e.g. a port
                # absent from the stashed PORT table). Report it as a check
                # failure, not a traceback — drift is a diagnostic.
                console.print(f"[bold red]✗ Could not render attestation target:[/bold red]\n{exc}")
                raise typer.Exit(code=1) from None
        if desired_drift:
            console.print("[bold red]✗ Desired-state drift detected:[/bold red]")
            for line in desired_drift:
                console.print(f"  [red]{line}[/red]")
            raise typer.Exit(code=1)

    if addressing_source == "none":
        # No L3 plan to check against. Run hostname + LLDP only; then issue
        # a single bulk L3 probe per switch and warn (unless --quiet) on any
        # configured IP, since `source: none` declares the leaf is L2-only.
        try:
            DriftChecker().verify(bound_for_check, executors, adapters, address_plan=None)
        except ValueError as exc:
            console.print(f"[bold red]✗ Drift detected:[/bold red]\n{exc}")
            raise typer.Exit(code=1) from None
        if not quiet:
            from fabricgym._domain.fabric.graph import NodeRole

            unexpected: list[str] = []
            for node in bound_for_check.nodes:
                if node.role == NodeRole.HOST or node.name not in executors:
                    continue
                bound_iface_names = {iface.name for iface in node.interfaces}
                observed = adapters[node.name].discover_all_interface_l3(executors[node.name])
                for iface_name, (ip, prefix) in observed.items():
                    if iface_name in bound_iface_names:
                        unexpected.append(f"{node.name}:{iface_name} → {ip}/{prefix}")
            if unexpected:
                console.print(
                    "  [yellow]⚠ source: none expects L2-only switch ports, but "
                    f"{len(unexpected)} bound interface(s) have configured IPs:[/yellow]"
                )
                for line in unexpected:
                    console.print(f"      [yellow]{line}[/yellow]")
                console.print("    [dim]This is informational; pass --quiet to suppress.[/dim]")
        checks = "hostname + LLDP; L3 skipped: source: none"
        if desired:
            checks += " + desired-state"
        if deployed is not None:
            checks += " + attestation"
        console.print(
            f"[green]✓ Drift check passed: "
            f"{len(bound_for_check.nodes)} nodes, {len(bound_for_check.links)} links "
            f"({checks})[/green]"
        )
        return

    # Build address plan from the FULL bound's embedded L3 fields.
    # The L3 check itself only reads endpoints present in bound_for_check.
    plan = address_plan_from_bound(bound)

    try:
        DriftChecker().verify(
            bound_for_check,
            executors,
            adapters,
            address_plan=plan,
        )
    except ValueError as exc:
        console.print(f"[bold red]✗ Drift detected:[/bold red]\n{exc}")
        raise typer.Exit(code=1) from None

    checks = "hostname + LLDP + L3"
    if desired:
        checks += " + desired-state"
    if deployed is not None:
        checks += " + attestation"
    console.print(
        f"[green]✓ Drift check passed: "
        f"{len(bound_for_check.nodes)} nodes, {len(bound_for_check.links)} links "
        f"({checks})[/green]"
    )


def _filter_bound_for_drift_check(
    bound: BoundTopology,
) -> tuple[BoundTopology, list[tuple[str, str]]]:
    """Drop nodes without host/credential_ref and any links that touch them.

    Returns (filtered_bound, skipped) where *skipped* is a list of
    (node_name, reason) pairs for surfacing to the operator.
    """
    keep: set[str] = set()
    skipped: list[tuple[str, str]] = []
    for node in bound.nodes:
        if not node.host:
            skipped.append((node.name, "no host bound (matcher gap)"))
            continue
        if not node.credential_ref:
            skipped.append((node.name, "no credential_ref"))
            continue
        keep.add(node.name)

    kept_nodes = [n for n in bound.nodes if n.name in keep]
    kept_links = [lk for lk in bound.links if lk.src_node in keep and lk.dst_node in keep]
    return bound.model_copy(update={"nodes": kept_nodes, "links": kept_links}), skipped


def _stashed_deploy_baselines(deployed: str, h: Hierarchy) -> dict[str, Any]:
    """Frozen render anchors from a deployed topology the operator named.

    Unlike ``_prior_deploy_baselines`` (which probes a deploy's own output
    path and tolerates absence), an unusable ``--deployed`` is a hard error:
    attesting nothing would read as "no drift".
    """
    from fabricgym._domain.fabric.deployed import DeployedTopology

    path = _resolve_in_scope(deployed, "deployed", "deployed", h)
    try:
        topology = DeployedTopology.load_yaml(path)
    except Exception as exc:
        console.print(f"[bold red]✗ Could not load deployed topology {path}: {exc}[/bold red]")
        raise typer.Exit(code=1) from None
    baselines = _baselines_from_stash(topology)
    if not baselines:
        console.print(
            f"  [yellow]⚠ {path} has no stashed deploy baselines "
            "(deployed before they were recorded, or an all-permissive fabric); "
            "full-file attestation is skipped for every node.[/yellow]"
        )
    return baselines


# ---------------------------------------------------------------------------
# `fabric precheck` (formerly `validate fabric`) — pre-flight validation
# ---------------------------------------------------------------------------


@fabric_app.command("precheck")
def precheck(
    topology: str = typer.Option(
        ...,
        "--topology",
        "-t",
        help="Deployed topology label (resolves against fabric/deployed/) or path",
    ),
    check_pfc: bool = typer.Option(
        False,
        "--check-pfc",
        help="Check PFC configuration (for RDMA fabrics)",
    ),
    lab_dir: Optional[Path] = typer.Option(None, "--lab-dir", help=_LAB_DIR_HELP),
):
    """
    Pre-flight network fabric configuration validation.

    Checks:
    - MTU consistency across fabric nodes
    - Link speed uniformity
    - PFC configuration (if --check-pfc or RDMA transport detected)

    Exit code 0 = all checks pass, 1 = issues found.

    Example:
        fabricgym fabric precheck --topology fabric/bound/containerlab-linux-bgp.yaml
        fabricgym fabric precheck -t build/my-topology.yaml --check-pfc
    """
    from fabricgym._cli.run_execution import detect_topology_type
    from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

    topology_path, h = _resolve_primary(topology, "deployed", "topology", lab_dir=lab_dir)
    topo_type = detect_topology_type(topology_path)
    if topo_type == "deployed":
        try:
            topo = DeployedTopology.load_yaml(topology_path)
        except Exception as e:
            console.print(f"[bold red]Error:[/bold red] Failed to load topology: {e}")
            raise typer.Exit(code=1) from None
        if topo.state == DeploymentState.DESTROYED:
            console.print(
                f"[yellow]Warning: topology was destroyed at {topo.destroyed_at}. "
                "Validation results may not reflect current state.[/yellow]\n"
            )
    else:
        console.print(
            f"[bold red]Error:[/bold red] fabric precheck requires a DeployedTopology YAML "
            f"(got type '{topo_type}'). Deploy first with 'fabricgym fabric deploy'."
        )
        raise typer.Exit(code=1)

    from fabricgym._validation.fabric import FabricValidator

    validator = FabricValidator()
    result = validator.validate(topo, check_pfc=check_pfc)

    if result.valid and not result.warnings:
        console.print("[bold green]FABRIC OK[/bold green]")
        console.print("[dim]All pre-flight checks passed.[/dim]")
    elif result.valid:
        console.print("[bold green]FABRIC OK[/bold green] (with warnings)")
    else:
        console.print("[bold red]FABRIC ISSUES FOUND[/bold red]")

    if result.errors:
        console.print(f"\n[red]Errors ({len(result.errors)}):[/red]")
        for error in result.errors:
            console.print(f"  [red]x[/red] {error}")

    if result.warnings:
        console.print(f"\n[yellow]Warnings ({len(result.warnings)}):[/yellow]")
        for warning in result.warnings:
            console.print(f"  [yellow]![/yellow] {warning}")

    raise typer.Exit(code=0 if result.valid else 1)


# ---------------------------------------------------------------------------
# `fabric deploy` (moved from deploy_cmd.deploy)
# ---------------------------------------------------------------------------


def _warn_strict_nodes(bound: BoundTopology) -> None:
    """Strict nodes config-reload only as attestation fallback — warn that
    the possibility exists; deploy proceeds regardless."""
    strict_nodes = [
        n.name
        for n in bound.nodes
        if n.convergence == "strict" and capabilities_for_kind(n.kind).strict
    ]
    if not strict_nodes:
        return
    names = ", ".join(strict_nodes)
    typer.echo(
        f"NOTE: strict convergence on {len(strict_nodes)} node(s) ({names}): if "
        "attestation finds the switch differs from the intended config, deploy "
        "falls back to a config reload (dataplane disrupted, counters cleared)"
    )


def _refuse_stale_deploy(output_path: Path, bound_name: str, force: bool) -> None:
    """Refuse to deploy over a prior undestroyed deploy with captured baselines (docs/site/contributing/design/desired-state-deploy.md#deploy-stash).

    A malformed or missing existing file is not this guard's concern — the
    deploy proceeds and lets the rest of the command surface any real problem.
    """
    if force or not output_path.exists():
        return

    from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

    try:
        existing = DeployedTopology.load_yaml(output_path)
    except Exception:
        return

    baselines = existing.platform_stash.get("physical", {}).get("config_baselines")
    # FAILED (a deploy that got partway through before a later node's
    # failure -- see DeployPartialFailure) is just as "undestroyed" as
    # DEPLOYED: it can carry real applied_ops/config_baselines for nodes
    # that already had a forced overwrite pushed, and those must be
    # destroyed/restored before anything re-deploys over them.
    if existing.state != DeploymentState.DESTROYED and baselines:
        typer.echo(
            f"A previous deploy of '{bound_name}' has not been destroyed "
            "(captured baselines exist). Destroy it first, or pass --force to "
            "re-deploy over it.",
            err=True,
        )
        raise typer.Exit(code=1)


def _prior_hostnames(output_path: Path) -> dict[str, str]:
    """Recorded hostnames from a prior deploy at this output path (any state)."""
    if not output_path.exists():
        return {}

    from fabricgym._domain.fabric.deployed import DeployedTopology

    try:
        existing = DeployedTopology.load_yaml(output_path)
    except Exception:
        return {}
    return {n.name: n.hostname for n in existing.nodes if n.hostname}


def _baselines_from_stash(deployed: DeployedTopology) -> dict[str, Any]:
    """Render anchors out of a deployed topology's physical stash.

    ``config_baselines`` is the pre-rename key; both the deploy path and the
    drift path read through here so they agree on what an anchor is.
    """
    stash = deployed.platform_stash.get("physical", {})
    baselines: dict[str, Any] = stash.get("deploy_baselines") or stash.get("config_baselines", {})
    return baselines


def _prior_deploy_baselines(output_path: Path) -> dict[str, Any]:
    """Frozen render anchors from a prior deploy at this output path."""
    if not output_path.exists():
        return {}
    from fabricgym._domain.fabric.deployed import DeployedTopology

    try:
        existing = DeployedTopology.load_yaml(output_path)
    except Exception:
        return {}
    return _baselines_from_stash(existing)


def _confirm_permissive_initial_config(
    bound: BoundTopology, output_path: Path, *, yes: bool = False
) -> None:
    """Spec 2026-07-28: initial_config under permissive is almost always
    unnecessary (permissive records the switch's own config). Warn loudly and
    confirm; on yes, the file + law is recorded as baseline with NO reload."""
    if _prior_deploy_baselines(output_path):
        return  # not a first deploy; initial_config is inert
    nodes = [n.name for n in bound.nodes if n.initial_config and n.convergence == "permissive"]
    if not nodes:
        return
    typer.echo(
        f"WARNING: initial_config is set on permissive node(s) {', '.join(nodes)}. "
        "This is usually unnecessary — permissive would simply record the "
        "switch's own config as baseline. If you meant to enforce the file, "
        "you want convergence: strict. Proceeding records file+spec as the "
        "baseline WITHOUT applying or reloading the file."
    )
    if yes:
        return
    if not _stdin_is_terminal():
        # Nobody can answer: hand the decision back to the caller (a calling
        # tool shows this warning and reruns with --yes).
        raise typer.Exit(code=EXIT_NEEDS_ACCEPTANCE)
    typer.confirm("Continue with permissive + initial_config?", abort=True)


@fabric_app.command("deploy")
def deploy(
    topology: str = typer.Option(
        ...,
        "--topology",
        "-t",
        help="Bound topology label (resolves against fabric/bound/) or path",
    ),
    output: str = typer.Option(
        ...,
        "--output",
        "-o",
        help="Output label or path (label resolves to fabric/deployed/<label>.yaml)",
    ),
    ssh_host: Optional[str] = typer.Option(
        None,
        "--ssh-host",
        help="SSH target (user@host or host) for a platform whose deployer drives one host "
        "(such as nic-host); overrides the site's ssh_host. Ignored for other platforms.",
    ),
    credentials: Optional[str] = typer.Option(
        None,
        "--credentials",
        help="Credentials label or path; defaults to bound.credentials (overrides config default)",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help=(
            "Proceed past drift on source: adopt platforms (pushes the bound's L3 plan "
            "over divergent state), and bypass the stale-deploy refusal (re-deploy over "
            "a previous deploy that has not been destroyed)."
        ),
    ),
    rebless_baseline: bool = typer.Option(
        False,
        "--rebless-baseline",
        help=(
            "Strict nodes only: re-capture the switch's out-of-scope config as "
            "the new frozen baseline instead of failing attestation against the "
            "old one. Use after a deliberate out-of-band change."
        ),
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help=(
            "Accept the permissive + initial_config warning without asking. "
            "Does not bypass any other refusal."
        ),
    ),
    lab_dir: Optional[Path] = typer.Option(None, "--lab-dir", help=_LAB_DIR_HELP),
) -> None:
    """Deploy a BoundTopology to its target platform."""
    topology_path, h = _resolve_primary(topology, "bound", "topology", lab_dir=lab_dir)
    output_path = _resolve_output(output, kind_named("deployed-topology").dir, h)
    bound = BoundTopology.load_yaml(topology_path)
    ssh_host = ssh_host or bound.ssh_host
    _validate_deploy_inputs(bound, ssh_host, _scoped_dirs(h))
    _warn_strict_nodes(bound)
    if rebless_baseline and not any(
        n.convergence == "strict" and capabilities_for_kind(n.kind).strict for n in bound.nodes
    ):
        typer.echo("✗ --rebless-baseline: no strict-convergence nodes in this bound", err=True)
        raise typer.Exit(code=1)
    _refuse_stale_deploy(output_path, bound.name, force)
    _confirm_permissive_initial_config(bound, output_path, yes=yes)

    if credentials is not None and bound.credentials is not None:
        # One source of truth: the bound's embedded label came from the site
        # file at build time. An explicit flag on top is a conflict, not an
        # override — silently preferring either would leave the loser's
        # intent invisible in the deployed artifact.
        typer.echo(
            f"✗ --credentials {credentials!r} conflicts with the bound's embedded "
            f"credentials label {bound.credentials!r} (stamped from the site file "
            "at build). Drop the flag, or change the site's `credentials:` and "
            "rebuild.",
            err=True,
        )
        raise typer.Exit(code=1)

    cred_label = credentials or bound.credentials
    cred_path: Optional[Path] = None
    if cred_label is not None:
        cred_path = _resolve_in_scope(cred_label, "credentials", "credentials", h)

    cred_store: Optional[CredentialStore] = None
    if cred_path is not None:
        cred_store = CredentialStore.load_yaml(cred_path)
    elif "credentials" in _deployer_needs(bound.platform, _scoped_dirs(h)):
        from fabricgym._config.settings import get_settings

        settings = get_settings()
        if settings.credentials_file:
            cred_store = CredentialStore.load_yaml(Path(settings.credentials_file))

    deployer = _load_deployer(
        bound.platform,
        credential_store=cred_store,
        ssh_host=ssh_host,
        read_dirs=_scoped_dirs(h),
    )
    typer.echo(f"Deploying {bound.name} to {bound.platform}...")
    from fabricgym._config.settings import ConfigError
    from fabricgym._infrastructure.fabric.drift_checker import DriftError
    from fabricgym._infrastructure.fabric.managed_ssh import SSHConnectFailure
    from fabricgym._infrastructure.fabric.physical_deployer import (
        DeployAttestationHalt,
        DeployDriftHalt,
        DeployPartialFailure,
        DeployValidationHalt,
        PhysicalPlatformDeployer,
    )

    try:
        if isinstance(deployer, PhysicalPlatformDeployer):
            deployed = deployer.deploy(
                bound,
                force=force,
                prior_hostnames=_prior_hostnames(output_path),
                prior_baselines=_prior_deploy_baselines(output_path),
                rebless_baseline=rebless_baseline,
            )
        else:
            deployed = deployer.deploy(bound)
    except (
        DeployAttestationHalt,
        DeployDriftHalt,
        DeployValidationHalt,
        ConfigError,
        DriftError,
        SSHConnectFailure,
    ) as exc:
        # All are expected halts with nothing left to restore: post-apply
        # attestation/verify mismatch on a zero-writes deploy
        # (DeployAttestationHalt — after partial writes it arrives wrapped
        # in DeployPartialFailure instead), adopt-mode L3 drift
        # (DeployDriftHalt, --force-overridable), pre-write bound/platform
        # validation (DeployValidationHalt, fix the spec or profile),
        # pre-flight hostname/LLDP/L3 mismatch (DriftError, fix the lab or
        # the site file), and a node dropping SSH connections even after
        # the executor's retries (SSHConnectFailure — same partial-write
        # wrapping). ConfigError is a missing setting (for example no SSH
        # user without a terminal to ask on). Print the message, no traceback.
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(code=1) from None
    except DeployPartialFailure as exc:
        # At least one node's write already landed before a later node
        # failed. Persist the partial (state=FAILED) topology now -- it
        # carries the applied_ops/config_baselines (including `before`
        # values for forced overwrites) needed to restore what was already
        # changed. Without this, that record only ever existed in memory.
        output_path.parent.mkdir(parents=True, exist_ok=True)
        exc.partial_topology.save_yaml(output_path)
        from fabricgym._validation.topology_lint import TopologyLinter

        TopologyLinter().fix_modeline(output_path, "deployed_topology")
        typer.echo(
            f"✗ Deploy failed partway through: {exc}\n"
            f"Partial state saved to {output_path} — some nodes were already "
            "changed. Destroy it to restore them before retrying.",
            err=True,
        )
        _echo_deploy_failure_hint(exc, bound.platform, _scoped_dirs(h))
        raise typer.Exit(code=1) from None
    except Exception as exc:
        # An unexpected failure keeps its own error and exit code; the hint
        # says what the deploy may have left behind. Nothing is rolled back.
        _echo_deploy_failure_hint(exc, bound.platform, _scoped_dirs(h))
        raise

    if credentials is not None:
        # bound.credentials is None here (the conflict guard above fired
        # otherwise): persist the operator's explicit store choice so `run`
        # finds it in the deployed artifact without needing the flag.
        deployed = deployed.model_copy(update={"credentials": credentials})

    typer.echo("Checking fabric connectivity...")
    if _check_connectivity(deployed, credential_store=cred_store):
        typer.echo("Fabric connectivity: OK")
    else:
        typer.echo("Warning: cross-leaf connectivity check failed (routing may not be configured)")
    typer.echo("Measuring fabric bandwidth...")
    probe = _probe_bandwidth(deployed, credential_store=cred_store)
    if probe.gbps is not None:
        deployed = deployed.model_copy(update={"measured_bandwidth_gbps": probe.gbps})
        typer.echo(f"Measured bandwidth: {probe.gbps:.1f} Gbps")
    else:
        typer.echo(f"Warning: bandwidth not measured: {probe.problem}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    deployed.save_yaml(output_path)
    from fabricgym._validation.topology_lint import TopologyLinter

    TopologyLinter().fix_modeline(output_path, "deployed_topology")
    typer.echo(f"Deployed topology saved to {output_path}")


# ---------------------------------------------------------------------------
# `fabric discover` (moved from inventory.discover) + helpers
# ---------------------------------------------------------------------------


def _diff_cable_plants(
    existing: list,  # list[InventoryLink]
    discovered: list,  # list[InventoryLink]
) -> tuple[list, list]:
    """Return (added, removed) -- cables in discovered not in existing, and vice versa.

    Comparison is by the unordered pair of endpoints.
    """

    def _key(lk):
        a = (lk.a[0], lk.a[1])
        b = (lk.b[0], lk.b[1])
        return frozenset({a, b})

    existing_keys = {_key(lk): lk for lk in existing}
    discovered_keys = {_key(lk): lk for lk in discovered}
    added = [discovered_keys[k] for k in discovered_keys.keys() - existing_keys.keys()]
    removed = [existing_keys[k] for k in existing_keys.keys() - discovered_keys.keys()]
    return added, removed


def _precheck_ixos_lldp_peer_info(inv, cred_store) -> bool:
    """Verify every ixos chassis has lldp-peer-info enabled; offer to enable
    any that don't. Returns ``True`` if discover may proceed.

    A disabled chassis is unrecoverable without the operator's consent
    because flipping the flag restarts IxServer (observed at ~5–6 min
    of data-plane flap in the lab). On decline we hard-fail with an
    actionable message; on accept we run the enable, poll until the
    chassis reports READY again, then re-check.
    """
    from fabricgym._infrastructure.fabric.ixos_cli import (
        enable_lldp_peer_info,
        precheck_inventory_chassis,
        wait_for_chassis_up,
    )

    results = precheck_inventory_chassis(inv, cred_store)
    if not results:
        return True

    for r in results:
        if r.error is not None:
            console.print(
                f"  [yellow]Warning: could not verify lldp-peer-info on chassis "
                f"'{r.chassis_tag}' ({r.host}): {r.error}[/yellow]"
            )
        elif r.enabled is None:
            console.print(
                f"  [yellow]Warning: lldp-peer-info status on chassis "
                f"'{r.chassis_tag}' ({r.host}) returned unparseable output; "
                "proceeding without verification.[/yellow]"
            )

    disabled = [r for r in results if r.enabled is False]
    if not disabled:
        return True

    for r in disabled:
        console.print(
            f"\n[bold yellow]lldp-peer-info is DISABLED on chassis "
            f"'{r.chassis_tag}' (host {r.host}).[/bold yellow]\n"
            "  Discover cannot detect chassis-side cabling until it is enabled.\n"
            "  [bold]Enabling it triggers an IxServer restart on the chassis; "
            "data-plane ports flap for ~5–6 minutes.[/bold]"
        )
    if not typer.confirm("\nEnable lldp-peer-info now?", default=False):
        console.print(
            "[bold red]Aborting discover.[/bold red] Enable manually via the "
            "chassis CLI (`set lldp-peer-info enabled`) and re-run."
        )
        return False

    cred_store_lookup = cred_store
    for r in disabled:
        # r.cred_ref is populated by precheck_inventory_chassis (it handles
        # both expanded nodes and node_groups). Falls back to looking up via
        # inventory only for the (very rare) older code paths that might
        # produce a ChassisCheck without cred_ref.
        cred_ref = r.cred_ref or inv.credentials_for(r.sibling_key)
        credential = cred_store_lookup[cred_ref]
        console.print(f"  [dim]Enabling lldp-peer-info on '{r.chassis_tag}' ({r.host})...[/dim]")
        try:
            enable_lldp_peer_info(r.host, credential)
        except Exception as exc:
            console.print(
                f"[bold red]Failed to enable lldp-peer-info on '{r.chassis_tag}': {exc}[/bold red]"
            )
            return False
        console.print(
            f"  [dim]Waiting for chassis '{r.chassis_tag}' to come back READY "
            "(up to 10 minutes)...[/dim]"
        )
        if not wait_for_chassis_up(r.host, credential):
            console.print(
                f"[bold red]Chassis '{r.chassis_tag}' did not return to READY within "
                "10 minutes; please verify manually and re-run discover.[/bold red]"
            )
            return False
        console.print(f"  [green]Chassis '{r.chassis_tag}' is READY.[/green]")

    # Re-check to confirm the flag took effect.
    recheck = precheck_inventory_chassis(inv, cred_store)
    still_disabled = [r for r in recheck if r.enabled is False]
    if still_disabled:
        tags = ", ".join(r.chassis_tag for r in still_disabled)
        console.print(
            f"[bold red]lldp-peer-info still reads disabled on: {tags}. "
            "Investigate manually and re-run.[/bold red]"
        )
        return False
    return True


def _chassis_link_to_inline(lk, inv_g):
    """Rewrite a discovered link's chassis endpoint (an expanded node key) back to
    the inline ``[chassis_ref, port_id]`` form.

    ``resolve_to_links`` emits chassis endpoints as ``(expanded_key, port_id)``
    where ``inv_g.nodes[expanded_key].chassis`` is the chassis tag and
    ``port_id`` is the single owned port. The discovered file must store the
    inline form so that ``resolve_inventory`` materializes chassis hosts
    uniformly (driven by iterating cables for ``node_name == chassis_ref``).
    """
    from fabricgym._domain.fabric.inventory import InventoryLink

    def fix(end):
        key, port = end[0], end[1]
        node = inv_g.nodes.get(key)
        if node is not None and node.chassis:
            return (node.chassis, port)
        return (key, port)

    return InventoryLink(a=fix(lk.a), b=fix(lk.b))


def _resolve_discovered_path(site_name: str, read_dirs: list[Path]) -> Optional[Path]:
    """Resolve ``sites/<site_name>.discovered.yaml`` across ``read_dirs``.

    Mirrors ``resolve_named``'s conflict ethos: zero matches -> ``None`` (no
    discovered file yet), exactly one -> that path, more than one -> a loud
    ``FabricNameConflict`` naming every path. A discovered file is tool-owned
    and must have exactly one authoritative copy across the configured read
    roots — silently preferring the first root would let a committed lab-repo
    copy of ``sites/<site>.discovered.yaml`` be shadowed without warning.
    """
    rel = kind_named("site-discovered").path(site=site_name)
    matches = [p for base in read_dirs if (p := base / rel).is_file()]
    if len(matches) > 1:
        joined = ", ".join(str(m) for m in matches)
        raise FabricNameConflict(
            f"{rel} resolves in multiple roots: {joined}. "
            f"Remove or consolidate the stale copy — a discovered file must be unique "
            f"across read roots, it is never silently shadowed by search order."
        )
    return matches[0] if matches else None


def _existing_discovered(site_name: str, read_dirs: list[Path]):
    from fabricgym._domain.fabric.discovered import SiteDiscovered

    try:
        p = _resolve_discovered_path(site_name, read_dirs)
    except FabricNameConflict as exc:
        console.print(f"[bold red]✗ {exc}[/bold red]")
        raise typer.Exit(code=1) from None
    return SiteDiscovered.load_yaml(p) if p is not None else None


def _write_discovered(
    site_name, discovered_links, host_observed, *, apply, force, read_dirs, out_dir: Path
):
    from fabricgym._domain.fabric.discovered import SiteDiscovered, discovered_path
    from fabricgym._domain.fabric.inventory import InventoryLink

    prior = _existing_discovered(site_name, read_dirs)
    # Safe to re-resolve without the FabricNameConflict try/except: the call
    # above already raised (and exited) if the discovered file were
    # ambiguous across read_dirs, so this can only return None or one path.
    prior_path = _resolve_discovered_path(site_name, read_dirs)
    prior_links = [InventoryLink.model_validate(c) for c in (prior.cables if prior else [])]
    added, removed = _diff_cable_plants(prior_links, discovered_links)
    cable_bootstrap = not prior_links and bool(added)

    prior_vrf = prior.vrf if prior else {}
    vrf_bootstrap = any(k not in prior_vrf for k, v in host_observed.items() if v)
    bootstrap = cable_bootstrap or vrf_bootstrap

    if added or removed:
        console.print(f"  [yellow]Cable diff:[/yellow]  +{len(added)}  -{len(removed)}")

    if removed and not force:
        console.print(
            "[bold red]ERROR: Cable plant shrinkage detected. Use --force to apply "
            "anyway.[/bold red]\n  Often port flapping or LLDP down, not real recabling."
        )
        raise typer.Exit(code=1)

    if not apply and not bootstrap and prior is not None:
        console.print("  [dim]Run with --apply to write changes.[/dim]")
        return

    if bootstrap and not apply:
        console.print("  [dim]Bootstrap: writing discovered facts without --apply.[/dim]")

    p = discovered_path(site_name, out_dir)
    if prior_path is not None and prior_path != p:
        console.print(
            f"[bold red]✗ The existing discovered file is at {prior_path}, outside this "
            f"command's hierarchy ({out_dir}). Move it into {p.parent} and re-run.[/bold red]"
        )
        raise typer.Exit(code=1)
    discovered = SiteDiscovered(
        cables=[lk.model_dump(mode="json") for lk in discovered_links],
        vrf={k: v for k, v in host_observed.items() if v},
    )
    discovered.save_yaml(p)
    console.print(f"  [dim]Wrote discovered facts to {p}[/dim]")


@fabric_app.command("discover")
def discover(
    spec: str = typer.Argument(
        ..., help="Single-file FabricSpec (path, or label in fabric/specs/)."
    ),
    site_ref: str = typer.Option(
        "local", "--site", help="Site label (sites/<name>.yaml in a fabric path) or path."
    ),
    credentials: str = typer.Option(
        ..., "--credentials", help="Credentials name or path (resolves against fabric/credentials/)"
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help=(
            "Write the refreshed sites/<site>.discovered.yaml. Implied on the "
            "first discover (no discovered file yet)."
        ),
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Allow --apply when the new cable plant is strictly smaller",
    ),
    lab_dir: Optional[Path] = typer.Option(None, "--lab-dir", help=_LAB_DIR_HELP),
) -> None:
    """Probe a physical fabric's cable plant (LLDP) + host VRF map and record them.

    Reads the spec + site, probes the declared switches, and writes the
    discovered cable plant + per-host VRF to the visible
    sites/<site>.discovered.yaml (commit it to the lab repo), which the
    offline `fabric build` consumes. Live probing lives here, not in build.
    """
    from fabricgym._application.fabric_resolver import (
        load_platform_mapping,
        resolve_inventory,
        resolve_spec_model,
        resolve_template_and_graph,
    )
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.graph import NodeRole

    spec_path, h = _resolve_primary(
        spec,
        "specs",
        "spec",
        extra_dirs=[_paths().library.fabric_dir / "examples"],
        lab_dir=lab_dir,
    )
    h = _adopt_site_hierarchy(
        site_ref,
        h,
        library_input=_paths().library.contains(spec_path),
        lab_dir=lab_dir,
    )
    read_dirs = _scoped_dirs(h)
    site_read_dirs = _site_read_dirs(read_dirs)
    try:
        spec_model = resolve_spec_model(spec_path)
    except ValueError as exc:
        console.print(f"[bold red]✗ {exc}[/bold red]")
        raise typer.Exit(code=1) from None
    site = _load_site_or_exit(site_ref, site_read_dirs)
    if site.where == "containerlab" or site.inventory is None:
        console.print(
            "[bold red]✗ Nothing to discover: site is not a physical fabric "
            "(pass --site pointing at a site with `where: physical | physical-l2` "
            "and an inventory).[/bold red]"
        )
        raise typer.Exit(code=1)

    _, graph = resolve_template_and_graph(spec_model)
    try:
        role_defaults = load_platform_mapping(site.where, read_dirs).role_defaults
    except (FabricNameConflict, FileNotFoundError, ValueError) as exc:
        console.print(f"[bold red]✗ {exc}[/bold red]")
        raise typer.Exit(code=1) from None

    credentials_path = _resolve_in_scope(credentials, "credentials", "credentials", h)
    cred_store = CredentialStore.load_yaml(credentials_path)

    # --- chassis branch (Task 3) ---
    # Handled first: a chassis fabric on a fresh discover has no cable plant yet,
    # so the normal resolve_inventory (below) would hit the chassis-gated "no
    # cables" error. Here we synthesize a switch-only inventory (chassis stripped)
    # to drive the LLDP probe, derive the chassis ports from the leaves' neighbor
    # tables, and expand the chassis node group onto it.
    chassis = site.inventory.chassis
    if chassis is not None:
        from fabricgym._application.fabric_resolver import _kind_of
        from fabricgym._domain.fabric.inventory import InventoryNodeGroup

        # Switch-only inventory: clears the chassis so the cable-plant gate
        # doesn't fire. The chassis ports are observed via leaf LLDP, not cables.
        switch_inv_spec = site.inventory.model_copy(update={"chassis": None, "cables": []})
        site_switch_only = site.model_copy(update={"inventory": switch_inv_spec})
        try:
            inv = resolve_inventory(
                spec_model,
                site_switch_only,
                graph,
                role_defaults=role_defaults,
                read_dirs=read_dirs,
            )
        except (FabricNameConflict, FileNotFoundError) as exc:
            console.print(f"[bold red]✗ {exc}[/bold red]")
            raise typer.Exit(code=1) from None
        if inv is None:
            raise typer.Exit(code=1)

        chassis_host = chassis.host
        sysname = chassis.sysname or chassis_host.split(".", 1)[0]
        if sysname[:1].isdigit() and chassis.sysname is None:
            console.print(
                "[bold red]✗ chassis.host looks like an IP; set chassis.sysname "
                "to the chassis LLDP system name.[/bold red]"
            )
            raise typer.Exit(code=1)
        chassis_ref = chassis_host.split(".", 1)[0]

        # Phase 1: probe the switches (the chassis is never SSHed; its ports are
        # enumerated from the leaves' LLDP neighbor tables by sysname).
        if not _precheck_ixos_lldp_peer_info(inv, cred_store):
            raise typer.Exit(code=1)
        try:
            raw = probe_all_lldp(inv, cred_store)
        except (RuntimeError, ValueError) as exc:
            console.print(f"[bold red]ERROR: Discovery failed:[/bold red]\n  {exc}")
            raise typer.Exit(code=1) from None
        ports_by_sysname = observed_chassis_ports(raw)
        observed = ports_by_sysname.get(sysname.lower(), set())
        if not observed:
            console.print(
                f"[bold red]✗ No chassis ports observed for sysname {sysname!r} "
                "in leaf LLDP. Check cabling / lldp-peer-info.[/bold red]"
            )
            raise typer.Exit(code=1)

        # Phase 2: synthesize the node group now that we know the observed port
        # count (port_count is required + gt=0), expand it, and resolve links.
        port_count = int(chassis.port_count or len(observed))
        group = InventoryNodeGroup(
            role=NodeRole.HOST,
            host=chassis_host,
            sysname=chassis.sysname,
            kind=_kind_of(chassis.kind),  # keysight-aresone -> ixos
            credentials=(
                chassis.credentials
                if chassis.credentials is not None
                else site.inventory.credentials
            ),
            chassis=chassis_ref,
            port_count=port_count,
        )
        inv_g = inv.model_copy(update={"node_groups": {chassis_ref: group}})
        try:
            inv_g, msgs = inv_g.expand_node_groups(ports_by_sysname)
        except ValueError as exc:
            console.print(f"[bold red]ERROR: Discovery failed:[/bold red]\n  {exc}")
            raise typer.Exit(code=1) from None
        for m in msgs:
            console.print(f"  [cyan]{m}[/cyan]")
        discovered_links = [
            _chassis_link_to_inline(lk, inv_g) for lk in resolve_to_links(inv_g, raw)
        ]
        chassis_host_observed: dict[str, dict[str, str]] = {}  # ixos ports have no SSH VRF
        _write_discovered(
            site.site,
            discovered_links,
            chassis_host_observed,
            apply=apply,
            force=force,
            read_dirs=site_read_dirs,
            out_dir=h.fabric_dir,
        )
        return

    # --- non-chassis physical fabric ---
    # Synthesize the node set from the spec + site (+ any existing discovered
    # facts). No chassis, so resolve_inventory won't hit the cable-plant gate.
    try:
        inv = resolve_inventory(
            spec_model,
            site,
            graph,
            role_defaults=role_defaults,
            read_dirs=read_dirs,
            discovered=_existing_discovered(site.site, site_read_dirs),
        )
    except (FabricNameConflict, FileNotFoundError) as exc:
        # A role profile that is missing, ambiguous or in another lab dir.
        console.print(f"[bold red]✗ {exc}[/bold red]")
        raise typer.Exit(code=1) from None
    if inv is None:
        raise typer.Exit(code=1)

    # --- switch-to-switch cable probe ---
    try:
        discovered_links = discover_for_inventory(inv, cred_store)
    except (RuntimeError, ValueError) as exc:
        console.print(f"[bold red]ERROR: Discovery failed:[/bold red]\n  {exc}")
        raise typer.Exit(code=1) from None

    # --- host VRF probe (skip ixos + missing/mTLS creds) ---
    host_observed: dict[str, dict[str, str]] = {}
    for inv_key, inv_node in inv.nodes.items():
        if inv_node.role != NodeRole.HOST:
            continue
        try:
            if inv.kind_for(inv_key) == "ixos":
                continue
            cred_ref = inv.credentials_for(inv_key)
        except ValueError:
            continue
        if cred_ref not in cred_store:
            continue
        cred = cred_store[cred_ref]
        if isinstance(cred, GnmiMtlsCredential):
            continue
        executor = ManagedSSHExecutor(
            host=inv_node.control_address or inv_node.host, credential=cred
        )
        try:
            host_observed[inv_key] = probe_host_vrfs(executor)
        except Exception as exc:  # noqa: BLE001
            console.print(f"  [yellow]Warning: host {inv_key} VRF probe failed: {exc}[/yellow]")

    _write_discovered(
        site.site,
        discovered_links,
        host_observed,
        apply=apply,
        force=force,
        read_dirs=site_read_dirs,
        out_dir=h.fabric_dir,
    )


# ---------------------------------------------------------------------------
# `fabric cleanup` (moved from cleanup.topology) + cleanup registration
# ---------------------------------------------------------------------------


def _stashed_ssh_host(deployed: DeployedTopology) -> Optional[str]:
    """The SSH host deploy recorded, under the stash key of the platform name."""
    stash = deployed.platform_stash.get(deployed.platform, {})
    host = stash.get("ssh_host") if isinstance(stash, dict) else None
    return host if isinstance(host, str) else None


def _cleanup_credential_store(
    deployed: DeployedTopology, credentials: Optional[str], h: Hierarchy
) -> Optional[CredentialStore]:
    """The credential store `cleanup fabric -t` uses: --credentials, else the
    deployed file's embedded label, else (for a deployer that needs credentials)
    settings' credentials_file."""
    if credentials is not None:
        credentials_path = _resolve_in_scope(credentials, "credentials", "credentials", h)
        return CredentialStore.load_yaml(credentials_path)
    if deployed.credentials:
        # Embedded label on the deployed topology — resolve via fabric/credentials/.
        cred_path = _resolve_in_scope(deployed.credentials, "credentials", "credentials", h)
        return CredentialStore.load_yaml(cred_path)
    if "credentials" in _deployer_needs(
        deployed.platform, _scoped_dirs(h), recorded=deployed.deployer
    ):
        # Legacy fallback for physical topologies that pre-date the embedded label.
        from fabricgym._config.settings import get_settings

        settings = get_settings()
        if settings.credentials_file:
            return CredentialStore.load_yaml(Path(settings.credentials_file))
    return None


def _print_destroy_plan(
    topology: str, *, credentials: Optional[str], force: bool, lab_dir: Optional[Path]
) -> None:
    """`cleanup fabric -t X --plan`: JSON on stdout, everything else on stderr.

    Logging and Rich output that resolving the file and building the
    deployer may produce goes to stderr, so stdout is only the plan.
    """
    import contextlib
    import sys

    plan_out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        payload = _destroy_plan_payload(
            topology, credentials=credentials, force=force, lab_dir=lab_dir
        )
    plan_out.write(json.dumps(payload, indent=2) + "\n")
    plan_out.flush()


def _destroy_plan_payload(
    topology: str, *, credentials: Optional[str], force: bool, lab_dir: Optional[Path]
) -> dict[str, Any]:
    """What `cleanup fabric -t topology` would do, built by the deployer's
    own `plan_destroy` (the steps its destroy runs). Reads local files only."""
    from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
    from fabricgym._infrastructure.fabric.destroy_plan import DestroyStep

    topology_path, h = _resolve_primary(topology, "deployed", "topology", lab_dir=lab_dir)
    deployed = DeployedTopology.load_yaml(topology_path)

    def result(steps: list[DestroyStep]) -> dict[str, Any]:
        return {
            "deployed": topology,
            "platform": deployed.platform,
            "steps": [step.to_json() for step in steps],
        }

    def refuse(reason: str) -> dict[str, Any]:
        return result([DestroyStep(node=None, action="refuse", summary=reason)])

    if deployed.state == DeploymentState.DESTROYED:
        destroyed_at = deployed.destroyed_at or "an unknown time"
        return refuse(
            f"Topology was already destroyed at {destroyed_at}; cleanup refuses to run again."
        )
    try:
        needs = _deployer_needs(deployed.platform, _scoped_dirs(h), recorded=deployed.deployer)
        cred_store = _cleanup_credential_store(deployed, credentials, h)
    except typer.BadParameter as exc:
        return refuse(f"{exc.message} Cleanup stops before doing anything.")
    ssh_host = None
    if "ssh_host" in needs:
        ssh_host = _stashed_ssh_host(deployed)
        if ssh_host is None:
            return refuse(
                f"No SSH host is recorded (platform_stash.{deployed.platform}.ssh_host), "
                "so cleanup cannot reach the interfaces to flush; it stops before doing "
                "anything."
            )
    if "credentials" in needs and cred_store is None:
        return refuse(
            "No credentials: pass --credentials, record a credentials label in the "
            "deployed file, or set credentials_file. Cleanup stops before doing anything."
        )
    try:
        deployer = _load_deployer(
            deployed.platform,
            deployer=deployed.deployer,
            credential_store=cred_store,
            ssh_host=ssh_host,
            read_dirs=_scoped_dirs(h),
        )
    except typer.BadParameter as exc:
        return refuse(f"{exc.message} Cleanup stops before doing anything.")
    return result(deployer.plan_destroy(deployed, cred_store, force=force))


def _fabric_cleanup_plan_lines() -> list[str]:
    """`cleanup all --dry-run`: what `cleanup fabric` would do, from its own plan."""
    plan = _installation_cleanup_plan()
    if not plan.labs:
        lines = ["No containerlab labs this installation deployed."]
    else:
        lines = ["Containerlab labs this installation deployed:"]
        for lab in plan.labs:
            lines.append(f"  {lab.lab.lab} ({_plural(len(lab.lab.containers), 'container')})")
            lines += [f"    {step.summary}" for step in lab.steps]
    if plan.not_ours:
        lines.append("Not this installation's, left alone:")
        for f in plan.not_ours:
            why = f.reason + (f" (user {f.owner_user})" if f.owner_user else "")
            lines.append(f"  {f.lab} ({_plural(len(f.containers), 'container')}): {why}")
            if f.manual_command:
                lines.append(f"    To remove it yourself: {f.manual_command}")
    return lines


@fabric_app.command("cleanup")
@register_cleanup(
    name="fabric",
    summary="Destroy this installation's containerlab labs, or one deployed topology",
    plan=_fabric_cleanup_plan_lines,
)
def fabric_cleanup(
    topology: Optional[str] = typer.Option(
        None,
        "--topology",
        "-t",
        help="DeployedTopology label (resolves against fabric/deployed/) or path; "
        "if omitted, every containerlab lab this installation deployed is destroyed "
        "(labs of other installations and other tools are listed and left alone)",
    ),
    credentials: Optional[str] = typer.Option(
        None,
        "--credentials",
        help="Credentials label or path (for physical platforms)",
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation"),
    force: bool = typer.Option(
        False, "--force", help="Proceed despite a recorded-hostname mismatch on a node."
    ),
    lab_dir: Optional[Path] = typer.Option(None, "--lab-dir", help=_LAB_DIR_HELP),
    plan: bool = typer.Option(
        False,
        "--plan",
        help="Print, as JSON, what the cleanup would do (with or without --topology), "
        "and do nothing.",
    ),
    forget: bool = typer.Option(
        False,
        "--forget",
        help="Mark the deployed topology destroyed without tearing anything down, for a "
        "deploy cleanup cannot remove (an unreachable switch, a broken Docker). Lists what "
        "is left as it is, and asks first unless --yes. Needs --topology.",
    ),
) -> None:
    """Destroy a deployed topology, or every containerlab lab this installation deployed.

    With --topology: tears down the named DeployedTopology YAML using its platform deployer.
    Without --topology: destroys the containerlab labs this installation deployed, and
    only those (docs/site/contributing/design/installation.md#shared-host). Labs of
    other installations or other tools are listed and never removed.
    With --plan: prints the steps the teardown would run, touching nothing.
    With --forget: marks the deployed file destroyed and touches nothing else.
    """
    if forget and topology is None:
        typer.echo("✗ --forget needs --topology: it forgets one deployed topology.", err=True)
        raise typer.Exit(code=2)
    if forget:
        if plan:
            _print_forget_plan(topology, credentials=credentials, force=force, lab_dir=lab_dir)
        else:
            _forget_deployed(
                topology, credentials=credentials, force=force, lab_dir=lab_dir, yes=yes
            )
        return
    if plan:
        if topology is None:
            _print_installation_cleanup_plan()
        else:
            _print_destroy_plan(topology, credentials=credentials, force=force, lab_dir=lab_dir)
        return
    if topology is not None:
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        topology_path, h = _resolve_primary(topology, "deployed", "topology", lab_dir=lab_dir)
        deployed = DeployedTopology.load_yaml(topology_path)
        if deployed.state == DeploymentState.DESTROYED:
            destroyed_at = deployed.destroyed_at or "unknown time"
            console.print(
                f"[bold red]✗ Topology was already destroyed at {destroyed_at}[/bold red]"
            )
            raise typer.Exit(code=1)
        console.print(f"Destroying [cyan]{deployed.name}[/cyan] ({deployed.platform})...")
        cred_store = _cleanup_credential_store(deployed, credentials, h)
        needs = _deployer_needs(deployed.platform, _scoped_dirs(h), recorded=deployed.deployer)
        deployer = _load_deployer(
            deployed.platform,
            deployer=deployed.deployer,
            credential_store=cred_store,
            ssh_host=_stashed_ssh_host(deployed) if "ssh_host" in needs else None,
            read_dirs=_scoped_dirs(h),
        )
        from fabricgym._infrastructure.fabric.drift_checker import DriftError
        from fabricgym._infrastructure.fabric.lab_ownership import ForeignLabError
        from fabricgym._infrastructure.fabric.protocols import TeardownFailed

        try:
            deployer.destroy(
                deployed, reason="cleanup_command", topology_path=topology_path, force=force
            )
        except (DriftError, ForeignLabError) as exc:
            typer.echo(f"✗ {exc}", err=True)
            raise typer.Exit(code=1) from None
        except TeardownFailed as exc:
            typer.echo(
                f"✗ {exc}\n\nTopology {deployed.name} is NOT destroyed; its record is kept. "
                f"Fix the equipment, then rerun: fabricgym cleanup fabric -t {topology} "
                "(already-restored config is skipped).",
                err=True,
            )
            raise typer.Exit(code=1) from None
        console.print(f"[green]✓ Topology {deployed.name} destroyed.[/green]")
        return

    _cleanup_installation_labs(yes=yes)


#: Plan steps that only check or record: what a forget leaves undone is every other step.
_FORGET_SILENT_STEPS: Final = frozenset(
    {"verify-hostname", "verify-owner", "mark-destroyed", "skip"}
)


def _left_by_forget(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The steps of a teardown plan a forget leaves undone: all but the checks and records."""
    return [s for s in steps if s.get("action") not in _FORGET_SILENT_STEPS]


def _print_forget_plan(
    topology: Optional[str], *, credentials: Optional[str], force: bool, lab_dir: Optional[Path]
) -> None:
    """`cleanup fabric -t X --forget --plan`: JSON on stdout, the teardown plan's shape with
    only the steps a forget leaves undone (``forget: true``), so a tool shows core's list as
    it is. Without a plan, ``steps`` is empty and ``plan_error`` says why; a forget would
    still go ahead, leaving whatever the deploy made."""
    import contextlib
    import sys

    plan_out = sys.stdout
    payload: dict[str, Any]
    with contextlib.redirect_stdout(sys.stderr):
        try:
            planned = _destroy_plan_payload(
                topology or "", credentials=credentials, force=force, lab_dir=lab_dir
            )
            payload = {**planned, "steps": _left_by_forget(planned.get("steps", []))}
        except Exception as exc:  # noqa: BLE001 - why a forget is needed may be why it cannot plan
            payload = {"deployed": topology, "steps": [], "plan_error": str(exc)}
    plan_out.write(json.dumps({**payload, "forget": True}, indent=2) + "\n")
    plan_out.flush()


def _forget_deployed(
    topology: Optional[str],
    *,
    credentials: Optional[str],
    force: bool,
    lab_dir: Optional[Path],
    yes: bool,
) -> None:
    """`cleanup fabric -t X --forget`: the record says destroyed, nothing is torn down.

    For a deploy cleanup cannot remove. Before marking, it lists what the teardown would
    have done (the deployer's own plan, less its checks), since that is now left as it is:
    a containerlab lab still running, switch config baselines never restored. Without a
    plan (the reason it cannot be had is printed) whatever the deploy made is left too.
    The record's ``destroyed_by`` is ``forgotten``, so a forget is never read as a cleanup.
    """
    from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

    assert topology is not None
    topology_path, _h = _resolve_primary(topology, "deployed", "topology", lab_dir=lab_dir)
    deployed = DeployedTopology.load_yaml(topology_path)
    if deployed.state == DeploymentState.DESTROYED:
        destroyed_at = deployed.destroyed_at or "unknown time"
        console.print(f"[bold red]✗ Topology was already destroyed at {destroyed_at}[/bold red]")
        raise typer.Exit(code=1)
    console.print(
        f"Forgetting [cyan]{deployed.name}[/cyan] ({deployed.platform}): its deployed file "
        "will say destroyed, and nothing is torn down."
    )
    try:
        payload = _destroy_plan_payload(
            topology, credentials=credentials, force=force, lab_dir=lab_dir
        )
        left = _left_by_forget(payload.get("steps", []))
    except Exception as exc:  # noqa: BLE001 - why a forget is needed may be why it cannot plan
        console.print(
            f"[yellow]! Could not plan the teardown ({escape(str(exc))}); whatever the deploy "
            "made is left as it is.[/yellow]"
        )
    else:
        if left:
            console.print("Left as it is (cleanup would have done this):")
            for step in left:
                where = f"{step['node']}: " if step.get("node") else ""
                console.print(f"  - {escape(where + step.get('summary', ''))}")
        else:
            console.print("Cleanup had nothing more to do than mark it destroyed.")
    if not yes and not typer.confirm(f"Mark {deployed.name} destroyed?", default=False):
        console.print("Nothing changed.")
        raise typer.Exit(code=1)
    deployed.mark_destroyed("forgotten", path=topology_path)
    console.print(
        f"[green]✓ Topology {deployed.name} marked destroyed; nothing was torn down.[/green]"
    )


def _deployed_file_candidates() -> list[Path]:
    """Every deployed file that may record one of this installation's labs:
    ``fabric/deployed/*.yaml`` in the library and each lab dir, and
    ``<bootstrap>/last-deployed.yaml``."""
    from fabricgym._config.fabric_paths import FabricPathsError, load_fabric_paths
    from fabricgym._config.installation.api import current

    inst = current()
    try:
        fabric_dirs = load_fabric_paths().fabric_dirs()
    except FabricPathsError as exc:
        typer.echo(f"! {exc}; looking for deployed files in the workspace only.", err=True)
        fabric_dirs = [inst.workspace / "fabric"]
    found = [f for d in fabric_dirs for f in sorted((d / "deployed").glob("*.yaml"))]
    last = inst.bootstrap_dir / "last-deployed.yaml"
    return [*found, last] if last.is_file() else found


def _workspace_relative(path: Path) -> str:
    from fabricgym._config.installation.api import current

    try:
        return str(path.relative_to(current().workspace))
    except ValueError:
        return str(path)


def _installation_cleanup_plan() -> Any:
    from fabricgym._config.installation.identity import current_identity
    from fabricgym._infrastructure.fabric.lab_ownership import plan_installation_cleanup

    return plan_installation_cleanup(
        current_identity(), _deployed_file_candidates(), display=_workspace_relative
    )


def _print_installation_cleanup_plan() -> None:
    """`cleanup fabric --plan` without -t: JSON on stdout; reads Docker, removes nothing."""
    import contextlib
    import sys

    from fabricgym._infrastructure.fabric.lab_ownership import DockerQueryError

    plan_out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        try:
            payload = _installation_cleanup_plan().to_json(_workspace_relative)
        except DockerQueryError as exc:
            typer.echo(f"✗ {exc}", err=True)
            raise typer.Exit(code=1) from None
    plan_out.write(json.dumps(payload, indent=2) + "\n")
    plan_out.flush()


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _mark_deployed_file_destroyed(path: Path) -> None:
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._validation.topology_lint import TopologyLinter

    DeployedTopology.load_yaml(path).mark_destroyed("cleanup_command", path=path)
    TopologyLinter().fix_modeline(path, "deployed_topology")


def _cleanup_installation_labs(*, yes: bool) -> None:
    """`cleanup fabric` without -t: destroy this installation's labs, list the rest.

    Exit 0 when nothing is ours (foreign labs or not), so `cleanup all` stays
    green; exit 1 when listing fails or an owned lab's destroy fails.
    """
    from rich.markup import escape

    from fabricgym._infrastructure.fabric.lab_ownership import (
        DockerQueryError,
        LabCleanupError,
        execute_lab_cleanup,
    )

    try:
        plan = _installation_cleanup_plan()
    except DockerQueryError as exc:
        console.print(f"[red]✗ Could not list containerlab containers: {escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None

    width = max((len(lab.lab.lab) for lab in plan.labs), default=0)
    width = max([width, *(len(f.lab) for f in plan.not_ours)])
    if plan.labs:
        console.print("Containerlab labs this installation deployed:")
        for lab in plan.labs:
            files = ", ".join(_workspace_relative(p) for p in lab.deployed_files) or (
                "no deployed file (from a run without --destroy)"
            )
            count = _plural(len(lab.lab.containers), "container")
            console.print(f"  {escape(lab.lab.lab):<{width}}   {count:<13}  {escape(files)}")
    if plan.not_ours:
        console.print("Not this installation's, left alone:")
        for f in plan.not_ours:
            why = f.reason + (f" (user {f.owner_user})" if f.owner_user else "")
            count = _plural(len(f.containers), "container")
            console.print(f"  {escape(f.lab):<{width}}   {count:<13}  {escape(why)}")
            if f.manual_command:
                console.print(f"      To remove it yourself: {escape(f.manual_command)}")
    if not plan.labs:
        console.print("[green]No containerlab labs this installation deployed.[/green]")
        raise typer.Exit(0)
    question = f"Destroy the {_plural(len(plan.labs), 'lab')} this installation deployed?"
    if not yes and not typer.confirm(question):
        raise typer.Exit(0)

    failed = []
    for lab in plan.labs:
        console.print(f"Destroying [cyan]{escape(lab.lab.lab)}[/cyan]...")
        if any(s.action == "remove-containers" for s in lab.steps):
            console.print(
                f"[yellow]  Its topology file {escape(lab.lab.topo_file)} is gone: removing "
                "its containers with docker rm -f instead of containerlab destroy.[/yellow]"
            )
        try:
            execute_lab_cleanup(lab, mark_destroyed=_mark_deployed_file_destroyed)
        except LabCleanupError as exc:
            console.print(f"[red]  ✗ {escape(str(exc))}[/red]")
            failed.append(lab.lab.lab)
            continue
        console.print(f"[green]  ✓ {escape(lab.lab.lab)} destroyed.[/green]")
    if failed:
        raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# `fabric lint` (moved from lint_cmd.py)
# ---------------------------------------------------------------------------


@fabric_app.command("lint")
def lint(
    profile: Optional[list[str]] = typer.Option(
        None, help="Profile name(s) or path(s) (resolves against fabric/profiles/)"
    ),
    binding: Optional[list[str]] = typer.Option(
        None, help="Binding name(s) or path(s) (resolves against fabric/bindings/)"
    ),
    platform: Optional[list[str]] = typer.Option(
        None, help="Platform name(s) or path(s) (resolves against fabric/platforms/)"
    ),
    credentials: Optional[list[str]] = typer.Option(
        None, help="Credentials name(s) or path(s) (resolves against fabric/credentials/)"
    ),
    bound: Optional[str] = typer.Option(
        None,
        "--bound",
        help="BoundTopology label (resolves against fabric/bound/) or path; "
        "transitively lints the source files it references.",
    ),
    no_fix: bool = typer.Option(
        False, "--no-fix", help="Report fixable issues without modifying files"
    ),
) -> None:
    """Lint fabric YAML files for errors and warnings.

    By default, auto-fixable issues (e.g., missing modelines) are corrected in place.
    Use --no-fix to report them as warnings instead.
    """
    linter = TopologyLinter()
    auto_fix = not no_fix

    has_source_flags = any(v for v in (profile, binding, platform, credentials))
    paths = _paths()

    if bound is not None and has_source_flags:
        console.print(
            "[bold red]✗ --bound and source-file flags "
            "(--profile/--binding/--platform/--credentials) are mutually exclusive.[/bold red]"
        )
        raise typer.Exit(code=1)

    if bound is not None:
        bound_path = _resolve_label_or_exit(paths, bound, "bound", "bound")
        result = linter.lint_bound(bound_path, auto_fix=auto_fix)
    elif has_source_flags:
        result = linter.lint_specific(
            profile_paths=[
                _resolve_label_or_exit(paths, v, "profiles", "profile") for v in profile or []
            ],
            binding_paths=[
                _resolve_label_or_exit(paths, v, "bindings", "binding") for v in binding or []
            ],
            platform_paths=[
                _resolve_label_or_exit(paths, v, "platforms", "platform") for v in platform or []
            ],
            credentials_paths=[
                _resolve_label_or_exit(paths, v, "credentials", "credentials")
                for v in credentials or []
            ],
            auto_fix=auto_fix,
        )
    else:
        # Each fabric root (library and every lab dir) is linted independently.
        result = linter.lint_all_dirs(paths.fabric_dirs(), auto_fix=auto_fix)

    _print_lint_result(result)

    if not result.ok:
        raise typer.Exit(code=1)


def _print_lint_result(result: LintResult) -> None:
    """Display lint results using Rich console output."""
    # Collect files that passed (no diagnostics) and files with issues
    error_files: set[str] = set()
    warning_files: set[str] = set()
    all_files: set[str] = set()

    for d in result.diagnostics:
        fstr = str(d.file)
        all_files.add(fstr)
        if d.severity == "error":
            error_files.add(fstr)
        else:
            warning_files.add(fstr)

    # Print errors
    for d in result.errors:
        line_hint = f":{d.line}" if d.line else ""
        console.print(f"  [red]\\[x][/red] {d.file}{line_hint}: {d.message}")

    # Print warnings
    for d in result.warnings:
        line_hint = f":{d.line}" if d.line else ""
        console.print(f"  [yellow]\\[!][/yellow] {d.file}{line_hint}: {d.message}")

    # Summary
    n_errors = len(result.errors)
    n_warnings = len(result.warnings)

    if n_errors == 0 and n_warnings == 0:
        console.print("[green]Lint passed: 0 errors, 0 warnings[/green]")
    elif n_errors == 0:
        console.print(f"[green]Lint passed[/green]: 0 errors, {n_warnings} warning(s)")
    else:
        console.print(f"[red]Lint failed[/red]: {n_errors} error(s), {n_warnings} warning(s)")


# ---------------------------------------------------------------------------
# `fabric adopt` (moved from topology_adopt.py)
# ---------------------------------------------------------------------------


@fabric_app.command("adopt")
def adopt(
    topology: str = typer.Option(
        ...,
        "--topology",
        "-t",
        help="Bound topology label (resolves against fabric/bound/) or path",
    ),
    credentials: str | None = typer.Option(
        None,
        "--credentials",
        help="Credentials label or path; defaults to bound.credentials",
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Mutate bound.yaml in place with discovered values (default: diff only)",
    ),
    lab_dir: Optional[Path] = typer.Option(None, "--lab-dir", help=_LAB_DIR_HELP),
) -> None:
    """Re-probe declared nodes for L3 + BGP; diff and optionally write back."""
    from fabricgym._infrastructure.fabric.adopt import compute_adopt_diff, probe_all

    topology_path, h = _resolve_primary(topology, "bound", "topology", lab_dir=lab_dir)
    bound = BoundTopology.load_yaml(topology_path)

    cred_label = credentials or bound.credentials
    if cred_label is None:
        console.print(
            "[bold red]✗ No credentials available: bound has none embedded "
            "and --credentials not passed.[/bold red]"
        )
        raise typer.Exit(code=1)

    cred_path = _resolve_in_scope(cred_label, "credentials", "credentials", h)
    cred_store = CredentialStore.load_yaml(cred_path)

    executors, adapters = build_node_executors(bound, cred_store)
    from fabricgym._infrastructure.fabric.nos_adapter import BgpdUnreachable

    try:
        discovered = probe_all(bound, executors=executors, adapters=adapters)
    except BgpdUnreachable as exc:
        console.print(
            f"[bold red]✗ bgpd unreachable on {exc.node}:[/bold red]\n  {exc.stderr}\n"
            "  Restore bgpd before re-running adopt."
        )
        raise typer.Exit(code=1) from None
    except (RuntimeError, OSError) as exc:
        console.print(f"[bold red]✗ adopt probe failed: {exc}[/bold red]")
        raise typer.Exit(code=1) from None

    diff = compute_adopt_diff(existing=bound, discovered=discovered)

    if diff.is_empty():
        console.print("[green]✓ No changes — bound matches live state.[/green]")
        return

    console.print(
        f"[yellow]Adopt diff: {len(diff.iface_changes)} interface(s), "
        f"{len(diff.bgp_changes)} node(s) with BGP changes.[/yellow]"
    )
    for (node, iface), iface_change in diff.iface_changes.items():
        console.print(f"  ~ {node}:{iface}  {iface_change.before} → {iface_change.after}")
    for node, bgp_change in diff.bgp_changes.items():
        console.print(f"  ~ {node} bgp  {bgp_change.before} → {bgp_change.after}")

    if not apply:
        console.print("[dim]Run with --apply to write changes.[/dim]")
        return

    discovered.save_yaml(topology_path)
    TopologyLinter().fix_modeline(topology_path, "bound_topology")
    console.print(f"[green]✓ Wrote updated bound to {topology_path}[/green]")
