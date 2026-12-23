"""Per-queue buffer counters and the requirements that judge them.

Switches differ in which per-queue buffer counters they expose, so a report
section has one chart per counter and decides per run what each one says. A
run with none of them is one gap for the whole section; a counter the switch
lacks, beside one it has, is a stated result rather than a gap.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from fabricgym._reporting.authoring import finding, refuse, requirement
from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.requirements import Requirement

# Watermark counters that read below this many bytes for the entire run are
# treated as "never active" and dropped from the plot. SONiC's queue-11
# control/multicast queue carries ~254 bytes of LLDP/BGP traffic on idle
# physical switches; we don't want it competing for chart space against the
# data-plane queues that actually carry workload traffic.
BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES = 4096


@dataclass(frozen=True)
class QueueBufferCounter:
    """One SAI per-queue buffer counter as it lands in the parquet.

    Platforms differ in which of these they populate, so the collector keeps
    each as its own metric and the report decides what to chart.

    Since: v1.0.0
    """

    metric: str
    """The ``fabricgym_queue_*`` metric name in ``timeseries.parquet``."""
    label: str
    """How a reader is told about it, e.g. "shared-buffer watermark"."""
    is_peak: bool
    """True for a watermark (the worst occupancy since the last read);
    False for a gauge sampled at each poll, which can miss bursts."""


SHARED_WATERMARK_COUNTER = QueueBufferCounter(
    "fabricgym_queue_shared_watermark_bytes", "shared-buffer watermark", is_peak=True
)
"""``SAI_QUEUE_STAT_SHARED_WATERMARK_BYTES``: peak shared-buffer use.

Since: v1.0.0
"""
WATERMARK_COUNTER = QueueBufferCounter(
    "fabricgym_queue_watermark_bytes", "whole-queue watermark", is_peak=True
)
"""``SAI_QUEUE_STAT_WATERMARK_BYTES``: peak whole-queue use (reserved plus shared).

Since: v1.0.0
"""
CURRENT_OCCUPANCY_COUNTER = QueueBufferCounter(
    "fabricgym_queue_current_occupancy_bytes", "current occupancy", is_peak=False
)
"""``SAI_QUEUE_STAT_CURR_OCCUPANCY_BYTES``: whole-queue use at the poll.

Since: v1.0.0
"""
BUFFER_COUNTERS: tuple[QueueBufferCounter, ...] = (
    SHARED_WATERMARK_COUNTER,
    WATERMARK_COUNTER,
    CURRENT_OCCUPANCY_COUNTER,
)
"""Every per-queue buffer counter, in the order a report charts them.

Since: v1.0.0
"""


def _queue_counter_rows(loader: RunDataLoader, metric: str) -> pd.DataFrame | None:
    """The run's queue-labelled rows of ``metric``, or None when it has none."""
    ts = loader.timeseries()
    if ts is None or ts.empty or "queue" not in ts.columns:
        return None
    df = ts[(ts["metric"] == metric) & ts["queue"].notna() & (ts["queue"] != "")]
    return None if df.empty else df


def queue_counter_peak(loader: RunDataLoader, metric: str) -> float | None:
    """Highest queue-labelled sample of ``metric`` in the run, or None when absent.

    Lets callers distinguish "the switch doesn't expose this counter, or
    the per-queue subscribe isn't wired in" (None) from "telemetry is
    present but every queue stayed below the noise floor" (a small float);
    the latter is a congestion-free finding, not missing data.
    """
    df = _queue_counter_rows(loader, metric)
    return None if df is None else float(df["value"].max())


PFC_METRIC_PATTERNS: tuple[str, ...] = (
    "in_mac_pause_frames",
    "out_mac_pause_frames",
    "priority_pause",
    "pfc_frames",
    # Per-priority PFC counters from physical SONiC subscribe mode (renamed
    # from SAI counters by gnmic event-processors). The OpenConfig-style
    # _mac_pause_frames recording rules are also populated from these;
    # including the raw names covers a recording rule that has not run yet.
    "fabricgym_pfc_",
)
"""Substrings that mark a timeseries metric as a PFC / pause-frame counter."""


def _has_pfc_telemetry(loader: RunDataLoader) -> bool:
    ts = loader.timeseries()
    if ts is None or ts.empty or "metric" not in ts.columns:
        return False
    metrics = ts["metric"].astype(str)
    return any(metrics.str.contains(p, case=False, regex=False).any() for p in PFC_METRIC_PATTERNS)


def has_diagnostic_telemetry(loader: RunDataLoader) -> bool:
    """Whether the run recorded the switch telemetry a lossless run is diagnosed by.

    True when the run's timeseries holds any PFC / pause-frame counter or any
    per-queue buffer counter. A report uses it to tell a lossless run that
    was recorded without them, which is a finding about how it was recorded,
    not a reason to withhold the report.

    Args:
        loader: The run's data loader (``run.loader`` inside a requirement).

    Since: v1.0.0
    """
    if any(queue_counter_peak(loader, c.metric) is not None for c in BUFFER_COUNTERS):
        return True
    return _has_pfc_telemetry(loader)


@requirement("the run carries per-queue buffer telemetry")
def has_queue_buffer_telemetry(run):
    """At least one per-queue buffer counter has samples in the run.

    Refuses with "No per-queue buffer occupancy data available." when none
    does. Put it in a section's ``requires`` so the whole section is one gap,
    and judge each chart with [buffer_counter_status][].

    Args:
        run: The run being judged.

    Since: v1.0.0
    """
    if all(queue_counter_peak(run.loader, c.metric) is None for c in BUFFER_COUNTERS):
        return refuse("No per-queue buffer occupancy data available.")


def _join(labels: list[str]) -> str:
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]


def buffer_counter_status(counter: QueueBufferCounter) -> Requirement:
    """The requirement that decides what ``counter``'s chart says for a run.

    A run passes when some queue's value rose above the congestion noise
    floor, so the chart is drawn. Otherwise the requirement returns a finding:
    that the switch doesn't expose the counter (when another counter is
    present), or that no queue rose above the noise floor.

    Args:
        counter: The counter the chart plots, one of ``BUFFER_COUNTERS``.

    Returns:
        An unplaced run requirement; put it in the chart's ``requires``.

    Since: v1.0.0
    """

    @requirement(f"some queue's {counter.label} crossed the congestion noise floor")
    def check(run):
        peak = queue_counter_peak(run.loader, counter.metric)
        if peak is None:
            present = [
                c.label
                for c in BUFFER_COUNTERS
                if c is not counter and queue_counter_peak(run.loader, c.metric) is not None
            ]
            # With nothing present, the section's own requirement is the gap.
            if present:
                return finding(
                    f"This switch does not expose the {counter.label} counter; "
                    f"buffer occupancy is charted from its {_join(present)} instead."
                )
            return None
        if peak >= BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES:
            return None
        if counter.is_peak:
            return finding(
                f"Queue telemetry present: no queue's {counter.label} exceeded the "
                f"{BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES} B noise floor during the run (peak "
                f"observed: {peak:.0f} B). The fabric ran with full buffer headroom."
            )
        return finding(
            f"Queue telemetry present: no queue's sampled {counter.label} exceeded the "
            f"{BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES} B noise floor (highest sample: {peak:.0f} B). "
            "Samples are taken at each poll, so a burst between polls does not show."
        )

    return check
