import pytest

from fabricgym._infrastructure.telemetry.otel import schema
from fabricgym._reporting.data.loaders import RunDataLoader

pytestmark = pytest.mark.unit


def test_loader_reads_otel_tables_and_empty_when_absent(tmp_path):
    loader = RunDataLoader(tmp_path)
    table = loader.otel("otel_metrics_gauge")
    assert table.num_rows == 0
    assert table.schema.equals(schema.arrow_schema("otel_metrics_gauge"))
