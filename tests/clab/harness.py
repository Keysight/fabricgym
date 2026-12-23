"""Subprocess + topology helpers for the containerlab regression suite.

Tests drive the real CLI (hybrid contract: lifecycle via `fabricgym`
subprocesses, assertions via loaded domain objects + `docker exec`).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pytest

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.deployed import DeployedNode, DeployedTopology
from fabricgym._domain.fabric.graph import NodeRole

from .scenarios import Scenario

REPO = Path(__file__).resolve().parents[2]
BUILD_TIMEOUT = 120
CLEANUP_TIMEOUT = 300


def _fabricgym() -> str:
    exe = shutil.which("fabricgym")
    if exe is None:
        raise RuntimeError("fabricgym not on PATH — run via `just test-clab` / `uv run pytest`")
    return exe


def run_cli(
    args: list[str], cwd: Path, timeout: int, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Run `fabricgym <args>` from `cwd` with FORCE_COLOR stripped and `env` added.

    `cwd` is the sandbox, an installation of its own: FABRICGYM_BOOTSTRAP_DIR
    points at it unless `env` says otherwise, whatever the developer exported.
    """
    base = {k: v for k, v in os.environ.items() if k != "FORCE_COLOR"}
    env = {**base, "FABRICGYM_BOOTSTRAP_DIR": str(cwd / ".fabricgym"), **(env or {})}
    return subprocess.run(
        [_fabricgym(), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout
    )


def docker_exec(container: str, *cmd: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "exec", container, *cmd], capture_output=True, text=True, timeout=timeout
    )


def poll_until(
    check: Callable[[], tuple[bool, str]],
    timeout: float,
    interval: float = 5.0,
    describe: str = "",
) -> None:
    """Poll `check` until it returns (True, _) or the deadline passes.

    On timeout, fails the test with the last observed detail so the report
    is self-contained (spec: no bare "timed out").
    """
    deadline = time.monotonic() + timeout
    ok, detail = check()
    while not ok and time.monotonic() < deadline:
        time.sleep(interval)
        ok, detail = check()
    if not ok:
        pytest.fail(f"timed out after {timeout}s waiting for {describe}; last state:\n{detail}")


def ping_check(container: str, target_ip: str) -> tuple[bool, str]:
    r = docker_exec(container, "ping", "-c", "2", "-W", "2", target_ip)
    return r.returncode == 0, r.stdout + r.stderr


def bgp_peer_states(summary_json: str) -> dict[str, str]:
    """Peer address -> FRR session state, from `vtysh -c "show bgp summary json"`.

    `{}` when BGP is not configured (FRR prints `{}` then).
    """
    summary = json.loads(summary_json or "{}")
    peers = summary.get("ipv4Unicast", {}).get("peers", {})
    return {addr: str(peer.get("state")) for addr, peer in peers.items()}


def force_remove_lab_containers(lab_name: str) -> None:
    """Fallback teardown: remove containers by containerlab's own label."""
    ps = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label=containerlab={lab_name}"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    ids = ps.stdout.split()
    if ids:
        subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, text=True, timeout=120)


def use_sandbox_installation(monkeypatch: pytest.MonkeyPatch, sandbox: Path) -> None:
    """Make in-process library calls in this test use the sandbox installation.

    These tests run with no per-test installation (the CLI subprocesses get
    the sandbox through `run_cli`); a library call that loads settings, such
    as `build_gnmic_config`, needs the same installation in-process.
    """
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(sandbox / ".fabricgym"))
    monkeypatch.chdir(sandbox)


def require_image(tag: str) -> None:
    """Stop the session (not skip) when the image a tier needs is not loaded."""
    r = subprocess.run(
        ["docker", "image", "inspect", tag], capture_output=True, text=True, timeout=60
    )
    if r.returncode != 0:
        pytest.exit(
            f"this scenario needs the image {tag!r}, which is not loaded on this host. "
            "Neither SONiC image is on a public registry; docs/site/guides/fabric.md "
            "(the containerlab section) says how to load or build it.",
            returncode=2,
        )


def require_kvm() -> None:
    """Stop the session when the host has no /dev/kvm (vrnetlab VMs need it).

    Checks that the device exists, not that this user can open it: the VMs
    run inside containers the (root) Docker daemon starts, and on a typical
    host /dev/kvm is root:kvm 0660.
    """
    try:
        is_char_device = stat.S_ISCHR(os.stat("/dev/kvm").st_mode)
    except FileNotFoundError:
        is_char_device = False
    if not is_char_device:
        pytest.exit(
            "this scenario runs vrnetlab VMs, which need KVM; /dev/kvm is missing on this host",
            returncode=2,
        )


def require_lab_absent(lab_name: str) -> None:
    """Stop the session when a lab of this name already has containers here.

    Deploying would collide with it, and this suite's teardown would then
    remove someone else's lab. Never removes anything itself.
    """
    ps = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label=containerlab={lab_name}"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if ps.stdout.split():
        pytest.exit(
            f"a containerlab lab named {lab_name!r} already has containers on this host. "
            "Tear it down first (`fabricgym cleanup fabric -t <its deployed.yaml>`, or "
            f"`docker ps -aq --filter label=containerlab={lab_name} | xargs docker rm -f` "
            "if it has no deployed file), or set FABRICGYM_CLAB_LAB_SUFFIX to run beside it.",
            returncode=2,
        )


@dataclass(frozen=True)
class DeployedLab:
    scenario: Scenario
    bound: BoundTopology
    deployed: DeployedTopology
    sandbox: Path

    def container(self, node_name: str) -> str:
        return f"clab-{self.deployed.name}-{node_name}"


def roles_by_name(deployed: DeployedTopology) -> dict[str, NodeRole]:
    return {n.name: n.role for n in deployed.nodes}


def hosts_by_leaf(deployed: DeployedTopology) -> dict[str, list[DeployedNode]]:
    """Map each leaf name to the hosts attached to it (host eth1 peer)."""
    groups: dict[str, list[DeployedNode]] = {}
    for n in deployed.nodes:
        if n.role == NodeRole.HOST:
            groups.setdefault(n.interfaces[0].peer, []).append(n)
    return groups
