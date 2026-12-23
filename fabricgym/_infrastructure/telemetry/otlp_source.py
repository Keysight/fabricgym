"""The otlp telemetry source: data the workload pushes to the run's OTLP collector.

The collector itself starts on every run (FabricGym's impairment spans need
it), and its durable loss fails the run whether or not anything expects
otlp. This source only answers whether the workload pushed data, read from
the `telemetry_otel` block `OtelCollection` writes into the manifest.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

# The signals that can only have come from the workload. Trace spans are left
# out: FabricGym emits its own impairment spans into the same collector, and
# the block counts spans per signal only, so it cannot tell whose they are.
# (The collector's start-up probe posts an empty metrics request, which
# carries no data points.)
_WORKLOAD_SIGNALS = ("metrics", "logs")


class OtlpSource:
    """Whether the run's workload pushed metric points or log records."""

    name = "otlp"
    metric_catalog: Sequence[str] = ()
    """None: the OTLP path writes its own Parquet tables, not Prometheus series."""

    def recorded(self, otel_manifest_block: Mapping[str, Any] | None) -> bool:
        if not otel_manifest_block:
            return False
        signals = otel_manifest_block.get("signals") or {}
        return any(
            int((signals.get(signal) or {}).get("accepted", 0)) > 0 for signal in _WORKLOAD_SIGNALS
        )
