"""Route 1, the API: setup, open and current through ``fabricgym.installation`` alone."""

from __future__ import annotations

import json

import pytest
import yaml

from ._checks import HOME, TRACKING_HEADER, assert_found, shipped_manifest
from ._container import Container
from .conftest import Wheels

LAB = f"{HOME}/lab"
BOOTSTRAP = f"{LAB}/.fabricgym"
WORKSPACE = f"{HOME}/ws"

# What setup creates for a bootstrap directory and workspace that are not the defaults
# (docs/site/contributing/design/installation.md#setup; the order of the bare report's "Created:" list).
CREATED = [
    BOOTSTRAP,
    f"{BOOTSTRAP}/fabricgym.yaml",
    WORKSPACE,
    f"{WORKSPACE}/results/runs",
    f"{WORKSPACE}/results/reports",
    f"{WORKSPACE}/results/experiments",
    f"{WORKSPACE}/config/labs.yaml",
    f"{WORKSPACE}/.gitignore",
    f"{WORKSPACE}/config/fabricgym.local.yaml",
]

# The first three lines of the outside-~ warning (docs/site/contributing/design/installation.md#d16,
# "A bootstrap directory outside ~"), paths interpolated.
WARNING = [
    f"WARNING: this installation's bootstrap directory is {BOOTSTRAP}.",
    f"FabricGym finds it only when run from {LAB}, or when",
    f"FABRICGYM_BOOTSTRAP_DIR={BOOTSTRAP} is set. There is no other search.",
]

SETUP_SCRIPT = f"""
import json
from pathlib import Path
from fabricgym.installation import setup

report = setup(
    workspace=Path("{WORKSPACE}"),
    bootstrap_dir=Path("{LAB}"),
    answers={{"workload_defaults.repetitions": "3"}},
    dry_run=DRY_RUN,
)
print(json.dumps({{
    "bootstrap_dir": str(report.bootstrap_dir),
    "workspace": str(report.workspace),
    "created": [str(p) for p in report.created],
    "added": report.refresh.added,
    "warning": report.warning,
    "dry_run": report.dry_run,
}}))
"""

LOOKUP_SCRIPT = """
import json
from fabricgym import installation

opened = installation.open()
found = installation.current()
print(json.dumps({
    "open": str(opened.bootstrap_dir),
    "current": str(found.bootstrap_dir),
    "workspace": str(opened.workspace),
    "rule": opened.rule,
}))
"""

OPEN_NONE_SCRIPT = """
import json
from fabricgym import installation

try:
    installation.open()
except installation.NoInstallationError as e:
    print(json.dumps({"type": type(e).__name__, "message": str(e)}))
"""


def setup_script(*, dry_run: bool) -> str:
    return SETUP_SCRIPT.replace("DRY_RUN", str(dry_run))


def test_setup_through_the_api_matches_the_files_on_disk(
    installed: Container, wheels: Wheels
) -> None:
    manifest = shipped_manifest(installed)
    r = installed.python(setup_script(dry_run=False))
    assert r.code == 0, r.err
    out = json.loads(r.out)
    assert out["bootstrap_dir"] == BOOTSTRAP
    assert out["workspace"] == WORKSPACE
    assert out["created"] == CREATED
    assert out["dry_run"] is False
    ws = installed.tree("~/ws")
    assert out["added"] and len(out["added"]) == len(set(out["added"]))
    assert set(out["added"]) == set(ws) & set(manifest)
    assert all(ws[p] == manifest[p] for p in out["added"])
    local = yaml.safe_load(installed.read("~/ws/config/fabricgym.local.yaml"))
    assert local["workload_defaults"] == {"repetitions": 3}
    tracking = installed.read("~/lab/.fabricgym/fabricgym.yaml")
    assert tracking.splitlines()[:5] == TRACKING_HEADER
    assert yaml.safe_load(tracking)["workspace"] == WORKSPACE
    assert out["warning"].splitlines()[:3] == WARNING
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=BOOTSTRAP,
        workspace=WORKSPACE,
        rule="cwd",
        cwd=LAB,
    )


def test_a_dry_run_through_the_api_writes_nothing(installed: Container) -> None:
    r = installed.python(setup_script(dry_run=True))
    assert r.code == 0, r.err
    out = json.loads(r.out)
    assert out["dry_run"] is True
    assert out["created"] == CREATED
    assert out["added"]
    assert installed.ok("ls -A ~").out == ""


@pytest.mark.parametrize("with_variable", [False, True])
def test_open_and_current_find_the_installation_from_anywhere(
    installed: Container, wheels: Wheels, with_variable: bool
) -> None:
    if with_variable:
        installed.ok(
            "mkdir /work/lab && cd /work/lab && fabricgym setup --portable --non-interactive"
        )
        bootstrap, workspace, rule = "/work/lab/.fabricgym", "/work/lab", "env"
        env = {"FABRICGYM_BOOTSTRAP_DIR": bootstrap}
    else:
        installed.ok("fabricgym setup --non-interactive")
        bootstrap, workspace, rule = f"{HOME}/.fabricgym", f"{HOME}/fabricgym", "home"
        env = None
    r = installed.python(LOOKUP_SCRIPT, cwd="/tmp", env=env)
    assert r.code == 0, r.err
    assert json.loads(r.out) == {
        "open": bootstrap,
        "current": bootstrap,
        "workspace": workspace,
        "rule": rule,
    }
    assert_found(
        installed,
        version=wheels.version,
        bootstrap=bootstrap,
        workspace=workspace,
        rule=rule,
        env=env,
    )


def test_open_with_no_installation_raises_the_typed_error(installed: Container) -> None:
    r = installed.python(OPEN_NONE_SCRIPT)
    assert r.code == 0, r.err
    assert json.loads(r.out) == {
        "type": "NoInstallationError",
        "message": (
            "No FabricGym installation found (looked for ./.fabricgym and ~/.fabricgym).\n"
            "Run: fabricgym setup"
        ),
    }
