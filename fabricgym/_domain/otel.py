# fabricgym/_domain/otel.py
"""Domain types for per-run OTLP collection (docs/site/contributing/design/otel-collection.md)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import pyarrow as pa


@dataclass(frozen=True)
class OtelDatapoint:
    """One numeric (gauge or sum) datapoint, as delivered to live subscribers.

    Attribute values are strings, exactly as stored in the run directory's
    ``Attributes`` maps.

    Since: v1.0.0
    """

    name: str
    """The OTLP metric name the point belongs to, one of the names passed to
    [`OtelRun.subscribe`][fabricgym.telemetry.OtelRun]."""
    value: float
    """The point's value; integer points are converted to float."""
    time_unix_nano: int
    """The point's own timestamp, nanoseconds since the Unix epoch, as the
    producer stamped it (not when FabricGym received it)."""
    attributes: Mapping[str, str]
    """The datapoint's attributes, such as a GPU index or a port name."""
    resource_attributes: Mapping[str, str]
    """The attributes of the resource that produced the point, such as
    ``service.name`` or ``host.name``, plus ``fabricgym.run.id``, which the
    run's collector adds; shared by every point in one request."""


@dataclass(frozen=True)
class SpanEvent:
    """A timestamped event inside an emitted span (an impairment's inject, restore, verify)."""

    name: str
    time_ns: int
    attributes: dict[str, str | int | float | bool] = field(default_factory=dict)


@dataclass(frozen=True)
class SpanData:
    """A span FabricGym itself emits into the run's collector (``OtelRun.emit_spans``)."""

    name: str
    start_ns: int
    end_ns: int
    attributes: dict[str, str | int | float | bool] = field(default_factory=dict)
    events: tuple[SpanEvent, ...] = ()


class OtelRun(Protocol):
    """A run's OTLP collector, as a workload sees it (``RuntimeContext.otel``).

    Under standard orchestration each run gets its own collector, which
    writes everything it receives into the run directory as Parquet. A
    workload points its producers at ``endpoint``, watches values live with
    ``subscribe``, and calls ``sync`` before reading results back with
    ``read``. ``RuntimeContext.otel`` is None when no collector runs (outside
    standard orchestration, or ``run_trials`` without ``otel=True``); a
    workload that needs one should raise a clear error then. After the run,
    read the same tables with [`read_otel_table`][] or query them with
    [`otel_sql_session`][].

    Example:
        ```python
        def run(self, ctx):
            if ctx.otel is None:
                raise RuntimeError("this workload needs the run's OTLP collector")
            launch_producer(otlp_endpoint=ctx.otel.endpoint)
            ctx.otel.subscribe(["gpu.power"], lambda dp: print(dp.value))
            wait_for_producer()
            ctx.otel.sync()
            gauges = ctx.otel.read("otel_metrics_gauge")
        ```

    Since: v1.0.0
    """

    @property
    def endpoint(self) -> str:
        """OTLP/HTTP base URL, e.g. ``http://127.0.0.1:41001``. Point producers here."""
        ...

    def subscribe(
        self, metric_names: Iterable[str], callback: Callable[[OtelDatapoint], None]
    ) -> None:
        """Live feed of numeric datapoints for ``metric_names``.

        Callbacks are serialized, never concurrent: they run on the spool
        tailer's thread, or on the caller's thread inside ``sync``/``stop``
        when those drain the spool. They must be quick. An exception in one is
        captured either way and fails the run (re-raised from ``sync``/``stop``)."""
        ...

    def sync(self, timeout: float | None = None) -> None:
        """Block until everything the collector has accepted is in Parquet.

        A completeness barrier for when producers are quiet (e.g. after the
        workload's own run returns). It waits for the accepted, spooled and
        decoded counts to be equal at one instant, so a mid-run call under
        continuous traffic may time out (``TelemetryError``) with nothing
        lost; read mid-run through ``subscribe`` or ``read`` instead."""
        ...

    def read(self, table: str) -> "pa.Table":
        """One run-directory table in the pinned schema (``otel_metrics_gauge``, ...)."""
        ...

    def emit_spans(self, spans: Sequence[SpanData]) -> None:
        """POST ``spans`` to this run's collector as one OTLP/HTTP JSON request.

        They go through the normal ingest pipeline, into the traces table, the
        sinks and Parquet. Raises on a non-2xx response or a transport error; an
        empty sequence is a no-op."""
        ...


@dataclass(frozen=True)
class OtelReport:
    """What a stopped collector contributes to the manifest."""

    manifest_block: dict[str, Any]
    warnings: tuple[str, ...] = field(default=())
