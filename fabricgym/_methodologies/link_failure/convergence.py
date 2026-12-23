"""Wait for the fabric to be healthy again before the next cycle starts.

A cycle that began on an unconverged fabric would silently measure the
previous fault, so this gate raises on timeout rather than carrying on.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from fabricgym._domain.fabric.deployed import DeployedNode, DeployedTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._methodologies.link_failure.collective import RingHost, Runner

ROUTER_ROLES = (NodeRole.SPINE, NodeRole.LEAF)


class ConvergenceError(RuntimeError):
    """The fabric did not converge within the timeout."""


@dataclass(frozen=True)
class Router:
    name: str
    container_id: str
    expected_sessions: int


def expected_sessions(node: DeployedNode, roles: Mapping[str, NodeRole]) -> int:
    """BGP sessions a router should hold: one per router neighbour."""
    return sum(1 for i in node.interfaces if roles[i.peer] in ROUTER_ROLES)


def routers(topology: DeployedTopology) -> list[Router]:
    roles = {n.name: n.role for n in topology.nodes}
    return [
        Router(
            n.name,
            (n.executor.model_extra or {})["container_id"],
            expected_sessions(n, roles),
        )
        for n in sorted(topology.nodes, key=lambda n: n.name)
        if n.role in ROUTER_ROLES
    ]


def _established(runner: Runner, router: Router) -> tuple[bool, str]:
    rc, out, err = runner.exec(router.container_id, ["birdc", "show", "protocols"])
    count = sum(1 for ln in out.splitlines() if " BGP " in ln and "Established" in ln)
    ok = rc == 0 and count == router.expected_sessions
    note = f" (birdc rc={rc}: {err.strip()})" if rc else ""
    return ok, f"{router.name}: {count}/{router.expected_sessions} Established{note}"


def _ring_reachable(runner: Runner, hosts: Sequence[RingHost]) -> list[tuple[bool, str]]:
    results = []
    for i, host in enumerate(hosts):
        peer = hosts[(i + 1) % len(hosts)]
        rc, _, _ = runner.exec(host.container_id, ["ping", "-c", "1", "-W", "1", peer.ip])
        results.append((rc == 0, f"{host.name} -> {peer.ip} {'ok' if rc == 0 else 'unreachable'}"))
    return results


def wait_converged(
    routers_: Sequence[Router],
    hosts: Sequence[RingHost],
    runner: Runner,
    *,
    timeout_s: float,
    interval_s: float = 1.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Return once every router holds all its sessions and every ring hop answers."""
    deadline = clock() + timeout_s
    while True:
        checks = [_established(runner, r) for r in routers_]
        checks += _ring_reachable(runner, hosts)
        if all(ok for ok, _ in checks):
            return
        if clock() >= deadline:
            detail = "\n".join(note for ok, note in checks if not ok)
            raise ConvergenceError(f"fabric not converged after {timeout_s:.0f} s:\n{detail}")
        sleep(interval_s)
