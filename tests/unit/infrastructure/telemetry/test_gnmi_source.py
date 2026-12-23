"""The gnmi telemetry source, and the managed manager's node sources."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.telemetry_expectations import TelemetryRefused
from fabricgym._infrastructure.telemetry import GNMIC_METRICS, TelemetryStackManager
from fabricgym._infrastructure.telemetry.gnmi_source import GnmiSource
from fabricgym._infrastructure.telemetry.verification import DATA_SERIES_REGEX
from tests.unit.infrastructure.telemetry.helpers import make_node

SOURCE_MODULE = "fabricgym._infrastructure.telemetry.gnmi_source"


def _source(tmp_path: Path, collector: Mock | None = None) -> GnmiSource:
    return GnmiSource(
        project_dir=tmp_path,
        prometheus_url="http://prom:9090",
        scrape_interval_s=1,
        collector=collector or Mock(),
    )


def test_gnmi_source_starts_for_exactly_the_expected_nodes(tmp_path):
    leaf1 = make_node("leaf1", "sonic-vm", "10.0.0.11")
    leaf2 = make_node("leaf2", "sonic-vm", "10.0.0.12")
    spine = make_node("spine1", "sonic-vm", "10.0.0.21", role=NodeRole.SPINE)
    topology = Mock(nodes=[leaf1, leaf2, spine])
    adapter = Mock()
    adapter.needs_polling.return_value = False
    collector = Mock()
    with (
        patch("fabricgym._infrastructure.telemetry.gnmic.GnmicAdapter", return_value=adapter),
        patch(f"{SOURCE_MODULE}.reload_prometheus") as reload,
        patch(f"{SOURCE_MODULE}.verify_scrape_interval") as verify,
    ):
        _source(tmp_path, collector).start([leaf1, spine], topology)

    devices = adapter.generate_config.call_args.args[0]
    assert [d.name for d in devices] == ["leaf1", "spine1"]
    started = adapter.start.call_args
    assert [d.name for d in started.args[1]] == ["leaf1", "spine1"]
    assert started.kwargs["collector"] is collector
    reload.assert_called_once_with("http://prom:9090")
    verify.assert_called_once()
    assert "scrape_interval: 1s" in (tmp_path / "prometheus" / "scrape.d" / "gnmic.yml").read_text()


def test_gnmi_catalog_is_gnmic_metrics(tmp_path):
    assert _source(tmp_path).metric_catalog == GNMIC_METRICS


def test_gnmi_freshness_reads_the_data_families_by_source_label(tmp_path):
    with patch(f"{SOURCE_MODULE}.freshness.fresh_nodes", return_value={"leaf1"}) as fresh:
        assert _source(tmp_path).fresh_nodes(["leaf1", "leaf2"]) == {"leaf1"}
    _client, regex, label, _budget = fresh.call_args.args
    assert (regex, label) == (DATA_SERIES_REGEX, "source")
    assert fresh.call_args.kwargs == {"strict": False}


def test_gnmi_strict_freshness_reaches_the_query(tmp_path):
    with patch(f"{SOURCE_MODULE}.freshness.fresh_nodes", return_value={"leaf1"}) as fresh:
        assert _source(tmp_path).fresh_nodes(["leaf1"], strict=True) == {"leaf1"}
    assert fresh.call_args.kwargs == {"strict": True}


def test_gnmi_reports_only_the_nodes_it_was_asked_about(tmp_path):
    with patch(f"{SOURCE_MODULE}.freshness.recorded_nodes", return_value={"leaf1", "other"}):
        assert _source(tmp_path).recorded_nodes(["leaf1", "leaf2"], 0, 60_000) == {"leaf1"}


def test_gnmi_stop_removes_the_collector(tmp_path):
    collector = Mock()
    _source(tmp_path, collector).stop()
    collector.stop.assert_called_once_with()


def test_gnmi_diagnosis_carries_the_series_check_and_the_collector_logs(tmp_path):
    collector = Mock()
    collector.name = "fabricgym-gnmic-abcd1234"
    with (
        patch(f"{SOURCE_MODULE}.verification.diagnose_telemetry", return_value="no series"),
        patch(f"{SOURCE_MODULE}.verification.recent_gnmic_logs", return_value="tls error") as logs,
    ):
        text = _source(tmp_path, collector).diagnose(["leaf1"])
    assert "no series" in text and "tls error" in text
    assert logs.call_args.kwargs["container_name"] == "fabricgym-gnmic-abcd1234"


def test_managed_manager_serves_gnmi(tmp_path):
    with patch("fabricgym._infrastructure.telemetry.get_settings"):
        sources = TelemetryStackManager(tmp_path).node_sources(["gnmi"])
    assert [s.name for s in sources] == ["gnmi"]


def test_managed_manager_refuses_a_source_it_cannot_serve(tmp_path):
    with (
        patch("fabricgym._infrastructure.telemetry.get_settings"),
        pytest.raises(TelemetryRefused, match="otlp"),
    ):
        TelemetryStackManager(tmp_path).node_sources(["gnmi", "otlp"])
