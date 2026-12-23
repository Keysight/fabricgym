import pytest

from fabricgym import reporting, telemetry, testing

pytestmark = pytest.mark.unit


def test_repeated_write_gauge_calls_accumulate(tmp_path):
    run = testing.finished_run(tmp_path, "r1")
    testing.write_gauge(run, {"m": [(testing.T0_NS, 1.0, {})]}, resource={"host.name": "h1"})
    testing.write_gauge(run, {"m": [(testing.T0_NS, 2.0, {})]}, resource={"host.name": "h2"})

    table = telemetry.attribute_columns(
        telemetry.read_otel_table(run, "otel_metrics_gauge"),
        ["host.name"],
        column="ResourceAttributes",
    )
    assert sorted(table["host.name"].to_pylist()) == ["h1", "h2"]


def test_write_after_compaction_raises(tmp_path):
    run = testing.finished_run(tmp_path, "r1")
    testing.write_gauge(run, {"m": [(testing.T0_NS, 1.0, {})]})
    testing.write_logs(run, [(testing.T0_NS, "INFO", "first")])
    testing.write_spans(run, [(testing.T0_NS, testing.T0_NS + 1, "s", "OK")])
    testing.write_logs(run, [(testing.T0_NS, "INFO", "last")], compact=True)

    # compact=True compacts every table in the run, so each is sealed against later rows
    with pytest.raises(ValueError, match="already compacted"):
        testing.write_gauge(run, {"m": [(testing.T0_NS, 2.0, {})]})
    with pytest.raises(ValueError, match="already compacted"):
        testing.write_logs(run, [(testing.T0_NS, "INFO", "later")])
    with pytest.raises(ValueError, match="already compacted"):
        testing.write_spans(run, [(testing.T0_NS, testing.T0_NS + 1, "s2", "OK")])


def _gauge_request(name, value, host):
    point = {"timeUnixNano": str(testing.T0_NS), "asDouble": value}
    return {
        "resourceMetrics": [
            {
                "resource": {"attributes": [{"key": "host.name", "value": {"stringValue": host}}]},
                "scopeMetrics": [
                    {"scope": {}, "metrics": [{"name": name, "gauge": {"dataPoints": [point]}}]}
                ],
            }
        ]
    }


def test_write_spool_decodes_plain_and_zstd_spool_files(tmp_path):
    import json

    import pyarrow as pa

    spool = tmp_path / "spool"
    spool.mkdir()
    lines = [_gauge_request("m", 1.0, "h1"), _gauge_request("m", 2.0, "h2")]
    (spool / "metrics.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
    log = {
        "resourceLogs": [
            {
                "resource": {"attributes": [{"key": "host.name", "value": {"stringValue": "h1"}}]},
                "scopeLogs": [
                    {
                        "scope": {},
                        "logRecords": [
                            {
                                "timeUnixNano": str(testing.T0_NS),
                                "severityText": "INFO",
                                "body": {"stringValue": "hi"},
                            }
                        ],
                    }
                ],
            }
        ]
    }
    with pa.CompressedOutputStream(str(spool / "logs.jsonl.zst"), "zstd") as out:
        out.write((json.dumps(log) + "\n").encode())
    run = testing.finished_run(tmp_path, "r1")

    assert testing.write_spool(run, spool) == {"metrics": 2, "logs": 1}

    gauge = telemetry.read_otel_table(run, "otel_metrics_gauge")
    assert sorted(gauge["Value"].to_pylist()) == [1.0, 2.0]
    assert telemetry.read_otel_table(run, "otel_logs")["Body"].to_pylist() == ["hi"]
    # compacted, as a finished run's tables are
    with pytest.raises(ValueError, match="already compacted"):
        testing.write_gauge(run, {"m": [(testing.T0_NS, 3.0, {})]})


def test_write_spool_refuses_a_spool_with_no_signal_files(tmp_path):
    (tmp_path / "spool").mkdir()
    run = testing.finished_run(tmp_path, "r1")
    with pytest.raises(FileNotFoundError, match="no metrics, logs or traces spool"):
        testing.write_spool(run, tmp_path / "spool")


def test_panel_types_and_check_are_public():
    panel = reporting.Panel(
        id="demo.col",
        title="Demo",
        kind="runs_column",
        sql="SELECT run_id, 1 AS value FROM otel.otel_metrics_gauge WHERE has({run_ids:Array(String)}, run_id) GROUP BY run_id",
        requires=reporting.Requires(tables=("otel.otel_metrics_gauge",)),
    )
    assert callable(reporting.check_panel)
    assert panel.kind == "runs_column"


def test_finished_run_writes_the_current_manifest_schema_version(tmp_path):
    import json

    from fabricgym import testing
    from fabricgym._domain.schemas_v3 import MANIFEST_SCHEMA_VERSION

    run = testing.finished_run(tmp_path, "r1")
    manifest = json.loads((run / "manifest.json").read_text())
    assert manifest["schema_version"] == MANIFEST_SCHEMA_VERSION
