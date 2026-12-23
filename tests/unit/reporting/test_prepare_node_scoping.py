"""Host kernel counters share fabricgym_iface_* names with switch ports; reports
must select series by node as well as interface name."""

import json
from pathlib import Path

import pandas as pd
import pytest

from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.prepare import prepare_ingress_utilization, prepare_uplink_utilization

T0 = 1_700_000_000_000


def _write_run(
    tmp_path: Path,
    rows: list[tuple[str, str, int, float]],
    metric: str = "fabricgym_iface_out_octets",
) -> RunDataLoader:
    run = tmp_path / "run"
    run.mkdir(parents=True)
    topo = {
        "nodes": [
            {"name": "s1", "role": "spine"},
            {"name": "l1", "role": "leaf"},
            {"name": "h1", "role": "host"},
        ],
        "links": [
            {"src_node": "l1", "src_port": "eth1", "dst_node": "s1", "dst_port": "eth1"},
            {"src_node": "l1", "src_port": "eth2", "dst_node": "h1", "dst_port": "eth1"},
        ],
    }
    (run / "topology.json").write_text(json.dumps(topo))
    (run / "manifest.json").write_text(
        json.dumps({"topology": {"name": "clos-1s-1l-1h", "topology_artifact": "topology.json"}})
    )
    pd.DataFrame(
        {
            "metric": [metric] * len(rows),
            "timestamp": [T0 + t * 1000 for _, _, t, _ in rows],
            "value": [v for *_, v in rows],
            "node": [n for n, *_ in rows],
            "interface": [i for _, i, *_ in rows],
        }
    ).to_parquet(run / "timeseries.parquet")
    return RunDataLoader(run)


def _series(node: str, iface: str, per_s: float) -> list[tuple[str, str, int, float]]:
    return [(node, iface, t, per_s * t) for t in (0, 10, 20)]


@pytest.mark.unit
def test_host_eth1_is_not_an_uplink(tmp_path: Path) -> None:
    both = _write_run(tmp_path, _series("l1", "eth1", 1e9) + _series("h1", "eth1", 5e9))
    only = _write_run(tmp_path / "b", _series("l1", "eth1", 1e9))
    got = prepare_uplink_utilization(both)
    want = prepare_uplink_utilization(only)
    assert got is not None and want is not None
    assert got.df["rate_gbps"].tolist() == want.df["rate_gbps"].tolist()
    assert got.df["rate_gbps"].max() == pytest.approx(8.0)


@pytest.mark.unit
def test_host_series_do_not_enter_ingress_utilization(tmp_path: Path) -> None:
    metric = "fabricgym_iface_in_octets"
    rows = _series("l1", "eth2", 1e9) + _series("h1", "eth2", 5e9)
    got = prepare_ingress_utilization(_write_run(tmp_path / "a", rows, metric))
    want = prepare_ingress_utilization(
        _write_run(tmp_path / "b", _series("l1", "eth2", 1e9), metric)
    )
    assert got is not None and want is not None
    assert got.df["rate_gbps"].tolist() == want.df["rate_gbps"].tolist()
    assert set(got.df["interface"]) == set(want.df["interface"])


@pytest.mark.unit
def test_unfiltered_fallback_is_logged(tmp_path: Path) -> None:
    from structlog.testing import capture_logs

    loader = _write_run(tmp_path, _series("l1", "eth1", 1e9))
    (tmp_path / "run" / "manifest.json").write_text(json.dumps({"topology": {"name": "x"}}))
    loader = RunDataLoader(tmp_path / "run")
    with capture_logs() as logs:
        prepare_uplink_utilization(loader)
    assert any(e["event"] == "host_series_filter_not_applied" for e in logs)
