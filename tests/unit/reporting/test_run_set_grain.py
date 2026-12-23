import pandas as pd
import pytest

from fabricgym import reporting, testing
from fabricgym._reporting.resolve import StoredRun, check
from fabricgym._reporting.sources import SourceRegistry, SourceSpec
from fabricgym.workloads import TableSpec

pytestmark = pytest.mark.unit


def _runs(tmp_path, n=3):
    return [
        StoredRun.from_dir(
            testing.finished_run(tmp_path, f"r{i}", tags={"workload": "demo"}), label=f"r{i}"
        )
        for i in range(n)
    ]


def _per_run(loader):
    return pd.DataFrame({"run": [loader.run_path.name], "v": [float(loader.run_path.name[1:])]})


def _registry(calls):
    def builder(loaders, *, frame):
        calls.append(len(loaders))
        parts = [frame(loader, "fabricgym.per_run_demo") for loader in loaders]
        rows = pd.concat([p for p in parts if p is not None])
        return pd.DataFrame({"n": [len(rows)], "mean": [rows["v"].mean()]})

    reg = SourceRegistry()
    reg.register(SourceSpec(name="fabricgym.per_run_demo", builder=_per_run))
    reg.register(SourceSpec(name="fabricgym.set_demo", builder=builder, grain="run_set"))
    return reg


def _report(per_fabric):
    chart = reporting.Chart(
        "t", TableSpec(title="t", source="fabricgym.set_demo", columns=[reporting.column("n")])
    )
    return reporting.Report(
        "demo.set",
        "Set",
        sections=[reporting.Section("s", "S", per_fabric=per_fabric, charts=[chart])],
    )


@pytest.mark.parametrize("per_fabric", [False, True])
def test_a_run_set_source_is_built_once_over_every_run(tmp_path, per_fabric):
    calls = []
    compat = check(_report(per_fabric), _runs(tmp_path), source_registry=_registry(calls))
    assert compat.refusals == []
    assert calls == [3]  # once, over all three runs


def test_generate_renders_the_set_frame_once_not_concatenated(tmp_path):
    from fabricgym._reporting.generate import _combined_frame, _FrameCache
    from fabricgym._reporting.roles import RoleRegistry

    calls = []
    runs = _runs(tmp_path)
    reg = _registry(calls)
    cache = _FrameCache(
        source_registry=reg,
        role_registry=RoleRegistry(),
        sources_by_run={r.label: ["fabricgym.per_run_demo", "fabricgym.set_demo"] for r in runs},
        runs=runs,
    )
    frame = _combined_frame("fabricgym.set_demo", "source", runs, cache)
    assert frame.to_dict("records") == [{"n": 3, "mean": 1.0}]
    assert calls == [3]


def test_a_raising_run_set_builder_refuses_like_a_per_run_one(tmp_path):
    calls = []

    def boom(loaders, *, frame):
        calls.append(1)
        raise ValueError("bad set")

    reg = SourceRegistry()
    reg.register(SourceSpec(name="fabricgym.set_demo", builder=boom, grain="run_set"))
    compat = check(_report(False), _runs(tmp_path), source_registry=reg)
    assert any("bad set" in r for r in compat.refusals)
    assert calls == [1]  # a failed set build is not retried once per run


def test_a_run_set_source_not_eligible_for_every_run_resolves_to_nothing(tmp_path):
    # A plugin-published set source: eligible for "demo" runs only, and one run is "other".
    calls = []

    def builder(loaders, *, frame):
        calls.append(len(loaders))
        return pd.DataFrame({"n": [len(loaders)]})

    reg = SourceRegistry()
    reg.register(SourceSpec(name="acme.demo.set_demo", builder=builder, grain="run_set"))
    runs = [
        StoredRun.from_dir(
            testing.finished_run(tmp_path, "a", tags={"workload": "demo"}), label="a"
        ),
        StoredRun.from_dir(
            testing.finished_run(tmp_path, "b", tags={"workload": "other"}), label="b"
        ),
    ]
    chart = reporting.Chart(
        "t", TableSpec(title="t", source="acme.demo.set_demo", columns=[reporting.column("n")])
    )
    report = reporting.Report(
        "demo.set", "Set", sections=[reporting.Section("s", "S", per_fabric=False, charts=[chart])]
    )
    compat = check(report, runs, source_registry=reg)
    assert calls == []  # never built over a set it does not belong to
    assert [e.status for e in compat.elements if e.key == "t"] == ["unmet"]


def test_a_run_set_requirement_is_judged_once_even_in_a_per_fabric_section(tmp_path):
    compat = check(_report(per_fabric=True), _runs(tmp_path), source_registry=_registry([]))
    assert [(e.key, e.run) for e in compat.elements if e.key == "t"] == [("t", None)]


def test_a_run_set_source_cannot_declare_needs():
    from fabricgym._reporting.sources import Need

    with pytest.raises(ValueError, match="cannot declare needs"):
        SourceSpec(
            name="fabricgym.bad",
            builder=lambda loaders, *, frame: None,
            grain="run_set",
            needs=[Need(name="fabricgym.x")],
        )
