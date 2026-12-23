"""Telemetry target-health helpers.

Reads each telemetry source's target gauge (0=down, 1=up per node; the
names live on the source definitions) from the per-run timeseries Parquet
and produces per-target gap intervals during the run window. Also reads
the manifest's ``telemetry`` block: a run with telemetry off is
unmonitored, and a node expected by a source but absent from its
``recorded`` list is reported as unrecorded.

See docs/site/contributing/design/telemetry.md#target-health-and-freshness.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import pandas as pd

from fabricgym._domain.telemetry_sources import health_metrics

if TYPE_CHECKING:
    from fabricgym._reporting.data.loaders import RunDataLoader


TARGET_STATE_METRICS = frozenset(health_metrics())

# Sub-spans of "down" separated by ≤ this many seconds collapse into one
# gap envelope. Chosen as 2× the SONiC subscribe sample interval (20s) so
# a single missed sample doesn't fragment the report.
MERGE_THRESHOLD_S = 40.0


@dataclass(frozen=True)
class TargetGap:
    """One contiguous down-interval for a single telemetry target,
    clamped to the run window. ``duration_s`` is end - start in seconds.
    """

    target: str
    start: datetime
    end: datetime
    duration_s: float


def _state_rows(ts: pd.DataFrame) -> pd.DataFrame:
    return ts[ts["metric"].isin(TARGET_STATE_METRICS)]


def is_unmonitored(loader: RunDataLoader) -> bool:
    """True iff the manifest says the run had telemetry disabled."""
    block = loader.manifest().get("telemetry") or {}
    return bool(block.get("status") == "disabled")


def unrecorded_nodes(loader: RunDataLoader) -> dict[str, list[str]]:
    """Per source, the nodes the run expected data from and did not record.

    Empty for a run without a ``telemetry`` block, or with telemetry off.
    """
    block = loader.manifest().get("telemetry") or {}
    if block.get("status") == "disabled":
        return {}
    expected = (block.get("expected") or {}).get("nodes") or {}
    recorded = block.get("recorded") or {}
    out: dict[str, list[str]] = {}
    for source, nodes in expected.items():
        missing = sorted(set(nodes) - set(recorded.get(source) or []))
        if missing:
            out[source] = missing
    return out


def has_target_state_data(loader: RunDataLoader) -> bool:
    """True iff the loader's timeseries Parquet contains any rows of a
    source's target gauge. False for older runs whose Parquet
    predates the metric, and for runs with no Parquet at all.
    """
    ts = loader.timeseries()
    if ts is None or ts.empty:
        return False
    return bool(ts["metric"].isin(TARGET_STATE_METRICS).any())


def compute_target_health_gaps(loader: RunDataLoader) -> list[TargetGap]:
    """Return per-target down-intervals during the run window.

    Empty list when:
    - timeseries Parquet is missing or has no target-gauge rows
    - the loader has no run window
    - all observed samples within the window are state==1
    """
    if not has_target_state_data(loader):
        return []

    window = loader.time_range()
    if window is None:
        return []
    win_start, win_end = window

    ts = loader.timeseries()
    assert ts is not None  # has_target_state_data verified above

    state = _state_rows(ts).copy()
    if state.empty:
        return []

    # Convert to UTC datetimes
    state["timestamp_dt"] = pd.to_datetime(state["timestamp"], unit="ms", utc=True)

    win_start_utc = (
        win_start.astimezone(timezone.utc)
        if win_start.tzinfo
        else win_start.replace(tzinfo=timezone.utc)
    )
    win_end_utc = (
        win_end.astimezone(timezone.utc) if win_end.tzinfo else win_end.replace(tzinfo=timezone.utc)
    )

    # Restrict to [win_start, win_end]
    state = state[(state["timestamp_dt"] >= win_start_utc) & (state["timestamp_dt"] <= win_end_utc)]
    if state.empty:
        return []

    gaps: list[TargetGap] = []
    for target, group in state.groupby("node", observed=True):
        group = group.sort_values("timestamp_dt")
        target_gaps = _gaps_for_target(
            target=str(target),
            samples=list(zip(group["timestamp_dt"], group["value"], strict=False)),
            win_start=win_start_utc,
            win_end=win_end_utc,
        )
        gaps.extend(target_gaps)

    return gaps


def _gaps_for_target(
    *,
    target: str,
    samples: list[tuple[pd.Timestamp, float]],
    win_start: datetime,
    win_end: datetime,
) -> list[TargetGap]:
    """Compute merged, clamped down-intervals for one target."""
    # Find raw down-spans first: contiguous runs of state==0 samples.
    down_spans: list[tuple[datetime, datetime]] = []
    span_start: datetime | None = None
    last_down: datetime | None = None
    for ts_dt, value in samples:
        ts_native = ts_dt.to_pydatetime() if hasattr(ts_dt, "to_pydatetime") else ts_dt
        if value == 0:
            if span_start is None:
                span_start = ts_native
            last_down = ts_native
        else:
            if span_start is not None and last_down is not None:
                down_spans.append((span_start, last_down))
            span_start = None
            last_down = None
    if span_start is not None and last_down is not None:
        down_spans.append((span_start, last_down))

    if not down_spans:
        return []

    # Merge spans separated by ≤ MERGE_THRESHOLD_S.
    merged: list[tuple[datetime, datetime]] = [down_spans[0]]
    for s, e in down_spans[1:]:
        prev_s, prev_e = merged[-1]
        if (s - prev_e).total_seconds() <= MERGE_THRESHOLD_S:
            merged[-1] = (prev_s, e)
        else:
            merged.append((s, e))

    # Clamp to window and build TargetGap records.
    out: list[TargetGap] = []
    for s, e in merged:
        cs = max(s, win_start)
        ce = min(e, win_end)
        if ce <= cs:
            continue
        out.append(
            TargetGap(
                target=target,
                start=cs,
                end=ce,
                duration_s=(ce - cs).total_seconds(),
            )
        )
    return out
