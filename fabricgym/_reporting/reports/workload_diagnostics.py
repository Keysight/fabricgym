"""``fabricgym.workload_diagnostics``: a workload plugin's own diagnostics.

The port of ``WorkloadDiagnosticsReport`` and its bespoke HTML template
(the former "extra" report's Section C) onto this package's model: any
registered workload with chart specs and per-trial artifacts contributes
figures via the generic chart renderer, and a run tagged with a workload
that has neither renders the slot's placeholder instead.

Unlike a report that lays out its own sections, this one has none to author -- a
workload plugin's charts are not known until a run names which workload
produced it, which is exactly what ``WorkloadSlot`` exists to express
(see its docstring). The whole report collapses to a title and one slot.
"""

from __future__ import annotations

import dataclasses

from fabricgym._reporting.authoring import refuse, requirement
from fabricgym._reporting.report import Report, WorkloadSlot

_PLACEHOLDER = (
    "No workload diagnostics available. This report requires a workload "
    "plugin that registers chart specs and ships per-trial artifacts "
    "(e.g. per-QP statistics)."
)


@requirement("a run's workload publishes diagnostic charts and ships their artifacts")
def _publishes_diagnostics(run):
    """The slot's own preconditions (``build_plugin_diagnostic_figs``), read cheaply:
    a registered workload with chart specs, and this run's artifacts for one of them.
    Without it the report would render only its placeholder, so it does not apply."""
    from fabricgym._domain.workloads.registry import default_registry

    default_registry.discover_plugins()
    name = run.manifest.get("tags.workload")
    try:
        defn = default_registry.get(name) if name else None
    except (KeyError, ValueError):
        defn = None
    if defn is not None and defn.chart_specs:
        keys = {spec.source_key for spec in defn.chart_specs}
        for trial in run.loader.plugin_artifact_paths(defn.qualified_name):
            if keys & set(trial.get("files", {})):
                return None
    return refuse(_PLACEHOLDER)


# Any run with diagnostics is enough: the slot renders per run.
PUBLISHES_DIAGNOSTICS = dataclasses.replace(_publishes_diagnostics, quantifier="any")

WORKLOAD_DIAGNOSTICS = Report(
    id="fabricgym.workload_diagnostics",
    title="Workload Diagnostics",
    requires=[PUBLISHES_DIAGNOSTICS],
    sections=[
        WorkloadSlot(
            key="diagnostics",
            title="Workload Diagnostics",
            placeholder=_PLACEHOLDER,
        )
    ],
)
"""The report, as a value: hand it runs, ask what it needs, render it.

A ``WorkloadSlot`` derives nothing (see ``Report.requirements``), so the
report's one requirement is declared: it refuses runs none of whose
workloads publish diagnostics, rather than render only the placeholder,
so a viewer lists it as not applying.
"""
