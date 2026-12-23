"""Renders the per-run collector config (docs/site/contributing/design/otel-collection.md#architecture).

Ingest: otlp -> memory_limiter -> resource -> one file exporter per signal.
Nothing optional is in the ingest pipelines: an exporter's error propagates to
the receiver and would make a retrying OTLP sender write duplicate spool rows.
Sinks: otlp_json_file tails the spool -> batch -> sink exporters.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from fabricgym._config.settings import OtelSinkSettings
from fabricgym._infrastructure.telemetry.otel.schema import SIGNALS, SPOOL_RECEIVER

CONTAINER_OTEL_DIR = "/otel"


@dataclass(frozen=True)
class CollectorPorts:
    otlp_http: int
    otlp_grpc: int
    metrics: int
    health: int


def render_collector_config(
    *, ports: CollectorPorts, run_id: str, sinks: list[OtelSinkSettings], bind_host: str
) -> dict[str, Any]:
    spool = f"{CONTAINER_OTEL_DIR}/spool"
    receivers: dict[str, Any] = {
        "otlp": {
            "protocols": {
                "http": {"endpoint": f"{bind_host}:{ports.otlp_http}"},
                "grpc": {"endpoint": f"{bind_host}:{ports.otlp_grpc}"},
            }
        }
    }
    processors: dict[str, Any] = {
        "memory_limiter": {"check_interval": "1s", "limit_mib": 1024, "spike_limit_mib": 256},
        "resource/fabricgym": {
            "attributes": [{"key": "fabricgym.run.id", "value": run_id, "action": "upsert"}]
        },
    }
    exporters: dict[str, Any] = {
        f"file/{s}": {"path": f"{spool}/{s}.jsonl", "format": "json", "flush_interval": "200ms"}
        for s in SIGNALS
    }
    pipelines: dict[str, Any] = {
        s: {
            "receivers": ["otlp"],
            "processors": ["memory_limiter", "resource/fabricgym"],
            "exporters": [f"file/{s}"],
        }
        for s in SIGNALS
    }
    reserved = {f"{SPOOL_RECEIVER}/{s}" for s in SIGNALS}
    for sink in sinks:
        key = f"{sink.exporter}/{sink.name}"
        if key in exporters or key in receivers or key in reserved:
            raise ValueError(f"sink {sink.name!r}: component id {key!r} is already in use")
        exporters[key] = copy.deepcopy(sink.config)
    for signal in SIGNALS:
        names = [f"{x.exporter}/{x.name}" for x in sinks if signal in x.signals]
        if not names:
            continue
        receivers[f"{SPOOL_RECEIVER}/{signal}"] = {
            "include": [f"{spool}/{signal}.jsonl"],
            "start_at": "beginning",
            "poll_interval": "200ms",
            # The receiver adds a log.file.name attribute to every item it reads
            # by default; sink rows must match what the run directory holds.
            "include_file_name": False,
        }
        processors["batch"] = {}
        pipelines[f"{signal}/sinks"] = {
            "receivers": [f"{SPOOL_RECEIVER}/{signal}"],
            "processors": ["batch"],
            "exporters": names,
        }
    return {
        "receivers": receivers,
        "processors": processors,
        "exporters": exporters,
        "extensions": {"health_check": {"endpoint": f"{bind_host}:{ports.health}"}},
        "service": {
            "extensions": ["health_check"],
            "telemetry": {
                "metrics": {
                    "readers": [
                        {
                            "pull": {
                                "exporter": {
                                    "prometheus": {"host": bind_host, "port": ports.metrics}
                                }
                            }
                        }
                    ]
                }
            },
            "pipelines": pipelines,
        },
    }
