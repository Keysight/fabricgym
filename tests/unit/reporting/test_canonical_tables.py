"""Canonical table builders: golden column sets and derivations."""

import pandas as pd
import pytest

from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.prepare import (
    BufferOccupancyData,
    IngressUtilizationData,
    PFCStatisticsData,
    UplinkUtilizationData,
)
from fabricgym._reporting.tables import (
    TABLE_COLUMNS,
    build_fabric_summary,
    build_interface_rates,
    build_pfc_totals,
    build_queue_watermarks,
)

pytestmark = pytest.mark.unit


def make_manifest(sweep_results=None, **overrides):
    manifest = {
        "topology": {"name": "clos-4h", "type": "clos", "measured_bandwidth_gbps": 100.0},
        "workload": {"kind": "traffic", "repetitions": 20},
        "metrics": {"type": "sweep", "sweep_results": sweep_results or []},
    }
    manifest.update(overrides)
    return manifest


SWEEP = [
    {
        "message_size_mb": 128.0,
        "effective_bandwidth_gbps": 80.0,
        "jct_mean": 0.10,
        "jct_min": 0.09,
        "jct_max": 0.12,
        "jct_cv_pct": 2.0,
        "ci_95_lower": 0.095,
        "ci_95_upper": 0.105,
        "bandwidth_utilization_pct": 80.0,
        "repetitions": 20,
        "jct_samples": [0.12, 0.10, 0.10, 0.10, 0.09],
    },
    {
        "message_size_mb": 1024.0,
        "effective_bandwidth_gbps": 90.0,
        "jct_mean": 0.80,
        "jct_min": 0.78,
        "jct_max": 0.84,
        "jct_cv_pct": 1.0,
        "ci_95_lower": 0.79,
        "ci_95_upper": 0.81,
        "bandwidth_utilization_pct": 90.0,
        "repetitions": 20,
        "jct_samples": [0.84, 0.80, 0.80, 0.79, 0.78],
    },
]


def test_interface_rates_combines_ingress_and_uplink(monkeypatch):
    from fabricgym._reporting import tables as tables_mod

    ts = pd.to_datetime([1000, 2000], unit="ms", utc=True)
    ingress = IngressUtilizationData(
        df=pd.DataFrame(
            {
                "timestamp_dt": ts,
                "interface": ["leaf1→host1", "leaf1→host2"],
                "rate_gbps": [1.0, 2.0],
            }
        )
    )
    uplink = UplinkUtilizationData(df=pd.DataFrame({"timestamp_dt": ts, "rate_gbps": [3.0, 4.0]}))
    monkeypatch.setattr(tables_mod.data_mod, "prepare_ingress_utilization", lambda _: ingress)
    monkeypatch.setattr(tables_mod.data_mod, "prepare_uplink_utilization", lambda _: uplink)

    loader = RunDataLoader.from_manifest(make_manifest(SWEEP))
    df = build_interface_rates(loader)
    assert list(df.columns) == TABLE_COLUMNS["interface_rates"]
    assert set(df["role"]) == {"ingress", "uplink"}
    assert df[df["role"] == "uplink"]["interface"].unique().tolist() == ["aggregate"]
    assert len(df) == 4


def test_interface_rates_none_when_no_telemetry(monkeypatch):
    from fabricgym._reporting import tables as tables_mod

    monkeypatch.setattr(tables_mod.data_mod, "prepare_ingress_utilization", lambda _: None)
    monkeypatch.setattr(tables_mod.data_mod, "prepare_uplink_utilization", lambda _: None)
    loader = RunDataLoader.from_manifest(make_manifest(SWEEP))
    assert build_interface_rates(loader) is None


def test_pfc_totals_per_priority(monkeypatch):
    from fabricgym._reporting import tables as tables_mod

    pfc = PFCStatisticsData(
        tiers=["Leaf", "Spine"],
        pause_frames=[10.0, 5.0],
        per_priority={"Leaf": {"3": 8.0, "4": 2.0}, "Spine": {"3": 5.0}},
    )
    monkeypatch.setattr(tables_mod.data_mod, "prepare_pfc_statistics", lambda _: pfc)
    loader = RunDataLoader.from_manifest(make_manifest(SWEEP))
    df = build_pfc_totals(loader)
    assert list(df.columns) == TABLE_COLUMNS["pfc_totals"]
    assert len(df) == 3
    assert df[df["tier"] == "Leaf"]["pause_frames"].sum() == 10.0
    assert df[df["tier"] == "Spine"]["pause_frames"].sum() == 5.0


def test_pfc_totals_aggregate_fallback(monkeypatch):
    from fabricgym._reporting import tables as tables_mod

    pfc = PFCStatisticsData(tiers=["Leaf"], pause_frames=[10.0], per_priority=None)
    monkeypatch.setattr(tables_mod.data_mod, "prepare_pfc_statistics", lambda _: pfc)
    loader = RunDataLoader.from_manifest(make_manifest(SWEEP))
    df = build_pfc_totals(loader)
    assert df["priority"].tolist() == ["total"]


def test_queue_watermarks(monkeypatch):
    from fabricgym._reporting import tables as tables_mod

    ts = pd.to_datetime([1000], unit="ms", utc=True)
    occ = BufferOccupancyData(
        df=pd.DataFrame({"timestamp_dt": ts, "queue": ["3"], "bytes": [9000.0]}),
        peak_per_queue={"3": 9000.0},
        peak_interface_per_queue={"3": "Ethernet8"},
    )
    monkeypatch.setattr(tables_mod.data_mod, "prepare_buffer_occupancy", lambda *_: occ)
    loader = RunDataLoader.from_manifest(make_manifest(SWEEP))
    df = build_queue_watermarks(loader)
    assert list(df.columns) == TABLE_COLUMNS["queue_watermarks"]
    assert df["watermark_bytes"].tolist() == [9000.0]


def test_fabric_summary_one_row_per_fabric():
    loader = RunDataLoader.from_manifest(make_manifest(SWEEP))
    df = build_fabric_summary(loader)
    assert list(df.columns) == TABLE_COLUMNS["fabric_summary"]
    assert len(df) == 1
    assert df.iloc[0]["fabric"] == "clos-4h"
    assert df.iloc[0]["mean_bandwidth_gbps"] == pytest.approx(85.0)


def test_table_renders_nan_as_dash():
    import pandas as pd

    from fabricgym._domain.visualization import TableColumnSpec, TableSpec
    from fabricgym._reporting.render.chart_renderer import render_chart

    df = pd.DataFrame({"a": [float("nan")]})
    spec = TableSpec(
        title="t",
        source_key="x",
        columns=[TableColumnSpec(col="a", label="A", format=".2f")],
    )
    fig = render_chart(spec, df)
    cells = fig.data[0].cells.values
    assert cells[0][0] == "—"
