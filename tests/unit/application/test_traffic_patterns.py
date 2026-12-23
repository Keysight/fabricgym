"""Pure traffic patterns: host names in, phases of (sender, receiver) pairs out."""

from __future__ import annotations

import pytest

from fabricgym._application.traffic_patterns import (
    TIMED,
    Pattern,
    PatternError,
    plan,
)

pytestmark = pytest.mark.unit

TWO_LEAVES = {"a1": "A", "a2": "A", "b1": "B", "b2": "B"}


def _hosts(leaves: dict[str, str]) -> list[str]:
    return list(leaves)


def test_pairs_one_pair_per_phase() -> None:
    leaves = {"a": "L", "b": "L", "c": "L"}
    result = plan(Pattern.PAIRS, _hosts(leaves), leaves)
    assert len(result.phases) == 6
    assert all(len(phase) == 1 for phase in result.phases)
    flat = [pair for phase in result.phases for pair in phase]
    assert len(set(flat)) == 6
    assert all(s != r for s, r in flat)
    assert result.idle == []


def test_ring_crosses_leaves() -> None:
    result = plan(Pattern.RING, _hosts(TWO_LEAVES), TWO_LEAVES)
    assert result.phases == [[("a1", "b1"), ("b1", "a2"), ("a2", "b2"), ("b2", "a1")]]


def test_all_to_all_one_phase_every_ordered_pair() -> None:
    leaves = {"a": "L", "b": "L", "c": "L"}
    result = plan(Pattern.ALL_TO_ALL, _hosts(leaves), leaves)
    assert len(result.phases) == 1
    assert len(result.phases[0]) == 6
    assert len(set(result.phases[0])) == 6


def test_bisection_splits_leaves_not_list() -> None:
    result = plan(Pattern.BISECTION, _hosts(TWO_LEAVES), TWO_LEAVES)
    assert len(result.phases) == 1
    assert set(result.phases[0]) == {("a1", "b1"), ("a2", "b2")}
    assert all(sender.startswith("a") for sender, _ in result.phases[0])


def test_bisection_odd_leaves() -> None:
    leaves = {"a": "A", "b": "B", "c": "C", "d": "C"}
    result = plan(Pattern.BISECTION, _hosts(leaves), leaves)
    assert len(result.phases[0]) == 1
    sender, receiver = result.phases[0][0]
    assert sender == "a"
    assert receiver in {"b", "c", "d"}
    assert sorted([sender, receiver, *result.idle]) == ["a", "b", "c", "d"]
    assert len(result.idle) == 2


def test_bisection_uneven_hosts_idle_listed() -> None:
    leaves = {"a1": "A", "a2": "A", "a3": "A", "b1": "B"}
    result = plan(Pattern.BISECTION, _hosts(leaves), leaves)
    assert result.phases == [[("a1", "b1")]]
    assert result.idle == ["a2", "a3"]


@pytest.mark.parametrize("leaves", [{"a": "A", "b": "A", "c": "A"}, {"a": "", "b": "", "c": ""}])
def test_bisection_refuses_one_leaf(leaves: dict[str, str]) -> None:
    with pytest.raises(PatternError, match="at least two leaves"):
        plan(Pattern.BISECTION, _hosts(leaves), leaves)


def test_incast_last_host_receives() -> None:
    result = plan(Pattern.INCAST, _hosts(TWO_LEAVES), TWO_LEAVES)
    # Leaf order is a1, b1, a2, b2; b2 is last.
    assert result.phases == [[("a1", "b2"), ("b1", "b2"), ("a2", "b2")]]


@pytest.mark.parametrize(
    ("pattern", "minimum"),
    [
        (Pattern.PAIRS, 2),
        (Pattern.RING, 2),
        (Pattern.ALL_TO_ALL, 2),
        (Pattern.BISECTION, 2),
        (Pattern.INCAST, 3),
    ],
)
def test_minimums(pattern: Pattern, minimum: int) -> None:
    hosts = [f"h{i}" for i in range(minimum - 1)]
    with pytest.raises(PatternError, match=rf"{pattern.value}.*{minimum}"):
        plan(pattern, hosts, dict.fromkeys(hosts, "A"))


def test_timed_patterns() -> None:
    assert TIMED == {Pattern.PAIRS, Pattern.BISECTION, Pattern.INCAST}


def test_leaf_round_robin_alternates_leaves_in_name_order() -> None:
    from fabricgym._application.traffic_patterns import leaf_round_robin

    leaves = {"b2": "B", "a2": "A", "a1": "A", "b1": "B", "c1": "C"}
    assert leaf_round_robin(list(leaves), leaves) == ["a1", "b1", "c1", "a2", "b2"]


def test_host_leaves_reads_first_interface_peer() -> None:
    from fabricgym._application.traffic_patterns import host_leaves
    from fabricgym._domain.fabric.deployed import (
        DeployedInterface,
        DeployedNode,
        DeployedTopology,
        DeploymentState,
        ExecutorConfig,
    )
    from fabricgym._domain.fabric.graph import NodeRole

    def node(name: str, role: NodeRole, peer: str | None) -> DeployedNode:
        interfaces = (
            [DeployedInterface(name="eth1", ip="10.0.0.1", peer=peer, peer_port="e")]
            if peer
            else []
        )
        return DeployedNode(
            name=name, role=role, tier=0, profile="p", kind="linux", nos_version="x",
            control_address="1.1.1.1", fabric_ip="10.0.0.1",
            executor=ExecutorConfig(type="docker"),
            interfaces=interfaces,
        )  # fmt: skip

    topology = DeployedTopology(
        name="t",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=[
            node("h1", NodeRole.HOST, "leaf1"),
            node("h2", NodeRole.HOST, None),
            node("leaf1", NodeRole.LEAF, "spine1"),
        ],
        links=[],
    )
    assert host_leaves(topology) == {"h1": "leaf1", "h2": ""}
