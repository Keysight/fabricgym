"""Report value types and requirement aggregation."""

import dataclasses

import pytest

from fabricgym._domain.visualization import CdfSpec, ExpandableTableSpec, TableColumnSpec
from fabricgym._reporting.criteria import Criterion, Equals, FromSource
from fabricgym._reporting.report import (
    Chart,
    DuplicateReportError,
    Report,
    ReportRegistry,
    Section,
    UnknownReportError,
    WorkloadSlot,
    derive_requirements,
)
from fabricgym._reporting.requirements import custom

pytestmark = pytest.mark.unit


def _entry(cid="c1", cols=("a",)):
    return Chart(id=cid, chart=CdfSpec(title="t", role="p.r", columns=list(cols), x_axis="x"))


def test_report_is_frozen_and_carries_its_id_and_title():
    r = Report(id="m.rep", title="T", sections=[])
    assert (r.id, r.title) == ("m.rep", "T")
    with pytest.raises(Exception):  # noqa: B017 -- frozen dataclasses raise FrozenInstanceError
        r.id = "other"


def test_requirements_include_derived_chart_requirements():
    r = Report(
        id="m.rep",
        title="T",
        sections=[Section(key="s", title="S", per_fabric=False, charts=[_entry()])],
    )
    statements = [q.statement for q in r.requirements()]
    assert any("p.r" in s for s in statements)


def test_a_workload_slot_contributes_no_requirements():
    r = Report(id="m.rep", title="T", sections=[WorkloadSlot(key="w", title="W")])
    assert r.requirements() == []


def test_requirements_do_not_exceed_referenced_columns():
    r = Report(
        id="m.rep",
        title="T",
        sections=[Section(key="s", title="S", per_fabric=False, charts=[_entry(cols=("a", "b"))])],
    )
    joined = " ".join(q.statement for q in r.requirements())
    assert "a" in joined and "b" in joined and "zzz" not in joined


def test_a_section_with_no_charts_contributes_only_its_own_requires():
    declared = custom("s-level", lambda x: x, scope="section", unknown="unmet", kind="run")
    r = Report(
        id="m.rep",
        title="T",
        sections=[Section(key="s", title="S", per_fabric=False, requires=[declared], charts=[])],
    )
    assert r.requirements() == [declared]


def test_a_report_with_no_sections_contributes_only_its_own_requires():
    declared = custom("r-level", lambda x: x, scope="report", unknown="unmet", kind="run")
    r = Report(id="m.rep", title="T", sections=[], requires=[declared])
    assert r.requirements() == [declared]


def test_a_report_of_only_workload_slots_has_no_requirements():
    r = Report(
        id="m.rep",
        title="T",
        sections=[WorkloadSlot(key="w1", title="W1"), WorkloadSlot(key="w2", title="W2")],
    )
    assert r.requirements() == []


def test_two_charts_in_one_section_each_contribute_their_own_requirements():
    r = Report(
        id="m.rep",
        title="T",
        sections=[
            Section(
                key="s",
                title="S",
                per_fabric=False,
                charts=[_entry(cid="c1", cols=("a",)), _entry(cid="c2", cols=("a",))],
            )
        ],
    )
    # Both charts bind the same role ("p.r"); each still derives its own
    # source_available + columns_present + values_present + schema_conforms,
    # so nothing is deduplicated away.
    assert len(r.requirements()) == 8


def test_author_declared_chart_requirements_survive_alongside_derived_ones():
    declared = custom("author-declared", lambda x: x, scope="chart", unknown="unmet", kind="run")
    entry = Chart(
        id="c1",
        chart=CdfSpec(title="t", role="p.r", columns=["a"], x_axis="x"),
        requires=[declared],
    )
    r = Report(
        id="m.rep",
        title="T",
        sections=[Section(key="s", title="S", per_fabric=False, charts=[entry])],
    )
    statements = [q.statement for q in r.requirements()]
    assert "author-declared" in statements
    assert any("p.r" in s for s in statements)


def test_derive_requirements_for_a_source_binding_has_no_schema_conforms():
    entry = Chart(id="c1", chart=CdfSpec(title="t", source="p.src", columns=["a"], x_axis="x"))
    reqs = derive_requirements(entry)
    # source_available, columns_present, values_present: no schema to conform to.
    assert [q.kind for q in reqs] == ["source", "source", "source"]


def test_derive_requirements_for_a_source_key_binding_has_no_schema_conforms():
    # source_key is the legacy/plugin binding path (workload plugins bind
    # this way; the ported report binds via role=) -- it must be treated
    # as a source, same as source=, and get no schema_conforms.
    entry = Chart(
        id="c1",
        chart=CdfSpec(title="t", source_key="p.plugin_key", columns=["a"], x_axis="x"),
    )
    reqs = derive_requirements(entry)
    assert [q.kind for q in reqs] == ["source", "source", "source"]


def test_derive_requirements_for_a_role_binding_includes_schema_conforms():
    entry = Chart(id="c1", chart=CdfSpec(title="t", role="p.r", columns=["a"], x_axis="x"))
    reqs = derive_requirements(entry)
    assert [q.kind for q in reqs] == ["source", "source", "source", "resolution"]


def test_derive_requirements_uses_entry_placeholder_as_source_available_message():
    entry = Chart(
        id="c1",
        chart=CdfSpec(title="t", role="p.r", columns=["a"], x_axis="x"),
        placeholder="No FCT samples available.",
    )
    reqs = derive_requirements(entry)
    source_available_req = next(q for q in reqs if q.kind == "source" and not q.columns)
    assert source_available_req.check(None).message == "No FCT samples available."


def test_derive_requirements_with_unset_placeholder_still_carries_the_default_placeholder():
    # An entry that never overrides `placeholder` must still produce a
    # source_available requirement whose message is DEFAULT_PLACEHOLDER
    # ("Data not available."), not source_available's own generic
    # wording -- the ported report renders that default text verbatim
    # for every chart entry that doesn't set its own.
    entry = Chart(id="c1", chart=CdfSpec(title="t", role="p.r", columns=["a"], x_axis="x"))
    reqs = derive_requirements(entry)
    source_available_req = next(q for q in reqs if q.kind == "source" and not q.columns)
    assert source_available_req.check(None).message == "Data not available."


def test_derive_requirements_for_expandable_table_with_distinct_bindings():
    detail = CdfSpec(title="d", role="p.detail_role", columns=["x"], x_axis="x")
    entry = Chart(
        id="c1",
        chart=ExpandableTableSpec(
            title="t",
            source="p.summary",
            columns=[TableColumnSpec(col="k", label="K")],
            row_key_column="k",
            detail=detail,
            detail_filter_column="k",
        ),
    )
    reqs = derive_requirements(entry)
    statements = " ".join(q.statement for q in reqs)
    assert "p.summary" in statements
    assert "p.detail_role" in statements
    # p.summary is a plain source: only source_available + columns_present.
    # p.detail_role is a role: also gets schema_conforms.
    assert sum(1 for q in reqs if q.kind == "resolution") == 1


def test_derive_requirements_for_expandable_table_with_shared_binding_name():
    # Summary and detail resolve against the same role name: derive_requirements
    # must not double-count it as two separate role bindings.
    detail = CdfSpec(title="d", role="p.shared", columns=["x"], x_axis="x")
    entry = Chart(
        id="c1",
        chart=ExpandableTableSpec(
            title="t",
            role="p.shared",
            columns=[TableColumnSpec(col="k", label="K")],
            row_key_column="k",
            detail=detail,
            detail_filter_column="k",
        ),
    )
    reqs = derive_requirements(entry)
    assert sum(1 for q in reqs if q.kind == "resolution") == 1
    assert sum(1 for q in reqs if q.kind == "source" and not q.columns) == 1


def test_a_report_mixing_sections_and_workload_slots_only_derives_from_sections():
    # The ported report's actual shape: real sections plus a slot for
    # provider diagnostics, walked together in one requirements() pass --
    # exercised separately elsewhere (all-slots, single-section), but
    # never together, where the per-element dispatch actually runs.
    r = Report(
        id="m.rep",
        title="T",
        sections=[
            WorkloadSlot(key="w1", title="W1"),
            Section(key="s", title="S", per_fabric=False, charts=[_entry()]),
            WorkloadSlot(key="w2", title="W2"),
        ],
    )
    reqs = r.requirements()
    # source_available + columns_present + values_present + schema_conforms, from "s" alone
    assert len(reqs) == 4
    assert any("p.r" in q.statement for q in reqs)


def test_report_carries_its_criteria_and_does_not_confuse_them_with_requirements():
    criterion = Criterion(
        id="no_retx",
        statement="No retransmitted frames",
        value=FromSource("v.congestion", column="frames_retx", agg="sum"),
        bound=Equals(0),
    )
    r = Report(
        id="m.rep",
        title="T",
        sections=[Section(key="s", title="S", per_fabric=False, charts=[_entry()])],
        criteria=[criterion],
    )
    assert r.criteria == [criterion]
    # requirements() gates whether the report can be generated at all;
    # criteria judge the outcome once that gate has passed -- a report
    # holding both must not fold one into the other.
    assert criterion not in r.requirements()
    assert all(not isinstance(q, Criterion) for q in r.requirements())


def test_report_registry_register_then_get_round_trips():
    reg = ReportRegistry()
    report = Report(id="m.rep", title="T", sections=[])
    reg.register(report)
    assert reg.get("m.rep") is report
    assert reg.names() == ["m.rep"]


def test_report_registry_duplicate_registration_is_rejected():
    reg = ReportRegistry()
    reg.register(Report(id="m.rep", title="T", sections=[]))
    with pytest.raises(DuplicateReportError):
        reg.register(Report(id="m.rep", title="T2", sections=[]))


def test_report_registry_unknown_lookup_names_the_registered_set():
    reg = ReportRegistry()
    reg.register(Report(id="m.rep", title="T", sections=[]))
    with pytest.raises(UnknownReportError) as exc:
        reg.get("m.missing")
    assert "m.rep" in str(exc.value)


def test_report_has_no_supersedes():
    import fabricgym.reporting

    assert "supersedes" not in {f.name for f in dataclasses.fields(Report)}
    assert not hasattr(fabricgym.reporting, "supersessions")
