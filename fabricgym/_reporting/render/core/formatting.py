"""Shared human-readable formatting helpers for charts and tables."""

from __future__ import annotations


def _three_sig_figs(value: float) -> str:
    # Through float so 1000 prints as "1000", not ``.3g``'s "1e+03".
    return f"{float(f'{value:.3g}'):g}"


def format_msg_size(mb: float) -> str:
    """Human-readable label for a message size given in MB.

    Rounded to three significant figures: a workload that pads its payload
    records 32 MB as 32.015625 MB, and the label names the size swept, not
    the padding.

    Args:
        mb: The message size in megabytes.

    Returns:
        The label: KB below 1 MB, GB from 1024 MB, MB otherwise.

    Since: v1.0.0
    """
    if mb >= 1024:
        return f"{_three_sig_figs(mb / 1024)} GB"
    if mb < 1:
        return f"{_three_sig_figs(mb * 1024)} KB"
    return f"{_three_sig_figs(mb)} MB"


def format_duration_ns(ns: float) -> str:
    """Human-readable label for a duration given in nanoseconds."""
    if ns < 1e3:
        return f"{ns:g} ns"
    if ns < 1e6:
        return f"{ns / 1e3:g} µs"
    if ns < 1e9:
        return f"{ns / 1e6:g} ms"
    return f"{ns / 1e9:g} s"
