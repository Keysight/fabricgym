"""FabricGym's own spans -> OTLP/HTTP JSON (docs/site/contributing/design/otel-collection.md#seam).

The codebase's one OTLP encoder: anything FabricGym emits goes through here.
"""

from __future__ import annotations

import json
import math
import secrets
from collections.abc import Mapping, Sequence
from typing import Any

from fabricgym._domain.otel import SpanData

SERVICE_NAME = "fabricgym"
_SPAN_KIND_INTERNAL = 1
_NON_FINITE = {math.inf: "Infinity", -math.inf: "-Infinity"}


def _any_value(owner: str, key: str, value: object) -> dict[str, Any]:
    if isinstance(value, bool):  # before int: bool is an int subclass
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}  # OTLP JSON carries int64 as a string
    if isinstance(value, float):
        if math.isnan(value):
            return {"doubleValue": "NaN"}
        return {"doubleValue": _NON_FINITE.get(value, value)}
    if isinstance(value, str):
        return {"stringValue": value}
    raise TypeError(f"{owner}: attribute {key!r} has unsupported type {type(value).__name__}")


def _attributes(owner: str, attributes: Mapping[str, object]) -> list[dict[str, Any]]:
    return [{"key": k, "value": _any_value(owner, k, v)} for k, v in attributes.items()]


def _span(span: SpanData) -> dict[str, Any]:
    if span.end_ns < span.start_ns:
        raise ValueError(
            f"span {span.name!r} ends before it starts ({span.end_ns} < {span.start_ns})"
        )
    return {
        "traceId": secrets.token_hex(16),
        "spanId": secrets.token_hex(8),
        "name": span.name,
        "kind": _SPAN_KIND_INTERNAL,
        "startTimeUnixNano": str(span.start_ns),
        "endTimeUnixNano": str(span.end_ns),
        "attributes": _attributes(span.name, span.attributes),
        "events": [
            {
                "timeUnixNano": str(e.time_ns),
                "name": e.name,
                "attributes": _attributes(f"{span.name}/{e.name}", e.attributes),
            }
            for e in span.events
        ],
    }


def encode_spans(spans: Sequence[SpanData]) -> bytes:
    """One ``ExportTraceServiceRequest``: a single resource and scope, a trace per span."""
    request = {
        "resourceSpans": [
            {
                "resource": {"attributes": _attributes("resource", {"service.name": SERVICE_NAME})},
                "scopeSpans": [
                    {"scope": {"name": SERVICE_NAME}, "spans": [_span(s) for s in spans]}
                ],
            }
        ]
    }
    return json.dumps(request, allow_nan=False).encode()
