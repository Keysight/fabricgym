"""
The `setup` top-level group: first-time setup wizard and environment verification.

Subcommands:
  - wizard: interactive setup (formerly `config setup`)
  - verify: non-interactive env health check (formerly `init validate`)
  - install-completion / show-completion: shell-completion management

Bare `fabricgym setup` invokes wizard.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Literal, Optional, get_args

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from fabricgym import installation
from fabricgym._cli._prompts import ask_questions, prompts
from fabricgym._config.installation import payload
from fabricgym._config.installation.api import setup_locations
from fabricgym._config.installation.errors import NoInstallationError
from fabricgym._config.installation.locate import (
    BOOTSTRAP_ENV,
    bootstrap_dir_from,
    is_installation,
    locate,
)
from fabricgym._config.installation.profile import (
    apply_profile_edit,
    plan_profile_edit,
    profile_file,
)
from fabricgym._config.installation.wizard import LOCAL_SETTINGS
from fabricgym._utils.tty import stdin_is_terminal

console = Console()
_prompts = prompts

Shell = Literal["bash", "zsh", "fish", "powershell", "pwsh"]
SUPPORTED_SHELLS: tuple[str, ...] = get_args(Shell)


_SETUP_HELP = """
First-time setup and environment verification.

[bold]Workflow[/bold] ([dim]required steps in bold; rest are optional[/dim])

1. [bold][cyan]fabricgym setup wizard[/cyan][/bold] — interactive first-time setup. Writes [cyan]config/fabricgym.local.yaml[/cyan] and ends by running [cyan]verify[/cyan].

2. [cyan]fabricgym setup verify[/cyan] [dim](situational)[/dim] — non-interactive env health check (Python, Docker, containerlab, SSH). Re-run any time you change tooling.

[bold]Shell completion[/bold] [dim](optional)[/dim] — [cyan]install-completion[/cyan] once for your shell; [cyan]show-completion[/cyan] prints the script for inspection.
"""

setup_app = typer.Typer(
    help=_SETUP_HELP,
    short_help="First-time setup and environment verification.",
    rich_markup_mode="rich",
    context_settings={"help_option_names": ["-h", "--help"]},
)


_DIR = typer.Option(
    None,
    "--dir",
    metavar="DIR",
    help="The workspace directory (default the recorded one, else ~/fabricgym).",
)
_BOOTSTRAP_DIR = typer.Option(
    None,
    "--bootstrap-dir",
    metavar="DIR",
    help="Where the bootstrap directory goes: a path ending in .fabricgym is that "
    "directory, any other is the directory to create .fabricgym in (default: the "
    f"installation found, else {BOOTSTRAP_ENV}, else ~/.fabricgym).",
)
_PORTABLE = typer.Option(
    False,
    "--portable",
    help="Same as --bootstrap-dir . --dir .: the bootstrap directory and the workspace "
    "are both here.",
)
_NON_INTERACTIVE = typer.Option(
    False, "--non-interactive", help="Ask nothing; use the defaults. For CI and scripts."
)
_DRY_RUN = typer.Option(False, "--dry-run", help="Show what setup would do; write nothing.")
_ADD_TO_PROFILE = typer.Option(
    False,
    "--add-to-profile",
    help="Add FABRICGYM_BOOTSTRAP_DIR to your shell profile for a bootstrap directory "
    "other than ~/.fabricgym.",
)
_QUIET = typer.Option(
    False,
    "--quiet",
    "-q",
    help="Print only what changed and any problem; skip the environment checks. For the git hooks.",
)


@setup_app.callback(invoke_without_command=True)
def _setup_callback(
    ctx: typer.Context,
    workspace: Optional[str] = _DIR,
    bootstrap_dir: Optional[str] = _BOOTSTRAP_DIR,
    portable: bool = _PORTABLE,
    non_interactive: bool = _NON_INTERACTIVE,
    dry_run: bool = _DRY_RUN,
    add_to_profile: bool = _ADD_TO_PROFILE,
    quiet: bool = _QUIET,
) -> None:
    """If no subcommand is given, run the wizard."""
    given = [
        p.opts[0]
        for p in ctx.command.params
        if p.name is not None and ctx.params.get(p.name) not in (None, False)
    ]
    if ctx.invoked_subcommand is not None and given:
        # These are the wizard's options: `setup --bootstrap-dir X verify` would ignore X.
        options = ", ".join(given)
        raise typer.BadParameter(
            f"{options} belong to the wizard, not `setup {ctx.invoked_subcommand}`; "
            "to choose the installation, give --bootstrap-dir before setup"
        )
    if ctx.invoked_subcommand is None:
        _setup(workspace, bootstrap_dir, portable, non_interactive, dry_run, add_to_profile, quiet)


@setup_app.command("wizard")
def wizard(
    workspace: Optional[str] = _DIR,
    bootstrap_dir: Optional[str] = _BOOTSTRAP_DIR,
    portable: bool = _PORTABLE,
    non_interactive: bool = _NON_INTERACTIVE,
    dry_run: bool = _DRY_RUN,
    add_to_profile: bool = _ADD_TO_PROFILE,
    quiet: bool = _QUIET,
) -> None:
    """Create the installation (or refresh the one found), then run `setup verify`."""
    _setup(workspace, bootstrap_dir, portable, non_interactive, dry_run, add_to_profile, quiet)


def _setup(
    workspace: str | None,
    bootstrap_dir: str | None,
    portable: bool,
    non_interactive: bool,
    dry_run: bool,
    add_to_profile: bool,
    quiet: bool = False,
) -> None:
    if portable and bootstrap_dir is not None:
        raise typer.BadParameter("give --portable or --bootstrap-dir, not both")
    if portable and workspace is not None:
        raise typer.BadParameter("give --portable or --dir, not both")
    if portable:
        bootstrap_dir = workspace = "."
    failed: installation.PluginInitializeFailed | None = None
    try:
        answers: dict[str, str] | None = None
        if not non_interactive:
            workspace, bootstrap_dir, answers = _ask(workspace, bootstrap_dir)
        report = installation.setup(
            workspace=Path(workspace).expanduser() if workspace else None,
            bootstrap_dir=bootstrap_dir_from(bootstrap_dir) if bootstrap_dir else None,
            answers=answers,
            dry_run=dry_run,
        )
    except installation.PluginInitializeFailed as exc:
        # The installation was made: report it, then the failures, and exit 1.
        failed, report = exc, exc.report
    except (installation.InstallationError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    if failed is not None:
        _print_report(report)
        _report_installation(report.bootstrap_dir, discovered=True)
        _print_initialize_failures(failed)
        raise typer.Exit(1)
    if not (quiet and _nothing_to_say(report)):
        _print_report(report)
    if report.warning:
        typer.echo(f"\n{report.warning}", err=True)
        _offer_profile(
            report.bootstrap_dir,
            interactive=not non_interactive,
            add=add_to_profile,
            dry_run=dry_run,
        )
    if not dry_run:
        # The exit status follows the installation; the environment checks only report.
        sound = _report_installation(report.bootstrap_dir, discovered=True, quiet=quiet)
        if not quiet:
            console.print("\n[bold cyan]Verifying environment...[/bold cyan]\n")
            _run_verify_checks(workspace=report.workspace)
        if not sound:
            raise typer.Exit(1)


# A failure's line on screen is its error's first line, at most this long; the
# full errors go to a log file, so several long ones never scroll each other away.
_FAILURE_LINE_MAX = 160
INITIALIZE_LOG = Path("logs") / "setup-initialize.log"


def _print_initialize_failures(failed: installation.PluginInitializeFailed) -> None:
    """One line per failed plugin on stderr, last; the full errors in the bootstrap's log."""
    shortened = False
    lines = []
    for name, error in failed.failures.items():
        first = error.strip().splitlines()[0] if error.strip() else ""
        if len(first) > _FAILURE_LINE_MAX:
            first = first[: _FAILURE_LINE_MAX - 1] + "…"
        shortened = shortened or first != error.strip()
        lines.append(f"Plugin {name}: initialize failed: {first}")
    typer.echo("", err=True)
    for line in lines:
        typer.echo(line, err=True)
    if shortened:
        log = failed.report.bootstrap_dir / INITIALIZE_LOG
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(
            "".join(f"Plugin {n}: initialize failed:\n{e}\n\n" for n, e in failed.failures.items())
        )
        typer.echo(f"Full errors: {log}", err=True)


def _stdin_is_terminal() -> bool:
    return stdin_is_terminal()


def _ask(workspace: str | None, bootstrap_dir: str | None) -> tuple[str, str, dict[str, str]]:
    """Ask the workspace, then the bootstrap directory, then the setup questions."""
    if not _stdin_is_terminal():
        typer.echo(
            "fabricgym setup asks questions, but standard input is not a terminal.\n"
            "Run it in a terminal, or add --non-interactive to take the defaults.",
            err=True,
        )
        raise typer.Exit(1)
    console.print("\n[bold cyan]FabricGym Setup[/bold cyan]")
    console.print("Answers are written to the workspace's config/fabricgym.local.yaml.\n")
    given = bootstrap_dir_from(bootstrap_dir) if bootstrap_dir else None
    default_bootstrap, default_ws, _ = setup_locations(bootstrap_dir=given)
    if workspace is None:
        workspace = Prompt.ask("Workspace directory", default=str(default_ws), console=_prompts)
    if bootstrap_dir is None:
        _prompts.print(
            "[dim]The bootstrap directory records where the workspace is; "
            "enter . for a portable install, in the current directory.[/dim]"
        )
        bootstrap_dir = Prompt.ask(
            "Bootstrap directory", default=str(default_bootstrap), console=_prompts
        )
    chosen = bootstrap_dir_from(bootstrap_dir)
    inst = (
        installation.open(bootstrap_dir=chosen, refresh=False) if is_installation(chosen) else None
    )
    answers = ask_questions(installation.setup_questions(inst))
    return workspace, bootstrap_dir, answers


def _nothing_to_say(report: installation.SetupReport) -> bool:
    """True when `report` would only restate the paths and an all-zero summary."""
    r = report.refresh
    return not (
        report.created
        or r.added
        or r.updated
        or r.removed
        or r.kept_modified
        or r.skipped_collisions
        or report.labs_move
        or report.pending
        or report.declined
        or report.settings_changed
    )


def _print_report(report: installation.SetupReport) -> None:
    """Print what setup did. Plain text, so paths are never wrapped."""
    echo = typer.echo
    if report.dry_run:
        echo("\nDry run: nothing was written.")
    echo(f"\nBootstrap directory: {report.bootstrap_dir}")
    echo(f"Workspace:           {report.workspace}")
    if report.created:
        echo("Would create:" if report.dry_run else "Created:")
        for path in report.created:
            echo(f"  {path}")
    r = report.refresh
    echo(
        f"Shipped files: {len(r.added)} added, {len(r.updated)} updated, "
        f"{len(r.removed)} removed, {len(r.unchanged)} unchanged"
    )
    for rel in r.kept_modified:
        echo(f"  kept your changes to {rel}; the shipped version is beside it as {rel}.shipped")
    for shipped, yours in r.skipped_collisions:
        echo(f"  not added {shipped}: your {yours} has its name; rename yours to get it")
    if report.labs_move:
        old, new = report.labs_move
        echo(f"Moved the lab-dirs file {old} to {new}")
    for name in report.pending:
        echo(f"Plugin {name}: install failed; it is retried on the next command")
    for name, reason in report.declined.items():
        echo(f"Plugin {name}: not initialized: {reason}")
    if report.settings_changed:
        local = report.workspace / LOCAL_SETTINGS
        echo(f"{'Would update' if report.dry_run else 'Updated'} {local}:")
        for key, (current, given) in report.settings_changed.items():
            echo(f"  {key}: {current} -> {given}")


def _offer_profile(bootstrap: Path, *, interactive: bool, add: bool, dry_run: bool) -> None:
    """Show the profile block for `bootstrap`; write it only with a yes or --add-to-profile."""
    edit = plan_profile_edit(profile_file(os.environ.get("SHELL", ""), Path.home()), bootstrap)
    echo = typer.echo
    if edit.action == "noop":
        return
    if edit.action == "foreign":
        echo(f"\n{edit.path} already sets {BOOTSTRAP_ENV} itself; it was left alone:")
        for line in edit.existing:
            echo(f"  {line}")
        return
    echo(
        "\nOnce the variable is set it wins over every other rule, so every command, "
        "from any directory, uses this bootstrap directory."
    )
    if edit.action == "print-only":
        echo("Add these lines to your shell's profile:\n")
        echo(edit.lines, nl=False)
        if add:
            shell = os.environ.get("SHELL", "")
            why = (
                f"SHELL is {shell}, which is neither bash nor zsh."
                if shell
                else "SHELL is not set."
            )
            typer.echo(
                f"--add-to-profile cannot choose a profile file: {why} Run setup again with "
                "SHELL=/bin/bash or SHELL=/bin/zsh, or add the lines above to your shell's "
                "profile yourself.",
                err=True,
            )
            raise typer.Exit(1)
        return
    if edit.action == "replace":
        echo(f"{edit.path} has the block with another path:")
        for line in edit.existing:
            echo(f"  {line}")
        echo(f"Replace its contents with these lines in {edit.path}:\n")
    else:
        echo(f"To set it, add these lines to {edit.path}:\n")
    echo(edit.lines)
    if dry_run:
        return
    if add or (interactive and Confirm.ask(f"Write them to {edit.path}?", default=False)):
        try:
            apply_profile_edit(edit)
        except (OSError, ValueError) as exc:
            typer.echo(f"Could not edit {edit.path}: {exc}", err=True)
            raise typer.Exit(1) from None
        echo(f"Wrote {edit.path}; it takes effect in a new shell.")
    elif not interactive:
        echo("Run setup again with --add-to-profile to add them.")


class ValidationResult:
    """Result of an environment validation check."""

    def __init__(self, name: str, passed: bool, message: str, fix: str | None = None):
        self.name = name
        self.passed = passed
        self.message = message
        self.fix = fix


def check_uv() -> ValidationResult:
    """Check if uv is installed and functional."""
    if not shutil.which("uv"):
        return ValidationResult(
            name="uv Package Manager",
            passed=False,
            message="uv not found in PATH",
            fix="Install uv:\n  macOS: brew install uv\n  Linux: curl -LsSf https://astral.sh/uv/install.sh | sh",
        )

    try:
        result = subprocess.run(["uv", "--version"], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            version = result.stdout.strip()
            return ValidationResult(name="uv Package Manager", passed=True, message=f"✓ {version}")
    except Exception as e:
        return ValidationResult(
            name="uv Package Manager",
            passed=False,
            message=f"uv command failed: {e}",
            fix="Reinstall uv",
        )

    return ValidationResult(name="uv Package Manager", passed=False, message="uv check failed")


def _command_name() -> str:
    """The command as the user types it: the clone's wrapper in a clone, else the installed one."""
    return "bin/fabricgym" if payload.is_editable() else "fabricgym"


def check_virtualenv() -> ValidationResult:
    """Check if running in a virtual environment."""
    in_venv = hasattr(sys, "real_prefix") or (
        hasattr(sys, "base_prefix") and sys.base_prefix != sys.prefix
    )

    if in_venv:
        return ValidationResult(
            name="Virtual Environment", passed=True, message=f"✓ Active venv: {sys.prefix}"
        )
    else:
        return ValidationResult(
            name="Virtual Environment",
            passed=False,
            message="Not running in virtualenv",
            fix=(
                "Run with uv:\n  uv sync\n  bin/fabricgym setup"
                if payload.is_editable()
                else "Install fabricgym with uv tool install fabricgym, "
                "or pip install it into a virtual environment."
            ),
        )


def check_docker() -> ValidationResult:
    """Check if Docker is installed and the daemon is running."""
    # Check if docker command exists
    if not shutil.which("docker"):
        return ValidationResult(
            name="Docker",
            passed=False,
            message="docker command not found",
            fix="Install Docker Desktop:\n  https://www.docker.com/products/docker-desktop",
        )

    # Check if Docker daemon is running
    try:
        result = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            # Extract version
            version_result = subprocess.run(
                ["docker", "--version"], capture_output=True, text=True, timeout=5
            )
            version = version_result.stdout.strip() if version_result.returncode == 0 else "unknown"
            return ValidationResult(
                name="Docker", passed=True, message=f"✓ {version} (daemon running)"
            )
        else:
            return ValidationResult(
                name="Docker",
                passed=False,
                message="Docker daemon not running",
                fix="Start Docker Desktop",
            )
    except Exception as e:
        return ValidationResult(
            name="Docker",
            passed=False,
            message=f"Docker check failed: {e}",
            fix="Ensure Docker Desktop is installed and running",
        )


def check_docker_compose() -> ValidationResult:
    """Check for docker compose (modern plugin only)."""
    from fabricgym._infrastructure.docker_utils import (
        detect_docker_compose,
        has_legacy_docker_compose,
    )

    compose_cmd = detect_docker_compose()

    if compose_cmd:
        return ValidationResult(
            name="Docker Compose", passed=True, message=f"✓ {compose_cmd.version}"
        )

    # Modern plugin not found - check if legacy binary exists for a better error
    if has_legacy_docker_compose():
        return ValidationResult(
            name="Docker Compose",
            passed=False,
            message="Found legacy 'docker-compose' but fabricgym requires the modern 'docker compose' plugin",
            fix="Upgrade to Docker Compose V2 plugin:\n"
            "  1. Install Docker Desktop (includes plugin): https://www.docker.com/products/docker-desktop\n"
            "     Or install the plugin standalone: https://docs.docker.com/compose/install/\n"
            "  2. Verify: docker compose version\n"
            "  3. Remove legacy binary: pip uninstall docker-compose",
        )

    return ValidationResult(
        name="Docker Compose",
        passed=False,
        message="'docker compose' not found",
        fix="Install Docker Compose V2 plugin:\n"
        "  Install Docker Desktop: https://www.docker.com/products/docker-desktop\n"
        "  Or install standalone: https://docs.docker.com/compose/install/",
    )


def check_containerlab() -> ValidationResult:
    """Check if containerlab is available (binary or Docker image)."""
    from fabricgym._infrastructure.fabric.containerlab_deployer import CONTAINERLAB_IMAGE

    # Check for containerlab binary
    clab_binary = shutil.which("containerlab")
    if clab_binary:
        try:
            result = subprocess.run(
                ["containerlab", "version"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            version = result.stdout.strip().split("\n")[0] if result.returncode == 0 else "unknown"
            return ValidationResult(
                name="Containerlab",
                passed=True,
                message=f"✓ Using containerlab binary ({version})",
            )
        except Exception as e:
            return ValidationResult(
                name="Containerlab",
                passed=False,
                message=f"containerlab binary found but failed to run: {e}",
            )

    # Check for containerlab Docker image as fallback
    if shutil.which("docker"):
        try:
            result = subprocess.run(
                ["docker", "image", "inspect", CONTAINERLAB_IMAGE],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode == 0:
                message = f"✓ Using Docker fallback ({CONTAINERLAB_IMAGE})"
                if sys.platform == "linux":
                    message += (
                        "\n  Tip: Install the containerlab binary for better performance:\n"
                        '  bash -c "$(curl -sL https://get.containerlab.dev)"'
                    )
                return ValidationResult(name="Containerlab", passed=True, message=message)
        except Exception:
            pass

    return ValidationResult(
        name="Containerlab",
        passed=False,
        message="containerlab not found (no binary, no Docker image)",
        fix="Install containerlab:\n"
        '  bash -c "$(curl -sL https://get.containerlab.dev)"\n'
        f"  Or pull the Docker image: docker pull {CONTAINERLAB_IMAGE}",
    )


def check_python_deps() -> ValidationResult:
    """Check if Python dependencies are installed."""
    try:
        # Try importing a key dependency
        import pydantic  # noqa: F401
        import typer  # noqa: F401
        import yaml  # noqa: F401

        return ValidationResult(
            name="Python Dependencies",
            passed=True,
            message=f"✓ Installed (Pydantic {pydantic.__version__})",
        )
    except ImportError as e:
        return ValidationResult(
            name="Python Dependencies",
            passed=False,
            message=f"Missing dependency: {e.name}",
            fix="Install dependencies:\n  uv sync",
        )


def _completion_install_path(shell: str) -> Path | None:
    """Where typer installs the completion script for `shell` (None if unsupported)."""
    return {
        "bash": Path.home() / ".bash_completions" / "fabricgym.sh",
        "zsh": Path.home() / ".zfunc" / "_fabricgym",
        "fish": Path.home() / ".config" / "fish" / "completions" / "fabricgym.fish",
    }.get(shell)


def _completion_fingerprint_path(shell: str) -> Path | None:
    """The fingerprint cache in the bootstrap directory (None with no installation)."""
    from fabricgym._config.installation.api import current

    try:
        return current().bootstrap_dir / f"completion-fingerprint-{shell}"
    except installation.InstallationError:
        return None


def _resolve_current_shell() -> str | None:
    """Best-effort shell detection from $SHELL env var; only returns the trio we manage."""
    name = Path(os.environ.get("SHELL", "")).name
    return name if name in {"bash", "zsh", "fish"} else None


def _completion_fingerprint(shell: str, install_path: Path) -> str | None:
    """Compute the fingerprint for an installed completion file, or None on error."""
    from fabricgym._version import __version__

    try:
        stat = install_path.stat()
    except OSError:
        return None
    return f"{__version__}:{shell}:{stat.st_size}:{int(stat.st_mtime)}"


def _save_completion_fingerprint(shell: str, install_path: Path) -> None:
    """Persist the current fingerprint so warn_if_completion_stale() can short-circuit."""
    fp = _completion_fingerprint(shell, install_path)
    if fp is None:
        return
    cache_path = _completion_fingerprint_path(shell)
    if cache_path is None:
        return
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(fp)
    except OSError:
        pass


def warn_if_completion_stale() -> None:
    """Print a one-line stderr warning if installed completion has drifted from current CLI.

    Called from `main_callback` on every fabricgym invocation. Cost is a single stat+read
    on the up-to-date path (cached via per-shell fingerprint in the bootstrap directory). Silenced
    by `FABRICGYM_DISABLE_COMPLETION_CHECK=1`.
    """
    if os.environ.get("FABRICGYM_DISABLE_COMPLETION_CHECK") == "1":
        return
    shell = _resolve_current_shell()
    if shell is None:
        return
    install_path = _completion_install_path(shell)
    if install_path is None or not install_path.exists():
        return
    fp = _completion_fingerprint(shell, install_path)
    if fp is None:
        return
    cache_path = _completion_fingerprint_path(shell)
    if cache_path is None:
        return  # no installation yet: the command's own lookup reports that
    try:
        if cache_path.exists() and cache_path.read_text().strip() == fp:
            return
    except OSError:
        pass

    try:
        from fabricgym._cli._completion import completion_script

        installed = install_path.read_text()
        current = completion_script(shell)
    except Exception:
        return

    if installed.strip() == current.strip():
        _save_completion_fingerprint(shell, install_path)
        return

    sys.stderr.write(
        f"\n[fabricgym] Shell completion is out of date. "
        f"Regenerate: fabricgym setup install-completion --shell {shell}\n"
        f"  (silence: export FABRICGYM_DISABLE_COMPLETION_CHECK=1)\n\n"
    )


def check_completion() -> ValidationResult:
    """Detect installed shell-completion scripts that drifted from the current CLI.

    Compares the installed file's content with the script typer would write now. Always returns passed=True (stale completion is informational, not
    a verify failure); the regenerate command is embedded in the message.
    """
    from fabricgym._cli._completion import completion_script

    shell = _resolve_current_shell()
    if shell is None:
        return ValidationResult(
            name="Shell Completion", passed=True, message="Shell not detected (skipped)"
        )

    installed_path = _completion_install_path(shell)
    if installed_path is None:
        return ValidationResult(name="Shell Completion", passed=True, message=f"Skipped ({shell})")
    if not installed_path.exists():
        return ValidationResult(
            name="Shell Completion",
            passed=True,
            message=f"Not installed (run 'fabricgym setup install-completion --shell {shell}' to enable)",
        )

    try:
        installed_content = installed_path.read_text()
    except OSError as exc:
        return ValidationResult(
            name="Shell Completion",
            passed=True,
            message=f"Could not read {installed_path}: {exc}",
        )

    current_content = completion_script(shell)
    if installed_content.strip() == current_content.strip():
        _save_completion_fingerprint(shell, installed_path)
        return ValidationResult(
            name="Shell Completion",
            passed=True,
            message=f"Up to date ({installed_path.name})",
        )

    return ValidationResult(
        name="Shell Completion",
        passed=True,
        message=f"Out of date — regenerate: fabricgym setup install-completion --shell {shell}",
    )


def _run_verify_checks(
    verbose: bool = False, smoke_test: bool = False, workspace: Path | None = None
) -> bool:
    """Run env health checks and print results. Return True if all passed.

    ``workspace`` is the installation's, for the example-fabric path the summary
    suggests; without one the summary says to look in the workspace.
    """
    console.print("\n[bold cyan]FabricGym Environment Validation[/bold cyan]\n")

    # Run all checks
    checks = [
        check_uv(),
        check_virtualenv(),
        check_docker(),
        check_docker_compose(),
        check_containerlab(),
        check_python_deps(),
        check_completion(),
    ]

    # Create results table
    table = Table(show_header=True, header_style="bold cyan")
    table.add_column("Component", style="cyan")
    table.add_column("Status", style="green")
    table.add_column("Details")

    all_passed = True
    for check in checks:
        if check.passed:
            status = "[green]✓ PASS[/green]"
        else:
            status = "[red]✗ FAIL[/red]"
            all_passed = False

        table.add_row(check.name, status, check.message)

    console.print(table)

    # Show fixes for failed checks
    failed_checks = [c for c in checks if not c.passed]
    if failed_checks:
        console.print("\n[bold yellow]Required Actions:[/bold yellow]\n")
        for i, check in enumerate(failed_checks, 1):
            console.print(f"[yellow]{i}. {check.name}:[/yellow]")
            if check.fix:
                console.print(f"   {check.fix}\n")
            else:
                console.print(f"   {check.message}\n")

    # Summary
    if all_passed:
        fabricgym = _command_name()
        # Labels, not paths: both commands resolve them through the installation from
        # any directory, and fabric build writes into the workspace's fabric/bound/.
        examples = (
            f"[cyan]ls {escape(str(workspace / 'fabric' / 'examples'))}/[/cyan]"
            if workspace is not None
            else "[cyan]fabric/examples/[/cyan] in your workspace"
        )
        console.print(
            Panel(
                "[bold green]✓ All checks passed![/bold green]\n\n"
                "Your environment is ready to run fabricgym experiments.\n\n"
                "Next steps:\n"
                f"  • Run validation with smoke test: [cyan]{fabricgym} setup verify --smoke-test[/cyan]\n"
                f"  • Run a quick experiment: [cyan]{fabricgym} fabric build p2p-linux && {fabricgym} run traffic -t p2p-linux[/cyan]\n"
                f"  • View the example fabrics: {examples}\n"
                f"  • Get help: [cyan]{fabricgym} --help[/cyan]",
                title="Environment Ready",
                border_style="green",
            )
        )

        # Run smoke test if requested
        if smoke_test:
            console.print("\n[bold cyan]Running smoke test...[/bold cyan]\n")
            run_smoke_test()

        return True
    else:
        console.print(
            Panel(
                f"[bold red]✗ {len(failed_checks)} check(s) failed[/bold red]\n\n"
                "Please fix the issues above before running experiments.",
                title="Action Required",
                border_style="red",
            )
        )
        return False


def _discovered_rule(bootstrap_dir: Path) -> str | None:
    """The rule by which a later command here would find ``bootstrap_dir``; None if it would not."""
    try:
        located = locate()
    except NoInstallationError:
        return None
    return located.rule if located.bootstrap_dir.resolve() == bootstrap_dir.resolve() else None


def _report_installation(
    bootstrap_dir: Path | None, *, discovered: bool = False, quiet: bool = False
) -> bool:
    """Print the installation found and each component's versions; True if it is sound.

    With ``discovered`` (setup's report, D32.4), the rule shown is the one a later
    command from here would find it by, and ``none`` with a hint when no rule would.
    With ``quiet``, nothing is printed when it is sound and found from here.
    """
    header = "\n[bold cyan]FabricGym Installation[/bold cyan]\n"
    if not quiet:
        console.print(header)
    try:
        inst = installation.open(bootstrap_dir=bootstrap_dir)
    except installation.InstallationError as exc:
        typer.echo(str(exc), err=True)
        return False
    report = installation.verify(inst)
    rule = _discovered_rule(report.bootstrap_dir) if discovered else report.rule
    lines = [
        f"Bootstrap directory: {report.bootstrap_dir} (found by: {rule or 'none'})",
        f"Workspace:           {report.workspace}",
        f"Settings file:       {report.settings_file}",
    ]
    sound = True
    for c in report.components:
        kind = " (editable)" if c.editable else ""
        state = ""
        if c.pending:
            state = "; install pending"
        elif not c.initialized:
            state = "; not initialized"
        note = f": {c.note}" if c.note else ""
        if c.installed is None and not c.pending:
            # Uninstalling a plugin is allowed: nothing else needs it, so it is not a problem.
            lines.append(f"  {c.name}: recorded {c.recorded}, not installed")
            continue
        lines.append(
            f"  {c.name}: recorded {c.recorded}, installed {c.installed}{kind}{state}{note}"
        )
        lines.extend(f"    problem: {problem}" for problem in c.problems)
        sound = sound and not c.pending and not c.problems
    if rule is None:
        lines.append(f"Not found from here without --bootstrap-dir or {BOOTSTRAP_ENV}.")
    if quiet and sound and rule is not None:
        return sound
    if quiet:
        console.print(header)
    for line in lines:
        typer.echo(line)
    return sound


@setup_app.command("verify")
def verify(
    ctx: typer.Context,
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show detailed output"),
    smoke_test: bool = typer.Option(False, "--smoke-test", help="Run a quick smoke test"),
) -> None:
    """Report the installation, then check the environment (Python, Docker, containerlab, SSH)."""
    bootstrap_dir = ctx.find_root().params.get("bootstrap_dir")
    found = _report_installation(bootstrap_dir)
    try:
        workspace: Path | None = installation.open(
            bootstrap_dir=bootstrap_dir, refresh=False
        ).workspace
    except installation.InstallationError:
        workspace = None  # already reported above
    passed = _run_verify_checks(verbose=verbose, smoke_test=smoke_test, workspace=workspace)
    raise typer.Exit(code=0 if passed and found else 1)


@setup_app.command("install-completion")
def install_completion(
    shell: Optional[Shell] = typer.Option(
        None,
        "--shell",
        help="Target shell (auto-detected if omitted).",
    ),
) -> None:
    """Install shell completion for fabricgym."""
    from fabricgym._cli._completion import install

    installed_shell, path = install(shell=shell)
    _save_completion_fingerprint(installed_shell, path)
    typer.secho(f"{installed_shell} completion installed in {path}", fg=typer.colors.GREEN)
    typer.echo("Completion will take effect once you restart the terminal.")


@setup_app.command("show-completion")
def show_completion(
    ctx: typer.Context,
    shell: Optional[Shell] = typer.Option(
        None,
        "--shell",
        help="Target shell (auto-detected if omitted).",
    ),
) -> None:
    """Print shell completion script to stdout."""
    from fabricgym._cli._completion import completion_script, shell_name

    prog_name = ctx.find_root().info_name or "fabricgym"
    complete_var = "_{}_COMPLETE".format(prog_name.replace("-", "_").upper())
    target_shell = shell or shell_name()
    assert target_shell is not None
    script = completion_script(target_shell, prog_name=prog_name, complete_var=complete_var)
    typer.echo(script)


def run_smoke_test():
    """Run a quick smoke test to verify the system is working."""
    from fabricgym._config.fabric_paths import load_fabric_paths

    console.print("[dim]Looking for a minimal spec...[/dim]")

    # Prefer the smallest single-file spec for a quick smoke, from the workspace's
    # library whatever the working directory.
    fabric_dir = load_fabric_paths().library.fabric_dir
    test_specs = [
        fabric_dir / "examples" / "p2p-linux.yaml",
        fabric_dir / "examples" / "flat-linux.yaml",
    ]

    test_spec = None
    for spec in test_specs:
        if spec.exists():
            test_spec = spec
            break

    if not test_spec:
        console.print(
            f"[yellow]No smoke spec in {fabric_dir / 'examples'}, skipping smoke test "
            "(run fabricgym setup to restore it)[/yellow]"
        )
        return

    # Derive the bound output path that `fabric build` will write.
    bound_path = fabric_dir / "bound" / test_spec.name

    console.print(f"[dim]Using spec: {test_spec}[/dim]\n")

    try:
        # Step 1: resolve spec → BoundTopology.
        build_cmd = [sys.executable, "-m", "fabricgym", "fabric", "build", str(test_spec)]
        console.print(f"[dim]Running: {' '.join(build_cmd)}[/dim]\n")
        build_result = subprocess.run(
            build_cmd,
            capture_output=False,
            timeout=60,
        )
        if build_result.returncode != 0:
            console.print(
                f"\n[bold red]✗ Smoke test failed: fabric build exited {build_result.returncode}[/bold red]"
            )
            return

        # Step 2: run a minimal experiment against the built bound topology.
        run_cmd = [
            sys.executable,
            "-m",
            "fabricgym",
            "run",
            "--topology",
            str(bound_path),
            "--message-sizes",
            "1",
            "--repetitions",
            "1",
        ]

        console.print(f"[dim]Running: {' '.join(run_cmd)}[/dim]\n")

        result = subprocess.run(
            run_cmd,
            capture_output=False,  # Show output in real-time
            timeout=120,  # 2 minute timeout
        )

        if result.returncode == 0:
            console.print("\n[bold green]✓ Smoke test passed![/bold green]")
        else:
            console.print(
                f"\n[bold red]✗ Smoke test failed (exit code: {result.returncode})[/bold red]"
            )

    except subprocess.TimeoutExpired:
        console.print("\n[bold red]✗ Smoke test timed out[/bold red]")
    except Exception as e:
        console.print(f"\n[bold red]✗ Smoke test error: {e}[/bold red]")
