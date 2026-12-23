"""Unit tests for telemetry CLI commands."""

from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from fabricgym._cli.telemetry import telemetry_app
from tests.unit.application.telemetry_fakes import FakeManager, FakeSource, topology_with

runner = CliRunner()


def _verify(mock_topology_cls, mock_resolve, tmp_path, topology, *args: str):
    mock_resolve.return_value = (tmp_path / "deployed.yaml", Mock())
    mock_topology_cls.load_yaml.return_value = topology
    return runner.invoke(telemetry_app, ["verify", "-t", "my-lab", "--timeout", "0", *args])


@pytest.fixture
def _no_poll_wait(monkeypatch):
    from fabricgym._application import telemetry_gate

    monkeypatch.setattr(telemetry_gate, "POLL_INTERVAL_S", 0.0)


@pytest.mark.usefixtures("_no_poll_wait")
@patch("fabricgym._cli.fabric._resolve_primary")
@patch("fabricgym._cli.telemetry.DeployedTopology")
@patch("fabricgym._cli.telemetry.TelemetryStackManager")
class TestTelemetryVerify:
    """`fabricgym telemetry verify` runs the same pre-flight the workload uses,
    but without launching the workload — so operators can confirm telemetry
    is flowing on a shared lab without disturbing other users."""

    def test_exit_zero_when_every_node_is_fresh(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        gnmi = FakeSource("gnmi")
        mock_mgr_cls.return_value = FakeManager(gnmi)
        topo = topology_with({"s1": ["gnmi"], "s2": ["gnmi"]})

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topo)

        assert result.exit_code == 0, result.output
        mock_resolve.assert_called_once_with("my-lab", "deployed", "topology", lab_dir=None)
        assert gnmi.started_with == ["s1", "s2"]
        assert "s1: gnmi fresh" in result.output
        assert "s2: gnmi fresh" in result.output
        assert "Telemetry is flowing from every node" in result.output

    def test_exit_nonzero_naming_each_stale_node_and_its_diagnosis(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        mock_mgr_cls.return_value = FakeManager(FakeSource("gnmi", fresh={"s1"}))
        topo = topology_with({"s1": ["gnmi"], "s2": ["gnmi"]})

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topo)

        assert result.exit_code == 1
        assert "s1: gnmi fresh" in result.output
        assert "s2: gnmi stale" in result.output
        assert "gnmi diagnosis: s2" in result.output

    def test_each_node_lists_every_source_it_declares(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        mock_mgr_cls.return_value = FakeManager(
            FakeSource("gnmi"), FakeSource("netdev", fresh=set())
        )
        topo = topology_with({"s1": ["gnmi", "netdev"]})

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topo)

        assert result.exit_code == 1
        assert "s1: gnmi fresh, netdev stale" in result.output

    def test_nothing_to_verify_when_every_node_declares_none(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        manager = FakeManager(FakeSource("gnmi"))
        mock_mgr_cls.return_value = manager

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topology_with({"s1": []}))

        assert result.exit_code == 0, result.output
        assert "Nothing to verify" in result.output
        assert manager.events == []

    def test_a_topology_built_before_declarations_is_refused(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        manager = FakeManager(FakeSource("gnmi"))
        mock_mgr_cls.return_value = manager

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topology_with({"s1": None}))

        assert result.exit_code == 1
        assert "rebuild and redeploy it (`fabric build`, then `fabric deploy`)" in result.output
        assert manager.events == []

    def test_a_source_the_stack_cannot_collect_is_refused(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        mock_mgr_cls.return_value = FakeManager(FakeSource("gnmi"))
        topo = topology_with({"s1": ["gnmi"], "l1": ["netdev"]})

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topo)

        assert result.exit_code == 1
        assert "cannot collect netdev" in result.output

    def test_stops_every_source_after_printing_the_diagnosis(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        gnmi = FakeSource("gnmi", fresh=set())
        manager = FakeManager(gnmi)
        real_diagnose = gnmi.diagnose
        gnmi.diagnose = lambda nodes: manager.events.append("diagnose") or real_diagnose(nodes)  # type: ignore[method-assign]
        mock_mgr_cls.return_value = manager

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topology_with({"s1": ["gnmi"]}))

        assert result.exit_code == 1
        assert manager.events[-2:] == ["diagnose", ("stop", "gnmi")]

    def test_stops_a_source_whose_start_fails(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        from fabricgym._application.exceptions import TelemetryError

        gnmi = FakeSource("gnmi", start_error=TelemetryError("scrape job not loaded"))
        manager = FakeManager(gnmi)
        mock_mgr_cls.return_value = manager

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topology_with({"s1": ["gnmi"]}))

        assert result.exit_code == 1
        assert "scrape job not loaded" in result.output
        assert manager.events[-1] == ("stop", "gnmi")

    def test_a_failed_stop_is_a_warning_not_the_result(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        from fabricgym._application.exceptions import TelemetryError

        gnmi = FakeSource("gnmi")

        def fail() -> None:
            raise TelemetryError("docker rm failed")

        gnmi.stop = fail  # type: ignore[method-assign]
        mock_mgr_cls.return_value = FakeManager(gnmi)

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topology_with({"s1": ["gnmi"]}))

        assert result.exit_code == 0, result.output
        assert "docker rm failed" in result.output

    def test_any_failed_stop_still_stops_the_other_sources(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        """Not only a TelemetryError: an OSError from one stop must not leave
        the next source's collector polling the switches."""
        gnmi = FakeSource("gnmi")
        netdev = FakeSource("netdev")
        manager = FakeManager(gnmi, netdev)

        def fail() -> None:
            raise OSError("docker socket gone")

        gnmi.stop = fail  # type: ignore[method-assign]
        mock_mgr_cls.return_value = manager

        result = _verify(
            mock_topology_cls,
            mock_resolve,
            tmp_path,
            topology_with({"s1": ["gnmi"], "l1": ["netdev"]}),
        )

        assert result.exit_code == 0, result.output
        assert manager.events[-1] == ("stop", "netdev")

    @patch("fabricgym._domain.fabric.credentials.CredentialStore")
    @patch("fabricgym._cli.fabric._resolve_in_scope")
    def test_threads_the_credential_store_into_the_sources(
        self, mock_scope, mock_cred_cls, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        """mTLS-configured nodes fail to start collection without a credential
        store. Verify must load the store the same way `run` does."""
        cred_yaml = tmp_path / "creds.yaml"
        mock_scope.return_value = cred_yaml
        store = Mock()
        mock_cred_cls.load_yaml.return_value = store
        manager = FakeManager(FakeSource("gnmi"))
        mock_mgr_cls.return_value = manager
        topo = topology_with({"s1": ["gnmi"]}).model_copy(update={"credentials": "lab-creds"})

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topo)

        assert result.exit_code == 0, result.output
        mock_cred_cls.load_yaml.assert_called_once_with(cred_yaml)
        assert manager.credential_store is store

    @patch("fabricgym._domain.fabric.credentials.CredentialStore")
    @patch("fabricgym._cli.fabric._resolve_in_scope")
    def test_cli_credentials_override_beats_embedded(
        self, mock_scope, mock_cred_cls, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        mock_scope.return_value = tmp_path / "cli-creds.yaml"
        mock_mgr_cls.return_value = FakeManager(FakeSource("gnmi"))
        topo = topology_with({"s1": ["gnmi"]}).model_copy(update={"credentials": "embedded"})

        result = _verify(
            mock_topology_cls, mock_resolve, tmp_path, topo, "--credentials", "cli-creds"
        )

        assert result.exit_code == 0, result.output
        assert mock_scope.call_args.args[0] == "cli-creds"

    def test_stack_refusal_is_a_clean_error_not_a_traceback(
        self, mock_mgr_cls, mock_topology_cls, mock_resolve, tmp_path
    ):
        """Another workspace's stack holding the fixed ports is an operator
        situation, not a crash: print the refusal and exit 1, as `start` does."""
        from fabricgym._infrastructure.telemetry import TelemetryError

        manager = FakeManager(FakeSource("gnmi"))
        manager.ensure_running = Mock(  # type: ignore[method-assign]
            side_effect=TelemetryError("Another telemetry stack is running on this host")
        )
        mock_mgr_cls.return_value = manager

        result = _verify(mock_topology_cls, mock_resolve, tmp_path, topology_with({"s1": ["gnmi"]}))

        assert result.exit_code == 1
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "Another telemetry stack is running" in result.output
        assert manager.asked is None


class TestTelemetryStart:
    """Test 'fabricgym telemetry start' command."""

    def test_refuses_another_installations_stack_by_owner(self, tmp_path, monkeypatch):
        """The fixed ports are taken by someone else's stack: say whose, before
        the generic port-conflict check would report a bare port number."""
        from fabricgym._config.installation.identity import identity_of
        from tests.unit.fake_docker import FakeContainer, FakeDocker

        project = tmp_path / "telemetry"
        project.mkdir()
        (project / "docker-compose.yml").write_text("services: {}\n")
        other = identity_of(tmp_path / "bob" / ".fabricgym", user="bob")
        theirs = FakeContainer(
            f"fabricgym-{other.id8}-prometheus-1",
            {
                "com.docker.compose.project": f"fabricgym-{other.id8}",
                "com.docker.compose.project.working_dir": str(tmp_path / "bob"),
                **other.labels(),
            },
        )
        docker = FakeDocker.of([theirs]).install(monkeypatch)
        monkeypatch.setattr(
            "fabricgym._infrastructure.telemetry.DockerComposeManager.check_ports",
            staticmethod(lambda ports: ["Port 9090 (prometheus) is already in use"]),
        )

        result = runner.invoke(telemetry_app, ["start", "--project-dir", str(project)])

        assert result.exit_code == 1
        assert "user bob" in result.output
        assert docker.started == []

    @patch("fabricgym._config.settings.get_settings")
    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_starts_telemetry_stack(self, mock_manager_class, mock_get_settings):
        """Test starting telemetry stack."""
        mock_settings = Mock()
        mock_settings.telemetry.get_port_map.return_value = {
            "prometheus": 9090,
            "fabricgym_exporter": 9108,
        }
        mock_settings.telemetry.get_port_env.return_value = {}
        mock_settings.telemetry.prometheus_url = "http://localhost:9090"
        mock_get_settings.return_value = mock_settings
        mock_manager_class.check_ports.return_value = []
        mock_manager = Mock()
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["start"])

        assert result.exit_code == 0
        mock_manager.up.assert_called_once()

    @patch("fabricgym._config.settings.get_settings")
    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_start_with_custom_project_dir(self, mock_manager_class, mock_get_settings):
        """Test start with custom project directory."""
        mock_settings = Mock()
        mock_settings.telemetry.get_port_map.return_value = {
            "prometheus": 9090,
            "fabricgym_exporter": 9108,
        }
        mock_settings.telemetry.get_port_env.return_value = {}
        mock_settings.telemetry.prometheus_url = "http://localhost:9090"
        mock_get_settings.return_value = mock_settings
        mock_manager_class.check_ports.return_value = []
        mock_manager = Mock()
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["start", "--project-dir", "/custom/path"])

        assert result.exit_code == 0

    @patch("fabricgym._config.settings.get_settings")
    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_start_with_verbose_flag(self, mock_manager_class, mock_get_settings):
        """Test start with verbose output."""
        mock_settings = Mock()
        mock_settings.telemetry.get_port_map.return_value = {
            "prometheus": 9090,
            "fabricgym_exporter": 9108,
        }
        mock_settings.telemetry.get_port_env.return_value = {}
        mock_settings.telemetry.prometheus_url = "http://localhost:9090"
        mock_get_settings.return_value = mock_settings
        mock_manager_class.check_ports.return_value = []
        mock_manager = Mock()
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["start", "--verbose"])

        assert result.exit_code == 0


class TestTelemetryStop:
    """Test 'fabricgym telemetry stop' command."""

    @pytest.fixture(autouse=True)
    def collector(self, monkeypatch):
        """This installation's managed gNMI collector, faked: stop removes nothing."""
        fake = Mock()
        fake.stop.return_value = []
        monkeypatch.setattr(
            "fabricgym._infrastructure.telemetry.managed_collector.ManagedCollector",
            Mock(return_value=fake),
        )
        return fake

    @pytest.fixture(autouse=True)
    def netdev(self, monkeypatch):
        """This installation's netdev reader removal, faked: removes nothing."""
        stop = Mock(return_value=[])
        monkeypatch.setattr("fabricgym._infrastructure.telemetry.netdev_source.stop_netdev", stop)
        return stop

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_stop_removes_the_netdev_reader_before_the_stack(self, mock_manager_class, netdev):
        """The reader sits on the stack's network; Compose cannot remove a network in use."""
        order = Mock()

        def remove_reader(*_a, **_kw):
            order.netdev()
            return ["fabricgym-netdev-1a2b3c4d"]

        netdev.side_effect = remove_reader
        mock_manager_class.return_value.down.side_effect = lambda **kw: order.down()
        result = runner.invoke(telemetry_app, ["stop"])
        assert result.exit_code == 0, result.output
        assert [c[0] for c in order.mock_calls] == ["netdev", "down"]
        assert "fabricgym-netdev-1a2b3c4d" in result.stdout

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_stop_also_removes_this_installations_collector(self, mock_manager_class, collector):
        collector.stop.return_value = ["fabricgym-gnmic-1a2b3c4d"]
        result = runner.invoke(telemetry_app, ["stop"])
        assert result.exit_code == 0
        collector.stop.assert_called_once_with()
        assert "fabricgym-gnmic-1a2b3c4d" in result.stdout

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_a_collector_that_cannot_be_removed_fails_the_stop(self, mock_manager_class, collector):
        from fabricgym._infrastructure.telemetry import TelemetryError

        collector.stop.side_effect = TelemetryError("Could not remove gNMI collector container")
        result = runner.invoke(telemetry_app, ["stop"])
        assert result.exit_code == 1
        assert "Could not remove gNMI collector" in result.stdout

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_stops_telemetry_stack(self, mock_manager_class):
        """Test stopping telemetry stack."""
        mock_manager = Mock()
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["stop"])

        assert result.exit_code == 0
        mock_manager.down.assert_called_once()

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_stop_with_remove_volumes(self, mock_manager_class):
        """Test stop with --remove-volumes flag passes through."""
        mock_manager = Mock()
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["stop", "--remove-volumes"])

        assert result.exit_code == 0
        mock_manager.down.assert_called_once_with(remove_volumes=True)

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_stop_error_handling(self, mock_manager_class):
        """Test stop when docker-compose down fails."""
        from fabricgym._infrastructure.telemetry import TelemetryError

        mock_manager = Mock()
        mock_manager.down.side_effect = TelemetryError("Compose not found")
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["stop"])

        assert result.exit_code == 1
        assert "Failed to stop" in result.stdout


class TestTelemetryStatus:
    """Test 'fabricgym telemetry status' command."""

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_shows_status_when_services_running(self, mock_manager_class):
        """Test status display when services are running."""
        mock_manager = Mock()
        mock_manager.ps.return_value = [
            {"Name": "prometheus", "State": "running", "Ports": "9090"},
            {"Name": "fabricgym_exporter", "State": "running", "Ports": "9108"},
        ]
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["status"])

        assert result.exit_code == 0
        assert "prometheus" in result.stdout or "Status" in result.stdout

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_shows_status_when_no_services(self, mock_manager_class):
        """Test status when no services running."""
        mock_manager = Mock()
        mock_manager.ps.return_value = []
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["status"])

        assert result.exit_code == 0


def _manifest(run_dir, telemetry: dict) -> None:
    import json

    (run_dir / "manifest.json").write_text(json.dumps({"telemetry": telemetry}))


_GNMI_RUN = {"status": "ok", "recorded": {"gnmi": ["s1"]}}


@pytest.fixture
def _managed_sources(monkeypatch):
    """`telemetry export` builds its catalog from the manager's node sources."""
    manager = FakeManager(FakeSource("gnmi", catalog=["b_metric", "a_metric"]))
    monkeypatch.setattr(
        "fabricgym._infrastructure.telemetry.factory.create_telemetry_manager",
        lambda **_: manager,
    )


@pytest.mark.usefixtures("_managed_sources")
class TestTelemetryExport:
    """Test 'fabricgym telemetry export' command."""

    @patch("fabricgym._cli.resolve_run_by_id")
    @patch("fabricgym._config.settings.get_settings")
    @patch("fabricgym._infrastructure.telemetry.TimeseriesExporter")
    def test_exports_metrics_successfully(
        self, mock_exporter_class, mock_get_settings, mock_resolve, tmp_path
    ):
        """Test successful metrics export."""
        mock_get_settings.return_value.telemetry.prometheus_url = "http://localhost:9090"
        run_dir = tmp_path / "2026-05-19T12-00-00"
        run_dir.mkdir()
        _manifest(run_dir, _GNMI_RUN)
        mock_run = Mock()
        mock_run.run_dir = run_dir
        mock_resolve.return_value = mock_run

        mock_exporter = Mock()
        mock_result = Mock()
        mock_result.output_path = "/tmp/timeseries.parquet"
        mock_result.rows_exported = 1000
        mock_result.metrics_exported = 5
        mock_result.file_size_bytes = 2 * 1024 * 1024
        mock_result.duration_seconds = 3.5
        mock_exporter.export_experiment.return_value = mock_result
        mock_exporter_class.return_value = mock_exporter

        result = runner.invoke(telemetry_app, ["export", "--id", "42"])

        assert result.exit_code == 0, result.stdout
        assert "Export complete" in result.stdout
        assert "1,000" in result.stdout
        mock_resolve.assert_called_once_with(42)
        mock_exporter.export_experiment.assert_called_once_with(
            run_path=run_dir,
            output_path=None,
            metrics=["a_metric", "b_metric", "gnmic_target_state"],
        )

    @patch("fabricgym._cli.resolve_run_by_id")
    @patch("fabricgym._config.settings.get_settings")
    @patch("fabricgym._infrastructure.telemetry.TimeseriesExporter")
    def test_accepts_positional_id_in_addition_to_option(
        self, mock_exporter_class, mock_get_settings, mock_resolve, tmp_path
    ):
        """`telemetry export 42` works the same as `--id 42` — matches
        the protect/unprotect positional convention."""
        mock_get_settings.return_value.telemetry.prometheus_url = "http://localhost:9090"
        run_dir = tmp_path / "2026-05-19T12-00-00"
        run_dir.mkdir()
        _manifest(run_dir, _GNMI_RUN)
        mock_run = Mock()
        mock_run.run_dir = run_dir
        mock_resolve.return_value = mock_run

        mock_exporter = Mock()
        mock_result = Mock(
            output_path="/tmp/timeseries.parquet",
            rows_exported=10,
            metrics_exported=1,
            file_size_bytes=1024,
            duration_seconds=0.1,
        )
        mock_exporter.export_experiment.return_value = mock_result
        mock_exporter_class.return_value = mock_exporter

        result = runner.invoke(telemetry_app, ["export", "42"])

        assert result.exit_code == 0, result.stdout
        mock_resolve.assert_called_once_with(42)

    @patch("fabricgym._cli.resolve_run_by_id")
    @patch("fabricgym._config.settings.get_settings")
    @patch("fabricgym._infrastructure.telemetry.TimeseriesExporter")
    def test_export_with_custom_options(
        self, mock_exporter_class, mock_get_settings, mock_resolve, tmp_path
    ):
        """Test export with custom output path and step."""
        mock_get_settings.return_value.telemetry.prometheus_url = "http://localhost:9090"
        run_dir = tmp_path / "2026-05-19T12-01-00"
        run_dir.mkdir()
        _manifest(run_dir, _GNMI_RUN)
        mock_run = Mock()
        mock_run.run_dir = run_dir
        mock_resolve.return_value = mock_run

        mock_exporter = Mock()
        mock_result = Mock()
        mock_result.output_path = "/custom/output.parquet"
        mock_result.rows_exported = 500
        mock_result.metrics_exported = 3
        mock_result.file_size_bytes = 1024 * 1024
        mock_result.duration_seconds = 1.2
        mock_exporter.export_experiment.return_value = mock_result
        mock_exporter_class.return_value = mock_exporter

        result = runner.invoke(
            telemetry_app,
            ["export", "--id", "42", "--output", "/custom/output.parquet", "--step", "15s"],
        )

        assert result.exit_code == 0, result.stdout
        mock_exporter_class.assert_called_once_with(
            prometheus_url="http://localhost:9090", step="15s"
        )

    @patch("fabricgym._cli.resolve_run_by_id")
    @patch("fabricgym._config.settings.get_settings")
    @patch(
        "fabricgym._infrastructure.telemetry.ExportError",
        new_callable=lambda: type("ExportError", (Exception,), {}),
    )
    @patch("fabricgym._infrastructure.telemetry.TimeseriesExporter")
    def test_export_handles_error(
        self,
        mock_exporter_class,
        mock_error_class,
        mock_get_settings,
        mock_resolve,
        tmp_path,
    ):
        """Test export error handling."""
        mock_get_settings.return_value.telemetry.prometheus_url = "http://localhost:9090"
        run_dir = tmp_path / "2026-05-19T12-02-00"
        run_dir.mkdir()
        _manifest(run_dir, _GNMI_RUN)
        mock_run = Mock()
        mock_run.run_dir = run_dir
        mock_resolve.return_value = mock_run

        from fabricgym._infrastructure.telemetry import ExportError

        mock_exporter = Mock()
        mock_exporter.export_experiment.side_effect = ExportError("No data available")
        mock_exporter_class.return_value = mock_exporter

        result = runner.invoke(telemetry_app, ["export", "--id", "42"])

        assert result.exit_code == 1
        assert "Export failed" in result.stdout

    @pytest.mark.parametrize(
        ("telemetry", "reason"),
        [
            ({"status": "disabled"}, "telemetry disabled"),
            ({"status": "ok", "recorded": {}}, "no node telemetry source"),
        ],
    )
    @patch("fabricgym._cli.resolve_run_by_id")
    @patch("fabricgym._config.settings.get_settings")
    @patch("fabricgym._infrastructure.telemetry.TimeseriesExporter")
    def test_a_run_with_no_prometheus_catalog_has_nothing_to_export(
        self, mock_exporter_class, mock_get_settings, mock_resolve, tmp_path, telemetry, reason
    ):
        mock_get_settings.return_value.telemetry.prometheus_url = "http://localhost:9090"
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        _manifest(run_dir, telemetry)
        mock_resolve.return_value = Mock(run_dir=run_dir)

        result = runner.invoke(telemetry_app, ["export", "42"])

        assert result.exit_code == 1
        assert reason in result.stdout
        mock_exporter_class.return_value.export_experiment.assert_not_called()


class TestTelemetryPortForward:
    """Test 'fabricgym telemetry port-forward' command."""

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_start_all_tunnels(self, mock_manager_class):
        """Test starting all port forwards."""
        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager.start_all.return_value = {"prometheus": True, "fabricgym_exporter": True}
        mock_manager.status.return_value = []
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "start"])

        assert result.exit_code == 0
        assert "2 port forward(s) started" in result.stdout
        mock_manager.start_all.assert_called_once()

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_start_with_failures(self, mock_manager_class):
        """Test start when some tunnels fail."""
        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager.start_all.return_value = {"prometheus": True, "fabricgym_exporter": False}
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "start"])

        assert result.exit_code == 1
        assert "1 started" in result.stdout
        assert "1 failed" in result.stdout

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_stop_all_tunnels(self, mock_manager_class):
        """Test stopping all port forwards."""
        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager.stop_all.return_value = 2
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "stop"])

        assert result.exit_code == 0
        assert "Stopped 2 tunnel(s)" in result.stdout

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_status_shows_tunnels(self, mock_manager_class):
        """Test status display of port forwards."""
        mock_tunnel = Mock()
        mock_tunnel.host = "devpod"
        mock_tunnel.service = "prometheus"
        mock_tunnel.local_port = 9090
        mock_tunnel.remote_port = 9090

        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager.status.return_value = [(mock_tunnel, True, "running")]
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "status"])

        assert result.exit_code == 0
        assert "devpod" in result.stdout or "prometheus" in result.stdout

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_status_no_forwards_configured(self, mock_manager_class):
        """Test status when no port forwards are configured."""
        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager.status.return_value = []
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "status"])

        assert result.exit_code == 0
        assert "No port forwards configured" in result.stdout

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_validate_valid_config(self, mock_manager_class):
        """Test validating a valid port forward config."""
        mock_tunnel = Mock()
        mock_tunnel.display = "devpod:9090 -> localhost:9090"

        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager.validate.return_value = (True, [])
        mock_manager.generate_tunnels.return_value = [mock_tunnel]
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "validate"])

        assert result.exit_code == 0
        assert "valid" in result.stdout.lower()

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_validate_invalid_config(self, mock_manager_class):
        """Test validating an invalid port forward config."""
        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager.validate.return_value = (False, ["Port 9090 already in use"])
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "validate"])

        assert result.exit_code == 1
        assert "errors" in result.stdout.lower() or "already in use" in result.stdout

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_restart_tunnels(self, mock_manager_class):
        """Test restarting port forwards."""
        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager.stop_all.return_value = 2
        mock_manager.start_all.return_value = {"prometheus": True, "fabricgym_exporter": True}
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "restart"])

        assert result.exit_code == 0
        assert "Restarted" in result.stdout
        mock_manager.stop_all.assert_called_once()
        mock_manager.start_all.assert_called_once()

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_unknown_action(self, mock_manager_class):
        """Test unknown port-forward action."""
        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "invalid"])

        assert result.exit_code == 1
        assert "Unknown action" in result.stdout

    @patch.dict("os.environ", {"DEVPOD_WORKSPACE_ID": "test-devpod"})
    def test_rejects_start_inside_devpod(self):
        """Test that start is rejected inside a devpod."""
        result = runner.invoke(telemetry_app, ["port-forward", "start"])

        assert result.exit_code == 1
        assert "devpod" in result.stdout.lower()

    @patch.dict("os.environ", {"DEVPOD_WORKSPACE_ID": "test-devpod"})
    def test_rejects_stop_inside_devpod(self):
        """Test that stop is also rejected inside a devpod."""
        result = runner.invoke(telemetry_app, ["port-forward", "stop"])

        assert result.exit_code == 1
        assert "devpod" in result.stdout.lower()

    @patch.dict("os.environ", {"DEVPOD_WORKSPACE_ID": "test-devpod"})
    def test_rejects_restart_inside_devpod(self):
        """Test that restart is also rejected inside a devpod."""
        result = runner.invoke(telemetry_app, ["port-forward", "restart"])

        assert result.exit_code == 1
        assert "devpod" in result.stdout.lower()

    @patch.dict("os.environ", {"DEVPOD_WORKSPACE_ID": "test-devpod"})
    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_status_allowed_inside_devpod(self, mock_manager_class):
        """Test that status is allowed inside a devpod (read-only action)."""
        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager.status.return_value = []
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "status"])

        assert result.exit_code == 0

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_devpod_auto_add_redirects_to_status(self, mock_manager_class):
        """Test that check_devpod_auto_add=True redirects action to status."""
        mock_tunnel = Mock()
        mock_tunnel.host = "devpod"
        mock_tunnel.service = "prometheus"
        mock_tunnel.local_port = 9090
        mock_tunnel.remote_port = 9090

        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = True
        mock_manager.status.return_value = [(mock_tunnel, True, "running")]
        mock_manager_class.return_value = mock_manager

        # Even though we pass "start", the devpod auto-add should redirect to status
        result = runner.invoke(telemetry_app, ["port-forward", "start"])

        assert result.exit_code == 0
        # start_all should NOT be called because action was redirected to status
        mock_manager.start_all.assert_not_called()

    @patch("fabricgym._infrastructure.telemetry.port_forward.PortForwardManager")
    def test_validate_port_conflict_suggests_offset(self, mock_manager_class):
        """Test that validation suggests offset for port conflicts."""
        mock_manager = Mock()
        mock_manager.check_devpod_auto_add.return_value = False
        mock_manager.validate.return_value = (False, ["Port 9090 already in use"])
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(telemetry_app, ["port-forward", "validate"])

        assert result.exit_code == 1
        assert "offset" in result.stdout.lower()


class TestTelemetryAppStructure:
    """Test telemetry app structure."""

    def test_telemetry_app_has_commands(self):
        """Test that telemetry app has registered commands."""
        result = runner.invoke(telemetry_app, ["--help"])

        assert result.exit_code == 0
        assert "start" in result.stdout or "stop" in result.stdout
        assert "status" in result.stdout
        assert "export" in result.stdout
        assert "port-forward" in result.stdout
