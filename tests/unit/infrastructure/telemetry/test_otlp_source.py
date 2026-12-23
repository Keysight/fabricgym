"""The otlp workload source: whether the workload pushed any data.

Fixtures follow the `telemetry_otel` block `OtelCollection._finish` writes:
``signals.<metrics|logs|traces>.{accepted, spooled, decoded, refused}``.
"""

from __future__ import annotations

from fabricgym._infrastructure.telemetry.otlp_source import OtlpSource


def _block(*, metrics: int = 0, logs: int = 0, traces: int = 0) -> dict:
    def signal(n: int) -> dict:
        return {"accepted": n, "spooled": n, "decoded": n, "refused": 0}

    return {
        "status": "ok",
        "signals": {"metrics": signal(metrics), "logs": signal(logs), "traces": signal(traces)},
        "tables": {},
        "sinks": {},
    }


def test_otlp_counts_metrics_and_logs():
    assert OtlpSource().recorded(_block(metrics=3))
    assert OtlpSource().recorded(_block(logs=1))


def test_otlp_spans_alone_do_not_satisfy():
    """The block cannot tell workload spans from FabricGym's impairment spans."""
    assert not OtlpSource().recorded(_block(traces=5))


def test_otlp_without_a_manifest_block_recorded_nothing():
    assert not OtlpSource().recorded(None)


def test_otlp_has_no_prometheus_catalog():
    source = OtlpSource()
    assert source.name == "otlp"
    assert tuple(source.metric_catalog) == ()
