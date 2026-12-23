"""
Sampling strategies for FabricGym experiment iterations.

Provides fixed and adaptive iteration strategies per Enhancement A5.
RFC Section 2.1 specifies "minimum of 5 iterations per message size."

Tiers:
- RFC-compliant: n >= 5 (meets specification)
- Recommended: n >= 10 (80% statistical power)
- Enhanced: Adaptive (stop when CV < threshold or hit max)
"""

from typing import Protocol, runtime_checkable

import numpy as np


@runtime_checkable
class SamplingStrategy(Protocol):
    """Protocol for iteration sampling strategies.

    A strategy decides, after each trial repetition, whether the workload
    runs another one. The trial runner asks it before every repetition with
    each finished trial's ``jct_seconds`` (the value the trial reported, or
    its wall-clock time when it reported none), starting from an empty
    list, and stops at the first ``continue: False``. Two implementations ship:
    [`FixedIterationStrategy`][fabricgym.analysis.FixedIterationStrategy]
    for a set count and
    [`AdaptiveSamplingStrategy`][fabricgym.analysis.AdaptiveSamplingStrategy]
    for stopping once the samples settle. A workload's
    ``adaptive_sampling`` setting picks between them; any object with a
    matching ``should_continue`` satisfies the protocol.

    Since: v1.0.0
    """

    def should_continue(self, results_so_far: list[float]) -> dict:
        """
        Decide whether to continue sampling.

        Args:
            results_so_far: JCT values collected so far.

        Returns:
            Dict with keys:
                - continue: bool, whether to run another iteration
                - reason: str, human-readable explanation
                - warning: str (optional), if stopping early with concerns
        """
        ...


class FixedIterationStrategy:
    """
    Fixed number of iterations (default behavior).

    Asks for another iteration until ``iterations`` results exist, then
    stops, whatever the spread of the results. It never returns a
    ``warning``. Used when a workload does not enable adaptive sampling.

    Args:
        iterations: Number of iterations to run.

    Since: v1.0.0
    """

    def __init__(self, iterations: int = 5):
        if iterations < 1:
            raise ValueError("iterations must be >= 1")
        self.iterations = iterations
        """Number of results to collect before stopping; at least 1."""

    def should_continue(self, results_so_far: list[float]) -> dict:
        """Continue until ``iterations`` results exist.

        Args:
            results_so_far: Results collected so far; only their count is
                read.

        Returns:
            Dict with ``continue`` (bool) and ``reason`` (str).
        """
        n = len(results_so_far)
        if n < self.iterations:
            return {
                "continue": True,
                "reason": f"Need {self.iterations} iterations, have {n}",
            }
        return {
            "continue": False,
            "reason": f"Completed {self.iterations} iterations",
        }


class AdaptiveSamplingStrategy:
    """
    Adaptive sampling: stop when CV drops below threshold.

    Runs at least min_iter iterations, then checks CV after each.
    Stops when CV < cv_threshold or max_iter reached.

    Args:
        min_iter: Minimum iterations before checking CV (default 10).
        max_iter: Maximum iterations ceiling (default 50).
        cv_threshold: CV percentage threshold to stop (default 10.0).

    Since: v1.0.0
    """

    RFC_MINIMUM = 5
    """Absolute floor on ``min_iter``: five iterations per message size.

    The constructor rejects a smaller ``min_iter``, and the trial runner
    raises a workload's ``repetitions`` to at least this value when
    adaptive sampling is on."""

    def __init__(
        self,
        min_iter: int = 10,
        max_iter: int = 50,
        cv_threshold: float = 10.0,
    ):
        if min_iter < self.RFC_MINIMUM:
            raise ValueError(f"min_iter must be >= {self.RFC_MINIMUM} (RFC minimum)")
        if max_iter < min_iter:
            raise ValueError("max_iter must be >= min_iter")
        if cv_threshold <= 0:
            raise ValueError("cv_threshold must be > 0")

        self.min_iter = min_iter
        """Iterations always run before the CV is checked; at least
        ``RFC_MINIMUM``."""
        self.max_iter = max_iter
        """Ceiling on iterations; reaching it stops sampling with a
        ``warning`` if the CV is still above ``cv_threshold``. At least
        ``min_iter``."""
        self.cv_threshold = cv_threshold
        """Coefficient of variation, in percent, below which sampling stops
        (strictly less than). Must be above 0."""

    def should_continue(self, results_so_far: list[float]) -> dict:
        """Continue until ``min_iter`` results exist and the CV is low.

        Below ``min_iter`` results it always continues. From then on it
        computes the sample CV (sample standard deviation over mean, in
        percent) after every result and stops when it falls below
        ``cv_threshold``, or at ``max_iter`` with a ``warning``. A
        non-positive mean makes the CV infinite, so pathological data never
        counts as converged.

        Args:
            results_so_far: Results collected so far, in order; positive
                values such as trial durations in seconds.

        Returns:
            Dict with ``continue`` (bool) and ``reason`` (str), plus
            ``warning`` (str) when it stops at ``max_iter`` without
            converging.
        """
        n = len(results_so_far)

        # Always run until min_iter
        if n < self.min_iter:
            return {
                "continue": True,
                "reason": f"Need minimum {self.min_iter} iterations, have {n}",
            }

        # Check CV. Non-positive mean → CV undefined; use inf to prevent
        # false convergence on pathological data (audit B3).
        arr = np.array(results_so_far, dtype=np.float64)
        mean_val = float(np.mean(arr))
        std_val = float(np.std(arr, ddof=1))
        cv = (std_val / mean_val) * 100 if mean_val > 0 else float("inf")

        if cv < self.cv_threshold:
            return {
                "continue": False,
                "reason": f"CV={cv:.2f}% < {self.cv_threshold}% threshold after {n} iterations",
            }

        # Hit max ceiling
        if n >= self.max_iter:
            return {
                "continue": False,
                "reason": f"Reached max iterations ({self.max_iter})",
                "warning": f"CV={cv:.2f}% still above {self.cv_threshold}% threshold",
            }

        return {
            "continue": True,
            "reason": f"CV={cv:.2f}% > {self.cv_threshold}% threshold, continuing ({n}/{self.max_iter})",
        }
