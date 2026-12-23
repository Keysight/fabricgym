"""Public API for workload plugin authors.

Canonical import style: ``from fabricgym import workloads``.

A workload is the traffic a run puts on a fabric. A plugin publishes a
[`WorkloadDefinition`][fabricgym.workloads.WorkloadDefinition] under the
``fabricgym.workloads`` entry-point group. It names the workload, declares
the [`WorkloadParam`][fabricgym.workloads.WorkloadParam]s the CLI exposes,
says what it can measure with
[`WorkloadCapability`][fabricgym.workloads.WorkloadCapability], and
supplies a factory for a
[`WorkloadRunner`][fabricgym.workloads.WorkloadRunner].

For each run, core builds the runner with a
[`RuntimeContext`][fabricgym.workloads.RuntimeContext] and calls its
``run()`` with the run's [`Workload`][fabricgym.workloads.Workload]
configuration and the deployed topology;
[`endpoints`][fabricgym.workloads.endpoints] lists the hosts to drive.
The runner returns [`WorkloadMetrics`][fabricgym.workloads.WorkloadMetrics],
or a [`WorkloadResult`][fabricgym.workloads.WorkloadResult] that adds
logs and raw data. Along the way it may report
[`ProgressEvent`][fabricgym.workloads.ProgressEvent]s through the
context's ``progress`` callback.
[`ArtifactSpec`][fabricgym.workloads.ArtifactSpec] and
[`DiffSpec`][fabricgym.workloads.DiffSpec] describe the files a workload
leaves in the run directory and how ``fabricgym artifacts diff``
compares them across runs. [`register`][fabricgym.workloads.register] adds a definition
at run time instead, for a test or a script.
"""

from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_REGISTRY = "fabricgym._domain.workloads.registry"
_VIZ = "fabricgym._domain.visualization"

_EXPORTS: ExportMap = {
    "ArtifactSpec": _REGISTRY,
    "TRAFFIC_GENERATOR": _REGISTRY,
    "Drive": _REGISTRY,
    "SiteSettings": _REGISTRY,
    "TrafficVerdict": _REGISTRY,
    "traffic_flowed": "fabricgym._domain.workloads.traffic",
    "ParamOverride": _REGISTRY,
    "WorkloadCapability": _REGISTRY,
    "WorkloadCategory": _REGISTRY,
    "WorkloadDefinition": _REGISTRY,
    "WorkloadParam": _REGISTRY,
    "RuntimeContext": "fabricgym._domain.workloads.runtime",
    "ProgressEvent": "fabricgym._domain.workloads.progress",
    "ProgressLevel": "fabricgym._domain.workloads.progress",
    "WorkloadEndpoint": "fabricgym._domain.workloads.endpoint",
    "endpoints": "fabricgym._domain.workloads.endpoint",
    "Workload": "fabricgym._domain.workload",
    "WorkloadKind": "fabricgym._domain.workload",
    "WorkloadMetrics": "fabricgym._domain.results",
    "BarSpec": _VIZ,
    "CdfSpec": _VIZ,
    "ChartSpec": _VIZ,
    "DiffSpec": _VIZ,
    "ExpandableTableSpec": _VIZ,
    "GroupedBarSpec": _VIZ,
    "HeatmapSpec": _VIZ,
    "HighlightSpec": _VIZ,
    "LineSpec": _VIZ,
    "ScatterSpec": _VIZ,
    "TableColumnSpec": _VIZ,
    "TableSpec": _VIZ,
    "ThresholdBandSpec": _VIZ,
    "ThresholdStylingSpec": _VIZ,
    "WorkloadResult": "fabricgym._infrastructure.workloads.process_log",
    "WorkloadRunner": "fabricgym._infrastructure.workloads.protocols",
    "WorkloadError": "fabricgym._application.exceptions",
}
__all__ = sorted([*_EXPORTS, "register"])
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)


def register(definition: "WorkloadDefinition") -> None:
    """Register a workload definition with FabricGym's default registry.

    For definitions that cannot come from an installed package, such as
    one built inside a test or a script. An installed plugin registers
    through the ``fabricgym.workloads`` entry point instead, which the CLI
    discovers on its own (see
    [`WorkloadDefinition`][fabricgym.workloads.WorkloadDefinition]).
    Registration lasts for the process and cannot be repeated for the same
    qualified name.

    Args:
        definition: The definition to add, keyed by its ``vendor.name``.

    Raises:
        ValueError: If a definition with the same ``vendor.name`` is
            already registered.

    Since: v1.0.0
    """
    from fabricgym._domain.workloads.registry import default_registry

    default_registry.register(definition)


if TYPE_CHECKING:
    from fabricgym._application.exceptions import WorkloadError  # noqa: F401
    from fabricgym._domain.results import WorkloadMetrics  # noqa: F401
    from fabricgym._domain.visualization import (  # noqa: F401
        BarSpec,
        CdfSpec,
        ChartSpec,
        DiffSpec,
        ExpandableTableSpec,
        GroupedBarSpec,
        HeatmapSpec,
        HighlightSpec,
        LineSpec,
        ScatterSpec,
        TableColumnSpec,
        TableSpec,
        ThresholdBandSpec,
        ThresholdStylingSpec,
    )
    from fabricgym._domain.workload import Workload, WorkloadKind  # noqa: F401
    from fabricgym._domain.workloads.endpoint import (  # noqa: F401
        WorkloadEndpoint,
        endpoints,
    )
    from fabricgym._domain.workloads.progress import (  # noqa: F401
        ProgressEvent,
        ProgressLevel,
    )
    from fabricgym._domain.workloads.registry import (  # noqa: F401
        ArtifactSpec,
        Drive,
        ParamOverride,
        SiteSettings,
        TrafficVerdict,
        WorkloadCapability,
        WorkloadCategory,
        WorkloadDefinition,
        WorkloadParam,
    )
    from fabricgym._domain.workloads.runtime import RuntimeContext  # noqa: F401
    from fabricgym._domain.workloads.traffic import traffic_flowed  # noqa: F401
    from fabricgym._infrastructure.workloads.process_log import (  # noqa: F401
        WorkloadResult,
    )
    from fabricgym._infrastructure.workloads.protocols import (  # noqa: F401
        WorkloadRunner,
    )
