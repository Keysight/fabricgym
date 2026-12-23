"""A run's telemetry expectations, from its nodes' declarations and its workload's."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from fabricgym._domain.fabric.bound import BoundNode
from fabricgym._domain.fabric.deployed import DeployedNode
from fabricgym._domain.telemetry_expectations import (
    Expectations,
    TelemetryRefused,
    expectations_for,
)
from fabricgym._domain.telemetry_sources import TelemetryDeclarationError
from fabricgym._domain.workloads.registry import WorkloadDefinition, WorkloadRegistry


def _deployed(name: str, telemetry: list[str] | None) -> DeployedNode:
    return DeployedNode.model_construct(name=name, telemetry=telemetry)  # type: ignore[call-arg]


def _bound(name: str, telemetry: list[str] | None) -> BoundNode:
    return BoundNode.model_construct(name=name, telemetry=telemetry)  # type: ignore[call-arg]


@pytest.fixture(params=[_deployed, _bound], ids=["deployed", "bound"])
def node(request: pytest.FixtureRequest) -> Callable[..., Any]:
    return request.param  # type: ignore[no-any-return]


def test_expectations_group_nodes_by_source(node: Callable[..., Any]) -> None:
    e = expectations_for([node("s1", ["gnmi"]), node("l1", ["netdev"]), node("h1", ["netdev"])], [])
    assert dict(e.by_source) == {"gnmi": {"s1"}, "netdev": {"l1", "h1"}}
    assert e.workload == frozenset()
    assert not e.is_empty()


def test_expectations_refuse_undeclared_bound_topology() -> None:
    with pytest.raises(TelemetryRefused, match=r"built before.*rebuild it \(`fabric build`\)\."):
        expectations_for([_bound("s1", None)], [])


def test_expectations_refuse_undeclared_deployed_topology() -> None:
    """A deployed file passed with -t: a rebuild alone leaves it as it was."""
    with pytest.raises(
        TelemetryRefused,
        match=r"built before.*rebuild and redeploy it \(`fabric build`, then `fabric deploy`\)\.",
    ):
        expectations_for([_deployed("s1", None)], [])


def test_nothing_expected_is_refused(node: Callable[..., Any]) -> None:
    with pytest.raises(TelemetryRefused, match="(?i)nothing would be recorded"):
        expectations_for([node("h1", [])], [])


def test_workload_alone_satisfies_at_least_one(node: Callable[..., Any]) -> None:
    e = expectations_for([node("h1", [])], ["otlp"])
    assert e.workload == {"otlp"} and not e.is_empty()
    assert dict(e.by_source) == {}


def test_manifest_form_is_sorted(node: Callable[..., Any]) -> None:
    e = expectations_for([node("b", ["netdev"]), node("a", ["netdev"])], ["otlp"])
    assert e.as_manifest() == {"nodes": {"netdev": ["a", "b"]}, "workload": ["otlp"]}


def test_empty_expectations() -> None:
    assert Expectations(by_source={}, workload=frozenset()).is_empty()


def _definition(telemetry: list[str]) -> WorkloadDefinition:
    return WorkloadDefinition(
        vendor="acme",
        name="gen",
        description="d",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
        telemetry=telemetry,
    )


def test_workload_default_declares_nothing() -> None:
    assert _definition([]).telemetry == []


def test_registry_accepts_workload_scope_source() -> None:
    WorkloadRegistry().register(_definition(["otlp"]))


@pytest.mark.parametrize(
    ("source", "message"),
    [("bogus", "unknown telemetry source 'bogus'"), ("gnmi", "covers a node, not a workload")],
)
def test_registry_refuses_unknown_or_node_scope_source(source: str, message: str) -> None:
    registry = WorkloadRegistry()
    with pytest.raises(TelemetryDeclarationError, match=message):
        registry.register(_definition([source]))
    assert registry.all() == []
