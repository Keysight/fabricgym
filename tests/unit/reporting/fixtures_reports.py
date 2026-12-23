"""The ``Report`` values the ``generate()`` and sidecar tests render.

Held in their own module rather than in either test file because both
import the same definitions: a report is a value, and the point of these
tests is that one held value renders the same way whoever asks. Every
report here binds only core's telemetry sources through their handles
(``INTERFACE_RATES``, ``PFC_TOTALS``, ``QUEUE_WATERMARKS``), so
``generate()`` can be called with no registry arguments at all -- which is
how a caller will call it -- and nothing here depends on a collective or
on any plugin being installed.

The fixture runs in ``conftest.py`` carry interface telemetry by default,
so the headline chart draws for any of them; their PFC counters decide the
one criterion.
"""

from __future__ import annotations

import contextlib
import dataclasses

from fabricgym._domain.visualization import (
    CdfSpec,
    ExpandableTableSpec,
    LineSpec,
    TableColumnSpec,
)
from fabricgym._reporting.criteria import AtMost, Criterion, FromSource
from fabricgym._reporting.report import Chart, Report, Section, WorkloadSlot
from fabricgym._reporting.requirements import (
    Outcome,
    custom,
    source_available,
    sweep_varies,
)
from fabricgym._reporting.tables import (
    INTERFACE_RATES,
    PFC_TOTALS,
    QUEUE_OCCUPANCY,
    QUEUE_TOTAL_WATERMARKS,
    QUEUE_WATERMARKS,
)


def bandwidth_chart(
    *,
    id: str = "eff-bw",
    heading: str = "Ingress Rate",
    y: str = INTERFACE_RATES.rate_gbps,
    where: dict | None = None,
) -> Chart:
    """The one chart most of these reports carry: host-facing ingress rate
    over the run, one trace per fabric.

    Filtered to ``role == "ingress"`` unless ``where`` says otherwise, so a
    single-tier fabric (no uplinks) and a multi-tier one draw the same
    two-point series from the fixture telemetry.
    """
    return Chart(
        id=id,
        chart=LineSpec(
            title=heading,
            source=INTERFACE_RATES,
            x=INTERFACE_RATES.timestamp_dt,
            y=y,
            color_by="fabric",
            where=where if where is not None else {"role": "ingress"},
        ),
        what="Host-facing ingress rate over the run.",
        why="A fabric that cannot fill its links is the finding.",
    )


def no_pause_criterion() -> Criterion:
    """The fixtures' one criterion: no PFC pause frame was recorded.

    Fails on a run whose counters recorded pauses, holds on one whose
    counters read zero, and is unevaluable on one that recorded no PFC
    counter at all.
    """
    return Criterion(
        id="no-pause",
        statement="No PFC pause frames occurred",
        value=FromSource(source=PFC_TOTALS, column=PFC_TOTALS.pause_frames, agg="sum"),
        bound=AtMost(0.0),
    )


def quiet_buffers_finding():
    """The ported buffer-occupancy predicate, as a ``"run"``-kind requirement.

    ``build_queue_watermarks`` returns ``None`` precisely when no queue
    crossed the noise floor, so the predicate reads the unfiltered peak off
    raw telemetry rather than the built source. The wording is
    the replaced report's verbatim, because that string is what
    the ported report renders in the chart's place.
    """
    from fabricgym._reporting.buffer_counters import BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES
    from fabricgym._reporting.prepare import queue_watermark_peak

    def check(loader) -> Outcome:
        peak = queue_watermark_peak(loader)
        if peak is None or peak >= BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES:
            return Outcome("satisfied")
        return Outcome(
            "finding",
            "Queue telemetry present: no queue watermark exceeded the "
            f"{BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES} B noise floor during the "
            f"run (peak observed: {peak:.0f} B). The fabric ran with full "
            "buffer headroom.",
        )

    return custom(
        "no queue crossed the congestion noise floor",
        check,
        scope="chart",
        unknown="satisfied",
        kind="run",
    )


MINIMAL_REPORT = Report(
    id="test.minimal",
    title="Minimal Report",
    prose=("This report states one thing: ingress rate over the run, over every fabric compared."),
    sections=[
        Section(
            key="performance",
            title="Primary Performance Trends",
            per_fabric=False,
            charts=[bandwidth_chart()],
        )
    ],
)
"""One section, one chart, no criteria -- the empty-criteria case too."""

SWEEP_REQUIRING_REPORT = Report(
    id="test.sweep",
    title="Sweep Report",
    sections=[
        Section(
            key="performance",
            title="Primary Performance Trends",
            per_fabric=False,
            charts=[bandwidth_chart()],
        )
    ],
    requires=[sweep_varies("message_size_mb", scope="report", unknown="unmet")],
)
"""Refuses in ``check()``'s manifest-only phase: elements and criteria empty."""

LATE_REFUSAL_REPORT = Report(
    id="test.late-refusal",
    title="Late Refusal Report",
    sections=[
        Section(
            key="performance",
            title="Primary Performance Trends",
            per_fabric=False,
            charts=[bandwidth_chart()],
        )
    ],
    requires=[source_available(QUEUE_WATERMARKS, scope="report", unknown="unmet")],
    criteria=[no_pause_criterion()],
)
"""Refuses on a report-scoped requirement that needed a built frame, so
``check()`` had already classified elements and evaluated criteria -- the
second, populated refusal shape."""

BUFFER_REPORT = Report(
    id="test.buffers",
    title="Buffer Occupancy Report",
    sections=[
        Section(
            key="buffers",
            title="Buffer Occupancy Analysis",
            per_fabric=True,
            collapsible=True,
            charts=[
                Chart(
                    id="watermark",
                    chart=CdfSpec(
                        title="Buffer Occupancy (Queue Watermark)",
                        source=QUEUE_WATERMARKS,
                        columns=["watermark_bytes"],
                        x_axis="watermark_bytes",
                    ),
                    requires=[quiet_buffers_finding()],
                )
            ],
        )
    ],
)
"""The finding case: availability is unmet *because* the best outcome held."""

PAUSE_REPORT = Report(
    id="test.pause",
    title="Pause Frame Report",
    sections=[
        Section(
            key="health",
            title="Fabric Health Diagnostics",
            per_fabric=False,
            charts=[bandwidth_chart()],
        )
    ],
    criteria=[no_pause_criterion()],
)
"""One criterion over a congestion counter: fails when a run recorded
pause frames, unevaluable when nothing recorded the counter at all."""

DEGRADED_REPORT = Report(
    id="test.degraded",
    title="Fully Degraded Report",
    sections=[
        Section(
            key="performance",
            title="Primary Performance Trends",
            per_fabric=False,
            charts=[
                Chart(
                    id="nowhere",
                    chart=LineSpec(
                        title="Ingress Rate",
                        source="nobody.provides.this",
                        x="timestamp_dt",
                        y="rate_gbps",
                    ),
                    placeholder="Ingress rate data not available.",
                )
            ],
        )
    ],
)
"""Every element degrades: no figure is built at all."""

MISSING_COLUMN_REPORT = Report(
    id="test.missing-column",
    title="Missing Column Report",
    sections=[
        Section(
            key="performance",
            title="Primary Performance Trends",
            per_fabric=False,
            charts=[bandwidth_chart(y="frames_retransmitted_total")],
        )
    ],
)
"""The chart's source is available but does not carry the column it reads,
so the more diagnostic missing-column reason must outrank the bland
placeholder in the rendered slot."""

EMPTY_FILTER_REPORT = Report(
    id="test.empty-filter",
    title="Empty Filter Report",
    sections=[
        Section(
            key="performance",
            title="Primary Performance Trends",
            per_fabric=False,
            charts=[bandwidth_chart(where={"fabric": "a-fabric-no-run-has"})],
        )
    ],
)
"""Availability and columns both hold, so ``check()`` says render -- and
then the ``where`` filter leaves the figure with no traces."""

WORKLOAD_SLOT_REPORT = Report(
    id="test.slot",
    title="Workload Slot Report",
    sections=[
        WorkloadSlot(
            key="workload",
            title="Workload Diagnostics",
            placeholder="No workload diagnostics available.",
        )
    ],
)
"""A slot whose charts are resolved from the runs' own workload plugin."""

DUPLICATE_ID_REPORT = Report(
    id="test.duplicate",
    title="Duplicate Id Report",
    sections=[
        Section(
            key="performance",
            title="Primary Performance Trends",
            per_fabric=False,
            charts=[bandwidth_chart(), bandwidth_chart(heading="Again")],
        )
    ],
)
"""Two charts share one id: an authoring conflict, not a data gap."""


def pause_table(
    *,
    id: str = "pause_table",
    row_key_column: str = "tier",
) -> Chart:
    """An expandable table: one row per switch tier, its pauses as the detail.

    Deliberately binds through ``source_key=`` rather than ``source=``: a
    bare canonical-table slug, resolved through the legacy path. If that
    stopped working, an expandable table would fail and nothing else would
    have noticed.
    """
    return Chart(
        id=id,
        placeholder="No PFC pause frame data available.",
        chart=ExpandableTableSpec(
            title="PFC Pause Frames per Tier",
            source_key="pfc_totals",
            row_key_column=row_key_column,
            detail_filter_column="tier",
            columns=[
                TableColumnSpec(col="tier", label="Tier"),
                TableColumnSpec(col="priority", label="Priority"),
                TableColumnSpec(col="pause_frames", label="Pause Frames", format=".0f"),
            ],
            detail=CdfSpec(
                title="Pause Frame Distribution",
                source_key="pfc_totals",
                columns=["pause_frames"],
                x_axis="Pause frames",
            ),
        ),
        what="PFC pause frames recorded at each switch tier.",
        why="Pauses concentrated at one tier locate the congestion.",
    )


def expandable_report(*, per_fabric: bool = False, row_key_column: str = "tier"):
    """A report whose one chart is the expandable table."""
    return Report(
        id="test.expandable",
        title="Pause Frame Report",
        sections=[
            Section(
                key="consistency",
                title="Fabric Health Diagnostics",
                per_fabric=per_fabric,
                charts=[pause_table(row_key_column=row_key_column)],
            )
        ],
    )


def _counter_chart(id: str, handle, value_column: str, counter, title: str) -> Chart:
    from fabricgym._reporting.buffer_counters import buffer_counter_status

    return Chart(
        id=id,
        chart=LineSpec(
            title=title,
            source=handle,
            x=handle.timestamp_dt,
            y=getattr(handle, value_column),
            color_by=handle.queue,
        ),
        requires=[buffer_counter_status(counter)],
        what=f"Per-queue {title.lower()} over the run.",
        why="How close a queue came to dropping or pausing.",
    )


def buffer_counters_report() -> Report:
    """One per-fabric section charting each queue buffer counter a run has.

    Built from the public buffer-counter vocabulary alone: the section
    applies to a run with any queue buffer telemetry, and each chart says
    whether the switch exposes its counter, so a missing counter is a
    finding rather than a gap while some other counter is there.
    """
    from fabricgym._reporting.buffer_counters import (
        CURRENT_OCCUPANCY_COUNTER,
        SHARED_WATERMARK_COUNTER,
        WATERMARK_COUNTER,
        has_queue_buffer_telemetry,
    )

    return Report(
        id="test.buffer-counters",
        title="Buffer Counter Report",
        sections=[
            Section(
                key="buffer_occupancy",
                title="Buffer Occupancy Analysis",
                collapsible=True,
                requires=[dataclasses.replace(has_queue_buffer_telemetry, scope="per_run")],
                charts=[
                    _counter_chart(
                        "buffer_watermarks",
                        QUEUE_WATERMARKS,
                        "watermark_bytes",
                        SHARED_WATERMARK_COUNTER,
                        "Shared Watermark",
                    ),
                    _counter_chart(
                        "buffer_total_watermarks",
                        QUEUE_TOTAL_WATERMARKS,
                        "watermark_bytes",
                        WATERMARK_COUNTER,
                        "Queue Watermark",
                    ),
                    _counter_chart(
                        "buffer_current_occupancy",
                        QUEUE_OCCUPANCY,
                        "occupancy_bytes",
                        CURRENT_OCCUPANCY_COUNTER,
                        "Current Occupancy",
                    ),
                ],
            )
        ],
    )


def _requires_a_sweep():
    """Refuses a run whose manifest records anything but a sweep."""
    from fabricgym._reporting.authoring import refuse, requirement

    @requirement("the run is a sweep")
    def is_sweep(run):
        kind = run.manifest.get("metrics.type")
        if kind == "sweep":
            return None
        return refuse(f"metrics.type is {kind!r}: this run is not a sweep")

    return is_sweep


def fabric_report() -> Report:
    """A small whole report over the telemetry sources, for the CLI.

    The CLI addresses a report by id, so tests register this one (see
    `registered`) and drive `results generate`, `check` and `explain`
    through it: one report-scoped requirement, one criterion, and a
    per-fabric section guarded by a section-scoped any-run requirement.
    """
    from fabricgym._domain.visualization import BarSpec
    from fabricgym._reporting.authoring import any_run, requires_tiers

    return Report(
        id="test.fabric",
        title="Fabric Telemetry",
        requires=[_requires_a_sweep()],
        criteria=[no_pause_criterion()],
        sections=[
            Section(
                key="performance",
                title="Primary Performance Trends",
                per_fabric=False,
                charts=[bandwidth_chart()],
            ),
            Section(
                key="fabric_health",
                title="Fabric Health Diagnostics",
                requires=[any_run(requires_tiers(2))],
                charts=[
                    Chart(
                        id="pfc_statistics",
                        chart=BarSpec(
                            title="PFC Pause Frames by Tier",
                            source=PFC_TOTALS,
                            x=PFC_TOTALS.tier,
                            y=PFC_TOTALS.pause_frames,
                        ),
                        what="PFC pause frames received at each switch tier.",
                        why="Pauses concentrated at one tier locate the congestion.",
                    )
                ],
            ),
            buffer_counters_report().sections[0],
        ],
    )


@contextlib.contextmanager
def registered(*reports: Report):
    """Register ``reports`` in the process-wide registry for the block.

    What lets a CLI test address a fixture report by id; the registry has
    no ``unregister``, so the ids are popped from its map afterwards.
    """
    from fabricgym._reporting.report import default_report_registry

    for report in reports:
        default_report_registry.register(report)
    try:
        yield
    finally:
        for report in reports:
            default_report_registry._reports.pop(report.id, None)
