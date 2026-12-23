"""WorkloadResult should carry an optional manifest_artifacts dict."""

from fabricgym._domain.results import WorkloadMetrics
from fabricgym._infrastructure.workloads.process_log import WorkloadResult


def test_workload_result_default_manifest_artifacts_is_empty() -> None:
    r = WorkloadResult(metrics=WorkloadMetrics(jct_seconds=1.0))
    assert r.manifest_artifacts == {}


def test_workload_result_carries_plugin_block() -> None:
    block = {"plugins": {"acme.trafficgen": {"schema_version": "1.0.0"}}}
    r = WorkloadResult(
        metrics=WorkloadMetrics(jct_seconds=1.0),
        manifest_artifacts=block,
    )
    assert r.manifest_artifacts == block
