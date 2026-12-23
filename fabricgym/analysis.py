"""Statistics and sampling helpers (analysts).

Canonical import style: ``from fabricgym import analysis``.

Plain functions over numbers a run has already produced. None of them reads
a run directory or touches a fabric, so each works the same in a notebook,
a test or a report. They fall into five groups:

- **Repeatability.**
  [`calculate_repeatability_metrics`][fabricgym.analysis.calculate_repeatability_metrics]
  summarises a set of JCT samples: mean, spread, coefficient of variation
  and a 95% confidence interval.
  [`calculate_robust_metrics`][fabricgym.analysis.calculate_robust_metrics]
  adds the median and MAD and flags outlier-heavy data, built on
  [`detect_outliers_iqr`][fabricgym.analysis.detect_outliers_iqr];
  [`calculate_confidence_interval`][fabricgym.analysis.calculate_confidence_interval]
  and [`validate_distribution`][fabricgym.analysis.validate_distribution]
  stand alone.
- **Comparison.**
  [`pairwise_significance_test`][fabricgym.analysis.pairwise_significance_test]
  tests each fabric's samples against a baseline's;
  [`analyze_ecmp_distribution`][fabricgym.analysis.analyze_ecmp_distribution]
  judges how evenly traffic spread over equal-cost links.
- **Sampling.** A
  [`SamplingStrategy`][fabricgym.analysis.SamplingStrategy] decides after
  each repetition whether a trial runs again:
  [`FixedIterationStrategy`][fabricgym.analysis.FixedIterationStrategy]
  for a set count,
  [`AdaptiveSamplingStrategy`][fabricgym.analysis.AdaptiveSamplingStrategy]
  until the coefficient of variation settles.
- **Fairness.** [`jain_index`][fabricgym.analysis.jain_index] scores how
  evenly bytes spread over links, and
  [`random_hashing_expectation`][fabricgym.analysis.random_hashing_expectation]
  gives the score random flow hashing would reach.
  [`trim_window`][fabricgym.analysis.trim_window] keeps the samples inside a
  measurement window, then
  [`overall_jfi`][fabricgym.analysis.overall_jfi] and
  [`interval_jfi`][fabricgym.analysis.interval_jfi] score a frame of
  per-link byte counts over the whole window or sample by sample.
- **RoCEv2 arithmetic.** [`rocev2_ib_mtu`][fabricgym.analysis.rocev2_ib_mtu]
  turns a link's Ethernet MTU into the IB path MTU a queue pair
  negotiates, and
  [`rocev2_protocol_overhead`][fabricgym.analysis.rocev2_protocol_overhead]
  turns that into wire bytes per payload byte.
"""

from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_EXPORTS: ExportMap = {
    "AdaptiveSamplingStrategy": "fabricgym._analysis.sampling",
    "FixedIterationStrategy": "fabricgym._analysis.sampling",
    "SamplingStrategy": "fabricgym._analysis.sampling",
    "analyze_ecmp_distribution": "fabricgym._analysis.network",
    "calculate_confidence_interval": "fabricgym._analysis.statistics",
    "calculate_repeatability_metrics": "fabricgym._analysis.statistics",
    "calculate_robust_metrics": "fabricgym._analysis.statistics",
    "detect_outliers_iqr": "fabricgym._analysis.statistics",
    "pairwise_significance_test": "fabricgym._analysis.statistics",
    "interval_jfi": "fabricgym._analysis.fairness",
    "jain_index": "fabricgym._analysis.fairness",
    "overall_jfi": "fabricgym._analysis.fairness",
    "random_hashing_expectation": "fabricgym._analysis.fairness",
    "trim_window": "fabricgym._analysis.fairness",
    "rocev2_ib_mtu": "fabricgym._analysis.network",
    "rocev2_protocol_overhead": "fabricgym._analysis.network",
    "validate_distribution": "fabricgym._analysis.statistics",
}
__all__ = sorted(_EXPORTS)
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)

if TYPE_CHECKING:  # static visibility for mypy/IDEs
    from fabricgym._analysis.fairness import (
        interval_jfi,  # noqa: F401
        jain_index,  # noqa: F401
        overall_jfi,  # noqa: F401
        random_hashing_expectation,  # noqa: F401
        trim_window,  # noqa: F401
    )
    from fabricgym._analysis.network import (
        analyze_ecmp_distribution,  # noqa: F401
        rocev2_ib_mtu,  # noqa: F401
        rocev2_protocol_overhead,  # noqa: F401
    )
    from fabricgym._analysis.sampling import (
        AdaptiveSamplingStrategy,  # noqa: F401
        FixedIterationStrategy,  # noqa: F401
        SamplingStrategy,  # noqa: F401
    )
    from fabricgym._analysis.statistics import (
        calculate_confidence_interval,  # noqa: F401
        calculate_repeatability_metrics,  # noqa: F401
        calculate_robust_metrics,  # noqa: F401
        detect_outliers_iqr,  # noqa: F401
        pairwise_significance_test,  # noqa: F401
        validate_distribution,  # noqa: F401
    )
