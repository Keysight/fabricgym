"""AttachedTelemetryManager: attach/refresh/gate against a pre-provisioned stack."""

import subprocess

import pytest

from fabricgym._config.settings import CollectorSettings
from fabricgym._infrastructure.telemetry import attached as attached_mod
from fabricgym._infrastructure.telemetry.attached import AttachedTelemetryManager
from fabricgym._infrastructure.telemetry.docker_manager import TelemetryError


def make_manager(tmp_path, lifecycle="gated"):
    return AttachedTelemetryManager(
        collector=CollectorSettings(
            mode="attached",
            config_dir=tmp_path,
            container_name="test-gnmic",
            lifecycle=lifecycle,
        ),
        prometheus_url="http://x:9090",
    )


def test_rejects_managed_collector_settings(tmp_path):
    with pytest.raises(ValueError, match="attached"):
        AttachedTelemetryManager(
            collector=CollectorSettings(mode="managed"), prometheus_url="http://x:9090"
        )


def _stub_docker_available(monkeypatch):
    """Common stub: docker binary present and container inspects clean, so
    tests unrelated to the availability probes exercise only Prometheus
    reachability, as before."""
    monkeypatch.setattr(attached_mod.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(
        attached_mod.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""),
    )


def test_ensure_running_ok_when_prometheus_reachable(tmp_path, monkeypatch):
    _stub_docker_available(monkeypatch)
    monkeypatch.setattr(attached_mod, "_prometheus_reachable", lambda url: True)
    assert make_manager(tmp_path).ensure_running() is False  # never "started" it


def test_ensure_running_raises_when_unreachable(tmp_path, monkeypatch):
    _stub_docker_available(monkeypatch)
    monkeypatch.setattr(attached_mod, "_prometheus_reachable", lambda url: False)
    with pytest.raises(TelemetryError, match="pre-provisioned"):
        make_manager(tmp_path).ensure_running()


def test_ensure_running_fresh_start_degrades_to_check(tmp_path, monkeypatch):
    _stub_docker_available(monkeypatch)
    monkeypatch.setattr(attached_mod, "_prometheus_reachable", lambda url: True)
    assert make_manager(tmp_path).ensure_running(fresh_start=True) is False


def test_ensure_running_raises_when_docker_binary_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(attached_mod.shutil, "which", lambda name: None)
    with pytest.raises(TelemetryError, match="docker binary"):
        make_manager(tmp_path).ensure_running()


def test_ensure_running_raises_when_container_not_found(tmp_path, monkeypatch):
    monkeypatch.setattr(attached_mod.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(
        attached_mod.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "no such object"),
    )
    with pytest.raises(TelemetryError, match="test-gnmic"):
        make_manager(tmp_path).ensure_running()


def test_deactivate_stops_container_when_gated(tmp_path, monkeypatch):
    argv = []
    monkeypatch.setattr(
        attached_mod.subprocess,
        "run",
        lambda cmd, **kw: argv.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    make_manager(tmp_path, lifecycle="gated").deactivate()
    assert ["docker", "stop", "test-gnmic"] in argv


def test_deactivate_noop_when_always_on(tmp_path, monkeypatch):
    argv = []
    monkeypatch.setattr(
        attached_mod.subprocess,
        "run",
        lambda cmd, **kw: argv.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    make_manager(tmp_path, lifecycle="always-on").deactivate()
    assert argv == []


def test_attached_manager_refuses_netdev(tmp_path):
    from fabricgym._domain.telemetry_expectations import TelemetryRefused

    with pytest.raises(TelemetryRefused, match="netdev") as err:
        make_manager(tmp_path).node_sources(["gnmi", "netdev"])
    assert "attached" in str(err.value).lower()


def test_attached_manager_serves_gnmi_through_refresh(tmp_path, monkeypatch):
    calls = {}

    class FakeAdapter:
        def refresh(self, devices, config_dir, **kwargs):
            calls["devices"] = devices
            calls["config_dir"] = config_dir
            calls.update(kwargs)
            return config_dir / "gnmic.yaml"

    monkeypatch.setattr(attached_mod, "GnmicAdapter", FakeAdapter)
    [source] = make_manager(tmp_path).node_sources(["gnmi"])
    assert source.name == "gnmi"
    source.start(["leaf1"], object())
    assert calls["devices"] == ["leaf1"]
    assert calls["config_dir"] == tmp_path
    assert calls["container_name"] == "test-gnmic"
