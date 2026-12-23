"""Route 1, non-interactive: bare setup, the same command again, a dry run, a collision."""

from __future__ import annotations

from ._checks import (
    CREATED_PATHS,
    HOME,
    assert_bare_non_interactive,
    assert_found,
    report_lines,
    shipped_manifest,
)
from ._container import Container
from .conftest import Wheels

COLLIDING = "fabric/examples/p2p-linux.yaml"


def test_bare_non_interactive_setup(installed: Container, wheels: Wheels) -> None:
    manifest = shipped_manifest(installed)
    r = installed.ok("fabricgym setup --non-interactive")
    assert_bare_non_interactive(installed, manifest, r.out)
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
    )


def test_the_same_command_again_changes_nothing(installed: Container, wheels: Wheels) -> None:
    n = len(shipped_manifest(installed))
    installed.ok("fabricgym setup --non-interactive")
    before = installed.tree("~")
    second = installed.ok("fabricgym setup --non-interactive")
    assert installed.tree("~") == before
    lines = second.out.splitlines()
    assert f"Shipped files: 0 added, 0 updated, 0 removed, {n} unchanged" in lines
    assert "Created:" not in lines
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
    )


def test_a_dry_run_writes_nothing(installed: Container) -> None:
    n = len(shipped_manifest(installed))
    r = installed.ok("fabricgym setup --non-interactive --dry-run")
    lines = r.out.splitlines()
    # The dry-run report as in configuration.md ("Setting up").
    assert lines[:3] == ["", "Dry run: nothing was written.", ""]
    assert "Created:" not in lines
    assert report_lines(r.out) == [
        f"Bootstrap directory: {HOME}/.fabricgym",
        f"Workspace:           {HOME}/fabricgym",
        "Would create:",
        *CREATED_PATHS,
        f"Shipped files: {n} added, 0 updated, 0 removed, 0 unchanged",
    ]
    assert installed.ok("ls -A ~").out == ""


def test_a_file_already_at_a_shipped_path_is_reported_and_left_alone(
    installed: Container, wheels: Wheels
) -> None:
    n = len(shipped_manifest(installed))
    installed.ok(f"mkdir -p ~/fabricgym/{COLLIDING.rpartition('/')[0]}")
    installed.write(f"~/fabricgym/{COLLIDING}", "mine: true\n")
    r = installed.ok("fabricgym setup --non-interactive")
    assert installed.read(f"~/fabricgym/{COLLIDING}") == "mine: true\n"
    lines = r.out.splitlines()
    assert f"Shipped files: {n - 1} added, 0 updated, 0 removed, 0 unchanged" in lines
    # The collision line as in configuration.md ("Setting up").
    assert (
        f"  not added {COLLIDING}: your {COLLIDING} has its name; rename yours to get it" in lines
    )
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=f"{HOME}/.fabricgym",
        workspace=f"{HOME}/fabricgym",
        rule="home",
    )
