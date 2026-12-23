"""Typed gnmic collector config."""

from unittest.mock import patch

import pytest
import yaml

from fabricgym._infrastructure.telemetry.gnmic_models import (
    GnmicCollectorConfig,
    GnmicSubscription,
    GnmicTarget,
)

pytestmark = pytest.mark.unit


def test_round_trip_preserves_unknown_keys():
    raw = {
        "targets": {
            "node1": {"address": "192.0.2.1:8080", "skip-verify": True},
        },
        "subscriptions": {
            "counters": {"paths": ["COUNTERS/oid:0x1000000000001"], "mode": "once"},
        },
        "outputs": {"prom": {"type": "prometheus"}},
    }
    cfg = GnmicCollectorConfig.model_validate(raw)
    assert isinstance(cfg.targets["node1"], GnmicTarget)
    assert isinstance(cfg.subscriptions["counters"], GnmicSubscription)
    assert cfg.targets["node1"].address == "192.0.2.1:8080"
    assert cfg.subscriptions["counters"].paths[0].startswith("COUNTERS/oid:0x")
    assert cfg.model_dump(by_alias=True) == raw  # nothing dropped


def test_builder_matches_generate_config(tmp_path):
    """build_gnmic_config returns the same structure generate_config writes."""
    from fabricgym._infrastructure.telemetry.gnmic import (
        GnmicAdapter,
        build_gnmic_config,
    )

    # Same DeployedNode shape as tests/unit/infrastructure/telemetry/test_gnmic.py's
    # get_only_devices fixture (polling mode - no OID resolution / subprocess
    # mocking needed, so both paths are exercised identically).
    from tests.unit.infrastructure.telemetry.helpers import make_node

    devices = [
        make_node("leaf1", "getonly-vs", "172.20.20.4"),
        make_node("leaf2", "getonly-vs", "172.20.20.5"),
    ]

    cfg = build_gnmic_config(devices)
    written = GnmicAdapter().generate_config(devices, tmp_path / "gnmic.yaml")
    on_disk = yaml.safe_load(written.read_text())
    assert cfg.model_dump(by_alias=True) == on_disk
    # Polling-mode targets are keyed by address; the entry itself never
    # carries an "address" field, so it must stay unset (not injected).
    assert cfg.targets["172.20.20.4:8080"].address is None


def test_builder_matches_generate_config_sonic_subscribe(tmp_path):
    """Physical SONiC (subscribe mode, SONiC's own builder) is
    the one branch where ``GnmicTarget.address`` is actually populated inside
    the target entry (targets keyed by device name, not address) — this is
    the shape a downstream SONiC harness reads ``.address`` from, so the
    equality contract and the populated field both need direct coverage,
    not just the polling-mode case above.

    Mocks ``_resolve_port_oids``/``_resolve_queue_oids`` the same way
    ``TestBuildSubscribeConfigSonic`` in tests/unit/sonic/test_sonic_telemetry.py
    does, to avoid a real gnmic subprocess call.
    """
    from fabricgym._domain.fabric.graph import NodeRole
    from fabricgym._infrastructure.telemetry.gnmic import (
        GnmicAdapter,
        build_gnmic_config,
    )
    from fabricgym.sonic import telemetry as sonic_telemetry
    from tests.unit.infrastructure.telemetry.helpers import make_node

    devices = [make_node("spine1", "sonic", "192.0.2.1", role=NodeRole.SPINE)]

    with (
        patch.object(
            sonic_telemetry, "_resolve_port_oids", return_value={"Ethernet0": "oid:0xabc"}
        ),
        patch.object(sonic_telemetry, "_resolve_queue_oids", return_value={}),
    ):
        cfg = build_gnmic_config(devices)
        written = GnmicAdapter().generate_config(devices, tmp_path / "gnmic.yaml")

    on_disk = yaml.safe_load(written.read_text())
    assert cfg.model_dump(by_alias=True) == on_disk
    assert isinstance(cfg.targets["spine1"], GnmicTarget)
    assert cfg.targets["spine1"].address == "192.0.2.1:8080"
