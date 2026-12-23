from datetime import UTC, datetime
from typing import Any

import pytest

from fabricgym._domain.results import RunResults, WorkloadMetrics

pytestmark = pytest.mark.unit


def _results(**kw: Any) -> RunResults:
    now = datetime.now(UTC)
    return RunResults(
        id=1,
        run_id="r",
        run_name="e",
        metrics=WorkloadMetrics(jct_seconds=1.0, throughput_gbps=1.0),
        start_time=now,
        end_time=now,
        **kw,
    )


def test_absent_by_default() -> None:
    manifest = _results().to_manifest()
    assert "telemetry_otel" not in manifest and "warnings" not in manifest


def test_emitted_when_set() -> None:
    manifest = _results(telemetry_otel={"status": "ok"}, warnings=["sink x lagged"]).to_manifest()
    assert manifest["telemetry_otel"] == {"status": "ok"}
    assert manifest["warnings"] == ["sink x lagged"]
