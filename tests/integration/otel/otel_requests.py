"""OTLP/JSON requests shaped like a workload forwarder's for collector tests. Synthetic: no lab data."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

GPU_GAUGES = [
    "system.gpu.utilization",
    "system.gpu.memory.utilization",
    "system.gpu.temperature",
    "system.gpu.power.draw",
    "system.gpu.clock.sm",
    "system.gpu.throttle.power_cap",
    "system.gpu.throttle.thermal",
    "system.gpu.throttle.hw_slowdown",
    "system.gpu.process.count",
    "gpu.sharer.count.peak",
]
HOST_GAUGES = [
    "system.infiniband.port_rcv_data_rate",
    "system.infiniband.port_xmit_data_rate",
    "system.infiniband.port_rcv_packets_rate",
    "system.infiniband.port_xmit_packets_rate",
    "system.cpu.utilization",
    "process.cpu.utilization",
    "process.memory.usage",
    "process.memory.virtual",
    "process.group.cpu.utilization",
    "process.workers",
]
SPECIAL = 'a<&>\tb ünï  "q"'

Json = dict[str, Any]

# OTLP/JSON spells non-finite doubles as strings (protojson).
NAN, POS_INF, NEG_INF = (
    {"doubleValue": "NaN"},
    {"doubleValue": "Infinity"},
    {"doubleValue": "-Infinity"},
)


def _s(v: str) -> Json:
    return {"stringValue": v}


def _kv(key: str, value: Json) -> Json:
    return {"key": key, "value": value}


def _resource(case: str, host: str) -> Json:
    return {
        "attributes": [
            _kv("service.name", _s("acme")),
            _kv("run.case", _s(case)),
            _kv("host.name", _s(host)),
        ]
    }


def _non_finite_attributes() -> list[Json]:
    """NaN and +-Inf doubles, top-level and nested in a kvlist and an array."""
    return [
        _kv("nan", NAN),
        _kv("pos_inf", POS_INF),
        _kv("neg_inf", NEG_INF),
        _kv("finite_map", {"kvlistValue": {"values": [_kv("x", {"doubleValue": 1.5})]}}),
        _kv("nan_map", {"kvlistValue": {"values": [_kv("x", NAN), _kv("y", _s("ok"))]}}),
        _kv("inf_map", {"kvlistValue": {"values": [_kv("x", POS_INF)]}}),
        _kv("inf_array", {"arrayValue": {"values": [{"intValue": "1"}, NEG_INF]}}),
        _kv("nan_array", {"arrayValue": {"values": [NAN]}}),
    ]


def _metrics(case: str, ci: int, host_i: int, t0_ns: int) -> list[Json]:
    sec = 1_000_000_000
    metrics: list[Json] = []
    for epoch in range(4):
        stop = t0_ns + (epoch + 1) * 10 * sec + ci
        metrics.append(
            {
                "name": "train.epoch.duration",
                "unit": "us",
                "gauge": {
                    "dataPoints": [
                        {
                            "timeUnixNano": str(stop + worker),
                            "asDouble": 9_500_000.0 + 1000 * epoch + worker,
                            "attributes": [
                                _kv("model", _s("model-a")),
                                _kv("epoch", {"intValue": str(epoch)}),
                                _kv("worker", {"intValue": str(worker + 4 * host_i)}),
                                _kv("gpu", {"intValue": str(worker)}),
                                _kv("begin_ns", {"intValue": str(stop - 10 * sec)}),
                                _kv("end_ns", {"intValue": str(stop)}),
                            ],
                        }
                        for worker in range(4)
                    ]
                },
            }
        )
    for name in GPU_GAUGES + HOST_GAUGES:
        metrics.append(
            {
                "name": name,
                "gauge": {
                    "dataPoints": [
                        {
                            "timeUnixNano": str(t0_ns + i * sec + 123),
                            "asDouble": 0.5 * i + gpu,
                            "attributes": [
                                _kv("gpu", {"intValue": str(gpu)}),
                                _kv("device", _s(f"mlx5_{gpu}")),
                                _kv("worker", {"intValue": str(gpu)}),
                                _kv("ok", {"boolValue": True}),
                                _kv("ratio", {"doubleValue": 1e-7}),
                            ],
                        }
                        for i in range(30)
                        for gpu in range(2)
                    ]
                },
            }
        )
    for name in ("job.fingerprint", "jobs.fingerprint"):
        metrics.append(
            {
                "name": name,
                "gauge": {
                    "dataPoints": [
                        {
                            "timeUnixNano": str(t0_ns),
                            "asInt": "1",
                            "attributes": [
                                _kv("digest", _s(f"fp{ci}")),
                                _kv(
                                    "cmdline",
                                    _s(json.dumps(["train-a", "--steps", "10"])),
                                ),
                                _kv("job", _s("train-a")),
                                _kv(
                                    "config",
                                    {
                                        "kvlistValue": {
                                            "values": [
                                                _kv("b", {"intValue": "2"}),
                                                _kv("a", _s(SPECIAL)),
                                            ]
                                        }
                                    },
                                ),
                                _kv(
                                    "argv",
                                    {"arrayValue": {"values": [_s("x"), {"intValue": "1"}]}},
                                ),
                                _kv("blob", {"bytesValue": "AAEC"}),
                                *_non_finite_attributes(),
                            ],
                        }
                    ]
                },
            }
        )
    metrics.append(
        {
            "name": "gpu.sharer.names",
            "gauge": {
                "dataPoints": [
                    {
                        "timeUnixNano": str(t0_ns + sec),
                        "asInt": "2",
                        "attributes": [_kv("gpu", {"intValue": "0"})],
                    }
                ]
            },
        }
    )
    metrics.append(
        {
            "name": "acme.bytes",
            "sum": {
                "aggregationTemporality": 2,
                "isMonotonic": True,
                "dataPoints": [
                    {
                        "startTimeUnixNano": str(t0_ns),
                        "timeUnixNano": str(t0_ns + sec),
                        "asInt": "42",
                    }
                ],
            },
        }
    )
    metrics.append(
        {
            "name": "acme.lat",
            "histogram": {
                "aggregationTemporality": 2,
                "dataPoints": [
                    {
                        "timeUnixNano": str(t0_ns + sec),
                        "count": "3",
                        "sum": 6.5,
                        "bucketCounts": ["1", "2"],
                        "explicitBounds": [2.0],
                        "min": 1.0,
                        "max": 3.5,
                        "exemplars": [
                            {
                                "timeUnixNano": str(t0_ns),
                                "asDouble": 2.0,
                                "traceId": "c575f8210d7b74f60d46239ea0bdc51f",
                                "spanId": "41885b7b1b8ceb23",
                            },
                            {"timeUnixNano": str(t0_ns), "asInt": "1"},
                        ],
                    }
                ],
            },
        }
    )
    metrics.append(
        {
            "name": "acme.exp",
            "exponentialHistogram": {
                "aggregationTemporality": 2,
                "dataPoints": [
                    {
                        "timeUnixNano": str(t0_ns + sec),
                        "count": "2",
                        "scale": 1,
                        "zeroCount": "1",
                        "positive": {"offset": -1, "bucketCounts": ["1"]},
                    }
                ],
            },
        }
    )
    metrics.append(
        {
            "name": "acme.sum",
            "summary": {
                "dataPoints": [
                    {
                        "timeUnixNano": str(t0_ns + sec),
                        "count": "2",
                        "sum": 3.0,
                        "quantileValues": [
                            {"quantile": 0.5, "value": 1.5},
                            {"quantile": 0.99, "value": 2.9},
                        ],
                    }
                ]
            },
        }
    )
    return metrics


def _resource_metrics(case: str, ci: int, host_i: int, host: str, t0_ns: int) -> Json:
    return {
        "resource": _resource(case, host),
        "schemaUrl": "https://opentelemetry.io/schemas/1.26.0",
        "scopeMetrics": [
            {
                "scope": {"name": "acme", "version": "1.0.0"},
                "metrics": _metrics(case, ci, host_i, t0_ns),
            }
        ],
    }


def _resource_logs(case: str, host: str, t0_ns: int) -> Json:
    sec = 1_000_000_000
    return {
        "resource": _resource(case, host),
        "scopeLogs": [
            {
                "scope": {"name": "acme.py"},
                "logRecords": [
                    {
                        "timeUnixNano": str(t0_ns + 2 * sec),
                        "severityNumber": 9,
                        "severityText": "INFO",
                        "body": _s(f"epoch 1 done {SPECIAL}"),
                        "attributes": [_kv("code.lineno", {"intValue": "42"})],
                    },
                    {
                        "observedTimeUnixNano": str(t0_ns + 3 * sec),
                        "severityNumber": 13,
                        "severityText": "WARN",
                        "body": {"kvlistValue": {"values": [_kv("k", {"intValue": "1"})]}},
                        "traceId": "c575f8210d7b74f60d46239ea0bdc51f",
                        "spanId": "41885b7b1b8ceb23",
                        "flags": 1,
                    },
                    {
                        "timeUnixNano": str(t0_ns + 4 * sec),
                        "severityNumber": 17,
                        "severityText": "ERROR",
                        "body": {"kvlistValue": {"values": [_kv("loss", NAN)]}},
                        "attributes": _non_finite_attributes(),
                    },
                ],
            }
        ],
    }


def _resource_spans(case: str, ci: int, host_i: int, host: str, t0_ns: int) -> Json:
    sec = 1_000_000_000
    return {
        "resource": _resource(case, host),
        "scopeSpans": [
            {
                "scope": {"name": "acme"},
                "spans": [
                    {
                        "traceId": f"{ci:02d}{host_i:02d}" + "a" * 28,
                        "spanId": "b" * 16,
                        "name": "train.epoch.duration",
                        "kind": 1,
                        "startTimeUnixNano": str(t0_ns),
                        "endTimeUnixNano": str(t0_ns + 10 * sec),
                        "attributes": [_kv("epoch", {"intValue": "0"})],
                    },
                    {
                        "traceId": f"{ci:02d}{host_i:02d}" + "c" * 28,
                        "spanId": "d" * 16,
                        "parentSpanId": "b" * 16,
                        "name": "gpu.shared_use",
                        "kind": 2,
                        "startTimeUnixNano": str(t0_ns + sec),
                        "endTimeUnixNano": str(t0_ns + 2 * sec),
                        "status": {"code": 2, "message": "other pid"},
                        "attributes": [
                            _kv("gpu", {"intValue": "1"}),
                            _kv("process.workers", _s("[0,1]")),
                            *_non_finite_attributes(),
                        ],
                        "events": [
                            {
                                "timeUnixNano": str(t0_ns + sec),
                                "name": "seen",
                                "attributes": [_kv("pid", {"intValue": "77"}), _kv("nan", NAN)],
                            }
                        ],
                        "links": [
                            {
                                "traceId": "c575f8210d7b74f60d46239ea0bdc51f",
                                "spanId": "41885b7b1b8ceb23",
                                "traceState": "k=v",
                            }
                        ],
                    },
                ],
            }
        ],
    }


HOSTS = ("gpu-host-a", "emu-host-b")


def forwarder_like_requests(cases: Sequence[str], t0_ns: int) -> dict[str, list[Json]]:
    """Per case: one request per host and signal (a forwarder's shape),
    then one request per signal carrying both hosts' resources."""
    out: dict[str, list[Json]] = {"metrics": [], "logs": [], "traces": []}
    for ci, case in enumerate(cases):
        for host_i, host in enumerate(HOSTS):
            out["metrics"].append(
                {"resourceMetrics": [_resource_metrics(case, ci, host_i, host, t0_ns)]}
            )
            out["logs"].append({"resourceLogs": [_resource_logs(case, host, t0_ns)]})
            out["traces"].append(
                {"resourceSpans": [_resource_spans(case, ci, host_i, host, t0_ns)]}
            )
        # Two resources in one request: the multi-resource shape.
        later = t0_ns + 100 * 1_000_000_000
        out["metrics"].append(
            {
                "resourceMetrics": [
                    _resource_metrics(case, ci, host_i, f"multi-{host}", later)
                    for host_i, host in enumerate(HOSTS)
                ]
            }
        )
        out["logs"].append(
            {"resourceLogs": [_resource_logs(case, f"multi-{host}", later) for host in HOSTS]}
        )
        out["traces"].append(
            {
                "resourceSpans": [
                    _resource_spans(case, ci, host_i, f"multi-{host}", later)
                    for host_i, host in enumerate(HOSTS)
                ]
            }
        )
    return out
