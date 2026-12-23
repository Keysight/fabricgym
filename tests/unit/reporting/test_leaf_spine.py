"""The leaf-spine byte source: counter deltas on leaf-spine interfaces only."""

import json
from datetime import datetime, timezone

import pandas as pd
import pytest

from fabricgym import testing
from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.leaf_spine import LEAF_SPINE_BYTES, SOURCE, build_leaf_spine_bytes

pytestmark = pytest.mark.unit

NAN = float("nan")
T0_MS = int(datetime(2026, 10, 1, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)

NODES = [
    {"name": "leaf1", "role": "leaf"},
    {"name": "leaf2", "role": "leaf"},
    {"name": "spine1", "role": "spine"},
    {"name": "spine2", "role": "spine"},
    {"name": "host1", "role": "host"},
    {"name": "host2", "role": "host"},
]


def _link(a, ap, b, bp):
    return {"src_node": a, "src_port": ap, "dst_node": b, "dst_port": bp}


LINKS = [
    _link("leaf1", "Ethernet0", "spine1", "Ethernet0"),
    _link("leaf1", "Ethernet4", "spine2", "Ethernet0"),
    _link("leaf2", "Ethernet0", "spine1", "Ethernet4"),
    _link("leaf2", "Ethernet4", "spine2", "Ethernet4"),
    _link("host1", "eth1", "leaf1", "Ethernet8"),
    _link("host2", "eth1", "leaf2", "Ethernet8"),
]


def _rows(node, interface, offsets_ms, counters):
    return [
        {
            "metric": "fabricgym_iface_out_octets",
            "timestamp": T0_MS + t,
            "value": float(v),
            "node": node,
            "interface": interface,
        }
        for t, v in zip(offsets_ms, counters, strict=True)
    ]


def _loader(tmp_path, rows):
    run = testing.finished_run(
        tmp_path, "r", timeseries=pd.DataFrame(rows) if rows is not None else None
    )
    manifest = json.loads((run / "manifest.json").read_text())
    manifest["topology"] = {"name": "clos-test", "topology_artifact": "topology.json"}
    (run / "manifest.json").write_text(json.dumps(manifest))
    (run / "topology.json").write_text(json.dumps({"nodes": NODES, "links": LINKS}))
    return RunDataLoader(run)


def test_only_leaf_spine_interfaces(tmp_path):
    t, c = [0, 1000], [0, 100]
    rows = [
        r
        for node, iface in [
            ("leaf1", "Ethernet0"),
            ("leaf1", "Ethernet4"),
            ("leaf2", "Ethernet0"),
            ("leaf2", "Ethernet4"),
            ("spine1", "Ethernet0"),
            ("spine1", "Ethernet4"),
            ("spine2", "Ethernet0"),
            ("spine2", "Ethernet4"),
            ("leaf1", "Ethernet8"),
            ("leaf2", "Ethernet8"),
        ]
        for r in _rows(node, iface, t, c)
    ]
    df = build_leaf_spine_bytes(_loader(tmp_path, rows))
    assert df is not None
    got = set(zip(df["node"], df["interface"], strict=True))
    assert len(got) == 8
    assert ("leaf1", "Ethernet8") not in got
    assert ("leaf2", "Ethernet8") not in got
    assert set(df["fabric"]) == {"clos-test"}


def test_direction_from_roles(tmp_path):
    rows = _rows("leaf1", "Ethernet0", [0, 1000], [0, 1]) + _rows(
        "spine1", "Ethernet0", [0, 1000], [0, 1]
    )
    df = build_leaf_spine_bytes(_loader(tmp_path, rows))
    by = df.set_index("node")
    assert by.loc["leaf1", "direction"] == "leaf_to_spine"
    assert by.loc["leaf1", "peer_node"] == "spine1"
    assert by.loc["spine1", "direction"] == "spine_to_leaf"
    assert by.loc["spine1", "peer_node"] == "leaf1"


def test_bytes_from_deltas_and_own_timestamps(tmp_path):
    rows = _rows("leaf1", "Ethernet0", [0, 1000, 2100], [0, 100, 320])
    df = build_leaf_spine_bytes(_loader(tmp_path, rows))
    got = [(r.timestamp_ms, r.bytes, r.interval_s) for r in df.itertuples()]
    assert got == [(T0_MS + 1000, 100, pytest.approx(1.0)), (T0_MS + 2100, 220, pytest.approx(1.1))]
    assert df.attrs["dropped_intervals"] == 0


def test_counter_reset_dropped_and_counted(tmp_path):
    rows = _rows("leaf1", "Ethernet0", [0, 1000, 2000, 3000], [0, 100, 50, 150])
    df = build_leaf_spine_bytes(_loader(tmp_path, rows))
    assert list(df["bytes"]) == [100, 100]
    assert (df["bytes"] >= 0).all()
    assert df.attrs["dropped_intervals"] == 1


def test_gap_dropped_and_counted(tmp_path):
    rows = _rows("leaf1", "Ethernet0", [0, 1000, 5000, 6000], [0, 10, 20, 30])
    df = build_leaf_spine_bytes(_loader(tmp_path, rows))
    assert list(df["timestamp_ms"]) == [T0_MS + 1000, T0_MS + 6000]
    assert df.attrs["dropped_intervals"] == 1


def test_no_timeseries_returns_none(tmp_path):
    assert build_leaf_spine_bytes(_loader(tmp_path, None)) is None


def test_source_registration():
    assert SOURCE.name == LEAF_SPINE_BYTES
    assert SOURCE.grain == "run"
    assert SOURCE.builder is build_leaf_spine_bytes


def test_nan_sample_is_a_missing_sample_not_a_dropped_interval(tmp_path):
    # The NaN at 2000 ms is left out: the interval across it is 1000 -> 3000
    # (2 s, within twice the 1 s median) and carries the true byte growth.
    rows = _rows(
        "leaf1", "Ethernet0", [0, 1000, 2000, 3000, 4000, 5000], [0, 100, NAN, 300, 400, 500]
    )
    df = build_leaf_spine_bytes(_loader(tmp_path, rows))
    assert not df["bytes"].isna().any()
    assert [(r.timestamp_ms - T0_MS, r.bytes, r.interval_s) for r in df.itertuples()] == [
        (1000, 100, pytest.approx(1.0)),
        (3000, 200, pytest.approx(2.0)),
        (4000, 100, pytest.approx(1.0)),
        (5000, 100, pytest.approx(1.0)),
    ]
    assert df.attrs["dropped_intervals"] == 0


def test_nan_run_long_enough_to_be_a_gap_is_dropped_and_counted_once(tmp_path):
    # Three NaNs leave a 4 s interval between real samples: one gap, counted once.
    rows = _rows(
        "leaf1",
        "Ethernet0",
        [0, 1000, 2000, 3000, 4000, 5000, 6000, 7000],
        [0, 10, NAN, NAN, NAN, 50, 60, 70],
    )
    df = build_leaf_spine_bytes(_loader(tmp_path, rows))
    assert not df["bytes"].isna().any()
    assert list(df["timestamp_ms"] - T0_MS) == [1000, 6000, 7000]
    assert df.attrs["dropped_intervals"] == 1
