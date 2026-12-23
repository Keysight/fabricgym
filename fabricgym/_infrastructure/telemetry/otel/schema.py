"""FabricGym's OTLP run-directory schema, parsed from ``otel-schema-v1.sql``.

The SQL file is the contract (docs/site/contributing/design/otel-collection.md#schema):
the otelcol-contrib v0.162.0 ClickHouse exporter's ``create_schema`` DDL with
metric times kept at ``DateTime64(9)``. Arrow schemas for the Parquet files
and chDB view structures are derived from it, never written by hand.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from importlib import resources

import pyarrow as pa

SCHEMA_VERSION = 1
COLLECTOR_VERSION = "0.162.0"
COLLECTOR_IMAGE = f"otel/opentelemetry-collector-contrib:{COLLECTOR_VERSION}"
# The contrib receiver that tails the spool into the sink pipelines. Its old
# name, otlpjsonfile, is a deprecated alias from 0.162.0 on.
SPOOL_RECEIVER = "otlp_json_file"
_DDL_RESOURCE = "otel-schema-v1.sql"

SIGNALS = ("metrics", "logs", "traces")
METRIC_TABLES = (
    "otel_metrics_gauge",
    "otel_metrics_sum",
    "otel_metrics_histogram",
    "otel_metrics_exponential_histogram",
    "otel_metrics_summary",
)
DATA_TABLES = (*METRIC_TABLES, "otel_logs", "otel_traces")
SIGNAL_TABLES: dict[str, tuple[str, ...]] = {
    "metrics": METRIC_TABLES,
    "logs": ("otel_logs",),
    "traces": ("otel_traces",),
}

_UTC_NS = pa.timestamp("ns", tz="UTC")
_SCALARS: dict[str, pa.DataType] = {
    "String": pa.string(),
    "UInt8": pa.uint8(),
    "UInt32": pa.uint32(),
    "UInt64": pa.uint64(),
    "Int32": pa.int32(),
    "Float64": pa.float64(),
    "Bool": pa.bool_(),
    "DateTime64(9)": _UTC_NS,
}
_CREATE = re.compile(r"^CREATE TABLE IF NOT EXISTS \{database\}\.(\w+)$")
_COLUMN = re.compile(r"^\s+`([^`]+)` (.*)$")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class Column:
    name: str
    ch_type: str


def ddl_template() -> str:
    return resources.files(__package__).joinpath(_DDL_RESOURCE).read_text()


def render_ddl(database: str) -> str:
    """The schema DDL for ``database``, ready to apply to a sink ClickHouse."""
    if not _IDENT.fullmatch(database):
        raise ValueError(f"invalid ClickHouse database name: {database!r}")
    return ddl_template().replace("{database}", database)


def _split_type(rest: str) -> str:
    """The column type at the start of ``rest``: up to the first top-level space/comma."""
    depth = 0
    for i, ch in enumerate(rest):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and ch in " ,":
            return rest[:i]
    return rest


def _split_args(args: str) -> tuple[str, str]:
    depth = 0
    for i, ch in enumerate(args):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            return args[:i].strip(), args[i + 1 :].strip()
    raise ValueError(f"expected two type arguments: {args!r}")


@cache
def _parsed() -> dict[str, tuple[Column, ...]]:
    tables: dict[str, list[Column]] = {}
    current: str | None = None
    for line in ddl_template().splitlines():
        if m := _CREATE.match(line):
            current = m.group(1)
            tables[current] = []
            continue
        if current is None:
            continue
        if line.startswith(")"):
            current = None
            continue
        if m := _COLUMN.match(line):
            rest = m.group(2)
            ch_type = _split_type(rest)
            if rest[len(ch_type) :].lstrip().startswith("MATERIALIZED"):
                continue
            tables[current].append(Column(m.group(1), ch_type))
    return {name: tuple(cols) for name, cols in tables.items()}


def columns(table: str) -> tuple[Column, ...]:
    if table not in DATA_TABLES:
        raise KeyError(table)
    return _parsed()[table]


def arrow_type(ch_type: str) -> pa.DataType:
    if ch_type in _SCALARS:
        return _SCALARS[ch_type]
    if m := re.fullmatch(r"LowCardinality\((.+)\)", ch_type):
        return arrow_type(m.group(1))
    if m := re.fullmatch(r"Array\((.+)\)", ch_type):
        return pa.list_(arrow_type(m.group(1)))
    if m := re.fullmatch(r"Map\((.+)\)", ch_type):
        key, value = _split_args(m.group(1))
        return pa.map_(arrow_type(key), arrow_type(value))
    raise ValueError(f"unsupported ClickHouse type in the OTel schema: {ch_type}")


@cache
def arrow_schema(table: str) -> pa.Schema:
    return pa.schema(
        [pa.field(c.name, arrow_type(c.ch_type), nullable=False) for c in columns(table)]
    )


def chdb_structure(table: str) -> str:
    """``file()`` structure string: explicit types, so real-world dashboard SQL sees ClickHouse's."""
    return ", ".join(f"`{c.name}` {c.ch_type}" for c in columns(table))
