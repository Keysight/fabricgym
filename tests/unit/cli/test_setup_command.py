"""`fabricgym setup` as a wrapper over `installation.setup` (docs/site/contributing/design/installation.md#setup).

HOME, the working directory and ``FABRICGYM_BOOTSTRAP_DIR`` are isolated per test, and
``SHELL`` is zsh, so the profile file is ``$HOME/.zshenv``.
"""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym._cli import setup as setup_cli
from fabricgym._cli.main import app
from fabricgym._config.installation import components, payload, reconcile
from fabricgym._config.installation.api import outside_home_warning
from fabricgym._config.installation.components import SetupComponent
from fabricgym._config.installation.locate import BOOTSTRAP_ENV, is_installation
from fabricgym._config.installation.profile import BEGIN_MARKER
from fabricgym._config.installation.record import read_record, workspace_path
from fabricgym._version import __version__

pytestmark = [pytest.mark.unit, pytest.mark.no_installation]

# Enter for every core question (hosts empty, so its user is not asked).
ALL_DEFAULTS = "\n" * 6


@pytest.fixture
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    home = tmp_path / "home"
    cwd = tmp_path / "cwd"
    home.mkdir()
    cwd.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.chdir(cwd)
    monkeypatch.delenv(BOOTSTRAP_ENV, raising=False)
    monkeypatch.setenv("FABRICGYM_DISABLE_COMPLETION_CHECK", "1")
    monkeypatch.setattr(setup_cli, "_run_verify_checks", lambda *a, **k: True)
    return SimpleNamespace(tmp=tmp_path, home=home, cwd=cwd, zshenv=home / ".zshenv")


def invoke(*args: str, input: str | None = None):  # type: ignore[no-untyped-def]
    return CliRunner().invoke(app, list(args), input=input)


def workspace_of(bootstrap: Path) -> Path:
    return workspace_path(bootstrap, read_record(bootstrap))


def test_setup_non_interactive_defaults_to_home_fabricgym_and_dot_fabricgym(place):
    result = invoke("setup", "--non-interactive")

    assert result.exit_code == 0, result.output
    bootstrap = place.home / ".fabricgym"
    assert is_installation(bootstrap)
    assert workspace_of(bootstrap) == (place.home / "fabricgym").resolve()
    assert (place.home / "fabricgym" / "config" / "fabricgym.yaml").is_file()
    assert "WARNING" not in result.output
    assert not place.zshenv.exists()


def test_bootstrap_dir_dot_means_dot_fabricgym(place):
    result = invoke("setup", "--bootstrap-dir", ".", "--non-interactive")

    assert result.exit_code == 0, result.output
    assert is_installation(place.cwd / ".fabricgym")


def test_portable_and_bootstrap_dir_together_are_a_usage_error(place):
    result = invoke("setup", "--portable", "--bootstrap-dir", "x", "--non-interactive")

    assert result.exit_code == 2
    assert not (place.cwd / ".fabricgym").exists()


def test_dir_and_bootstrap_dir_are_independent(place):
    ws = place.tmp / "ws"
    bootstrap = place.tmp / "boot" / ".fabricgym"
    only_dir = place.tmp / "only-dir"

    both = invoke("setup", "--non-interactive", "--dir", str(ws), "--bootstrap-dir", str(bootstrap))
    dir_alone = invoke("setup", "--non-interactive", "--dir", str(only_dir))

    assert both.exit_code == 0, both.output
    assert dir_alone.exit_code == 0, dir_alone.output
    assert workspace_of(bootstrap) == ws.resolve()
    assert read_record(bootstrap).workspace == str(ws.resolve())
    assert workspace_of(place.home / ".fabricgym") == only_dir.resolve()


def test_bootstrap_dir_alone_keeps_the_workspace_at_home_fabricgym(place):
    other = place.tmp / "other" / ".fabricgym"
    home_ws = (place.home / "fabricgym").resolve()

    result = invoke("setup", "--non-interactive", "--bootstrap-dir", str(other))

    assert result.exit_code == 0, result.output
    assert workspace_of(other) == home_ws
    assert read_record(other).workspace == str(home_ws)
    assert not (other.parent / "config").exists()


@pytest.mark.parametrize("form", ["setup-option", "global-flag", "env"])
def test_a_named_bootstrap_dir_never_moves_the_workspace_however_named(place, monkeypatch, form):
    other = place.tmp / "other" / ".fabricgym"
    home_ws = (place.home / "fabricgym").resolve()
    args = ["setup", "--non-interactive"]
    if form == "setup-option":
        args += ["--bootstrap-dir", str(other)]
    elif form == "global-flag":
        args = ["--bootstrap-dir", str(other), *args]
    else:
        monkeypatch.setenv(BOOTSTRAP_ENV, str(other))

    result = invoke(*args)

    assert result.exit_code == 0, result.output
    assert workspace_of(other) == home_ws
    assert read_record(other).workspace == str(home_ws)
    assert not (other.parent / "config").exists()


def test_the_wizard_offers_home_fabricgym_whatever_the_global_bootstrap_dir(place):
    other = place.tmp / "other" / ".fabricgym"
    home_ws = (place.home / "fabricgym").resolve()

    result = invoke("--bootstrap-dir", str(other), "setup", input="\n" * 20)

    assert result.exit_code == 0, result.output
    assert f"Workspace directory ({home_ws})" in result.output
    assert workspace_of(other) == home_ws
    assert read_record(other).workspace == str(home_ws)
    assert not (other.parent / "config").exists()


def test_portable_is_bootstrap_dir_dot_and_dir_dot(place):
    result = invoke("setup", "--portable", "--non-interactive")

    assert result.exit_code == 0, result.output
    bootstrap = place.cwd / ".fabricgym"
    assert is_installation(bootstrap)
    assert read_record(bootstrap).workspace == "."
    assert (place.cwd / "config" / "fabricgym.yaml").is_file()
    assert not (place.home / ".fabricgym").exists()
    assert not (place.home / "fabricgym").exists()


def test_portable_and_dir_together_are_a_usage_error(place):
    result = invoke("setup", "--portable", "--dir", "x", "--non-interactive")

    assert result.exit_code == 2
    assert not (place.cwd / ".fabricgym").exists()
    assert not (place.cwd / "x").exists()


def test_bootstrap_dir_dot_alone_puts_the_workspace_at_home_fabricgym(place):
    result = invoke("setup", "--bootstrap-dir", ".", "--non-interactive")

    assert result.exit_code == 0, result.output
    assert workspace_of(place.cwd / ".fabricgym") == (place.home / "fabricgym").resolve()


def test_a_relative_dir_beside_a_portable_bootstrap_is_stored_relative(place):
    result = invoke("setup", "--bootstrap-dir", ".", "--dir", "fg", "--non-interactive")

    assert result.exit_code == 0, result.output
    assert workspace_of(place.cwd / ".fabricgym") == (place.cwd / "fg").resolve()
    assert read_record(place.cwd / ".fabricgym").workspace == "fg"


def test_dir_defaults_to_the_recorded_workspace(place):
    first = invoke(
        "setup", "--bootstrap-dir", "lab", "--dir", str(place.tmp / "w"), "--non-interactive"
    )
    again = invoke("setup", "--bootstrap-dir", "lab", "--non-interactive")

    assert first.exit_code == 0, first.output
    assert again.exit_code == 0, again.output
    assert workspace_of(place.cwd / "lab" / ".fabricgym") == (place.tmp / "w").resolve()


def test_home_bootstrap_dir_given_keeps_the_home_workspace(place):
    result = invoke("setup", "--non-interactive", "--bootstrap-dir", str(place.home / ".fabricgym"))

    assert result.exit_code == 0, result.output
    assert workspace_of(place.home / ".fabricgym") == (place.home / "fabricgym").resolve()


def test_wizard_options_before_a_subcommand_are_a_usage_error(place):
    result = invoke("setup", "--bootstrap-dir", str(place.tmp / "x"), "verify")

    assert result.exit_code == 2
    assert "--bootstrap-dir" in result.output
    assert "before setup" in result.output


def test_wizard_asks_workspace_then_bootstrap_dir_with_dot_note(place):
    ws = place.tmp / "my-ws"

    result = invoke("setup", input=f"{ws}\n.\n{ALL_DEFAULTS}n\n")

    assert result.exit_code == 0, result.output
    out = result.stdout
    asked_ws = out.index("Workspace directory")
    asked_bootstrap = out.index("Bootstrap directory")
    asked_results = out.index("Where to store experiment results (runs, reports, experiments)?")
    assert asked_ws < asked_bootstrap < asked_results
    assert str(place.home / "fabricgym") in out[asked_ws:asked_bootstrap]
    assert "enter . for a portable install" in out[asked_ws:asked_results]
    assert str(place.home / ".fabricgym") in out[asked_bootstrap:asked_results]
    assert "SSH username" not in out
    bootstrap = place.cwd / ".fabricgym"
    assert workspace_of(bootstrap) == ws.resolve()
    # Asked about the profile, answered no: nothing written.
    assert str(place.zshenv) in out
    assert not place.zshenv.exists()


def test_wizard_writes_the_answers_to_the_workspace_local_settings(place):
    answers = (
        "\n\n\n\n\n256,1024\n3\n\n"  # ws, bootstrap, hosts, results, cleanup, sizes, reps, quiet
    )
    result = invoke("setup", input=answers)

    assert result.exit_code == 0, result.output
    local = (place.home / "fabricgym" / "config" / "fabricgym.local.yaml").read_text()
    assert "repetitions: 3" in local
    assert "1024" in local
    assert not (place.home / ".fabricgym" / "fabricgym.local.yaml").exists()


def test_wizard_asks_the_ssh_user_after_a_host(place):
    answers = "\n\nhost0.example.com\ntestuser\n\n\n\n\n\n"

    result = invoke("setup", input=answers)

    assert result.exit_code == 0, result.output
    assert "SSH username for that host" in result.stdout
    local = (place.home / "fabricgym" / "config" / "fabricgym.local.yaml").read_text()
    assert "host0.example.com" in local
    assert "user: testuser" in local


def test_nondefault_bootstrap_dir_prints_the_warning_and_offers_the_profile(place):
    bootstrap = place.tmp / "b" / ".fabricgym"

    result = invoke("setup", "--non-interactive", "--bootstrap-dir", str(bootstrap))

    assert result.exit_code == 0, result.output
    warning = outside_home_warning(bootstrap)
    assert warning is not None
    assert warning in result.stderr
    assert str(place.zshenv) in result.stdout
    assert BEGIN_MARKER in result.stdout
    assert f'export {BOOTSTRAP_ENV}="{bootstrap}"' in result.stdout
    assert "--add-to-profile" in result.stdout
    assert not place.zshenv.exists()


def test_a_clones_own_bootstrap_dir_gets_no_warning_or_profile_offer(place, monkeypatch):
    # bin/fabricgym exports the variable, so the clone needs neither (D19).
    clone = place.tmp / "clone"
    clone.mkdir()
    monkeypatch.setattr(payload, "_CLONE_ROOT", clone)
    bootstrap = clone / ".fabricgym"

    result = invoke("setup", "--bootstrap-dir", str(bootstrap), input=f"\n{ALL_DEFAULTS}")

    assert result.exit_code == 0, result.output
    assert "WARNING" not in result.output
    assert BEGIN_MARKER not in result.output
    assert not place.zshenv.exists()


def test_the_clone_path_from_a_wheel_still_gets_the_warning(place, monkeypatch):
    clone = place.tmp / "clone"
    clone.mkdir()
    package = place.tmp / "package"
    (package / "fabric").mkdir(parents=True)
    monkeypatch.setattr(payload, "_CLONE_ROOT", clone)
    monkeypatch.setattr(payload, "_PACKAGE_PAYLOAD", package)
    bootstrap = clone / ".fabricgym"

    warning = outside_home_warning(bootstrap)

    assert warning is not None
    assert str(bootstrap) in warning


def test_interactive_profile_offer_applies_on_yes(place):
    bootstrap = place.tmp / "b" / ".fabricgym"

    result = invoke("setup", "--bootstrap-dir", str(bootstrap), input=f"\n{ALL_DEFAULTS}y\n")

    assert result.exit_code == 0, result.output
    assert f'export {BOOTSTRAP_ENV}="{bootstrap}"' in place.zshenv.read_text()


def test_add_to_profile_applies_once(place):
    bootstrap = place.tmp / "b" / ".fabricgym"
    args = ("setup", "--non-interactive", "--add-to-profile", "--bootstrap-dir", str(bootstrap))

    first = invoke(*args)
    second = invoke(*args)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    text = place.zshenv.read_text()
    assert text.count(BEGIN_MARKER) == 1
    assert text.count(f"{BOOTSTRAP_ENV}=") == 1


def test_a_hand_written_assignment_is_shown_and_left_alone(place):
    place.zshenv.write_text(f"export {BOOTSTRAP_ENV}=/mine\n")
    bootstrap = place.tmp / "b" / ".fabricgym"

    result = invoke(
        "setup", "--non-interactive", "--add-to-profile", "--bootstrap-dir", str(bootstrap)
    )

    assert result.exit_code == 0, result.output
    assert f"export {BOOTSTRAP_ENV}=/mine" in result.stdout
    assert "left alone" in result.stdout
    assert place.zshenv.read_text() == f"export {BOOTSTRAP_ENV}=/mine\n"


def test_dry_run_writes_nothing(place):
    result = invoke("setup", "--non-interactive", "--dry-run", "--add-to-profile", "--portable")

    assert result.exit_code == 0, result.output
    assert "Dry run" in result.stdout
    assert str(place.cwd / ".fabricgym") in result.stdout
    assert list(place.cwd.iterdir()) == []
    assert list(place.home.iterdir()) == []


def test_rerun_wizard_offers_current_answers_as_defaults(place):
    ws = place.tmp / "ws"
    first = invoke("setup", input=f"{ws}\n\n\n\n\n\n3\n\n")
    second = invoke("setup", input=f"\n\n{ALL_DEFAULTS}")

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    out = second.stdout
    asked_ws = out.index("Workspace directory")
    asked_bootstrap = out.index("Bootstrap directory")
    assert str(ws.resolve()) in out[asked_ws:asked_bootstrap]
    assert "Repetitions per size (3)" in out
    assert "Updated " not in out


def test_rerun_with_a_changed_answer_writes_it(place):
    invoke("setup", input="\n\n\n\n\n\n3\n\n")
    local = place.home / "fabricgym" / "config" / "fabricgym.local.yaml"

    result = invoke("setup", input="\n\n\n\n\n\n4\n\n")

    assert result.exit_code == 0, result.output
    out = result.stdout
    assert f"Updated {local}:" in out
    assert "  workload_defaults.repetitions: 3 -> 4" in out.splitlines()
    assert yaml.safe_load(local.read_text())["workload_defaults"]["repetitions"] == 4


def test_moving_the_workspace_is_refused(place):
    invoke("setup", "--non-interactive")

    result = invoke("setup", "--non-interactive", "--dir", str(place.tmp / "elsewhere"))

    assert result.exit_code == 1
    assert "moving a workspace is not supported" in result.stderr


def test_setup_prints_what_it_created(place):
    result = invoke("setup", "--non-interactive")

    assert result.exit_code == 0, result.output
    assert str(place.home / ".fabricgym" / "fabricgym.yaml") in result.stdout
    assert f"  {(place.home / 'fabricgym').resolve() / 'config' / 'labs.yaml'}\n" in result.stdout


def test_a_failing_initialize_exits_1_naming_the_plugin_without_a_traceback(place, monkeypatch):
    def boom(ctx):
        raise RuntimeError("boom")

    discover = reconcile.discover_components
    monkeypatch.setattr(reconcile, "discover_components", lambda: [*discover(), failing])
    monkeypatch.setattr(components, "installed_version", lambda name: "1.0.0")
    failing = SetupComponent(name="fake-a", initialize=boom)

    result = invoke("setup", "--non-interactive")

    assert result.exit_code == 1
    assert "Plugin fake-a: initialize failed: boom" in result.output.splitlines()
    assert "Traceback" not in result.output


def test_a_failing_initialize_still_prints_the_installation_it_made(place, monkeypatch):
    def boom(ctx):
        raise RuntimeError("boom")

    discover = reconcile.discover_components
    monkeypatch.setattr(reconcile, "discover_components", lambda: [*discover(), failing])
    monkeypatch.setattr(components, "installed_version", lambda name: "1.0.0")
    failing = SetupComponent(name="fake-a", initialize=boom)

    result = invoke("setup", "--non-interactive")

    assert result.exit_code == 1
    bootstrap = place.home / ".fabricgym"
    assert f"Bootstrap directory: {bootstrap}" in result.stdout
    assert "  fake-a: recorded 1.0.0, installed 1.0.0; not initialized" in result.stdout
    assert "Plugin fake-a: initialize failed: boom" in result.stderr.splitlines()


def test_several_long_initialize_failures_keep_one_line_each(place, monkeypatch):
    """A long or multi-line error would scroll the others away: one line each, the rest logged."""

    def long_failure(ctx):
        raise RuntimeError("uv build failed\n" + "\n".join(f"log line {i}" for i in range(200)))

    def wide_failure(ctx):
        raise RuntimeError("x" * 500)

    discover = reconcile.discover_components
    extra = [
        SetupComponent(name="fake-a", initialize=long_failure),
        SetupComponent(name="fake-b", initialize=wide_failure),
    ]
    monkeypatch.setattr(reconcile, "discover_components", lambda: [*discover(), *extra])
    monkeypatch.setattr(components, "installed_version", lambda name: "1.0.0")

    result = invoke("setup", "--non-interactive")

    assert result.exit_code == 1
    err = result.stderr.splitlines()
    assert "Plugin fake-a: initialize failed: uv build failed" in err
    assert "log line 1" not in result.stderr
    (wide,) = [line for line in err if line.startswith("Plugin fake-b:")]
    assert len(wide) <= len("Plugin fake-b: initialize failed: ") + 160
    log = place.home / ".fabricgym" / "logs" / "setup-initialize.log"
    assert f"Full errors: {log}" in err
    assert "log line 199" in log.read_text() and "x" * 500 in log.read_text()


def test_a_short_initialize_failure_writes_no_log(place, monkeypatch):
    def boom(ctx):
        raise RuntimeError("boom")

    discover = reconcile.discover_components
    failing = SetupComponent(name="fake-a", initialize=boom)
    monkeypatch.setattr(reconcile, "discover_components", lambda: [*discover(), failing])
    monkeypatch.setattr(components, "installed_version", lambda name: "1.0.0")

    result = invoke("setup", "--non-interactive")

    assert result.exit_code == 1
    assert "Full errors:" not in result.stderr
    assert not (place.home / ".fabricgym" / "logs" / "setup-initialize.log").exists()


def test_verify_says_a_recorded_plugin_is_no_longer_installed(place, monkeypatch):
    plugin = SetupComponent(name="fake-a")
    discover = reconcile.discover_components
    monkeypatch.setattr(reconcile, "discover_components", lambda: [*discover(), plugin])
    monkeypatch.setattr(components, "installed_version", lambda name: "1.0.0")
    assert invoke("setup", "--non-interactive").exit_code == 0
    monkeypatch.setattr(reconcile, "discover_components", discover)
    monkeypatch.setattr(
        components, "installed_version", lambda name: None if name == "fake-a" else "1.0.0"
    )

    result = invoke("setup", "verify")

    assert result.exit_code == 0, result.output
    assert "  fake-a: recorded 1.0.0, not installed" in result.stdout.splitlines()
    assert "None" not in result.stdout


def test_setup_exits_1_when_an_installation_check_fails(place, monkeypatch):
    stale = SetupComponent(name="fake-a", check=lambda ctx: ["stale env"])
    discover = reconcile.discover_components
    monkeypatch.setattr(reconcile, "discover_components", lambda: [*discover(), stale])
    monkeypatch.setattr(components, "installed_version", lambda name: "1.0.0")

    result = invoke("setup", "--non-interactive")

    assert result.exit_code == 1
    assert "    problem: stale env" in result.output.splitlines()


def test_setup_exit_status_ignores_the_environment_checks(place, monkeypatch):
    monkeypatch.setattr(setup_cli, "_run_verify_checks", lambda *a, **k: False)

    assert invoke("setup", "--non-interactive").exit_code == 0


def test_quiet_setup_that_changes_nothing_prints_nothing_and_skips_the_checks(place, monkeypatch):
    invoke("setup", "--non-interactive")
    checked = []
    monkeypatch.setattr(setup_cli, "_run_verify_checks", lambda *a, **k: checked.append(1))

    result = invoke("setup", "--non-interactive", "--quiet")

    assert result.exit_code == 0, result.output
    assert result.output == ""
    assert checked == []


def test_quiet_setup_still_prints_what_it_created(place):
    result = invoke("setup", "--non-interactive", "--quiet")

    assert result.exit_code == 0, result.output
    assert str(place.home / ".fabricgym" / "fabricgym.yaml") in result.stdout
    assert "FabricGym Installation" not in result.stdout


def test_quiet_setup_prints_the_installation_when_a_check_fails(place, monkeypatch):
    invoke("setup", "--non-interactive")
    stale = SetupComponent(name="fake-a", check=lambda ctx: ["stale env"])
    discover = reconcile.discover_components
    monkeypatch.setattr(reconcile, "discover_components", lambda: [*discover(), stale])
    monkeypatch.setattr(components, "installed_version", lambda name: "1.0.0")

    result = invoke("setup", "--non-interactive", "--quiet")

    assert result.exit_code == 1
    assert "    problem: stale env" in result.output.splitlines()
    assert "Shipped files:" not in result.output


def test_setup_prints_the_installation_it_verified(place):
    out = invoke("setup", "--non-interactive").output.splitlines()

    workspace = (place.home / "fabricgym").resolve()
    assert f"Settings file:       {workspace}/config/fabricgym.local.yaml" in out


NOT_FOUND_HINT = "Not found from here without --bootstrap-dir or FABRICGYM_BOOTSTRAP_DIR."


def test_setup_says_how_a_later_command_finds_the_installation(place):
    out = invoke("setup", "--non-interactive").stdout.splitlines()

    assert f"Bootstrap directory: {place.home / '.fabricgym'} (found by: home)" in out
    assert NOT_FOUND_HINT not in out


def test_setup_says_when_a_later_command_would_not_find_the_installation(place):
    lab = place.tmp / "lab"

    result = invoke("setup", "--bootstrap-dir", str(lab), "--non-interactive")

    assert result.exit_code == 0, result.output
    out = result.stdout.splitlines()
    line = out.index(f"Bootstrap directory: {lab / '.fabricgym'} (found by: none)")
    assert out[line + 1].startswith("Workspace:")
    assert NOT_FOUND_HINT in out[line + 1 :]


def test_setup_says_none_when_a_later_command_would_find_another_installation(place):
    invoke("setup", "--non-interactive")
    lab = place.tmp / "lab"

    out = invoke("setup", "--bootstrap-dir", str(lab), "--non-interactive").stdout.splitlines()

    assert f"Bootstrap directory: {lab / '.fabricgym'} (found by: none)" in out
    assert NOT_FOUND_HINT in out


def test_setup_says_env_when_the_variable_names_the_installation(place, monkeypatch):
    lab = place.tmp / "lab"
    monkeypatch.setenv(BOOTSTRAP_ENV, str(lab))

    out = invoke("setup", "--non-interactive").stdout.splitlines()

    assert f"Bootstrap directory: {lab / '.fabricgym'} (found by: env)" in out
    assert NOT_FOUND_HINT not in out


def test_interactive_setup_without_a_terminal_says_to_use_non_interactive(place, monkeypatch):
    monkeypatch.setattr(setup_cli, "_stdin_is_terminal", lambda: False)

    result = invoke("setup", input="")

    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "fabricgym setup asks questions, but standard input is not a terminal.",
        "Run it in a terminal, or add --non-interactive to take the defaults.",
    ]
    assert "Aborted" not in result.output
    assert not (place.home / ".fabricgym").exists()


def test_verify_reports_the_installation(place):
    invoke("setup", "--non-interactive")

    result = invoke("setup", "verify")

    assert result.exit_code == 0, result.output
    out = result.stdout
    assert f"Bootstrap directory: {place.home / '.fabricgym'} (found by: home)\n" in out
    assert str((place.home / "fabricgym").resolve()) in out
    assert __version__ in out
    assert str((place.home / "fabricgym").resolve() / "config" / "fabricgym.local.yaml") in out


@pytest.mark.parametrize("value", ["lab", "lab/.fabricgym"])
@pytest.mark.parametrize("form", ["setup-option", "global-flag", "env"])
def test_a_bootstrap_value_follows_the_value_rule_however_named(place, monkeypatch, form, value):
    monkeypatch.setenv(BOOTSTRAP_ENV, "")  # restored at teardown, whatever the global flag exports
    monkeypatch.delenv(BOOTSTRAP_ENV)
    if form == "setup-option":
        result = invoke("setup", "--non-interactive", "--bootstrap-dir", value)
    elif form == "global-flag":
        result = invoke("--bootstrap-dir", value, "setup", "--non-interactive")
    else:
        monkeypatch.setenv(BOOTSTRAP_ENV, value)
        result = invoke("setup", "--non-interactive")

    assert result.exit_code == 0, result.output
    assert is_installation(place.cwd / "lab" / ".fabricgym")
    assert not (place.cwd / "lab" / "fabricgym.yaml").exists()


def test_the_global_flag_dot_is_dot_fabricgym(place, monkeypatch):
    monkeypatch.setenv(BOOTSTRAP_ENV, "")
    result = invoke("--bootstrap-dir", ".", "setup", "--non-interactive")

    assert result.exit_code == 0, result.output
    assert is_installation(place.cwd / ".fabricgym")
    assert not (place.cwd / "fabricgym.yaml").exists()


def test_the_global_flag_exports_the_bootstrap_dir_it_names(place, monkeypatch):
    monkeypatch.setenv(BOOTSTRAP_ENV, "")
    invoke("--bootstrap-dir", "lab", "setup", "--non-interactive")

    assert os.environ[BOOTSTRAP_ENV] == str(place.cwd / "lab" / ".fabricgym")


def test_a_wizard_bootstrap_answer_follows_the_value_rule(place):
    result = invoke("setup", input=f"{place.tmp / 'ws'}\n~/lab\n{ALL_DEFAULTS}n\n")

    assert result.exit_code == 0, result.output
    assert is_installation(place.home / "lab" / ".fabricgym")


NO_SHELL_COPY = (
    "--add-to-profile cannot choose a profile file: {why} Run setup again with "
    "SHELL=/bin/bash or SHELL=/bin/zsh, or add the lines above to your shell's profile yourself."
)


def _no_shell_env(monkeypatch: pytest.MonkeyPatch, shell: str | None) -> str:
    if shell is None:
        monkeypatch.delenv("SHELL", raising=False)
        return NO_SHELL_COPY.format(why="SHELL is not set.")
    monkeypatch.setenv("SHELL", shell)
    return NO_SHELL_COPY.format(why=f"SHELL is {shell}, which is neither bash nor zsh.")


@pytest.mark.parametrize("shell", [None, "", "/bin/fish"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_add_to_profile_without_a_known_shell_fails_saying_how_to_name_it(
    place, monkeypatch, shell, dry_run
):
    expected = _no_shell_env(monkeypatch, shell)
    if shell == "":
        expected = NO_SHELL_COPY.format(why="SHELL is not set.")
    args = ["setup", "--non-interactive", "--bootstrap-dir", str(place.tmp / "lab")]
    args += ["--add-to-profile"] + (["--dry-run"] if dry_run else [])

    result = invoke(*args)

    assert result.exit_code == 1, result.output
    assert expected in result.stderr.splitlines()
    assert BEGIN_MARKER in result.stdout  # the lines were still shown
    assert not any((place.home / f).exists() for f in (".zshenv", ".profile", ".bash_profile"))


def test_an_unknown_shell_without_add_to_profile_prints_the_lines_and_exits_0(place, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/fish")

    result = invoke("setup", "--non-interactive", "--bootstrap-dir", str(place.tmp / "lab"))

    assert result.exit_code == 0, result.output
    assert BEGIN_MARKER in result.stdout
    assert "neither bash nor zsh" not in result.stderr


@pytest.mark.parametrize(
    ("key_prompt", "before", "bad", "good", "after"),
    [
        ("Repetitions per size", "\n" * 4, "0", "2", "\n"),
        ("Default message sizes in MB", "\n" * 3, "0", "512", "\n\n"),
    ],
)
def test_a_bad_answer_is_asked_again_at_once(place, key_prompt, before, bad, good, after):
    # Workspace and bootstrap directory take their defaults; then the core questions.
    result = invoke("setup", input=f"\n\n{before}{bad}\n{good}\n{after}")

    out = result.stdout
    first, second = [i for i in range(len(out)) if out.startswith(key_prompt, i)][:2]
    assert "Setup answer" in out[first:second]  # the error sits between the two asks
    assert out.index("Quiet mode by default?") > second  # nothing later was asked before the retry
    assert result.exit_code == 0, result.output
