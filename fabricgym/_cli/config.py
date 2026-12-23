"""Config CLI commands."""

from pathlib import Path

import typer
from rich.console import Console

from fabricgym._cli._prompts import ask_questions

console = Console()

config_app = typer.Typer(
    help="Configuration management", context_settings={"help_option_names": ["-h", "--help"]}
)


@config_app.callback(invoke_without_command=True)
def config_callback(ctx: typer.Context):
    """Show help when config called without subcommand."""
    if ctx.invoked_subcommand is None:
        console.print(ctx.get_help())
        raise typer.Exit(0)


@config_app.command("show")
def config_show():
    """
    Show current configuration.

    Example:
        fabricgym config show
    """
    from fabricgym._config import get_settings
    from fabricgym._config.settings import workspace_config_dir

    settings = get_settings()

    console.print("\n[bold]FabricGym Configuration[/bold]\n")

    # Show version info
    version_info = settings.get_version_info()
    version_str = f"v{version_info['current']}"
    if version_info["needs_upgrade"]:
        version_str += f" [yellow]→ v{version_info['latest']} available[/yellow]"
    console.print(f"[bold cyan]Config Version:[/bold cyan] {version_str}")
    if version_info["needs_upgrade"]:
        console.print("[dim]  Run [cyan]fabricgym config upgrade[/cyan] to update[/dim]\n")
    console.print()

    console.print("[bold cyan]Telemetry:[/bold cyan]")
    console.print(f"  Prometheus: {settings.telemetry.prometheus_url}")

    console.print("\n[bold cyan]Results:[/bold cyan]")
    console.print(f"  Results root: {settings.results.base_dir}")

    console.print("\n[bold cyan]Workload Defaults:[/bold cyan]")
    console.print(f"  Message sizes: {settings.workload_defaults.message_sizes_mb} MB")
    console.print(f"  Repetitions: {settings.workload_defaults.repetitions}")
    console.print(f"  Quiet: {settings.workload_defaults.quiet}")

    console.print("\n[bold cyan]Containerlab:[/bold cyan]")
    console.print(f"  Cleanup after run: {settings.containerlab.cleanup_after_run}")

    if settings.hosts:
        console.print("\n[bold cyan]Hosts:[/bold cyan]")
        for hostname, config in settings.hosts.items():
            alias_str = f" ({config.alias})" if config.alias else ""
            user_str = config.user or "[dim]<no user>[/dim]"
            console.print(f"  {hostname}{alias_str}")
            console.print(f"    User: {user_str}")
            if config.key_file:
                console.print(f"    Key:  {config.key_file}")
    else:
        console.print("\n[bold cyan]Hosts:[/bold cyan] [dim]none configured[/dim]")

    config_dir = workspace_config_dir()
    console.print("\n[dim]Config files:[/dim]")
    console.print(f"[dim]  Global: {config_dir / 'fabricgym.yaml'}[/dim]", soft_wrap=True)
    console.print(f"[dim]  Local:  {config_dir / 'fabricgym.local.yaml'}[/dim]", soft_wrap=True)


@config_app.command("add-host")
def config_add_host(
    hostname: str = typer.Argument(..., help="Hostname to configure"),
):
    """
    Add SSH configuration for a host.

    Example:
        fabricgym config add-host host0.example.com
    """
    from fabricgym._config import get_validator

    console.print(f"\n[bold]Configuring host:[/bold] {hostname}")

    username = typer.prompt(f"SSH username for {hostname}")

    try:
        validator = get_validator()
        validator._save_host_config(hostname, username)
        console.print(f"[green]✓ Saved to {validator.local_config_path}[/green]")
    except Exception as e:
        console.print(f"[red]Failed to save config:[/red] {e}")
        raise typer.Exit(code=1) from None


def _get_local_config_path() -> Path:
    """Get path to the workspace's local config file."""
    from fabricgym._config.installation.api import current
    from fabricgym._config.installation.wizard import LOCAL_SETTINGS

    return current().workspace / LOCAL_SETTINGS


def _local_config_exists() -> bool:
    """Check if local config file exists."""
    return _get_local_config_path().exists()


@config_app.command("upgrade")
def config_upgrade():
    """
    Upgrade config to latest version.

    Prompts for new settings added in newer versions.
    Preserves existing settings.

    Example:
        fabricgym config upgrade
    """
    from fabricgym._config import get_settings
    from fabricgym._config.installation import wizard
    from fabricgym._config.installation.api import current, setup_questions
    from fabricgym._config.settings import CURRENT_CONFIG_VERSION

    settings = get_settings()
    local_config_path = _get_local_config_path()

    if not local_config_path.exists():
        console.print("\n[yellow]No local config found.[/yellow]")
        console.print("Run [cyan]fabricgym setup wizard[/cyan] to create one.\n")
        return

    version_info = settings.get_version_info()

    if not version_info["needs_upgrade"]:
        console.print(f"\n[green]✓ Config is up to date[/green] (v{version_info['current']})\n")
        return

    console.print("\n[bold cyan]Config Upgrade[/bold cyan]")
    console.print(f"Current version: v{version_info['current']}")
    console.print(f"Latest version: v{version_info['latest']}\n")

    inst = current()
    questions = wizard.unanswered(setup_questions(inst), wizard.read_local(inst.workspace))
    if questions:
        console.print("[bold]New settings (Enter keeps the default)[/bold]\n")
    answers = ask_questions(questions)
    wizard.upgrade_local(inst.workspace, wizard.settings_from_answers(answers, questions))

    console.print(f"\n[bold green]✓ Config upgraded to v{CURRENT_CONFIG_VERSION}[/bold green]")
    console.print(f"Config saved to: [cyan]{local_config_path}[/cyan]\n")
