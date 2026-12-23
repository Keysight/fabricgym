"""Tests for TimeseriesExporter."""

from unittest.mock import MagicMock, Mock, patch

import pytest

from fabricgym._infrastructure.telemetry.exporter import (
    GNMIC_METRICS,
    WATERMARK_PUBLISH_MARGIN_MS,
    ExportError,
    ExportResult,
    TimeseriesExporter,
    _extract_node,
    export_metrics,
)
from fabricgym._infrastructure.telemetry.prometheus import (
    RUN_WINDOW_BUFFER_MS,
    InstantResult,
    PrometheusError,
    RangeResult,
)


class TestExportResult:
    """Tests for ExportResult model."""

    def test_export_result_creation(self, tmp_path):
        """Test ExportResult can be created."""
        result = ExportResult(
            output_path=tmp_path / "test.parquet",
            rows_exported=1000,
            metrics_exported=5,
            file_size_bytes=1024,
            duration_seconds=1.5,
        )

        assert result.rows_exported == 1000
        assert result.metrics_exported == 5
        assert result.file_size_bytes == 1024
        assert result.duration_seconds == 1.5


class TestTimeseriesExporter:
    """Tests for TimeseriesExporter."""

    def test_exporter_default_config(self):
        """Test exporter with default config."""
        exporter = TimeseriesExporter()
        assert exporter.step == "1s"

    def test_exporter_custom_config(self):
        """Test exporter with custom config."""
        exporter = TimeseriesExporter(prometheus_url="http://custom:9090", step="15s")
        assert exporter.client.url == "http://custom:9090"
        assert exporter.step == "15s"

    @patch("fabricgym._infrastructure.telemetry.exporter.get_run_timerange")
    def test_export_experiment_success(self, mock_timerange, tmp_path):
        """End-to-end export through the streaming writer."""
        pytest.importorskip("pandas")
        pytest.importorskip("pyarrow")
        mock_timerange.return_value = (1700000000000, 1700000600000, 1700000300000)

        output_path = tmp_path / "timeseries.parquet"

        # Mock Prometheus client: one series per metric, one point each.
        with patch.object(TimeseriesExporter, "__init__", lambda x, **kwargs: None):
            exporter = TimeseriesExporter.__new__(TimeseriesExporter)
            exporter.step = "1s"
            exporter.watermark_poll_interval_s = 60.0
            exporter.client = MagicMock()
            exporter.client.query_range.return_value = [
                RangeResult(metric={"__name__": "metric1"}, values=[(1700000000.0, "100")])
            ]

            result = exporter.export_experiment(
                output_path=output_path, metrics=["metric1", "metric2"]
            )

        # Two metrics queried, each returning the mocked single-point series.
        assert result.rows_exported == 2
        assert result.metrics_exported == 2
        assert result.output_path == output_path
        assert output_path.exists()

    @patch("fabricgym._infrastructure.telemetry.exporter.get_run_timerange")
    def test_export_experiment_no_timerange(self, mock_timerange):
        """Test export fails when timerange unavailable."""
        mock_timerange.side_effect = ValueError("No runs found")

        exporter = TimeseriesExporter()

        with pytest.raises(ExportError, match="Failed to get time range"):
            exporter.export_experiment(metrics=["m"])


class TestExportToParquet:
    """Tests for the streaming parquet writer."""

    def test_export_creates_parquet(self, tmp_path):
        """Test parquet file is created."""
        pytest.importorskip("pandas")
        pytest.importorskip("pyarrow")

        exporter = TimeseriesExporter()

        metrics_data = [
            (
                "test_metric",
                [
                    RangeResult(
                        metric={"__name__": "test_metric", "node": "host1", "interface": "eth0"},
                        values=[
                            (1700000000.0, "100"),
                            (1700000001.0, "200"),
                        ],
                    )
                ],
            )
        ]

        output_path = tmp_path / "test.parquet"
        rows, _metrics = exporter._stream_to_parquet(metrics_data, output_path)

        assert output_path.exists()
        assert rows == 2

    def test_iface_metrics_drop_bogus_priority_and_dedupe(self, tmp_path):
        """gnmic batches a port-OID's whole COUNTERS hash into one event with a
        single shared tag map, so the `priority` extracted for PFC counters
        bleeds onto interface octet counters — fanning each octet series across
        priority 0-7 with identical values (verified on run 2026-06-09T13-10-06:
        1818 iface series vs 258, 8 duplicate rows per timestamp). The exporter
        must scope `priority` to the PFC metrics that legitimately carry it, so
        iface counters collapse back to one clean series."""
        pd = pytest.importorskip("pandas")
        pytest.importorskip("pyarrow")
        exporter = TimeseriesExporter()

        # Same octet value reported under priority 0..7 at each timestamp (the
        # fanout), plus the legitimate per-priority PFC counters.
        octet_results = [
            RangeResult(
                metric={
                    "__name__": "fabricgym_iface_out_octets",
                    "source": "leaf1",
                    "interface": "Ethernet8",
                    "priority": str(p),
                },
                values=[(1700000000.0, "5000"), (1700000001.0, "5000")],
            )
            for p in range(8)
        ]
        pfc_results = [
            RangeResult(
                metric={
                    "__name__": "fabricgym_pfc_out_priority_pkts",
                    "source": "leaf1",
                    "interface": "Ethernet8",
                    "priority": str(p),
                },
                values=[(1700000000.0, str(10 * p))],
            )
            for p in range(8)
        ]
        metrics_data = [
            ("fabricgym_iface_out_octets", octet_results),
            ("fabricgym_pfc_out_priority_pkts", pfc_results),
        ]
        output_path = tmp_path / "t.parquet"
        exporter._stream_to_parquet(metrics_data, output_path)
        df = pd.read_parquet(output_path)

        iface = df[df.metric == "fabricgym_iface_out_octets"]
        assert set(iface.priority.unique()) == {""}, (
            f"iface counters must not carry a priority label; got {set(iface.priority.unique())}"
        )
        assert len(iface) == 2, (
            f"the 8 priority-fanned duplicates must collapse to 1 series "
            f"(2 timestamps); got {len(iface)} rows"
        )

        # PFC counters keep their real per-priority dimension intact.
        pfc = df[df.metric == "fabricgym_pfc_out_priority_pkts"]
        assert set(pfc.priority.unique()) == {str(p) for p in range(8)}
        assert len(pfc) == 8

    def test_export_empty_data_raises(self, tmp_path):
        """Test empty data raises error."""
        pytest.importorskip("pandas")

        exporter = TimeseriesExporter()
        output_path = tmp_path / "test.parquet"

        with pytest.raises(ExportError, match="No metrics data"):
            exporter._stream_to_parquet([], output_path)

    def test_export_parquet_columns(self, tmp_path):
        """Test parquet has correct columns."""
        pd = pytest.importorskip("pandas")
        pytest.importorskip("pyarrow")

        exporter = TimeseriesExporter()

        metrics_data = [
            (
                "cpu_usage",
                [
                    RangeResult(
                        metric={"__name__": "cpu_usage", "node": "host1", "interface": "eth0"},
                        values=[(1700000000.0, "50.5")],
                    )
                ],
            )
        ]

        output_path = tmp_path / "test.parquet"
        exporter._stream_to_parquet(metrics_data, output_path)

        df = pd.read_parquet(output_path)

        assert set(df.columns) == {
            "metric",
            "timestamp",
            "value",
            "node",
            "interface",
            "qdisc",
            "priority",
            "queue",
        }
        assert df["metric"].iloc[0] == "cpu_usage"
        assert df["node"].iloc[0] == "host1"
        assert df["interface"].iloc[0] == "eth0"
        assert df["value"].iloc[0] == 50.5
        # No PFC label on this metric → priority is the empty-string sentinel.
        assert df["priority"].iloc[0] == ""
        assert df["queue"].iloc[0] == ""

    def test_export_pfc_priority_label_preserved(self, tmp_path):
        """SONiC per-priority PFC counters carry a `priority` label (0–7)
        in Prometheus. Without preserving it the exporter collapses all 8
        priorities into rows with identical (metric, node, interface)
        keys and the downstream parquet can't tell which traffic class
        was paused — defeating the purpose of per-priority counters."""
        pd = pytest.importorskip("pandas")
        pytest.importorskip("pyarrow")

        exporter = TimeseriesExporter()
        metrics_data = [
            (
                "fabricgym_pfc_in_priority_pkts",
                [
                    RangeResult(
                        metric={
                            "__name__": "fabricgym_pfc_in_priority_pkts",
                            "source": "switch1",
                            "interface": "Ethernet0",
                            "priority": str(p),
                        },
                        values=[(1700000000.0 + p, str(100 + p))],
                    )
                    for p in range(8)
                ],
            )
        ]

        output_path = tmp_path / "pfc.parquet"
        exporter._stream_to_parquet(metrics_data, output_path)
        df = pd.read_parquet(output_path)

        # Each priority retained as its own row, distinct from the others.
        assert sorted(df["priority"].unique()) == [str(p) for p in range(8)]
        # And the (interface, priority) pair uniquely identifies a series —
        # no per-timestamp collisions.
        assert (df.groupby(["node", "interface", "priority"])["value"].count() == 1).all()

    def test_export_queue_label_preserved(self, tmp_path):
        """SONiC per-queue SAI counters carry a `queue` label (0..N) in
        Prometheus. Same collapse risk as PFC `priority`: without preserving
        it, all queues on an interface merge into rows with identical
        (metric, node, interface) keys and Section 4.3 can't tell queue 0
        from queue 7."""
        pd = pytest.importorskip("pandas")
        pytest.importorskip("pyarrow")

        exporter = TimeseriesExporter()
        metrics_data = [
            (
                "fabricgym_queue_shared_watermark_bytes",
                [
                    RangeResult(
                        metric={
                            "__name__": "fabricgym_queue_shared_watermark_bytes",
                            "source": "switch1",
                            "interface": "Ethernet0",
                            "queue": str(q),
                        },
                        values=[(1700000000.0 + q, str(100 + q))],
                    )
                    for q in range(8)
                ],
            )
        ]

        output_path = tmp_path / "queue.parquet"
        exporter._stream_to_parquet(metrics_data, output_path)
        df = pd.read_parquet(output_path)

        assert sorted(df["queue"].unique()) == [str(q) for q in range(8)]
        assert (df.groupby(["node", "interface", "queue"])["value"].count() == 1).all()

    def test_export_port_name_labels(self, tmp_path):
        """Port-style labels: port_name is the node, front_panel_port the interface."""
        pd = pytest.importorskip("pandas")
        pytest.importorskip("pyarrow")

        exporter = TimeseriesExporter()

        metrics_data = [
            (
                "port_bytes_received_all_total",
                [
                    RangeResult(
                        metric={
                            "__name__": "port_bytes_received_all_total",
                            "port_name": "port1",
                            "front_panel_port": "1/1",
                        },
                        values=[(1700000000.0, "1000000")],
                    )
                ],
            )
        ]

        output_path = tmp_path / "test.parquet"
        exporter._stream_to_parquet(metrics_data, output_path)

        df = pd.read_parquet(output_path)

        assert df["node"].iloc[0] == "port1"
        assert df["interface"].iloc[0] == "1/1"


class TestExtractNode:
    """Tests for the node-extraction fallback chain.

    For gnmic subscribe-mode metrics, `target` is the gNMI prefix.target
    (e.g. "COUNTERS_DB" or "OC-YANG"), not the device name. The fallback
    must skip these literals and read `source` instead, which after the
    gnmic strip-source-suffix processor carries the canonical switch
    name. See docs/site/contributing/design/telemetry.md#pfc-attribution-invariants, Defect 2.
    """

    def test_falls_back_to_source_when_target_is_counters_db(self):
        """PFC-style labels: target is the gNMI prefix.target literal
        COUNTERS_DB; node should fall through to source."""
        labels = {
            "target": "COUNTERS_DB",
            "source": "leaf1",
            "interface": "Ethernet0",
        }
        assert _extract_node(labels) == "leaf1"

    def test_falls_back_to_source_when_target_is_oc_yang(self):
        """OC-YANG-style labels: same situation, different prefix."""
        labels = {
            "target": "OC-YANG",
            "source": "spine2",
            "interface": "Ethernet124",
        }
        assert _extract_node(labels) == "spine2"

    def test_uses_node_when_present(self):
        """Backward compat: when `node` is present, use it."""
        labels = {"node": "myhost", "target": "COUNTERS_DB", "source": "leaf1"}
        assert _extract_node(labels) == "myhost"

    def test_uses_target_when_real_device_name(self):
        """Backward compat: when `target` is a real device name (legacy
        polling mode emits target=<switch>), keep using it."""
        labels = {"target": "leaf1", "interface": "Ethernet0"}
        assert _extract_node(labels) == "leaf1"

    def test_falls_back_to_port_name_when_nothing_else(self):
        """Port-style labels: port_name is the last-resort."""
        labels = {"port_name": "port1"}
        assert _extract_node(labels) == "port1"

    def test_returns_empty_when_nothing_resolves(self):
        """No label set; returns empty string."""
        assert _extract_node({}) == ""

    def test_skips_state_db_target(self):
        """STATE_DB is also a gNMI prefix.target literal, not a device name."""
        labels = {"target": "STATE_DB", "source": "leaf4"}
        assert _extract_node(labels) == "leaf4"

    def test_skips_config_db_target(self):
        """CONFIG_DB is also a gNMI prefix.target literal."""
        labels = {"target": "CONFIG_DB", "source": "spine1"}
        assert _extract_node(labels) == "spine1"


class TestExportMetricsFunction:
    """Tests for export_metrics convenience function."""

    @patch("fabricgym._infrastructure.telemetry.exporter.TimeseriesExporter")
    def test_export_metrics_calls_exporter(self, mock_exporter_class, tmp_path):
        """Test export_metrics creates and uses exporter."""
        mock_exporter = MagicMock()
        mock_exporter.export_experiment.return_value = ExportResult(
            output_path=tmp_path / "test.parquet",
            rows_exported=100,
            metrics_exported=5,
            file_size_bytes=1024,
            duration_seconds=1.0,
        )
        mock_exporter_class.return_value = mock_exporter

        result = export_metrics(["m"], prometheus_url="http://custom:9090")

        mock_exporter_class.assert_called_once_with(prometheus_url="http://custom:9090", step="1s")
        mock_exporter.export_experiment.assert_called_once_with(
            run_path=None, output_path=None, metrics=["m"]
        )
        assert result.rows_exported == 100


class TestExporterErrorHandling:
    """Test error handling paths in TimeseriesExporter."""

    @patch("fabricgym._infrastructure.telemetry.exporter.get_run_timerange")
    def test_export_raises_when_timerange_fails(self, mock_timerange):
        """Test ExportError when get_run_timerange raises ValueError."""
        # Mock get_run_timerange to raise ValueError
        mock_timerange.side_effect = ValueError("Cannot parse manifest timestamps")

        exporter = TimeseriesExporter()

        with pytest.raises(ExportError) as exc_info:
            exporter.export_experiment(metrics=["m"])

        assert "Failed to get time range" in str(exc_info.value)
        assert "Cannot parse manifest" in str(exc_info.value)

    @patch("fabricgym._infrastructure.telemetry.exporter.get_run_timerange")
    @patch("fabricgym._results.ResultManager")
    def test_export_raises_when_no_run_found_and_no_output_path(
        self, mock_manager_class, mock_timerange
    ):
        """Test ExportError when run not found and output_path not provided."""
        # Mock timerange to succeed
        mock_timerange.return_value = (1700000000000, 1700001000000, "/fake/path")

        # Mock ResultManager to return no run
        mock_manager = Mock()
        mock_manager.get_latest_run.return_value = None
        mock_manager_class.return_value = mock_manager

        exporter = TimeseriesExporter()

        # Call without output_path or run_path (forces ResultManager lookup)
        with pytest.raises(ExportError) as exc_info:
            exporter.export_experiment(metrics=["m"])

        assert "No run found" in str(exc_info.value)

    @patch("fabricgym._infrastructure.telemetry.exporter.get_run_timerange")
    def test_export_raises_when_all_prometheus_queries_fail(self, mock_timerange, tmp_path):
        """Test ExportError when no metrics can be retrieved from Prometheus."""
        # Mock timerange
        mock_timerange.return_value = (1700000000000, 1700001000000, str(tmp_path))

        exporter = TimeseriesExporter()

        # Mock PrometheusClient to always fail
        with patch.object(
            exporter.client, "query_range", side_effect=PrometheusError("Connection refused")
        ):
            with pytest.raises(ExportError) as exc_info:
                exporter.export_experiment(
                    output_path=tmp_path / "test.parquet",
                    metrics=["test_metric"],  # Single metric that will fail
                )

            assert "No metrics data retrieved from Prometheus" in str(exc_info.value)

    @patch("fabricgym._infrastructure.telemetry.exporter.get_run_timerange")
    def test_export_continues_on_individual_metric_failure(self, mock_timerange, tmp_path):
        """Test that export continues when individual metric queries fail."""
        # Mock timerange
        mock_timerange.return_value = (1700000000000, 1700001000000, str(tmp_path))

        exporter = TimeseriesExporter()

        # Mock PrometheusClient: first metric fails, second succeeds
        def query_side_effect(metric, **kwargs):
            if metric == "failing_metric":
                raise PrometheusError("Query failed")
            else:
                return [
                    RangeResult(
                        metric={"__name__": metric, "node": "test"}, values=[(1700000000.0, "100")]
                    )
                ]

        with patch.object(exporter.client, "query_range", side_effect=query_side_effect):
            # Should succeed with the working metric, skip the failing one
            result = exporter.export_experiment(
                output_path=tmp_path / "test.parquet",
                metrics=["failing_metric", "working_metric"],
            )

            # Should have exported data from working_metric
            assert result.metrics_exported == 1
            assert result.rows_exported > 0

    @patch("fabricgym._infrastructure.telemetry.exporter.get_run_timerange")
    def test_export_raises_on_parquet_write_failure(self, mock_timerange, tmp_path):
        """Test ExportError when Parquet file cannot be written."""
        # Mock timerange
        mock_timerange.return_value = (1700000000000, 1700001000000, str(tmp_path))

        exporter = TimeseriesExporter()

        # Mock Prometheus to return valid data
        with patch.object(
            exporter.client,
            "query_range",
            return_value=[
                RangeResult(
                    metric={"__name__": "test_metric", "node": "host1"},
                    values=[(1700000000.0, "100")],
                )
            ],
        ):
            # Mock the streaming writer to fail
            with patch.object(
                exporter, "_stream_to_parquet", side_effect=Exception("Permission denied")
            ):
                with pytest.raises(ExportError) as exc_info:
                    exporter.export_experiment(
                        output_path=tmp_path / "test.parquet", metrics=["test_metric"]
                    )

                assert "Failed to write Parquet" in str(exc_info.value)
                assert "Permission denied" in str(exc_info.value)


class TestWatermarkWindow:
    """The watermark counters are reset on read: each sample is the peak of the
    poll interval before it, so the interval covering the workload's end is
    published up to one interval after the end. The export must reach it."""

    WORKLOAD_START_MS = 1_700_000_000_000
    WORKLOAD_END_MS = 1_700_000_100_000
    WATERMARK = "fabricgym_queue_watermark_bytes"
    OTHER = "fabricgym_iface_in_octets"

    @pytest.fixture
    def timerange(self):
        with patch("fabricgym._infrastructure.telemetry.exporter.get_run_timerange") as m:
            m.return_value = (
                self.WORKLOAD_START_MS - RUN_WINDOW_BUFFER_MS,
                self.WORKLOAD_END_MS + RUN_WINDOW_BUFFER_MS,
                self.WORKLOAD_START_MS,
            )
            yield m

    @staticmethod
    def _exporter(interval_s: float) -> TimeseriesExporter:
        exporter = TimeseriesExporter(watermark_poll_interval_s=interval_s)
        exporter.client = MagicMock()
        exporter.client.query_range.side_effect = lambda metric, **kw: [
            RangeResult(metric={"__name__": metric}, values=[(1700000000.0, "1")])
        ]
        return exporter

    @staticmethod
    def _end_ms_by_metric(exporter: TimeseriesExporter) -> dict[str, int]:
        query_range: MagicMock = exporter.client.query_range  # type: ignore[assignment]
        return {c.args[0]: c.kwargs["end_ms"] for c in query_range.call_args_list}

    def _export(self, exporter, tmp_path, now_ms, metrics=None):
        sleep = Mock()
        with (
            patch("fabricgym._infrastructure.telemetry.exporter._now_ms", return_value=now_ms),
            patch("fabricgym._infrastructure.telemetry.exporter._sleep", sleep),
        ):
            exporter.export_experiment(
                output_path=tmp_path / "t.parquet", metrics=metrics or [self.WATERMARK, self.OTHER]
            )
        return sleep

    def test_interval_defaults_to_the_sonic_watermark_flex_counter_default(self):
        from fabricgym._config.settings import TelemetrySettings

        assert TelemetrySettings().watermark_poll_interval_s == 60.0
        with pytest.raises(ValueError):
            TelemetrySettings(watermark_poll_interval_s=-1)

    def test_watermark_metrics_are_queried_one_interval_past_the_workload_end(
        self, timerange, tmp_path
    ):
        exporter = self._exporter(60)
        sleep = self._export(exporter, tmp_path, now_ms=self.WORKLOAD_END_MS + 3_600_000)

        ends = self._end_ms_by_metric(exporter)
        assert ends[self.WATERMARK] == self.WORKLOAD_END_MS + 60_000 + WATERMARK_PUBLISH_MARGIN_MS
        assert ends[self.OTHER] == self.WORKLOAD_END_MS + RUN_WINDOW_BUFFER_MS
        sleep.assert_not_called()  # a later export finds the window already published
        exporter.client.query_instant.assert_not_called()

    def test_waits_for_the_final_window_when_a_switch_reports_a_watermark(
        self, timerange, tmp_path
    ):
        exporter = self._exporter(60)
        exporter.client.query_instant.return_value = [
            InstantResult(metric={"__name__": self.WATERMARK}, value=(1.0, "1"))
        ]
        sleep = self._export(exporter, tmp_path, now_ms=self.WORKLOAD_END_MS + 2_000)

        sleep.assert_called_once_with((60_000 + WATERMARK_PUBLISH_MARGIN_MS - 2_000) / 1000)
        # The probe looks for the watermark series as of the workload's end.
        query = exporter.client.query_instant.call_args
        assert self.WATERMARK in query.args[0]
        assert query.kwargs["time_ms"] == self.WORKLOAD_END_MS

    def test_no_wait_when_no_switch_reports_a_watermark(self, timerange, tmp_path):
        exporter = self._exporter(60)
        exporter.client.query_instant.return_value = []
        sleep = self._export(exporter, tmp_path, now_ms=self.WORKLOAD_END_MS + 2_000)

        sleep.assert_not_called()
        exporter.client.query_instant.assert_called_once()

    def test_no_wait_or_probe_when_the_export_has_no_watermark_metric(self, timerange, tmp_path):
        exporter = self._exporter(60)
        sleep = self._export(
            exporter, tmp_path, now_ms=self.WORKLOAD_END_MS + 2_000, metrics=[self.OTHER]
        )

        sleep.assert_not_called()
        exporter.client.query_instant.assert_not_called()

    def test_zero_interval_turns_the_extension_and_the_wait_off(self, timerange, tmp_path):
        exporter = self._exporter(0)
        sleep = self._export(exporter, tmp_path, now_ms=self.WORKLOAD_END_MS + 2_000)

        sleep.assert_not_called()
        exporter.client.query_instant.assert_not_called()
        assert self._end_ms_by_metric(exporter)[self.WATERMARK] == (
            self.WORKLOAD_END_MS + RUN_WINDOW_BUFFER_MS
        )

    def test_a_failed_probe_fails_the_export(self, timerange, tmp_path):
        exporter = self._exporter(60)
        exporter.client.query_instant.side_effect = PrometheusError("Connection refused")

        with pytest.raises(ExportError, match="watermark"):
            self._export(exporter, tmp_path, now_ms=self.WORKLOAD_END_MS + 2_000)

    def test_interval_comes_from_settings_when_not_given(self):
        from fabricgym._config.settings import get_settings

        assert TimeseriesExporter().watermark_poll_interval_s == (
            get_settings().telemetry.watermark_poll_interval_s
        )


def test_gnmic_metrics_are_built_from_core_vocabulary():
    """The exported catalog is today's, with every fabricgym_* name taken from
    core's METRIC_NAMES (Task 16 rebuilt it from the vocabulary)."""
    from fabricgym.telemetry import METRIC_NAMES

    today = {
        *(
            f"gnmi_interface_{d}_{c}"
            for d in ("in", "out")
            for c in (
                "octets",
                "pkts",
                "unicast_pkts",
                "broadcast_pkts",
                "multicast_pkts",
                "discards",
                "errors",
            )
        ),
        *(
            f"fabricgym_iface_{d}_{c}"
            for d in ("in", "out")
            for c in (
                "octets",
                "unicast_pkts",
                "broadcast_pkts",
                "multicast_pkts",
                "discards",
                "errors",
                "mac_pause_frames",
            )
        ),
        "fabricgym_pfc_in_priority_pkts",
        "fabricgym_pfc_out_priority_pkts",
        "qos_interfaces_interface_output_queues_queue_state_transmit_pkts",
        "qos_interfaces_interface_output_queues_queue_state_transmit_octets",
        "qos_interfaces_interface_output_queues_queue_state_dropped_pkts",
        "fabricgym_queue_shared_watermark_bytes",
        "fabricgym_queue_watermark_bytes",
        "fabricgym_queue_current_occupancy_bytes",
        "fabricgym_queue_out_bytes",
        "fabricgym_queue_out_pkts",
        "fabricgym_queue_dropped_bytes",
        "fabricgym_queue_dropped_pkts",
        "fabricgym_queue_ecn_marked_bytes",
        "fabricgym_queue_ecn_marked_pkts",
        "gnmic_target_state",
    }
    assert len(GNMIC_METRICS) == len(set(GNMIC_METRICS)) == len(today)
    assert set(GNMIC_METRICS) == today
    assert {m for m in GNMIC_METRICS if m.startswith("fabricgym_")} == set(METRIC_NAMES)
