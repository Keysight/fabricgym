"""apply_workload_output turns a workload's output into manifest blocks."""

from types import SimpleNamespace
from typing import Any, cast

from fabricgym._application.run_manifest import apply_workload_output
from fabricgym._domain.results import RunResults, WorkloadMetrics
from fabricgym._domain.workloads.registry import (
    ArtifactSpec,
    WorkloadCapability,
    WorkloadCategory,
    WorkloadDefinition,
)


def _results(artifacts: dict[str, Any] | None = None) -> RunResults:
    """A RunResults stand-in carrying only what apply_workload_output touches."""
    return cast(
        RunResults,
        SimpleNamespace(artifacts=artifacts or {}, plugin_artifacts={}, plugin_owners={}),
    )


def _workload() -> WorkloadDefinition:
    return WorkloadDefinition(
        vendor="acme",
        name="gen",
        description="test workload",
        provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
        params=[],
        runner_factory=lambda ctx: cast(Any, None),
        artifacts=[ArtifactSpec(slug="uuid", name="Session")],
    )


def _metrics(artifacts: dict[str, Any]) -> WorkloadMetrics:
    return WorkloadMetrics(jct_seconds=1.0, throughput_gbps=1.0, artifacts=artifacts)


def test_declared_artifact_is_qualified() -> None:
    results = _results()
    apply_workload_output(
        results,
        metrics=_metrics({"uuid": "x"}),
        manifest_artifacts={},
        workload=_workload(),
        workload_kind="acme.gen",
    )
    assert results.plugin_artifacts["acme.gen.uuid"].value == "x"
    assert results.plugin_artifacts["acme.gen.uuid"].name == "Session"


def test_undeclared_artifact_is_dropped() -> None:
    results = _results()
    apply_workload_output(
        results,
        metrics=_metrics({"other": "x"}),
        manifest_artifacts={},
        workload=_workload(),
        workload_kind="acme.gen",
    )
    assert "acme.gen.other" not in results.plugin_artifacts
    assert results.plugin_artifacts == {}


def test_no_workload_drops_all() -> None:
    results = _results()
    apply_workload_output(
        results,
        metrics=_metrics({"uuid": "x"}),
        manifest_artifacts={},
        workload=None,
        workload_kind="acme.gen",
    )
    assert results.plugin_artifacts == {}


def test_plugins_manifest_artifacts_merge() -> None:
    results = _results({"plugins": {"a": 1}})
    apply_workload_output(
        results,
        metrics=_metrics({}),
        manifest_artifacts={"plugins": {"b": 2}, "flat": 3},
        workload=None,
        workload_kind="acme.gen",
    )
    assert results.artifacts["plugins"] == {"a": 1, "b": 2}
    assert results.artifacts["flat"] == 3
