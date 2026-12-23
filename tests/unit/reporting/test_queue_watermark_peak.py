"""queue_watermark_peak distinguishes absent telemetry from quiet queues.

The buffer-occupancy section uses this to render "congestion-free, peak N
bytes" instead of the misleading "no data" placeholder when watermark data
is present but never crossed the noise floor.
"""

from unittest.mock import MagicMock

import pandas as pd
import pytest

from fabricgym._reporting.prepare import queue_watermark_peak


def _loader(ts: pd.DataFrame | None) -> MagicMock:
    loader = MagicMock()
    loader.timeseries.return_value = ts
    return loader


def test_returns_none_without_timeseries() -> None:
    assert queue_watermark_peak(_loader(None)) is None
    assert queue_watermark_peak(_loader(pd.DataFrame())) is None


def test_returns_none_without_queue_column() -> None:
    ts = pd.DataFrame({"metric": ["fabricgym_iface_in_octets"], "value": [1.0]})
    assert queue_watermark_peak(_loader(ts)) is None


def test_returns_none_without_watermark_rows() -> None:
    ts = pd.DataFrame({"metric": ["fabricgym_queue_out_pkts"], "value": [1.0], "queue": ["3"]})
    assert queue_watermark_peak(_loader(ts)) is None


def test_returns_peak_below_noise_floor() -> None:
    ts = pd.DataFrame(
        {
            "metric": ["fabricgym_queue_shared_watermark_bytes"] * 3,
            "value": [0.0, 1024.0, 512.0],
            "queue": ["0", "3", "3"],
        }
    )
    assert queue_watermark_peak(_loader(ts)) == pytest.approx(1024.0)


def test_ignores_blank_queue_labels() -> None:
    ts = pd.DataFrame(
        {
            "metric": ["fabricgym_queue_shared_watermark_bytes"] * 2,
            "value": [9999.0, 100.0],
            "queue": ["", "3"],
        }
    )
    assert queue_watermark_peak(_loader(ts)) == pytest.approx(100.0)
