"""
CLI entry point for FabricGym using Typer.

Provides beautiful command-line interface with shell completion.
"""

import importlib.metadata
import os
import sys
from dataclasses import dataclass, field
from importlib import import_module
from pathlib import Path
from typing import Any, Optional

import typer
from rich.console import Console

from fabricgym import installation
from fabricgym._cli import _completion
from fabricgym._cli._exit_codes import EXIT_PLUGIN_NAMESPACE_CHANGED
from fabricgym._cli.banner import print_banner
from fabricgym._cli.setup import warn_if_completion_stale
from fabricgym._config.installation.api import prime_current
from fabricgym._config.installation.locate import BOOTSTRAP_ENV, bootstrap_dir_from
from fabricgym._config.settings import SettingsFileError, get_settings
from fabricgym._infrastructure.plugin_pins import (
    PinRecordError,
    PluginNamespaceChanged,
    verify_plugin_namespaces,
)
from fabricgym._utils.logging import quiet_by_default
from fabricgym._version import __version__

HELP_TEXT = """Data Center Network Benchmarking Framework

Get started:
  fabricgym setup                                                # First-time setup wizard
  fabricgym smoke                                                # Quick smoke test
  fabricgym fabric build fabric/examples/containerlab-linux-bgp.yaml            # resolve spec → bound
  fabricgym fabric precheck --topology fabric/bound/containerlab-linux-bgp.yaml
  fabricgym run traffic --topology fabric/bound/containerlab-linux-bgp.yaml      # bandwidth, every pair
  fabricgym results list                                         # View results

Run --help-all (-H) for advanced commands (config, telemetry, version).
"""

console = Console()

# The top level takes its own -h/--help (hidden, and printing the banner first), so
# click's is turned off there; every command below gets the usual one back.
_HELP_OPTION_NAMES = ["-h", "--help"]
_WITH_HELP = {"help_option_names": _HELP_OPTION_NAMES}


def _help_callback(ctx: typer.Context, value: bool) -> None:
    """The top level's --help: the banner, then the help."""
    if not value or ctx.resilient_parsing:
        return
    print_banner()
    typer.echo(ctx.get_help())
    raise typer.Exit()


def _help_all_callback(ctx: typer.Context, value: bool) -> None:
    """The top level's help with the advanced commands shown (the `help` typo-helper stays hidden)."""
    if not value or ctx.resilient_parsing:
        return
    # Renders the help of an app built with them shown. Calling a Typer app with an
    # argument list and click's main() keywords works on every typer the CLI supports,
    # but typer's docs do not show it; test_main_app.py pins it.
    code = _build_app(show_all=True)(["--help"], prog_name=ctx.info_name, standalone_mode=False)
    raise typer.Exit(code or 0)


# Commands that run with no installation (docs/site/contributing/design/installation.md#discovery):
# setup creates one, and help and the version need none. Shell completion never
# reaches main_callback, and --help on any command is checked in _asks_for_help,
# against the command line _command_line_args reads (user, 2026-11-02).
_NO_INSTALLATION_NEEDED = frozenset({"setup", "help", "version"})


def _asks_for_help(args: list[str]) -> bool:
    # A token heuristic: -h/--help anywhere before `--` counts, as Click's eager help
    # option would fire there. An option value spelled `-h` would also skip the check;
    # no command takes such a value, and the command then fails on its own lookups.
    words = args[: args.index("--")] if "--" in args else args
    return "--help" in words or "-h" in words


def _print_notice(notice: installation.Notice) -> None:
    # A version warning is a whole `WARNING:` line; every other notice gets the prefix.
    text = notice.message if notice.kind == "version-warning" else f"NOTICE: {notice.message}"
    typer.echo(text, err=True)


def _plugin_versions() -> list[tuple[str, str]]:
    """Each installed distribution other than core that registers in a fabricgym.* group."""
    from packaging.utils import canonicalize_name

    found: dict[str, str] = {}
    for ep in importlib.metadata.entry_points():
        if not ep.group.startswith("fabricgym.") or ep.dist is None:
            continue
        name = canonicalize_name(ep.dist.name)
        if name != "fabricgym":
            found[name] = ep.dist.version
    return sorted(found.items())


def _print_version() -> None:
    """Core's version, then one indented line per installed plugin."""
    console.print(f"FabricGym [cyan]v{__version__}[/cyan]")
    for name, plugin_version in _plugin_versions():
        console.print(f"  {name} {plugin_version}", highlight=False)


def _version_callback(value: bool) -> None:
    if value:
        _print_version()
        raise typer.Exit(0)


def _command_line_args() -> list[str]:
    """The arguments the command line gave the top level, its subcommand's among them.

    click hands the top-level callback none of the subcommand's arguments, and
    typer has no public way to reach them, so they are read where the process got them.
    """
    return sys.argv[1:]


def main_callback(
    ctx: typer.Context,
    bootstrap_dir: Optional[Path] = typer.Option(
        None,
        "--bootstrap-dir",
        metavar="DIR",
        help="Where the bootstrap directory goes: a path ending in .fabricgym is that "
        "directory, any other is the directory to create .fabricgym in (default: found "
        f"by discovery: ./.fabricgym, then ~/.fabricgym; or set {BOOTSTRAP_ENV}).",
    ),
    version: bool = typer.Option(
        False,
        "--version",
        is_eager=True,
        callback=_version_callback,
        help="Show the version and exit.",
    ),
    _help: bool = typer.Option(
        False,
        *_HELP_OPTION_NAMES,
        is_eager=True,
        hidden=True,
        expose_value=False,
        callback=_help_callback,
        help="Show this message and exit.",
    ),
    _help_all: bool = typer.Option(
        False,
        "--help-all",
        "-H",
        is_eager=True,
        hidden=True,
        expose_value=False,
        callback=_help_all_callback,
        help="Show all commands, including advanced/utility (config, telemetry, version).",
    ),
):
    """Show help when no command given; otherwise open the installation."""
    quiet_by_default()
    if bootstrap_dir is not None:
        # The flag and the variable are one rule: setting it carries the flag to every
        # later lookup in this process and to the processes it starts.
        bootstrap_dir = bootstrap_dir_from(bootstrap_dir)
        os.environ[BOOTSTRAP_ENV] = str(bootstrap_dir)
    warn_if_completion_stale()
    if ctx.invoked_subcommand is None:
        print_banner()
        console.print(ctx.get_help())
        raise typer.Exit(0)
    ctx.call_on_close(installation.add_sink(_print_notice))
    if ctx.invoked_subcommand in _NO_INSTALLATION_NEEDED or _asks_for_help(_command_line_args()):
        return
    try:
        # Prime the per-process cache so the readers after startup do not look again.
        prime_current(installation.open(bootstrap_dir=bootstrap_dir))
        # Load the settings now, once, for every command: commands read them
        # lazily, many indirectly, and a file the settings refuse must be one
        # line here rather than a traceback from wherever the first read is.
        get_settings()
    except (installation.InstallationError, SettingsFileError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    if ctx.invoked_subcommand == "plugins":
        return  # `plugins accept/forget` must work while a pin mismatches
    try:
        verify_plugin_namespaces()
    except (PluginNamespaceChanged, PinRecordError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(EXIT_PLUGIN_NAMESPACE_CHANGED) from None


def add_help_command(typer_app: typer.Typer, **settings: object) -> None:
    """Add a 'help' command that shows --help (for users who forget the dashes)."""

    @typer_app.command("help", hidden=True, **settings)  # type: ignore[arg-type]
    def show_help(ctx: typer.Context):
        """Show help message."""
        # Get the parent command and show its help; the top level's starts with the banner.
        if ctx.parent:
            if ctx.parent.parent is None:
                print_banner()
            console.print(ctx.parent.get_help())
        else:
            console.print(ctx.get_help())


def version():
    """Show the FabricGym version and each installed plugin's."""
    _print_version()


@dataclass(frozen=True)
class _Entry:
    """One top-level group or command: where it lives, and how the top level shows it.

    Each is imported only when an app is built with it, so a process that runs one
    group never pays for the others' imports (`run` discovers every workload plugin,
    `experiment` loads reporting, scipy and pandas with it).
    """

    name: str
    module: str
    attr: str
    group: bool = True
    panel: str | None = None
    advanced: bool = False
    """Hidden from the default help; --help-all (-H) shows it."""
    help_command: bool = True
    """Whether the group gets the hidden `help` typo-helper (`run` has its own help)."""
    info: dict[str, Any] = field(default_factory=dict)


# In the order the top-level help lists them; the docs site lists the groups this way too.
_ENTRIES = (
    # Setup panel
    _Entry("setup", "fabricgym._cli.setup", "setup_app", panel="Setup"),
    _Entry("fabric", "fabricgym._cli.fabric", "fabric_app", panel="Setup"),
    _Entry("credentials", "fabricgym._cli.credentials", "credentials_app", panel="Setup"),
    _Entry("lab", "fabricgym._cli.lab", "lab_app", panel="Setup"),
    _Entry("plugins", "fabricgym._cli.plugins", "plugins_app", panel="Setup"),
    # Run panel: the commands that launch measured runs, the smoke test, then
    # recovery of what a killed run left behind.
    _Entry("run", "fabricgym._cli.run", "run_app", panel="Run", help_command=False),
    _Entry("experiment", "fabricgym._cli.experiment", "experiment_app", panel="Run"),
    _Entry("methodology", "fabricgym._cli.experiment", "methodology_app", panel="Run"),
    _Entry("smoke", "fabricgym._cli.smoke", "smoke", group=False, panel="Run"),
    _Entry("impairments", "fabricgym._cli.impairments", "impairments_app", panel="Run"),
    # Results panel
    _Entry("results", "fabricgym._cli.results", "results_app", panel="Results"),
    _Entry("artifacts", "fabricgym._cli.artifacts", "artifacts_app", panel="Results"),
    # Cleanup panel
    _Entry("cleanup", "fabricgym._cli.cleanup", "cleanup_app", panel="Cleanup"),
    # Advanced/utility
    _Entry("config", "fabricgym._cli.config", "config_app", advanced=True),
    _Entry("telemetry", "fabricgym._cli.telemetry", "telemetry_app", advanced=True),
    _Entry("version", "fabricgym._cli.main", "version", group=False, advanced=True),
)

_HELPED: set[int] = set()
"""The groups given their `help` command already: a group is one object however many apps add it."""


def _build_app(show_all: bool = False, only: str | None = None) -> typer.Typer:
    """The top-level app; ``show_all`` shows the advanced commands --help-all lists.

    ``only`` names the one group or command to add (``main`` passes the one the command
    line names), so the others are never imported; None adds them all.
    """
    app = typer.Typer(
        name="fabricgym",
        help=HELP_TEXT,
        add_completion=False,
        rich_markup_mode="rich",
        context_settings={"help_option_names": []},
    )
    app.callback(invoke_without_command=True)(main_callback)
    add_help_command(app, context_settings=_WITH_HELP)

    for entry in _ENTRIES:
        if only is not None and entry.name != only:
            continue
        target = getattr(import_module(entry.module), entry.attr)
        shown: dict[str, Any] = (
            {"hidden": not show_all} if entry.advanced else {"rich_help_panel": entry.panel}
        )
        if not entry.group:
            app.command(entry.name, context_settings=_WITH_HELP, **shown)(target)
            continue
        if entry.help_command and id(target) not in _HELPED:
            _HELPED.add(id(target))
            add_help_command(target)
        app.add_typer(target, name=entry.name, context_settings=_WITH_HELP, **shown)

    # Note: Environment check happens in __main__.py before imports
    return app


_TOP_LEVEL_VALUE_OPTIONS = frozenset({"--bootstrap-dir"})
"""The top level's options that take a value, which is never the command's name."""


def _invoked(args: list[str]) -> str | None:
    """The group or command ``args`` run, when the top level knows it; else None.

    None (the whole app) for anything the top level answers itself or needs every
    command for: no command, its own help or version, a word no entry has (click
    suggests the nearest), and shell completion, whose words are not in ``args``.
    """
    if os.environ.get(_completion.COMPLETE_VAR):
        return None
    words = iter(args)
    for word in words:
        if word in _TOP_LEVEL_VALUE_OPTIONS:
            next(words, None)
        elif word.startswith("-"):
            if word.split("=", 1)[0] not in _TOP_LEVEL_VALUE_OPTIONS:
                return None  # --version, --help, -H, or an unknown option click refuses
        else:
            return word if any(e.name == word for e in _ENTRIES) else None
    return None


def main() -> None:
    """The `fabricgym` program: the app with only the group its command line runs."""
    _build_app(only=_invoked(_command_line_args()))()


app: typer.Typer
"""The whole app, every group in it, built on first use (``__getattr__``)."""


def __getattr__(name: str) -> Any:
    # PEP 562: importing this module must not import every group (``main`` imports one).
    if name == "app":
        built = globals()["app"] = _build_app()
        return built
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# add_completion=False also skips typer's completion classes; see _completion.
_completion.register()


if __name__ == "__main__":
    main()
