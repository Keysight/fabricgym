"""Rolling Parquet parts, run-end compaction, spool compression, reading."""

from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

from fabricgym._infrastructure.telemetry.otel import reader, schema, writer
from fabricgym._infrastructure.telemetry.otel.mapping import map_request

pytestmark = pytest.mark.unit


def _gauge_rows(n: int, start: int = 0) -> list[dict[str, Any]]:
    req = {
        "resourceMetrics": [
            {
                "resource": {},
                "scopeMetrics": [
                    {
                        "scope": {},
                        "metrics": [
                            {
                                "name": "m",
                                "gauge": {
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": str(start + i),
                                            "asDouble": float(i),
                                            "attributes": [
                                                {"key": "rank", "value": {"intValue": str(i % 2)}}
                                            ],
                                        }
                                        for i in range(n)
                                    ]
                                },
                            }
                        ],
                    }
                ],
            }
        ]
    }
    return map_request("metrics", req)["otel_metrics_gauge"]


def _run(tmp_path: Path) -> tuple[Path, Path]:
    run_dir = tmp_path / "run"
    otel = reader.otel_dir(run_dir)
    (otel / "parts").mkdir(parents=True)
    return run_dir, otel


def test_roll_writes_atomic_numbered_parts(tmp_path):
    _, otel = _run(tmp_path)
    roller = writer.TableRoller(otel / "parts", "otel_metrics_gauge")
    assert roller.roll() is None  # nothing buffered -> no file
    roller.append(_gauge_rows(3))
    first = roller.roll()
    roller.append(_gauge_rows(2, start=10))
    second = roller.roll()
    assert first is not None and second is not None
    assert first.name == "part-00000.parquet" and second.name == "part-00001.parquet"
    assert roller.rows_written == 5
    assert not list((otel / "parts" / "otel_metrics_gauge").glob(".*"))
    assert pq.read_schema(first).equals(
        schema.arrow_schema("otel_metrics_gauge"), check_metadata=False
    )


def test_read_prefers_compacted_file_and_never_double_counts(tmp_path):
    run_dir, otel = _run(tmp_path)
    roller = writer.TableRoller(otel / "parts", "otel_metrics_gauge")
    roller.append(_gauge_rows(4))
    roller.roll()
    assert reader.read_otel_table(run_dir, "otel_metrics_gauge").num_rows == 4
    # simulate the instant after compaction's rename, before parts are deleted
    pq.write_table(
        pq.read_table(next((otel / "parts" / "otel_metrics_gauge").glob("part-*"))),
        otel / "otel_metrics_gauge.parquet",
    )
    assert reader.read_otel_table(run_dir, "otel_metrics_gauge").num_rows == 4


def test_read_retries_when_compaction_deletes_parts_mid_read(tmp_path, monkeypatch):
    run_dir, otel = _run(tmp_path)
    roller = writer.TableRoller(otel / "parts", "otel_metrics_gauge")
    roller.append(_gauge_rows(4))
    roller.roll()
    real_read = pq.read_table
    calls = {"n": 0}

    def racing_read(path, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            # compaction wins the race: writes the compacted file, deletes parts
            writer.compact_all(otel)
            raise FileNotFoundError(str(path))
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(reader.pq, "read_table", racing_read)
    table = reader.read_otel_table(run_dir, "otel_metrics_gauge")
    assert table.num_rows == 4
    assert calls["n"] == 2


def test_read_raises_when_file_still_missing_on_retry(tmp_path, monkeypatch):
    run_dir, otel = _run(tmp_path)
    roller = writer.TableRoller(otel / "parts", "otel_metrics_gauge")
    roller.append(_gauge_rows(1))
    roller.roll()

    def always_missing(path, *args, **kwargs):
        raise FileNotFoundError(str(path))

    monkeypatch.setattr(reader.pq, "read_table", always_missing)
    with pytest.raises(FileNotFoundError):
        reader.read_otel_table(run_dir, "otel_metrics_gauge")


def test_missing_table_reads_as_empty_typed_table(tmp_path):
    run_dir, _ = _run(tmp_path)
    t = reader.read_otel_table(run_dir, "otel_traces")
    assert t.num_rows == 0
    assert t.schema.equals(schema.arrow_schema("otel_traces"))


def test_compact_all_merges_in_order_and_removes_parts(tmp_path):
    run_dir, otel = _run(tmp_path)
    roller = writer.TableRoller(otel / "parts", "otel_metrics_gauge")
    for start in (0, 100, 200):
        roller.append(_gauge_rows(3, start=start))
        roller.roll()
    counts = writer.compact_all(otel)
    assert counts == {"otel_metrics_gauge": 9}
    assert not (otel / "parts").exists()
    table = reader.read_otel_table(run_dir, "otel_metrics_gauge")
    times = pc.cast(table["TimeUnix"], pa.int64()).to_pylist()
    assert times == [0, 1, 2, 100, 101, 102, 200, 201, 202]


def test_compact_all_with_no_parts_is_a_noop(tmp_path):
    _, otel = _run(tmp_path)
    assert writer.compact_all(otel) == {}
    assert not list(otel.glob("*.parquet"))


def test_compress_spool_replaces_jsonl_with_zst(tmp_path):
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "metrics.jsonl").write_text('{"a":1}\n' * 1000)
    writer.compress_spool(spool)
    assert not (spool / "metrics.jsonl").exists()
    with pa.input_stream(str(spool / "metrics.jsonl.zst"), compression="zstd") as f:
        assert f.read().decode() == '{"a":1}\n' * 1000


def test_attribute_columns_lifts_keys(tmp_path):
    run_dir, otel = _run(tmp_path)
    roller = writer.TableRoller(otel / "parts", "otel_metrics_gauge")
    roller.append(_gauge_rows(2))
    roller.roll()
    t = reader.attribute_columns(
        reader.read_otel_table(run_dir, "otel_metrics_gauge"), ["rank", "gpu"]
    )
    assert t["rank"].to_pylist() == ["0", "1"]
    assert t["gpu"].to_pylist() == [None, None]


def test_read_uses_compacted_file_when_compaction_lands_between_exists_and_glob(
    tmp_path, monkeypatch
):
    run_dir, otel = _run(tmp_path)
    roller = writer.TableRoller(otel / "parts", "otel_metrics_gauge")
    roller.append(_gauge_rows(4))
    roller.roll()
    real_glob = Path.glob
    state = {"fired": False}

    def racing_glob(self, pattern, *args, **kwargs):
        if not state["fired"] and self.name == "otel_metrics_gauge":
            state["fired"] = True
            writer.compact_all(otel)  # reader already saw no compacted file
        return real_glob(self, pattern, *args, **kwargs)

    monkeypatch.setattr(Path, "glob", racing_glob)
    table = reader.read_otel_table(run_dir, "otel_metrics_gauge")
    assert state["fired"]
    assert table.num_rows == 4
