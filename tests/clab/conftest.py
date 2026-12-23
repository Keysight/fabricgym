"""Session fixtures: Docker preflight, hermetic sandbox installation, lab lifecycle.

The sandbox is a portable installation of its own (workspace = sandbox, a copy
of the unit suite's base installation), so the developer's own installation
and lab config can never redirect fabric read/write paths: CLI subprocesses
run with cwd=<sandbox> and FABRICGYM_BOOTSTRAP_DIR=<sandbox>/.fabricgym. The
suite-wide per-test installation is switched off for these tests (it would
point the in-process library calls at a different workspace than the CLI's).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.deployed import DeployedTopology

from .harness import (
    BUILD_TIMEOUT,
    CLEANUP_TIMEOUT,
    REPO,
    DeployedLab,
    force_remove_lab_containers,
    require_image,
    require_kvm,
    require_lab_absent,
    run_cli,
)
from .scenarios import SCENARIOS, Scenario


@pytest.fixture(scope="session", autouse=True)
def docker_preflight() -> None:
    """Loud failure (not a skip) when Docker is unusable: this suite is
    opt-in via `just test-clab`, so a missing prerequisite is an error."""
    try:
        result = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        pytest.exit("tests/clab requires Docker, but no `docker` CLI was found", returncode=2)
    if result.returncode != 0:
        pytest.exit(
            f"tests/clab requires Docker, but `docker info` failed:\n{result.stderr}",
            returncode=2,
        )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Run these tests with no per-test installation: ./.fabricgym in the sandbox is theirs."""
    here = Path(__file__).parent
    for item in items:
        if here.resolve() in item.path.resolve().parents:
            item.add_marker(pytest.mark.no_installation)


@pytest.fixture(scope="session")
def clab_sandbox(
    tmp_path_factory: pytest.TempPathFactory, _installation_base: Path
) -> Iterator[Path]:
    sandbox = tmp_path_factory.mktemp("clab")
    shutil.copytree(_installation_base, sandbox, symlinks=True, dirs_exist_ok=True)
    yield sandbox
    _stop_sandbox_telemetry(sandbox)


def _stop_sandbox_telemetry(sandbox: Path) -> None:
    """Stop the telemetry stack a CLI run in the sandbox started.

    The stack runs on the host daemon and holds port 9090, so one left behind
    makes the next installation's stack refuse to start. Only when the sandbox
    installation owns a container: a session that never ran telemetry needs no
    `docker compose`.
    """
    bootstrap = (sandbox / ".fabricgym").resolve()
    owned = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label=fabricgym.bootstrap={bootstrap}"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout.split()
    if not owned:
        return
    r = run_cli(["telemetry", "stop", "--remove-volumes"], cwd=sandbox, timeout=CLEANUP_TIMEOUT)
    assert r.returncode == 0, f"telemetry stop failed:\nstdout:\n{r.stdout}\nstderr:\n{r.stderr}"


def _spec_for_run(scenario: Scenario, artifacts: Path) -> tuple[Path, str]:
    """Resolve the spec to build and the effective lab name.

    With FABRICGYM_CLAB_LAB_SUFFIX set (CI passes the job id), the spec is copied
    into the sandbox with its top-level `name:` suffixed, making the
    clab-<lab>-<node> container names unique per run — labs from concurrent
    CI jobs (ours or any other project using containerlab on the same shared
    docker daemon) can't collide. Unset, the shipped spec is used as-is.
    """
    suffix = os.environ.get("FABRICGYM_CLAB_LAB_SUFFIX")
    if not suffix:
        return REPO / scenario.spec, scenario.name
    lab_name = f"{scenario.name}-{suffix}"
    text = (REPO / scenario.spec).read_text()
    new_text, n = re.subn(r"(?m)^fabric:.*$", f"fabric: {lab_name}", text, count=1)
    if n != 1:
        pytest.fail(f"could not rewrite top-level fabric: name in {scenario.spec}")
    spec_path = artifacts / f"{lab_name}.yaml"
    spec_path.write_text(new_text)
    return spec_path, lab_name


def _lab(scenario_key: str, sandbox: Path) -> Iterator[DeployedLab]:
    scenario = SCENARIOS[scenario_key]
    artifacts = sandbox / "artifacts" / scenario.name
    artifacts.mkdir(parents=True, exist_ok=True)
    bound_path = artifacts / "bound.yaml"
    deployed_path = artifacts / "deployed.yaml"
    spec_path, lab_name = _spec_for_run(scenario, artifacts)

    r = run_cli(
        ["fabric", "build", str(spec_path), "--output", str(bound_path)],
        cwd=sandbox,
        timeout=BUILD_TIMEOUT,
    )
    if r.returncode != 0:
        pytest.fail(
            f"fabric build failed for {scenario.name} (rc={r.returncode})\n"
            f"--- stdout ---\n{r.stdout}\n--- stderr ---\n{r.stderr}"
        )

    try:
        r = run_cli(
            ["fabric", "deploy", "-t", str(bound_path), "-o", str(deployed_path)],
            cwd=sandbox,
            timeout=scenario.deploy_timeout,
        )
        if r.returncode != 0:
            pytest.fail(
                f"fabric deploy failed for {scenario.name} (rc={r.returncode})\n"
                f"--- stdout ---\n{r.stdout}\n--- stderr ---\n{r.stderr}"
            )
        yield DeployedLab(
            scenario=scenario,
            bound=BoundTopology.load_yaml(bound_path),
            deployed=DeployedTopology.load_yaml(deployed_path),
            sandbox=sandbox,
        )
    finally:
        if os.environ.get("FABRICGYM_CLAB_KEEP") == "1":
            print(
                f"\nFABRICGYM_CLAB_KEEP=1: leaving {scenario.name} deployed; artifacts in {artifacts}"
            )
        elif deployed_path.exists():
            try:
                rc = run_cli(
                    ["cleanup", "fabric", "-t", str(deployed_path), "--yes"],
                    cwd=sandbox,
                    timeout=CLEANUP_TIMEOUT,
                )
                if rc.returncode != 0:
                    force_remove_lab_containers(lab_name)
            except subprocess.TimeoutExpired:
                force_remove_lab_containers(lab_name)
        else:
            # deploy died before writing the artifact; destroy any partial lab
            force_remove_lab_containers(lab_name)


@pytest.fixture(scope="session")
def linux_static_lab(clab_sandbox: Path) -> Iterator[DeployedLab]:
    yield from _lab("containerlab-linux-static", clab_sandbox)


@pytest.fixture(scope="session")
def linux_bgp_lab(clab_sandbox: Path) -> Iterator[DeployedLab]:
    yield from _lab("containerlab-linux-bgp", clab_sandbox)


@pytest.fixture(scope="session")
def link_failure_lab(clab_sandbox: Path) -> Iterator[DeployedLab]:
    yield from _lab("link-failure-clos", clab_sandbox)


# Each SONiC tier's marker, the scenario it deploys, and whether it needs KVM.
_SONIC_TIERS = {
    "clab_sonic": ("containerlab-sonic-frr", False),
    "clab_sonic_vm": ("containerlab-sonic-vm-frr", True),
}


def _lab_name(scenario: Scenario) -> str:
    """The lab name `_spec_for_run` will give the scenario (suffixed in CI)."""
    suffix = os.environ.get("FABRICGYM_CLAB_LAB_SUFFIX")
    return f"{scenario.name}-{suffix}" if suffix else scenario.name


def pytest_collection_finish(session: pytest.Session) -> None:
    """Preflight every selected SONiC tier before anything deploys.

    Checking inside each lab fixture would report a missing docker-sonic-vs
    image only after the ~11 min sonic-vm run. Skipped for --collect-only,
    which deploys nothing (the unit tier guard collects `-m clab` on hosts
    without the images).
    """
    if session.config.option.collectonly:
        return
    selected = {m for item in session.items for m in _SONIC_TIERS if item.get_closest_marker(m)}
    for marker in sorted(selected):
        scenario_key, needs_kvm = _SONIC_TIERS[marker]
        scenario = SCENARIOS[scenario_key]
        assert scenario.image is not None
        require_image(scenario.image)
        if needs_kvm:
            require_kvm()
        require_lab_absent(_lab_name(scenario))


# Module-scoped: each SONiC lab lives only while its module runs, so the
# sonic-vm VMs and the docker-sonic-vs lab never run side by side.
@pytest.fixture(scope="module")
def sonic_vs_lab(clab_sandbox: Path) -> Iterator[DeployedLab]:
    yield from _lab("containerlab-sonic-frr", clab_sandbox)


@pytest.fixture(scope="module")
def sonic_vm_lab(clab_sandbox: Path) -> Iterator[DeployedLab]:
    yield from _lab("containerlab-sonic-vm-frr", clab_sandbox)
