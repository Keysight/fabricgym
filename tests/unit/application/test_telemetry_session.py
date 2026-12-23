"""TelemetrySession lifecycle-ordering invariant."""

from unittest import mock

import pytest

from fabricgym._application import telemetry_gate
from fabricgym._application.exceptions import TelemetryError
from fabricgym._application.telemetry_session import (
    TelemetrySession,
    TelemetryUnavailableError,
)
from fabricgym._domain.telemetry_expectations import TelemetryRefused
from tests.unit.application.telemetry_fakes import FakeManager, FakeSource, topology_with

pytestmark = pytest.mark.unit

CREDS = mock.sentinel.creds
TOPOLOGY = topology_with({"s1": ["gnmi"], "s2": ["gnmi", "netdev"], "l1": ["netdev"]})


@pytest.fixture(autouse=True)
def _fast_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telemetry_gate, "FRESHNESS_TIMEOUT_S", 0.0)
    monkeypatch.setattr(telemetry_gate, "POLL_INTERVAL_S", 0.0)


class AttachedManager(FakeManager):
    """An attached manager: its gated collector is stopped by deactivate()."""

    def deactivate(self) -> None:
        self.events.append("deactivate")


def _session(manager, topology=TOPOLOGY):
    return TelemetrySession(topology, CREDS, manager=manager)


def test_unavailable_when_ensure_running_fails_no_teardown():
    manager = AttachedManager(FakeSource("gnmi"))
    manager.ensure_running = mock.Mock(side_effect=TelemetryError("unreachable"))  # type: ignore[method-assign]
    with pytest.raises(TelemetryUnavailableError):
        _session(manager).open()
    assert manager.events == []


def test_opens_every_node_source_and_tears_down_on_close():
    gnmi, netdev = FakeSource("gnmi"), FakeSource("netdev")
    manager = AttachedManager(gnmi, netdev)
    with _session(manager):
        assert manager.credential_store is CREDS
        assert gnmi.started_with == ["s1", "s2"]
        assert netdev.started_with == ["l1", "s2"]
        assert "deactivate" not in manager.events
    assert manager.events[-3:] == [("stop", "gnmi"), ("stop", "netdev"), "deactivate"]


def test_a_stale_node_fails_open_naming_it_and_tears_down():
    manager = AttachedManager(FakeSource("gnmi"), FakeSource("netdev", fresh={"s2"}))
    with pytest.raises(TelemetryError) as excinfo:
        _session(manager).open()
    assert "netdev: l1" in str(excinfo.value)
    assert "netdev diagnosis: l1" in str(excinfo.value)
    assert manager.events[-1] == "deactivate"
    assert ("stop", "netdev") in manager.events


def test_a_start_failure_still_tears_down():
    manager = AttachedManager(FakeSource("gnmi", start_error=TelemetryError("restart failed")))
    with pytest.raises(TelemetryError, match="restart failed"):
        _session(manager, topology_with({"s1": ["gnmi"]})).open()
    assert manager.events[-2:] == [("stop", "gnmi"), "deactivate"]


def test_a_source_the_manager_cannot_serve_is_refused_and_torn_down():
    """netdev under a manager that serves gnmi only: refused, naming why."""
    manager = AttachedManager(FakeSource("gnmi"))
    with pytest.raises(TelemetryRefused, match="netdev"):
        _session(manager).open()
    assert manager.events[-1] == "deactivate"


def test_a_topology_built_before_declarations_is_refused():
    manager = AttachedManager(FakeSource("gnmi"))
    with pytest.raises(
        TelemetryRefused, match=r"rebuild and redeploy it \(`fabric build`, then `fabric deploy`\)"
    ):
        _session(manager, topology_with({"s1": None})).open()


def test_a_managed_manager_without_deactivate_closes_cleanly():
    manager = FakeManager(FakeSource("gnmi"))
    with _session(manager, topology_with({"s1": ["gnmi"]})):
        pass  # close() must not raise on a manager lacking deactivate()
    assert manager.events[-1] == ("stop", "gnmi")


def test_refresh_restarts_every_source_and_gates_again():
    gnmi = FakeSource("gnmi")
    manager = FakeManager(gnmi)
    session = _session(manager, topology_with({"s1": ["gnmi"]}))
    with session:
        gnmi.fresh = set()
        with pytest.raises(TelemetryError, match="gnmi: s1"):
            session.refresh()
    starts = [e for e in manager.events if e == ("start", "gnmi")]
    assert len(starts) == 2


def test_satisfies_the_orchestrators_telemetry_manager_protocol():
    session = _session(FakeManager(FakeSource("gnmi")))
    for name in ("ensure_running", "node_sources"):
        assert callable(getattr(session, name)), name


def test_sources_handed_to_an_orchestrator_leave_the_sessions_collector_running():
    """The session owns its collectors: an orchestrator's stop() must not end them."""
    gnmi = FakeSource("gnmi", catalog=["m"])
    manager = FakeManager(gnmi)
    [source] = _session(manager).node_sources(["gnmi"], CREDS)
    assert (source.name, list(source.metric_catalog)) == ("gnmi", ["m"])
    source.start([], TOPOLOGY)
    source.stop()
    assert manager.events == [("start", "gnmi")]
    assert manager.credential_store is CREDS


def test_collector_settings_build_attached_manager(tmp_path):
    from fabricgym._config.settings import CollectorSettings

    # Patch at the DEFINING module: the session imports the class
    # function-locally, so patching the session module would not intercept.
    with mock.patch(
        "fabricgym._infrastructure.telemetry.attached.AttachedTelemetryManager"
    ) as attached_cls:
        TelemetrySession(
            TOPOLOGY,
            CREDS,
            collector=CollectorSettings(mode="attached", config_dir=tmp_path),
            prometheus_url="http://example.invalid:9090",
        )
    attached_cls.assert_called_once()
    assert attached_cls.call_args.kwargs["prometheus_url"] == "http://example.invalid:9090"
