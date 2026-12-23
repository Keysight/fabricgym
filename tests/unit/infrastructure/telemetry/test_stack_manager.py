"""Unit tests for TelemetryStackManager."""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from fabricgym._infrastructure.telemetry import (
    POLLING_SCRAPE_INTERVAL_S,
    ScrapeConfigNotLoaded,
    TelemetryError,
    TelemetryStackManager,
    verification,
)


@pytest.fixture(autouse=True)
def _in_tmp_dir(tmp_path, monkeypatch):
    """These tests build managers on relative paths such as Path("telemetry");
    ensure_running now creates the scrape directory, which must not land in the
    repository the suite runs from."""
    monkeypatch.chdir(tmp_path)


class TestTelemetryStackManager:
    """Test TelemetryStackManager."""

    @patch("fabricgym._infrastructure.telemetry.get_settings")
    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_ensure_running_starts_when_not_running(self, mock_compose_class, mock_get_settings):
        """Test ensure_running starts stack when not running."""
        mock_get_settings.return_value.telemetry.get_port_env.return_value = {}

        mock_compose = Mock()
        mock_compose.is_running.return_value = False
        mock_compose_class.return_value = mock_compose

        manager = TelemetryStackManager(Path("telemetry"))
        started = manager.ensure_running()

        assert started is True
        mock_compose.up.assert_called_once_with(env={})
        mock_compose.down.assert_not_called()

    @patch("fabricgym._infrastructure.telemetry.get_settings")
    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_ensure_running_skips_when_already_running(self, mock_compose_class, mock_get_settings):
        """Test ensure_running does nothing when already running."""
        mock_get_settings.return_value.telemetry.get_port_env.return_value = {}

        mock_compose = Mock()
        mock_compose.is_running.return_value = True
        mock_compose_class.return_value = mock_compose

        manager = TelemetryStackManager(Path("telemetry"))
        started = manager.ensure_running()

        assert started is False
        mock_compose.up.assert_not_called()
        mock_compose.down.assert_not_called()

    @patch("fabricgym._infrastructure.telemetry.get_settings")
    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_ensure_running_restarts_with_fresh_start(self, mock_compose_class, mock_get_settings):
        """Test ensure_running restarts stack when fresh_start=True."""
        mock_get_settings.return_value.telemetry.get_port_env.return_value = {}

        mock_compose = Mock()
        mock_compose.is_running.return_value = True  # Already running
        mock_compose_class.return_value = mock_compose

        manager = TelemetryStackManager(Path("telemetry"))
        started = manager.ensure_running(fresh_start=True)

        assert started is True
        mock_compose.down.assert_called_once()
        mock_compose.up.assert_called_once_with(env={})

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_is_running_returns_false_on_error(self, mock_compose_class):
        """Test is_running returns False when compose check fails."""
        mock_compose = Mock()
        mock_compose.is_running.side_effect = TelemetryError("Connection failed")
        mock_compose_class.return_value = mock_compose

        manager = TelemetryStackManager(Path("telemetry"))
        result = manager.is_running()

        assert result is False

    def test_is_running_returns_false_on_value_error(self):
        """Test is_running returns False when compose file not found."""
        # Create manager with non-existent directory
        manager = TelemetryStackManager(Path("/nonexistent"))
        result = manager.is_running()

        # Should return False when compose file doesn't exist
        assert result is False

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_get_status_returns_empty_on_error(self, mock_compose_class):
        """Test get_status returns empty list on error."""
        mock_compose = Mock()
        mock_compose.ps.side_effect = TelemetryError("Connection failed")
        mock_compose_class.return_value = mock_compose

        manager = TelemetryStackManager(Path("telemetry"))
        status = manager.get_status()

        assert status == []

    @patch("fabricgym._infrastructure.telemetry.get_settings")
    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_ensure_running_handles_down_failure_gracefully(
        self, mock_compose_class, mock_get_settings
    ):
        """Test ensure_running handles down() failure during fresh_start."""
        mock_get_settings.return_value.telemetry.get_port_env.return_value = {}

        mock_compose = Mock()
        mock_compose.down.side_effect = TelemetryError("Already stopped")
        mock_compose_class.return_value = mock_compose

        manager = TelemetryStackManager(Path("telemetry"))
        started = manager.ensure_running(fresh_start=True)

        # Should still try to start after down() fails
        assert started is True
        mock_compose.down.assert_called_once()
        mock_compose.up.assert_called_once_with(env={})


class TestDiagnoseTelemetry:
    """When the gnmi source's nodes have no fresh data, its diagnosis says
    *why* — specifically: "no data at all" vs. "data flowing but
    under unexpected names" (rename-pipeline mismatch on a different
    SONiC build). The diagnostic queries Prometheus for any series with
    gnmic's signature labels and reports back."""

    @patch("fabricgym._infrastructure.telemetry.get_settings")
    @patch("fabricgym._infrastructure.telemetry.prometheus.PrometheusClient")
    def test_reports_no_raw_series_when_prometheus_empty(self, mock_client_cls, mock_get_settings):
        mock_get_settings.return_value.telemetry.prometheus_url = "http://localhost:9090"
        mock_client = Mock()
        mock_client.query_instant.return_value = []
        mock_client_cls.return_value = mock_client

        out = verification.diagnose_telemetry("http://localhost:9090")

        assert "no" in out.lower() and "series" in out.lower()

    @patch("fabricgym._infrastructure.telemetry.get_settings")
    @patch("fabricgym._infrastructure.telemetry.prometheus.PrometheusClient")
    def test_reports_raw_flow_and_sample_names_when_pipeline_mismatched(
        self, mock_client_cls, mock_get_settings
    ):
        """Most useful failure mode: gnmic IS publishing series but under
        names the preflight regex doesn't accept. The diagnostic should
        surface the count + a few sample metric names so the operator can
        tell whether the rename pipeline is misconfigured for this switch."""
        mock_get_settings.return_value.telemetry.prometheus_url = "http://localhost:9090"
        mock_client = Mock()

        def fake_query(query):
            if "count" in query and "__name__" not in query:
                # Total raw-series count.
                return [Mock(value=(0, "1234"))]
            # Sample metric names — return a few InstantResults with __name__ labels.
            return [
                Mock(
                    metric={
                        "__name__": "openconfig_interfaces_interfaces_interface_state_counters_in_octets"
                    },
                    value=(0, "1"),
                ),
                Mock(
                    metric={"__name__": "COUNTERS_oid_0x100000_SAI_PORT_STAT_IN_OCTETS"},
                    value=(0, "1"),
                ),
            ]

        mock_client.query_instant.side_effect = fake_query
        mock_client_cls.return_value = mock_client

        out = verification.diagnose_telemetry("http://localhost:9090")

        # Must mention the count and at least one sample name.
        assert "1234" in out
        assert "openconfig_interfaces" in out or "COUNTERS_oid_" in out
        # Must hint at the actionable cause.
        assert "rename" in out.lower() or "pipeline" in out.lower()


class TestRecentGnmicLogs:
    """recent_gnmic_logs feeds the gnmi source's diagnosis so the user
    sees the real cause (TLS error, refused connection, etc.) without having
    to run docker logs themselves."""

    @patch("fabricgym._infrastructure.telemetry.verification.subprocess.run")
    def test_returns_docker_log_tail(self, mock_run):
        mock_run.return_value = Mock(
            stdout="",
            stderr="x509: certificate signed by unknown authority\n",
            returncode=0,
        )

        manager = TelemetryStackManager(Path("telemetry"))
        output = verification.recent_gnmic_logs(container_name=manager.collector.name, lines=5)

        assert "unknown authority" in output
        call_args = mock_run.call_args
        assert "docker" in call_args.args[0][0]
        assert "logs" in call_args.args[0]

    @patch("fabricgym._infrastructure.telemetry.verification.subprocess.run")
    def test_returns_helpful_message_when_container_missing(self, mock_run):
        """`docker logs` on a missing container exits 1 and writes the error
        to stderr — surface that text so the user knows the container wasn't
        running rather than seeing a generic 'no logs' placeholder."""
        mock_run.return_value = Mock(
            stdout="",
            stderr="Error response from daemon: No such container: fabricgym-gnmic\n",
            returncode=1,
        )

        manager = TelemetryStackManager(Path("telemetry"))
        output = verification.recent_gnmic_logs(container_name=manager.collector.name)

        assert "No such container" in output

    @patch("fabricgym._infrastructure.telemetry.verification.subprocess.run")
    def test_truncates_individual_long_lines(self, mock_run):
        """gnmic logs the entire Prometheus output config (with the full
        event-processors list) as a single ~100KB log entry on one line.
        Even after physical-line trimming, that one source line is huge and
        Rich's terminal-width wrap turns it into hundreds of visual rows in
        the operator's terminal — drowning the actual error. Cap each line."""
        huge_line = "initialized prometheus output: " + ("x" * 50000)
        mock_run.return_value = Mock(
            stdout="",
            stderr=huge_line + "\ntls: x509: certificate signed by unknown authority\n",
            returncode=0,
        )

        manager = TelemetryStackManager(Path("telemetry"))
        output = verification.recent_gnmic_logs(container_name=manager.collector.name, lines=10)

        # No individual line should exceed a reasonable display width.
        for line in output.splitlines():
            assert len(line) <= 500, f"line too long ({len(line)} chars)"
        # The TLS error must still survive the truncation.
        assert "unknown authority" in output

    @patch("fabricgym._infrastructure.telemetry.verification.subprocess.run")
    def test_caps_output_at_requested_physical_lines(self, mock_run):
        """`docker logs --tail N` returns N log entries, not N physical lines.
        gnmic can emit a single entry that contains a few KB of subscription
        request body (one Go-printed struct with embedded newlines). The
        pre-flight error message becomes unreadable if we dump that verbatim.
        Trim to the requested physical-line count after the fetch."""
        huge_entry = "subscription:{...}\n" * 500  # one entry, 500 newlines
        mock_run.return_value = Mock(
            stdout="",
            stderr=huge_entry + "tls: x509: certificate signed by unknown authority\n",
            returncode=0,
        )

        manager = TelemetryStackManager(Path("telemetry"))
        output = verification.recent_gnmic_logs(container_name=manager.collector.name, lines=10)

        assert output.count("\n") <= 10
        # Most recent / relevant content (the TLS error at the tail) must survive.
        assert "unknown authority" in output

    @patch("fabricgym._infrastructure.telemetry.verification.subprocess.run")
    def test_handles_missing_docker_binary(self, mock_run):
        mock_run.side_effect = FileNotFoundError("docker not on PATH")

        manager = TelemetryStackManager(Path("telemetry"))
        output = verification.recent_gnmic_logs(container_name=manager.collector.name)

        # Should not blow up; pre-flight still needs to raise its main error.
        assert isinstance(output, str)
        assert "docker not on PATH" in output


class TestGnmiSourceCredentialStoreForwarding:
    """The gnmi source must forward the credential_store to ``adapter.start``.

    Regression test for the post-review fix: dropping the store between
    ``generate_config`` and ``start`` made every mTLS-configured node fail
    at the resolver inside ``_gnmic_container_mounts``, so the gnmic
    container never launched.
    """

    @patch("fabricgym._infrastructure.telemetry.gnmic.GnmicAdapter")
    def test_the_gnmi_source_forwards_credential_store_to_start(self, mock_adapter_cls):
        from fabricgym._domain.fabric.credentials import CredentialStore

        mock_adapter = Mock()
        mock_adapter_cls.return_value = mock_adapter

        manager = TelemetryStackManager(Path("telemetry"))

        store = CredentialStore({})
        with (
            patch("fabricgym._infrastructure.telemetry.gnmi_source.reload_prometheus"),
            patch("fabricgym._infrastructure.telemetry.gnmi_source.verify_scrape_interval"),
        ):
            [source] = manager.node_sources(["gnmi"], credential_store=store)
            source.start([Mock(name="sw1")], Mock())

        # Both generate_config and start must receive the same store
        gen_kwargs = mock_adapter.generate_config.call_args.kwargs
        assert gen_kwargs.get("credential_store") is store
        start_kwargs = mock_adapter.start.call_args.kwargs
        assert start_kwargs.get("credential_store") is store


class TestTelemetryStackManagerPorts:
    """Test TelemetryStackManager passes port env to compose."""

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    @patch("fabricgym._infrastructure.telemetry.get_settings")
    def test_ensure_running_passes_port_env(self, mock_get_settings, mock_compose_class):
        """Test ensure_running passes port env from settings."""
        mock_settings = Mock()
        mock_settings.telemetry.get_port_env.return_value = {"FABRICGYM_EXPORTER_PORT": "9109"}
        mock_get_settings.return_value = mock_settings

        mock_compose = Mock()
        mock_compose.is_running.return_value = False
        mock_compose_class.return_value = mock_compose

        manager = TelemetryStackManager(Path("telemetry"))
        manager.ensure_running()

        mock_compose.up.assert_called_once_with(env={"FABRICGYM_EXPORTER_PORT": "9109"})

    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    @patch("fabricgym._infrastructure.telemetry.get_settings")
    def test_ensure_running_fresh_start_passes_port_env(
        self, mock_get_settings, mock_compose_class
    ):
        """Test ensure_running with fresh_start passes port env."""
        mock_settings = Mock()
        mock_settings.telemetry.get_port_env.return_value = {"FABRICGYM_EXPORTER_PORT": "9109"}
        mock_get_settings.return_value = mock_settings

        mock_compose = Mock()
        mock_compose_class.return_value = mock_compose

        manager = TelemetryStackManager(Path("telemetry"))
        manager.ensure_running(fresh_start=True)

        mock_compose.up.assert_called_once_with(env={"FABRICGYM_EXPORTER_PORT": "9109"})


class TestReloadPrometheus:
    """The gnmi source reloads the Prometheus it was given."""

    @patch("fabricgym._infrastructure.telemetry.gnmi_source.urllib.request.urlopen")
    @patch("fabricgym._infrastructure.telemetry.gnmi_source.urllib.request.Request")
    def test_reload_posts_to_the_given_url(self, mock_request_cls, mock_urlopen):
        from fabricgym._infrastructure.telemetry.gnmi_source import reload_prometheus

        reload_prometheus("http://localhost:9191")

        mock_request_cls.assert_called_once_with("http://localhost:9191/-/reload", method="POST")


class TestDockerComposeManagerIsRunning:
    """Test DockerComposeManager.is_running() method."""

    @pytest.fixture(autouse=True)
    def _no_other_stacks(self, monkeypatch):
        """The mocked subprocess answers as compose ps; no legacy stack exists."""
        monkeypatch.setattr(
            "fabricgym._infrastructure.telemetry.docker_manager._compose_containers",
            lambda *filters: [],
        )

    def _create_compose_manager(self):
        """Helper to create DockerComposeManager with temp compose file."""
        import tempfile

        from fabricgym._infrastructure.docker_utils import DockerComposeCommand
        from fabricgym._infrastructure.telemetry import DockerComposeManager

        # Create a temp docker-compose.yml
        tmpdir = tempfile.mkdtemp()
        compose_file = Path(tmpdir) / "docker-compose.yml"
        compose_file.write_text("version: '3'\nservices:\n  test: {image: alpine}\n")

        # Mock detect_docker_compose to return modern docker compose
        with patch(
            "fabricgym._infrastructure.telemetry.docker_manager.detect_docker_compose"
        ) as mock_detect:
            mock_detect.return_value = DockerComposeCommand(
                cmd=["docker", "compose"], version="Docker Compose version v2.0.0"
            )
            return DockerComposeManager(Path(tmpdir))

    @patch("fabricgym._infrastructure.telemetry.docker_manager.subprocess.run")
    def test_is_running_true_when_all_services_running(self, mock_run):
        """Test is_running returns True when all services are running."""
        mock_run.return_value = Mock(
            stdout='{"State": "running", "Name": "prometheus"}\n{"State": "running", "Name": "fabricgym_exporter"}\n'
        )

        manager = self._create_compose_manager()
        result = manager.is_running()

        assert result is True

    @patch("fabricgym._infrastructure.telemetry.docker_manager.subprocess.run")
    def test_is_running_false_when_some_services_stopped(self, mock_run):
        """Test is_running returns False when any service is stopped."""
        mock_run.return_value = Mock(
            stdout='{"State": "running", "Name": "prometheus"}\n{"State": "exited", "Name": "fabricgym_exporter"}\n'
        )

        manager = self._create_compose_manager()
        result = manager.is_running()

        assert result is False

    @patch("fabricgym._infrastructure.telemetry.docker_manager.subprocess.run")
    def test_is_running_false_when_no_services(self, mock_run):
        """Test is_running returns False when no services exist."""
        mock_run.return_value = Mock(stdout="")

        manager = self._create_compose_manager()
        result = manager.is_running()

        assert result is False

    @patch("fabricgym._infrastructure.telemetry.docker_manager.subprocess.run")
    def test_is_running_false_on_error(self, mock_run):
        """Test is_running returns False on subprocess error."""
        mock_run.side_effect = Exception("Docker not available")

        manager = self._create_compose_manager()
        result = manager.is_running()

        assert result is False


class TestGnmicScrapeConfig:
    """Starting the gnmi source writes the gnmic scrape job for the collector it started,
    and refuses to carry on if Prometheus did not load it."""

    def _manager(self, tmp_path, *, polling: bool, reported: str | None):
        adapter = Mock()
        adapter.needs_polling.return_value = polling
        client = Mock()
        client.scrape_intervals.return_value = {} if reported is None else {"gnmic": reported}
        return TelemetryStackManager(tmp_path / "telemetry"), adapter, client

    def _ensure(self, manager, adapter, client):
        with (
            patch("fabricgym._infrastructure.telemetry.gnmic.GnmicAdapter", return_value=adapter),
            patch(
                "fabricgym._infrastructure.telemetry.prometheus.PrometheusClient",
                return_value=client,
            ),
            patch("fabricgym._infrastructure.telemetry.get_settings") as settings,
            patch("fabricgym._infrastructure.telemetry.gnmi_source.reload_prometheus") as reload,
            patch("fabricgym._infrastructure.telemetry.gnmi_source._SCRAPE_APPLY_TIMEOUT_S", 0.0),
        ):
            settings.return_value.telemetry.scrape_interval_sec = 1
            settings.return_value.telemetry.prometheus_url = "http://localhost:9090"
            [source] = manager.node_sources(["gnmi"])
            source.start([Mock(name="leaf1")], Mock())
        reload.assert_called_once()

    def _job(self, manager) -> str:
        return str((manager.project_dir / "prometheus" / "scrape.d" / "gnmic.yml").read_text())

    def test_subscribe_gnmic_is_scraped_at_the_configured_interval(self, tmp_path):
        manager, adapter, client = self._manager(tmp_path, polling=False, reported="1s")
        self._ensure(manager, adapter, client)
        job = self._job(manager)
        assert "scrape_interval: 1s" in job and "scrape_timeout: 1s" in job
        assert "host.docker.internal:9116" in job

    def test_the_polling_exporter_keeps_its_slow_interval(self, tmp_path):
        manager, adapter, client = self._manager(
            tmp_path, polling=True, reported=f"{POLLING_SCRAPE_INTERVAL_S}s"
        )
        self._ensure(manager, adapter, client)
        assert f"scrape_interval: {POLLING_SCRAPE_INTERVAL_S}s" in self._job(manager)

    def test_a_prometheus_still_on_another_interval_stops_the_run(self, tmp_path):
        manager, adapter, client = self._manager(tmp_path, polling=False, reported="15s")
        with pytest.raises(ScrapeConfigNotLoaded) as exc_info:
            self._ensure(manager, adapter, client)
        message = str(exc_info.value)
        assert "an interval of 15s" in message and "not 1s" in message
        assert str(manager.project_dir / "prometheus" / "scrape.d" / "gnmic.yml") in message
        assert "fabricgym telemetry stop" in message

    def test_a_prometheus_without_the_gnmic_job_stops_the_run(self, tmp_path):
        manager, adapter, client = self._manager(tmp_path, polling=False, reported=None)
        with pytest.raises(ScrapeConfigNotLoaded, match="no gnmic job"):
            self._ensure(manager, adapter, client)

    def test_a_scrape_config_error_is_a_telemetry_error(self):
        assert issubclass(ScrapeConfigNotLoaded, TelemetryError)

    @patch("fabricgym._infrastructure.telemetry.get_settings")
    @patch("fabricgym._infrastructure.telemetry.DockerComposeManager")
    def test_the_scrape_directory_exists_before_the_stack_starts(
        self, mock_compose_class, mock_get_settings, tmp_path
    ):
        """docker would create a missing bind-mount source itself, owned by root."""
        mock_get_settings.return_value.telemetry.get_port_env.return_value = {}
        scrape_dir = tmp_path / "telemetry" / "prometheus" / "scrape.d"
        seen: list[bool] = []
        compose = Mock()
        compose.is_running.return_value = False
        compose.up.side_effect = lambda env: seen.append(scrape_dir.is_dir())
        mock_compose_class.return_value = compose

        TelemetryStackManager(tmp_path / "telemetry").ensure_running()
        assert seen == [True]


class TestManagedCollectorOwnership:
    """The manager names its collector per installation and stops only its own."""

    def test_the_gnmi_source_starts_the_collector_with_the_run_marker(self, tmp_path):
        adapter = Mock()
        marker = tmp_path / "results" / ".in_progress.r1"
        manager = TelemetryStackManager(tmp_path / "telemetry", run_marker=marker)
        with (
            patch("fabricgym._infrastructure.telemetry.gnmic.GnmicAdapter", return_value=adapter),
            patch("fabricgym._infrastructure.telemetry.get_settings"),
            patch("fabricgym._infrastructure.telemetry.gnmi_source.reload_prometheus"),
            patch("fabricgym._infrastructure.telemetry.gnmi_source.verify_scrape_interval"),
        ):
            [source] = manager.node_sources(["gnmi"])
            source.start([Mock(name="sw1")], Mock())
        collector = adapter.start.call_args.kwargs["collector"]
        assert collector is manager.collector
        assert collector.run_marker == marker
        assert collector.project_dir == tmp_path / "telemetry"

    def test_stop_collector_removes_only_this_installations(self, tmp_path, monkeypatch):
        from fabricgym._config.installation.identity import current_identity, identity_of
        from tests.unit.fake_docker import FakeContainer, FakeDocker

        me = current_identity()
        other = identity_of(tmp_path / "bob" / ".fabricgym", user="bob")
        mine = FakeContainer(f"fabricgym-gnmic-{me.id8}", me.labels(component="gnmi-collector"))
        theirs = FakeContainer(
            f"fabricgym-gnmic-{other.id8}", other.labels(component="gnmi-collector")
        )
        docker = FakeDocker.of([mine, theirs], removable={mine.name}).install(monkeypatch)
        assert TelemetryStackManager(tmp_path / "telemetry").stop_collector() == [mine.name]
        assert docker.removed == [mine.name]

    @patch("fabricgym._infrastructure.telemetry.verification.diagnose_telemetry")
    @patch("fabricgym._infrastructure.telemetry.verification.subprocess.run")
    def test_the_diagnosis_reads_this_installations_collector(self, mock_run, _diagnose, tmp_path):
        from fabricgym._config.installation.identity import current_identity

        mock_run.return_value = Mock(stdout="", stderr="ok\n", returncode=0)
        [source] = TelemetryStackManager(tmp_path / "telemetry").node_sources(["gnmi"])
        source.diagnose(["sw1"])
        assert mock_run.call_args.args[0][-1] == f"fabricgym-gnmic-{current_identity().id8}"
