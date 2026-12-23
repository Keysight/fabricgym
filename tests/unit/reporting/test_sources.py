"""Source registry: registration, lookup, grain, duplicate rejection."""

import pandas as pd
import pytest

from fabricgym._reporting.roles import RoleBinding
from fabricgym._reporting.sources import (
    DuplicateSourceError,
    Need,
    SourceRegistry,
    SourceSpec,
    UnknownSourceError,
)

pytestmark = pytest.mark.unit


def _spec(name: str, **kw) -> SourceSpec:
    return SourceSpec(name=name, builder=lambda loader: pd.DataFrame({"a": [1]}), **kw)


def test_register_then_get_round_trips():
    reg = SourceRegistry()
    spec = _spec("x.y")
    reg.register(spec)
    assert reg.get("x.y") is spec


def test_unknown_source_names_the_registered_set():
    reg = SourceRegistry()
    reg.register(_spec("x.y"))
    with pytest.raises(UnknownSourceError) as exc:
        reg.get("x.missing")
    assert "x.y" in str(exc.value)


def test_duplicate_registration_is_rejected():
    reg = SourceRegistry()
    reg.register(_spec("x.y"))
    with pytest.raises(DuplicateSourceError):
        reg.register(_spec("x.y"))


def test_default_grain_is_run_and_trial_is_expressible():
    assert _spec("x.y").grain == "run"
    assert _spec("x.z", grain="trial").grain == "trial"


def test_core_registers_only_telemetry_sources():
    """Core's canonical tables describe the fabric, never a collective (spec
    D1): the five telemetry sources and the stored-sweep fabric summary.

    Read in a cold subprocess, before any ``discover()``: in this session an
    earlier test may already have discovered entry-point sources into the
    same registry, and those are not what ``tables.py`` registers.
    """
    import json
    import subprocess
    import sys

    code = (
        "import json;"
        "from fabricgym._reporting.tables import default_source_registry;"
        "print(json.dumps(default_source_registry.names()))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True, timeout=60
    )
    assert json.loads(out.stdout) == [
        "fabricgym.fabric_summary",
        "fabricgym.interface_rates",
        "fabricgym.pfc_totals",
        "fabricgym.queue_occupancy",
        "fabricgym.queue_total_watermarks",
        "fabricgym.queue_watermarks",
    ]


def test_providing_returns_sources_that_provide_the_queried_role():
    reg = SourceRegistry()
    matching = _spec("x.a", provides=[RoleBinding("congestion_totals")])
    other_role = _spec("x.b", provides=[RoleBinding("queue_depth")])
    no_roles = _spec("x.c")
    reg.register(matching)
    reg.register(other_role)
    reg.register(no_roles)

    result = reg.providing("congestion_totals")

    assert result == [matching]


def test_providing_matches_a_real_role_binding_not_the_binding_object():
    # Regression guard: `providing()` used to check `role_name in
    # spec.provides`, which matches a bare string but never a
    # `RoleBinding` (a binding is never equal to the role name it
    # carries). That would silently return no providers for every role
    # once `provides` held real bindings instead of sentinel strings.
    reg = SourceRegistry()
    spec = _spec("x.a", provides=[RoleBinding("congestion_totals", adapt=lambda df: df)])
    reg.register(spec)

    assert reg.providing("congestion_totals") == [spec]


# --- Need: one selector, the name ---------------------------------------


def test_need_has_no_shape():
    """A need names its table exactly (spec D9); a role-stem selector is gone.

    Passes a valid ``name`` so the only thing that can raise is ``shape``.
    """
    import dataclasses

    assert "shape" not in {f.name for f in dataclasses.fields(Need)}
    with pytest.raises(TypeError, match="shape"):
        Need(name="a.b", shape="x")  # type: ignore[call-arg]


def test_need_accepts_a_name():
    need = Need(name="fabricgym.pfc_totals")
    assert need.name == "fabricgym.pfc_totals"


def test_need_requires_a_name():
    with pytest.raises(TypeError):
        Need()  # type: ignore[call-arg]


# --- Need: resolution ----------------------------------------------------
#
# A need names the role (or source) it reads. A role need resolves through
# whichever eligible source provides that role.

ROLE = "acme.trafficgen.congestion_totals"


def _provider(name: str, frame: pd.DataFrame | None, role: str) -> SourceSpec:
    """A source providing ``role``, which builds ``frame`` for any run."""
    return SourceSpec(name=name, builder=lambda loader: frame, provides=[RoleBinding(role)])


def _consumer(name: str = "x.consumer") -> SourceSpec:
    """A source whose builder reports what its role need resolved to.

    Returns one row: ``total`` is the provided value, or null when
    nothing filled the role -- the ``on_missing="null_columns"``
    contract, expressed by the builder itself.
    """

    def build(loader, *, needed):
        frame = needed[ROLE]
        total = float("nan") if frame is None else float(frame["total"].iloc[0])
        return pd.DataFrame({"total": [total]})

    return SourceSpec(
        name=name,
        builder=build,
        needs=[Need(name=ROLE, optional=True, on_missing="null_columns")],
    )


def _role(name: str):
    from fabricgym._reporting.roles import RoleSpec
    from fabricgym._reporting.schema import Column, TableSchema

    return RoleSpec(
        name=name,
        version="1.0.0",
        schema=TableSchema(columns=[Column(name="total", dtype=float)]),
    )


def _resolve(
    consumer: SourceSpec,
    providers: list[SourceSpec],
    roles: list[str],
    run,
    extra_registered: list[SourceSpec] | None = None,
):
    """Resolve ``consumer`` with ``providers`` eligible for this run.

    ``extra_registered`` sources are registered but left out of the
    eligible list, which is how an installed-but-not-eligible plugin looks
    to one run.
    """
    from fabricgym._reporting.resolve import resolve_binding
    from fabricgym._reporting.roles import RoleRegistry

    sources = SourceRegistry()
    sources.register(consumer)
    for spec in [*providers, *(extra_registered or [])]:
        sources.register(spec)
    role_registry = RoleRegistry()
    for role in roles:
        role_registry.register(_role(role))

    return resolve_binding(
        consumer.name,
        run,
        kind="source",
        source_registry=sources,
        role_registry=role_registry,
        # The bound consumer is eligible too: a direct binding is built
        # only for a run it is eligible for.
        sources=[consumer.name, *(spec.name for spec in providers)],
    )


def test_an_unfilled_need_leaves_the_needing_builders_column_null(stored_run):
    """Nothing provides the named role, so the need resolves to nothing and
    the builder still produces its column -- as null, which a table renders
    as an em dash."""
    frame, _ = _resolve(_consumer(), [], [], stored_run)

    assert frame is not None
    assert frame["total"].isna().all()


def test_two_eligible_sources_filling_the_needed_role_is_ambiguous(stored_run):
    """Two providers claiming one contract is an authoring conflict with no
    safe default, so it raises rather than silently picking one."""
    from fabricgym._reporting.roles import AmbiguousRoleError

    providers = [
        _provider("acme.trafficgen.congestion", pd.DataFrame({"total": [1.0]}), ROLE),
        _provider("acme.trafficgen.congestion_b", pd.DataFrame({"total": [2.0]}), ROLE),
    ]

    with pytest.raises(AmbiguousRoleError) as exc:
        _resolve(_consumer(), providers, [ROLE], stored_run)

    message = str(exc.value)
    assert "acme.trafficgen.congestion," in message
    assert "acme.trafficgen.congestion_b" in message


def test_a_need_resolves_the_role_it_names(stored_run):
    """The provider's frame reaches the consumer under the role's name."""
    provider = _provider("acme.trafficgen.congestion", pd.DataFrame({"total": [7.0]}), ROLE)

    frame, _ = _resolve(_consumer(), [provider], [ROLE], stored_run)

    assert frame is not None
    assert frame["total"].tolist() == [7.0]


def test_a_provider_that_raises_is_blamed_on_the_need_not_the_consumer(stored_run):
    """`SourceBuildError` names what actually broke. Blaming the consuming
    source would send a reader to the module that merely declared the need."""
    from fabricgym._reporting.resolve import SourceBuildError

    role = "acme.trafficgen.congestion_totals"

    def broken(loader):
        raise RuntimeError("provider is broken")

    provider = SourceSpec(
        name="acme.trafficgen.congestion", builder=broken, provides=[RoleBinding(role)]
    )

    with pytest.raises(SourceBuildError) as exc:
        _resolve(_consumer(), [provider], [role], stored_run)

    assert exc.value.source == ROLE
    assert "provider is broken" in str(exc.value)


# --- what a need's provider reported beyond its frame --------------------
#
# `resolve_role` returns schema violations and a crashed adapter as data so a
# drifted provider degrades only what depends on it. The need path has no
# `_Resolved` slot to carry them into (the consumer's own violations are about
# the consumer's schema), so they surface in the log. Without that, a provider
# whose adapter raised is indistinguishable from no provider at all.


def _counting_consumer(name: str = "x.counts") -> SourceSpec:
    """A consumer that reads no column values from its need.

    Reads only the row count, so a provider frame that violates the role's
    dtypes still reaches it — which is what lets the violation, rather than
    a coercion crash, be the thing under test.
    """

    def build(loader, *, needed):
        frame = needed[ROLE]
        return pd.DataFrame({"rows": [0 if frame is None else len(frame)]})

    return SourceSpec(name=name, builder=build, needs=[Need(name=ROLE)])


def _events(logs: list[dict], event: str) -> list[dict]:
    return [entry for entry in logs if entry.get("event") == event]


def test_a_needs_crashed_adapter_is_logged_with_the_role_and_source(stored_run):
    """An adapter that raises must not read as an absent provider."""
    import structlog

    role = "acme.trafficgen.congestion_totals"

    def broken_adapt(frame: pd.DataFrame) -> pd.DataFrame:
        raise KeyError("no such column")

    provider = SourceSpec(
        name="acme.trafficgen.congestion",
        builder=lambda loader: pd.DataFrame({"total": [1.0]}),
        provides=[RoleBinding(role, adapt=broken_adapt)],
    )

    with structlog.testing.capture_logs() as logs:
        frame, _ = _resolve(_counting_consumer(), [provider], [role], stored_run)

    logged = _events(logs, "report_need_adapter_failed")
    assert len(logged) == 1
    assert logged[0]["need"] == ROLE
    assert logged[0]["provider"] == "acme.trafficgen.congestion"
    assert "no such column" in logged[0]["error"]
    # The consumer still built, with the need unfilled.
    assert frame is not None
    assert frame["rows"].tolist() == [0]


def test_a_needs_schema_violations_are_logged_naming_the_offending_column(stored_run):
    """A provider whose frame drifts from the role schema feeds the join
    anyway, so the violation has to be recorded somewhere."""
    import structlog

    role = "acme.trafficgen.congestion_totals"
    provider = _provider("acme.trafficgen.congestion", pd.DataFrame({"total": ["text"]}), role)

    with structlog.testing.capture_logs() as logs:
        frame, _ = _resolve(_counting_consumer(), [provider], [role], stored_run)

    logged = _events(logs, "report_need_provider_violations")
    assert len(logged) == 1
    assert logged[0]["need"] == ROLE
    assert any("total" in violation for violation in logged[0]["violations"])
    # The frame still reached the consumer -- this is a complaint, not a gate.
    assert frame is not None
    assert frame["rows"].tolist() == [1]


def test_a_conforming_provider_logs_no_complaint(stored_run):
    """The contrast case: nothing wrong, nothing logged."""
    import structlog

    role = "acme.trafficgen.congestion_totals"
    provider = _provider("acme.trafficgen.congestion", pd.DataFrame({"total": [1.0]}), role)

    with structlog.testing.capture_logs() as logs:
        _resolve(_counting_consumer(), [provider], [role], stored_run)

    assert _events(logs, "report_need_adapter_failed") == []
    assert _events(logs, "report_need_provider_violations") == []


def test_no_provider_at_all_stays_silent(stored_run):
    """An absent provider is a normal, declared outcome -- it must not be
    reported as provider trouble, or the log stops meaning anything."""
    import structlog

    with structlog.testing.capture_logs() as logs:
        frame, _ = _resolve(_counting_consumer(), [], [], stored_run)

    assert _events(logs, "report_need_adapter_failed") == []
    assert _events(logs, "report_need_provider_violations") == []
    assert frame is not None
    assert frame["rows"].tolist() == [0]


def test_a_missing_required_need_is_logged_rather_than_silently_dropping_the_source(stored_run):
    """`optional=False` yields no frame by design, but which need was
    missing has to be recoverable from the log."""
    import structlog

    def build(loader, *, needed):  # pragma: no cover - must never be called
        raise AssertionError("builder ran without its required need")

    consumer = SourceSpec(name="x.requires", builder=build, needs=[Need(name=ROLE, optional=False)])

    with structlog.testing.capture_logs() as logs:
        frame, _ = _resolve(consumer, [], [], stored_run)

    assert frame is None
    logged = _events(logs, "report_required_need_missing")
    assert len(logged) == 1
    assert logged[0]["need"] == ROLE
    assert logged[0]["source"] == "x.requires"


# --- ambiguity is scoped to eligible providers ---------------------------


def test_two_providers_of_the_needed_role_are_fine_when_only_one_is_eligible(stored_run):
    """Installing a second plugin that provides the same role must not
    break a run that can only resolve one of them.

    Ambiguity is judged over eligible providers, `resolve_role`'s rule for
    two sources claiming one role. Counting registered providers instead
    would fail every report on every workload.
    """
    reachable = _provider("acme.trafficgen.congestion", pd.DataFrame({"total": [3.0]}), ROLE)
    unreachable = _provider("other.gen.congestion", pd.DataFrame({"total": [9.0]}), ROLE)

    frame, _ = _resolve(
        _consumer(), [reachable], [ROLE], stored_run, extra_registered=[unreachable]
    )

    assert frame is not None
    assert frame["total"].tolist() == [3.0]


# --- a source's own requirements judge what binds it --------------------


def test_a_sources_own_requirements_judge_the_element_bound_to_it(stored_run):
    """A provider ships validity requirements with its source; the element
    bound to that source must be judged by them.

    Guards the declaration against staying inert. Without this, the
    plugin's column-scoped latency requirement could never be read and
    every test would stay green -- which is how `needs` shipped
    unreachable and stayed that way for nine tasks.

    Asserted through ``check()`` rather than ``resolve._elements``, because
    ``_elements`` is handed only the report: a source's requirements can
    only be found via the registry, and ``check()`` is where that registry
    is in scope. A guard asserted on ``_elements`` could never have
    observed the wiring at all, and so would have signalled nothing.
    """
    from fabricgym._domain.visualization import LineSpec
    from fabricgym._reporting.report import Chart, Report, Section
    from fabricgym._reporting.requirements import Outcome, custom
    from fabricgym._reporting.resolve import check
    from fabricgym._reporting.roles import RoleRegistry

    verdict = "the provider's own validity rule refused this element"
    source = SourceSpec(
        name="x.provider",
        builder=lambda loader: pd.DataFrame({"a": [1]}),
        requirements=[
            custom(
                "the provider's own validity rule",
                lambda frame: Outcome("unmet", verdict),
                scope="chart",
                unknown="satisfied",
                kind="source",
                binding="x.provider",
            )
        ],
    )
    registry = SourceRegistry()
    registry.register(source)
    report = Report(
        id="test.guard",
        title="Guard",
        sections=[
            Section(
                key="s",
                title="S",
                per_fabric=False,
                charts=[
                    Chart(
                        id="c",
                        chart=LineSpec(title="C", source=source.name, x="a", y="a"),
                    )
                ],
            )
        ],
    )

    compatibility = check(
        report,
        [stored_run],
        source_registry=registry,
        role_registry=RoleRegistry(),
    )

    reasons = [message for element in compatibility.elements for message in element.unmet_messages]
    assert verdict in reasons


def test_a_needed_source_that_itself_declares_needs_degrades_the_consumer_only(stored_run):
    """Needs are satisfied one level deep, so a needed source that declares
    needs of its own is a `NeedingBuilder` this layer cannot call.

    Unguarded that is a `TypeError`, which `_resolve_need`'s `except`
    turns into a `SourceBuildError` and `check()` turns into a
    report-scoped refusal -- one plugin's spec shape killing every chart
    in the report, including those bound to nothing it provides. The
    consumer must instead see the need as unresolved and say so.
    """

    def inner_builder(loader, *, needed):
        raise AssertionError("must not be called: this layer cannot satisfy `needed`")

    inner = SourceSpec(
        name="x.inner",
        builder=inner_builder,
        needs=[Need(name="x.deeper")],
    )

    def build(loader, *, needed):
        return pd.DataFrame({"resolved": [needed["x.inner"] is not None]})

    consumer = SourceSpec(
        name="x.outer",
        builder=build,
        needs=[Need(name="x.inner", optional=True, on_missing="null_columns")],
    )

    frame, _ = _resolve(consumer, [inner], [], stored_run)

    assert frame is not None, "the consumer must still build, with the need unresolved"
    assert frame["resolved"].tolist() == [False]
