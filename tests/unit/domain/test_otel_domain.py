import dataclasses

import pytest

from fabricgym._domain.otel import OtelReport, OtelRun, SpanData, SpanEvent
from fabricgym._domain.workloads.runtime import RuntimeContext

pytestmark = pytest.mark.unit


class _Fake:
    endpoint = "http://127.0.0.1:1"

    def subscribe(self, metric_names, callback):  # type: ignore[no-untyped-def]
        pass

    def sync(self, timeout=None):  # type: ignore[no-untyped-def]
        pass

    def read(self, table):  # type: ignore[no-untyped-def]
        return None

    def emit_spans(self, spans):  # type: ignore[no-untyped-def]
        pass


def test_runtime_context_defaults_to_no_collector() -> None:
    assert RuntimeContext().otel is None


def test_runtime_context_carries_an_otel_run() -> None:
    fake: OtelRun = _Fake()  # type: ignore[assignment]
    ctx = RuntimeContext(otel=fake)
    assert ctx.otel is not None
    assert ctx.otel.endpoint == "http://127.0.0.1:1"


def test_report_defaults() -> None:
    assert OtelReport(manifest_block={}).warnings == ()


def test_span_defaults_are_empty_and_not_shared() -> None:
    a = SpanData(name="impairment.uplink", start_ns=1, end_ns=2)
    b = SpanData(name="impairment.uplink", start_ns=1, end_ns=2)
    assert a.attributes == {} and a.events == ()
    assert a.attributes is not b.attributes
    assert SpanEvent(name="inject", time_ns=1).attributes == {}


def test_spans_are_frozen() -> None:
    span = SpanData(
        name="impairment.uplink",
        start_ns=1,
        end_ns=2,
        events=(SpanEvent(name="inject", time_ns=1),),
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        span.name = "other"  # type: ignore[misc]
