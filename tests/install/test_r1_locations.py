"""Route 1, where the installation goes: --portable, --bootstrap-dir, --dir, the global flag, the variable."""

from __future__ import annotations

import pytest
import yaml

from ._checks import HOME, assert_found
from ._container import Container
from .conftest import Wheels

LAB = f"{HOME}/lab"
NOT_FOUND = (
    "No FabricGym installation found (looked for ./.fabricgym and ~/.fabricgym).\n"
    "Run: fabricgym setup\n"
)


def workspace_pointer(c: Container, bootstrap_dir: str) -> object:
    return yaml.safe_load(c.read(f"{bootstrap_dir}/fabricgym.yaml"))["workspace"]


def test_portable_in_an_empty_directory(installed: Container, wheels: Wheels) -> None:
    installed.ok("mkdir ~/lab && cd ~/lab && fabricgym setup --portable --non-interactive")
    assert workspace_pointer(installed, "~/lab/.fabricgym") == "."
    # Nothing is written to ~ outside the directory itself.
    assert set(installed.tree("~")) == {f"lab/{p}" for p in installed.tree("~/lab")}
    assert not installed.exists("~/.fabricgym")
    assert not installed.exists("~/fabricgym")
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{LAB}/.fabricgym",
        workspace=LAB,
        rule="cwd",
        cwd=LAB,
    )
    elsewhere = installed.run("cd /tmp && fabricgym results list")
    assert (elsewhere.code, elsewhere.err) == (1, NOT_FOUND)


def test_bootstrap_dir_names_where_dot_fabricgym_goes_and_dir_the_workspace(
    installed: Container, wheels: Wheels
) -> None:
    env = {"FABRICGYM_BOOTSTRAP_DIR": f"{LAB}/.fabricgym"}
    installed.ok("fabricgym setup --non-interactive --bootstrap-dir ~/lab")
    assert installed.exists("~/lab/.fabricgym/fabricgym.yaml")
    assert not installed.exists("~/lab/fabricgym.yaml")
    assert workspace_pointer(installed, "~/lab/.fabricgym") == f"{HOME}/fabricgym"
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{LAB}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="env",
        env=env,
    )

    installed.ok("rm -rf ~/lab ~/fabricgym")
    installed.ok("fabricgym setup --non-interactive --bootstrap-dir ~/lab --dir ~/lab")
    assert workspace_pointer(installed, "~/lab/.fabricgym") == "."
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{LAB}/.fabricgym",
        workspace=LAB,
        rule="env",
        env=env,
    )


@pytest.mark.parametrize("value", ["~/lab", "~/lab/.fabricgym"])
@pytest.mark.parametrize("form", ["flag", "env"])
def test_the_global_flag_and_the_variable_find_the_same_installation(
    installed: Container, wheels: Wheels, form: str, value: str
) -> None:
    installed.ok("mkdir ~/lab && cd ~/lab && fabricgym setup --portable --non-interactive")
    # verify's exit status reflects the environment checks, which fail in a container.
    if form == "flag":
        out = installed.run(f"fabricgym --bootstrap-dir {value} setup verify", cwd="/tmp").out
        env = None
    else:
        # Quoted, so the shell leaves the ~ for FabricGym to expand.
        env = {"FABRICGYM_BOOTSTRAP_DIR": value}
        out = installed.run("fabricgym setup verify", cwd="/tmp", env=env).out
    assert f"Bootstrap directory: {LAB}/.fabricgym (found by: {form})" in out.splitlines()
    assert f"Workspace:           {LAB}" in out.splitlines()


def test_the_global_flag_creates_dot_fabricgym_in_the_directory_it_names(
    installed: Container, wheels: Wheels
) -> None:
    installed.ok("fabricgym --bootstrap-dir ~/lab2 setup --non-interactive")
    assert installed.exists("~/lab2/.fabricgym/fabricgym.yaml")
    assert not installed.exists("~/lab2/fabricgym.yaml")
    assert workspace_pointer(installed, "~/lab2/.fabricgym") == f"{HOME}/fabricgym"
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/lab2/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="env",
        env={"FABRICGYM_BOOTSTRAP_DIR": "~/lab2"},
    )
