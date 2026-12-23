from datetime import UTC, datetime

import pytest

from fabricgym._domain.results import RunResults, WorkloadMetrics
from fabricgym._domain.schemas_v3 import MANIFEST_SCHEMA_VERSION

pytestmark = pytest.mark.unit


def test_manifest_names_the_run() -> None:
    now = datetime.now(UTC)
    results = RunResults(
        id=1,
        run_id="2026-10-01T10-00-00",
        run_name="r1",
        metrics=WorkloadMetrics(jct_seconds=1.0, throughput_gbps=1.0),
        start_time=now,
        end_time=now,
    )
    manifest = results.to_manifest()
    assert manifest["run_name"] == "r1"
    assert "experiment_id" not in manifest
    assert manifest["schema_version"] == MANIFEST_SCHEMA_VERSION
