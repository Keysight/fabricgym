"""``applies()``: whether a report applies to runs, judged on its own report-level
requirements only, without building its charts' sources."""

import pandas as pd
import pytest

from fabricgym import reporting, testing
from fabricgym._reporting.resolve import StoredRun, applies, check
from fabricgym._reporting.sources import SourceRegistry, SourceSpec
from fabricgym.workloads import TableSpec

pytestmark = pytest.mark.unit


def _run(tmp_path, name, **tags):
    path = testing.finished_run(tmp_path, name, tags={"workload": "demo", **tags})
    return StoredRun.from_dir(path, label=name)


@reporting.requirement("the run is tagged kind=good")
def _good(run):
    if run.manifest.get("tags.kind") != "good":
        return reporting.refuse("not a good run")


def _registry(calls):
    def chart_source(loader):
        calls.append("chart")
        return pd.DataFrame({"x": [1]})

    def kinds(loaders, *, frame):
        calls.append("set")
        return pd.DataFrame({"kind": [lo.manifest()["tags"].get("kind") for lo in loaders]})

    reg = SourceRegistry()
    reg.register(SourceSpec(name="fabricgym.chart_demo", builder=chart_source))
    reg.register(SourceSpec(name="fabricgym.kinds", builder=kinds, grain="run_set"))
    return reg


def _report(*requires):
    chart = reporting.Chart(
        "t", TableSpec(title="t", source="fabricgym.chart_demo", columns=[reporting.column("x")])
    )
    return reporting.Report(
        "demo.applies",
        "Applies",
        requires=list(requires),
        sections=[reporting.Section("s", "S", per_fabric=False, charts=[chart])],
    )


def _set_has_good():
    def check_frame(frame):
        if frame is None or "good" not in set(frame["kind"]):
            return reporting.refuse("no good run in the set")
        return reporting.Outcome("satisfied", "a good run is in the set")

    return reporting.custom(
        "the set holds a good run",
        check_frame,
        unknown="unmet",
        kind="source",
        binding="fabricgym.kinds",
    )


def test_a_run_requirement_decides_like_check(tmp_path):
    report = _report(_good)
    good, bad = _run(tmp_path, "a", kind="good"), _run(tmp_path, "b", kind="bad")
    reg = _registry([])
    assert applies(report, [good], source_registry=reg) == []
    assert (
        applies(report, [bad], source_registry=reg)
        == check(report, [bad], source_registry=reg).refusals
    )
    assert applies(report, [bad], source_registry=reg) == ["not a good run"]


def test_no_chart_source_is_built(tmp_path):
    calls = []
    reg = _registry(calls)
    assert (
        applies(
            _report(_good, _set_has_good()), [_run(tmp_path, "a", kind="good")], source_registry=reg
        )
        == []
    )
    assert "chart" not in calls  # check() would have built it; applies() never does


def test_a_run_set_requirement_is_built_and_judged_once(tmp_path):
    calls = []
    runs = [_run(tmp_path, f"r{i}", kind=k) for i, k in enumerate(("bad", "good", "bad"))]
    assert applies(_report(_set_has_good()), runs, source_registry=_registry(calls)) == []
    assert calls == ["set"]
    only_bad = [r for r in runs if r.label != "r1"]
    assert applies(_report(_set_has_good()), only_bad, source_registry=_registry([])) == [
        "no good run in the set"
    ]


def test_a_report_without_requirements_applies_and_no_runs_never_does(tmp_path):
    reg = _registry([])
    assert applies(_report(), [_run(tmp_path, "a")], source_registry=reg) == []
    assert applies(_report(), [], source_registry=reg) == ["no runs to check this report against"]
