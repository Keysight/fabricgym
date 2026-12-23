"""Jain's fairness index and the window functions over per-link byte counts."""

import math

import pandas as pd
import pytest

from fabricgym.analysis import (
    interval_jfi,
    jain_index,
    overall_jfi,
    random_hashing_expectation,
    trim_window,
)

pytestmark = pytest.mark.unit


def _frame(rows):
    return pd.DataFrame(
        rows,
        columns=[
            "timestamp_ms",
            "node",
            "interface",
            "peer_node",
            "direction",
            "bytes",
            "interval_s",
        ],
    )


def test_jain_equal_is_one():
    assert jain_index([5, 5, 5, 5]) == 1.0


def test_jain_all_on_one_link_is_one_over_n():
    assert jain_index([8, 0, 0, 0]) == 0.25


def test_jain_hand_case():
    assert jain_index([1, 2, 3]) == pytest.approx(36 / 42)


def test_jain_no_traffic_is_undefined():
    assert jain_index([0, 0, 0]) is None
    assert jain_index([]) is None


def test_random_hashing_expectation():
    assert random_hashing_expectation(flows=16, links=8) == pytest.approx(16 / 23)


def test_trim_window_drops_edges_and_uncertainty():
    rates = _frame(
        [
            (t, "leaf1", "Ethernet0", "spine1", "leaf_to_spine", 10, 1.0)
            for t in range(1000, 10001, 1000)
        ]
    )
    kept = trim_window(rates, 2500, 8500, uncertainty_ms=500)
    assert kept["timestamp_ms"].tolist() == [4000, 5000, 6000, 7000, 8000]


def test_overall_jfi_per_direction():
    rates = _frame(
        [
            (1000, "leaf1", "Ethernet0", "spine1", "leaf_to_spine", 10, 1.0),
            (1000, "leaf1", "Ethernet4", "spine2", "leaf_to_spine", 10, 1.0),
            (1000, "spine1", "Ethernet0", "leaf1", "spine_to_leaf", 10, 1.0),
            (1000, "spine2", "Ethernet0", "leaf1", "spine_to_leaf", 0, 1.0),
        ]
    )
    out = overall_jfi(rates).set_index("direction")
    assert out.loc["leaf_to_spine", "jfi"] == 1.0
    assert out.loc["spine_to_leaf", "jfi"] == 0.5
    assert out["n"].tolist() == [2, 2]
    assert out.loc["spine_to_leaf", "total_bytes"] == 10


def test_interval_jfi_excludes_low_samples():
    rows = []
    for t, per_link in [(1000, 50), (2000, 50), (3000, 2.5)]:
        for i in range(2):
            rows.append((t, "leaf1", f"Ethernet{i}", f"spine{i}", "leaf_to_spine", per_link, 1.0))
    out = interval_jfi(_frame(rows)).sort_values("timestamp_ms")
    assert out["total_bytes"].tolist() == [100, 100, 5]
    assert out["excluded"].tolist() == [False, False, True]


def test_interval_jfi_zero_sample_is_undefined_not_one():
    rows = []
    for t, per_link in [(1000, 50), (2000, 50), (3000, 0)]:
        for i in range(2):
            rows.append((t, "leaf1", f"Ethernet{i}", f"spine{i}", "leaf_to_spine", per_link, 1.0))
    out = interval_jfi(_frame(rows)).sort_values("timestamp_ms")
    last = out.iloc[-1]
    assert last["jfi"] is None or math.isnan(last["jfi"])
    assert bool(last["excluded"]) is True
