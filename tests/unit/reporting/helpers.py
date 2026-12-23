"""Shared helpers for the reporting tests."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd


def make_diagnostics_run(
    run_dir: Path, workload_alias: str, *, with_artifacts: bool = True
) -> dict:
    artifacts = run_dir / "artifacts"
    if with_artifacts:
        artifacts.mkdir()
        pd.DataFrame(
            [
                {"lat": 10, "a": 0, "b": 0, "v": 1},
                {"lat": 20, "a": 0, "b": 1, "v": 2},
                {"lat": 30, "a": 1, "b": 0, "v": 3},
            ]
        ).to_csv(artifacts / "single_qp.csv", index=False)

    manifest = {
        "schema_version": "0.4.0",
        "id": 1,
        "run_id": "test",
        "topology": {
            "name": "test-fabric",
            "type": "containerlab",
            "measured_bandwidth_gbps": 100.0,
        },
        "workload": {},
        "metrics": {"sweep_results": []},
        "tags": {"workload": workload_alias},
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest))
    return manifest
