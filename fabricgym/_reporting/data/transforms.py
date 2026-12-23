"""Data transformation utilities for timeseries processing.

Handles rate computation from cumulative counters, time range filtering,
timeseries alignment, and interface filtering.
"""

from datetime import datetime

import numpy as np
import pandas as pd


def compute_rate(
    df: pd.DataFrame,
    metric_col: str = "metric",
    value_col: str = "value",
    time_col: str = "timestamp",
    group_cols: list[str] | None = None,
) -> pd.DataFrame:
    """Convert cumulative counters to per-second rates.

    Groups by metric + group_cols, computes diff/dt within each group.
    Counter wraps (negative diffs) produce NaN.

    Args:
        df: DataFrame with cumulative counter values.
        metric_col: Column containing metric names.
        value_col: Column containing counter values.
        time_col: Column containing timestamps (int64 milliseconds or datetime).
        group_cols: Additional columns to group by (default: ["node", "interface"]).

    Returns:
        DataFrame with same structure but values converted to per-second rates.
        A 'rate' column replaces the value column.
    """
    if group_cols is None:
        group_cols = ["node", "interface"]

    all_group_cols = [metric_col] + [c for c in group_cols if c in df.columns]

    result = df.copy()
    result = result.sort_values(all_group_cols + [time_col])

    # Convert timestamp to seconds for rate computation
    if pd.api.types.is_integer_dtype(result[time_col]):
        time_seconds = result[time_col] / 1000.0
    else:
        time_seconds = result[time_col].astype("int64") / 1e9

    grouped = result.groupby(all_group_cols, sort=False, observed=True)
    value_diff = grouped[value_col].diff()
    time_diff = time_seconds.groupby(
        [result[c] for c in all_group_cols], sort=False, observed=True
    ).diff()

    # Counter wraps produce negative diffs — set to NaN
    value_diff = value_diff.where(value_diff >= 0, np.nan)
    # Avoid division by zero
    time_diff = time_diff.where(time_diff > 0, np.nan)

    result["rate"] = value_diff / time_diff
    # First row per group will be NaN (no previous value to diff against)
    result = result.dropna(subset=["rate"])

    return result


def filter_time_range(
    df: pd.DataFrame,
    start: datetime,
    end: datetime,
    time_col: str = "timestamp",
) -> pd.DataFrame:
    """Trim timeseries to an experiment time window.

    Args:
        df: DataFrame with timestamp column.
        start: Start of time range (inclusive).
        end: End of time range (inclusive).
        time_col: Column containing timestamps.

    Returns:
        Filtered DataFrame.
    """
    if pd.api.types.is_integer_dtype(df[time_col]):
        start_val = int(start.timestamp() * 1000)
        end_val = int(end.timestamp() * 1000)
    else:
        start_val = start  # type: ignore[assignment]
        end_val = end  # type: ignore[assignment]

    mask = (df[time_col] >= start_val) & (df[time_col] <= end_val)
    return df.loc[mask].copy()


def align_timeseries(
    primary: pd.DataFrame,
    secondary: pd.DataFrame,
    time_col: str = "timestamp",
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Align two timeseries to their overlapping time range.

    Trims both DataFrames to the intersection of their time ranges.

    Args:
        primary: First timeseries DataFrame.
        secondary: Second timeseries DataFrame.
        time_col: Column containing timestamps.

    Returns:
        Tuple of (trimmed_primary, trimmed_secondary).
    """
    # Normalize to tz-naive to avoid tz-aware vs tz-naive comparison errors
    primary = primary.copy()
    secondary = secondary.copy()
    for df in (primary, secondary):
        if pd.api.types.is_datetime64_any_dtype(df[time_col]):
            if getattr(df[time_col].dt, "tz", None) is not None:
                df[time_col] = df[time_col].dt.tz_localize(None)

    p_min, p_max = primary[time_col].min(), primary[time_col].max()
    s_min, s_max = secondary[time_col].min(), secondary[time_col].max()

    # Overlapping window
    common_start = max(p_min, s_min)
    common_end = min(p_max, s_max)

    if common_start > common_end:
        # No overlap — return empty DataFrames
        return primary.iloc[:0].copy(), secondary.iloc[:0].copy()

    p_mask = (primary[time_col] >= common_start) & (primary[time_col] <= common_end)
    s_mask = (secondary[time_col] >= common_start) & (secondary[time_col] <= common_end)

    return primary.loc[p_mask].copy(), secondary.loc[s_mask].copy()


def filter_fabric_interfaces(
    df: pd.DataFrame,
    interface_col: str = "interface",
    exclude_patterns: list[str] | None = None,
) -> pd.DataFrame:
    """Remove management and loopback interfaces, keep fabric-facing ports.

    Args:
        df: DataFrame with interface column.
        interface_col: Column containing interface names.
        exclude_patterns: Interface name prefixes/patterns to exclude.
            Defaults to ["eth0", "lo", "mgmt", "docker", "br-", "veth"].

    Returns:
        Filtered DataFrame with only fabric interfaces.
    """
    if exclude_patterns is None:
        exclude_patterns = ["eth0", "lo", "mgmt", "docker", "br-", "veth"]

    if interface_col not in df.columns:
        return df

    mask = pd.Series(True, index=df.index)
    for pattern in exclude_patterns:
        mask = mask & ~df[interface_col].str.startswith(pattern, na=False)

    return df.loc[mask].copy()


def bytes_to_gbps(series: pd.Series) -> pd.Series:
    """Convert bytes/sec rate to Gbps."""
    return series * 8 / 1e9


def ms_to_datetime(series: pd.Series) -> pd.Series:
    """Convert millisecond epoch timestamps to datetime."""
    return pd.to_datetime(series, unit="ms", utc=True)
