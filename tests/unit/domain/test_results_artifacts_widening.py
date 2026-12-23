"""Verify RunResults.artifacts accepts nested plugin blocks."""

from datetime import datetime, timezone

from fabricgym._domain.results import RunResults, WorkloadMetrics


def _minimal_results(**overrides):
    base = {
        "id": 1,
        "run_id": "test",
        "run_name": "trial-a",
        "metrics": WorkloadMetrics(jct_seconds=1.0),
        "start_time": datetime(2026, 5, 19, tzinfo=timezone.utc),
        "end_time": datetime(2026, 5, 19, tzinfo=timezone.utc),
        "git_sha": "abc123",
    }
    base.update(overrides)
    return RunResults(**base)


def test_artifacts_accepts_flat_path_entries() -> None:
    r = _minimal_results(artifacts={"process_logs": "logs/"})
    assert r.artifacts["process_logs"] == "logs/"


def test_artifacts_accepts_nested_plugin_block() -> None:
    plugin_block = {
        "plugins": {
            "acme.trafficgen": {
                "schema_version": "1.0.0",
                "trials": [{"tag": "single", "files": {"qp": "artifacts/single_qp.csv"}}],
            }
        }
    }
    r = _minimal_results(artifacts=plugin_block)
    assert r.artifacts["plugins"]["acme.trafficgen"]["schema_version"] == "1.0.0"


def test_artifacts_round_trips_through_model_dump() -> None:
    r = _minimal_results(
        artifacts={
            "process_logs": "logs/",
            "plugins": {"acme.trafficgen": {"schema_version": "1.0.0"}},
        }
    )
    dumped = r.model_dump()
    assert dumped["artifacts"]["process_logs"] == "logs/"
    assert dumped["artifacts"]["plugins"]["acme.trafficgen"]["schema_version"] == "1.0.0"
