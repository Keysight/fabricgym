"""WorkloadDefinition should carry optional chart_specs / diff_specs lists."""

from fabricgym._domain.visualization import CdfSpec, DiffSpec
from fabricgym._domain.workloads.registry import WorkloadDefinition


def _minimal_definition(**overrides) -> WorkloadDefinition:
    base: dict = {
        "vendor": "vendor",
        "name": "name",
        "description": "Test workload",
        "provides": [],
        "params": [],
        "runner_factory": lambda ctx: None,
    }
    base.update(overrides)
    return WorkloadDefinition(**base)


def test_workload_definition_default_specs_are_empty() -> None:
    d = _minimal_definition()
    assert d.chart_specs == []
    assert d.diff_specs == []


def test_workload_definition_accepts_chart_specs() -> None:
    cdf = CdfSpec(title="t", source_key="qp", columns=["c"], x_axis="x")
    d = _minimal_definition(chart_specs=[cdf])
    assert d.chart_specs == [cdf]


def test_workload_definition_accepts_diff_specs() -> None:
    diff = DiffSpec(source_key="qp", group_by=["a"], label_template="{a}")
    d = _minimal_definition(diff_specs=[diff])
    assert d.diff_specs == [diff]
