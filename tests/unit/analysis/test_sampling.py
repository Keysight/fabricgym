"""
Tests for sampling strategies.

Covers fixed iteration and adaptive (CV-based) sampling strategies.
"""

import numpy as np
import pytest

from fabricgym._analysis.sampling import (
    AdaptiveSamplingStrategy,
    FixedIterationStrategy,
    SamplingStrategy,
)


class TestFixedIterationStrategy:
    """Tests for fixed iteration sampling."""

    def test_continues_until_target(self):
        strategy = FixedIterationStrategy(iterations=5)
        for i in range(5):
            result = strategy.should_continue([1.0] * i)
            if i < 5:
                assert result["continue"] is True

    def test_stops_at_target(self):
        strategy = FixedIterationStrategy(iterations=5)
        result = strategy.should_continue([1.0] * 5)
        assert result["continue"] is False

    def test_stops_above_target(self):
        strategy = FixedIterationStrategy(iterations=5)
        result = strategy.should_continue([1.0] * 10)
        assert result["continue"] is False

    def test_invalid_iterations(self):
        with pytest.raises(ValueError):
            FixedIterationStrategy(iterations=0)

    def test_single_iteration(self):
        strategy = FixedIterationStrategy(iterations=1)
        assert strategy.should_continue([])["continue"] is True
        assert strategy.should_continue([1.0])["continue"] is False

    def test_implements_protocol(self):
        strategy = FixedIterationStrategy(iterations=5)
        assert isinstance(strategy, SamplingStrategy)


class TestAdaptiveSamplingStrategy:
    """Tests for adaptive (CV-based) sampling."""

    def test_continues_until_min_iter(self):
        """Should not stop before min_iter even if CV is low."""
        strategy = AdaptiveSamplingStrategy(min_iter=10, max_iter=50, cv_threshold=10.0)
        # Low-variance data, but only 5 samples
        result = strategy.should_continue([10.0] * 5)
        assert result["continue"] is True

    def test_stops_when_cv_below_threshold(self):
        """Should stop after min_iter when CV drops below threshold."""
        strategy = AdaptiveSamplingStrategy(min_iter=10, max_iter=50, cv_threshold=10.0)
        # Very low variance -> CV ~ 0
        samples = [10.0] * 10
        result = strategy.should_continue(samples)
        assert result["continue"] is False
        assert "CV=" in result["reason"]

    def test_continues_when_cv_above_threshold(self):
        """Should continue when CV is above threshold."""
        strategy = AdaptiveSamplingStrategy(min_iter=5, max_iter=50, cv_threshold=5.0)
        rng = np.random.default_rng(42)
        # High variance data
        samples = rng.normal(10, 5, 10).tolist()
        result = strategy.should_continue(samples)
        # CV of N(10, 5) is ~50%, way above 5% threshold
        assert result["continue"] is True

    def test_stops_at_max_iter(self):
        """Should stop at max_iter even if CV still high."""
        strategy = AdaptiveSamplingStrategy(min_iter=5, max_iter=10, cv_threshold=1.0)
        rng = np.random.default_rng(42)
        samples = rng.normal(10, 5, 10).tolist()
        result = strategy.should_continue(samples)
        assert result["continue"] is False
        assert "warning" in result  # Should warn about high CV

    def test_min_iter_below_rfc_raises(self):
        with pytest.raises(ValueError, match="RFC minimum"):
            AdaptiveSamplingStrategy(min_iter=3)

    def test_max_below_min_raises(self):
        with pytest.raises(ValueError, match="max_iter"):
            AdaptiveSamplingStrategy(min_iter=10, max_iter=5)

    def test_zero_threshold_raises(self):
        with pytest.raises(ValueError, match="cv_threshold"):
            AdaptiveSamplingStrategy(cv_threshold=0)

    def test_implements_protocol(self):
        strategy = AdaptiveSamplingStrategy()
        assert isinstance(strategy, SamplingStrategy)

    def test_zero_mean_does_not_falsely_converge(self):
        """Adaptive sampler must not declare convergence on all-zero data.

        Regression test for audit B3 (sampling.py:110): the CV formula
        returned 0.0 when `mean_val <= 0`, making the sampler stop at
        min_iter on pathological/mocked data that coincidentally has
        zero mean.
        """
        strategy = AdaptiveSamplingStrategy(min_iter=5, max_iter=20, cv_threshold=10.0)
        # At min_iter with mean=0. CV is undefined; sampler must keep going.
        result = strategy.should_continue([0.0] * 5)
        assert result["continue"] is True

    def test_reason_includes_cv_value(self):
        """Reason should show the actual CV value."""
        strategy = AdaptiveSamplingStrategy(min_iter=5, max_iter=50, cv_threshold=10.0)
        samples = [10.0, 10.1, 9.9, 10.05, 9.95]
        result = strategy.should_continue(samples)
        assert "CV=" in result["reason"]

    def test_negative_mean_does_not_falsely_converge(self):
        """Negative mean must not converge silently — CV is undefined."""
        strategy = AdaptiveSamplingStrategy(min_iter=5, max_iter=20, cv_threshold=10.0)
        result = strategy.should_continue([-1.0, -2.0, -3.0, -4.0, -5.0])
        assert result["continue"] is True

    def test_all_equal_samples_converge(self):
        """All-equal positive samples have CV=0 and should converge at min_iter."""
        strategy = AdaptiveSamplingStrategy(min_iter=5, max_iter=20, cv_threshold=10.0)
        result = strategy.should_continue([3.0] * 5)
        assert result["continue"] is False
