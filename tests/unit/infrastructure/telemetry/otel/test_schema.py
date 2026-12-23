"""The run-directory schema contract parsed from otel-schema-v1.sql."""

import pyarrow as pa
import pytest

from fabricgym._infrastructure.telemetry.otel import schema

pytestmark = pytest.mark.unit


def test_data_tables_are_the_seven_exporter_tables():
    assert schema.DATA_TABLES == (
        "otel_metrics_gauge",
        "otel_metrics_sum",
        "otel_metrics_histogram",
        "otel_metrics_exponential_histogram",
        "otel_metrics_summary",
        "otel_logs",
        "otel_traces",
    )
    assert set(schema.SIGNAL_TABLES) == {"metrics", "logs", "traces"}


@pytest.mark.parametrize(
    ("table", "count"),
    [
        ("otel_metrics_gauge", 21),
        ("otel_metrics_sum", 23),
        ("otel_metrics_histogram", 27),
        ("otel_metrics_exponential_histogram", 31),
        ("otel_metrics_summary", 19),
        ("otel_logs", 16),  # 24 in ClickHouse minus 8 MATERIALIZED k8s columns
        ("otel_traces", 22),
    ],
)
def test_column_counts_match_the_v0_162_exporter(table, count):
    assert len(schema.columns(table)) == count


@pytest.mark.parametrize("table", schema.METRIC_TABLES)
def test_metric_times_are_nanosecond(table):
    types = {c.name: c.ch_type for c in schema.columns(table)}
    assert types["TimeUnix"] == "DateTime64(9)"
    assert types["StartTimeUnix"] == "DateTime64(9)"
    if "Exemplars.TimeUnix" in types:
        assert types["Exemplars.TimeUnix"] == "Array(DateTime64(9))"


def test_materialized_columns_are_excluded():
    names = [c.name for c in schema.columns("otel_logs")]
    assert "EventName" in names
    assert not [n for n in names if n.startswith("__otel_materialized")]


def test_helper_tables_are_not_data_tables():
    with pytest.raises(KeyError):
        schema.columns("otel_traces_trace_id_ts")


def test_arrow_types():
    s = schema.arrow_schema("otel_metrics_gauge")
    assert s.field("TimeUnix").type == pa.timestamp("ns", tz="UTC")
    assert s.field("Attributes").type == pa.map_(pa.string(), pa.string())
    assert s.field("Exemplars.TimeUnix").type == pa.list_(pa.timestamp("ns", tz="UTC"))
    assert s.field("ScopeDroppedAttrCount").type == pa.uint32()
    assert s.field("MetricName").type == pa.string()
    assert not s.field("Value").nullable
    assert schema.arrow_schema("otel_metrics_sum").field("IsMonotonic").type == pa.bool_()


@pytest.mark.parametrize("table", schema.DATA_TABLES)
def test_every_table_has_an_arrow_schema(table):
    assert len(schema.arrow_schema(table)) == len(schema.columns(table))


def test_chdb_structure_lists_typed_columns():
    structure = schema.chdb_structure("otel_traces")
    assert structure.startswith("`Timestamp` DateTime64(9), `TraceId` String")
    assert "`Events.Attributes` Array(Map(LowCardinality(String), String))" in structure


def test_render_ddl_substitutes_database():
    ddl = schema.render_ddl("kt_otel")
    assert "CREATE TABLE IF NOT EXISTS kt_otel.otel_metrics_gauge" in ddl
    assert "{database}" not in ddl
    assert "otel_traces_trace_id_ts_mv" in ddl


@pytest.mark.parametrize("bad", ["otel; DROP", "", "1db", "a.b"])
def test_render_ddl_rejects_unsafe_names(bad):
    with pytest.raises(ValueError):
        schema.render_ddl(bad)


def test_unsupported_type_is_loud():
    with pytest.raises(ValueError, match="unsupported"):
        schema.arrow_type("DateTime")
