"""Tests for SweepResult schema (followup #22): jct_samples preservation."""

from datetime import datetime

from fabricgym._domain.results import RunResults, WorkloadMetrics
from fabricgym._domain.schemas_v3 import SweepResult


class TestSweepResultJctSamples:
    """Followup #22: SweepResult must preserve per-size raw jct_samples.

    Workload runners (the built-in and plugin runners) attach `jct_samples`
    to each sweep entry. Without a schema field, Pydantic strips it during
    `RunResults.to_manifest()`, causing the report's box-plot and
    Q-Q diagnostic plots to render empty.
    """

    def test_sweep_result_accepts_jct_samples_field(self):
        """SweepResult should accept and round-trip a jct_samples list."""
        sr = SweepResult(
            message_size_mb=64.0,
            repetitions=3,
            jct_mean=1.05,
            jct_min=1.01,
            jct_max=1.12,
            jct_samples=[1.01, 1.05, 1.12],
        )
        assert sr.jct_samples == [1.01, 1.05, 1.12]

    def test_sweep_result_default_jct_samples_is_empty_list(self):
        """When unset, jct_samples should default to an empty list (not None)."""
        sr = SweepResult(
            message_size_mb=64.0,
            repetitions=3,
            jct_mean=1.05,
            jct_min=1.01,
            jct_max=1.12,
        )
        assert sr.jct_samples == []

    def test_to_manifest_preserves_jct_samples_in_sweep_entries(self):
        """End-to-end: jct_samples in WorkloadMetrics.sweep_results survives
        the cast through SweepResult and shows up in the manifest dict.

        Reproduces the gap that `prepare_box_plot: no jct_samples in sweep
        entries` warned about during the 2026-05-06 run.
        """
        metrics = WorkloadMetrics(
            jct_seconds=1.05,
            sweep_results=[
                {
                    "message_size_mb": 64.0,
                    "repetitions": 3,
                    "jct_mean": 1.05,
                    "jct_min": 1.01,
                    "jct_max": 1.12,
                    "jct_samples": [1.01, 1.05, 1.12],
                },
            ],
        )
        results = RunResults(
            id=1,
            run_id="2026-05-06T00-00-00",
            run_name="followup-22",
            metrics=metrics,
            start_time=datetime(2026, 5, 6, 0, 0, 0),
            end_time=datetime(2026, 5, 6, 0, 0, 1),
        )

        manifest = results.to_manifest()
        sweep_entries = manifest["metrics"]["sweep_results"]
        assert len(sweep_entries) == 1
        assert sweep_entries[0]["jct_samples"] == [1.01, 1.05, 1.12]
