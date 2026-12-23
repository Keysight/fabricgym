"""Tests for RunDataLoader's workload-window trim on the timeseries parquet.

The exporter pads its Prometheus query by ±30s around the workload window so
late-arriving edge scrapes aren't clipped, but the parquet then carries
``workload ± 30s`` of data on disk. When runs are kicked off back-to-back,
the trailing buffer of run N overlaps with the leading buffer of run N+1
and pulls samples from the wrong workload into both parquets. The loader
filters the on-disk rows back to the precise workload window
(``manifest.timing.start_time/end_time``) before any ``prepare_*`` function
sees them.
"""

import json
from pathlib import Path

import pandas as pd
import pytest

from fabricgym._reporting.data.loaders import RunDataLoader

WORKLOAD_START_MS = 1_700_000_000_000  # 2023-11-14T22:13:20+00:00
WORKLOAD_END_MS = WORKLOAD_START_MS + 60_000  # +60s


def _write_run(
    tmp_path: Path,
    *,
    timestamps_ms: list[int],
    manifest_timing: dict | None,
) -> Path:
    run = tmp_path / "run1"
    run.mkdir(parents=True)
    manifest: dict = {"metrics": {}, "topology": {}}
    if manifest_timing is not None:
        manifest["timing"] = manifest_timing
    (run / "manifest.json").write_text(json.dumps(manifest))
    df = pd.DataFrame(
        {
            "metric": ["m"] * len(timestamps_ms),
            "timestamp": timestamps_ms,
            "value": [1.0] * len(timestamps_ms),
            "node": [""] * len(timestamps_ms),
            "interface": [""] * len(timestamps_ms),
        }
    )
    df.to_parquet(run / "timeseries.parquet")
    return run


def _iso(ms: int) -> str:
    return str(pd.to_datetime(ms, unit="ms", utc=True).isoformat())


@pytest.mark.unit
def test_drops_rows_outside_workload_window(tmp_path):
    """Pre-workload buffer rows (workload_start - 5s) and post-workload buffer
    rows (workload_end + 5s) should be filtered. Inside-window samples stay."""
    run_path = _write_run(
        tmp_path,
        timestamps_ms=[
            WORKLOAD_START_MS - 5_000,  # pre-buffer
            WORKLOAD_START_MS + 1,  # inside
            WORKLOAD_END_MS - 1,  # inside
            WORKLOAD_END_MS + 5_000,  # post-buffer
        ],
        manifest_timing={
            "start_time": _iso(WORKLOAD_START_MS),
            "end_time": _iso(WORKLOAD_END_MS),
        },
    )
    df = RunDataLoader(run_path).timeseries()
    assert df is not None
    assert sorted(df["timestamp"].tolist()) == [WORKLOAD_START_MS + 1, WORKLOAD_END_MS - 1]


@pytest.mark.unit
def test_boundaries_are_inclusive(tmp_path):
    """Samples exactly at start_ms and end_ms are within the workload window
    and must not be dropped — they're the legitimate first/last data points."""
    run_path = _write_run(
        tmp_path,
        timestamps_ms=[WORKLOAD_START_MS, WORKLOAD_END_MS],
        manifest_timing={
            "start_time": _iso(WORKLOAD_START_MS),
            "end_time": _iso(WORKLOAD_END_MS),
        },
    )
    df = RunDataLoader(run_path).timeseries()
    assert df is not None
    assert sorted(df["timestamp"].tolist()) == [WORKLOAD_START_MS, WORKLOAD_END_MS]


@pytest.mark.unit
def test_no_trim_when_manifest_timing_missing(tmp_path):
    """Legacy manifests without a `timing` block don't have a workload window
    we can trust — leave the parquet rows alone rather than silently dropping
    everything outside an inferred range."""
    run_path = _write_run(
        tmp_path,
        timestamps_ms=[
            WORKLOAD_START_MS - 5_000,
            WORKLOAD_START_MS + 1,
            WORKLOAD_END_MS + 5_000,
        ],
        manifest_timing=None,
    )
    df = RunDataLoader(run_path).timeseries()
    assert df is not None
    assert len(df) == 3


@pytest.mark.unit
def test_no_trim_when_timing_block_is_empty(tmp_path):
    """`timing` present but without start/end fields — same fallback as
    missing block, no filtering."""
    run_path = _write_run(
        tmp_path,
        timestamps_ms=[WORKLOAD_START_MS - 5_000, WORKLOAD_END_MS + 5_000],
        manifest_timing={"duration_seconds": 60.0},
    )
    df = RunDataLoader(run_path).timeseries()
    assert df is not None
    assert len(df) == 2


@pytest.mark.unit
def test_workload_time_range_returns_utc_tuple(tmp_path):
    run_path = _write_run(
        tmp_path,
        timestamps_ms=[WORKLOAD_START_MS],
        manifest_timing={
            "start_time": _iso(WORKLOAD_START_MS),
            "end_time": _iso(WORKLOAD_END_MS),
        },
    )
    rng = RunDataLoader(run_path).workload_time_range()
    assert rng is not None
    start_dt, end_dt = rng
    assert int(start_dt.timestamp() * 1000) == WORKLOAD_START_MS
    assert int(end_dt.timestamp() * 1000) == WORKLOAD_END_MS
    assert start_dt.tzinfo is not None
    assert end_dt.tzinfo is not None


@pytest.mark.unit
def test_text_columns_load_as_categories(tmp_path):
    """A run's tens of millions of rows repeat a few dozen metric, node and
    interface names. Loading them as per-row strings cost ~9 GB and made
    every metric-name filter a Python loop, so they load categorical."""
    run_path = _write_run(tmp_path, timestamps_ms=[1, 2], manifest_timing=None)
    df = RunDataLoader(run_path).timeseries()
    assert df is not None
    assert {c: str(df[c].dtype) for c in ("metric", "node", "interface")} == {
        "metric": "category",
        "node": "category",
        "interface": "category",
    }
    assert df["timestamp"].dtype == "int64"
    assert df["value"].dtype == "float64"
