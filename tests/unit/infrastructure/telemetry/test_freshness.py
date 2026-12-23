"""Per-node freshness and per-node recording, read from Prometheus."""

from __future__ import annotations

import pytest

from fabricgym._infrastructure.telemetry import freshness
from fabricgym._infrastructure.telemetry.prometheus import InstantResult, PrometheusError


class FakePrometheus:
    """Answers every instant query with one vector; records what was asked."""

    def __init__(self, vector: dict[str, float], node_label: str = "source"):
        self._results = [
            InstantResult(metric={node_label: node}, value=(0.0, str(value)))
            for node, value in vector.items()
        ]
        self.queries: list[tuple[str, int | None]] = []

    def query_instant(self, query: str, time_ms: int | None = None) -> list[InstantResult]:
        self.queries.append((query, time_ms))
        return self._results


def test_fresh_nodes_is_per_node():
    client = FakePrometheus({"s1": 2.0, "s2": 300.0})
    assert freshness.fresh_nodes(client, "a_.*|b_.*", "source", 60.0) == {"s1"}
    query, _ = client.queries[0]
    assert "max by (source)" in query
    # The label_replace into mname keeps sibling metrics' series distinct
    # once timestamp() drops __name__.
    assert 'label_replace({__name__=~"a_.*|b_.*"}, "mname", "$1", "__name__", "(.*)")' in query


def test_fresh_nodes_groups_by_the_given_label():
    client = FakePrometheus({"leaf1": 1.0}, node_label="node")
    assert freshness.fresh_nodes(client, "x_.*", "node", 60.0) == {"leaf1"}
    assert "max by (node)" in client.queries[0][0]


def test_fresh_nodes_is_empty_while_prometheus_cannot_answer():
    class Down:
        def query_instant(self, query, time_ms=None):
            raise PrometheusError("connection refused")

    assert freshness.fresh_nodes(Down(), "x_.*", "source", 60.0) == set()


def test_strict_fresh_nodes_raises_while_prometheus_cannot_answer():
    """After the workload, an unreadable Prometheus is a failure, not a set of
    nodes that stopped collecting."""

    class Down:
        def query_instant(self, query, time_ms=None):
            raise PrometheusError("connection refused")

    with pytest.raises(PrometheusError, match="connection refused"):
        freshness.fresh_nodes(Down(), "x_.*", "source", 60.0, strict=True)


def test_recorded_nodes_counts_samples_in_window():
    # Prometheus answers only for nodes with a sample in the window.
    client = FakePrometheus({"s1": 4.0})
    assert freshness.recorded_nodes(client, "x_.*", "source", 1_000_000, 1_600_000) == {"s1"}
    query, time_ms = client.queries[0]
    assert time_ms == 1_600_000
    assert query == ('count by (source) (last_over_time({__name__=~"x_.*"}[600001ms]))')


def test_recorded_nodes_covers_a_short_window_up_to_its_end():
    """A ~5 s smoke workload: the whole window, inclusive of both ends, is one
    range evaluated at its end, so a sample just before end_ms counts."""
    client = FakePrometheus({"leaf1": 2.0}, node_label="node")
    assert freshness.recorded_nodes(client, "x_.*", "node", 1_000_000, 1_005_000) == {"leaf1"}
    query, time_ms = client.queries[0]
    assert time_ms == 1_005_000
    assert "[5001ms]" in query
    assert "count by (node)" in query


def test_recorded_nodes_takes_a_one_second_and_a_multi_hour_window():
    client = FakePrometheus({})
    freshness.recorded_nodes(client, "x_.*", "source", 1_000_000, 1_001_000)
    freshness.recorded_nodes(client, "x_.*", "source", 0, 4 * 3600 * 1000)
    assert "[1001ms]" in client.queries[0][0]
    assert f"[{4 * 3600 * 1000 + 1}ms]" in client.queries[1][0]


def test_recorded_nodes_without_samples_is_empty():
    assert freshness.recorded_nodes(FakePrometheus({}), "x_.*", "source", 0, 60_000) == set()


def test_recorded_nodes_reports_a_prometheus_failure():
    class Down:
        def query_instant(self, query, time_ms=None):
            raise PrometheusError("connection refused")

    with pytest.raises(PrometheusError):
        freshness.recorded_nodes(Down(), "x_.*", "source", 0, 60_000)
