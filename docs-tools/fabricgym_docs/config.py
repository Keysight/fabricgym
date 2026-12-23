"""Decisions about the site's shape that are not facts about the code."""

from dataclasses import dataclass


@dataclass(frozen=True)
class SharedHome:
    """A group of objects exported from several namespaces, given one page each
    under its own reference directory instead of a home in any one namespace.

    The directory sits inside the namespace named by `under`, so the sidebar
    shows the group as that namespace's first branch; every namespace that
    exports the group links its home before listing its own exports."""

    slug: str
    title: str
    summary: str
    names: frozenset[str]
    namespaces: frozenset[str]
    under: str


SHARED_HOMES: tuple[SharedHome, ...] = (
    SharedHome(
        slug="chart-specs",
        title="Chart Specs",
        summary=(
            "The chart vocabulary workload plugins and report authors share: one name, "
            "two subjects, one definition."
        ),
        names=frozenset(
            {
                "BarSpec",
                "CdfSpec",
                "ChartSpec",
                "ExpandableTableSpec",
                "GroupedBarSpec",
                "HeatmapSpec",
                "HighlightSpec",
                "LineSpec",
                "ScatterSpec",
                "TableColumnSpec",
                "TableSpec",
                "ThresholdBandSpec",
                "ThresholdStylingSpec",
            }
        ),
        namespaces=frozenset({"fabricgym.reporting", "fabricgym.workloads"}),
        under="fabricgym.reporting",
    ),
)

# The API Reference index's order, which its sidebar follows: setting up an
# installation, building a fabric, running on it, observing and analysing the
# runs, reporting on them, and testing a plugin. Each entry is a namespace; a namespace missing from it
# fails the build, so a new one gets a place. A shared home is not listed: it
# sits inside the namespace it is `under`.
REFERENCE_ORDER: tuple[str, ...] = (
    "fabricgym.installation",
    "fabricgym.fabric",
    "fabricgym.fabric.templates",
    "fabricgym.workloads",
    "fabricgym.trials",
    "fabricgym.impairments",
    "fabricgym.methodologies",
    "fabricgym.telemetry",
    "fabricgym.analysis",
    "fabricgym.reporting",
    "fabricgym.runs",
    "fabricgym.testing",
)
