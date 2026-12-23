"""Orchestrator should merge WorkloadResult.manifest_artifacts into results.artifacts."""

from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

from fabricgym._application.orchestrator import ResultsRepository, RunOrchestrator
from fabricgym._domain.results import PluginArtifact, RunResults, WorkloadMetrics
from fabricgym._domain.run import Run
from fabricgym._infrastructure.workloads.process_log import WorkloadResult


def test_plugin_artifacts_land_in_results_artifacts(
    minimal_topology, traffic_workload, tmp_path
) -> None:
    """Plugin-declared manifest entries flow through orchestrator into results.artifacts."""
    runner = Mock()
    runner.run.return_value = WorkloadResult(
        metrics=WorkloadMetrics(jct_seconds=1.0, throughput_gbps=10.0),
        manifest_artifacts={"plugins": {"acme.trafficgen": {"schema_version": "1.0.0"}}},
    )

    mock_storage = Mock(spec=ResultsRepository)
    mock_storage.save.return_value = tmp_path

    experiment = Run(
        name="trial-a",
        topology=minimal_topology,
        workload=traffic_workload,
    )

    orch = RunOrchestrator(workload_runner=runner, storage=mock_storage)
    result = orch.execute(experiment)

    assert "plugins" in result.artifacts
    assert result.artifacts["plugins"]["acme.trafficgen"]["schema_version"] == "1.0.0"


def test_plugin_artifacts_merge_multiple_plugin_namespaces(
    minimal_topology, traffic_workload, tmp_path
) -> None:
    """Multiple plugin namespaces under 'plugins' coexist via 1-level deep merge."""
    runner = Mock()
    runner.run.return_value = WorkloadResult(
        metrics=WorkloadMetrics(jct_seconds=1.0, throughput_gbps=10.0),
        manifest_artifacts={
            "plugins": {
                "vendor.a": {"key": "alpha"},
                "vendor.b": {"key": "bravo"},
            }
        },
    )

    mock_storage = Mock(spec=ResultsRepository)
    mock_storage.save.return_value = tmp_path

    experiment = Run(
        name="trial-a",
        topology=minimal_topology,
        workload=traffic_workload,
    )

    orch = RunOrchestrator(workload_runner=runner, storage=mock_storage)
    result = orch.execute(experiment)

    assert result.artifacts["plugins"]["vendor.a"]["key"] == "alpha"
    assert result.artifacts["plugins"]["vendor.b"]["key"] == "bravo"


def test_plugin_artifacts_flat_keys_pass_through(
    minimal_topology, traffic_workload, tmp_path
) -> None:
    """Top-level (non-'plugins') keys from manifest_artifacts overwrite via direct assignment."""
    runner = Mock()
    runner.run.return_value = WorkloadResult(
        metrics=WorkloadMetrics(jct_seconds=1.0, throughput_gbps=10.0),
        manifest_artifacts={"custom_key": "custom_value"},
    )

    mock_storage = Mock(spec=ResultsRepository)
    mock_storage.save.return_value = tmp_path

    experiment = Run(
        name="trial-a",
        topology=minimal_topology,
        workload=traffic_workload,
    )

    orch = RunOrchestrator(workload_runner=runner, storage=mock_storage)
    result = orch.execute(experiment)

    assert result.artifacts["custom_key"] == "custom_value"


def test_no_manifest_artifacts_leaves_artifacts_clean(
    minimal_topology, traffic_workload, tmp_path
) -> None:
    """A WorkloadResult without manifest_artifacts must not add a 'plugins' key."""
    runner = Mock()
    runner.run.return_value = WorkloadResult(
        metrics=WorkloadMetrics(jct_seconds=1.0, throughput_gbps=10.0),
    )

    mock_storage = Mock(spec=ResultsRepository)
    mock_storage.save.return_value = tmp_path

    experiment = Run(
        name="trial-a",
        topology=minimal_topology,
        workload=traffic_workload,
    )

    orch = RunOrchestrator(workload_runner=runner, storage=mock_storage)
    result = orch.execute(experiment)

    assert "plugins" not in result.artifacts


def _results_with(artifacts: dict, plugin_artifacts: dict) -> RunResults:
    """A RunResults stand-in carrying only what _run_namespaces reads."""
    return cast(RunResults, SimpleNamespace(artifacts=artifacts, plugin_artifacts=plugin_artifacts))


def _execute(minimal_topology, traffic_workload, tmp_path, manifest_artifacts=None):
    runner = Mock()
    runner.run.return_value = WorkloadResult(
        metrics=WorkloadMetrics(jct_seconds=1.0, throughput_gbps=10.0),
        manifest_artifacts=manifest_artifacts or {},
    )
    mock_storage = Mock(spec=ResultsRepository)
    mock_storage.save.return_value = tmp_path
    experiment = Run(name="trial-a", topology=minimal_topology, workload=traffic_workload)
    return RunOrchestrator(workload_runner=runner, storage=mock_storage).execute(experiment)


def test_manifest_records_owner_of_each_plugin_namespace(
    minimal_topology, traffic_workload, tmp_path
) -> None:
    result = _execute(
        minimal_topology,
        traffic_workload,
        tmp_path,
        {"plugins": {"vendor.a": {}, "fabricgym.callback": {}}},
    )
    manifest = result.to_manifest()
    assert manifest["plugin_owners"] == {"vendor.a": None, "fabricgym.callback": "fabricgym"}


def test_plugin_artifact_keys_contribute_their_namespace() -> None:
    from fabricgym._application.orchestrator import _run_namespaces

    results = _results_with(
        artifacts={},
        plugin_artifacts={"acme.pairs.session_uuid": PluginArtifact(value="x", name="n")},
    )
    assert _run_namespaces(results) == {"acme.pairs"}


def test_malformed_plugin_artifact_key_is_ignored() -> None:
    from fabricgym._application.orchestrator import _run_namespaces

    results = _results_with(
        artifacts={},
        plugin_artifacts={
            "loose": PluginArtifact(value="x", name="n"),
            "acme.two": PluginArtifact(value="x", name="n"),
        },
    )
    assert _run_namespaces(results) == set()


def test_run_without_plugin_data_records_empty_owners(
    minimal_topology, traffic_workload, tmp_path
) -> None:
    result = _execute(minimal_topology, traffic_workload, tmp_path)
    assert result.to_manifest()["plugin_owners"] == {}


def test_manifest_without_owners_omits_the_key(
    minimal_topology, traffic_workload, tmp_path
) -> None:
    result = _execute(minimal_topology, traffic_workload, tmp_path)
    result.plugin_owners = None
    assert "plugin_owners" not in result.to_manifest()
