"""`explain(report)`: a report's structure as text, without runs or registries."""

import pytest

from fabricgym._domain.visualization import LineSpec
from fabricgym._reporting.authoring import any_run, requirement, requires_tiers
from fabricgym._reporting.criteria import Criterion
from fabricgym._reporting.explain import explain
from fabricgym._reporting.handles import source_handle
from fabricgym._reporting.report import Chart, Report, Section, WorkloadSlot

pytestmark = pytest.mark.unit

SRC = source_handle("test.explain.src", ["t", "v", "k"])


@requirement("the run is a sweep")
def IS_SWEEP(run):
    return None


REPORT = Report(
    "test.explain",
    "Explained",
    requires=[IS_SWEEP],
    criteria=[Criterion("enough", "at least 3", SRC.v.count() >= 3)],
    sections=[
        Section(
            "combined",
            "Combined View",
            per_fabric=False,
            charts=[
                Chart("line", LineSpec(title="Line", source=SRC, x=SRC.t, y=SRC.v, color_by=SRC.k))
            ],
        ),
        Section(
            "tiers",
            "Tiered View",
            requires=[any_run(requires_tiers(2))],
            charts=[
                Chart(
                    "gated",
                    LineSpec(title="Gated", source=SRC, x=SRC.t, y=SRC.v),
                    requires=[requires_tiers(2)],
                )
            ],
        ),
        WorkloadSlot(key="diag", title="Diagnostics"),
    ],
)

EXPECTED = """\
test.explain — Explained
  requires (report): the run is a sweep
  criterion enough: count(test.explain.src.v) >= 3
  section combined: Combined View [combined]
    chart line: Line
      reads test.explain.src: k, t, v
  section tiers: Tiered View [per fabric]
    requires (section, any run): fabric has at least 2 switch tiers
    chart gated: Gated
      reads test.explain.src: t, v
      requires (chart): fabric has at least 2 switch tiers
  slot diag: Diagnostics [workload diagnostics]
"""


def test_explain_prints_the_structure():
    assert explain(REPORT) == EXPECTED


def test_derived_requirements_are_not_listed():
    assert "is available" not in explain(REPORT)
