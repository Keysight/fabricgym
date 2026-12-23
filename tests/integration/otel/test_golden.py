"""The tailer's Parquet must equal what the real ClickHouse exporter stores."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from fabricgym._domain.otel import SpanData, SpanEvent
from fabricgym._infrastructure.telemetry.otel.reader import read_otel_table
from fabricgym._infrastructure.telemetry.otel.schema import DATA_TABLES, arrow_schema
from tests.integration.otel.conftest import (  # noqa: F401 - pytestmark applies the markers
    ClickHouse,
    ch_sink,
    new_run_dir,
    post,
    pytestmark,
    start_collection,
)
from tests.integration.otel.otel_requests import forwarder_like_requests

T0 = 1_791_249_944_000_000_000


def _normalize(table: pa.Table, name: str) -> list[dict[str, Any]]:
    schema = arrow_schema(name)
    cols = []
    for field in schema:
        col = table[field.name]
        if pa.types.is_timestamp(col.type):
            col = pc.cast(col, pa.int64())
        elif pa.types.is_list(col.type) and pa.types.is_timestamp(col.type.value_type):
            col = pc.cast(col, pa.list_(pa.int64()))
        cols.append(col)
    rows = pa.Table.from_arrays(cols, names=schema.names).to_pylist()

    def fix(v: Any) -> Any:
        if isinstance(v, list):
            return [fix(x) for x in v]
        return v

    return sorted(({k: fix(v) for k, v in r.items()} for r in rows), key=repr)


def _same(ours: list[dict[str, Any]], theirs: list[dict[str, Any]]) -> bool:
    """Equal by repr, so True/1, 1/1.0 and -0.0/0.0 differ and NaN equals NaN.

    A plain bool for the assert: pytest's own diff of ~2k dicts takes minutes."""
    return [repr(r) for r in ours] == [repr(r) for r in theirs]


def _first_difference(ours: list[dict[str, Any]], theirs: list[dict[str, Any]]) -> str:
    """The first differing row, field by field (pytest's whole-list diff is unreadable)."""
    if len(ours) != len(theirs):
        return f"row counts differ: ours {len(ours)}, theirs {len(theirs)}"
    for i, (a, b) in enumerate(zip(ours, theirs, strict=True)):
        if repr(a) != repr(b):
            fields = {k: (a.get(k), b.get(k)) for k in a | b if repr(a.get(k)) != repr(b.get(k))}
            where = {k: a.get(k) for k in ("MetricName", "SpanName", "Body") if k in a}
            return f"row {i} {where}: (ours, theirs) = {fields}"
    return "equal"


def _spool_sizes(run_dir: Path, suffix: str) -> dict[str, int]:
    spool = run_dir / "telemetry" / "otel" / "spool"
    return {p.name: p.stat().st_size for p in sorted(spool.glob(f"*{suffix}"))}


def test_run_directory_matches_clickhouse_exporter(tmp_path: Path, clickhouse: ClickHouse) -> None:
    clickhouse.apply_ddl("golden")
    run_dir = new_run_dir(tmp_path)
    otel = start_collection(run_dir, sinks=[ch_sink(clickhouse, "golden")], roll_interval_s=1)
    try:
        for signal, requests in forwarder_like_requests(["case_a", "case_b"], T0).items():
            for request in requests:
                assert post(otel.endpoint, signal, request) == 200
        otel.sync()
        raw = _spool_sizes(run_dir, ".jsonl")
        report = otel.stop()
    except BaseException:
        otel.abort()
        raise
    print(f"spool json bytes: {raw}; zstd bytes: {_spool_sizes(run_dir, '.jsonl.zst')}")
    assert report.warnings == ()
    compared = 0
    for table in DATA_TABLES:
        ours = _normalize(read_otel_table(run_dir, table), table)
        theirs = _normalize(clickhouse.select_arrow(f"SELECT * FROM golden.{table}"), table)
        assert _same(ours, theirs), f"{table}: {_first_difference(ours, theirs)}"
        compared += len(ours)
    # a comparison of two empty sides would pass for the wrong reason
    for table in DATA_TABLES:
        assert read_otel_table(run_dir, table).num_rows > 0, table
    assert compared > 2000


def test_emitted_spans_match_clickhouse_exporter(tmp_path: Path, clickhouse: ClickHouse) -> None:
    """OtelRun.emit_spans goes through the real ingest pipeline into Parquet and the sinks."""
    clickhouse.apply_ddl("spans")
    run_dir = new_run_dir(tmp_path)
    otel = start_collection(run_dir, sinks=[ch_sink(clickhouse, "spans")])
    firing = SpanData(
        name="impairment.uplink",
        start_ns=T0,
        end_ns=T0 + 4_000_000,
        attributes={
            "impairment.kind": "clab-link",
            "impairment.deviation_ns": 480,
            "impairment.outside_window": True,
            "impairment.params.rate": 0.25,
        },
        events=(
            SpanEvent(name="inject", time_ns=T0),
            SpanEvent(
                name="verify", time_ns=T0 + 4_000_000, attributes={"impairment.status": "ok"}
            ),
        ),
    )
    skipped = SpanData(
        name="impairment.downlink",
        start_ns=T0 + 1,
        end_ns=T0 + 1,
        attributes={"impairment.status": "skipped_overlap"},
    )
    try:
        otel.emit_spans([firing, skipped])
        report = otel.stop()
    except BaseException:
        otel.abort()
        raise
    assert report.warnings == ()
    ours = _normalize(read_otel_table(run_dir, "otel_traces"), "otel_traces")
    theirs = _normalize(clickhouse.select_arrow("SELECT * FROM spans.otel_traces"), "otel_traces")
    assert _same(ours, theirs), _first_difference(ours, theirs)
    assert len(ours) == 2  # two equal empty sides would pass for the wrong reason
