"""Shared helpers a methodology's plugin uses to resolve relative sweep levels."""

from __future__ import annotations

import math
from collections.abc import Sequence

from fabricgym._methodologies.values import MethodologyError


def percent_of_range(percents: Sequence[float], minimum: float, maximum: float) -> list[float]:
    """Turn percentages of a range into absolute levels.

    Each level is `minimum + p / 100 * (maximum - minimum)`.

    Args:
        percents: Percentages of the range, each 0 to 100 inclusive.
        minimum: The value 0 percent maps to.
        maximum: The value 100 percent maps to.

    Returns:
        One level per percent, in the order given.

    Raises:
        MethodologyError: A percent is outside 0 to 100.

    Since: v1.0.0
    """
    for p in percents:
        if not 0 <= p <= 100:
            raise MethodologyError(f"percent {p} is outside 0-100")
    return [minimum + p / 100 * (maximum - minimum) for p in percents]


def stepped(minimum: float, maximum: float, step: float) -> list[float]:
    """Evenly spaced levels from `minimum` to `maximum`, no further apart than `step`.

    Uses the smallest `n` with `(maximum - minimum) / n <= step`, then `n + 1`
    evenly spaced values including both ends. The values are not rounded.

    Args:
        minimum: The first level.
        maximum: The last level.
        step: The largest gap allowed between neighbouring levels.

    Returns:
        The levels, ascending from `minimum` to `maximum`. A single level when
        the two are equal.

    Raises:
        MethodologyError: `step` is not positive, or `maximum` is below `minimum`.

    Since: v1.0.0
    """
    if step <= 0:
        raise MethodologyError(f"step must be positive, got {step}")
    if maximum < minimum:
        raise MethodologyError(f"maximum {maximum} is below minimum {minimum}")
    span = maximum - minimum
    if span == 0:
        return [minimum]
    n = math.ceil(span / step)
    return [minimum + span * i / n for i in range(n + 1)]


def nearest_supported(value: float, supported: Sequence[float]) -> float:
    """The supported value closest to `value`; a tie goes to the lower one.

    Used to snap a computed level to one the hardware accepts, for example a
    clock frequency from a short list. The distance is absolute, not relative.

    Args:
        value: The wanted value.
        supported: The values the hardware supports.

    Returns:
        The member of `supported` nearest `value`.

    Raises:
        MethodologyError: `supported` is empty.

    Since: v1.0.0
    """
    if not supported:
        raise MethodologyError("no supported values to choose from")
    return min(supported, key=lambda s: (abs(s - value), s))
