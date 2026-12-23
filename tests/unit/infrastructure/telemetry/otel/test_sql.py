from pathlib import Path
from typing import Any

import pytest

from fabricgym._infrastructure.telemetry.otel import writer
from fabricgym._infrastructure.telemetry.otel.mapping import map_request
from fabricgym._infrastructure.telemetry.otel.reader import otel_dir

pytestmark = pytest.mark.unit
chdb = pytest.importorskip("chdb")

from fabricgym._infrastructure.telemetry.otel.sql import otel_sql_session  # noqa: E402


def _write_run(root: Path, name: str, case: str, compact: bool) -> Path:
    run_dir = root / name
    parts = otel_dir(run_dir) / "parts"
    parts.mkdir(parents=True)
    req: dict[str, Any] = {
        "resourceMetrics": [
            {
                "resource": {"attributes": [{"key": "run.case", "value": {"stringValue": case}}]},
                "scopeMetrics": [
                    {
                        "scope": {},
                        "metrics": [
                            {
                                "name": "train.epoch.duration",
                                "gauge": {
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": "1791249944486852001",
                                            "asDouble": 2.0,
                                            "attributes": [
                                                {"key": "rank", "value": {"intValue": "0"}}
                                            ],
                                        }
                                    ]
                                },
                            }
                        ],
                    }
                ],
            }
        ]
    }
    roller = writer.TableRoller(parts, "otel_metrics_gauge")
    roller.append(map_request("metrics", req)["otel_metrics_gauge"])
    roller.roll()
    if compact:
        writer.compact_all(otel_dir(run_dir))
    return run_dir


def test_cross_run_views_keep_ns_and_run_dashboard_style_sql(tmp_path):
    a = _write_run(tmp_path, "a", "case_a", compact=True)
    b = _write_run(tmp_path, "b", "case_b", compact=False)  # live parts
    s = otel_sql_session([a, b])
    try:
        out = (
            str(
                s.query(
                    "SELECT ResourceAttributes['run.case'] AS c, "
                    "toUnixTimestamp64Nano(TimeUnix) AS t, "
                    "toUInt32(Attributes['rank']) AS r "
                    "FROM otel.otel_metrics_gauge ORDER BY c FORMAT CSV"
                )
            )
            .strip()
            .splitlines()
        )
        assert out == ['"case_a",1791249944486852001,0', '"case_b",1791249944486852001,0']
        assert str(s.query("SELECT count() FROM otel.otel_logs FORMAT CSV")).strip() == "0"
    finally:
        s.close()  # chDB allows one live session per process


def test_table_only_one_run_has_unions_just_that_run(tmp_path):
    a = _write_run(tmp_path, "a", "case_a", compact=True)
    empty = tmp_path / "empty"
    empty.mkdir()
    s = otel_sql_session([empty, a])
    try:
        n = str(s.query("SELECT count() FROM otel.otel_metrics_gauge FORMAT CSV")).strip()
        assert n == "1"
        assert str(s.query("SELECT count() FROM otel.otel_traces FORMAT CSV")).strip() == "0"
    finally:
        s.close()


def test_table_no_run_has_is_empty_with_pinned_types(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    s = otel_sql_session([empty])
    try:
        cols = str(
            s.query(
                "SELECT type FROM system.columns WHERE database='otel' "
                "AND table='otel_metrics_gauge' AND name='TimeUnix' FORMAT CSV"
            )
        ).strip()
        assert cols.startswith('"DateTime64(9')
        assert str(s.query("SELECT count() FROM otel.otel_metrics_gauge FORMAT CSV")).strip() == "0"
    finally:
        s.close()


def test_no_run_dirs_all_tables_empty():
    s = otel_sql_session([])
    try:
        assert str(s.query("SELECT count() FROM otel.otel_logs FORMAT CSV")).strip() == "0"
    finally:
        s.close()


@pytest.mark.parametrize("name", ["exp*", "exp?", "exp{1,2}", "exp}"])
def test_run_dir_with_glob_characters_is_refused(tmp_path, name):
    bad = _write_run(tmp_path / name, "r", "case_bad", compact=True)
    with pytest.raises(ValueError, match="glob characters"):
        otel_sql_session([bad])
    # Refused before any session opened: the process can still open one.
    good = _write_run(tmp_path / "plain", "r", "case_good", compact=True)
    otel_sql_session([good]).close()


from fabricgym._infrastructure.telemetry.otel.schema import columns  # noqa: E402
from fabricgym._infrastructure.telemetry.otel.sql import (  # noqa: E402
    glob_chars_in,
    has_otel_table,
    otel_source,
    otel_table_ddl,
    quote_literal,
)


def _column_names(session, database: str, table: str) -> list[str]:
    out = str(
        session.query(
            f"SELECT name FROM system.columns WHERE database='{database}' "
            f"AND table='{table}' ORDER BY position FORMAT CSV"
        )
    )
    return [line.strip('"') for line in out.strip().splitlines()]


def test_session_views_keep_exactly_the_pinned_columns(tmp_path):
    a = _write_run(tmp_path, "a", "case_a", compact=True)
    s = otel_sql_session([a])
    try:
        names = _column_names(s, "otel", "otel_metrics_gauge")
        assert names == [c.name for c in columns("otel_metrics_gauge")]
        assert "run_id" not in names
    finally:
        s.close()


def test_ddl_with_run_ids_prepends_run_id_to_every_row(tmp_path):
    a = _write_run(tmp_path, "a", "case_a", compact=True)
    b = _write_run(tmp_path, "b", "case_b", compact=False)
    s = chdb.session.Session()
    try:
        s.query("CREATE DATABASE IF NOT EXISTS w")
        for stmt in otel_table_ddl("w", "otel_metrics_gauge", [a, b], run_ids=["run-a", "run-b"]):
            s.query(stmt)
        out = (
            str(
                s.query(
                    "SELECT run_id, ResourceAttributes['run.case'] FROM w.otel_metrics_gauge "
                    "ORDER BY run_id FORMAT CSV"
                )
            )
            .strip()
            .splitlines()
        )
        assert out == ['"run-a","case_a"', '"run-b","case_b"']
        assert _column_names(s, "w", "otel_metrics_gauge")[0] == "run_id"
    finally:
        s.close()


def test_ddl_for_no_data_is_an_empty_table_with_run_id(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    s = chdb.session.Session()
    try:
        s.query("CREATE DATABASE IF NOT EXISTS w")
        for stmt in otel_table_ddl("w", "otel_logs", [empty], run_ids=["e"]):
            s.query(stmt)
        assert _column_names(s, "w", "otel_logs")[0] == "run_id"
        assert str(s.query("SELECT count() FROM w.otel_logs FORMAT CSV")).strip() == "0"
    finally:
        s.close()


def test_ddl_rebuild_switches_an_empty_table_to_a_view(tmp_path):
    run = tmp_path / "r"
    run.mkdir()
    s = chdb.session.Session()
    try:
        s.query("CREATE DATABASE IF NOT EXISTS w")
        for stmt in otel_table_ddl("w", "otel_metrics_gauge", [run], run_ids=["r"]):
            s.query(stmt)
        _write_run(tmp_path, "r2", "case_r", compact=False)
        for stmt in otel_table_ddl(
            "w", "otel_metrics_gauge", [run, tmp_path / "r2"], run_ids=["r", "r2"]
        ):
            s.query(stmt)
        assert str(s.query("SELECT count() FROM w.otel_metrics_gauge FORMAT CSV")).strip() == "1"
    finally:
        s.close()


def test_run_id_and_path_with_quotes_and_spaces_are_quoted(tmp_path):
    run = _write_run(tmp_path / "it's a dir", "r", "case_q", compact=True)
    s = chdb.session.Session()
    try:
        s.query("CREATE DATABASE IF NOT EXISTS w")
        for stmt in otel_table_ddl("w", "otel_metrics_gauge", [run], run_ids=["o'clock"]):
            s.query(stmt)
        assert (
            str(s.query("SELECT run_id FROM w.otel_metrics_gauge FORMAT CSV")).strip()
            == '"o\'clock"'
        )
    finally:
        s.close()


def test_ddl_rejects_mismatched_run_ids(tmp_path):
    with pytest.raises(ValueError, match="one to one"):
        otel_table_ddl("w", "otel_logs", [tmp_path], run_ids=["a", "b"])


def test_helpers(tmp_path):
    a = _write_run(tmp_path, "a", "case_a", compact=False)
    assert has_otel_table(a, "otel_metrics_gauge")
    assert not has_otel_table(a, "otel_logs")
    assert otel_source(a, "otel_logs") is None
    assert otel_source(a, "otel_metrics_gauge").endswith("part-*.parquet")
    assert glob_chars_in(a) == []
    assert glob_chars_in(tmp_path / "x*{" / "r") == ["*", "{"]
    assert quote_literal("a'b\\c") == "a\\'b\\\\c"
