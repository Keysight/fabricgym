"""ManifestV3 validates every manifest on write."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from fabricgym._domain.results import PluginArtifact, RunResults, WorkloadMetrics
from fabricgym._domain.schemas_v3 import ManifestV3

pytestmark = pytest.mark.unit


def _results(**kw: Any) -> RunResults:
    start = datetime(2026, 11, 11, 10, 0, tzinfo=UTC)
    return RunResults(
        id=1,
        run_id="2026-11-11T10-00-00",
        run_name="baseline",
        metrics=WorkloadMetrics(jct_seconds=1.0, throughput_gbps=2.0),
        start_time=start,
        end_time=start + timedelta(seconds=3),
        duration_seconds=3.0,
        **kw,
    )


def test_a_manifest_with_every_optional_key_is_modelled():
    manifest = _results(
        telemetry_export_status="ok",
        telemetry_otel={"status": "ok", "parts": 2},
        plugin_owners={"acme": "acme-pairs"},
        warnings=["sink lagged"],
        plugin_artifacts={"acme.job": PluginArtifact(value="j-1", name="Job")},
        artifacts={"report": "report.html", "plugins": {"acme": {"log": "acme.log"}}},
        sweep_results=[
            {
                "message_size_mb": 1,
                "repetitions": 2,
                "jct_mean": 1.0,
                "jct_min": 0.9,
                "jct_max": 1.1,
            }
        ],
    ).to_manifest(telemetry_timing={"prometheus_start_ms": 1, "prometheus_stop_ms": 2})
    model = ManifestV3.model_validate(manifest)
    assert model.timing.duration_seconds == 3.0
    assert model.plugin_owners == {"acme": "acme-pairs"}
    assert model.environment is None  # written as {} when absent
    assert model.comparison_fingerprint is not None
    manifest["comparison_fingerprint"] = {}
    assert ManifestV3.model_validate(manifest).comparison_fingerprint is None


def test_the_model_refuses_a_key_it_does_not_know():
    manifest = _results().to_manifest()
    manifest["warnigns"] = ["typo"]
    with pytest.raises(ValidationError, match="warnigns"):
        ManifestV3.model_validate(manifest)


def test_a_malformed_manifest_fails_inside_to_manifest_not_at_a_reader():
    results = _results()
    results.validation_errors = "one string, not a list"  # type: ignore[assignment]
    with pytest.raises(ValidationError, match="validation.errors"):
        results.to_manifest()
