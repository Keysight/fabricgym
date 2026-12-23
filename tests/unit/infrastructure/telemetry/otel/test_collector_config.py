from typing import Any

import pytest

from fabricgym._config.settings import OtelSinkSettings
from fabricgym._infrastructure.telemetry.otel.collector_config import (
    CollectorPorts,
    render_collector_config,
)

pytestmark = pytest.mark.unit
PORTS = CollectorPorts(otlp_http=41001, otlp_grpc=41002, metrics=41003, health=41004)


def test_ingest_has_only_file_exporters_and_no_batch():
    cfg = render_collector_config(ports=PORTS, run_id="r1", sinks=[], bind_host="127.0.0.1")
    pipes = cfg["service"]["pipelines"]
    assert set(pipes) == {"metrics", "logs", "traces"}
    for signal, pipe in pipes.items():
        assert pipe == {
            "receivers": ["otlp"],
            "processors": ["memory_limiter", "resource/fabricgym"],
            "exporters": [f"file/{signal}"],
        }
    assert "batch" not in cfg["processors"]
    assert cfg["exporters"]["file/metrics"]["path"] == "/otel/spool/metrics.jsonl"
    assert cfg["exporters"]["file/metrics"]["format"] == "json"
    assert "rotation" not in cfg["exporters"]["file/metrics"]
    assert cfg["receivers"]["otlp"]["protocols"]["http"]["endpoint"] == "127.0.0.1:41001"
    assert cfg["extensions"]["health_check"]["endpoint"] == "127.0.0.1:41004"
    reader = cfg["service"]["telemetry"]["metrics"]["readers"][0]["pull"]["exporter"]["prometheus"]
    assert (reader["host"], reader["port"]) == ("127.0.0.1", 41003)
    assert cfg["processors"]["resource/fabricgym"]["attributes"] == [
        {"key": "fabricgym.run.id", "value": "r1", "action": "upsert"}
    ]


def test_sinks_get_spool_fed_pipelines_per_signal():
    sink = OtelSinkSettings(
        name="kt",
        exporter="clickhouse",
        signals=["metrics", "traces"],
        preflight="h:9000",
        schema_check="http://h:8123",
        config={"endpoint": "tcp://h:9000", "create_schema": False},
    )
    cfg = render_collector_config(ports=PORTS, run_id="r1", sinks=[sink], bind_host="0.0.0.0")
    pipes = cfg["service"]["pipelines"]
    assert pipes["metrics/sinks"] == {
        "receivers": ["otlp_json_file/metrics"],
        "processors": ["batch"],
        "exporters": ["clickhouse/kt"],
    }
    assert "logs/sinks" not in pipes
    assert cfg["receivers"]["otlp_json_file/traces"] == {
        "include": ["/otel/spool/traces.jsonl"],
        "start_at": "beginning",
        "poll_interval": "200ms",
        # else every item reaching a sink carries a log.file.name attribute
        "include_file_name": False,
    }
    assert cfg["exporters"]["clickhouse/kt"] == {"endpoint": "tcp://h:9000", "create_schema": False}
    # ingest pipelines are unchanged by sinks
    assert pipes["metrics"]["exporters"] == ["file/metrics"]


def _sink(name: str, **kw: Any) -> OtelSinkSettings:
    base: dict[str, Any] = {
        "name": name,
        "exporter": "clickhouse",
        "signals": ["metrics"],
        "preflight": "h:9000",
        "config": {"endpoint": "tcp://h:9000", "password": "${env:CH_PASSWORD}"},
    }
    base.update(kw)
    return OtelSinkSettings(**base)


def test_env_reference_is_kept_verbatim_and_config_is_not_aliased():
    sink = _sink("kt")
    cfg = render_collector_config(ports=PORTS, run_id="r1", sinks=[sink], bind_host="127.0.0.1")
    assert cfg["exporters"]["clickhouse/kt"]["password"] == "${env:CH_PASSWORD}"
    cfg["exporters"]["clickhouse/kt"]["password"] = "mutated"
    assert sink.config["password"] == "${env:CH_PASSWORD}"


def test_two_sinks_share_a_signal_in_declared_order():
    sinks = [_sink("b"), _sink("a")]
    cfg = render_collector_config(ports=PORTS, run_id="r1", sinks=sinks, bind_host="127.0.0.1")
    assert cfg["service"]["pipelines"]["metrics/sinks"]["exporters"] == [
        "clickhouse/b",
        "clickhouse/a",
    ]


def test_sink_id_colliding_with_file_exporter_raises():
    sink = _sink("metrics", exporter="file", config={"path": "/elsewhere"})
    with pytest.raises(ValueError, match="file/metrics"):
        render_collector_config(ports=PORTS, run_id="r1", sinks=[sink], bind_host="127.0.0.1")


def test_sink_id_colliding_with_spool_receiver_raises():
    sink = _sink("metrics", exporter="otlp_json_file", config={})
    with pytest.raises(ValueError, match="otlp_json_file/metrics"):
        render_collector_config(ports=PORTS, run_id="r1", sinks=[sink], bind_host="127.0.0.1")
