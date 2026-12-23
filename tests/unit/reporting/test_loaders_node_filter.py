"""Tests for ExperimentRunLoader's timeseries node-filter behavior.

The manifest's `topology.node_map` is `control_address -> logical_name`. Different
exporters label parquet rows differently — an address-keyed exporter uses the control_address
side, `gnmic` (via gnmi_exporter) uses the logical name from the gnmic config.
The loader's filter has to accept both so neither exporter's metrics are
silently dropped at report time.
"""

import json
from pathlib import Path

import pandas as pd
import pytest

from fabricgym._reporting.data.loaders import RunDataLoader


def _write_run(tmp_path: Path, *, node_value: str) -> Path:
    """Build a run directory with a manifest + 1-row timeseries.parquet."""
    run = tmp_path / "run1"
    run.mkdir(parents=True)
    manifest = {
        "metrics": {},
        "topology": {
            "node_map": {
                "192.0.2.1": "spine1",
                "192.0.2.2": "leaf1",
            },
        },
    }
    (run / "manifest.json").write_text(json.dumps(manifest))
    df = pd.DataFrame(
        {
            "metric": ["gnmi_interface_in_octets"],
            "timestamp": [1700000000000],
            "value": [42.0],
            "node": [node_value],
            "interface": ["Ethernet0"],
        }
    )
    df.to_parquet(run / "timeseries.parquet")
    return run


@pytest.mark.unit
def test_filter_keeps_rows_labeled_by_logical_name(tmp_path):
    """gnmic exporter labels by logical name (`spine1`); should survive."""
    run_path = _write_run(tmp_path, node_value="spine1")
    loader = RunDataLoader(run_path)
    df = loader.timeseries()
    assert df is not None
    assert len(df) == 1
    assert df.iloc[0]["node"] == "spine1"


@pytest.mark.unit
def test_filter_keeps_rows_labeled_by_control_address(tmp_path):
    """An address-keyed exporter labels by control_address (`192.0.2.1`); should survive."""
    run_path = _write_run(tmp_path, node_value="192.0.2.1")
    loader = RunDataLoader(run_path)
    df = loader.timeseries()
    assert df is not None
    assert len(df) == 1


@pytest.mark.unit
def test_filter_drops_unknown_nodes(tmp_path):
    """A node label that's neither a known control_address nor a known logical name
    is filtered out — that's the whole point of the filter (excluding stale
    metrics from other topologies)."""
    run_path = _write_run(tmp_path, node_value="some-other-fabric-leaf")
    loader = RunDataLoader(run_path)
    df = loader.timeseries()
    assert df is not None
    assert len(df) == 0


def _write_pfc_run(tmp_path: Path, *, node_value: str) -> Path:
    """Build a run dir whose timeseries.parquet has fabricgym_pfc_* rows.

    Mirrors the production schema (metric, timestamp, value, node,
    interface, qdisc) so the test exercises the same code path the
    report HTML pipeline does.
    """
    run = tmp_path / "run-pfc"
    run.mkdir(parents=True)
    manifest = {
        "metrics": {},
        "topology": {
            "node_map": {
                "192.0.2.1": "spine1",
                "192.0.2.2": "leaf1",
            },
        },
    }
    (run / "manifest.json").write_text(json.dumps(manifest))
    df = pd.DataFrame(
        {
            "metric": [
                "fabricgym_pfc_in_priority_pkts",
                "fabricgym_pfc_out_priority_pkts",
            ],
            "timestamp": [1700000000000, 1700000001000],
            "value": [1.0, 2.0],
            "node": [node_value, node_value],
            "interface": ["Ethernet0", "Ethernet0"],
            "qdisc": ["", ""],
        }
    )
    df.to_parquet(run / "timeseries.parquet")
    return run


@pytest.mark.unit
def test_filter_keeps_pfc_rows_with_gnmi_prefix_target_node(tmp_path):
    """Regression guard for Defect 3 in docs/site/contributing/design/telemetry.md
    #pfc-attribution-invariants.

    When the gnmic strip-source-suffix processor doesn't run on a row,
    the parquet exporter falls back to the gNMI prefix.target literal
    (``COUNTERS_DB``, ``OC-YANG``, ...) as the row's ``node``. Those
    rows are still from the active fabric — only the attribution is
    lossy — so ``loader.timeseries()`` must not treat them as
    stale-other-topology noise and drop them.

    Without this rescue path, ``prepare_pfc_statistics`` sees an empty
    DataFrame and the report HTML has no PFC section even when the
    parquet has thousands of PFC rows.
    """
    run_path = _write_pfc_run(tmp_path, node_value="COUNTERS_DB")
    loader = RunDataLoader(run_path)
    df = loader.timeseries()
    assert df is not None
    # Both rows survive: node=COUNTERS_DB is a known degraded label.
    assert len(df) == 2
    assert set(df["metric"]) == {
        "fabricgym_pfc_in_priority_pkts",
        "fabricgym_pfc_out_priority_pkts",
    }


@pytest.mark.unit
def test_filter_keeps_pfc_rows_with_oc_yang_node(tmp_path):
    """Same rescue path applies to the OC-YANG prefix.target literal."""
    run_path = _write_pfc_run(tmp_path, node_value="OC-YANG")
    loader = RunDataLoader(run_path)
    df = loader.timeseries()
    assert df is not None
    assert len(df) == 2


def _write_gnmic_target_state_run(tmp_path: Path, *, node_value: str) -> Path:
    """Build a run dir whose timeseries.parquet has gnmic_target_state rows.

    The node column holds the connection-target name as emitted by gnmic
    (e.g. "leaf1-cdb"), which carries the -cdb/-oc suffix that
    strip-source-suffix only removes from the `source` tag, not `target`.
    The node_map has only canonical names ("leaf1"), so without the
    metric-name rescue these rows would be silently dropped.
    """
    run = tmp_path / "run-gnmic-state"
    run.mkdir(parents=True)
    manifest = {
        "metrics": {},
        "topology": {
            "node_map": {
                "192.0.2.1": "spine1",
                "192.0.2.2": "leaf1",
            },
        },
    }
    (run / "manifest.json").write_text(json.dumps(manifest))
    df = pd.DataFrame(
        {
            "metric": ["gnmic_target_state", "gnmic_target_state"],
            "timestamp": [1700000000000, 1700000001000],
            "value": [1.0, 0.0],
            "node": [node_value, node_value],
            "interface": ["", ""],
        }
    )
    df.to_parquet(run / "timeseries.parquet")
    return run


@pytest.mark.unit
def test_gnmic_target_state_rows_survive_node_filter(tmp_path):
    """gnmic_target_state uses connection-target labels (leaf1-cdb) not in
    node_map; they must be rescued like gNMI prefix-target rows are.
    Without this, the Telemetry Health panel can't read freshness on
    SONiC subscribe runs (followup #21 regression).
    """
    # "leaf1-cdb" is not in node_map (which has "leaf1" and "192.0.2.2")
    run_path = _write_gnmic_target_state_run(tmp_path, node_value="leaf1-cdb")
    loader = RunDataLoader(run_path)
    df = loader.timeseries()
    assert df is not None
    # Both rows survive: gnmic_target_state is rescued by metric name.
    assert len(df) == 2
    assert set(df["metric"]) == {"gnmic_target_state"}
    assert set(df["node"]) == {"leaf1-cdb"}


@pytest.mark.unit
def test_gnmic_target_state_with_oc_suffix_survives_node_filter(tmp_path):
    """gnmic_target_state rows for the -oc target (OC-YANG subscribe) also
    survive: the node label "leaf1-oc" is not in node_map but the metric
    name rescue keeps it."""
    run_path = _write_gnmic_target_state_run(tmp_path, node_value="leaf1-oc")
    loader = RunDataLoader(run_path)
    df = loader.timeseries()
    assert df is not None
    assert len(df) == 2
    assert set(df["node"]) == {"leaf1-oc"}
