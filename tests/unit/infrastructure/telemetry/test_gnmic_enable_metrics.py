"""enable-metrics: true must be set on gnmic's prom output for both
subscribe builders so gnmic_target_state lands on /metrics. Polling
config consumes a different shape; the flag must NOT appear there.

See docs/site/contributing/design/telemetry.md#target-health-and-freshness.
"""

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from fabricgym._domain.fabric.deployed import DeployedNode, ExecutorConfig
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter
from fabricgym.sonic import telemetry as sonic_telemetry


def _node(kind: str, name: str = "leaf1", control_address: str = "10.0.0.1") -> DeployedNode:
    return DeployedNode(
        name=name,
        role=NodeRole.LEAF,
        tier=1,
        profile="test",
        kind=kind,
        nos_version="latest",
        fabric_ip="10.0.0.1",
        control_address=control_address,
        interfaces=[],
        executor=ExecutorConfig.model_validate({"type": "docker", "container_id": f"clab-{name}"}),
    )


@pytest.mark.unit
def test_sonic_subscribe_config_has_enable_metrics(tmp_path: Path) -> None:
    adapter = GnmicAdapter()
    devices = [_node(kind="sonic")]
    out = tmp_path / "gnmic.yaml"
    with (
        patch.object(
            sonic_telemetry, "_resolve_port_oids", return_value={"Ethernet0": "oid:0xabc"}
        ),
        patch.object(sonic_telemetry, "_resolve_queue_oids", return_value={}),
    ):
        adapter.generate_config(devices, out)

    config = yaml.safe_load(out.read_text())
    assert config["outputs"]["prom"]["enable-metrics"] is True


@pytest.mark.unit
def test_generic_subscribe_config_has_enable_metrics(tmp_path: Path) -> None:
    adapter = GnmicAdapter()
    devices = [_node(kind="ceos")]
    out = tmp_path / "gnmic.yaml"
    adapter.generate_config(devices, out)

    config = yaml.safe_load(out.read_text())
    assert config["outputs"]["prom"]["enable-metrics"] is True


@pytest.mark.unit
def test_polling_config_omits_enable_metrics(tmp_path: Path) -> None:
    adapter = GnmicAdapter()
    devices = [_node(kind="getonly-vs")]
    out = tmp_path / "gnmi_exporter.yaml"
    adapter.generate_config(devices, out)

    config = yaml.safe_load(out.read_text())
    # Polling exporter consumes only `targets`; no prom output block at all.
    assert "outputs" not in config
