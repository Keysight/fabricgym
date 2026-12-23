"""Role resolution: adapter application, conformance, ambiguity."""

import pandas as pd
import pytest

from fabricgym._reporting.roles import (
    AmbiguousRoleError,
    DuplicateRoleError,
    RoleBinding,
    RoleRegistry,
    RoleSpec,
    UnknownRoleError,
    resolve_role,
)
from fabricgym._reporting.schema import Column, TableSchema
from fabricgym._reporting.sources import SourceRegistry, SourceSpec

pytestmark = pytest.mark.unit

ROLE = RoleSpec(
    name="p.per_qp_latency",
    version="0.1",
    schema=TableSchema(columns=[Column("src_rank", int), Column("latency_avg_ns", float)]),
)

NATIVE = pd.DataFrame({"Source Rank": [0, 1], "Avg latency (ns)": [1.5, 2.5]})


def _rename(df):
    return df.rename(columns={"Source Rank": "src_rank", "Avg latency (ns)": "latency_avg_ns"})


def _registries(*specs):
    roles = RoleRegistry()
    roles.register(ROLE)
    sources = SourceRegistry()
    for s in specs:
        sources.register(s)
    return sources, roles


def test_adapter_renames_native_columns_into_the_role_schema():
    sources, roles = _registries(
        SourceSpec(
            name="v.qp",
            builder=lambda loader: NATIVE,
            provides=[RoleBinding("p.per_qp_latency", adapt=_rename)],
        )
    )
    res = resolve_role(
        "p.per_qp_latency", None, ["v.qp"], source_registry=sources, role_registry=roles
    )
    assert list(res.frame.columns) == ["src_rank", "latency_avg_ns"]
    assert res.violations == []
    assert res.source_name == "v.qp"


def test_non_conforming_provider_yields_violations_not_an_exception():
    sources, roles = _registries(
        SourceSpec(
            name="v.qp", builder=lambda loader: NATIVE, provides=[RoleBinding("p.per_qp_latency")]
        )  # no adapter: native names
    )
    res = resolve_role(
        "p.per_qp_latency", None, ["v.qp"], source_registry=sources, role_registry=roles
    )
    assert [v.kind for v in res.violations] == ["missing_column", "missing_column"]
    assert res.adapter_error is None


def test_no_provider_yields_an_empty_resolution():
    sources, roles = _registries()
    res = resolve_role("p.per_qp_latency", None, [], source_registry=sources, role_registry=roles)
    assert res.frame is None and res.source_name is None
    assert res.adapter_error is None


def test_two_providers_for_one_role_is_ambiguous_and_names_both():
    sources, roles = _registries(
        SourceSpec(
            name="v.qp",
            builder=lambda loader: NATIVE,
            provides=[RoleBinding("p.per_qp_latency", adapt=_rename)],
        ),
        SourceSpec(
            name="w.qp",
            builder=lambda loader: NATIVE,
            provides=[RoleBinding("p.per_qp_latency", adapt=_rename)],
        ),
    )
    with pytest.raises(AmbiguousRoleError) as exc:
        resolve_role(
            "p.per_qp_latency", None, ["v.qp", "w.qp"], source_registry=sources, role_registry=roles
        )
    assert "v.qp" in str(exc.value) and "w.qp" in str(exc.value)


# --- Adapter crash: same blast radius as a schema violation --------------
#
# The adapter is the provider's own code and can be wrong in ways that
# raise (a KeyError from a typo'd rename, for instance). That failure is
# scoped to the one RoleBinding whose adapter crashed — the same blast
# radius as a schema violation, not the source's builder — so it is
# carried the same way: as data on the resolution, never raised. A raise
# here would mean every call site must remember to catch it, and the one
# that forgets turns a broken adapter into a dead report.


def _broken_adapt(df):
    raise KeyError("Typo'd Column Name")


def test_adapter_exception_becomes_data_on_the_resolution_not_a_raise():
    sources, roles = _registries(
        SourceSpec(
            name="v.qp",
            builder=lambda loader: NATIVE,
            provides=[RoleBinding("p.per_qp_latency", adapt=_broken_adapt)],
        )
    )
    res = resolve_role(
        "p.per_qp_latency", None, ["v.qp"], source_registry=sources, role_registry=roles
    )
    assert res.frame is None
    assert res.violations == []
    assert res.source_name == "v.qp"
    assert res.adapter_error is not None
    assert "p.per_qp_latency" in res.adapter_error and "v.qp" in res.adapter_error


# --- RoleRegistry: register/get/names, mirroring SourceRegistry ---------


def test_duplicate_role_registration_is_rejected():
    reg = RoleRegistry()
    reg.register(ROLE)
    with pytest.raises(DuplicateRoleError):
        reg.register(ROLE)


def test_unknown_role_names_the_registered_set():
    reg = RoleRegistry()
    reg.register(ROLE)
    with pytest.raises(UnknownRoleError) as exc:
        reg.get("p.missing")
    assert "p.per_qp_latency" in str(exc.value)


def test_role_names_returns_sorted_names():
    reg = RoleRegistry()
    reg.register(ROLE)
    reg.register(RoleSpec(name="a.other_role", version="0.1", schema=ROLE.schema))
    assert reg.names() == ["a.other_role", "p.per_qp_latency"]


def test_a_provider_that_also_declares_needs_degrades_rather_than_killing_the_report():
    """A `SourceSpec` may legally both `provides` a role and declare `needs`,
    but this layer builds a provider one level deep -- it calls the builder
    with the loader alone, and a `NeedingBuilder` takes a keyword too.

    Without the guard that call raises `TypeError`, `resolve.py`'s broad
    `except` turns it into a `SourceBuildError`, and `check()` turns that
    into a report-scoped refusal: one plugin's spec shape kills the whole
    report. Degrading costs only the columns that role fills.
    """
    from fabricgym._reporting.sources import Need

    def needing_builder(loader, *, needed):
        raise AssertionError("must not be called: this layer cannot satisfy `needed`")

    sources, roles = _registries(
        SourceSpec(
            name="v.qp",
            builder=needing_builder,
            provides=[RoleBinding("p.per_qp_latency")],
            needs=[Need(name="some.other.source")],
        )
    )
    res = resolve_role(
        "p.per_qp_latency", None, ["v.qp"], source_registry=sources, role_registry=roles
    )
    assert res.frame is None
    assert res.violations == []
    # The provider is named even though it produced nothing: a reader needs
    # to know which source was passed over, not just that the role is empty.
    assert res.source_name == "v.qp"
