import json
import math

import pytest

from fabricgym._domain.otel import SpanData, SpanEvent
from fabricgym._infrastructure.telemetry.otel import mapping
from fabricgym._infrastructure.telemetry.otel.encode import SERVICE_NAME, encode_spans

pytestmark = pytest.mark.unit


def _span(**attributes):
    return SpanData(name="impairment.x", start_ns=10, end_ns=20, attributes=attributes)


def _values(request):
    [span] = request["resourceSpans"][0]["scopeSpans"][0]["spans"]
    return {kv["key"]: kv["value"] for kv in span["attributes"]}


def test_attribute_values_use_otlp_json_any_value_forms():
    request = json.loads(encode_spans([_span(s="a", i=7, f=0.5, t=True, n=False)]))
    assert _values(request) == {
        "s": {"stringValue": "a"},
        "i": {"intValue": "7"},  # int64 is a JSON string in OTLP
        "f": {"doubleValue": 0.5},
        "t": {"boolValue": True},  # bool is checked before int
        "n": {"boolValue": False},
    }


def test_non_finite_doubles_use_protojson_strings():
    request = json.loads(encode_spans([_span(a=math.nan, b=math.inf, c=-math.inf)]))
    assert _values(request) == {
        "a": {"doubleValue": "NaN"},
        "b": {"doubleValue": "Infinity"},
        "c": {"doubleValue": "-Infinity"},
    }


def test_one_resource_and_scope_with_hex_ids_and_string_times():
    events = (SpanEvent(name="inject", time_ns=11), SpanEvent(name="verify", time_ns=19))
    spans = [
        SpanData(name="impairment.a", start_ns=10, end_ns=20, events=events),
        SpanData(name="impairment.b", start_ns=30, end_ns=30),
    ]
    request = json.loads(encode_spans(spans))
    [rs] = request["resourceSpans"]
    assert rs["resource"]["attributes"] == [
        {"key": "service.name", "value": {"stringValue": SERVICE_NAME}}
    ]
    [ss] = rs["scopeSpans"]
    assert ss["scope"] == {"name": SERVICE_NAME}
    a, b = ss["spans"]
    assert (a["startTimeUnixNano"], a["endTimeUnixNano"]) == ("10", "20")
    assert [e["name"] for e in a["events"]] == ["inject", "verify"]
    assert a["events"][0]["timeUnixNano"] == "11"
    for span in (a, b):
        assert len(span["traceId"]) == 32 and int(span["traceId"], 16) != 0
        assert len(span["spanId"]) == 16 and int(span["spanId"], 16) != 0
    assert a["traceId"] != b["traceId"]
    assert mapping.count_items("traces", request) == 2


def test_end_before_start_is_rejected():
    with pytest.raises(ValueError, match="ends before it starts"):
        encode_spans([SpanData(name="impairment.x", start_ns=20, end_ns=10)])


def test_unsupported_attribute_type_is_rejected():
    with pytest.raises(TypeError, match="impairment.x"):
        encode_spans([_span(bad=[1, 2])])
