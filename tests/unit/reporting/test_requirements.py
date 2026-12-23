"""Requirement outcomes, scoping, quantifiers and unknown policy."""

import pandas as pd
import pytest

from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.requirements import (
    SATISFIED,
    Outcome,
    Requirement,
    columns_present,
    custom,
    schema_conforms,
    shared_workload,
    source_available,
    sweep_varies,
    topology_tiers,
    values_present,
)
from fabricgym._reporting.roles import RoleResolution
from fabricgym._reporting.schema import SchemaViolation

pytestmark = pytest.mark.unit


class _Loader:
    def __init__(self, single_tier):
        self._single = single_tier

    def is_single_tier(self):
        return self._single

    def tier_count(self):
        # True/False stand for one tier / two; an int is a tier count.
        s = self._single
        if s is None or (isinstance(s, int) and not isinstance(s, bool)):
            return s
        return 1 if s else 2


def test_three_outcomes_are_distinct_statuses():
    assert Outcome("satisfied").status != Outcome("finding").status
    assert Outcome("finding").status != Outcome("unmet").status


def test_columns_present_is_unmet_and_names_the_missing_column():
    req = columns_present("r.role", ["a", "b"], scope="chart", unknown="unmet")
    out = req.check(pd.DataFrame({"a": [1]}))
    assert out.status == "unmet"
    assert "b" in out.message


def test_columns_present_is_satisfied_when_all_present():
    req = columns_present("r.role", ["a"], scope="chart", unknown="unmet")
    assert req.check(pd.DataFrame({"a": [1]})).status == "satisfied"


def test_topology_tiers_unmet_on_single_tier():
    req = topology_tiers(2, scope="per_run", quantifier="all", unknown="satisfied")
    assert req.check(_Loader(True)).status == "unmet"


def test_topology_tiers_satisfied_on_multi_tier():
    req = topology_tiers(2, scope="per_run", quantifier="all", unknown="satisfied")
    assert req.check(_Loader(False)).status == "satisfied"


def test_topology_tiers_honours_unknown_satisfied():
    """is_single_tier() returns None when no topology artifact exists;
    today's behavior renders, so the ported requirement states that."""
    req = topology_tiers(2, scope="per_run", quantifier="all", unknown="satisfied")
    assert req.check(_Loader(None)).status == "satisfied"


def test_topology_tiers_message_replaces_the_unmet_reason_only():
    """The unmet reason is what renders in the element's slot, so a caller
    with something chart-specific to say about a flat fabric can say it --
    while the satisfied and unknown texts, which render nowhere, stay
    mechanical (and the unknown one describes a different situation)."""
    note = "N/A for single-tier fabrics — there are no leaf-to-spine uplinks to aggregate."
    req = topology_tiers(2, scope="per_run", quantifier="all", unknown="unmet", message=note)

    assert req.check(_Loader(True)).message == note
    assert req.check(_Loader(False)).message == "fabric has 2 tiers (2 required)"
    assert req.check(_Loader(None)).message == (
        "tier count is unknown (no topology artifact); 2 required"
    )
    # The statement lists what the requirement *is*, never the note.
    assert req.statement == "fabric has at least 2 switch tiers"


def test_topology_tiers_without_a_message_keeps_its_mechanical_reason():
    req = topology_tiers(2, scope="per_run", quantifier="all", unknown="satisfied")

    assert req.check(_Loader(True)).message == "fabric is single-tier; at least 2 required"


def test_topology_tiers_honours_unknown_unmet():
    req = topology_tiers(2, scope="per_run", quantifier="all", unknown="unmet")
    assert req.check(_Loader(None)).status == "unmet"


def test_custom_carries_its_own_statement_without_executing():
    req = custom(
        "buffers stayed below the noise floor",
        lambda loader: Outcome("finding", "peak 1024 bytes"),
        scope="chart",
        unknown="unmet",
        kind="run",
    )
    assert req.statement == "buffers stayed below the noise floor"


def test_a_finding_is_not_an_unmet_requirement():
    req = custom(
        "quiet buffers",
        lambda loader: Outcome("finding", "peak 1024 bytes"),
        scope="chart",
        unknown="unmet",
        kind="run",
    )
    assert req.check(None).status == "finding"


def test_outcome_message_defaults_to_empty_string():
    assert Outcome("satisfied").message == ""


def test_satisfied_singleton_is_a_satisfied_outcome():
    assert SATISFIED.status == "satisfied"


def test_requirement_is_frozen():
    req = columns_present("r.role", ["a"], scope="chart", unknown="unmet")
    with pytest.raises(AttributeError):
        req.scope = "report"  # type: ignore[misc]


def test_statement_is_readable_without_invoking_check():
    """A requirement lists and explains itself as data — never calling
    `check`, which is why a broken check (raises immediately) does not
    stop `statement` from being read."""
    req = custom(
        "always explodes",
        lambda x: (_ for _ in ()).throw(RuntimeError("must never run")),
        scope="chart",
        unknown="unmet",
        kind="run",
    )
    assert req.statement == "always explodes"
    assert req.scope == "chart"
    assert req.kind == "run"


def test_columns_present_carries_its_columns_for_listing():
    req = columns_present("r.role", ["a", "b"], scope="chart", unknown="unmet")
    assert req.columns == ("a", "b")


def test_columns_present_honours_unknown_policy_when_frame_is_none():
    """A `\"source\"`-kind check may be handed None (see source_available);
    with no frame at all, whether the columns are present is unknowable,
    so this must be judged by `unknown`, not raise or silently assume."""
    req_unmet = columns_present("r.role", ["a"], scope="chart", unknown="unmet")
    req_satisfied = columns_present("r.role", ["a"], scope="chart", unknown="satisfied")
    assert req_unmet.check(None).status == "unmet"
    assert req_satisfied.check(None).status == "satisfied"


def test_columns_present_with_empty_column_list_is_trivially_satisfied():
    req = columns_present("r.role", [], scope="chart", unknown="unmet")
    assert req.check(pd.DataFrame({"a": [1]})).status == "satisfied"


def test_source_available_is_unmet_when_frame_is_none_and_unknown_unmet():
    req = source_available("r.role", scope="chart", unknown="unmet")
    assert req.kind == "source"
    out = req.check(None)
    assert out.status == "unmet"
    assert "r.role" in out.message


def test_source_available_honours_unknown_satisfied():
    req = source_available("r.role", scope="chart", unknown="satisfied")
    assert req.check(None).status == "satisfied"


def test_source_available_is_satisfied_when_frame_present():
    req = source_available("r.role", scope="chart", unknown="unmet")
    assert req.check(pd.DataFrame({"a": [1]})).status == "satisfied"


def test_source_available_treats_an_empty_frame_as_no_data_unmet():
    """An empty frame is "no data", matching the report being ported
    (the replaced report's `df is None or df.empty`, at every one of its
    four render call sites) -- a chart
    whose source legitimately produced zero rows must fall back to its
    placeholder exactly as one whose source produced nothing at all."""
    req = source_available("r.role", scope="chart", unknown="unmet")
    assert req.check(pd.DataFrame()).status == "unmet"


def test_source_available_treats_an_empty_frame_as_no_data_honours_unknown_satisfied():
    req = source_available("r.role", scope="chart", unknown="satisfied")
    assert req.check(pd.DataFrame()).status == "satisfied"


def test_columns_present_disagrees_with_source_available_on_an_empty_frame():
    """columns_present and source_available answer different questions:
    an empty-but-present frame genuinely has whatever columns it has, so
    columns_present must stay satisfied here even though source_available
    treats the same frame as no data. Pinned so nobody later "harmonises"
    the two."""
    empty_with_column = pd.DataFrame({"a": []})
    assert (
        columns_present("r.role", ["a"], scope="chart", unknown="unmet")
        .check(empty_with_column)
        .status
        == "satisfied"
    )
    assert (
        source_available("r.role", scope="chart", unknown="unmet").check(empty_with_column).status
        == "unmet"
    )


_ROLE_NAME = "r.role"


def test_schema_conforms_is_satisfied_for_a_conforming_resolution():
    req = schema_conforms(_ROLE_NAME, scope="chart", unknown="unmet")
    assert req.kind == "resolution"
    resolution = RoleResolution(frame=pd.DataFrame({"a": [1]}), violations=[], source_name="x.y")
    assert req.check(resolution).status == "satisfied"


def test_schema_conforms_is_unmet_and_names_the_violation():
    req = schema_conforms(_ROLE_NAME, scope="chart", unknown="unmet")
    violation = SchemaViolation(kind="missing_column", column="a", detail="column 'a' is missing")
    resolution = RoleResolution(
        frame=pd.DataFrame({"b": [1]}), violations=[violation], source_name="x.y"
    )
    out = req.check(resolution)
    assert out.status == "unmet"
    assert "a" in out.message


def test_schema_conforms_is_unmet_on_adapter_error_not_merely_unknown():
    """A broken adapter must never be indistinguishable from absent data:
    it is always unmet, regardless of the requirement's `unknown` policy."""
    req = schema_conforms(_ROLE_NAME, scope="chart", unknown="satisfied")
    resolution = RoleResolution(
        frame=None, violations=[], source_name="x.y", adapter_error="adapter raised KeyError"
    )
    out = req.check(resolution)
    assert out.status == "unmet"
    assert "adapter" in out.message.lower()


def test_schema_conforms_honours_unknown_policy_when_no_data_and_no_adapter_error():
    req_unmet = schema_conforms(_ROLE_NAME, scope="chart", unknown="unmet")
    req_satisfied = schema_conforms(_ROLE_NAME, scope="chart", unknown="satisfied")
    no_data = RoleResolution(frame=None, violations=[], source_name=None)
    assert req_unmet.check(no_data).status == "unmet"
    assert req_satisfied.check(no_data).status == "satisfied"


def test_schema_conforms_can_be_listed_by_name_alone_without_a_registry():
    """A requirement must be inspectable without executing it: schema_conforms
    is constructible from a bare role name, with no RoleRegistry lookup and
    no RoleSpec in hand -- exactly the case where a role's publisher plugin
    may not be installed, which is when seeing it listed matters most."""
    req = schema_conforms("some.unregistered_role", scope="chart", unknown="unmet")
    assert req.statement == "role 'some.unregistered_role' conforms to its schema"
    assert req.columns == ()


def test_sweep_varies_is_unmet_when_dimension_is_constant():
    loader = RunDataLoader.from_manifest(
        {"metrics": {"sweep_results": [{"message_size_mb": 1}, {"message_size_mb": 1}]}}
    )
    req = sweep_varies("message_size_mb", scope="section", unknown="unmet")
    assert req.kind == "run"
    assert req.check(loader).status == "unmet"


def test_sweep_varies_is_satisfied_when_dimension_varies():
    loader = RunDataLoader.from_manifest(
        {"metrics": {"sweep_results": [{"message_size_mb": 1}, {"message_size_mb": 2}]}}
    )
    req = sweep_varies("message_size_mb", scope="section", unknown="unmet")
    assert req.check(loader).status == "satisfied"


def test_sweep_varies_honours_unknown_policy_when_no_sweep_results():
    loader = RunDataLoader.from_manifest({"metrics": {}})
    req = sweep_varies("message_size_mb", scope="section", unknown="satisfied")
    assert req.check(loader).status == "satisfied"
    req_unmet = sweep_varies("message_size_mb", scope="section", unknown="unmet")
    assert req_unmet.check(loader).status == "unmet"


def test_shared_workload_takes_no_scope_or_unknown_and_is_report_scoped():
    req = shared_workload()
    assert req.scope == "report"
    assert req.quantifier == "all"
    assert req.kind == "run"


def test_shared_workload_is_satisfied_when_manifest_names_a_workload():
    loader = RunDataLoader.from_manifest({"tags": {"workload": "trafficgen"}})
    assert shared_workload().check(loader).status == "satisfied"


def test_shared_workload_is_unmet_when_manifest_has_no_workload_tag():
    loader = RunDataLoader.from_manifest({"tags": {}})
    assert shared_workload().check(loader).status == "unmet"


def test_sources_py_requirements_field_accepts_a_requirement():
    """The Task 5 ruling: SourceSpec.requirements is list[Requirement],
    not list[Any] -- a real Requirement must fit in the field."""
    from fabricgym._reporting.sources import SourceSpec

    req = columns_present("r.role", ["a"], scope="chart", unknown="unmet")
    spec = SourceSpec(
        name="x.y",
        builder=lambda loader: pd.DataFrame({"a": [1]}),
        requirements=[req],
    )
    assert spec.requirements == [req]
    assert isinstance(spec.requirements[0], Requirement)


def test_source_kind_factories_name_their_binding():
    """`kind` says what shape `check` wants; `binding` says which source or
    role to build it from. An evaluator handed a bare list of requirements
    has no other way to tell which of an element's bindings each one is
    about."""
    assert source_available("v.qp", scope="chart", unknown="unmet").binding == "v.qp"
    assert columns_present("v.qp", ["a"], scope="chart", unknown="unmet").binding == "v.qp"
    assert schema_conforms("p.role", scope="chart", unknown="unmet").binding == "p.role"


def test_a_run_kind_requirement_needs_no_binding():
    assert topology_tiers(2, scope="section", quantifier="all", unknown="unmet").binding is None
    assert shared_workload().binding is None


@pytest.mark.parametrize("kind", ["source", "resolution"])
def test_a_non_run_kind_requirement_without_a_binding_is_rejected(kind):
    """Rejected at construction rather than accepted and then found
    unresolvable at evaluation time -- there would be nothing to build."""
    with pytest.raises(ValueError, match="must name the binding"):
        custom("nameless", lambda _x: SATISFIED, scope="chart", unknown="unmet", kind=kind)


def test_topology_tiers_counts_tiers():
    three = topology_tiers(3, scope="per_run", quantifier="all", unknown="satisfied")
    assert three.check(_Loader(2)).status == "unmet"
    assert three.check(_Loader(2)).message == "fabric has 2 tiers; at least 3 required"
    assert three.check(_Loader(3)).status == "satisfied"
    one = topology_tiers(1, scope="per_run", quantifier="all", unknown="satisfied")
    assert one.check(_Loader(1)).status == "satisfied"


def test_topology_tiers_refuses_fewer_than_one():
    with pytest.raises(ValueError, match="at least 1"):
        topology_tiers(0, scope="per_run", quantifier="all", unknown="satisfied")


def test_values_present_is_unmet_when_every_value_is_null():
    req = values_present("r.src", ["util"], scope="chart", unknown="unmet")
    out = req.check(pd.DataFrame({"util": [None, None], "x": [1, 2]}))
    assert out.status == "unmet"
    assert "util" in out.message


def test_values_present_is_satisfied_by_any_value_in_any_column():
    req = values_present("r.src", ["a", "b"], scope="chart", unknown="unmet")
    assert req.check(pd.DataFrame({"a": [None, None], "b": [None, 3.0]})).status == "satisfied"


def test_values_present_leaves_missing_columns_and_empty_frames_to_other_checks():
    req = values_present("r.src", ["a"], scope="chart", unknown="unmet")
    assert req.check(pd.DataFrame({"x": [1]})).status == "satisfied"
    assert req.check(pd.DataFrame({"a": []})).status == "satisfied"


def test_values_present_judges_no_frame_by_unknown():
    assert values_present("r.src", ["a"], unknown="unmet").check(None).status == "unmet"
    assert values_present("r.src", ["a"], unknown="satisfied").check(None).status == "satisfied"
