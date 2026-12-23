"""Traffic patterns: host names in, phases of (sender, receiver) pairs out.

Pure functions. A phase is a set of flows that run at once; phases run one
after another. Hosts are ordered by leaf (round-robin across leaves) so ring
hops and incast senders spread over the spine layer instead of clustering
under one leaf.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from itertools import permutations, zip_longest

from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.fabric.graph import NodeRole


class Pattern(str, Enum):
    PAIRS = "pairs"
    BISECTION = "bisection"
    INCAST = "incast"
    RING = "ring"
    ALL_TO_ALL = "all-to-all"


TIMED = frozenset({Pattern.PAIRS, Pattern.BISECTION, Pattern.INCAST})
"""Patterns that run for a duration; the others move a fixed number of bytes."""

_MINIMUM_HOSTS = {
    Pattern.PAIRS: 2,
    Pattern.RING: 2,
    Pattern.ALL_TO_ALL: 2,
    Pattern.BISECTION: 2,
    Pattern.INCAST: 3,
}


class PatternError(ValueError):
    """The hosts cannot carry the requested pattern."""


@dataclass(frozen=True)
class Plan:
    phases: list[list[tuple[str, str]]]
    idle: list[str] = field(default_factory=list)
    """Hosts that carry no flow in any phase (uneven bisection sides)."""


def host_leaves(topology: DeployedTopology) -> dict[str, str]:
    """Each host's leaf, the peer of its first interface; ``""`` without one."""
    return {
        node.name: node.interfaces[0].peer if node.interfaces else ""
        for node in topology.nodes
        if node.role == NodeRole.HOST
    }


def _by_leaf(hosts: Sequence[str], leaves: Mapping[str, str]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for host in sorted(hosts):
        groups.setdefault(leaves.get(host, ""), []).append(host)
    return groups


def leaf_round_robin(hosts: Sequence[str], leaves: Mapping[str, str]) -> list[str]:
    """Hosts grouped by leaf (name order within), taken round-robin over sorted leaves."""
    groups = _by_leaf(hosts, leaves)
    columns = [groups[leaf] for leaf in sorted(groups)]
    return [h for row in zip_longest(*columns) for h in row if h is not None]


def _bisection(hosts: Sequence[str], leaves: Mapping[str, str]) -> Plan:
    groups = _by_leaf(hosts, leaves)
    names = sorted(groups)
    if len(names) < 2:
        raise PatternError(
            f"bisection needs hosts on at least two leaves; found {len(names)} "
            "(a topology without leaf information has none)"
        )
    half = len(names) // 2
    side_a = leaf_round_robin([h for n in names[:half] for h in groups[n]], leaves)
    side_b = leaf_round_robin([h for n in names[half:] for h in groups[n]], leaves)
    count = min(len(side_a), len(side_b))
    pairs = list(zip(side_a[:count], side_b[:count], strict=True))
    return Plan([pairs], side_a[count:] + side_b[count:])


def plan(pattern: Pattern, hosts: Sequence[str], leaves: Mapping[str, str]) -> Plan:
    """The phases of ``pattern`` over ``hosts``; ``leaves`` maps host to leaf."""
    minimum = _MINIMUM_HOSTS[pattern]
    if len(hosts) < minimum:
        raise PatternError(
            f"pattern {pattern.value} needs at least {minimum} hosts; found {len(hosts)}"
        )
    if pattern is Pattern.BISECTION:
        return _bisection(hosts, leaves)
    ordered = leaf_round_robin(hosts, leaves)
    if pattern is Pattern.PAIRS:
        return Plan([[pair] for pair in permutations(hosts, 2)])
    if pattern is Pattern.ALL_TO_ALL:
        return Plan([list(permutations(hosts, 2))])
    if pattern is Pattern.RING:
        return Plan([[(h, ordered[(i + 1) % len(ordered)]) for i, h in enumerate(ordered)]])
    target = ordered[-1]
    return Plan([[(h, target) for h in ordered[:-1]]])
