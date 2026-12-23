"""Regression tests for prepare_pfc_statistics pattern matching.

When the SONiC subscribe pipeline renames SAI PFC counters to
fabricgym_pfc_in_priority_pkts / fabricgym_pfc_out_priority_pkts, the
report's PFC pattern list must match those names — otherwise the PFC
section silently empties even though the parquet has correct data.
"""

from unittest.mock import MagicMock

import pandas as pd

from fabricgym._reporting.prepare import prepare_pfc_statistics


def _loader_with(df: pd.DataFrame) -> MagicMock:
    loader = MagicMock()
    loader.timeseries.return_value = df
    loader.topology_name.return_value = "clos-2s-2l-4h"
    return loader


def test_matches_fabricgym_pfc_priority_pkts() -> None:
    df = pd.DataFrame(
        {
            "metric": [
                "fabricgym_pfc_in_priority_pkts",
                "fabricgym_pfc_out_priority_pkts",
            ],
            "timestamp": [1, 1],
            "value": [10.0, 20.0],
            "node": ["leaf1", "leaf1"],
            "interface": ["Ethernet0", "Ethernet0"],
            "qdisc": ["", ""],
        }
    )
    result = prepare_pfc_statistics(_loader_with(df))
    assert result is not None
    assert "Leaf" in result.tiers


def test_matches_legacy_mac_pause_frames() -> None:
    df = pd.DataFrame(
        {
            "metric": [
                "interfaces_interface_ethernet_state_counters_in_mac_pause_frames",
                "interfaces_interface_ethernet_state_counters_out_mac_pause_frames",
            ],
            "timestamp": [1, 1],
            "value": [5.0, 7.0],
            "node": ["spine1", "spine1"],
            "interface": ["Ethernet0", "Ethernet0"],
            "qdisc": ["", ""],
        }
    )
    result = prepare_pfc_statistics(_loader_with(df))
    assert result is not None
    assert "Spine" in result.tiers


def test_returns_none_on_unrelated_metrics() -> None:
    df = pd.DataFrame(
        {
            "metric": ["some_other_metric"],
            "timestamp": [1],
            "value": [1.0],
            "node": ["leaf1"],
            "interface": ["Ethernet0"],
            "qdisc": [""],
        }
    )
    assert prepare_pfc_statistics(_loader_with(df)) is None


def test_per_priority_breakdown_populated_when_priority_column_present() -> None:
    """When the parquet carries a `priority` label (post-exporter-fix),
    the prepare function emits a tier → {priority: count} breakdown that
    the renderer stacks. Pre-fix parquets without a `priority` column
    fall through to per_priority=None and the original single-bar
    render."""
    # Two priorities × two interfaces on one leaf; per-(node, priority)
    # last value is taken, then summed across interfaces for that tier.
    df = pd.DataFrame(
        {
            "metric": [
                "fabricgym_pfc_in_priority_pkts",
                "fabricgym_pfc_in_priority_pkts",
                "fabricgym_pfc_in_priority_pkts",
                "fabricgym_pfc_in_priority_pkts",
                "fabricgym_pfc_in_priority_pkts",
                "fabricgym_pfc_in_priority_pkts",
            ],
            "timestamp": [1, 2, 1, 2, 1, 2],
            "value": [10.0, 12.0, 100.0, 110.0, 5.0, 6.0],
            "node": ["leaf1", "leaf1", "leaf1", "leaf1", "leaf1", "leaf1"],
            "interface": [
                "Ethernet0",
                "Ethernet0",
                "Ethernet0",
                "Ethernet0",
                "Ethernet1",
                "Ethernet1",
            ],
            "qdisc": ["", "", "", "", "", ""],
            "priority": ["3", "3", "4", "4", "3", "3"],
        }
    )
    result = prepare_pfc_statistics(_loader_with(df))
    assert result is not None
    assert result.per_priority is not None
    # Leaf tier, priority 3: last(Eth0)=12 + last(Eth1)=6 = 18
    # Leaf tier, priority 4: last(Eth0)=110 = 110
    assert result.per_priority["Leaf"] == {"3": 18.0, "4": 110.0}


def test_per_priority_breakdown_ignores_empty_priority_rows() -> None:
    """Global mac-pause-frames metrics carry priority="" — they belong
    in the tier-total sum but must not skew the per-priority breakdown."""
    df = pd.DataFrame(
        {
            "metric": [
                "fabricgym_pfc_in_priority_pkts",
                "interfaces_interface_ethernet_state_counters_in_mac_pause_frames",
            ],
            "timestamp": [1, 1],
            "value": [10.0, 50.0],
            "node": ["leaf1", "leaf1"],
            "interface": ["Ethernet0", "Ethernet0"],
            "qdisc": ["", ""],
            "priority": ["3", ""],
        }
    )
    result = prepare_pfc_statistics(_loader_with(df))
    assert result is not None
    assert result.per_priority == {"Leaf": {"3": 10.0}}
    # Tier total still sums every PFC metric (the global mac-pause-frames
    # contribution is preserved).
    assert sum(result.pause_frames) == 60.0


def test_pre_fix_parquet_without_priority_column_falls_back() -> None:
    """Older parquets (no priority column) → per_priority is None and the
    renderer keeps its single-bar-per-tier behaviour."""
    df = pd.DataFrame(
        {
            "metric": ["fabricgym_pfc_in_priority_pkts"],
            "timestamp": [1],
            "value": [10.0],
            "node": ["leaf1"],
            "interface": ["Ethernet0"],
            "qdisc": [""],
        }
    )
    result = prepare_pfc_statistics(_loader_with(df))
    assert result is not None
    assert result.per_priority is None


def test_categorical_frame_counts_only_nodes_with_pfc_rows() -> None:
    """The loader hands over categorical text columns, so a PFC subset
    still carries every node as a category. A node with no PFC rows must
    not appear as a zero-valued tier."""
    df = pd.DataFrame(
        {
            "metric": ["fabricgym_pfc_in_priority_pkts", "some_other_metric"],
            "timestamp": [1, 1],
            "value": [10.0, 1.0],
            "node": ["leaf1", "spine1"],
            "interface": ["Ethernet0", "Ethernet0"],
            "qdisc": ["", ""],
        }
    ).astype(dict.fromkeys(("metric", "node", "interface", "qdisc"), "category"))
    result = prepare_pfc_statistics(_loader_with(df))
    assert result is not None
    assert result.tiers == ["Leaf"]
    assert result.pause_frames == [10.0]
