# fabricgym/_infrastructure/telemetry/otel/mapping.py
"""OTLP/JSON export requests -> rows of the run-directory tables.

Mirrors the otelcol-contrib v0.162.0 ClickHouse exporter's row mapping
(exporter/clickhouseexporter/exporter_{logs,traces}.go and
internal/metrics/*_metrics.go) and pdata v1.68.0's ``Value.AsString``.
The golden integration test (tests/integration/otel/test_golden.py) is the
arbiter: when it disagrees with this module, this module is wrong.
"""

from __future__ import annotations

import base64
import decimal
import json
import math
import operator
from collections.abc import Iterator
from typing import Any

from fabricgym._domain.otel import OtelDatapoint

Row = dict[str, Any]
_SPAN_KIND = {
    0: "Unspecified",
    1: "Internal",
    2: "Server",
    3: "Client",
    4: "Producer",
    5: "Consumer",
}
_STATUS = {0: "Unset", 1: "Ok", 2: "Error"}
_ZERO_TRACE = "0" * 32
_ZERO_SPAN = "0" * 16
_UINT64 = 2**64


def float_as_string(f: float) -> str:
    """pdata ``float64AsString``: ES6 number formatting."""
    if math.isnan(f):
        return "NaN"
    if math.isinf(f):
        return "Infinity" if f > 0 else "-Infinity"
    a = abs(f)
    text = repr(f)
    if a != 0 and (a < 1e-6 or a >= 1e21):
        mantissa, exponent = text.split("e")
        sign, digits = exponent[0], exponent[1:].lstrip("0") or "0"
        return f"{mantissa}e{sign}{digits}"
    if "e" in text:
        text = format(decimal.Decimal(text), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _f(value: Any) -> float:
    return float(value) if value is not None else 0.0


def _i(value: Any) -> int:
    return int(value) if value not in (None, "") else 0


def _raw(value: dict[str, Any]) -> Any:
    """AnyValue -> the Python equivalent of pdata ``AsRaw()``."""
    if "stringValue" in value:
        return value["stringValue"]
    if "boolValue" in value:
        return bool(value["boolValue"])
    if "intValue" in value:
        return int(value["intValue"])
    if "doubleValue" in value:
        return _f(value["doubleValue"])
    if "arrayValue" in value:
        return [_raw(v) for v in value["arrayValue"].get("values", [])]
    if "kvlistValue" in value:
        return {
            kv["key"]: _raw(kv.get("value") or {}) for kv in value["kvlistValue"].get("values", [])
        }
    if "bytesValue" in value:
        return base64.b64decode(value["bytesValue"])
    return None


class _UnsupportedJsonValue(ValueError):
    """Go ``encoding/json``'s UnsupportedValueError: NaN and +-Inf have no JSON form."""


def _go_json(value: Any) -> str:
    """Go ``encoding/json`` with SetEscapeHTML(false), as pdata uses for maps/slices.

    Raises ``_UnsupportedJsonValue`` for a non-finite float anywhere in ``value``."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _UnsupportedJsonValue(float_as_string(value))
        return float_as_string(value)
    if isinstance(value, bytes):
        return json.dumps(base64.b64encode(value).decode())
    if isinstance(value, str):
        return (
            json.dumps(value, ensure_ascii=False)
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )
    if isinstance(value, list):
        return "[" + ",".join(_go_json(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{_go_json(k)}:{_go_json(value[k])}" for k in sorted(value)) + "}"
    raise TypeError(f"unexpected AnyValue payload: {type(value).__name__}")


def any_value_as_string(value: dict[str, Any] | None) -> str:
    """pdata ``Value.AsString`` for an OTLP/JSON AnyValue."""
    raw = _raw(value or {})
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, bool):
        return "true" if raw else "false"
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, float):
        return float_as_string(raw)
    if isinstance(raw, bytes):
        return base64.b64encode(raw).decode()
    try:
        return _go_json(raw)
    except _UnsupportedJsonValue:
        # pdata discards encoding/json's error: a map or slice holding a NaN
        # or +-Inf anywhere stringifies to "" as a whole (golden-verified).
        return ""


def _attrs(kvs: list[dict[str, Any]] | None) -> list[tuple[str, str]]:
    """Map entries in key order: the exporter stores maps sorted by key (the
    corpus's ``mapKeys`` queries observe it), not in OTLP order."""
    # Stable by key only: duplicate keys keep OTLP order, so dict(...) keeps the same value.
    pairs = [(kv["key"], any_value_as_string(kv.get("value"))) for kv in kvs or []]
    return sorted(pairs, key=operator.itemgetter(0))


def _service_name(resource: dict[str, Any]) -> str:
    for kv in resource.get("attributes") or []:
        if kv.get("key") == "service.name":
            return any_value_as_string(kv.get("value"))
    return ""


def _number(point: dict[str, Any]) -> float:
    if "asDouble" in point:
        return _f(point["asDouble"])
    if "asInt" in point:
        return float(int(point["asInt"]))
    return 0.0


def _exemplars(point: dict[str, Any]) -> Row:
    ex = point.get("exemplars") or []
    return {
        "Exemplars.FilteredAttributes": [_attrs(e.get("filteredAttributes")) for e in ex],
        "Exemplars.TimeUnix": [_i(e.get("timeUnixNano")) for e in ex],
        "Exemplars.Value": [_number(e) for e in ex],
        "Exemplars.SpanId": [e.get("spanId") or _ZERO_SPAN for e in ex],
        "Exemplars.TraceId": [e.get("traceId") or _ZERO_TRACE for e in ex],
    }


def _metric_kinds(metric: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    for key, table in (
        ("gauge", "otel_metrics_gauge"),
        ("sum", "otel_metrics_sum"),
        ("histogram", "otel_metrics_histogram"),
        ("exponentialHistogram", "otel_metrics_exponential_histogram"),
        ("summary", "otel_metrics_summary"),
    ):
        if key in metric:
            yield table, metric[key] or {}


def _metric_rows(request: dict[str, Any]) -> dict[str, list[Row]]:
    out: dict[str, list[Row]] = {}
    for rm in request.get("resourceMetrics") or []:
        resource = rm.get("resource") or {}
        base_resource = {
            "ResourceAttributes": _attrs(resource.get("attributes")),
            "ResourceSchemaUrl": rm.get("schemaUrl", ""),
            "ServiceName": _service_name(resource),
        }
        for sm in rm.get("scopeMetrics") or []:
            scope = sm.get("scope") or {}
            base_scope = {
                "ScopeName": scope.get("name", ""),
                "ScopeVersion": scope.get("version", ""),
                "ScopeAttributes": _attrs(scope.get("attributes")),
                "ScopeDroppedAttrCount": _i(scope.get("droppedAttributesCount")),
                "ScopeSchemaUrl": sm.get("schemaUrl", ""),
            }
            for metric in sm.get("metrics") or []:
                base_metric = {
                    "MetricName": metric.get("name", ""),
                    "MetricDescription": metric.get("description", ""),
                    "MetricUnit": metric.get("unit", ""),
                }
                for table, body in _metric_kinds(metric):
                    temporality = _i(body.get("aggregationTemporality"))
                    for p in body.get("dataPoints") or []:
                        row: Row = {
                            **base_resource,
                            **base_scope,
                            **base_metric,
                            "Attributes": _attrs(p.get("attributes")),
                            "StartTimeUnix": _i(p.get("startTimeUnixNano")),
                            "TimeUnix": _i(p.get("timeUnixNano")),
                            "Flags": _i(p.get("flags")),
                        }
                        if table in ("otel_metrics_gauge", "otel_metrics_sum"):
                            row["Value"] = _number(p)
                            row.update(_exemplars(p))
                            if table == "otel_metrics_sum":
                                row["AggregationTemporality"] = temporality
                                row["IsMonotonic"] = bool(body.get("isMonotonic", False))
                        elif table == "otel_metrics_histogram":
                            row.update(
                                Count=_i(p.get("count")),
                                Sum=_f(p.get("sum")),
                                BucketCounts=[int(x) for x in p.get("bucketCounts") or []],
                                ExplicitBounds=[float(x) for x in p.get("explicitBounds") or []],
                                Min=_f(p.get("min")),
                                Max=_f(p.get("max")),
                                AggregationTemporality=temporality,
                            )
                            row.update(_exemplars(p))
                        elif table == "otel_metrics_exponential_histogram":
                            pos, neg = p.get("positive") or {}, p.get("negative") or {}
                            row.update(
                                Count=_i(p.get("count")),
                                Sum=_f(p.get("sum")),
                                Scale=_i(p.get("scale")),
                                ZeroCount=_i(p.get("zeroCount")),
                                PositiveOffset=_i(pos.get("offset")),
                                PositiveBucketCounts=[
                                    int(x) for x in pos.get("bucketCounts") or []
                                ],
                                NegativeOffset=_i(neg.get("offset")),
                                NegativeBucketCounts=[
                                    int(x) for x in neg.get("bucketCounts") or []
                                ],
                                Min=_f(p.get("min")),
                                Max=_f(p.get("max")),
                                AggregationTemporality=temporality,
                            )
                            row.update(_exemplars(p))
                        else:  # summary
                            qv = p.get("quantileValues") or []
                            row.update(
                                Count=_i(p.get("count")),
                                Sum=_f(p.get("sum")),
                                **{
                                    "ValueAtQuantiles.Quantile": [
                                        _f(q.get("quantile")) for q in qv
                                    ],
                                    "ValueAtQuantiles.Value": [_f(q.get("value")) for q in qv],
                                },
                            )
                        out.setdefault(table, []).append(row)
    return out


def _log_rows(request: dict[str, Any]) -> dict[str, list[Row]]:
    rows: list[Row] = []
    for rl in request.get("resourceLogs") or []:
        resource = rl.get("resource") or {}
        res = {
            "ServiceName": _service_name(resource),
            "ResourceSchemaUrl": rl.get("schemaUrl", ""),
            "ResourceAttributes": _attrs(resource.get("attributes")),
        }
        for sl in rl.get("scopeLogs") or []:
            scope = sl.get("scope") or {}
            for r in sl.get("logRecords") or []:
                timestamp = _i(r.get("timeUnixNano")) or _i(r.get("observedTimeUnixNano"))
                rows.append(
                    {
                        "Timestamp": timestamp,
                        "TraceId": r.get("traceId") or "",
                        "SpanId": r.get("spanId") or "",
                        "TraceFlags": _i(r.get("flags")) & 0xFF,
                        "SeverityText": r.get("severityText", ""),
                        "SeverityNumber": _i(r.get("severityNumber")),
                        "Body": any_value_as_string(r.get("body")),
                        **res,
                        "ScopeSchemaUrl": sl.get("schemaUrl", ""),
                        "ScopeName": scope.get("name", ""),
                        "ScopeVersion": scope.get("version", ""),
                        "ScopeAttributes": _attrs(scope.get("attributes")),
                        "LogAttributes": _attrs(r.get("attributes")),
                        "EventName": r.get("eventName", ""),
                    }
                )
    return {"otel_logs": rows} if rows else {}


def _span_rows(request: dict[str, Any]) -> dict[str, list[Row]]:
    rows: list[Row] = []
    for rs in request.get("resourceSpans") or []:
        resource = rs.get("resource") or {}
        res_attrs = _attrs(resource.get("attributes"))
        service = _service_name(resource)
        for ss in rs.get("scopeSpans") or []:
            scope = ss.get("scope") or {}
            for s in ss.get("spans") or []:
                start, end = _i(s.get("startTimeUnixNano")), _i(s.get("endTimeUnixNano"))
                status = s.get("status") or {}
                events = s.get("events") or []
                links = s.get("links") or []
                rows.append(
                    {
                        "Timestamp": start,
                        "TraceId": s.get("traceId") or "",
                        "SpanId": s.get("spanId") or "",
                        "ParentSpanId": s.get("parentSpanId") or "",
                        "TraceState": s.get("traceState", ""),
                        "SpanName": s.get("name", ""),
                        "SpanKind": _SPAN_KIND.get(_i(s.get("kind")), ""),
                        "ServiceName": service,
                        "ResourceAttributes": res_attrs,
                        "ScopeName": scope.get("name", ""),
                        "ScopeVersion": scope.get("version", ""),
                        "SpanAttributes": _attrs(s.get("attributes")),
                        "Duration": (end - start) % _UINT64,
                        "StatusCode": _STATUS.get(_i(status.get("code")), ""),
                        "StatusMessage": status.get("message", ""),
                        "Events.Timestamp": [_i(e.get("timeUnixNano")) for e in events],
                        "Events.Name": [e.get("name", "") for e in events],
                        "Events.Attributes": [_attrs(e.get("attributes")) for e in events],
                        "Links.TraceId": [ln.get("traceId") or "" for ln in links],
                        "Links.SpanId": [ln.get("spanId") or "" for ln in links],
                        "Links.TraceState": [ln.get("traceState", "") for ln in links],
                        "Links.Attributes": [_attrs(ln.get("attributes")) for ln in links],
                    }
                )
    return {"otel_traces": rows} if rows else {}


_MAPPERS = {"metrics": _metric_rows, "logs": _log_rows, "traces": _span_rows}


def map_request(signal: str, request: dict[str, Any]) -> dict[str, list[Row]]:
    return _MAPPERS[signal](request)


def count_items(signal: str, request: dict[str, Any]) -> int:
    return sum(len(rows) for rows in map_request(signal, request).values())


def number_datapoints(request: dict[str, Any]) -> Iterator[OtelDatapoint]:
    for rm in request.get("resourceMetrics") or []:
        resource = dict(_attrs((rm.get("resource") or {}).get("attributes")))
        for sm in rm.get("scopeMetrics") or []:
            for metric in sm.get("metrics") or []:
                for key in ("gauge", "sum"):
                    for p in (metric.get(key) or {}).get("dataPoints") or []:
                        yield OtelDatapoint(
                            name=metric.get("name", ""),
                            value=_number(p),
                            time_unix_nano=_i(p.get("timeUnixNano")),
                            attributes=dict(_attrs(p.get("attributes"))),
                            resource_attributes=resource,
                        )
