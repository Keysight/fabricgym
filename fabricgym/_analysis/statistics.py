"""
Statistical analysis functions for FabricGym experiment results.

Provides:
- Coefficient of Variation (CV) and repeatability metrics (A1)
- Confidence intervals (A1/A2)
- Pairwise significance testing with Bonferroni correction (A2)
- IQR-based outlier detection and robust statistics (A3)
- Normality testing and distribution validation (A4)
"""

from typing import Optional

import numpy as np
import pandas as pd
from scipy import stats

# ---------------------------------------------------------------------------
# A1: Repeatability metrics (CV, CI)
# ---------------------------------------------------------------------------


def calculate_repeatability_metrics(jct_samples: list[float]) -> dict:
    """
    Calculate repeatability metrics for a set of JCT samples.

    Uses Coefficient of Variation (CV) as a scale-invariant measure of
    variability. CV < 10% indicates acceptable reproducibility per
    benchmarking best practices (RFC 2544, MLPerf).

    Args:
        jct_samples: List of JCT values from repeated measurements.

    Returns:
        Dict with keys:
            - mean: arithmetic mean
            - std: sample standard deviation (ddof=1)
            - cv_pct: coefficient of variation as percentage
            - ci_95_lower: lower bound of 95% confidence interval
            - ci_95_upper: upper bound of 95% confidence interval
            - passes_repeatability: True if CV < 10%

    Since: v1.0.0
    """
    arr = np.array(jct_samples, dtype=np.float64)
    n = len(arr)

    if n < 2:
        mean_val = float(arr[0]) if n == 1 else 0.0
        return {
            "mean": mean_val,
            "std": 0.0,
            "cv_pct": 0.0,
            "ci_95_lower": mean_val,
            "ci_95_upper": mean_val,
            "passes_repeatability": True,
        }

    mean_val = float(np.mean(arr))
    std_val = float(np.std(arr, ddof=1))
    # JCT samples are expected to be strictly positive. If the mean is
    # zero or negative (e.g., all-zero mocked data in tests, or pathological
    # inputs), CV is undefined — return inf so `passes_repeatability` is
    # False and the adaptive sampler does not silently converge (audit B3).
    cv_pct = (std_val / mean_val) * 100 if mean_val > 0 else float("inf")

    ci_lower, ci_upper = calculate_confidence_interval(jct_samples)

    return {
        "mean": mean_val,
        "std": std_val,
        "cv_pct": cv_pct,
        "ci_95_lower": ci_lower,
        "ci_95_upper": ci_upper,
        "passes_repeatability": cv_pct < 10.0,
    }


def calculate_confidence_interval(
    samples: list[float],
    confidence: float = 0.95,
) -> tuple[float, float]:
    """
    Calculate confidence interval for the mean.

    Uses the Student's t-distribution at every sample size (n - 1 degrees
    of freedom), which converges on the normal approximation as n grows.
    Fewer than two samples give a zero-width interval at the value (0.0
    for none).

    Args:
        samples: List of sample values.
        confidence: Confidence level (default 0.95 for 95% CI).

    Returns:
        Tuple of (lower_bound, upper_bound).

    Since: v1.0.0
    """
    arr = np.array(samples, dtype=np.float64)
    n = len(arr)

    if n < 2:
        val = float(arr[0]) if n == 1 else 0.0
        return (val, val)

    mean_val = float(np.mean(arr))
    sem = float(stats.sem(arr))

    # Use t-distribution
    alpha = 1 - confidence
    t_crit = float(stats.t.ppf(1 - alpha / 2, df=n - 1))
    margin = t_crit * sem

    return (mean_val - margin, mean_val + margin)


# ---------------------------------------------------------------------------
# A2: Statistical significance testing
# ---------------------------------------------------------------------------


def pairwise_significance_test(
    fabric_results: dict[str, list[float]],
    baseline_name: Optional[str] = None,
) -> pd.DataFrame:
    """
    Perform pairwise t-tests with Bonferroni correction.

    Compares each fabric against a baseline (first fabric if not specified).
    Uses Welch's t-test (unequal variance assumption).

    Args:
        fabric_results: Dict mapping fabric name to list of JCT samples.
        baseline_name: Name of baseline fabric. If None, uses first key.

    Returns:
        DataFrame with columns: fabric, baseline, t_statistic, p_value,
        p_value_corrected, significance.

    Significance markers:
        - "***": p < 0.001
        - "**": p < 0.01
        - "*": p < 0.05
        - "ns": not significant

    Since: v1.0.0
    """
    names = list(fabric_results.keys())
    if len(names) < 2:
        return pd.DataFrame(
            columns=[
                "fabric",
                "baseline",
                "t_statistic",
                "p_value",
                "p_value_corrected",
                "significance",
            ]
        )

    if baseline_name is None:
        baseline_name = names[0]

    baseline_data = np.array(fabric_results[baseline_name])
    comparisons = [n for n in names if n != baseline_name]
    num_comparisons = len(comparisons)

    rows = []
    for name in comparisons:
        other_data = np.array(fabric_results[name])

        # Welch's t-test (does not assume equal variance)
        t_stat, p_val = stats.ttest_ind(baseline_data, other_data, equal_var=False)

        # Bonferroni correction
        p_corrected = min(p_val * num_comparisons, 1.0)

        # Significance marker
        if p_corrected < 0.001:
            sig = "***"
        elif p_corrected < 0.01:
            sig = "**"
        elif p_corrected < 0.05:
            sig = "*"
        else:
            sig = "ns"

        rows.append(
            {
                "fabric": name,
                "baseline": baseline_name,
                "t_statistic": float(t_stat),
                "p_value": float(p_val),
                "p_value_corrected": float(p_corrected),
                "significance": sig,
            }
        )

    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# A3: Outlier detection and robust statistics
# ---------------------------------------------------------------------------


def detect_outliers_iqr(values: list[float], fence_multiplier: float = 1.5) -> list[bool]:
    """
    Detect outliers using the IQR (Interquartile Range) method.

    Points outside [Q1 - k*IQR, Q3 + k*IQR] are flagged as outliers.
    Default k=1.5 is the Tukey fence; pass a larger value (e.g. 3.0)
    for heavy-tailed distributions like network latency — a single
    tail event from congestion should not flip `data_quality` to WARN.

    Args:
        values: List of numeric values.
        fence_multiplier: IQR multiplier for the fence (default 1.5).

    Returns:
        Boolean list where True indicates an outlier.

    Since: v1.0.0
    """
    arr = np.array(values, dtype=np.float64)

    if len(arr) < 4:
        return [False] * len(arr)

    q1 = float(np.percentile(arr, 25))
    q3 = float(np.percentile(arr, 75))
    iqr = q3 - q1

    lower = q1 - fence_multiplier * iqr
    upper = q3 + fence_multiplier * iqr

    # bool() is load-bearing: `v` is np.float64, so the comparison yields
    # np.bool_, and sum() over those returns np.int64 — which json refuses to
    # serialize, breaking run-manifest writes. (np.float64 subclasses float and
    # serializes fine, so this is the only numpy type that leaks this far.)
    return [bool(v < lower or v > upper) for v in arr]


def calculate_robust_metrics(jct_samples: list[float]) -> dict:
    """
    Calculate both standard and robust statistics.

    Robust statistics (median, MAD) are less sensitive to outliers than
    mean/std. Reports both so users can compare.

    Args:
        jct_samples: List of JCT values.

    Returns:
        Dict with keys:
            - mean, std: standard statistics
            - median: median value
            - mad: Median Absolute Deviation (scaled to match std for normal data)
            - outlier_count: number of IQR outliers
            - outlier_pct: percentage of outliers
            - data_quality: "OK" if outlier_pct <= 20%, "WARN" otherwise

    Since: v1.0.0
    """
    arr = np.array(jct_samples, dtype=np.float64)
    n = len(arr)

    if n == 0:
        return {
            "mean": 0.0,
            "std": 0.0,
            "median": 0.0,
            "mad": 0.0,
            "outlier_count": 0,
            "outlier_pct": 0.0,
            "data_quality": "OK",
        }

    mean_val = float(np.mean(arr))
    std_val = float(np.std(arr, ddof=1)) if n > 1 else 0.0
    median_val = float(np.median(arr))

    # MAD scaled by 1.4826 to be consistent estimator of std for normal data
    mad_val = float(np.median(np.abs(arr - median_val))) * 1.4826

    outliers = detect_outliers_iqr(jct_samples)
    outlier_count = int(sum(outliers))
    outlier_pct = (outlier_count / n) * 100 if n > 0 else 0.0

    return {
        "mean": mean_val,
        "std": std_val,
        "median": median_val,
        "mad": mad_val,
        "outlier_count": outlier_count,
        "outlier_pct": outlier_pct,
        "data_quality": "WARN" if outlier_pct > 20.0 else "OK",
    }


# ---------------------------------------------------------------------------
# A4: Normality testing and distribution validation
# ---------------------------------------------------------------------------


def validate_distribution(samples: list[float]) -> dict:
    """
    Test whether samples follow a normal distribution.

    Uses Shapiro-Wilk test (best for n < 5000) and reports skewness
    and kurtosis for distribution characterization.

    Args:
        samples: List of sample values. Requires n >= 3 for Shapiro-Wilk.

    Returns:
        Dict with keys:
            - shapiro_p_value: p-value from Shapiro-Wilk test (None if n < 3)
            - is_normal: True if p > 0.05
            - skewness: sample skewness (>0 = right tail)
            - kurtosis: excess kurtosis (>0 = heavy tails vs normal)
            - distribution_flag: "NORMAL", "NON_NORMAL", or "INSUFFICIENT_DATA"

    Interpretation guide:
        - Normal (skew ~ 0, kurtosis ~ 0): Healthy, predictable
        - Right-skewed (skew > 1): Some flows delayed
        - Heavy tails (kurtosis > 3): High variability, possible congestion

    Since: v1.0.0
    """
    arr = np.array(samples, dtype=np.float64)
    n = len(arr)

    if n < 3:
        return {
            "shapiro_p_value": None,
            "is_normal": None,
            "skewness": None,
            "kurtosis": None,
            "distribution_flag": "INSUFFICIENT_DATA",
        }

    # Shapiro-Wilk test
    stat, p_value = stats.shapiro(arr)
    # bool() is load-bearing: p_value is an np.float64, so the comparison
    # yields np.bool_, which json refuses to serialize — the same leak that
    # broke run-manifest writes via detect_outliers_iqr. Note numpy 2 reports
    # type(np.True_).__name__ as "bool", so this is invisible to a type-name
    # check; assert `type(x) is bool` instead.
    is_normal = bool(p_value > 0.05)

    skewness_val = float(stats.skew(arr))
    kurtosis_val = float(stats.kurtosis(arr))

    return {
        "shapiro_p_value": float(p_value),
        "is_normal": is_normal,
        "skewness": skewness_val,
        "kurtosis": kurtosis_val,
        "distribution_flag": "NORMAL" if is_normal else "NON_NORMAL",
    }
