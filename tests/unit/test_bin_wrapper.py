"""bin/fabricgym and the setup recipe: a clone is a portable installation."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WRAPPER = ROOT / "bin" / "fabricgym"

# A stand-in for uv that reports how it was called, so the wrapper is tested
# without running anything.
FAKE_UV = """#!/bin/bash
echo "bootstrap=${FABRICGYM_BOOTSTRAP_DIR-unset}"
echo "args=$*"
"""


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A copy of the wrapper in a directory that looks like a clone, with a fake uv on PATH."""
    root = tmp_path / "clone"
    (root / "bin").mkdir(parents=True)
    shutil.copy2(WRAPPER, root / "bin" / "fabricgym")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    uv = fake_bin / "uv"
    uv.write_text(FAKE_UV)
    uv.chmod(0o755)
    return root


def _run_bare(
    clone: Path, *args: str, bootstrap: str | None = None
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "FABRICGYM_BOOTSTRAP_DIR"}
    env["PATH"] = f"{clone.parent / 'fake-bin'}:{env['PATH']}"
    if bootstrap is not None:
        env["FABRICGYM_BOOTSTRAP_DIR"] = bootstrap
    return subprocess.run(
        [str(clone / "bin" / "fabricgym"), *args],
        cwd=clone.parent,
        env=env,
        capture_output=True,
        text=True,
    )


def _run_wrapper(clone: Path, *args: str, bootstrap: str | None = None) -> dict[str, str]:
    result = _run_bare(clone, *args, bootstrap=bootstrap)
    result.check_returncode()
    return dict(line.split("=", 1) for line in result.stdout.splitlines())


def _make_installation(clone: Path, text: str = "workspace: .\n") -> Path:
    installation = clone / ".fabricgym"
    installation.mkdir()
    (installation / "fabricgym.yaml").write_text(text)
    return installation


def test_wrapper_works_from_another_directory(tmp_path: Path) -> None:
    # Not under `uv run`: the venv's bin on PATH would find fabricgym by itself.
    # Outside `uv run` VIRTUAL_ENV is unset, and an empty venv would filter out all of PATH.
    venv = os.environ.get("VIRTUAL_ENV", "")
    path = os.pathsep.join(
        p for p in os.environ["PATH"].split(os.pathsep) if not venv or venv not in p
    )
    env = {k: v for k, v in os.environ.items() if k not in ("FORCE_COLOR", "VIRTUAL_ENV")}
    env["UV_NO_SYNC"] = "1"  # never sync (or fetch for) the venv this test runs in
    result = subprocess.run(
        [str(WRAPPER), "--version"],
        cwd=tmp_path,
        env={**env, "PATH": path},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "FabricGym" in result.stdout


def test_wrapper_uses_project_flag(clone: Path) -> None:
    out = _run_wrapper(clone, "--version")
    assert out["args"] == f"run --project {clone} fabricgym --version"


def test_every_uv_run_in_the_wrapper_and_its_completions_names_the_project() -> None:
    code = [line for line in WRAPPER.read_text().splitlines() if not line.lstrip().startswith("#")]
    uv_runs = [line for line in code if "uv run " in line]
    assert len(uv_runs) == 5
    assert [line for line in uv_runs if 'uv run --project "$DIR" ' not in line] == []


def test_wrapper_points_at_the_clones_installation(clone: Path) -> None:
    installation = _make_installation(clone)
    assert _run_wrapper(clone, "x")["bootstrap"] == str(installation)


def test_wrapper_leaves_an_explicit_bootstrap_dir_alone(clone: Path) -> None:
    _make_installation(clone)
    assert _run_wrapper(clone, "x", bootstrap="/elsewhere")["bootstrap"] == "/elsewhere"


def test_wrapper_ignores_a_directory_that_is_not_an_installation(clone: Path) -> None:
    (clone / ".fabricgym").mkdir()
    assert _run_wrapper(clone, "x")["bootstrap"] == "unset"
    (clone / ".fabricgym" / "fabricgym.yaml").write_text("components: {}\n")
    assert _run_wrapper(clone, "x")["bootstrap"] == "unset"


def test_wrapper_leaves_the_variable_unset_without_an_installation(clone: Path) -> None:
    assert _run_wrapper(clone, "x")["bootstrap"] == "unset"


def test_just_setup_makes_the_clone_a_portable_installation() -> None:
    justfile = (ROOT / "justfile").read_text()
    recipe = re.search(r"^setup:\n((?:    .*\n)+)", justfile, re.MULTILINE)
    assert recipe is not None
    steps = [line.strip() for line in recipe.group(1).splitlines()]
    assert steps.index(
        "@uv run --no-sync fabricgym setup --portable --non-interactive --quiet"
    ) > steps.index("@just plugins")


def test_the_clones_installation_is_ignored_by_git() -> None:
    lines = (ROOT / ".gitignore").read_text().splitlines()
    assert ".fabricgym/" in lines


def test_ci_gives_the_fabric_lint_job_an_installation() -> None:
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    runs = [step.get("run", "") for step in ci["jobs"]["lint-fabric"]["steps"]]
    setup = "uv run --no-sync fabricgym setup --portable --non-interactive"
    assert setup in runs
    assert runs.index(setup) < runs.index("just lint-fabric")


def _completion_snippet(clone: Path, shell: str) -> str:
    env = {k: v for k, v in os.environ.items() if k != "FABRICGYM_BOOTSTRAP_DIR"}
    return subprocess.run(
        [str(clone / "bin" / "fabricgym"), "--completions", shell],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_completions_default_the_bootstrap_dir_to_the_clones_installation(
    clone: Path, shell: str
) -> None:
    installation = _make_installation(clone)
    snippet = _completion_snippet(clone, shell)
    default = f'FABRICGYM_BOOTSTRAP_DIR="${{FABRICGYM_BOOTSTRAP_DIR:-{installation}}}"'
    # Top-level and deeper completion both call uv.
    assert snippet.count(default) == 2


@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_completions_without_an_installation_set_no_bootstrap_dir(clone: Path, shell: str) -> None:
    assert "FABRICGYM_BOOTSTRAP_DIR" not in _completion_snippet(clone, shell)


def test_the_wrapper_imports_no_banner_module() -> None:
    assert "print_banner" not in WRAPPER.read_text()


COMPLETION_LINE = f'eval "$("{ROOT}/bin/fabricgym" --completions)"'


def _run_recipe(home: Path, shell: str) -> None:
    env = {k: v for k, v in os.environ.items() if k != "FORCE_COLOR"}
    env["HOME"] = str(home)
    env["SHELL"] = shell
    result = subprocess.run(
        ["just", "setup-completions"], cwd=ROOT, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("shell, rc", [("/bin/bash", ".bashrc"), ("/bin/zsh", ".zshrc")])
def test_setup_completions_writes_the_clones_absolute_path(
    tmp_path: Path, shell: str, rc: str
) -> None:
    _run_recipe(tmp_path, shell)
    _run_recipe(tmp_path, shell)  # twice: idempotent
    assert (tmp_path / rc).read_text().splitlines().count(COMPLETION_LINE) == 1


def test_setup_completions_replaces_the_old_relative_line(tmp_path: Path) -> None:
    (tmp_path / ".bashrc").write_text('export A=1\neval "$(bin/fabricgym --completions)"\n')
    _run_recipe(tmp_path, "/bin/bash")
    assert (tmp_path / ".bashrc").read_text() == f"export A=1\n{COMPLETION_LINE}\n"


def test_a_bare_wrapper_in_an_installed_clone_runs_fabricgym(clone: Path) -> None:
    _make_installation(clone)  # no marker files exist
    result = _run_bare(clone)
    assert result.returncode == 0
    assert "--project" in result.stdout  # reached the fake uv


def test_a_bare_wrapper_in_a_clone_that_is_no_installation_says_run_just_init(
    clone: Path,
) -> None:
    result = _run_bare(clone)
    assert (result.returncode, result.stdout) == (
        1,
        "This clone is not set up yet.\nRun: just init\n",
    )


def test_setup_verify_leaves_no_marker(clone: Path) -> None:
    _make_installation(clone)
    _run_bare(clone, "setup", "verify")
    assert not (clone / ".fabricgym_validated").exists()


def test_init_touches_no_marker() -> None:
    assert ".fabricgym_init_done" not in (ROOT / "justfile").read_text()


# A stand-in for uv that completes the subcommands as Typer would: those that start
# with the word being completed, which is empty after a trailing space.
COMPLETING_UV = """#!/bin/bash
if [ -n "$_TYPER_COMPLETE_ARGS" ]; then
    echo "true '$_TYPER_COMPLETE_ARGS'"
    exit 0
fi
words=($COMP_WORDS)
for name in setup fabric run; do
    case "$name" in "${words[1]}"*) echo "$name" ;; esac
done
"""


def _completing(clone: Path, shell: str) -> str:
    uv = clone.parent / "fake-bin" / "uv"
    uv.write_text(COMPLETING_UV)
    return f'PATH="{uv.parent}:$PATH"; eval "$({clone}/bin/fabricgym --completions {shell})"'


def test_bash_completion_filters_the_cached_subcommands_by_the_word(clone: Path) -> None:
    # Twice for `se`: the first fills the cache, the second reads it; then `r` from the cache.
    script = (
        _completing(clone, "bash")
        + "\n"
        + "\n".join(
            f"COMP_WORDS=(bin/fabricgym {word}); COMP_CWORD=1; _fabricgym_completion;"
            ' echo "${COMPREPLY[*]}"'
            for word in ("se", "se", "r")
        )
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert result.stdout.splitlines() == ["setup", "setup", "run"]
    assert (clone / ".fabricgym_comp_cache" / "bash").read_text() == "setup\nfabric\nrun\n"


@pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")
def test_zsh_completion_starts_the_completion_system_and_caches_every_subcommand(
    clone: Path, tmp_path: Path
) -> None:
    # No rc file runs compinit, as on a zsh with no completion set up; the snippet does.
    script = (
        _completing(clone, "zsh")
        + "\nprint -r -- ${_comps[bin/fabricgym]}"
        + "\nwords=(bin/fabricgym se); CURRENT=2; _fabricgym_completion"
    )
    env = {**os.environ, "HOME": str(tmp_path), "ZDOTDIR": str(tmp_path)}
    result = subprocess.run(["zsh", "-f", "-c", script], env=env, capture_output=True, text=True)
    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.splitlines() == ["_fabricgym_completion"]
    assert (clone / ".fabricgym_comp_cache" / "zsh").read_text() == "true 'bin/fabricgym '\n"


@pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")
def test_zsh_completion_starts_despite_an_insecure_completion_directory(
    clone: Path, tmp_path: Path
) -> None:
    # A bare compinit asks whether to use an insecure fpath directory at every shell start.
    insecure = tmp_path / "site-functions"
    insecure.mkdir()
    insecure.chmod(0o777)
    script = (
        f"fpath=({insecure} $fpath)\n"
        + _completing(clone, "zsh")
        + "\nprint -r -- ${_comps[bin/fabricgym]}"
    )
    env = {**os.environ, "HOME": str(tmp_path), "ZDOTDIR": str(tmp_path)}
    result = subprocess.run(
        ["zsh", "-f", "-c", script],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.splitlines() == ["_fabricgym_completion"]
