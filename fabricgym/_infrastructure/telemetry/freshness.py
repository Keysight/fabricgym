"""Per-node freshness and recording, read from Prometheus.

A source names its data families (a metric-name regex) and the label that
carries the node; these helpers answer, per node, whether a sample is fresh
now and whether any sample landed in a run window. Health and self-metrics
must stay out of the regex: they keep reporting while the data is dead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog

from fabricgym._infrastructure.telemetry.prometheus import PrometheusError

if TYPE_CHECKING:
    from fabricgym._infrastructure.telemetry.prometheus import PrometheusClient

logger = structlog.get_logger(__name__)


def _newest_sample_ts(metric_regex: str, node_label: str) -> str:
    """Each node's newest sample timestamp, in seconds.

    The label_replace() is load-bearing: timestamp() drops __name__, so a
    multi-name selector would collapse sibling metrics with identical labels
    (in_octets and out_octets on one interface) into duplicate labelsets, and
    Prometheus rejects the whole query ("vector cannot contain metrics with
    the same labelset"). Copying __name__ into `mname` first keeps every series
    distinct until `max by` folds them per node.
    """
    selector = f'{{__name__=~"{metric_regex}"}}'
    return (
        f"max by ({node_label}) (timestamp(label_replace("
        f'{selector}, "mname", "$1", "__name__", "(.*)")))'
    )


def fresh_nodes(
    client: PrometheusClient,
    metric_regex: str,
    node_label: str,
    budget_s: float,
    *,
    strict: bool = False,
) -> set[str]:
    """The nodes whose newest data sample is at most ``budget_s`` old.

    Ages, not presence: an instant query answers with samples up to the
    5-minute staleness window, so a collector that died minutes ago still
    "has data" by count(). Called in a polling loop, so a Prometheus that
    cannot answer yet reports no fresh nodes rather than raising.

    Raises PrometheusError: only when ``strict``. The end-of-run reading is
    strict: after the workload, an unreadable Prometheus is a failure, not a
    set of nodes that stopped collecting.
    """
    query = f"time() - {_newest_sample_ts(metric_regex, node_label)}"
    try:
        results = client.query_instant(query)
    except PrometheusError as e:
        if strict:
            raise
        logger.debug("fresh_nodes_query_failed", error=str(e))
        return set()
    fresh: set[str] = set()
    for r in results:
        node = r.metric.get(node_label)
        if node and r.numeric_value <= budget_s:
            fresh.add(node)
    return fresh


def recorded_nodes(
    client: PrometheusClient, metric_regex: str, node_label: str, start_ms: int, end_ms: int
) -> set[str]:
    """The nodes with at least one data sample in ``[start_ms, end_ms]``.

    One range selector covering the whole window, evaluated at ``end_ms``:
    a series is in ``last_over_time``'s result exactly when it has a sample
    in the range, so any window length works and a sample just before
    ``end_ms`` counts. ``last_over_time`` is the range function that keeps
    ``__name__`` (``count_over_time`` and ``present_over_time`` drop it and hit
    the duplicate-labelset error on a multi-name selector; checked against
    the stack's Prometheus 3.10). Prometheus 3 ranges are left-open, so the
    range is one millisecond longer than the window to include ``start_ms``.

    Raises PrometheusError: after the workload, an unreadable Prometheus is a
    failure, not a node without data.
    """
    range_ms = max(0, end_ms - start_ms) + 1
    query = (
        f'count by ({node_label}) (last_over_time({{__name__=~"{metric_regex}"}}[{range_ms}ms]))'
    )
    results = client.query_instant(query, time_ms=end_ms)
    return {node for r in results if (node := r.metric.get(node_label))}
