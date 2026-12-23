"""
Tests for domain model validation paths.

Focuses on validation errors, edge cases, and business rule enforcement.
"""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from fabricgym._domain.results import RunResults, WorkloadMetrics
from fabricgym._domain.run import Run, RunStatus
from fabricgym._domain.workload import Workload, WorkloadKind


class TestWorkloadMetricsValidation:
    """Test WorkloadMetrics validation."""

    def test_negative_jct_rejected(self):
        """Test that negative JCT is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            WorkloadMetrics(jct_seconds=-1.0)

        assert "jct_seconds" in str(exc_info.value)

    def test_zero_jct_rejected(self):
        """Test that zero JCT is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            WorkloadMetrics(jct_seconds=0.0)

        assert "jct_seconds" in str(exc_info.value)

    def test_negative_throughput_rejected(self):
        """Test that negative throughput is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            WorkloadMetrics(jct_seconds=10.0, throughput_gbps=-10.0)

        assert "throughput_gbps" in str(exc_info.value)


class TestRunResultsValidation:
    """Test RunResults validation."""

    def test_requires_id(self):
        """Test that id field is required."""
        with pytest.raises(ValidationError) as exc_info:
            RunResults(  # type: ignore[call-arg]  # intentionally missing required `id`
                # Missing id field
                run_id="test",
                run_name="trial-a",
                metrics=WorkloadMetrics(jct_seconds=10.0),
                start_time=datetime.now(UTC),
                end_time=datetime.now(UTC),
            )

        assert "id" in str(exc_info.value)

    def test_zero_id_rejected(self):
        """Test that ID must be greater than 0."""
        with pytest.raises(ValidationError) as exc_info:
            RunResults(
                id=0,  # Must be > 0
                run_id="test",
                run_name="trial-a",
                metrics=WorkloadMetrics(jct_seconds=10.0),
                start_time=datetime.now(UTC),
                end_time=datetime.now(UTC),
            )

        assert "id" in str(exc_info.value)

    def test_negative_duration_rejected(self):
        """Test that negative duration is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            RunResults(
                id=1,
                run_id="test",
                run_name="trial-a",
                metrics=WorkloadMetrics(jct_seconds=10.0),
                start_time=datetime.now(UTC),
                end_time=datetime.now(UTC),
                duration_seconds=-5.0,  # Negative duration
            )

        assert "duration_seconds" in str(exc_info.value)

    def test_zero_duration_accepted(self):
        """B8: zero-duration runs (e.g., same-timestamp start/end) must be accepted."""
        now = datetime.now(UTC)
        results = RunResults(
            id=1,
            run_id="test",
            run_name="trial-a",
            metrics=WorkloadMetrics(jct_seconds=10.0),
            start_time=now,
            end_time=now,
            duration_seconds=0.0,
        )
        assert results.duration_seconds == 0.0

    def test_end_before_start_allowed(self):
        """Test that end_time before start_time is allowed (validation done elsewhere)."""
        # Should not raise - time validation is not enforced at Pydantic level
        start = datetime.now(UTC)
        end = start - timedelta(seconds=10)

        results = RunResults(
            id=1,
            run_id="test",
            run_name="trial-a",
            metrics=WorkloadMetrics(jct_seconds=10.0),
            start_time=start,
            end_time=end,
        )

        # Should construct successfully (business logic validation elsewhere)
        assert results.start_time > results.end_time


class TestExperimentValidation:
    """Test Run model validation."""

    def test_invalid_experiment_name_chars(self, minimal_topology):
        """Test that invalid characters in name are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            Run(
                name="exp 1 invalid spaces",  # Spaces not allowed
                topology=minimal_topology,
                workload=Workload(
                    kind=WorkloadKind.TRAFFIC,
                    extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
                    message_sizes_mb=[256],
                ),
            )

        assert "name" in str(exc_info.value)

    def test_empty_experiment_name_rejected(self, minimal_topology):
        """Test that empty name is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            Run(
                name="",  # Empty not allowed
                topology=minimal_topology,
                workload=Workload(
                    kind=WorkloadKind.TRAFFIC,
                    extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
                    message_sizes_mb=[256],
                ),
            )

        assert "name" in str(exc_info.value)

    def test_status_defaults_to_created(self, minimal_topology):
        """Test that experiment status defaults to CREATED."""
        exp = Run(
            name="test-exp",
            topology=minimal_topology,
            workload=Workload(
                kind=WorkloadKind.TRAFFIC,
                extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
                message_sizes_mb=[256],
            ),
        )

        assert exp.status == RunStatus.CREATED

    def test_result_id_must_be_positive(self, minimal_topology):
        """Test that result_id must be > 0 if provided."""
        with pytest.raises(ValidationError) as exc_info:
            Run(
                name="test-exp",
                topology=minimal_topology,
                workload=Workload(
                    kind=WorkloadKind.TRAFFIC,
                    extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
                    message_sizes_mb=[256],
                ),
                result_id=0,  # Must be > 0
            )

        assert "result_id" in str(exc_info.value)


class TestWorkloadValidation:
    """Test Workload model validation."""

    def test_empty_message_sizes_rejected(self):
        """Test that empty message_sizes_mb is rejected."""
        with pytest.raises(ValidationError):
            Workload(
                kind=WorkloadKind.TRAFFIC,
                extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
                message_sizes_mb=[],  # Empty not allowed
            )

    def test_negative_message_size_rejected(self):
        """Test that negative message sizes are rejected."""
        with pytest.raises(ValidationError):
            Workload(
                kind=WorkloadKind.TRAFFIC,
                extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
                message_sizes_mb=[256, -100],  # Negative not allowed
            )

    def test_zero_repetitions_rejected(self):
        """Test that zero repetitions is rejected."""
        with pytest.raises(ValidationError):
            Workload(
                kind=WorkloadKind.TRAFFIC,
                extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
                message_sizes_mb=[256],
                repetitions=0,  # Must be >= 1
            )

    def test_negative_repetitions_rejected(self):
        """Test that negative repetitions is rejected."""
        with pytest.raises(ValidationError):
            Workload(
                kind=WorkloadKind.TRAFFIC,
                extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
                message_sizes_mb=[256],
                repetitions=-5,  # Must be >= 1
            )

    def test_message_sizes_auto_sorted(self):
        """Test that message sizes are automatically sorted."""
        workload = Workload(
            kind=WorkloadKind.TRAFFIC,
            extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
            message_sizes_mb=[1024, 256, 512],  # Unsorted
        )

        assert workload.message_sizes_mb == [256, 512, 1024]  # Auto-sorted

    def test_duplicate_message_sizes_allowed(self):
        """Test that duplicate message sizes are allowed."""
        workload = Workload(
            kind=WorkloadKind.TRAFFIC,
            extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
            message_sizes_mb=[256, 256, 512],
        )

        # Should work - duplicates sorted together
        assert workload.message_sizes_mb == [256, 256, 512]

    def test_very_large_message_size_allowed(self):
        """Test that very large message sizes (>4GB) are allowed."""
        workload = Workload(
            kind=WorkloadKind.TRAFFIC,
            extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
            message_sizes_mb=[8192],  # 8 GB
        )

        assert workload.message_sizes_mb == [8192]

    def test_fractional_message_size_allowed(self):
        """Test that fractional message sizes are allowed."""
        workload = Workload(
            kind=WorkloadKind.TRAFFIC,
            extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
            message_sizes_mb=[256.5, 128.25],
        )

        assert 128.25 in workload.message_sizes_mb
        assert 256.5 in workload.message_sizes_mb
