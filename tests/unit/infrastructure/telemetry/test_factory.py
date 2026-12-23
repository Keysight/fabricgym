from fabricgym._infrastructure.telemetry import TelemetryStackManager
from fabricgym._infrastructure.telemetry.attached import AttachedTelemetryManager
from fabricgym._infrastructure.telemetry.factory import create_telemetry_manager


def _patch_settings(monkeypatch, collector_kwargs):
    """Patch get_settings() as imported by the factory module."""
    from fabricgym._config.settings import CollectorSettings, get_settings

    settings = get_settings(reload=True)
    monkeypatch.setattr(settings.telemetry, "collector", CollectorSettings(**collector_kwargs))
    monkeypatch.setattr(
        "fabricgym._infrastructure.telemetry.factory.get_settings", lambda: settings
    )


def test_managed_by_default(monkeypatch):
    _patch_settings(monkeypatch, {"mode": "managed"})
    assert isinstance(create_telemetry_manager(), TelemetryStackManager)


def test_attached_when_configured(monkeypatch, tmp_path):
    _patch_settings(monkeypatch, {"mode": "attached", "config_dir": tmp_path})
    manager = create_telemetry_manager()
    assert isinstance(manager, AttachedTelemetryManager)
    assert manager.collector.config_dir == tmp_path


def test_project_dir_forwarded_in_managed_mode(monkeypatch, tmp_path):
    _patch_settings(monkeypatch, {"mode": "managed"})
    manager = create_telemetry_manager(project_dir=tmp_path)
    assert manager.project_dir == tmp_path


def test_run_marker_labels_the_managed_collector(monkeypatch, tmp_path):
    _patch_settings(monkeypatch, {"mode": "managed"})
    marker = tmp_path / ".in_progress.r1"
    manager = create_telemetry_manager(project_dir=tmp_path, run_marker=marker)
    assert isinstance(manager, TelemetryStackManager)
    assert manager.collector.run_marker == marker
