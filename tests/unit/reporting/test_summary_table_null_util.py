"""Regression tests for null bandwidth_utilization_pct handling.

Workloads that don't compute link utilization (e.g. plugin workloads that
have no link-rate denominator) emit `bandwidth_utilization_pct: null` in
each sweep_result. Earlier code used `.get(key, 0)` which only substitutes
the default when the key is **absent**; explicit None values fell through
and crashed np.mean with `unsupported operand type(s) for /: 'NoneType'
and 'int'`. These tests pin the null-tolerant behaviour.
"""

from unittest.mock import MagicMock

from fabricgym._reporting.prepare import prepare_summary_table


def _loader_with_manifest(manifest: dict) -> MagicMock:
    loader = MagicMock()
    loader.manifest.return_value = manifest
    loader.sweep_results.return_value = manifest.get("metrics", {}).get("sweep_results", [])
    loader.topology_name.return_value = manifest.get("topology", {}).get("name", "unknown")
    return loader


def _manifest_with_null_util() -> dict:
    return {
        "topology": {"name": "single-switch"},
        "workload": {"repetitions": 1},
        "metrics": {
            "sweep_results": [
                {
                    "message_size_mb": 2048.0,
                    "effective_bandwidth_gbps": 1.57256,
                    "throughput_gbps": 1.57256,
                    "bandwidth_utilization_pct": None,
                }
            ],
        },
    }


def test_summary_table_handles_null_utilization() -> None:
    loader = _loader_with_manifest(_manifest_with_null_util())
    result = prepare_summary_table([loader])
    assert result is not None
    assert len(result.rows) == 1
    row = result.rows[0]
    # Bandwidth is known, utilization is not — show "—" rather than fake 0%
    assert row["mean_bandwidth_gbps"] == 1.57
    assert row["utilization_pct"] == "—"
