"""Followup #6: prepare_ingress_utilization / prepare_uplink_utilization
must recognise fabricgym_iface_in_octets / fabricgym_iface_out_octets, the
canonical subscribe-mode names produced by the OC iface rename
pipeline. Without recognition the report's utilization plots stay
empty even when the parquet has correct data.

Parity strategy: feed the same shape of data to each prep function
under both the legacy and new metric names, and assert the result
type matches. Both inputs reach the same downstream branches (no
link map → fallback "use all active interfaces"), so a divergence
means the new name was filtered out by the in/out_patterns gate."""

from unittest.mock import MagicMock

import pandas as pd

from fabricgym._reporting.prepare import (
    prepare_ingress_utilization,
    prepare_uplink_utilization,
)


def _loader_with(df: pd.DataFrame, topology_name: str = "clos-2s-2l-4h") -> MagicMock:
    loader = MagicMock()
    loader.timeseries.return_value = df
    loader.topology_name.return_value = topology_name
    loader.topology_base_name.return_value = topology_name
    loader.manifest.return_value = {"topology": {}}
    return loader


def _make_counter_df(metric_name: str, value: float = 1000.0) -> pd.DataFrame:
    """Two-sample timeseries — needed for compute_rate to produce a rate."""
    return pd.DataFrame(
        {
            "metric": [metric_name, metric_name],
            "timestamp": [1000, 2000],
            "value": [value, value * 2],
            "node": ["leaf1", "leaf1"],
            "interface": ["Ethernet0", "Ethernet0"],
            "qdisc": ["", ""],
        }
    )


def test_ingress_recognises_fabricgym_iface_in_octets() -> None:
    new_result = prepare_ingress_utilization(
        _loader_with(_make_counter_df("fabricgym_iface_in_octets"))
    )
    legacy_result = prepare_ingress_utilization(
        _loader_with(_make_counter_df("interfaces_interface_state_counters_in_octets"))
    )
    assert (new_result is None) == (legacy_result is None), (
        "fabricgym_iface_in_octets and the legacy name must reach the same "
        "downstream branch; divergence means the in_patterns gate filtered "
        "the new name out"
    )


def test_uplink_recognises_fabricgym_iface_out_octets() -> None:
    new_result = prepare_uplink_utilization(
        _loader_with(_make_counter_df("fabricgym_iface_out_octets"))
    )
    legacy_result = prepare_uplink_utilization(
        _loader_with(_make_counter_df("interfaces_interface_state_counters_out_octets"))
    )
    assert (new_result is None) == (legacy_result is None), (
        "fabricgym_iface_out_octets and the legacy name must reach the same "
        "downstream branch; divergence means the out_patterns gate filtered "
        "the new name out"
    )


def test_ingress_still_returns_none_on_unrelated_metrics() -> None:
    df = _make_counter_df("some_other_metric")
    assert prepare_ingress_utilization(_loader_with(df)) is None
