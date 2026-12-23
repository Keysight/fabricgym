"""
Tests for statistical analysis functions.

Covers CV, CI, significance testing, outlier detection, robust stats,
and distribution validation.
"""

import json

import numpy as np
import pytest

from fabricgym._analysis.statistics import (
    calculate_confidence_interval,
    calculate_repeatability_metrics,
    calculate_robust_metrics,
    detect_outliers_iqr,
    pairwise_significance_test,
    validate_distribution,
)


class TestCalculateRepeatabilityMetrics:
    """Tests for CV and repeatability (A1)."""

    def test_low_variance_passes(self):
        """Tight data (CV < 10%) should pass repeatability."""
        samples = [10.0, 10.1, 9.9, 10.05, 9.95]
        result = calculate_repeatability_metrics(samples)
        assert result["passes_repeatability"] is True
        assert result["cv_pct"] < 10.0

    def test_high_variance_fails(self):
        """Widely spread data (CV > 10%) should fail repeatability."""
        samples = [5.0, 10.0, 15.0, 20.0, 25.0]
        result = calculate_repeatability_metrics(samples)
        assert result["passes_repeatability"] is False
        assert result["cv_pct"] > 10.0

    def test_cv_calculation_known_data(self):
        """Test CV with known values: mean=10, std=1 -> CV=10%."""
        # Construct data with exact mean=10, std ~= 1
        samples = [9.0, 10.0, 11.0]
        result = calculate_repeatability_metrics(samples)
        assert abs(result["mean"] - 10.0) < 0.01
        assert result["cv_pct"] == pytest.approx(10.0, abs=0.5)

    def test_single_sample(self):
        """Single sample should pass with CV=0."""
        result = calculate_repeatability_metrics([5.0])
        assert result["cv_pct"] == 0.0
        assert result["passes_repeatability"] is True
        assert result["mean"] == 5.0

    def test_identical_samples(self):
        """Identical samples should have CV=0."""
        result = calculate_repeatability_metrics([7.0, 7.0, 7.0, 7.0])
        assert result["cv_pct"] == 0.0
        assert result["passes_repeatability"] is True

    def test_zero_mean_yields_inf_cv(self):
        """All-zero samples must not silently converge (audit B3).

        The old code returned `cv_pct = 0.0` when mean <= 0, which caused
        `passes_repeatability` to be True on degenerate data. The adaptive
        sampler then declared convergence at min_iter. Correct behavior:
        CV is undefined, so return inf (or similar sentinel) and mark
        the data as non-repeatable.
        """
        result = calculate_repeatability_metrics([0.0, 0.0, 0.0, 0.0])
        assert result["passes_repeatability"] is False
        assert result["cv_pct"] == float("inf")

    def test_negative_mean_yields_inf_cv(self):
        """Negative mean (pathological JCT input) must not converge silently."""
        result = calculate_repeatability_metrics([-1.0, -2.0, -3.0])
        assert result["passes_repeatability"] is False
        assert result["cv_pct"] == float("inf")

    def test_ci_bounds(self):
        """CI should contain the mean."""
        samples = [10.0, 10.1, 9.9, 10.05, 9.95, 10.02, 9.98]
        result = calculate_repeatability_metrics(samples)
        assert result["ci_95_lower"] < result["mean"]
        assert result["ci_95_upper"] > result["mean"]

    def test_ci_narrows_with_more_samples(self):
        """More samples should produce narrower CI."""
        rng = np.random.default_rng(42)
        small = rng.normal(10, 1, 5).tolist()
        large = rng.normal(10, 1, 50).tolist()
        r_small = calculate_repeatability_metrics(small)
        r_large = calculate_repeatability_metrics(large)
        ci_width_small = r_small["ci_95_upper"] - r_small["ci_95_lower"]
        ci_width_large = r_large["ci_95_upper"] - r_large["ci_95_lower"]
        assert ci_width_large < ci_width_small


class TestCalculateConfidenceInterval:
    """Tests for confidence interval calculation."""

    def test_single_sample(self):
        lower, upper = calculate_confidence_interval([5.0])
        assert lower == 5.0
        assert upper == 5.0

    def test_symmetric_around_mean(self):
        samples = [9.0, 10.0, 11.0, 10.0, 10.0]
        lower, upper = calculate_confidence_interval(samples)
        mean = np.mean(samples)
        assert lower < mean
        assert upper > mean
        # Roughly symmetric
        assert abs((mean - lower) - (upper - mean)) < 0.01

    def test_wider_ci_for_higher_confidence(self):
        samples = [10.0, 10.5, 9.5, 10.2, 9.8]
        ci_95 = calculate_confidence_interval(samples, confidence=0.95)
        ci_99 = calculate_confidence_interval(samples, confidence=0.99)
        width_95 = ci_95[1] - ci_95[0]
        width_99 = ci_99[1] - ci_99[0]
        assert width_99 > width_95


class TestPairwiseSignificanceTest:
    """Tests for significance testing (A2)."""

    def test_significantly_different_data(self):
        """Clearly different distributions should be significant."""
        rng = np.random.default_rng(42)
        results = {
            "fabric_a": rng.normal(10, 0.5, 30).tolist(),
            "fabric_b": rng.normal(20, 0.5, 30).tolist(),
        }
        df = pairwise_significance_test(results, baseline_name="fabric_a")
        assert len(df) == 1
        assert df.iloc[0]["significance"] in ("***", "**", "*")
        assert df.iloc[0]["p_value_corrected"] < 0.05

    def test_identical_data_not_significant(self):
        """Identical data should not be significant."""
        data = [10.0, 10.1, 9.9, 10.05, 9.95] * 3
        results = {
            "fabric_a": data,
            "fabric_b": data,
        }
        df = pairwise_significance_test(results, baseline_name="fabric_a")
        assert df.iloc[0]["significance"] == "ns"

    def test_bonferroni_correction(self):
        """Corrected p-value should be >= raw p-value."""
        rng = np.random.default_rng(42)
        results = {
            "baseline": rng.normal(10, 1, 20).tolist(),
            "fabric_b": rng.normal(12, 1, 20).tolist(),
            "fabric_c": rng.normal(11, 1, 20).tolist(),
        }
        df = pairwise_significance_test(results, baseline_name="baseline")
        assert len(df) == 2
        for _, row in df.iterrows():
            assert row["p_value_corrected"] >= row["p_value"]

    def test_single_fabric_returns_empty(self):
        """Single fabric has nothing to compare."""
        df = pairwise_significance_test({"fabric_a": [10.0, 11.0]})
        assert len(df) == 0

    def test_default_baseline_is_first(self):
        """Without explicit baseline, first key is used."""
        rng = np.random.default_rng(42)
        results = {
            "first": rng.normal(10, 0.5, 20).tolist(),
            "second": rng.normal(20, 0.5, 20).tolist(),
        }
        df = pairwise_significance_test(results)
        assert df.iloc[0]["baseline"] == "first"


class TestDetectOutliersIQR:
    """Tests for outlier detection (A3)."""

    def test_no_outliers(self):
        """Tight data should have no outliers."""
        values = [10.0, 10.1, 9.9, 10.05, 9.95]
        outliers = detect_outliers_iqr(values)
        assert not any(outliers)

    def test_catches_obvious_outlier(self):
        """An extreme value should be flagged."""
        values = [10.0, 10.1, 9.9, 10.05, 9.95, 100.0]
        outliers = detect_outliers_iqr(values)
        assert outliers[-1]  # 100.0 is outlier

    def test_small_sample_no_outliers(self):
        """With < 4 samples, no outlier detection."""
        outliers = detect_outliers_iqr([1.0, 2.0, 3.0])
        assert not any(outliers)

    def test_both_sides(self):
        """Outliers on both low and high end."""
        values = [10.0, 10.1, 9.9, 10.05, 9.95, 0.1, 100.0]
        outliers = detect_outliers_iqr(values)
        assert outliers[-2]  # 0.1
        assert outliers[-1]  # 100.0

    def test_returns_correct_length(self):
        values = [1.0, 2.0, 3.0, 4.0, 5.0]
        outliers = detect_outliers_iqr(values)
        assert len(outliers) == len(values)

    def test_fence_multiplier_widens_tolerance(self):
        """I4: wider fence (3.0) is less aggressive for heavy tails."""
        # sorted: [1.0, 1.05, 1.1, 1.15, 1.2, 1.5]
        # q1≈1.05, q3≈1.175, iqr≈0.125
        # k=1.5 upper ≈ 1.362 → 1.5 flagged
        # k=3.0 upper ≈ 1.55  → 1.5 not flagged
        values = [1.0, 1.05, 1.1, 1.15, 1.2, 1.5]
        assert bool(detect_outliers_iqr(values, fence_multiplier=1.5)[-1]) is True
        assert bool(detect_outliers_iqr(values, fence_multiplier=3.0)[-1]) is False

    def test_default_fence_is_1_5(self):
        """Default behavior matches the classic Tukey fence."""
        values = [10.0, 10.1, 9.9, 10.05, 9.95, 100.0]
        assert detect_outliers_iqr(values) == detect_outliers_iqr(values, fence_multiplier=1.5)

    def test_returns_real_python_bools(self):
        """The `list[bool]` annotation must hold literally, not just truthily.

        Comparing a np.float64 yields np.bool_, and `sum()` over those gives
        np.int64 — which `json` refuses to serialize (unlike np.float64, which
        subclasses float and slips through). That surfaced as a crash writing
        a run manifest, so the element type is load-bearing, not cosmetic.
        Note the >= 4 path: fewer than 4 samples short-circuits to real bools.
        """
        for values in ([10.0, 10.1, 9.9, 10.05, 9.95, 100.0], [1.0, 2.0, 3.0]):
            for flag in detect_outliers_iqr(values):
                assert type(flag) is bool, f"got {type(flag)} for {len(values)} samples"


class TestCalculateRobustMetrics:
    """Tests for robust statistics (A3)."""

    def test_basic_metrics(self):
        samples = [10.0, 10.1, 9.9, 10.05, 9.95]
        result = calculate_robust_metrics(samples)
        assert "mean" in result
        assert "std" in result
        assert "median" in result
        assert "mad" in result
        assert result["data_quality"] == "OK"

    def test_data_quality_warn(self):
        """More than 20% outliers should trigger WARN."""
        # 4 normal + 2 outliers = 33% outliers
        samples = [10.0, 10.0, 10.0, 10.0, 100.0, 0.1]
        result = calculate_robust_metrics(samples)
        assert result["data_quality"] == "WARN"
        assert result["outlier_count"] >= 2

    def test_mad_matches_std_for_normal(self):
        """For normal data, MAD*1.4826 should approximate std."""
        rng = np.random.default_rng(42)
        samples = rng.normal(10, 2, 1000).tolist()
        result = calculate_robust_metrics(samples)
        # MAD should be within 20% of std for large normal samples
        ratio = result["mad"] / result["std"]
        assert 0.8 < ratio < 1.2

    def test_empty_samples(self):
        result = calculate_robust_metrics([])
        assert result["mean"] == 0.0
        assert result["data_quality"] == "OK"

    def test_block_is_json_serializable(self):
        """This block lands verbatim in a run manifest, so it must serialize.

        Regression: with >= 4 identical samples, `outlier_count` came back as
        np.int64 and `json.dumps` raised "Object of type int64 is not JSON
        serializable", so persisting an adaptive-sampling run crashed after
        every trial had already succeeded.
        """
        for samples in ([1.0] * 5, [10.0, 10.1, 9.9, 10.05, 9.95, 100.0]):
            block = calculate_robust_metrics(samples)
            json.dumps(block)  # must not raise
            assert type(block["outlier_count"]) is int


class TestValidateDistributionReturnsNativeTypes:
    """`is_normal` came from `p_value > 0.05` on a numpy scalar, which yields
    np.bool_ — json.dumps refuses it, so this would crash a manifest write the
    moment validate_distribution reached one (the same failure mode that took
    down adaptive runs via detect_outliers_iqr).

    Truthiness assertions pass on np.bool_, and numpy 2 reports
    `type(np.True_).__name__` as "bool", so both of the obvious checks look
    clean while the bug is live. Assert identity and round-trip through JSON.
    """

    def _samples(self) -> list[float]:
        rng = np.random.default_rng(42)
        samples: list[float] = rng.normal(10, 1, 100).tolist()
        return samples

    def test_is_normal_is_exactly_a_python_bool(self):
        result = validate_distribution(self._samples())

        assert type(result["is_normal"]) is bool

    def test_result_is_json_serializable(self):
        result = validate_distribution(self._samples())

        json.dumps(result)  # raises TypeError on any numpy scalar

    def test_insufficient_data_keeps_is_normal_none(self):
        """The n < 3 short-circuit returns None and must stay None."""
        result = validate_distribution([1.0, 2.0])

        assert result["is_normal"] is None

    def test_non_normal_data_is_normal_is_exactly_false(self):
        rng = np.random.default_rng(42)
        samples = rng.exponential(2, 100).tolist()

        result = validate_distribution(samples)

        assert result["is_normal"] is False


class TestValidateDistribution:
    """Tests for normality testing (A4)."""

    def test_normal_data(self):
        """Data drawn from normal distribution should be flagged NORMAL."""
        rng = np.random.default_rng(42)
        samples = rng.normal(10, 1, 100).tolist()
        result = validate_distribution(samples)
        assert result["distribution_flag"] == "NORMAL"
        assert result["is_normal"]
        assert result["shapiro_p_value"] > 0.05

    def test_skewed_data(self):
        """Highly skewed data should be flagged NON_NORMAL."""
        rng = np.random.default_rng(42)
        samples = rng.exponential(2, 100).tolist()
        result = validate_distribution(samples)
        assert result["distribution_flag"] == "NON_NORMAL"
        assert result["skewness"] > 0  # Exponential is right-skewed

    def test_insufficient_data(self):
        """n < 3 should return INSUFFICIENT_DATA."""
        result = validate_distribution([1.0, 2.0])
        assert result["distribution_flag"] == "INSUFFICIENT_DATA"
        assert result["shapiro_p_value"] is None

    def test_single_sample(self):
        result = validate_distribution([5.0])
        assert result["distribution_flag"] == "INSUFFICIENT_DATA"

    def test_returns_skewness_and_kurtosis(self):
        rng = np.random.default_rng(42)
        samples = rng.normal(10, 1, 50).tolist()
        result = validate_distribution(samples)
        assert "skewness" in result
        assert "kurtosis" in result
        assert isinstance(result["skewness"], float)
        assert isinstance(result["kurtosis"], float)
