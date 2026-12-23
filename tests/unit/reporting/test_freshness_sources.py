"""The health panel reads every source's target gauge and the manifest's
telemetry block."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pandas as pd
import pytest

from fabricgym._domain.telemetry_sources import health_metrics
from fabricgym._reporting.data.freshness import (
    compute_target_health_gaps,
    is_unmonitored,
    unrecorded_nodes,
)

START = datetime(2026, 5, 7, 12, 0, 0, tzinfo=timezone.utc)


def _loader(df: pd.DataFrame | None, manifest: dict) -> MagicMock:
    loader = MagicMock()
    loader.timeseries.return_value = df
    loader.time_range.return_value = (START, START + timedelta(seconds=120))
    loader.manifest.return_value = manifest
    return loader


def _gauge(metric: str, node: str, values: list[int]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "metric": metric,
            "timestamp": [
                int((START + timedelta(seconds=10 * i)).timestamp() * 1000)
                for i in range(len(values))
            ],
            "value": [float(v) for v in values],
            "node": node,
            "interface": "",
        }
    )


@pytest.mark.unit
def test_every_source_declares_its_gauge() -> None:
    assert health_metrics() == ["fabricgym_netdev_target_up", "gnmic_target_state"]
    assert health_metrics(["netdev", "otlp"]) == ["fabricgym_netdev_target_up"]


@pytest.mark.unit
def test_health_panel_reads_netdev_gauge() -> None:
    df = _gauge("fabricgym_netdev_target_up", "h1", [1, 0, 0, 0, 1])
    gaps = compute_target_health_gaps(_loader(df, {}))
    assert [(g.target, g.duration_s) for g in gaps] == [("h1", 20.0)]


@pytest.mark.unit
def test_health_panel_reports_disabled_run() -> None:
    loader = _loader(None, {"telemetry": {"status": "disabled"}})
    assert is_unmonitored(loader) is True
    assert unrecorded_nodes(loader) == {}
    assert is_unmonitored(_loader(None, {"telemetry": {"status": "ok"}})) is False
    assert is_unmonitored(_loader(None, {})) is False


@pytest.mark.unit
def test_unrecorded_nodes_from_expected_and_recorded() -> None:
    manifest = {
        "telemetry": {
            "status": "failed",
            "expected": {"nodes": {"gnmi": ["s1", "l1"], "netdev": ["h1"]}, "workload": []},
            "recorded": {"gnmi": ["s1"], "netdev": ["h1"]},
        }
    }
    assert unrecorded_nodes(_loader(None, manifest)) == {"gnmi": ["l1"]}


@pytest.mark.unit
def test_target_gauges_never_match_a_data_regex() -> None:
    import re

    from fabricgym._infrastructure.telemetry import netdev_source, verification

    for regex in (verification.DATA_SERIES_REGEX, netdev_source.DATA_SERIES_REGEX):
        for gauge in health_metrics():
            assert re.fullmatch(regex, gauge) is None, (regex, gauge)
