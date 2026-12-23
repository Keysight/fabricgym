# tests/unit/infrastructure/telemetry/otel/test_mapping.py
"""OTLP/JSON -> exporter-schema rows. Expected strings come from the v0.162.0
ClickHouse exporter as observed on the pinned image (docs/site/contributing/design/otel-collection.md#verify)."""

import pyarrow as pa
import pytest

from fabricgym._domain.otel import OtelDatapoint
from fabricgym._infrastructure.telemetry.otel import mapping, schema

pytestmark = pytest.mark.unit

NS = 1_791_249_944_486_852_000


def _gauge(points, name="train.epoch.duration", resource=None, scope=None):
    return {
        "resourceMetrics": [
            {
                "resource": {"attributes": resource or []},
                "schemaUrl": "https://res",
                "scopeMetrics": [
                    {
                        "scope": scope or {"name": "kt", "version": "1"},
                        "schemaUrl": "https://scope",
                        "metrics": [{"name": name, "unit": "us", "gauge": {"dataPoints": points}}],
                    }
                ],
            }
        ]
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.25, "0.25"),
        (3.0, "3"),
        (-0.0, "-0"),
        (1e-7, "1e-7"),
        (1e-5, "0.00001"),
        (1e21, "1e+21"),
        (1.5e21, "1.5e+21"),
        (1e16, "10000000000000000"),
        (0.1 + 0.2, "0.30000000000000004"),
        (float("nan"), "NaN"),
        (float("inf"), "Infinity"),
        (float("-inf"), "-Infinity"),
    ],
)
def test_float_as_string_matches_pdata(value, expected):
    assert mapping.float_as_string(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"stringValue": "a<&>\tb ünï\u2028"}, "a<&>\tb ünï\u2028"),
        ({"intValue": "3"}, "3"),
        ({"boolValue": True}, "true"),
        ({"doubleValue": 0.25}, "0.25"),
        ({"bytesValue": "AAEC"}, "AAEC"),
        ({"arrayValue": {"values": [{"intValue": "1"}, {"stringValue": "x"}]}}, '[1,"x"]'),
        (
            {
                "kvlistValue": {
                    "values": [
                        {"key": "b", "value": {"intValue": "2"}},
                        {"key": "a", "value": {"stringValue": "<&>"}},
                    ]
                }
            },
            '{"a":"<&>","b":2}',
        ),
        ({"arrayValue": {"values": [{"stringValue": "\u2028"}]}}, '["\\u2028"]'),
        (
            {"arrayValue": {"values": [{"bytesValue": "AAEC"}, {"doubleValue": 1e-7}]}},
            '["AAEC",1e-7]',
        ),
        ({}, ""),
        (None, ""),
        # Top-level non-finite doubles use pdata's own formatting...
        ({"doubleValue": "NaN"}, "NaN"),
        ({"doubleValue": "Infinity"}, "Infinity"),
        ({"doubleValue": "-Infinity"}, "-Infinity"),
        # ...but inside a map or slice encoding/json fails and pdata stores "".
        (
            {
                "kvlistValue": {
                    "values": [
                        {"key": "x", "value": {"doubleValue": "NaN"}},
                        {"key": "y", "value": {"stringValue": "ok"}},
                    ]
                }
            },
            "",
        ),
        ({"kvlistValue": {"values": [{"key": "x", "value": {"doubleValue": "Infinity"}}]}}, ""),
        ({"arrayValue": {"values": [{"intValue": "1"}, {"doubleValue": "-Infinity"}]}}, ""),
        ({"arrayValue": {"values": [{"doubleValue": "NaN"}]}}, ""),
        (
            {
                "arrayValue": {
                    "values": [
                        {"kvlistValue": {"values": [{"key": "x", "value": {"doubleValue": "NaN"}}]}}
                    ]
                }
            },
            "",
        ),
        ({"kvlistValue": {"values": [{"key": "x", "value": {"doubleValue": 1.5}}]}}, '{"x":1.5}'),
    ],
)
def test_any_value_as_string_matches_pdata(value, expected):
    assert mapping.any_value_as_string(value) == expected


def test_gauge_row_has_every_column_and_exporter_values():
    req = _gauge(
        [
            {
                "timeUnixNano": str(NS),
                "asDouble": 1234.5,
                "attributes": [
                    {"key": "epoch", "value": {"intValue": "3"}},
                    {"key": "ok", "value": {"boolValue": True}},
                ],
            },
            {"timeUnixNano": str(NS), "asInt": "7"},
        ],
        resource=[{"key": "service.name", "value": {"stringValue": "acme"}}],
    )
    rows = mapping.map_request("metrics", req)
    gauge = rows["otel_metrics_gauge"]
    assert len(gauge) == 2
    first = gauge[0]
    assert set(first) == {c.name for c in schema.columns("otel_metrics_gauge")}
    assert first["ServiceName"] == "acme"
    assert first["MetricName"] == "train.epoch.duration"
    assert first["MetricUnit"] == "us"
    assert first["ResourceSchemaUrl"] == "https://res"
    assert first["ScopeSchemaUrl"] == "https://scope"
    assert first["Attributes"] == [("epoch", "3"), ("ok", "true")]
    assert first["TimeUnix"] == NS
    assert first["StartTimeUnix"] == 0
    assert first["Value"] == 1234.5
    assert gauge[1]["Value"] == 7.0
    assert first["Exemplars.TraceId"] == []
    # rows must build a typed Arrow table
    pa.Table.from_pylist(gauge, schema=schema.arrow_schema("otel_metrics_gauge"))


def test_exemplar_ids_default_to_zeros():
    req = _gauge(
        [{"timeUnixNano": "1", "asDouble": 1.0, "exemplars": [{"timeUnixNano": "2", "asInt": "5"}]}]
    )
    row = mapping.map_request("metrics", req)["otel_metrics_gauge"][0]
    assert row["Exemplars.TraceId"] == ["0" * 32]
    assert row["Exemplars.SpanId"] == ["0" * 16]
    assert row["Exemplars.Value"] == [5.0]
    assert row["Exemplars.TimeUnix"] == [2]


def test_sum_histogram_exponential_summary_rows():
    req = {
        "resourceMetrics": [
            {
                "resource": {},
                "scopeMetrics": [
                    {
                        "scope": {},
                        "metrics": [
                            {
                                "name": "s",
                                "sum": {
                                    "aggregationTemporality": 2,
                                    "isMonotonic": True,
                                    "dataPoints": [{"timeUnixNano": "1", "asInt": "4"}],
                                },
                            },
                            {
                                "name": "h",
                                "histogram": {
                                    "aggregationTemporality": 1,
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": "1",
                                            "count": "3",
                                            "sum": 6.0,
                                            "bucketCounts": ["1", "2"],
                                            "explicitBounds": [1.5],
                                            "min": 1.0,
                                            "max": 3.0,
                                        }
                                    ],
                                },
                            },
                            {
                                "name": "e",
                                "exponentialHistogram": {
                                    "aggregationTemporality": 2,
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": "1",
                                            "count": "2",
                                            "scale": -1,
                                            "zeroCount": "1",
                                            "positive": {"offset": 2, "bucketCounts": ["1"]},
                                        }
                                    ],
                                },
                            },
                            {
                                "name": "q",
                                "summary": {
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": "1",
                                            "count": "2",
                                            "sum": 3.0,
                                            "quantileValues": [
                                                {"quantile": 0.5, "value": 1.5},
                                                {"value": 0.1},
                                            ],
                                        }
                                    ]
                                },
                            },
                        ],
                    }
                ],
            }
        ]
    }
    rows = mapping.map_request("metrics", req)
    s = rows["otel_metrics_sum"][0]
    assert (s["AggregationTemporality"], s["IsMonotonic"], s["Value"]) == (2, True, 4.0)
    h = rows["otel_metrics_histogram"][0]
    assert (h["Count"], h["Sum"], h["BucketCounts"], h["ExplicitBounds"]) == (3, 6.0, [1, 2], [1.5])
    assert (h["Min"], h["Max"], h["AggregationTemporality"]) == (1.0, 3.0, 1)
    e = rows["otel_metrics_exponential_histogram"][0]
    assert (e["Scale"], e["ZeroCount"], e["PositiveOffset"], e["PositiveBucketCounts"]) == (
        -1,
        1,
        2,
        [1],
    )
    assert (e["NegativeOffset"], e["NegativeBucketCounts"], e["Min"], e["Sum"]) == (0, [], 0.0, 0.0)
    q = rows["otel_metrics_summary"][0]
    assert q["ValueAtQuantiles.Quantile"] == [0.5, 0.0]
    assert q["ValueAtQuantiles.Value"] == [1.5, 0.1]
    for table, table_rows in rows.items():
        pa.Table.from_pylist(table_rows, schema=schema.arrow_schema(table))
    assert mapping.count_items("metrics", req) == 4


def test_log_row_timestamp_fallback_and_body():
    req = {
        "resourceLogs": [
            {
                "resource": {
                    "attributes": [{"key": "service.name", "value": {"stringValue": "kt"}}]
                },
                "scopeLogs": [
                    {
                        "scope": {"name": "py"},
                        "logRecords": [
                            {
                                "observedTimeUnixNano": "5",
                                "severityNumber": 9,
                                "severityText": "INFO",
                                "body": {
                                    "kvlistValue": {
                                        "values": [{"key": "k", "value": {"intValue": "1"}}]
                                    }
                                },
                                "flags": 257,
                                "eventName": "ev",
                            },
                            {
                                "timeUnixNano": "7",
                                "observedTimeUnixNano": "9",
                                "body": {"stringValue": "hi"},
                                "traceId": "c575f8210d7b74f60d46239ea0bdc51f",
                                "spanId": "41885b7b1b8ceb23",
                            },
                        ],
                    }
                ],
            }
        ]
    }
    rows = mapping.map_request("logs", req)["otel_logs"]
    assert rows[0]["Timestamp"] == 5
    assert rows[0]["Body"] == '{"k":1}'
    assert rows[0]["TraceFlags"] == 1
    assert rows[0]["TraceId"] == ""
    assert rows[0]["EventName"] == "ev"
    assert rows[1]["Timestamp"] == 7
    assert rows[1]["TraceId"] == "c575f8210d7b74f60d46239ea0bdc51f"
    pa.Table.from_pylist(rows, schema=schema.arrow_schema("otel_logs"))
    assert mapping.count_items("logs", req) == 2


def test_span_row_kind_status_events_links():
    req = {
        "resourceSpans": [
            {
                "resource": {},
                "scopeSpans": [
                    {
                        "scope": {"name": "s"},
                        "spans": [
                            {
                                "traceId": "c575f8210d7b74f60d46239ea0bdc51f",
                                "spanId": "41885b7b1b8ceb23",
                                "name": "gpu.shared_use",
                                "kind": 2,
                                "startTimeUnixNano": "100",
                                "endTimeUnixNano": "250",
                                "status": {"code": 2, "message": "boom"},
                                "events": [
                                    {
                                        "timeUnixNano": "120",
                                        "name": "e1",
                                        "attributes": [{"key": "a", "value": {"intValue": "1"}}],
                                    }
                                ],
                                "links": [{"traceId": "", "spanId": "", "traceState": "x=1"}],
                            }
                        ],
                    }
                ],
            }
        ]
    }
    row = mapping.map_request("traces", req)["otel_traces"][0]
    assert (row["SpanKind"], row["StatusCode"], row["StatusMessage"]) == ("Server", "Error", "boom")
    assert (row["Timestamp"], row["Duration"]) == (100, 150)
    assert row["ParentSpanId"] == ""
    assert row["Events.Name"] == ["e1"]
    assert row["Events.Attributes"] == [[("a", "1")]]
    assert row["Links.TraceId"] == [""]
    assert row["Links.TraceState"] == ["x=1"]
    pa.Table.from_pylist([row], schema=schema.arrow_schema("otel_traces"))
    assert mapping.count_items("traces", req) == 1


def test_number_datapoints_feeds_subscriptions():
    req = _gauge(
        [
            {
                "timeUnixNano": "11",
                "asDouble": 2.5,
                "attributes": [{"key": "rank", "value": {"intValue": "0"}}],
            }
        ],
        resource=[{"key": "run.case", "value": {"stringValue": "c"}}],
    )
    assert list(mapping.number_datapoints(req)) == [
        OtelDatapoint("train.epoch.duration", 2.5, 11, {"rank": "0"}, {"run.case": "c"})
    ]


def test_empty_envelope_maps_to_nothing():
    assert mapping.map_request("metrics", {}) == {}
    assert mapping.count_items("traces", {}) == 0


def test_multi_resource_metrics_do_not_bleed():
    def rm(service, extra):
        return {
            "resource": {
                "attributes": [
                    {"key": "service.name", "value": {"stringValue": service}},
                    {"key": "extra", "value": {"stringValue": extra}},
                ]
            },
            "scopeMetrics": [
                {
                    "scope": {},
                    "metrics": [
                        {
                            "name": "m",
                            "gauge": {"dataPoints": [{"timeUnixNano": "1", "asInt": "1"}]},
                        }
                    ],
                }
            ],
        }

    req = {
        "resourceMetrics": [
            rm("one", "x"),
            {"resource": {}, "scopeMetrics": rm("n", "n")["scopeMetrics"]},
            rm("two", "y"),
        ]
    }
    gauge = mapping.map_request("metrics", req)["otel_metrics_gauge"]
    assert [r["ServiceName"] for r in gauge] == ["one", "", "two"]
    assert [r["ResourceAttributes"] for r in gauge] == [
        [("extra", "x"), ("service.name", "one")],
        [],
        [("extra", "y"), ("service.name", "two")],
    ]
    points = list(mapping.number_datapoints(req))
    assert [p.resource_attributes.get("extra") for p in points] == ["x", None, "y"]


def test_multi_resource_traces_and_logs_do_not_bleed():
    def res(service):
        return {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]}

    traces = {
        "resourceSpans": [
            {"resource": res("a"), "scopeSpans": [{"scope": {}, "spans": [{"name": "s1"}]}]},
            {"resource": {}, "scopeSpans": [{"scope": {}, "spans": [{"name": "s2"}]}]},
        ]
    }
    spans = mapping.map_request("traces", traces)["otel_traces"]
    assert [(r["SpanName"], r["ServiceName"], r["ResourceAttributes"]) for r in spans] == [
        ("s1", "a", [("service.name", "a")]),
        ("s2", "", []),
    ]
    logs = {
        "resourceLogs": [
            {
                "resource": res("a"),
                "scopeLogs": [{"scope": {}, "logRecords": [{"body": {"stringValue": "l1"}}]}],
            },
            {
                "resource": res("b"),
                "scopeLogs": [{"scope": {}, "logRecords": [{"body": {"stringValue": "l2"}}]}],
            },
        ]
    }
    lrows = mapping.map_request("logs", logs)["otel_logs"]
    assert [(r["Body"], r["ServiceName"], r["ResourceAttributes"]) for r in lrows] == [
        ("l1", "a", [("service.name", "a")]),
        ("l2", "b", [("service.name", "b")]),
    ]


def test_attribute_maps_are_stored_in_key_order_not_otlp_order():
    """The real exporter's maps come back key-sorted (mapKeys order is visible to queries)."""
    req = _gauge(
        [
            {
                "timeUnixNano": str(NS),
                "asDouble": 1.0,
                "attributes": [
                    {"key": "zeta", "value": {"stringValue": "1"}},
                    {"key": "alpha", "value": {"stringValue": "2"}},
                    {"key": "mid", "value": {"stringValue": "3"}},
                ],
            }
        ],
        resource=[
            {"key": "b", "value": {"stringValue": "x"}},
            {"key": "a", "value": {"stringValue": "y"}},
        ],
    )
    row = mapping.map_request("metrics", req)["otel_metrics_gauge"][0]
    assert row["Attributes"] == [("alpha", "2"), ("mid", "3"), ("zeta", "1")]
    assert row["ResourceAttributes"] == [("a", "y"), ("b", "x")]


def test_duplicate_attribute_keys_keep_otlp_order():
    req = _gauge(
        [
            {
                "timeUnixNano": str(NS),
                "asDouble": 1.0,
                "attributes": [
                    {"key": "k", "value": {"stringValue": "zzz"}},
                    {"key": "a", "value": {"stringValue": "1"}},
                    {"key": "k", "value": {"stringValue": "aaa"}},
                ],
            }
        ]
    )
    row = mapping.map_request("metrics", req)["otel_metrics_gauge"][0]
    assert row["Attributes"] == [("a", "1"), ("k", "zzz"), ("k", "aaa")]
    point = next(iter(mapping.number_datapoints(req)))
    assert point.attributes["k"] == "aaa"
