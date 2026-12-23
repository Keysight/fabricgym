"""Tests for SweepSummary.from_sweep_results (audit B2)."""

from fabricgym._domain.schemas_v3 import SweepSummary


def _mk(jct_mean: float) -> dict:
    return {"jct_mean": jct_mean}


class TestSweepSummaryP95:
    """Regression tests for audit B2: p95 index returned max for realistic n."""

    def test_p95_is_not_max_when_n_is_20(self):
        """With 19 ones and a single 100, p95 should be nowhere near max.

        The old formula `int(len * 0.95)` returned index 19 = max (100).
        A correct percentile should be near the 1-value cluster, not the
        outlier.
        """
        jcts = [1.0] * 19 + [100.0]
        summary = SweepSummary.from_sweep_results([_mk(j) for j in jcts])
        assert summary.jct_max == 100.0
        assert summary.jct_p95 < 50.0, (
            f"jct_p95 should reflect the 95th percentile, not the max; "
            f"got {summary.jct_p95} with max {summary.jct_max}"
        )

    def test_p95_single_value(self):
        """p95 of a single-point sweep is that value."""
        summary = SweepSummary.from_sweep_results([_mk(42.0)])
        assert summary.jct_p95 == 42.0

    def test_p95_two_values(self):
        """p95 of two values should be dominated by the larger."""
        summary = SweepSummary.from_sweep_results([_mk(1.0), _mk(100.0)])
        # Either nearest-rank (100) or interpolated (~95) is acceptable;
        # the bug produced 100 for all sizes, so we just assert it's not
        # silently returning the minimum.
        assert summary.jct_p95 > 1.0

    def test_p95_standard_sweep(self):
        """p95 of [1..100] should be close to 95, not strictly max."""
        jcts = [float(i) for i in range(1, 101)]
        summary = SweepSummary.from_sweep_results([_mk(j) for j in jcts])
        assert 94.0 <= summary.jct_p95 <= 96.0
