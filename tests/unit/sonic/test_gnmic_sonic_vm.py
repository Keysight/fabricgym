"""SONiC as a vrnetlab VM (`sonic-vm`): gNMI Subscribe on COUNTERS_DB, no TLS,
admin/admin, and a gnmi service that comes up minutes after boot."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.telemetry import gnmic
from fabricgym._infrastructure.telemetry.gnmic import GnmicAdapter
from fabricgym.sonic import telemetry as sonic_telemetry
from fabricgym.sonic.telemetry import SonicOidResolutionError
from tests.unit.infrastructure.telemetry.helpers import make_node

pytestmark = pytest.mark.unit


def _vm(name: str = "leaf1"):
    return make_node(name, "sonic-vm", "172.20.20.4", role=NodeRole.LEAF)


def test_sonic_vm_subscribes_to_counters_db_without_tls():
    adapter = GnmicAdapter()
    assert adapter.needs_polling([_vm()]) is False
    with (
        patch.object(sonic_telemetry, "_resolve_port_oids", return_value={"Ethernet0": "oid:0x1"}),
        patch.object(sonic_telemetry, "_resolve_queue_oids", return_value={}),
    ):
        config, mode = adapter._build_config_dict([_vm()])
    assert mode == "subscribe"
    target = config["targets"]["leaf1"]
    assert target["address"] == "172.20.20.4:8080"
    assert (target["username"], target["password"], target["insecure"]) == ("admin", "admin", True)
    assert list(config["subscriptions"]) == ["counters_db"]
    sub = config["subscriptions"]["counters_db"]
    assert sub["target"] == "COUNTERS_DB" and sub["paths"] == ["COUNTERS/oid:0x1"]
    assert not any("openconfig" in p for p in sub["paths"])


def test_the_gnmi_connection_is_insecure_on_8080():
    assert gnmic._resolve_gnmi_connection(_vm(), None) == ("172.20.20.4:8080", ["--insecure"])


def _ctx():
    return GnmicAdapter()._build_context(None, None)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_a_late_gnmi_service_is_waited_for(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(sonic_telemetry.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(sonic_telemetry.time, "sleep", clock.sleep)
    answers = [SonicOidResolutionError("connection refused")] * 3 + [{"Ethernet0": "oid:0x1"}]

    def resolve(device, credentials, ctx):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    with patch.object(sonic_telemetry, "_resolve_port_oids", resolve):
        oids = sonic_telemetry._resolve_port_oids_when_up(_vm(), ("admin", "admin"), _ctx())
    assert oids == {"Ethernet0": "oid:0x1"}
    assert clock.now == 3 * sonic_telemetry.GNMI_STARTUP_RETRY_S


def test_a_gnmi_service_that_never_starts_fails_after_the_wait(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(sonic_telemetry.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(sonic_telemetry.time, "sleep", clock.sleep)
    with (
        patch.object(
            sonic_telemetry,
            "_resolve_port_oids",
            side_effect=SonicOidResolutionError("connection refused"),
        ),
        pytest.raises(SonicOidResolutionError, match=r"leaf1 .*did not answer within 600 s"),
    ):
        sonic_telemetry._resolve_port_oids_when_up(_vm(), ("admin", "admin"), _ctx())


def test_physical_sonic_still_fails_on_the_first_error(monkeypatch):
    monkeypatch.setattr(
        sonic_telemetry.time, "sleep", lambda s: pytest.fail("physical SONiC must not wait")
    )
    device = make_node("leaf1", "sonic", "192.0.2.1", role=NodeRole.LEAF)
    with (
        patch.object(
            sonic_telemetry, "_resolve_port_oids", side_effect=SonicOidResolutionError("refused")
        ),
        pytest.raises(SonicOidResolutionError, match="^refused$"),
    ):
        sonic_telemetry._resolve_port_oids_when_up(device, ("admin", "admin"), _ctx())


def test_sonic_mixed_with_another_kind_is_refused():
    with pytest.raises(ValueError, match="Mixed kinds with SONiC"):
        GnmicAdapter()._build_config_dict(
            [_vm(), make_node("leaf2", "ceos", "172.20.20.5", role=NodeRole.LEAF)]
        )
