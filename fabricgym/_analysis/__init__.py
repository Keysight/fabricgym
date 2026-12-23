"""Statistical analysis and sampling strategies for FabricGym experiments."""

from fabricgym._analysis.network import analyze_ecmp_distribution
from fabricgym._analysis.sampling import (
    AdaptiveSamplingStrategy,
    FixedIterationStrategy,
    SamplingStrategy,
)
from fabricgym._analysis.statistics import (
    calculate_confidence_interval,
    calculate_repeatability_metrics,
    calculate_robust_metrics,
    detect_outliers_iqr,
    pairwise_significance_test,
    validate_distribution,
)

__all__ = [
    "AdaptiveSamplingStrategy",
    "FixedIterationStrategy",
    "SamplingStrategy",
    "analyze_ecmp_distribution",
    "calculate_confidence_interval",
    "calculate_repeatability_metrics",
    "calculate_robust_metrics",
    "detect_outliers_iqr",
    "pairwise_significance_test",
    "validate_distribution",
]
