"""check(): refusal, degradation, findings, and builder-exception handling."""

import pandas as pd
import pytest

from fabricgym._domain.visualization import (
    CdfSpec,
    ExpandableTableSpec,
    TableColumnSpec,
)
from fabricgym._reporting.criteria import AtLeast, AtMost, Criterion, FromRole, FromSource
from fabricgym._reporting.report import Chart, Report, Section, WorkloadSlot
from fabricgym._reporting.requirements import (
    Outcome,
    custom,
    source_available,
    sweep_varies,
    topology_tiers,
)
from fabricgym._reporting.roles import RoleBinding, RoleRegistry, RoleSpec
from fabricgym._reporting.schema import Column, TableSchema
from fabricgym._reporting.sources import SourceRegistry, SourceSpec
from fabricgym._reporting.tables import default_source_registry

pytestmark = pytest.mark.unit

# Uses the fixtures in tests/unit/reporting/conftest.py: `sample_manifest`
# (a stored v3 run) and `tmp_run_dir`, plus the `StoredRun` fixtures built from
# them -- `single_size_run`, `single_tier_run`, `multi_tier_run`,
# `quiet_buffer_run`.

QUIET_BUFFER_FINDING = (
    "Queue telemetry present: no queue watermark exceeded the noise floor (peak observed: 1024 B)."
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _frame() -> pd.DataFrame:
    return pd.DataFrame({"latency_ns": [1.0, 2.0, 3.0]})


def _spec(*, role: str | None = None, source: str | None = None) -> CdfSpec:
    return CdfSpec(title="t", role=role, source=source, columns=["latency_ns"], x_axis="latency_ns")


def _static_source(name: str, frame: pd.DataFrame | None, **kwargs) -> SourceSpec:
    """A source whose builder always hands back ``frame``."""
    return SourceSpec(name=name, builder=lambda _loader: frame, **kwargs)


def _quiet_buffers_finding():
    """The ported buffer-occupancy predicate, as a run-kind requirement.

    ``build_queue_watermarks`` returns ``None`` precisely when no queue
    crossed the noise floor, so the predicate must read the unfiltered peak
    off raw telemetry (``prepare.queue_watermark_peak``) rather than the
    built source -- see docs/site/contributing/design/reporting.md#kinds.
    """
    from fabricgym._reporting.buffer_counters import BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES
    from fabricgym._reporting.prepare import queue_watermark_peak

    def check(loader) -> Outcome:
        peak = queue_watermark_peak(loader)
        if peak is None or peak >= BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES:
            return Outcome("satisfied")
        return Outcome(
            "finding",
            "Queue telemetry present: no queue watermark exceeded the noise "
            f"floor (peak observed: {peak:.0f} B).",
        )

    return custom(
        "no queue crossed the congestion noise floor",
        check,
        scope="chart",
        unknown="satisfied",
        kind="run",
    )


# ---------------------------------------------------------------------------
# The five cases the brief names
# ---------------------------------------------------------------------------


def test_report_scoped_unmet_requirement_refuses_and_names_it(single_size_run):
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[],
        requires=[sweep_varies("message_size_mb", scope="report", unknown="unmet")],
    )
    compat = check(report, [single_size_run])
    assert compat.refusals
    assert "message_size_mb" in compat.refusals[0]


def test_section_scoped_unmet_requirement_degrades_rather_than_refusing(single_tier_run):
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[
            Section(
                key="uplinks",
                title="Uplinks",
                per_fabric=False,
                requires=[
                    topology_tiers(2, scope="section", quantifier="all", unknown="satisfied")
                ],
            )
        ],
    )
    compat = check(report, [single_tier_run])

    assert compat.refusals == []
    assert [(e.key, e.run, e.status) for e in compat.elements] == [
        ("uplinks", None, "unmet"),
    ]
    assert "single-tier" in compat.elements[0].message


def test_per_run_scope_degrades_only_the_single_tier_run(single_tier_run, multi_tier_run):
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[
            Section(
                key="uplinks",
                title="Uplinks",
                per_fabric=True,
                requires=[
                    topology_tiers(2, scope="per_run", quantifier="all", unknown="satisfied")
                ],
            )
        ],
    )
    compat = check(report, [multi_tier_run, single_tier_run])

    assert compat.refusals == []
    assert [(e.key, e.run, e.status) for e in compat.elements] == [
        ("uplinks", "clos-8h", "render"),
        ("uplinks", "flat-4h", "unmet"),
    ]
    assert [e.run for e in compat.unmet] == ["flat-4h"]


def test_a_finding_is_not_counted_as_a_gap(quiet_buffer_run):
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[
            Section(
                key="buffers",
                title="Buffer Occupancy",
                per_fabric=True,
                charts=[
                    Chart(
                        id="watermark",
                        chart=CdfSpec(
                            title="Queue Watermark",
                            source="fabricgym.queue_watermarks",
                            columns=["watermark_bytes"],
                            x_axis="watermark_bytes",
                        ),
                        requires=[_quiet_buffers_finding()],
                    )
                ],
            )
        ],
    )
    compat = check(report, [quiet_buffer_run])

    assert compat.refusals == []
    statuses = [(e.key, e.run, e.status) for e in compat.elements]
    assert statuses == [("watermark", "clos-8h", "finding")]
    assert compat.unmet == []
    assert [e.key for e in compat.findings] == ["watermark"]
    assert QUIET_BUFFER_FINDING in compat.findings[0].message


def _raising_source(name: str = "mine.refuses") -> SourceSpec:
    """A source whose builder refuses every run it is handed, the way a
    plugin source refuses stored values it cannot interpret."""

    def build(_loader):
        raise RuntimeError("stored bandwidth would double-count")

    return SourceSpec(name=name, builder=build)


def test_raising_builder_becomes_a_named_refusal(stored_run):
    """A builder that raises surfaces from check(), not render."""
    from fabricgym._reporting.resolve import check

    report = _chart_report(per_fabric=False, source_name="mine.refuses")
    compat = check(report, [stored_run], extra_sources=[_raising_source()])

    assert len(compat.refusals) == 1
    assert "mine.refuses" in compat.refusals[0]
    assert "double-count" in compat.refusals[0]


# ---------------------------------------------------------------------------
# StoredRun
# ---------------------------------------------------------------------------


def test_run_from_dir_exposes_label_loader_and_manifest(tmp_run_dir):
    from fabricgym._reporting.resolve import StoredRun

    run = StoredRun.from_dir(tmp_run_dir)
    assert run.label == "clos-8h"
    assert run.loader.run_path == tmp_run_dir
    assert run.manifest["run_name"] == "trial-a"


def test_run_from_dir_accepts_an_explicit_label(tmp_run_dir):
    from fabricgym._reporting.resolve import StoredRun

    assert StoredRun.from_dir(tmp_run_dir, label="baseline").label == "baseline"


def test_run_from_result_points_at_enabling_storage():
    """A `TrialRunResult` with the default `storage=None` has no run
    directory and no manifest, and every artifact path resolves against
    `run_path` -- so this constructor refuses rather than half-working."""
    from fabricgym._reporting.resolve import StoredRun

    with pytest.raises(NotImplementedError) as exc:
        StoredRun.from_result(object())
    assert "storage" in str(exc.value)
    assert "StoredRun.from_dir" in str(exc.value)


def test_duplicate_topology_names_get_distinct_run_labels(sample_manifest, write_run):
    """Two runs of the same fabric must not share one label: every element
    status and criterion verdict names its run, and two identical names
    make "which run failed?" unanswerable."""
    from fabricgym._reporting.resolve import StoredRun, check

    first = StoredRun.from_dir(write_run(sample_manifest, name="run-a"))
    second = StoredRun.from_dir(write_run(sample_manifest, name="run-b"))

    report = Report(
        id="m.r",
        title="T",
        sections=[
            Section(
                key="s",
                title="S",
                per_fabric=False,
                requires=[
                    topology_tiers(2, scope="per_run", quantifier="all", unknown="unmet"),
                ],
            )
        ],
    )
    compat = check(report, [first, second])
    labels = [e.run for e in compat.elements]
    assert labels == ["clos-8h (run-a)", "clos-8h (run-b)"]
    assert len(set(labels)) == 2


# ---------------------------------------------------------------------------
# eligible_sources
# ---------------------------------------------------------------------------


def test_eligible_sources_includes_the_core_builtins(stored_run):
    from fabricgym._reporting.resolve import eligible_sources

    names = eligible_sources(stored_run, source_registry=default_source_registry, extra=[])
    assert "fabricgym.interface_rates" in names
    assert "fabricgym.queue_watermarks" in names


def test_eligible_sources_includes_the_workload_tags_plugin_sources(sample_manifest, write_run):
    """The plugin named in `tags.workload` publishes into the same registry;
    its sources become eligible for that run and no other."""
    from fabricgym._reporting.resolve import StoredRun, eligible_sources

    sample_manifest.setdefault("tags", {})["workload"] = "trafficgen"
    run = StoredRun.from_dir(write_run(sample_manifest, name="trafficgen-run"))

    registry = SourceRegistry()
    registry.register(_static_source("fabricgym.core_table", _frame()))
    registry.register(_static_source("acme.trafficgen.qp", _frame()))
    registry.register(_static_source("othervendor.widget.qp", _frame()))

    names = eligible_sources(run, source_registry=registry, extra=[])
    assert names == ["fabricgym.core_table", "acme.trafficgen.qp"]


def test_eligible_sources_excludes_plugin_sources_without_the_matching_tag(stored_run):
    from fabricgym._reporting.resolve import eligible_sources

    registry = SourceRegistry()
    registry.register(_static_source("acme.trafficgen.qp", _frame()))
    assert eligible_sources(stored_run, source_registry=registry, extra=[]) == []


def test_eligible_sources_includes_report_registered_extras(stored_run):
    from fabricgym._reporting.resolve import eligible_sources

    extra = _static_source("mine.report.table", _frame())
    registry = SourceRegistry()
    registry.register(extra)
    names = eligible_sources(stored_run, source_registry=registry, extra=[extra])
    assert names == ["mine.report.table"]


def test_eligible_sources_drops_a_name_the_registry_does_not_have(stored_run):
    """`resolve_role` raises `UnknownSourceError` for any unregistered name
    in the list it is handed, so every name returned here must resolve --
    an extra that was never registered is dropped, not passed through to
    kill the whole report."""
    from fabricgym._reporting.resolve import eligible_sources

    registered = _static_source("mine.report.table", _frame())
    registry = SourceRegistry()
    registry.register(registered)
    names = eligible_sources(
        stored_run,
        source_registry=registry,
        extra=[registered, _static_source("mine.report.unregistered", _frame())],
    )
    assert names == ["mine.report.table"]


def test_a_stale_source_name_does_not_kill_the_report(stored_run):
    """Defence in depth for the same hazard: even handed a registry that
    cannot resolve a name, resolution degrades the bound element instead of
    letting `UnknownSourceError` escape `check`."""
    from fabricgym._reporting.resolve import resolve_binding

    frame, violations = resolve_binding(
        "nobody.publishes.this",
        stored_run,
        source_registry=SourceRegistry(),
        role_registry=RoleRegistry(),
        sources=["nobody.publishes.this"],
    )
    assert frame is None
    assert violations == []


# ---------------------------------------------------------------------------
# resolve_binding
# ---------------------------------------------------------------------------


def test_resolve_binding_builds_a_source(stored_run):
    from fabricgym._reporting.resolve import resolve_binding

    registry = SourceRegistry()
    registry.register(_static_source("mine.t", _frame()))
    frame, violations = resolve_binding(
        "mine.t",
        stored_run,
        source_registry=registry,
        role_registry=RoleRegistry(),
        sources=["mine.t"],
    )
    assert frame is not None and list(frame.columns) == ["latency_ns"]
    assert violations == []


def test_resolve_binding_reports_a_roles_schema_violations(stored_run):
    from fabricgym._reporting.resolve import resolve_binding

    roles = RoleRegistry()
    roles.register(
        RoleSpec(
            name="p.latency",
            version="1",
            schema=TableSchema(columns=[Column(name="latency_avg_ns", dtype=float)]),
        )
    )
    registry = SourceRegistry()
    registry.register(
        _static_source("mine.t", _frame(), provides=[RoleBinding("p.latency")]),
    )
    frame, violations = resolve_binding(
        "p.latency",
        stored_run,
        source_registry=registry,
        role_registry=roles,
        sources=["mine.t"],
    )
    assert frame is not None
    assert [v.kind for v in violations] == ["missing_column"]


def test_resolve_binding_wraps_a_raising_builder_in_source_build_error(stored_run):
    from fabricgym._reporting.resolve import SourceBuildError, resolve_binding

    def boom(_loader):
        raise RuntimeError("the CSV was truncated")

    registry = SourceRegistry()
    registry.register(SourceSpec(name="mine.t", builder=boom))
    with pytest.raises(SourceBuildError) as exc:
        resolve_binding(
            "mine.t",
            stored_run,
            source_registry=registry,
            role_registry=RoleRegistry(),
            sources=["mine.t"],
        )
    assert exc.value.source == "mine.t"
    assert exc.value.run == "clos-8h"
    assert "the CSV was truncated" in str(exc.value)


def test_resolve_binding_resolves_a_legacy_source_key_slug(stored_run):
    """`source_key=` binds a bare canonical-table slug, which predates the
    qualified registry and must keep resolving."""
    from fabricgym._reporting.resolve import resolve_binding

    frame, violations = resolve_binding(
        "fabric_summary",
        stored_run,
        source_registry=default_source_registry,
        role_registry=RoleRegistry(),
        sources=default_source_registry.names(),
    )
    assert frame is not None and not frame.empty
    assert violations == []


# ---------------------------------------------------------------------------
# Scoping and quantifiers
# ---------------------------------------------------------------------------


def _chart_report(*, per_fabric: bool, source_name: str, requires=()) -> Report:
    return Report(
        id="m.r",
        title="T",
        sections=[
            Section(
                key="s",
                title="S",
                per_fabric=per_fabric,
                charts=[
                    Chart(
                        id="c",
                        chart=_spec(source=source_name),
                        placeholder="Nothing measured.",
                        requires=list(requires),
                    )
                ],
            )
        ],
    )


def test_a_satisfied_chart_renders_and_is_keyed_by_its_chart_id(stored_run):
    from fabricgym._reporting.resolve import check

    report = _chart_report(per_fabric=False, source_name="mine.t")
    compat = check(report, [stored_run], extra_sources=[_static_source("mine.t", _frame())])
    assert compat.refusals == []
    assert [(e.key, e.run, e.status) for e in compat.elements] == [("c", None, "render")]


def test_a_chart_in_a_per_fabric_section_gets_one_status_per_run(single_tier_run, multi_tier_run):
    """A per-fabric section renders one item per fabric, so each fabric's
    item degrades on its own -- one status per (chart, run)."""
    from fabricgym._reporting.resolve import check

    report = _chart_report(per_fabric=True, source_name="mine.t")

    def only_multi_tier(loader):
        return _frame() if loader.is_single_tier() is False else None

    compat = check(
        report,
        [multi_tier_run, single_tier_run],
        extra_sources=[SourceSpec(name="mine.t", builder=only_multi_tier)],
    )
    assert [(e.key, e.run, e.status) for e in compat.elements] == [
        ("c", "clos-8h", "render"),
        ("c", "flat-4h", "unmet"),
    ]
    assert compat.elements[1].message == "Nothing measured."


def test_a_chart_in_a_combined_section_gets_one_status_for_the_run_set(
    single_tier_run, multi_tier_run
):
    """A combined section renders one chart over the concatenated table, so
    one status covers the whole run set -- and an `all`-quantified
    availability requirement that any run fails degrades that one chart."""
    from fabricgym._reporting.resolve import check

    report = _chart_report(per_fabric=False, source_name="mine.t")

    def only_multi_tier(loader):
        return _frame() if loader.is_single_tier() is False else None

    compat = check(
        report,
        [multi_tier_run, single_tier_run],
        extra_sources=[SourceSpec(name="mine.t", builder=only_multi_tier)],
    )
    assert [(e.key, e.run, e.status) for e in compat.elements] == [("c", None, "unmet")]


def test_all_quantified_requirement_degrades_when_any_run_fails(single_tier_run, multi_tier_run):
    """`quantifier="all"` is `Requirement`'s documented "every run must
    satisfy" reading, so a mixed run set degrades the element."""
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[
            Section(
                key="s",
                title="S",
                per_fabric=False,
                requires=[
                    topology_tiers(2, scope="section", quantifier="all", unknown="satisfied")
                ],
            )
        ],
    )
    compat = check(report, [multi_tier_run, single_tier_run])
    assert [(e.key, e.status) for e in compat.elements] == [("s", "unmet")]


def test_any_quantified_requirement_degrades_only_when_every_run_fails(
    single_tier_run, multi_tier_run
):
    """`quantifier="any"` is the reading that reproduces the ported
    section-level collapse (`all(loader.is_single_tier() is True ...)`):
    the section stands as long as one run has the tiers, and collapses only
    when every run fails."""
    from fabricgym._reporting.resolve import check

    def _report(quantifier):
        return Report(
            id="m.r",
            title="T",
            sections=[
                Section(
                    key="s",
                    title="S",
                    per_fabric=False,
                    requires=[
                        topology_tiers(
                            2, scope="section", quantifier=quantifier, unknown="satisfied"
                        )
                    ],
                )
            ],
        )

    mixed = check(_report("any"), [multi_tier_run, single_tier_run])
    assert [(e.key, e.status) for e in mixed.elements] == [("s", "render")]

    every = check(_report("any"), [single_tier_run])
    assert [(e.key, e.status) for e in every.elements] == [("s", "unmet")]


def test_a_workload_slot_contributes_no_elements(stored_run):
    """A slot's charts are not known at definition time, so it declares and
    derives nothing for check() to classify."""
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r", title="T", sections=[WorkloadSlot(key="diag", title="Workload Diagnostics")]
    )
    compat = check(report, [stored_run])
    assert compat.refusals == []
    assert compat.elements == []


# ---------------------------------------------------------------------------
# Cost ordering
# ---------------------------------------------------------------------------


def test_a_manifest_only_report_requirement_refuses_before_any_source_is_built(
    single_size_run,
):
    """The one guaranteed cheap path: a report-scoped `kind="run"`
    requirement reads only the manifest, so an unmet one refuses without
    building a single source."""
    from fabricgym._reporting.resolve import check

    built: list[str] = []

    def spy(_loader):
        built.append("mine.t")
        return _frame()

    report = _chart_report(per_fabric=False, source_name="mine.t")
    refusing = Report(
        id=report.id,
        title=report.title,
        sections=report.sections,
        requires=[sweep_varies("message_size_mb", scope="report", unknown="unmet")],
    )
    compat = check(
        refusing, [single_size_run], extra_sources=[SourceSpec(name="mine.t", builder=spy)]
    )
    assert compat.refusals
    assert built == []
    assert compat.elements == []


# ---------------------------------------------------------------------------
# Criteria
# ---------------------------------------------------------------------------


def test_criteria_are_evaluated_through_resolve_binding(stored_run):
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[],
        criteria=[
            Criterion(
                id="lat",
                statement="mean latency is at most 2ns",
                value=FromSource(source="mine.t", column="latency_ns", agg="mean"),
                bound=AtMost(2.0),
            )
        ],
    )
    compat = check(report, [stored_run], extra_sources=[_static_source("mine.t", _frame())])
    assert [(c.id, c.run, c.status, c.value) for c in compat.criteria] == [
        ("lat", "clos-8h", "pass", 2.0)
    ]


def test_a_criterion_on_a_missing_source_is_unevaluable_not_failed(stored_run):
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[],
        criteria=[
            Criterion(
                id="lat",
                statement="mean latency is at most 2ns",
                value=FromSource(source="nobody.publishes.this", column="x", agg="mean"),
                bound=AtMost(2.0),
            )
        ],
    )
    compat = check(report, [stored_run])
    assert [c.status for c in compat.criteria] == ["unevaluable"]


# ---------------------------------------------------------------------------
# Untried inputs
# ---------------------------------------------------------------------------


def test_an_empty_run_list_is_refused_rather_than_vacuously_satisfied():
    """`all()` over no runs is `True`, which would let a report with no
    runs at all pass every requirement it declares. Refuse instead."""
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[],
        requires=[sweep_varies("message_size_mb", scope="report", unknown="unmet")],
    )
    compat = check(report, [])
    assert compat.refusals == ["no runs to check this report against"]
    assert compat.elements == []
    assert compat.criteria == []


def test_a_report_with_no_requirements_at_all_is_clean(stored_run):
    from fabricgym._reporting.resolve import check

    compat = check(Report(id="m.r", title="T", sections=[]), [stored_run])
    assert compat.refusals == []
    assert compat.elements == []
    assert compat.criteria == []
    assert compat.unmet == []
    assert compat.findings == []


def test_a_requirement_whose_check_raises_becomes_unmet_not_a_crash(stored_run):
    from fabricgym._reporting.resolve import check

    exploding = custom(
        "always explodes",
        lambda _loader: (_ for _ in ()).throw(RuntimeError("predicate bug")),
        scope="section",
        unknown="unmet",
        kind="run",
    )
    report = Report(
        id="m.r",
        title="T",
        sections=[Section(key="s", title="S", per_fabric=False, requires=[exploding])],
    )
    compat = check(report, [stored_run])
    assert [(e.key, e.status) for e in compat.elements] == [("s", "unmet")]
    assert "predicate bug" in compat.elements[0].message


def test_a_chart_bound_to_a_role_no_source_provides_degrades(stored_run):
    """No eligible source claims the role, so the chart renders its
    placeholder and is listed as a gap -- one mechanism, not two."""
    from fabricgym._reporting.resolve import check

    roles = RoleRegistry()
    roles.register(
        RoleSpec(
            name="p.latency",
            version="1",
            schema=TableSchema(columns=[Column(name="latency_ns", dtype=float)]),
        )
    )
    report = Report(
        id="m.r",
        title="T",
        sections=[
            Section(
                key="s",
                title="S",
                per_fabric=False,
                charts=[
                    Chart(
                        id="c",
                        chart=_spec(role="p.latency"),
                        placeholder="No latency provider installed.",
                    )
                ],
            )
        ],
    )
    compat = check(report, [stored_run], role_registry=roles)
    assert compat.refusals == []
    assert [(e.key, e.status) for e in compat.elements] == [("c", "unmet")]
    assert compat.elements[0].message == "No latency provider installed."


def test_a_chart_bound_to_a_role_registered_nowhere_degrades(stored_run):
    """An unregistered role must degrade the one element bound to it, the
    same as a role with no provider -- `schema_conforms` takes a role
    *name* precisely so no registry question can kill the report."""
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[
            Section(
                key="s",
                title="S",
                per_fabric=False,
                charts=[
                    Chart(
                        id="c",
                        chart=_spec(role="nobody.publishes.this"),
                        placeholder="Role not installed.",
                    )
                ],
            )
        ],
    )
    compat = check(report, [stored_run], role_registry=RoleRegistry())
    assert compat.refusals == []
    assert [(e.key, e.status) for e in compat.elements] == [("c", "unmet")]


def test_a_report_scoped_source_requirement_refuses_after_the_source_is_built(stored_run):
    """A report-scoped requirement that needs a built frame cannot run on
    the manifest-only fast path, but its unmet outcome is still a refusal."""
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[],
        requires=[source_available("mine.t", scope="report", unknown="unmet")],
    )
    compat = check(report, [stored_run], extra_sources=[_static_source("mine.t", None)])
    assert len(compat.refusals) == 1
    assert "mine.t" in compat.refusals[0]


def _widget_report() -> Report:
    return Report(
        id="m.r",
        title="T",
        sections=[],
        requires=[source_available("acme.widget.summary", scope="report", unknown="unmet")],
    )


def _counting_source(name: str, calls: list[str]) -> SourceSpec:
    def build(_loader):
        calls.append(name)
        return _frame()

    return SourceSpec(name=name, builder=build)


def _workload_run(sample_manifest, write_run, workload: str):
    from fabricgym._reporting.resolve import StoredRun

    sample_manifest.setdefault("tags", {})["workload"] = workload
    return StoredRun.from_dir(write_run(sample_manifest, name=f"{workload}-run"))


def test_plugin_source_not_eligible_for_another_workload_yields_no_frame(
    sample_manifest, write_run
):
    """A directly bound plugin source is eligible only for runs of the
    workload that publishes it; for any other run it degrades exactly as
    an unregistered binding does, and the builder never runs."""
    from fabricgym._reporting.resolve import check

    run = _workload_run(sample_manifest, write_run, "other")
    calls: list[str] = []
    registry = SourceRegistry()
    registry.register(_counting_source("acme.widget.summary", calls))

    compat = check(_widget_report(), [run], source_registry=registry)
    assert len(compat.refusals) == 1
    assert "acme.widget.summary" in compat.refusals[0]
    assert calls == []


def test_plugin_source_eligible_for_its_workload_builds(sample_manifest, write_run):
    from fabricgym._reporting.resolve import check

    run = _workload_run(sample_manifest, write_run, "widget")
    calls: list[str] = []
    registry = SourceRegistry()
    registry.register(_counting_source("acme.widget.summary", calls))

    compat = check(_widget_report(), [run], source_registry=registry)
    assert compat.refusals == []
    assert calls == ["acme.widget.summary"]


def test_report_extra_source_is_eligible_for_any_run(sample_manifest, write_run):
    from fabricgym._reporting.resolve import check

    run = _workload_run(sample_manifest, write_run, "other")
    calls: list[str] = []
    extra = _counting_source("acme.widget.summary", calls)

    compat = check(_widget_report(), [run], extra_sources=[extra])
    assert compat.refusals == []
    assert calls == ["acme.widget.summary"]


def test_two_sources_claiming_one_role_is_an_authoring_conflict(stored_run):
    """`resolve_role` raises `AmbiguousRoleError` for two providers of one
    role -- an authoring conflict with no safe default, so it must reach
    the caller rather than degrade silently."""
    from fabricgym._reporting.resolve import resolve_binding
    from fabricgym._reporting.roles import AmbiguousRoleError

    roles = RoleRegistry()
    roles.register(RoleSpec(name="p.latency", version="1", schema=TableSchema(columns=[])))
    registry = SourceRegistry()
    registry.register(_static_source("a.t", _frame(), provides=[RoleBinding("p.latency")]))
    registry.register(_static_source("b.t", _frame(), provides=[RoleBinding("p.latency")]))
    with pytest.raises(AmbiguousRoleError):
        resolve_binding(
            "p.latency",
            stored_run,
            source_registry=registry,
            role_registry=roles,
            sources=["a.t", "b.t"],
        )


def test_runs_sharing_an_explicit_label_are_refused(sample_manifest, write_run):
    """`dedupe_topology_names` fixes same-fabric collisions on its own, so a
    surviving duplicate means the caller passed one `label=` twice. Every
    status names its run and the resolution cache is keyed by label, so
    continuing would attribute one run's results to another."""
    from fabricgym._reporting.resolve import StoredRun, check

    first = StoredRun.from_dir(write_run(sample_manifest, name="run-a"), label="baseline")
    second = StoredRun.from_dir(write_run(sample_manifest, name="run-b"), label="baseline")

    compat = check(Report(id="m.r", title="T", sections=[]), [first, second])
    assert compat.refusals == [
        "runs share a label, which makes results unattributable: ['baseline']"
    ]
    assert compat.elements == []


def test_runs_in_identically_named_directories_are_refused(sample_manifest, write_run):
    """Disambiguation appends each run's directory name, so two runs in
    identically-named directories still share a label -- they genuinely
    cannot be told apart, so they are refused rather than papered over.
    The refusal is stable across repeat calls because
    `dedupe_topology_names` is idempotent."""
    from fabricgym._reporting.resolve import StoredRun, check

    first = StoredRun.from_dir(write_run(sample_manifest, name="a/run"))
    second = StoredRun.from_dir(write_run(sample_manifest, name="b/run"))
    report = Report(id="m.r", title="T", sections=[])

    expected = ["runs share a label, which makes results unattributable: ['clos-8h (run)']"]
    assert check(report, [first, second]).refusals == expected
    assert check(report, [first, second]).refusals == expected


def test_a_duplicate_directory_name_elsewhere_does_not_refuse_a_disambiguable_pair(
    sample_manifest, write_run
):
    """The colliding topology names sit in distinct directories, so they
    disambiguate cleanly; a third run reusing one of those directory names
    is irrelevant because its own topology name does not collide. Refusing
    this set would reject a perfectly valid comparison."""
    import copy

    from fabricgym._reporting.resolve import StoredRun, check

    flat = copy.deepcopy(sample_manifest)
    flat["topology"]["name"] = "flat-4h"
    runs = [
        StoredRun.from_dir(write_run(sample_manifest, name="a/run-1")),
        StoredRun.from_dir(write_run(sample_manifest, name="a/run-2")),
        StoredRun.from_dir(write_run(flat, name="b/run-2")),
    ]

    compat = check(Report(id="m.r", title="T", sections=[]), runs)
    assert compat.refusals == []
    labels = [run.label for run in runs]
    assert labels == ["clos-8h (run-1)", "clos-8h (run-2)", "flat-4h (run-2)"]
    assert len(set(labels)) == 3


def test_the_same_sweep_requirement_is_satisfied_by_a_multi_size_run(stored_run):
    """The counterpart to `test_report_scoped_unmet_requirement_refuses_and_names_it`.

    Without this the single-size fixture is inert: an unmet verdict proves
    nothing if the requirement is unmet on every run. `message_size_mb` is
    the key a real stored manifest uses -- `message_size` matches nothing
    and is silently unmet everywhere, which is what made the original pair
    of tests pass for the wrong reason.
    """
    from fabricgym._reporting.resolve import check

    report = Report(
        id="m.r",
        title="T",
        sections=[],
        requires=[sweep_varies("message_size_mb", scope="report", unknown="unmet")],
    )
    assert check(report, [stored_run]).refusals == []


def test_two_criteria_on_one_name_with_different_kinds_read_their_own_frames(stored_run):
    """A source and a role may share a stem by design, so a report can hold
    a FromRole and a FromSource on one name. Keying resolution by name
    alone collapsed them and served both from whichever kind won -- a
    verdict computed from the wrong frame, which is worse than an error."""
    from fabricgym._reporting.resolve import check

    roles = RoleRegistry()
    roles.register(RoleSpec(name="dual", version="1", schema=TableSchema(columns=[])))

    role_frame = pd.DataFrame({"v": [1.0]})
    source_frame = pd.DataFrame({"v": [1000.0]})
    provider = _static_source("prov.role_side", role_frame, provides=[RoleBinding("dual")])
    plain = _static_source("dual", source_frame)

    report = Report(
        id="m.r",
        title="T",
        sections=[],
        criteria=[
            Criterion(
                id="from-role",
                statement="role side is small",
                value=FromRole(role="dual", column="v", agg="max"),
                bound=AtMost(10.0),
            ),
            Criterion(
                id="from-source",
                statement="source side is large",
                value=FromSource(source="dual", column="v", agg="max"),
                bound=AtLeast(100.0),
            ),
        ],
    )
    compat = check(report, [stored_run], extra_sources=[provider, plain], role_registry=roles)
    assert [(c.id, c.status, c.value) for c in compat.criteria] == [
        ("from-role", "pass", 1.0),
        ("from-source", "pass", 1000.0),
    ]
    assert [c.run for c in compat.criteria] == ["clos-8h", "clos-8h"]


def test_an_expandable_table_binding_one_name_as_both_kinds_builds_both_frames():
    """Same collapse, the chart-spec side: an ExpandableTableSpec whose
    summary binds a source and whose detail binds a role of the same name
    names two different tables, and keying by name would leave one
    unbuilt."""
    from fabricgym._reporting.resolve import _binding_kinds, _binding_pairs

    spec = ExpandableTableSpec(
        title="t",
        source="dual",
        columns=[TableColumnSpec(col="v", label="V")],
        row_key_column="v",
        detail=CdfSpec(title="d", role="dual", columns=["v"], x_axis="v"),
        detail_filter_column="v",
    )
    assert _binding_pairs(spec) == [("dual", "source"), ("dual", "role")]
    # The name lookup a requirement's bare `binding` goes through keeps the
    # summary's kind, since derivation merges same-named bindings.
    assert _binding_kinds(spec) == {"dual": "source"}


def test_a_crashed_adapter_is_reported_instead_of_the_no_data_placeholder(stored_run):
    """`derive_requirements` emits source_available before schema_conforms,
    so emission order would report a provider whose adapter raised as the
    chart's bland placeholder and drop `adapter_error` entirely. The
    message is chosen by how diagnostic it is instead, and every unmet
    reason is kept."""
    from fabricgym._reporting.resolve import check

    roles = RoleRegistry()
    roles.register(
        RoleSpec(
            name="p.latency",
            version="1",
            schema=TableSchema(columns=[Column(name="latency_ns", dtype=float)]),
        )
    )

    def boom(_frame: pd.DataFrame) -> pd.DataFrame:
        raise KeyError("renamed a column that isn't there")

    provider = _static_source("prov.qp", _frame(), provides=[RoleBinding("p.latency", adapt=boom)])
    report = Report(
        id="m.r",
        title="T",
        sections=[
            Section(
                key="s",
                title="S",
                per_fabric=False,
                charts=[
                    Chart(
                        id="c",
                        chart=_spec(role="p.latency"),
                        placeholder="Data not available.",
                    )
                ],
            )
        ],
    )
    compat = check(report, [stored_run], extra_sources=[provider], role_registry=roles)
    (status,) = compat.elements
    assert status.status == "unmet"
    assert "adapter" in status.message and "renamed a column" in status.message
    # Nothing is discarded: the placeholder and column reasons are still
    # carried, just not chosen for the single rendered slot.
    assert status.message == status.unmet_messages[0]
    assert "Data not available." in status.unmet_messages


def test_a_rendering_element_carries_no_unmet_messages(stored_run):
    from fabricgym._reporting.resolve import check

    report = _chart_report(per_fabric=False, source_name="mine.t")
    compat = check(report, [stored_run], extra_sources=[_static_source("mine.t", _frame())])
    assert [(e.status, e.unmet_messages) for e in compat.elements] == [("render", ())]


def test_two_runs_failing_one_builder_give_two_refusals(sample_manifest, write_run):
    """The refusal names the run as well as the source, so per-run detail
    survives -- only byte-identical messages collapse."""
    import copy

    from fabricgym._reporting.resolve import StoredRun, check

    runs = []
    for name in ("fabric-a", "fabric-b"):
        manifest = copy.deepcopy(sample_manifest)
        manifest["topology"]["name"] = name
        runs.append(StoredRun.from_dir(write_run(manifest, name=name)))

    report = _chart_report(per_fabric=False, source_name="mine.refuses")
    compat = check(report, runs, extra_sources=[_raising_source()])
    assert len(compat.refusals) == 2
    assert all("mine.refuses" in r for r in compat.refusals)
    assert sorted(r.split("for run ")[1].split(":")[0] for r in compat.refusals) == [
        "'fabric-a'",
        "'fabric-b'",
    ]


def test_custom_can_declare_a_quantifier():
    """`"any"` is the reading that reproduces the ported section collapse,
    so a hand-written section requirement must be able to say it without
    constructing `Requirement` directly."""
    from fabricgym._reporting.requirements import Outcome as _Outcome

    req = custom(
        "at least one run has it",
        lambda _loader: _Outcome("satisfied"),
        scope="section",
        unknown="unmet",
        kind="run",
        quantifier="any",
    )
    assert req.quantifier == "any"
    assert (
        custom(
            "default",
            lambda _loader: _Outcome("satisfied"),
            scope="section",
            unknown="unmet",
            kind="run",
        ).quantifier
        == "all"
    )
