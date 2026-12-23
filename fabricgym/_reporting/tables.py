"""Canonical tidy tables for declarative report chart specs.

Each builder takes a RunDataLoader and returns a long-form DataFrame (or
None when the run carries no usable data for that table). Every table
includes a ``fabric`` column so multi-run reports can concatenate
per-loader tables and group/color by fabric. Each builder is registered
as the source ``fabricgym.<slug>``; report resolution builds only the
sources a report binds, so a table no chart references is never built.

Statistics and derivations live here (in tested Python), NOT in the
report config: config entries only select columns by name.
"""

from __future__ import annotations

import pandas as pd
import structlog

from fabricgym._reporting import prepare as data_mod
from fabricgym._reporting.buffer_counters import (
    CURRENT_OCCUPANCY_COUNTER,
    SHARED_WATERMARK_COUNTER,
    WATERMARK_COUNTER,
    QueueBufferCounter,
)
from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.handles import SourceHandle, source_handle
from fabricgym._reporting.sources import Builder, SourceRegistry, SourceSpec

logger = structlog.get_logger(__name__)

TABLE_COLUMNS: dict[str, list[str]] = {
    "interface_rates": ["fabric", "timestamp_dt", "interface", "role", "rate_gbps"],
    "pfc_totals": ["fabric", "tier", "priority", "pause_frames"],
    "queue_watermarks": ["fabric", "timestamp_dt", "queue", "watermark_bytes"],
    "queue_total_watermarks": ["fabric", "timestamp_dt", "queue", "watermark_bytes"],
    "queue_occupancy": ["fabric", "timestamp_dt", "queue", "occupancy_bytes"],
    "fabric_summary": [
        "fabric",
        "mean_bandwidth_gbps",
        "max_bandwidth_gbps",
        "std_dev_gbps",
        "utilization_pct",
        "cv_pct",
        "ci_95",
        "message_sizes",
        "repetitions",
    ],
}


def build_interface_rates(loader: RunDataLoader) -> pd.DataFrame | None:
    """Long-form per-interface rates: ingress (per host-facing port, peer-
    aware labels) + uplink (pre-aggregated by the existing prepare step,
    interface='aggregate')."""
    fabric = loader.topology_name()
    frames: list[pd.DataFrame] = []
    ingress = data_mod.prepare_ingress_utilization(loader)
    if ingress is not None and not ingress.df.empty:
        df = ingress.df[["timestamp_dt", "interface", "rate_gbps"]].copy()
        df["role"] = "ingress"
        frames.append(df)
    uplink = data_mod.prepare_uplink_utilization(loader)
    if uplink is not None and not uplink.df.empty:
        df = uplink.df[["timestamp_dt", "rate_gbps"]].copy()
        df["interface"] = "aggregate"
        df["role"] = "uplink"
        frames.append(df)
    if not frames:
        logger.warning("interface_rates: no ingress or uplink telemetry")
        return None
    out = pd.concat(frames, ignore_index=True)
    # Assigned after concat so the display name (possibly disambiguated
    # post-load) wins over anything the prepare outputs might carry.
    out["fabric"] = fabric
    return out[TABLE_COLUMNS["interface_rates"]]


def build_pfc_totals(loader: RunDataLoader) -> pd.DataFrame | None:
    """PFC pause-frame totals by tier; per-priority rows when available,
    a single priority='total' row per tier otherwise."""
    pfc = data_mod.prepare_pfc_statistics(loader)
    if pfc is None:
        logger.warning("pfc_totals: no PFC telemetry")
        return None
    fabric = loader.topology_name()
    rows: list[dict] = []
    if pfc.per_priority:
        for tier, buckets in pfc.per_priority.items():
            for prio, count in buckets.items():
                rows.append(
                    {"fabric": fabric, "tier": tier, "priority": str(prio), "pause_frames": count}
                )
    else:
        for tier, count in zip(pfc.tiers, pfc.pause_frames, strict=True):
            rows.append(
                {"fabric": fabric, "tier": tier, "priority": "total", "pause_frames": count}
            )
    if not rows:
        return None
    return pd.DataFrame(rows, columns=TABLE_COLUMNS["pfc_totals"])


def _queue_buffer_table(
    loader: RunDataLoader, counter: QueueBufferCounter, slug: str, value_column: str
) -> pd.DataFrame | None:
    """One buffer counter's per-queue series as table ``slug`` (noise floor
    already applied by the underlying prepare step)."""
    occ = data_mod.prepare_buffer_occupancy(loader, counter)
    if occ is None or occ.df.empty:
        logger.info(f"{slug}: no {counter.label} telemetry above the noise floor")
        return None
    df = occ.df.rename(columns={"bytes": value_column})
    df["queue"] = df["queue"].astype(str)
    df["fabric"] = loader.topology_name()
    return df[TABLE_COLUMNS[slug]]


def build_queue_watermarks(loader: RunDataLoader) -> pd.DataFrame | None:
    """Per-queue shared-buffer watermark series."""
    return _queue_buffer_table(
        loader, SHARED_WATERMARK_COUNTER, "queue_watermarks", "watermark_bytes"
    )


def build_queue_total_watermarks(loader: RunDataLoader) -> pd.DataFrame | None:
    """Per-queue whole-queue watermark series (reserved plus shared buffer)."""
    return _queue_buffer_table(
        loader, WATERMARK_COUNTER, "queue_total_watermarks", "watermark_bytes"
    )


def build_queue_occupancy(loader: RunDataLoader) -> pd.DataFrame | None:
    """Per-queue current-occupancy series, sampled at each poll."""
    return _queue_buffer_table(
        loader, CURRENT_OCCUPANCY_COUNTER, "queue_occupancy", "occupancy_bytes"
    )


def build_fabric_summary(loader: RunDataLoader) -> pd.DataFrame | None:
    """One aggregate row per fabric (4.1.5 grain)."""
    summary = data_mod.prepare_summary_table([loader])
    if summary is None or not summary.rows:
        logger.warning("fabric_summary: no summary rows")
        return None
    df = pd.DataFrame(summary.rows).rename(columns={"fabric_name": "fabric"})
    # The display name may have been disambiguated post-load.
    df["fabric"] = loader.topology_name()
    return df[TABLE_COLUMNS["fabric_summary"]]


_BUILDERS: dict[str, Builder] = {
    "interface_rates": build_interface_rates,
    "pfc_totals": build_pfc_totals,
    "queue_watermarks": build_queue_watermarks,
    "queue_total_watermarks": build_queue_total_watermarks,
    "queue_occupancy": build_queue_occupancy,
    "fabric_summary": build_fabric_summary,
}

# One SourceSpec per core canonical table, named "fabricgym.<slug>" so a
# report or an installed plugin can address it unambiguously alongside
# sources published by other namespaces. Every core table is registered:
# the registry holds exactly what a run yields without a provider.
default_source_registry = SourceRegistry()
"""The process-wide ``SourceRegistry`` ``generate()`` and ``check()`` read by default.

Holds the core ``fabricgym.*`` sources, plus the ones installed packages
publish through the ``fabricgym.sources`` entry-point group. A test that wants
only its own sources builds a fresh ``SourceRegistry`` and passes it as
``source_registry=`` instead, because any other installed plugin's sources
are in this one.

Since: v1.0.0
"""
for _slug, _builder in _BUILDERS.items():
    default_source_registry.register(
        SourceSpec(
            name=f"fabricgym.{_slug}",
            builder=_builder,
            grain="run",
        )
    )
del _slug, _builder

# Handles for the core sources: what a report author writes instead of a
# bare name. Their columns are the builders' own TABLE_COLUMNS lists, so a
# handle cannot drift from what its builder emits; `test_core_source_handles.py`
# checks every builder still shapes its frame with that list. Deliberately not
# a `SourceSpec.schema`: a schema is validated at render time, and these
# builders' dtypes legitimately vary between runs.
INTERFACE_RATES = source_handle("fabricgym.interface_rates", TABLE_COLUMNS["interface_rates"])
"""Handle for the core per-interface rate telemetry source.

Since: v1.0.0
"""
PFC_TOTALS = source_handle(
    "fabricgym.pfc_totals", TABLE_COLUMNS["pfc_totals"], empty="No PFC pause frame data available."
)
"""Handle for the core PFC pause-frame totals source.

Since: v1.0.0
"""
QUEUE_WATERMARKS = source_handle(
    "fabricgym.queue_watermarks",
    TABLE_COLUMNS["queue_watermarks"],
    empty="No per-queue buffer occupancy data available.",
)
"""Handle for the core shared-buffer queue-watermark source
(``SAI_QUEUE_STAT_SHARED_WATERMARK_BYTES``): each queue's peak shared-buffer
use per poll window, the maximum across ports.

Since: v1.0.0
"""
QUEUE_TOTAL_WATERMARKS = source_handle(
    "fabricgym.queue_total_watermarks",
    TABLE_COLUMNS["queue_total_watermarks"],
    empty="No per-queue watermark data available.",
)
"""Handle for the core whole-queue watermark source
(``SAI_QUEUE_STAT_WATERMARK_BYTES``): each queue's peak use of reserved plus
shared buffer per poll window, the maximum across ports. Some switches expose
this but not the shared-buffer watermark of [QUEUE_WATERMARKS][].

Since: v1.0.0
"""
QUEUE_OCCUPANCY = source_handle(
    "fabricgym.queue_occupancy",
    TABLE_COLUMNS["queue_occupancy"],
    empty="No per-queue current occupancy data available.",
)
"""Handle for the core current queue-occupancy source
(``SAI_QUEUE_STAT_CURR_OCCUPANCY_BYTES``): each queue's buffer use at the
moment of each poll, the maximum across ports. A snapshot, not a peak, so a
burst between polls does not show.

Since: v1.0.0
"""
CORE_SOURCE_HANDLES: tuple[SourceHandle, ...] = (
    INTERFACE_RATES,
    PFC_TOTALS,
    QUEUE_WATERMARKS,
    QUEUE_TOTAL_WATERMARKS,
    QUEUE_OCCUPANCY,
)
