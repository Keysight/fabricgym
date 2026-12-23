"""Report definitions: the vocabulary for authoring and running a report.

Canonical import style: ``from fabricgym import reporting``.

Three kinds of name live here. **Report authoring** (``Report``,
``Section``, ``Chart``, ``WorkloadSlot``, ``column``, ``highlight``, the chart vocabulary
``Chart.chart`` is drawn from, ``@requirement`` with ``ok``/``refuse``/``finding``,
``any_run``, the requirement factories, the core source handles and ``role``,
and ``Criterion`` with its comparisons) builds a report as a value.
**Provider authoring** (``SourceSpec``, ``RoleSpec``, ``RoleBinding``,
``Need``, ``Column``, ``TableSchema``, ``RunDataLoader``, ``read_artifact``)
is what an installed plugin uses to publish the tables and roles a report
binds to. **Running** (``StoredRun``, ``check``, ``generate``) turns the two into
a document.

Reports, roles and sources are published through the ``fabricgym.reports``,
``fabricgym.roles`` and ``fabricgym.sources`` entry-point groups.
``load_report(id)`` is how a caller gets from a report id to a ``Report``
without naming a module, and ``report_ids()`` lists what an installation has.
Explicit discovery is not on this surface because nothing here needs it:
both of those discover first, and so do ``check()`` and ``generate()``, so a
caller holding a ``Report`` never has to remember to.

The chart specs are re-exported from ``fabricgym.workloads``, not moved:
one name, two subjects, one definition. A workload plugin declares them to
describe its own diagnostics, and a report author declares them to fill a
``Chart`` -- and an author who had to reach into a subject named for
workloads to find ``CdfSpec`` would have no reason to look there.
"""

from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_VIZ = "fabricgym._domain.visualization"

_EXPORTS: ExportMap = {
    "BUFFER_COUNTERS": "fabricgym._reporting.buffer_counters",
    "CURRENT_OCCUPANCY_COUNTER": "fabricgym._reporting.buffer_counters",
    "QueueBufferCounter": "fabricgym._reporting.buffer_counters",
    "SHARED_WATERMARK_COUNTER": "fabricgym._reporting.buffer_counters",
    "WATERMARK_COUNTER": "fabricgym._reporting.buffer_counters",
    "buffer_counter_status": "fabricgym._reporting.buffer_counters",
    "has_diagnostic_telemetry": "fabricgym._reporting.buffer_counters",
    "has_queue_buffer_telemetry": "fabricgym._reporting.buffer_counters",
    "Above": "fabricgym._reporting.criteria",
    "Aggregate": "fabricgym._reporting.criteria",
    "AtLeast": "fabricgym._reporting.criteria",
    "AtMost": "fabricgym._reporting.criteria",
    "BarSpec": _VIZ,
    "Below": "fabricgym._reporting.criteria",
    "CdfSpec": _VIZ,
    "Chart": "fabricgym._reporting.report",
    "ChartSpec": _VIZ,
    "Column": "fabricgym._reporting.schema",
    "ColumnRef": "fabricgym._reporting.handles",
    "Comparison": "fabricgym._reporting.criteria",
    "Compatibility": "fabricgym._reporting.resolve",
    "ConflictingEmptyTextError": "fabricgym._reporting.handles",
    "Criterion": "fabricgym._reporting.criteria",
    "Equals": "fabricgym._reporting.criteria",
    "ExpandableTableSpec": _VIZ,
    "FromRole": "fabricgym._reporting.criteria",
    "FromSource": "fabricgym._reporting.criteria",
    "GenerateResult": "fabricgym._reporting.generate",
    "GroupedBarSpec": _VIZ,
    "HeatmapSpec": _VIZ,
    "HighlightSpec": _VIZ,
    "INTERFACE_RATES": "fabricgym._reporting.tables",
    "LEAF_SPINE_BYTES": "fabricgym._reporting.leaf_spine",
    "LineSpec": _VIZ,
    "ManifestView": "fabricgym._reporting.authoring",
    "Need": "fabricgym._reporting.sources",
    "Outcome": "fabricgym._reporting.requirements",
    "PFC_TOTALS": "fabricgym._reporting.tables",
    "Panel": "fabricgym._domain.panels",
    "PanelOutcome": "fabricgym._reporting.panels",
    "PanelRegistry": "fabricgym._reporting.panels",
    "PlacementConflictError": "fabricgym._reporting.report",
    "ProbeCache": "fabricgym._reporting.panels",
    "QUEUE_OCCUPANCY": "fabricgym._reporting.tables",
    "QUEUE_TOTAL_WATERMARKS": "fabricgym._reporting.tables",
    "QUEUE_WATERMARKS": "fabricgym._reporting.tables",
    "Report": "fabricgym._reporting.report",
    "ReportRefused": "fabricgym._reporting.generate",
    "Requirement": "fabricgym._reporting.requirements",
    "Requires": "fabricgym._domain.panels",
    "RoleBinding": "fabricgym._reporting.roles",
    "RoleHandle": "fabricgym._reporting.handles",
    "RoleSpec": "fabricgym._reporting.roles",
    "RunDataLoader": "fabricgym._reporting.data.loaders",
    "RunProbe": "fabricgym._reporting.panels",
    "RunView": "fabricgym._reporting.authoring",
    "Slot": "fabricgym._reporting.slots",
    "StoredRun": "fabricgym._reporting.resolve",
    "ScatterSpec": _VIZ,
    "Section": "fabricgym._reporting.report",
    "SourceHandle": "fabricgym._reporting.handles",
    "SourceSpec": "fabricgym._reporting.sources",
    "TableColumnSpec": _VIZ,
    "TableSchema": "fabricgym._reporting.schema",
    "TableSpec": _VIZ,
    "ThresholdBandSpec": _VIZ,
    "ThresholdStylingSpec": _VIZ,
    "UnknownReportError": "fabricgym._reporting.discovery",
    "UnplacedRequirementError": "fabricgym._reporting.requirements",
    "WorkloadSlot": "fabricgym._reporting.report",
    "any_run": "fabricgym._reporting.authoring",
    "bucket_seconds": "fabricgym._reporting.panels",
    "check": "fabricgym._reporting.resolve",
    "check_panel": "fabricgym._reporting.panels",
    "column": "fabricgym._reporting.report",
    "columns_present": "fabricgym._reporting.requirements",
    "compare_frame": "fabricgym._reporting.panels",
    "custom": "fabricgym._reporting.requirements",
    "discover_panels": "fabricgym._reporting.panels",
    "discover_reports": "fabricgym._reporting.discovery",
    "eligible": "fabricgym._reporting.panels",
    "finding": "fabricgym._reporting.authoring",
    "format_msg_size": "fabricgym._reporting.render.core.formatting",
    "generate": "fabricgym._reporting.generate",
    "highlight": "fabricgym._reporting.report",
    "load_report": "fabricgym._reporting.discovery",
    "ok": "fabricgym._reporting.authoring",
    "read_artifact": "fabricgym._reporting.data.io",
    "refuse": "fabricgym._reporting.authoring",
    "report_ids": "fabricgym._reporting.discovery",
    "requirement": "fabricgym._reporting.authoring",
    "requires_tiers": "fabricgym._reporting.authoring",
    "role": "fabricgym._reporting.handles",
    "run_panel": "fabricgym._reporting.panels",
    "schema_conforms": "fabricgym._reporting.requirements",
    "shared_workload": "fabricgym._reporting.requirements",
    "source_available": "fabricgym._reporting.requirements",
    "source_handle": "fabricgym._reporting.handles",
    "sweep_varies": "fabricgym._reporting.requirements",
    "tabs_for": "fabricgym._reporting.panels",
    "topology_tiers": "fabricgym._reporting.requirements",
    "ChartRenderError": "fabricgym._reporting.render.chart_renderer",
    "render_chart": "fabricgym._reporting.render.chart_renderer",
    "FABRICGYM_TEMPLATE": "fabricgym._reporting.render.core.themes",
    "FABRICGYM_DARK_TEMPLATE": "fabricgym._reporting.render.core.themes",
    "QUALITATIVE_PALETTE": "fabricgym._reporting.render.core.themes",
    "DARK_QUALITATIVE_PALETTE": "fabricgym._reporting.render.core.themes",
    "DARK_SURFACE": "fabricgym._reporting.render.core.themes",
    "applies": "fabricgym._reporting.resolve",
    "ReportRegistry": "fabricgym._reporting.report",
    "RenderedReport": "fabricgym._reporting.rendered",
    "rendered_reports": "fabricgym._reporting.rendered",
    "run_reports_dir": "fabricgym._reporting.rendered",
    "RoleRegistry": "fabricgym._reporting.roles",
    "SourceRegistry": "fabricgym._reporting.sources",
    "default_role_registry": "fabricgym._reporting.roles",
    "default_source_registry": "fabricgym._reporting.tables",
}
__all__ = sorted(_EXPORTS)
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)

if TYPE_CHECKING:  # static visibility for mypy/IDEs
    from fabricgym._domain.panels import (
        Panel,  # noqa: F401
        Requires,  # noqa: F401
    )
    from fabricgym._domain.visualization import (
        BarSpec,  # noqa: F401
        CdfSpec,  # noqa: F401
        ChartSpec,  # noqa: F401
        ExpandableTableSpec,  # noqa: F401
        GroupedBarSpec,  # noqa: F401
        HeatmapSpec,  # noqa: F401
        HighlightSpec,  # noqa: F401
        LineSpec,  # noqa: F401
        ScatterSpec,  # noqa: F401
        TableColumnSpec,  # noqa: F401
        TableSpec,  # noqa: F401
        ThresholdBandSpec,  # noqa: F401
        ThresholdStylingSpec,  # noqa: F401
    )
    from fabricgym._reporting.authoring import (
        ManifestView,  # noqa: F401
        RunView,  # noqa: F401
        any_run,  # noqa: F401
        finding,  # noqa: F401
        ok,  # noqa: F401
        refuse,  # noqa: F401
        requirement,  # noqa: F401
        requires_tiers,  # noqa: F401
    )
    from fabricgym._reporting.buffer_counters import (
        BUFFER_COUNTERS,  # noqa: F401
        CURRENT_OCCUPANCY_COUNTER,  # noqa: F401
        SHARED_WATERMARK_COUNTER,  # noqa: F401
        WATERMARK_COUNTER,  # noqa: F401
        QueueBufferCounter,  # noqa: F401
        buffer_counter_status,  # noqa: F401
        has_diagnostic_telemetry,  # noqa: F401
        has_queue_buffer_telemetry,  # noqa: F401
    )
    from fabricgym._reporting.criteria import (
        Above,  # noqa: F401
        Aggregate,  # noqa: F401
        AtLeast,  # noqa: F401
        AtMost,  # noqa: F401
        Below,  # noqa: F401
        Comparison,  # noqa: F401
        Criterion,  # noqa: F401
        Equals,  # noqa: F401
        FromRole,  # noqa: F401
        FromSource,  # noqa: F401
    )
    from fabricgym._reporting.data.io import (
        read_artifact,  # noqa: F401
    )
    from fabricgym._reporting.data.loaders import (
        RunDataLoader,  # noqa: F401
    )
    from fabricgym._reporting.discovery import (
        UnknownReportError,  # noqa: F401
        discover_reports,  # noqa: F401
        load_report,  # noqa: F401
        report_ids,  # noqa: F401
    )
    from fabricgym._reporting.generate import (
        GenerateResult,  # noqa: F401
        ReportRefused,  # noqa: F401
        generate,  # noqa: F401
    )
    from fabricgym._reporting.handles import (
        ColumnRef,  # noqa: F401
        ConflictingEmptyTextError,  # noqa: F401
        RoleHandle,  # noqa: F401
        SourceHandle,  # noqa: F401
        role,  # noqa: F401
        source_handle,  # noqa: F401
    )
    from fabricgym._reporting.leaf_spine import LEAF_SPINE_BYTES  # noqa: F401
    from fabricgym._reporting.panels import (
        PanelOutcome,  # noqa: F401
        PanelRegistry,  # noqa: F401
        ProbeCache,  # noqa: F401
        RunProbe,  # noqa: F401
        bucket_seconds,  # noqa: F401
        check_panel,  # noqa: F401
        compare_frame,  # noqa: F401
        discover_panels,  # noqa: F401
        eligible,  # noqa: F401
        run_panel,  # noqa: F401
        tabs_for,  # noqa: F401
    )
    from fabricgym._reporting.render.chart_renderer import (
        ChartRenderError,  # noqa: F401
        render_chart,  # noqa: F401
    )
    from fabricgym._reporting.render.core.formatting import (
        format_msg_size,  # noqa: F401
    )
    from fabricgym._reporting.render.core.themes import (
        DARK_QUALITATIVE_PALETTE,  # noqa: F401
        DARK_SURFACE,  # noqa: F401
        FABRICGYM_DARK_TEMPLATE,  # noqa: F401
        FABRICGYM_TEMPLATE,  # noqa: F401
        QUALITATIVE_PALETTE,  # noqa: F401
    )
    from fabricgym._reporting.rendered import (
        RenderedReport,  # noqa: F401
        rendered_reports,  # noqa: F401
        run_reports_dir,  # noqa: F401
    )
    from fabricgym._reporting.report import (
        Chart,  # noqa: F401
        PlacementConflictError,  # noqa: F401
        Report,  # noqa: F401
        ReportRegistry,  # noqa: F401
        Section,  # noqa: F401
        WorkloadSlot,  # noqa: F401
        column,  # noqa: F401
        highlight,  # noqa: F401
    )
    from fabricgym._reporting.requirements import (
        Outcome,  # noqa: F401
        Requirement,  # noqa: F401
        UnplacedRequirementError,  # noqa: F401
        columns_present,  # noqa: F401
        custom,  # noqa: F401
        schema_conforms,  # noqa: F401
        shared_workload,  # noqa: F401
        source_available,  # noqa: F401
        sweep_varies,  # noqa: F401
        topology_tiers,  # noqa: F401
    )
    from fabricgym._reporting.resolve import (
        Compatibility,  # noqa: F401
        StoredRun,  # noqa: F401
        applies,  # noqa: F401
        check,  # noqa: F401
    )
    from fabricgym._reporting.roles import (
        RoleBinding,  # noqa: F401
        RoleRegistry,  # noqa: F401
        RoleSpec,  # noqa: F401
        default_role_registry,  # noqa: F401
    )
    from fabricgym._reporting.schema import (
        Column,  # noqa: F401
        TableSchema,  # noqa: F401
    )
    from fabricgym._reporting.sources import (
        Need,  # noqa: F401
        SourceRegistry,  # noqa: F401
        SourceSpec,  # noqa: F401
    )
    from fabricgym._reporting.tables import (
        INTERFACE_RATES,  # noqa: F401
        PFC_TOTALS,  # noqa: F401
        QUEUE_OCCUPANCY,  # noqa: F401
        QUEUE_TOTAL_WATERMARKS,  # noqa: F401
        QUEUE_WATERMARKS,  # noqa: F401
        default_source_registry,  # noqa: F401
    )
