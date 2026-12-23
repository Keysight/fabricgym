"""Failure behaviour of the per-run collector against real Docker."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from fabricgym._application.exceptions import TelemetryError
from fabricgym._config.settings import OtelSettings
from fabricgym._infrastructure.telemetry.otel import OtelCollection, OtelConfigError
from fabricgym._infrastructure.telemetry.otel.reader import read_otel_table
from fabricgym._infrastructure.telemetry.otel.schema import (
    DATA_TABLES,
    SIGNALS,
    arrow_schema,
    render_ddl,
)
from tests.integration.otel.conftest import (  # noqa: F401 - pytestmark applies the markers
    ClickHouse,
    ch_sink,
    new_run_dir,
    post,
    post_retrying,
    pytestmark,
    start_collection,
)
from tests.integration.otel.otel_requests import forwarder_like_requests

T0 = 1_791_249_944_000_000_000


def _container_exists(name: str) -> bool:
    return subprocess.run(["docker", "inspect", name], capture_output=True).returncode == 0


def test_idle_run_has_no_tables(tmp_path: Path) -> None:
    run_dir = new_run_dir(tmp_path)
    otel = start_collection(run_dir)
    report = otel.stop()
    assert report.manifest_block["tables"] == {}
    signals = report.manifest_block["signals"]
    assert set(signals) == set(SIGNALS)
    for counts in signals.values():
        assert counts == {"accepted": 0, "spooled": 0, "decoded": 0, "refused": 0}
    for table in DATA_TABLES:
        empty = read_otel_table(run_dir, table)
        assert empty.num_rows == 0
        assert empty.schema == arrow_schema(table)
    assert not _container_exists(otel.container_name)


def test_collector_killed_mid_run_fails_stop(tmp_path: Path) -> None:
    run_dir = new_run_dir(tmp_path)
    otel = start_collection(run_dir, sync_timeout_s=3)
    subprocess.run(["docker", "kill", otel.container_name], capture_output=True, check=True)
    with pytest.raises(TelemetryError):
        otel.stop()
    assert not _container_exists(otel.container_name)


def test_sink_outage_mid_run_warns_and_never_duplicates(
    tmp_path: Path, clickhouse: ClickHouse
) -> None:
    clickhouse.apply_ddl("outage")
    run_dir = new_run_dir(tmp_path)
    sink = ch_sink(
        clickhouse,
        "outage",
        sending_queue={"queue_size": 2},
        retry_on_failure={
            "enabled": True,
            "initial_interval": "1s",
            "max_interval": "1s",
            "max_elapsed_time": "3s",
        },
    )
    otel = start_collection(run_dir, sinks=[sink], sink_drain_timeout_s=5)
    requests = forwarder_like_requests(["case_a", "case_b", "case_c"], T0)
    expected = 0
    try:
        clickhouse.stop_container()
        for _ in range(5):
            for request in requests["metrics"]:
                # Retries on non-2xx like a real forwarder: a sink in the ingest path would duplicate.
                assert post_retrying(otel.endpoint, "metrics", request) == (200, 1)
        otel.sync()
        expected = otel.read("otel_metrics_gauge").num_rows
        report = otel.stop()
    except BaseException:
        otel.abort()
        raise
    finally:
        clickhouse.start_container()
    assert report.warnings, "a dead sink must be recorded as a warning"
    assert read_otel_table(run_dir, "otel_metrics_gauge").num_rows == expected
    single = sum(
        len(m["gauge"]["dataPoints"])
        for r in requests["metrics"]
        for rm in r["resourceMetrics"]
        for sm in rm["scopeMetrics"]
        for m in sm["metrics"]
        if "gauge" in m
    )
    assert expected == 5 * single  # every post exactly once: no retry duplicates


def test_sink_receives_every_spooled_item_on_normal_stop(
    tmp_path: Path, clickhouse: ClickHouse
) -> None:
    clickhouse.apply_ddl("drain")
    run_dir = new_run_dir(tmp_path)
    otel = start_collection(run_dir, sinks=[ch_sink(clickhouse, "drain")])
    try:
        for request in forwarder_like_requests(["case_a"], T0)["metrics"]:
            assert post(otel.endpoint, "metrics", request) == 200
        report = otel.stop()
    except BaseException:
        otel.abort()
        raise
    assert report.warnings == ()
    ours = read_otel_table(run_dir, "otel_metrics_gauge").num_rows
    theirs = int(clickhouse.query("SELECT count() FROM drain.otel_metrics_gauge").strip())
    assert ours == theirs > 0


def test_unreachable_sink_is_error_before_start(tmp_path: Path, clickhouse: ClickHouse) -> None:
    run_dir = new_run_dir(tmp_path)
    sink = ch_sink(clickhouse, "x").model_copy(update={"preflight": "127.0.0.1:1"})
    otel = OtelCollection(run_dir=run_dir, run_id=run_dir.name, settings=OtelSettings(sinks=[sink]))
    with pytest.raises(OtelConfigError, match="unreachable"):
        otel.start()
    assert not _container_exists(otel.container_name)


def test_wrong_schema_sink_is_error_before_start(tmp_path: Path, clickhouse: ClickHouse) -> None:
    ddl = render_ddl("wrongschema")
    seconds = ddl.replace("`TimeUnix` DateTime64(9)", "`TimeUnix` DateTime")
    assert seconds != ddl  # the replacement must actually change the schema
    clickhouse.apply_ddl("wrongschema", ddl=seconds)
    run_dir = new_run_dir(tmp_path)
    otel = OtelCollection(
        run_dir=run_dir,
        run_id=run_dir.name,
        settings=OtelSettings(sinks=[ch_sink(clickhouse, "wrongschema")]),
    )
    with pytest.raises(OtelConfigError, match="expected DateTime64\\(9\\), found DateTime"):
        otel.start()
    assert not _container_exists(otel.container_name)


def test_invalid_exporter_config_is_error_before_start(
    tmp_path: Path, clickhouse: ClickHouse
) -> None:
    clickhouse.apply_ddl("badcfg")
    run_dir = new_run_dir(tmp_path)
    otel = OtelCollection(
        run_dir=run_dir,
        run_id=run_dir.name,
        settings=OtelSettings(sinks=[ch_sink(clickhouse, "badcfg", bogus_field=1)]),
    )
    with pytest.raises(OtelConfigError, match="invalid"):
        otel.start()
    assert not _container_exists(otel.container_name)
