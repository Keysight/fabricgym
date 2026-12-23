"""Per-run OTLP collection (docs/site/contributing/design/otel-collection.md)."""

from fabricgym._infrastructure.telemetry.otel.collection import OtelCollection, OtelLossError
from fabricgym._infrastructure.telemetry.otel.sinks import OtelConfigError

__all__ = ["OtelCollection", "OtelConfigError", "OtelLossError"]
