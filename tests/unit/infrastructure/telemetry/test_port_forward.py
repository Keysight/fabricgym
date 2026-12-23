"""Tests for port forwarding module."""

import signal
import subprocess
from unittest.mock import MagicMock, patch

import pytest
import yaml

from fabricgym._infrastructure.telemetry import port_forward as pf_module
from fabricgym._infrastructure.telemetry.port_forward import (
    PortForwardManager,
)
from fabricgym._infrastructure.telemetry.port_forward_models import (
    ForwardTunnel,
    HostForwardConfig,
    PortForwardConfig,
    ServiceOverride,
    ServiceTemplate,
)

pytestmark = pytest.mark.unit


class TestServiceTemplate:
    """Tests for ServiceTemplate model."""

    def test_valid_ports(self):
        """Test valid port configuration."""
        template = ServiceTemplate(local=9090, remote=9090)
        assert template.local == 9090
        assert template.remote == 9090

    def test_invalid_local_port(self):
        """Test invalid local port (< 1024)."""
        with pytest.raises(ValueError):
            ServiceTemplate(local=80, remote=9090)

    def test_invalid_remote_port(self):
        """Test invalid remote port (> 65535)."""
        with pytest.raises(ValueError):
            ServiceTemplate(local=9090, remote=70000)


class TestHostForwardConfig:
    """Tests for HostForwardConfig model."""

    def test_defaults(self):
        """Test default configuration."""
        config = HostForwardConfig()
        assert config.services == "all"
        assert config.offset == 0
        assert config.auto_detected is False

    def test_with_offset(self):
        """Test configuration with offset."""
        config = HostForwardConfig(services="all", offset=100)
        assert config.offset == 100

    def test_with_service_list(self):
        """Test configuration with service list."""
        config = HostForwardConfig(services=["prometheus", "exporter"])
        assert config.services == ["prometheus", "exporter"]

    def test_negative_offset_invalid(self):
        """Test negative offset is invalid."""
        with pytest.raises(ValueError):
            HostForwardConfig(offset=-100)


class TestServiceOverride:
    """Tests for ServiceOverride model."""

    def test_override(self):
        """Test service override."""
        override = ServiceOverride(local=19114, remote=9114)
        assert override.local == 19114
        assert override.remote == 9114


class TestPortForwardConfig:
    """Tests for PortForwardConfig model."""

    def test_empty_config(self):
        """Test empty configuration."""
        config = PortForwardConfig()
        assert len(config.services) == 0
        assert len(config.hosts) == 0

    def test_with_services(self):
        """Test configuration with services."""
        config = PortForwardConfig(
            services={"prometheus": ServiceTemplate(local=9090, remote=9090)}
        )
        assert "prometheus" in config.services

    def test_with_hosts(self):
        """Test configuration with hosts."""
        config = PortForwardConfig(
            services={"prometheus": ServiceTemplate(local=9090, remote=9090)},
            hosts={"fabricgym.devpod": HostForwardConfig(services="all", offset=100)},
        )
        assert "fabricgym.devpod" in config.hosts


class TestForwardTunnel:
    """Tests for ForwardTunnel model."""

    def test_tunnel_creation(self):
        """Test tunnel creation."""
        tunnel = ForwardTunnel(
            host="fabricgym.devpod",
            service="prometheus",
            local_port=9190,
            remote_port=9090,
            ssh_target="fabricgym.devpod",
        )
        assert tunnel.name == "fabricgym.devpod-prometheus"
        assert tunnel.display == "[fabricgym.devpod:prometheus] 9190->9090"

    def test_with_pid(self):
        """Test tunnel with PID."""
        tunnel = ForwardTunnel(
            host="host",
            service="exporter",
            local_port=3100,
            remote_port=3000,
            ssh_target="host",
            pid=12345,
        )
        assert tunnel.pid == 12345


class TestPortForwardManager:
    """Tests for PortForwardManager."""

    def test_manager_creation(self, tmp_path):
        """Test manager can be created."""
        config_file = tmp_path / "port_forward.yaml"
        config_file.write_text("services: {}\nhosts: {}")

        manager = PortForwardManager(config_path=config_file)
        assert manager.config_path == config_file

    @patch("fabricgym._infrastructure.telemetry.port_forward.get_settings")
    def test_generate_tunnels_simple(self, mock_settings, tmp_path):
        """Test generating tunnels from simple config."""
        # Mock settings
        mock_settings_obj = MagicMock()
        mock_settings_obj.get_ssh_target.return_value = "fabricgym.devpod"
        mock_settings.return_value = mock_settings_obj

        # Create config
        config_file = tmp_path / "port_forward.yaml"
        config = {
            "services": {"prometheus": {"local": 9090, "remote": 9090}},
            "hosts": {"fabricgym.devpod": {"services": "all", "offset": 100}},
        }
        with open(config_file, "w") as f:
            yaml.dump(config, f)

        manager = PortForwardManager(config_path=config_file)
        tunnels = manager.generate_tunnels()

        assert len(tunnels) == 1
        assert tunnels[0].service == "prometheus"
        assert tunnels[0].local_port == 9190  # 9090 + 100
        assert tunnels[0].remote_port == 9090

    @patch("fabricgym._infrastructure.telemetry.port_forward.get_settings")
    def test_generate_tunnels_with_override(self, mock_settings, tmp_path):
        """Test generating tunnels with override."""
        mock_settings_obj = MagicMock()
        mock_settings_obj.get_ssh_target.return_value = "host"
        mock_settings.return_value = mock_settings_obj

        config_file = tmp_path / "port_forward.yaml"
        config = {
            "services": {"prometheus": {"local": 9090, "remote": 9090}},
            "hosts": {"host": {"services": ["prometheus"], "offset": 100}},
            "overrides": {"host": {"prometheus": {"local": 19090, "remote": 9090}}},
        }
        with open(config_file, "w") as f:
            yaml.dump(config, f)

        manager = PortForwardManager(config_path=config_file)
        tunnels = manager.generate_tunnels()

        assert len(tunnels) == 1
        assert tunnels[0].local_port == 19090  # Override, not offset

    @patch("subprocess.run")
    def test_is_port_in_use_true(self, mock_run):
        """Test is_port_in_use returns True."""
        mock_run.return_value = MagicMock(returncode=0, stdout="ssh   1234")

        manager = PortForwardManager.__new__(PortForwardManager)
        assert manager.is_port_in_use(9090) is True

    @patch("subprocess.run")
    def test_is_port_in_use_false(self, mock_run):
        """Test is_port_in_use returns False."""
        mock_run.return_value = MagicMock(returncode=1, stdout="")

        manager = PortForwardManager.__new__(PortForwardManager)
        assert manager.is_port_in_use(9090) is False

    @patch.object(PortForwardManager, "is_port_in_use")
    @patch("fabricgym._infrastructure.telemetry.port_forward.get_settings")
    def test_validate_success(self, mock_settings, mock_port_check, tmp_path):
        """Test successful validation."""
        mock_settings_obj = MagicMock()
        mock_settings_obj.get_ssh_target.return_value = "host"
        mock_settings.return_value = mock_settings_obj

        mock_port_check.return_value = False  # No ports in use

        config_file = tmp_path / "port_forward.yaml"
        config = {
            "services": {"prometheus": {"local": 9090, "remote": 9090}},
            "hosts": {"host": {"services": "all", "offset": 0}},
        }
        with open(config_file, "w") as f:
            yaml.dump(config, f)

        manager = PortForwardManager(config_path=config_file)
        success, errors = manager.validate()

        assert success is True
        assert len(errors) == 0

    @patch.object(PortForwardManager, "is_port_in_use")
    @patch("fabricgym._infrastructure.telemetry.port_forward.get_settings")
    def test_validate_port_conflict(self, mock_settings, mock_port_check, tmp_path):
        """Test validation detects port conflicts."""
        mock_settings_obj = MagicMock()
        mock_settings_obj.get_ssh_target.return_value = "host"
        mock_settings.return_value = mock_settings_obj

        mock_port_check.return_value = True  # Port in use

        config_file = tmp_path / "port_forward.yaml"
        config = {
            "services": {"prometheus": {"local": 9090, "remote": 9090}},
            "hosts": {"host": {"services": "all", "offset": 0}},
        }
        with open(config_file, "w") as f:
            yaml.dump(config, f)

        manager = PortForwardManager(config_path=config_file)
        success, errors = manager.validate()

        assert success is False
        assert any("already in use" in e for e in errors)

    def test_check_inside_devpod_false(self):
        """Test check_inside_devpod returns False."""
        manager = PortForwardManager.__new__(PortForwardManager)

        with patch.dict("os.environ", {}, clear=True):
            assert manager.check_inside_devpod() is False

    def test_check_inside_devpod_true(self):
        """Test check_inside_devpod returns True."""
        manager = PortForwardManager.__new__(PortForwardManager)

        with patch.dict("os.environ", {"DEVPOD_WORKSPACE_ID": "fabricgym"}):
            assert manager.check_inside_devpod() is True


# ---------------------------------------------------------------------------
# Behaviour of the manager against fake processes: os.kill, Popen and sleep
# are replaced, so no ssh or signal ever leaves the test.
# ---------------------------------------------------------------------------


class FakeProcesses:
    """A process table standing in for ``os.kill``.

    ``alive`` pids answer signal 0; SIGTERM ends a pid unless it is
    ``stubborn``; SIGKILL always ends it. Every signal sent is recorded.
    """

    def __init__(self, alive=(), stubborn=()):
        self.alive = set(alive)
        self.stubborn = set(stubborn)
        self.signals: list[tuple[int, int]] = []

    def kill(self, pid, sig):
        self.signals.append((pid, sig))
        if pid not in self.alive:
            raise ProcessLookupError(pid)
        if sig == signal.SIGTERM and pid not in self.stubborn:
            self.alive.discard(pid)
        elif sig == signal.SIGKILL:
            self.alive.discard(pid)

    @property
    def sent(self) -> list[tuple[int, int]]:
        """Signals other than the signal-0 liveness probe."""
        return [s for s in self.signals if s[1] != 0]


class FakePopen:
    """Records each ``subprocess.Popen`` and hands out pids from ``next_pid``."""

    calls: list[list[str]] = []
    next_pid = 4242
    procs: FakeProcesses | None = None
    starts_alive = True

    def __init__(self, cmd, stdout=None, stderr=None):
        FakePopen.calls.append(list(cmd))
        self.pid = FakePopen.next_pid
        FakePopen.next_pid += 1
        self.log_name = getattr(stdout, "name", None)
        if FakePopen.starts_alive and FakePopen.procs is not None:
            FakePopen.procs.alive.add(self.pid)


@pytest.fixture
def procs(monkeypatch):
    table = FakeProcesses()
    monkeypatch.setattr(pf_module.os, "kill", table.kill)
    monkeypatch.setattr(pf_module.time, "sleep", lambda _s: None)
    FakePopen.calls = []
    FakePopen.next_pid = 4242
    FakePopen.procs = table
    FakePopen.starts_alive = True
    monkeypatch.setattr(pf_module.subprocess, "Popen", FakePopen)
    return table


@pytest.fixture
def ssh_targets(monkeypatch):
    settings = MagicMock()
    settings.get_ssh_target.side_effect = lambda host, require_user: f"me@{host}"
    monkeypatch.setattr(pf_module, "get_settings", lambda: settings)
    return settings


def _write_config(tmp_path, config, local=None):
    path = tmp_path / "port_forward.yaml"
    path.write_text(yaml.dump(config))
    if local is not None:
        (tmp_path / "port_forward.local.yaml").write_text(yaml.dump(local))
    return path


_ONE_HOST = {
    "services": {"prometheus": {"local": 9090, "remote": 9090}},
    "hosts": {"box": {"services": "all", "offset": 100}},
}
_TWO_SERVICES = {
    "services": {
        "prometheus": {"local": 9090, "remote": 9090},
        "exporter": {"local": 3000, "remote": 3000},
    },
    "hosts": {"box": {"services": "all", "offset": 100}},
}


def _manager(tmp_path, config=_ONE_HOST, local=None, ports_in_use=()):
    manager = PortForwardManager(config_path=_write_config(tmp_path, config, local))
    busy = set(ports_in_use)
    manager.is_port_in_use = lambda port: port in busy  # type: ignore[method-assign]
    manager.busy = busy  # type: ignore[attr-defined]
    return manager


def _tunnel(manager):
    (tunnel,) = manager.generate_tunnels()
    return tunnel


class TestConfigLoading:
    def test_missing_files_give_an_empty_config(self, tmp_path):
        manager = PortForwardManager(config_path=tmp_path / "absent.yaml")
        assert manager.config == PortForwardConfig()

    def test_empty_yaml_files_give_an_empty_config(self, tmp_path):
        path = tmp_path / "port_forward.yaml"
        path.write_text("")
        (tmp_path / "port_forward.local.yaml").write_text("")
        assert PortForwardManager(config_path=path).config == PortForwardConfig()

    def test_local_hosts_add_to_and_replace_global_hosts(self, tmp_path):
        config = {
            "services": {"prometheus": {"local": 9090, "remote": 9090}},
            "hosts": {"a": {"offset": 100}, "b": {"offset": 200}},
        }
        local = {"hosts": {"b": {"offset": 300}, "c": {"offset": 400}}}
        manager = PortForwardManager(config_path=_write_config(tmp_path, config, local))
        assert {h: c.offset for h, c in manager.config.hosts.items()} == {
            "a": 100,
            "b": 300,
            "c": 400,
        }

    def test_local_hosts_without_global_hosts(self, tmp_path):
        local = {"hosts": {"c": {"offset": 400}}}
        manager = PortForwardManager(config_path=_write_config(tmp_path, {}, local))
        assert list(manager.config.hosts) == ["c"]

    def test_local_overrides_merge_per_service_within_a_host(self, tmp_path):
        config = {
            "overrides": {
                "a": {
                    "prometheus": {"local": 19090, "remote": 9090},
                    "exporter": {"local": 13000, "remote": 3000},
                }
            }
        }
        local = {
            "overrides": {
                "a": {"exporter": {"local": 23000, "remote": 3000}},
                "b": {"prometheus": {"local": 29090, "remote": 9090}},
            }
        }
        manager = PortForwardManager(config_path=_write_config(tmp_path, config, local))
        overrides = manager.config.overrides
        assert overrides["a"]["prometheus"].local == 19090  # kept from global
        assert overrides["a"]["exporter"].local == 23000  # replaced by local
        assert overrides["b"]["prometheus"].local == 29090  # added by local

    def test_local_overrides_without_global_overrides(self, tmp_path):
        local = {"overrides": {"b": {"prometheus": {"local": 29090, "remote": 9090}}}}
        manager = PortForwardManager(config_path=_write_config(tmp_path, {}, local))
        assert manager.config.overrides["b"]["prometheus"].local == 29090

    def test_default_config_path_is_the_workspace_config_dir(self):
        from fabricgym._config.settings import workspace_config_dir

        manager = PortForwardManager()
        assert manager.config_path == workspace_config_dir() / "port_forward.yaml"

    def test_pid_and_log_dirs_live_in_the_bootstrap_dir(self, tmp_path):
        from fabricgym._config.installation.api import current

        manager = PortForwardManager(config_path=tmp_path / "absent.yaml")
        bootstrap = current().bootstrap_dir
        assert manager.pid_dir == bootstrap / "port-forwards"
        assert manager.log_dir == bootstrap / "logs"
        assert manager.pid_dir.is_dir()
        assert manager.log_dir.is_dir()


class TestGenerateTunnels:
    def test_single_service_string_and_ssh_target(self, tmp_path, ssh_targets):
        config = {**_TWO_SERVICES, "hosts": {"box": {"services": "exporter", "offset": 7}}}
        manager = PortForwardManager(config_path=_write_config(tmp_path, config))
        (tunnel,) = manager.generate_tunnels()
        assert (tunnel.service, tunnel.local_port, tunnel.remote_port) == ("exporter", 3007, 3000)
        assert tunnel.ssh_target == "me@box"
        ssh_targets.get_ssh_target.assert_called_once_with("box", require_user=False)

    def test_undefined_service_is_skipped(self, tmp_path, ssh_targets):
        config = {**_ONE_HOST, "hosts": {"box": {"services": ["nope", "prometheus"]}}}
        manager = PortForwardManager(config_path=_write_config(tmp_path, config))
        assert [t.service for t in manager.generate_tunnels()] == ["prometheus"]

    def test_override_for_another_service_leaves_offset_in_force(self, tmp_path, ssh_targets):
        config = {
            **_TWO_SERVICES,
            "overrides": {"box": {"exporter": {"local": 13000, "remote": 3001}}},
        }
        manager = PortForwardManager(config_path=_write_config(tmp_path, config))
        ports = {t.service: (t.local_port, t.remote_port) for t in manager.generate_tunnels()}
        assert ports == {"prometheus": (9190, 9090), "exporter": (13000, 3001)}


class TestValidate:
    def test_generation_failure_is_reported(self, tmp_path, monkeypatch):
        manager = _manager(tmp_path)

        def boom():
            raise RuntimeError("no such host")

        monkeypatch.setattr(manager, "generate_tunnels", boom)
        assert manager.validate() == (False, ["Failed to generate tunnels: no such host"])

    def test_no_tunnels(self, tmp_path, ssh_targets):
        manager = _manager(tmp_path, config={"services": {}, "hosts": {}})
        assert manager.validate() == (False, ["No port forwards configured"])

    def test_two_tunnels_on_one_local_port(self, tmp_path, ssh_targets):
        config = {
            "services": {"prometheus": {"local": 9090, "remote": 9090}},
            "hosts": {"a": {"offset": 0}, "b": {"offset": 0}},
        }
        manager = _manager(tmp_path, config=config)
        assert manager.validate() == (
            False,
            ["Port conflict: 9090 used by both b:prometheus and a:prometheus"],
        )

    def test_busy_port_held_by_our_running_tunnel_is_fine(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path, ports_in_use={9190})
        (manager.pid_dir / "box-prometheus.pid").write_text("777")
        procs.alive.add(777)
        assert manager.validate() == (True, [])

    def test_busy_port_with_a_dead_pid_file_is_a_conflict(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path, ports_in_use={9190})
        (manager.pid_dir / "box-prometheus.pid").write_text("777")
        assert manager.validate() == (
            False,
            ["Port 9190 (prometheus) already in use by another process"],
        )

    def test_busy_port_with_a_garbled_pid_file_is_a_conflict(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path, ports_in_use={9190})
        (manager.pid_dir / "box-prometheus.pid").write_text("not-a-pid")
        ok, errors = manager.validate()
        assert ok is False
        assert errors == ["Port 9190 (prometheus) already in use by another process"]


class TestStartTunnels:
    def test_starts_ssh_and_records_its_pid(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path)
        assert manager.start_all() == {"box-prometheus": True}
        assert FakePopen.calls == [
            [
                "ssh",
                "-N",
                "-o",
                "StrictHostKeyChecking=no",
                "-o",
                "ServerAliveInterval=60",
                "-o",
                "ServerAliveCountMax=3",
                "-L",
                "9190:localhost:9090",
                "me@box",
            ]
        ]
        assert (manager.pid_dir / "box-prometheus.pid").read_text() == "4242"
        assert (manager.log_dir / "box-prometheus.log").exists()

    def test_running_tunnel_on_its_port_is_left_alone(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path, ports_in_use={9190})
        pid_file = manager.pid_dir / "box-prometheus.pid"
        pid_file.write_text("777\n")
        procs.alive.add(777)
        assert manager.start_all() == {"box-prometheus": True}
        assert FakePopen.calls == []
        assert procs.sent == []
        assert pid_file.read_text() == "777\n"

    def test_running_pid_without_its_port_is_killed_and_restarted(
        self, tmp_path, ssh_targets, procs
    ):
        manager = _manager(tmp_path)
        pid_file = manager.pid_dir / "box-prometheus.pid"
        pid_file.write_text("777")
        procs.alive.add(777)
        assert manager.start_all() == {"box-prometheus": True}
        assert procs.sent == [(777, signal.SIGTERM)]
        assert len(FakePopen.calls) == 1
        assert pid_file.read_text() == "4242"

    def test_garbled_pid_file_is_replaced(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path)
        pid_file = manager.pid_dir / "box-prometheus.pid"
        pid_file.write_text("garbage")
        assert manager.start_all() == {"box-prometheus": True}
        assert pid_file.read_text() == "4242"

    def test_dead_pid_file_falls_through_to_a_fresh_start(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path)
        pid_file = manager.pid_dir / "box-prometheus.pid"
        pid_file.write_text("777")
        assert manager.start_all() == {"box-prometheus": True}
        assert procs.sent == []
        assert pid_file.read_text() == "4242"

    def test_port_held_by_another_process_refuses(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path, ports_in_use={9190})
        assert manager.start_all() == {"box-prometheus": False}
        assert FakePopen.calls == []
        assert not (manager.pid_dir / "box-prometheus.pid").exists()

    def test_ssh_that_exits_at_once_fails_and_leaves_no_pid_file(
        self, tmp_path, ssh_targets, procs
    ):
        FakePopen.starts_alive = False
        manager = _manager(tmp_path)
        assert manager.start_all() == {"box-prometheus": False}
        assert len(FakePopen.calls) == 1
        assert not (manager.pid_dir / "box-prometheus.pid").exists()

    def test_popen_error_fails_the_tunnel(self, tmp_path, ssh_targets, procs, monkeypatch):
        def no_ssh(*_a, **_kw):
            raise FileNotFoundError("ssh")

        monkeypatch.setattr(pf_module.subprocess, "Popen", no_ssh)
        manager = _manager(tmp_path)
        assert manager.start_all() == {"box-prometheus": False}
        assert not (manager.pid_dir / "box-prometheus.pid").exists()

    def test_each_tunnel_reports_separately(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path, config=_TWO_SERVICES, ports_in_use={3100})
        assert manager.start_all() == {"box-prometheus": True, "box-exporter": False}


class TestStopTunnels:
    def test_stops_a_running_tunnel(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path)
        pid_file = manager.pid_dir / "box-prometheus.pid"
        pid_file.write_text("777")
        procs.alive.add(777)
        assert manager.stop_all() == 1
        assert procs.sent == [(777, signal.SIGTERM)]
        assert not pid_file.exists()

    def test_stubborn_tunnel_gets_sigkill(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path)
        (manager.pid_dir / "box-prometheus.pid").write_text("777")
        procs.alive.add(777)
        procs.stubborn.add(777)
        assert manager.stop_all() == 1
        assert procs.sent == [(777, signal.SIGTERM), (777, signal.SIGKILL)]

    def test_unkillable_tunnel_keeps_its_pid_file(self, tmp_path, ssh_targets, procs, monkeypatch):
        manager = _manager(tmp_path)
        pid_file = manager.pid_dir / "box-prometheus.pid"
        pid_file.write_text("777")

        def never_dies(pid, sig):
            procs.signals.append((pid, sig))

        monkeypatch.setattr(pf_module.os, "kill", never_dies)
        assert manager.stop_all() == 0
        assert pid_file.read_text() == "777"
        assert procs.sent == [(777, signal.SIGTERM), (777, signal.SIGKILL)]

    def test_kill_error_is_swallowed(self, tmp_path, monkeypatch):
        manager = _manager(tmp_path)
        calls = []

        def denied(pid, sig):
            calls.append(sig)
            raise PermissionError(pid)

        monkeypatch.setattr(pf_module.os, "kill", denied)
        monkeypatch.setattr(pf_module.time, "sleep", lambda _s: None)
        manager._kill_process(777)
        assert calls == [signal.SIGTERM]

    def test_no_pid_file_counts_nothing(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path)
        assert manager.stop_all() == 0
        assert procs.signals == []

    @pytest.mark.parametrize("content", ["garbage", ""])
    def test_garbled_pid_file_is_removed(self, tmp_path, ssh_targets, procs, content):
        manager = _manager(tmp_path)
        pid_file = manager.pid_dir / "box-prometheus.pid"
        pid_file.write_text(content)
        assert manager.stop_all() == 0
        assert not pid_file.exists()
        assert procs.signals == []

    def test_stale_pid_file_is_removed_without_a_signal(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path)
        pid_file = manager.pid_dir / "box-prometheus.pid"
        pid_file.write_text("777")
        assert manager.stop_all() == 0
        assert not pid_file.exists()
        assert procs.sent == []

    def test_non_positive_pid_is_never_signalled(self, tmp_path, ssh_targets, procs):
        manager = _manager(tmp_path)
        (manager.pid_dir / "box-prometheus.pid").write_text("0")
        procs.alive.add(0)  # os.kill(0, 0) succeeds for any live process group
        manager.stop_all()
        assert procs.sent == []


class TestStatus:
    def test_each_pid_file_state_has_its_message(self, tmp_path, ssh_targets, procs):
        config = {
            "services": {
                "a": {"local": 9001, "remote": 9001},
                "b": {"local": 9002, "remote": 9002},
                "c": {"local": 9003, "remote": 9003},
                "d": {"local": 9004, "remote": 9004},
            },
            "hosts": {"box": {"services": "all"}},
        }
        manager = _manager(tmp_path, config=config)
        (manager.pid_dir / "box-b.pid").write_text("777")
        (manager.pid_dir / "box-c.pid").write_text("888")
        (manager.pid_dir / "box-d.pid").write_text("x")
        procs.alive.add(777)
        statuses = manager.status()
        assert [(t.service, running, msg) for t, running, msg in statuses] == [
            ("a", False, "Not running"),
            ("b", True, "Running (PID: 777)"),
            ("c", False, "Stale PID file"),
            ("d", False, "Invalid PID file"),
        ]
        assert [t.pid for t, _, _ in statuses] == [None, 777, None, None]


class TestIsPortInUse:
    def test_asks_lsof_for_listeners_on_the_port(self, monkeypatch):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["cmd"] = cmd
            seen["timeout"] = kwargs.get("timeout")
            return subprocess.CompletedProcess(cmd, 0, "ssh 1234 me LISTEN\n", "")

        monkeypatch.setattr(pf_module.subprocess, "run", fake_run)
        manager = PortForwardManager.__new__(PortForwardManager)
        assert manager.is_port_in_use(9190) is True
        assert seen == {"cmd": ["lsof", "-i", ":9190", "-sTCP:LISTEN"], "timeout": 2}

    def test_success_with_empty_output_is_free(self, monkeypatch):
        monkeypatch.setattr(
            pf_module.subprocess,
            "run",
            lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, "  \n", ""),
        )
        manager = PortForwardManager.__new__(PortForwardManager)
        assert manager.is_port_in_use(9190) is False

    @pytest.mark.parametrize(
        "error", [subprocess.TimeoutExpired("lsof", 2), FileNotFoundError("lsof")]
    )
    def test_lsof_unavailable_counts_as_free(self, monkeypatch, error):
        def fail(*_a, **_kw):
            raise error

        monkeypatch.setattr(pf_module.subprocess, "run", fail)
        manager = PortForwardManager.__new__(PortForwardManager)
        assert manager.is_port_in_use(9190) is False


class TestSuggestOffset:
    def test_unknown_host(self, tmp_path):
        assert _manager(tmp_path).suggest_offset("elsewhere") is None

    def test_first_free_offset_skipping_the_current_one(self, tmp_path):
        # Current offset is 100; 200 collides on exporter (3000+200), 300 is free.
        manager = _manager(tmp_path, config=_TWO_SERVICES, ports_in_use={3200})
        assert manager.suggest_offset("box") == 300

    def test_current_offset_is_never_suggested(self, tmp_path):
        manager = _manager(tmp_path)
        assert manager.suggest_offset("box") == 200

    def test_listed_services_only_count(self, tmp_path):
        config = {**_TWO_SERVICES, "hosts": {"box": {"services": ["prometheus", "ghost"]}}}
        # 3100 (exporter + 100) is busy, but exporter is not forwarded for this host.
        manager = _manager(tmp_path, config=config, ports_in_use={3100})
        assert manager.suggest_offset("box") == 100

    def test_no_known_services(self, tmp_path):
        config = {**_ONE_HOST, "hosts": {"box": {"services": ["ghost"]}}}
        assert _manager(tmp_path, config=config).suggest_offset("box") is None

    def test_every_offset_taken(self, tmp_path):
        manager = _manager(tmp_path)
        manager.is_port_in_use = lambda _port: True  # type: ignore[method-assign]
        assert manager.suggest_offset("box") is None

    def test_single_service_string(self, tmp_path):
        config = {**_TWO_SERVICES, "hosts": {"box": {"services": "exporter", "offset": 100}}}
        assert _manager(tmp_path, config=config).suggest_offset("box") == 200


class TestDevpodAutoAdd:
    def test_outside_a_devpod(self, tmp_path, monkeypatch):
        monkeypatch.delenv("DEVPOD_WORKSPACE_ID", raising=False)
        assert _manager(tmp_path).check_devpod_auto_add() is False

    def test_already_configured(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DEVPOD_WORKSPACE_ID", "ws")
        config = {**_ONE_HOST, "hosts": {"ws.devpod": {"offset": 100}}}
        monkeypatch.setattr("builtins.input", lambda: pytest.fail("must not prompt"))
        assert _manager(tmp_path, config=config).check_devpod_auto_add() is False

    def test_yes_adds_it_with_the_first_free_offset(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DEVPOD_WORKSPACE_ID", "ws")
        monkeypatch.setattr("builtins.input", lambda: " Y ")
        config = {
            **_ONE_HOST,
            "hosts": {"a": {"offset": 100}, "b": {"offset": 200}, "c": {"offset": 0}},
        }
        local = {"hosts": {"d": {"offset": 400}}, "other": "kept"}
        manager = _manager(tmp_path, config=config, local=local)
        assert manager.check_devpod_auto_add() is True
        written = yaml.safe_load((tmp_path / "port_forward.local.yaml").read_text())
        assert written == {
            "hosts": {
                "d": {"offset": 400},
                "ws.devpod": {"services": "all", "offset": 300, "auto_detected": True},
            },
            "other": "kept",
        }
        # The manager reloads, so the new host is live at once.
        assert manager.config.hosts["ws.devpod"].auto_detected is True

    def test_yes_creates_the_local_file(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DEVPOD_WORKSPACE_ID", "ws")
        monkeypatch.setattr("builtins.input", lambda: "y")
        manager = _manager(tmp_path, config={**_ONE_HOST, "hosts": {}})
        assert manager.check_devpod_auto_add() is True
        written = yaml.safe_load((tmp_path / "port_forward.local.yaml").read_text())
        assert written == {
            "hosts": {"ws.devpod": {"services": "all", "offset": 100, "auto_detected": True}}
        }

    def test_yes_into_an_empty_local_file(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DEVPOD_WORKSPACE_ID", "ws")
        monkeypatch.setattr("builtins.input", lambda: "y")
        (tmp_path / "port_forward.local.yaml").write_text("")
        manager = PortForwardManager(config_path=_write_config(tmp_path, {}))
        assert manager.check_devpod_auto_add() is True
        assert list(manager.config.hosts) == ["ws.devpod"]

    @pytest.mark.parametrize("answer", ["n", "", "yes"])
    def test_anything_but_y_declines(self, tmp_path, monkeypatch, answer):
        monkeypatch.setenv("DEVPOD_WORKSPACE_ID", "ws")
        monkeypatch.setattr("builtins.input", lambda: answer)
        assert _manager(tmp_path).check_devpod_auto_add() is False
        assert not (tmp_path / "port_forward.local.yaml").exists()

    @pytest.mark.parametrize("error", [EOFError, KeyboardInterrupt])
    def test_no_answer_declines(self, tmp_path, monkeypatch, error):
        monkeypatch.setenv("DEVPOD_WORKSPACE_ID", "ws")

        def interrupted():
            raise error

        monkeypatch.setattr("builtins.input", interrupted)
        assert _manager(tmp_path).check_devpod_auto_add() is False
        assert not (tmp_path / "port_forward.local.yaml").exists()
