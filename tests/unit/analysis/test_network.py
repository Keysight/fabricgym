"""
Tests for ECMP path distribution analysis and RoCEv2 protocol math.
"""

import pytest

from fabricgym._analysis.network import (
    analyze_ecmp_distribution,
    rocev2_ib_mtu,
    rocev2_protocol_overhead,
)


class TestAnalyzeEcmpDistribution:
    """Tests for ECMP distribution analysis."""

    def test_balanced_distribution_passes(self):
        """Evenly distributed links should pass CV threshold."""
        per_link = {
            "leaf1-spine1": 50.0,
            "leaf1-spine2": 49.8,
            "leaf2-spine1": 50.2,
            "leaf2-spine2": 50.0,
            "leaf3-spine1": 49.9,
            "leaf3-spine2": 50.1,
        }
        result = analyze_ecmp_distribution(per_link)
        assert result["pass_fail"] == "PASS"
        assert result["cv_across_paths"] < 15.0
        assert result["link_count"] == 6

    def test_imbalanced_distribution_fails(self):
        """Highly skewed utilization should fail."""
        per_link = {
            "leaf1-spine1": 90.0,
            "leaf1-spine2": 20.0,
            "leaf2-spine1": 85.0,
            "leaf2-spine2": 15.0,
        }
        result = analyze_ecmp_distribution(per_link)
        assert result["pass_fail"] == "FAIL"
        assert result["cv_across_paths"] > 15.0

    def test_identifies_hot_links(self):
        """Should identify links above mean + 1 stddev."""
        per_link = {
            "link_a": 95.0,
            "link_b": 50.0,
            "link_c": 50.0,
            "link_d": 50.0,
        }
        result = analyze_ecmp_distribution(per_link)
        assert "link_a" in result["hot_links"]

    def test_identifies_cold_links(self):
        """Should identify links below mean - 1 stddev."""
        per_link = {
            "link_a": 50.0,
            "link_b": 50.0,
            "link_c": 50.0,
            "link_d": 5.0,
        }
        result = analyze_ecmp_distribution(per_link)
        assert "link_d" in result["cold_links"]

    def test_empty_input(self):
        """Empty input should fail with zero values."""
        result = analyze_ecmp_distribution({})
        assert result["pass_fail"] == "FAIL"
        assert result["link_count"] == 0
        assert result["mean_utilization"] == 0.0

    def test_single_link(self):
        """Single link should pass (no variance possible)."""
        result = analyze_ecmp_distribution({"only_link": 75.0})
        assert result["pass_fail"] == "PASS"
        assert result["cv_across_paths"] == 0.0
        assert result["link_count"] == 1

    def test_custom_cv_threshold(self):
        """Custom threshold should be respected."""
        per_link = {
            "link_a": 60.0,
            "link_b": 50.0,
            "link_c": 55.0,
        }
        # With a very tight threshold
        result = analyze_ecmp_distribution(per_link, cv_threshold=5.0)
        assert result["pass_fail"] == "FAIL"

        # With a very loose threshold
        result = analyze_ecmp_distribution(per_link, cv_threshold=50.0)
        assert result["pass_fail"] == "PASS"

    def test_returns_mean_and_std(self):
        """Should include mean and std in results."""
        per_link = {"a": 40.0, "b": 60.0}
        result = analyze_ecmp_distribution(per_link)
        assert result["mean_utilization"] == 50.0
        assert result["std_utilization"] > 0

    def test_perfectly_balanced(self):
        """All equal values should have CV=0 and pass."""
        per_link = {
            "link_1": 50.0,
            "link_2": 50.0,
            "link_3": 50.0,
            "link_4": 50.0,
        }
        result = analyze_ecmp_distribution(per_link)
        assert result["cv_across_paths"] == 0.0
        assert result["pass_fail"] == "PASS"
        assert result["hot_links"] == []
        assert result["cold_links"] == []


def test_rocev2_ib_mtu_is_largest_fit_under_ethernet_mtu():
    # Fit margin is 64 bytes (IPv6 worst case: IPv6 40 + UDP 8 + BTH 12 +
    # ICRC 4) — 4096 negotiates only when ethernet_mtu >= 4160, matching
    # observed NIC behavior. 8K IB MTU is not in production; 4096 is the cap.
    assert rocev2_ib_mtu(9000) == 4096
    assert rocev2_ib_mtu(4160) == 4096
    assert rocev2_ib_mtu(4159) == 2048
    assert rocev2_ib_mtu(1500) == 1024
    assert rocev2_ib_mtu(600) == 512


def test_rocev2_ib_mtu_rejects_ethernet_mtu_below_smallest_fit():
    with pytest.raises(ValueError):
        rocev2_ib_mtu(319)  # smallest IB MTU 256 needs 256 + 64


def test_rocev2_protocol_overhead_matches_draft_example():
    # draft-parise-bmwg-dcbench §Total Data: RoCEv2 Write Middle
    # H = packet_size / payload_size = 4158 / 4096 (IPv4 wire overhead 62 =
    # Eth 14 + IPv4 20 + UDP 8 + BTH 12 + ICRC 4 + FCS 4).
    assert rocev2_protocol_overhead(4096) == pytest.approx(4158 / 4096)
    assert rocev2_protocol_overhead(1024) == pytest.approx(1086 / 1024)


def test_rocev2_protocol_overhead_rejects_non_ib_mtu():
    # Guards against passing an Ethernet MTU where the IB MTU belongs.
    with pytest.raises(ValueError):
        rocev2_protocol_overhead(9000)
