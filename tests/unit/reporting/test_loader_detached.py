"""A loader built from a manifest alone reads nothing from the working directory."""

import json

import pandas as pd
import pytest

from fabricgym._reporting.data.loaders import RunDataLoader

pytestmark = pytest.mark.unit


def test_a_detached_loader_ignores_run_files_in_the_working_directory(tmp_path, monkeypatch):
    frame = pd.DataFrame({"timestamp": [1.0], "metric": ["m"], "value": [1.0]})
    frame.to_parquet(tmp_path / "timeseries.parquet")
    frame.to_parquet(tmp_path / "metrics.parquet")
    (tmp_path / "topology.json").write_text(json.dumps({"nodes": []}))
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "t1_latency.csv").write_text("a\n1\n")
    monkeypatch.chdir(tmp_path)

    loader = RunDataLoader.from_manifest({"topology": {"topology_artifact": "topology.json"}})

    assert loader.timeseries() is None
    assert loader.raw_metrics() is None
    assert loader.topology_artifact() is None
    assert loader.plugin_artifact_paths("anything") == []
    assert loader.otel("otel_metrics_gauge").num_rows == 0


def test_a_loader_with_a_run_path_still_reads_its_files(tmp_path):
    pd.DataFrame({"metric": ["m"], "value": [1.0]}).to_parquet(tmp_path / "metrics.parquet")
    loader = RunDataLoader.from_manifest({}, run_path=tmp_path)
    assert loader.raw_metrics() is not None
