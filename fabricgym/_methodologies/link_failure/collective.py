"""A synthetic ring collective: fixed-byte iperf3 flows, host i to host i+1.

One iteration starts every client at once and ends when the slowest one
finishes, which is the iteration's JCT. The flows run on the shared iperf3
flow engine through the hosts' rank executors; each flow's 100 ms interval
byte counts and retransmit count come back in its ``FlowResult``, and the
stall and loss metrics are computed from them in ``analysis``. The servers
live for a whole location (``start_servers`` before the iterations,
``stop_servers`` after). ``Runner`` and ``DockerRunner`` remain for the
convergence gate, which reaches routers and hosts over ``docker exec``.
"""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from typing import Optional, Protocol

from fabricgym._application.rank_builder import create_ranks
from fabricgym._application.traffic_patterns import host_leaves, leaf_round_robin
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.workloads.flows import PhaseResult
from fabricgym._infrastructure.workloads.coordinator import RankInfo
from fabricgym._infrastructure.workloads.flows import (
    SERVER_SETTLE_S,
    FlowSpec,
    run_phase,
    start_servers,
    stop_iperf3,
)

IPERF_PORT = 5201
_UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}
_NBYTES = re.compile(r"(\d+)([KMG]?)", re.IGNORECASE)


class CollectiveError(RuntimeError):
    """A ring host lacks what the ring needs to reach it."""


@dataclass(frozen=True)
class RingHost:
    name: str
    container_id: str
    ip: str


def parse_nbytes(text: str) -> int:
    """A byte count in iperf3's ``-n`` syntax: digits, optionally K, M or G (powers of 1024)."""
    match = _NBYTES.fullmatch(text)
    if match is None or int(match.group(1)) == 0:
        raise ValueError(
            f"nbytes must be a positive whole number, optionally suffixed K, M or G; got {text!r}"
        )
    return int(match.group(1)) * _UNITS[match.group(2).upper()]


class Runner(Protocol):
    def exec(
        self, container: str, cmd: list[str], timeout: float = 30.0
    ) -> tuple[int, str, str]: ...


class DockerRunner:
    """``docker exec`` into a containerlab node."""

    def exec(self, container: str, cmd: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
        r = subprocess.run(
            ["docker", "exec", container, *cmd], capture_output=True, text=True, timeout=timeout
        )
        return r.returncode, r.stdout, r.stderr


class Ring:
    """Host *i* sends ``nbytes`` to host *i+1* (mod N), in the order the ranks are given."""

    def __init__(self, ranks: Sequence[RankInfo], *, nbytes: int) -> None:
        if len(ranks) < 2:
            raise ValueError("a ring needs at least two hosts")
        self._ranks = list(ranks)
        count = len(self._ranks)
        self._flows = [
            FlowSpec(
                sender=rank, receiver=self._ranks[(i + 1) % count], port=IPERF_PORT, nbytes=nbytes
            )
            for i, rank in enumerate(self._ranks)
        ]

    def start_servers(self) -> None:
        """Clear stale iperf3 off every host, then start one server per ring hop."""
        stop_iperf3(self._ranks)
        start_servers(self._flows)
        time.sleep(SERVER_SETTLE_S)

    def stop_servers(self) -> None:
        stop_iperf3(self._ranks)

    def run_iteration(
        self, *, inject: Optional[Callable[[], None]] = None, inject_after_s: float = 0.0
    ) -> PhaseResult:
        """One ring transfer; ``inject`` fires ``inject_after_s`` after the clients start.

        ``inject`` is not called if every flow finished first; the result's
        ``injected_in_flight`` is then None.
        """
        return run_phase(
            self._flows, manage_servers=False, inject=inject, inject_after_s=inject_after_s
        )


def ring_ranks(topology: DeployedTopology) -> list[RankInfo]:
    """The topology's hosts as ranks, in ``ring_hosts``'s leaf-alternating order."""
    order = leaf_round_robin(
        [n.name for n in topology.nodes if n.role == NodeRole.HOST], host_leaves(topology)
    )
    by_name = {rank.name: rank for rank in create_ranks(topology)}
    return [by_name[name] for name in order]


def ring_hosts(topology: DeployedTopology) -> list[RingHost]:
    """The topology's hosts as ring members, alternating leaves.

    Hosts are grouped by the leaf they hang off and taken round-robin, so
    consecutive ring members sit on different leaves and every ring hop
    crosses the spine layer. Name order would put same-leaf neighbours
    together and leave half the hops off the fabric under test.
    """
    by_leaf: dict[str, list[RingHost]] = {}
    for node in sorted(
        (n for n in topology.nodes if n.role == NodeRole.HOST), key=lambda n: n.name
    ):
        ip = next((i.ip for i in node.interfaces if i.ip), None) or node.fabric_ip
        container = (node.executor.model_extra or {}).get("container_id")
        if not ip or not container:
            raise CollectiveError(f"host {node.name} has no fabric ip or container id")
        leaf = node.interfaces[0].peer if node.interfaces else ""
        by_leaf.setdefault(leaf, []).append(RingHost(node.name, container, ip))
    columns = [by_leaf[leaf] for leaf in sorted(by_leaf)]
    return [h for row in zip_longest(*columns) for h in row if h is not None]
