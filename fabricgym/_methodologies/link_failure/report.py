"""``fabricgym.link_failure``: the report over a link-failure experiment's runs.

One run per failure location; the page lays them side by side: the slowdown
each cable cut caused, every round's job completion time, and the
conditions each run applied.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path

import pandas as pd

from fabricgym._domain.visualization import GroupedBarSpec, LineSpec, TableSpec
from fabricgym._reporting.authoring import refuse, requirement
from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.handles import source_handle
from fabricgym._reporting.report import Chart, Report, Section, column
from fabricgym._reporting.sources import SourceSpec

METHODOLOGY_ID = "fabricgym.link_failure"
METHODOLOGY_TAG = "fabricgym.methodology"
CABLE_CUT = "cable cut"
STEADY = "steady"
NO_SUMMARY = "No summary: the run ended before its last cycle."
NO_ITERATIONS = "No iterations: the run recorded none."
NO_CONDITIONS = "No conditions: the run declared no impairments."

_ITERATION_FILE = re.compile(r"iteration-(\d+)\.json$")

ITERATION_COLUMNS = [
    "location",
    "cycle",
    "index",
    "iteration",
    "phase",
    "jct_s",
    "stall_s",
    "retransmits",
]
SUMMARY_COLUMNS = [
    "location",
    "steady_p50_s",
    "fault_jct_median_s",
    "jct_vs_cycle_steady_median",
    "stall_max_s",
    "zero_impact_fraction",
]
CONDITION_COLUMNS = ["name", "kind", "target", "params"]
MEDIAN_COLUMNS = ["locations", "median_slowdown"]


def _artifacts(loader: RunDataLoader) -> Path:
    return loader.run_path / "artifacts"


def build_iterations(loader: RunDataLoader) -> pd.DataFrame | None:
    """One row per iteration, numbered across cycles."""
    files = sorted(
        (int(m.group(1)), p)
        for p in _artifacts(loader).glob("iteration-*.json")
        if (m := _ITERATION_FILE.search(p.name))
    )
    if not files:
        return None
    per_cycle = (loader.manifest().get("workload") or {}).get("steady_per_cycle")
    rows = []
    for number, path in files:
        record = json.loads(path.read_text())
        cycle, index = int(record["cycle"]), int(record["index"])
        rows.append(
            {
                "location": record["location"],
                "cycle": cycle,
                "index": index,
                # Without the manifest's block, fall back to the file's own number.
                "iteration": cycle * (int(per_cycle) + 1) + index
                if per_cycle is not None
                else number,
                "phase": CABLE_CUT if record["is_fault"] else STEADY,
                "jct_s": record["jct_s"],
                "stall_s": record["stall_s"],
                "retransmits": record["retransmits"],
            }
        )
    return pd.DataFrame(rows, columns=ITERATION_COLUMNS)


def build_summary(loader: RunDataLoader) -> pd.DataFrame | None:
    """The run's one summary row; none when the run ended before its last cycle."""
    path = _artifacts(loader) / "summary.json"
    if not path.exists():
        return None
    record = json.loads(path.read_text())
    return pd.DataFrame([{c: record[c] for c in SUMMARY_COLUMNS}], columns=SUMMARY_COLUMNS)


def build_conditions(loader: RunDataLoader) -> pd.DataFrame | None:
    """One row per impairment the run declared."""
    path = loader.run_path / "impairments.json"
    if not path.exists():
        return None
    declarations = json.loads(path.read_text()).get("declarations") or []
    if not declarations:
        return None
    rows = [
        {
            "name": d["name"],
            "kind": d["kind"],
            "target": ", ".join(f"{k}={v}" for k, v in (d.get("target") or {}).items()),
            "params": json.dumps(d.get("params") or {}, sort_keys=True),
        }
        for d in declarations
    ]
    return pd.DataFrame(rows, columns=CONDITION_COLUMNS)


def build_median_slowdown(
    loaders: Iterable[RunDataLoader],
    *,
    frame: Callable[[RunDataLoader, str], pd.DataFrame | None],
) -> pd.DataFrame | None:
    """One row over every run: the median of the locations' slowdown ratios."""
    parts = [frame(loader, SUMMARY_SOURCE.name) for loader in loaders]
    present = [p for p in parts if p is not None and not p.empty]
    if not present:
        return None
    rows = pd.concat(present, ignore_index=True)
    return pd.DataFrame(
        [
            {
                "locations": len(rows),
                "median_slowdown": float(rows["jct_vs_cycle_steady_median"].median()),
            }
        ],
        columns=MEDIAN_COLUMNS,
    )


ITERATIONS_SOURCE = SourceSpec(
    name="fabricgym.link_failure.iterations",
    builder=build_iterations,
    grain="run",
    description="One row per iteration of a link-failure run: phase, job completion time, stall.",
)
SUMMARY_SOURCE = SourceSpec(
    name="fabricgym.link_failure.summary",
    builder=build_summary,
    grain="run",
    description="One row per link-failure run: steady versus cable-cut job completion time.",
)
CONDITIONS_SOURCE = SourceSpec(
    name="fabricgym.link_failure.conditions",
    builder=build_conditions,
    grain="run",
    description="One row per impairment a link-failure run declared.",
)

MEDIAN_SOURCE = SourceSpec(
    name="fabricgym.link_failure.median_slowdown",
    builder=build_median_slowdown,
    grain="run_set",
    description="The median slowdown across the failure locations of a set of runs.",
)

ITER = source_handle(ITERATIONS_SOURCE.name, ITERATION_COLUMNS, empty=NO_ITERATIONS)
SUMMARY = source_handle(SUMMARY_SOURCE.name, SUMMARY_COLUMNS, empty=NO_SUMMARY)
MEDIAN = source_handle(MEDIAN_SOURCE.name, MEDIAN_COLUMNS, empty=NO_SUMMARY)
CONDITIONS = source_handle(CONDITIONS_SOURCE.name, CONDITION_COLUMNS, empty=NO_CONDITIONS)


@requirement(f"every run was made by the {METHODOLOGY_ID} methodology")
def is_link_failure_run(run):
    tags = run.manifest.get("tags") or {}
    if tags.get(METHODOLOGY_TAG) != METHODOLOGY_ID:
        return refuse(
            f"tags.{METHODOLOGY_TAG} is {tags.get(METHODOLOGY_TAG)!r}: this report reads "
            f"the runs of the {METHODOLOGY_ID} methodology, one per failure location"
        )


SLOWDOWN = Section(
    "slowdown",
    "Slowdown",
    per_fabric=False,
    charts=[
        Chart(
            "slowdown_table",
            TableSpec(
                title="Slowdown per failure location",
                source=SUMMARY,
                columns=[
                    column(SUMMARY.location, "Location"),
                    column(SUMMARY.steady_p50_s, "Steady median (s)", ".2f"),
                    column(SUMMARY.fault_jct_median_s, "With the cable cut (s)", ".2f"),
                    column(SUMMARY.jct_vs_cycle_steady_median, "Slowdown (×)", ".2f"),
                    column(SUMMARY.stall_max_s, "Worst stall (s)", ".2f"),
                    column(SUMMARY.zero_impact_fraction, "Zero-impact (fraction)", ".2f"),
                ],
            ),
            what=(
                "Per failure location: the median job completion time with the link up, "
                "the median of the rounds a cable was cut during, and their ratio."
            ),
            why=(
                "A slowdown of 1.00 means the collective did not notice the cut; above it, "
                "the fabric needed time to reroute while the workload kept running."
            ),
        ),
        Chart(
            "median_slowdown",
            TableSpec(
                title="Median slowdown across locations",
                source=MEDIAN,
                columns=[
                    column(MEDIAN.locations, "Locations", ".0f"),
                    column(MEDIAN.median_slowdown, "Median slowdown (\u00d7)", ".2f"),
                ],
            ),
            what="The median of the per-location slowdowns above.",
            why="One number for how much a cable cut costs the collective, whichever link fails.",
        ),
        Chart(
            "steady_vs_cut",
            GroupedBarSpec(
                title="Steady vs cable cut",
                source=SUMMARY,
                x=SUMMARY.location,
                ys=[SUMMARY.steady_p50_s, SUMMARY.fault_jct_median_s],
            ),
            what=(
                "Per failure location, the median job completion time (s) with the link "
                "up (steady_p50_s) beside the median of the rounds the cable was cut "
                "during (fault_jct_median_s)."
            ),
            why="The before and after of each cut, side by side.",
        ),
    ],
)

EVERY_ROUND = Section(
    "every_round",
    "Every round",
    per_fabric=False,
    charts=[
        Chart(
            "jct_per_round",
            LineSpec(
                title="Job completion time, round by round",
                source=ITER,
                x=ITER.iteration,
                y=ITER.jct_s,
                color_by=ITER.location,
                markers=True,
                x_axis="Round",
                y_axis="Job completion time (s)",
            ),
            what=(
                "Every round's job completion time, one line per failure location. "
                "Each cycle runs several steady rounds and ends with one round during "
                "which the cable is cut; the Slowdown section compares the two. The "
                "chart shows no per-round shading: it can only shade one span."
            ),
            why="Shows whether the cut rounds stand out from the steady ones, and by how much.",
        )
    ],
)

CONDITIONS_SECTION = Section(
    "conditions",
    "Conditions",
    per_fabric=True,
    charts=[
        Chart(
            "conditions_table",
            TableSpec(
                title="Impairments applied",
                source=CONDITIONS,
                columns=[
                    column(CONDITIONS.name, "Name"),
                    column(CONDITIONS.kind, "Kind"),
                    column(CONDITIONS.target, "Target"),
                    column(CONDITIONS.params, "Params"),
                ],
            ),
            what="The impairments the run declared, and where each acts.",
            why="Confirms which link was cut, and that nothing else was changed.",
        )
    ],
)

REPORT = Report(
    METHODOLOGY_ID,
    "Link failure during a live collective",
    requires=[is_link_failure_run],
    criteria=[],
    sections=[SLOWDOWN, EVERY_ROUND, CONDITIONS_SECTION],
)
