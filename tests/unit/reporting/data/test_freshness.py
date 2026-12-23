"""Tests for compute_target_health_gaps + has_target_state_data.

See docs/site/contributing/design/telemetry.md#target-health-and-freshness.
"""

import dataclasses
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pandas as pd
import pytest

from fabricgym._reporting.data.freshness import (
    TargetGap,
    compute_target_health_gaps,
    has_target_state_data,
)


def _loader(df: pd.DataFrame, start: datetime, end: datetime) -> MagicMock:
    """Build a MagicMock RunDataLoader with the given timeseries + window."""
    loader = MagicMock()
    loader.timeseries.return_value = df
    loader.time_range.return_value = (start, end)
    return loader


def _build_state_df(rows: list[tuple[str, datetime, int]]) -> pd.DataFrame:
    """Each row: (target, timestamp, state_value 0/1)."""
    return pd.DataFrame(
        [
            {
                "metric": "gnmic_target_state",
                "timestamp": int(ts.timestamp() * 1000),
                "value": float(state),
                "node": tgt,
                "interface": "",
                "qdisc": "",
            }
            for tgt, ts, state in rows
        ]
    )


# --- helper presence ---------------------------------------------------------


@pytest.mark.unit
def test_has_target_state_data_true_when_metric_present() -> None:
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=120)
    df = _build_state_df([("leaf1", start, 1)])
    assert has_target_state_data(_loader(df, start, end)) is True


@pytest.mark.unit
def test_has_target_state_data_false_when_metric_absent() -> None:
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=120)
    df = pd.DataFrame(
        [
            {
                "metric": "fabricgym_iface_in_octets",
                "timestamp": int(start.timestamp() * 1000),
                "value": 1.0,
                "node": "leaf1",
                "interface": "Ethernet0",
                "qdisc": "",
            }
        ]
    )
    assert has_target_state_data(_loader(df, start, end)) is False


@pytest.mark.unit
def test_has_target_state_data_false_when_timeseries_none() -> None:
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=120)
    loader = MagicMock()
    loader.timeseries.return_value = None
    loader.time_range.return_value = (start, end)
    assert has_target_state_data(loader) is False


# --- gap detection -----------------------------------------------------------


@pytest.mark.unit
def test_no_gaps_when_target_healthy_throughout() -> None:
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=120)
    rows = [("leaf1", start + timedelta(seconds=i * 20), 1) for i in range(7)]
    df = _build_state_df(rows)
    assert compute_target_health_gaps(_loader(df, start, end)) == []


@pytest.mark.unit
def test_target_down_entire_window() -> None:
    """Target never sent state=1 during the run — one gap covers the full window.

    This is the feature's motivating case: an entire benchmark run with
    stale telemetry from one switch.
    """
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=120)
    rows = [("leaf1", start + timedelta(seconds=i * 20), 0) for i in range(7)]
    df = _build_state_df(rows)
    gaps = compute_target_health_gaps(_loader(df, start, end))
    assert len(gaps) == 1
    assert gaps[0].target == "leaf1"
    assert gaps[0].start == start
    assert gaps[0].end == start + timedelta(seconds=120)
    assert gaps[0].duration_s == 120.0


@pytest.mark.unit
def test_single_gap_mid_run() -> None:
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=120)
    rows = [
        ("leaf1", start + timedelta(seconds=0), 1),
        ("leaf1", start + timedelta(seconds=20), 1),
        ("leaf1", start + timedelta(seconds=40), 0),
        ("leaf1", start + timedelta(seconds=60), 0),
        ("leaf1", start + timedelta(seconds=80), 1),
        ("leaf1", start + timedelta(seconds=100), 1),
    ]
    df = _build_state_df(rows)
    gaps = compute_target_health_gaps(_loader(df, start, end))
    assert len(gaps) == 1
    g = gaps[0]
    assert g.target == "leaf1"
    assert g.start == start + timedelta(seconds=40)
    assert g.end == start + timedelta(seconds=60)
    assert g.duration_s == 20.0


@pytest.mark.unit
def test_gap_clamped_to_run_start() -> None:
    """Target was down at run start, came up at t+10s — gap clamps to start."""
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=120)
    rows = [
        ("leaf1", start - timedelta(seconds=20), 0),  # before window
        ("leaf1", start - timedelta(seconds=10), 0),  # before window
        ("leaf1", start + timedelta(seconds=0), 0),
        ("leaf1", start + timedelta(seconds=10), 0),
        ("leaf1", start + timedelta(seconds=20), 1),
        ("leaf1", start + timedelta(seconds=40), 1),
    ]
    df = _build_state_df(rows)
    gaps = compute_target_health_gaps(_loader(df, start, end))
    assert len(gaps) == 1
    assert gaps[0].start == start
    assert gaps[0].end == start + timedelta(seconds=10)


@pytest.mark.unit
def test_gap_clamped_to_run_end() -> None:
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=120)
    rows = [
        ("leaf1", start + timedelta(seconds=0), 1),
        ("leaf1", start + timedelta(seconds=20), 1),
        ("leaf1", start + timedelta(seconds=40), 1),
        ("leaf1", start + timedelta(seconds=100), 0),
        ("leaf1", start + timedelta(seconds=120), 0),  # at end
        ("leaf1", start + timedelta(seconds=140), 0),  # past end, ignored
    ]
    df = _build_state_df(rows)
    gaps = compute_target_health_gaps(_loader(df, start, end))
    assert len(gaps) == 1
    assert gaps[0].start == start + timedelta(seconds=100)
    assert gaps[0].end == end


@pytest.mark.unit
def test_flapping_target_merged_into_one_gap() -> None:
    """3 short downs within 40s of each other collapse to one envelope."""
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=200)
    rows = [
        ("leaf1", start + timedelta(seconds=0), 1),
        ("leaf1", start + timedelta(seconds=20), 0),  # down 1
        ("leaf1", start + timedelta(seconds=40), 1),  # up
        ("leaf1", start + timedelta(seconds=60), 0),  # down 2 (within 40s of down 1)
        ("leaf1", start + timedelta(seconds=80), 1),
        ("leaf1", start + timedelta(seconds=100), 0),  # down 3
        ("leaf1", start + timedelta(seconds=120), 1),
        ("leaf1", start + timedelta(seconds=180), 1),
    ]
    df = _build_state_df(rows)
    gaps = compute_target_health_gaps(_loader(df, start, end))
    assert len(gaps) == 1
    g = gaps[0]
    assert g.start == start + timedelta(seconds=20)
    assert g.end == start + timedelta(seconds=100)


@pytest.mark.unit
def test_separate_gaps_when_more_than_threshold_apart() -> None:
    """Two down-spans separated by > 40s (more than 2× sample interval) stay split.

    Each down-span uses two consecutive samples so each gap has non-zero
    duration (single-sample 0-duration gaps are filtered by the ce <= cs guard).
    """
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=300)
    rows = [
        ("leaf1", start + timedelta(seconds=0), 1),
        ("leaf1", start + timedelta(seconds=20), 0),
        ("leaf1", start + timedelta(seconds=40), 0),  # two down samples
        ("leaf1", start + timedelta(seconds=60), 1),
        ("leaf1", start + timedelta(seconds=80), 1),  # >40s of healthy between spans
        ("leaf1", start + timedelta(seconds=100), 1),
        ("leaf1", start + timedelta(seconds=120), 1),
        ("leaf1", start + timedelta(seconds=140), 0),
        ("leaf1", start + timedelta(seconds=160), 0),  # two down samples
        ("leaf1", start + timedelta(seconds=180), 1),
    ]
    df = _build_state_df(rows)
    gaps = compute_target_health_gaps(_loader(df, start, end))
    assert len(gaps) == 2


@pytest.mark.unit
def test_multiple_targets_independent_gaps() -> None:
    """leaf1 has a down-span (two samples for non-zero duration); leaf2 stays up."""
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=120)
    rows = [
        ("leaf1", start + timedelta(seconds=0), 1),
        ("leaf1", start + timedelta(seconds=40), 0),
        ("leaf1", start + timedelta(seconds=60), 0),  # two down samples
        ("leaf1", start + timedelta(seconds=80), 1),
        ("leaf2", start + timedelta(seconds=0), 1),
        ("leaf2", start + timedelta(seconds=20), 1),
        ("leaf2", start + timedelta(seconds=40), 1),
    ]
    df = _build_state_df(rows)
    gaps = compute_target_health_gaps(_loader(df, start, end))
    assert len(gaps) == 1
    assert gaps[0].target == "leaf1"


@pytest.mark.unit
def test_no_target_state_metric_returns_empty() -> None:
    start = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(seconds=120)
    df = pd.DataFrame(
        [
            {
                "metric": "fabricgym_iface_in_octets",
                "timestamp": int(start.timestamp() * 1000),
                "value": 1.0,
                "node": "leaf1",
                "interface": "Ethernet0",
                "qdisc": "",
            }
        ]
    )
    assert compute_target_health_gaps(_loader(df, start, end)) == []


@pytest.mark.unit
def test_no_time_range_returns_empty() -> None:
    """Without a run window we can't define 'during the run' — return []."""
    loader = MagicMock()
    loader.time_range.return_value = None
    loader.timeseries.return_value = _build_state_df(
        [("leaf1", datetime(2026, 5, 7, 12, 0, tzinfo=timezone.utc), 0)]
    )
    assert compute_target_health_gaps(loader) == []


@pytest.mark.unit
def test_target_gap_is_immutable() -> None:
    g = TargetGap(
        target="leaf1",
        start=datetime(2026, 5, 7, 12, 0, tzinfo=timezone.utc),
        end=datetime(2026, 5, 7, 12, 1, tzinfo=timezone.utc),
        duration_s=60.0,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        g.target = "leaf2"  # type: ignore[misc]
