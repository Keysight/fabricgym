# tests/unit/reporting/workspace/test_query.py
import shutil

import pytest

from fabricgym._infrastructure.telemetry.otel import writer
from fabricgym._infrastructure.telemetry.otel.reader import otel_dir
from fabricgym._reporting.roles import RoleRegistry
from fabricgym._reporting.sources import SourceRegistry
from fabricgym._reporting.workspace.query import (
    QueryError,
    QueryService,
    bind_for_display,
    encode_params,
    new_session,
)
from fabricgym._reporting.workspace.workspace import SqlWorkspace
from tests.unit.reporting.workspace.conftest import T0_NS, live_run, write_gauge

pytestmark = pytest.mark.unit
pytest.importorskip("chdb")


def _ws(tmp_path):
    return SqlWorkspace(tmp_path, source_registry=SourceRegistry(), role_registry=RoleRegistry())


@pytest.fixture
def service(tmp_path):
    svc = QueryService(_ws(tmp_path), timeout_s=1, row_cap=5)
    yield svc
    svc.close()


def test_query_returns_arrow_with_run_id(tmp_path, service):
    run = live_run(tmp_path, "r1")
    write_gauge(run, {"m": [(T0_NS, 1.0, {})]})
    result = service.query("SELECT run_id, Value FROM otel.otel_metrics_gauge")
    assert result.table.to_pylist() == [{"run_id": "r1", "Value": 1.0}]
    assert not result.truncated


def test_params_bind_including_arrays_with_quotes(tmp_path, service):
    result = service.query(
        "SELECT has({ids:Array(String)}, 'o''k') AS hit, {n:UInt32} AS n",
        {"ids": ["o'k", "x"], "n": 3},
    )
    assert result.table.to_pylist() == [{"hit": 1, "n": 3}]


def test_guard_rejection_is_refused(service):
    with pytest.raises(QueryError) as info:
        service.query("INSERT INTO t VALUES (1)")
    assert info.value.kind == "refused" and "SELECT or WITH" in str(info.value)


def test_sql_error_is_refused_and_verbatim(service):
    with pytest.raises(QueryError) as info:
        service.query("SELECT no_such_column FROM run.runs")
    assert info.value.kind == "refused" and "no_such_column" in str(info.value)


def test_a_failed_parquet_read_does_not_break_the_next_query(tmp_path):
    # chDB 4.4 hands the query after one that failed mid-read of a Parquet file
    # a corrupt Arrow result; the next query's EXPLAIN AST must not read it as
    # an engine crash, or every query after an unreadable file restarts the engine.
    import pyarrow as pa
    import pyarrow.parquet as pq

    otel = otel_dir(live_run(tmp_path, "bad"))
    otel.mkdir(parents=True)
    pq.write_table(
        pa.table({"TimeUnix": ["not-a-time"], "MetricName": ["a"], "Value": [1.0]}),
        otel / "otel_metrics_gauge.parquet",
    )
    made = []

    def factory():
        made.append(new_session())
        return made[-1]

    svc = QueryService(_ws(tmp_path), session_factory=factory)
    try:
        with pytest.raises(QueryError) as info:
            svc.query("SELECT min(TimeUnix) AS t FROM otel.otel_metrics_gauge")
        assert info.value.kind == "refused" and "CANNOT_PARSE" in str(info.value)
        assert svc.query("SELECT count() AS n FROM run.runs").table.to_pylist() == [{"n": 1}]
        assert len(made) == 1
    finally:
        svc.close()


def test_timeout_is_timeout(service):
    with pytest.raises(QueryError) as info:
        service.query("SELECT sleep(3)")
    assert info.value.kind == "timeout"


def test_timeout_message_names_the_timeout_and_the_query(service):
    sql = "SELECT sleep(3) /* " + "y" * 300 + " */"
    with pytest.raises(QueryError) as info:
        service.query(sql)
    message = str(info.value)
    assert "1 s" in message and "SELECT sleep(3) /* yyy" in message
    assert "y" * 300 not in message  # the query is quoted to its first 200 characters


def test_row_cap_truncates(service):
    result = service.query("SELECT number FROM system.numbers LIMIT 50")
    assert result.table.num_rows == 5 and result.truncated


def test_empty_result_keeps_columns(service):
    result = service.query("SELECT run_id FROM run.runs")
    assert result.table.num_rows == 0 and result.table.schema.names == ["run_id"]


def test_compaction_race_is_retried_once(tmp_path):
    run = live_run(tmp_path, "r1")
    write_gauge(run, {"m": [(T0_NS, 1.0, {})]})
    raced = []

    def factory():
        real = new_session()

        class Racing:
            def query(self, sql, *args, **kwargs):
                if sql.startswith("SELECT * FROM (") and not raced:
                    raced.append(1)
                    writer.compact_all(otel_dir(run))  # parts vanish under the built view
                    shutil.rmtree(otel_dir(run) / "parts", ignore_errors=True)
                return real.query(sql, *args, **kwargs)

            def close(self):
                real.close()

        return Racing()

    svc = QueryService(_ws(tmp_path), session_factory=factory)
    try:
        result = svc.query("SELECT count() AS n FROM otel.otel_metrics_gauge")
        assert result.table.to_pylist() == [{"n": 1}] and raced == [1]
    finally:
        svc.close()


def test_engine_failure_restarts_the_session(tmp_path):
    made = []

    def factory():
        real = new_session()
        made.append(real)

        class Flaky:
            def query(self, sql, *args, **kwargs):
                if len(made) == 1 and sql.startswith("SELECT * FROM ("):
                    raise RuntimeError("engine gone")
                return real.query(sql, *args, **kwargs)

            def close(self):
                real.close()

        return Flaky()

    svc = QueryService(_ws(tmp_path), session_factory=factory)
    try:
        with pytest.raises(QueryError) as info:
            svc.query("SELECT 1 AS a")
        assert info.value.kind == "unavailable"
        assert svc.query("SELECT 1 AS a").table.to_pylist() == [{"a": 1}]
        # a restarted session holds no tables: the workspace must rebuild them
        assert svc.query("SELECT count() AS n FROM run.runs").table.to_pylist() == [{"n": 0}]
        assert len(made) == 2
    finally:
        svc.close()


def test_encode_and_display_binding():
    assert encode_params({"ids": ["a", "b'c"], "n": 5}) == {"ids": "['a', 'b\\'c']", "n": "5"}
    shown = bind_for_display(
        "SELECT * FROM t WHERE has({ids:Array(String)}, run_id) AND x > {n:UInt32} AND y = {missing:String}",
        {"ids": ["a"], "n": 5},
    )
    assert shown == "SELECT * FROM t WHERE has(['a'], run_id) AND x > 5 AND y = {missing:String}"


def test_close_is_idempotent(tmp_path):
    svc = QueryService(_ws(tmp_path))
    svc.query("SELECT 1 AS a")
    svc.close()
    svc.close()


def test_limits_are_coerced_to_int(tmp_path):
    svc = QueryService(_ws(tmp_path), timeout_s="7", row_cap="9")  # type: ignore[arg-type]
    try:
        assert (svc.timeout_s, svc.row_cap) == (7, 9)
        with pytest.raises(ValueError):
            QueryService(_ws(tmp_path), row_cap="5; DROP")  # type: ignore[arg-type]
    finally:
        svc.close()


def test_scalar_string_backslash_round_trips(service):
    value = r"a\tb"
    params = {"s": value}
    sql = "SELECT {s:String} AS s"
    assert service.query(sql, params).table.to_pylist() == [{"s": value}]
    assert bind_for_display(sql, params) == "SELECT 'a\\\\tb' AS s"


def test_use_after_close_is_unavailable(tmp_path):
    svc = QueryService(_ws(tmp_path))
    svc.close()
    for call in (
        lambda: svc.query("SELECT 1"),
        lambda: svc.describe(),
        lambda: svc._tables_by_run([]),
    ):
        with pytest.raises(QueryError) as info:
            call()
        assert info.value.kind == "unavailable"


def _source_service(tmp_path, calls):
    import pandas as pd

    from fabricgym._reporting.sources import SourceSpec
    from tests.unit.reporting.workspace.conftest import finished_run

    finished_run(
        tmp_path,
        "f",
        tags={"workload": "demo"},
        artifacts={"t1_qp": pd.DataFrame({"qp": [7]})},
    )
    sources = SourceRegistry()

    def build(loader):
        calls.append(1)
        return pd.DataFrame({"v": [1]})

    sources.register(SourceSpec(name="demo.thing", builder=build))
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=RoleRegistry())
    return QueryService(ws)


def test_a_query_naming_no_lazy_schema_builds_none_and_a_later_one_still_gets_it(tmp_path):
    calls: list[int] = []
    svc = _source_service(tmp_path, calls)
    try:
        assert svc.query("SELECT count() AS n FROM run.runs").table.to_pylist() == [{"n": 1}]
        assert calls == []
        rows = svc.query("SELECT run_id, v FROM source.demo_thing").table.to_pylist()
        assert rows == [{"run_id": "f", "v": 1}] and calls == [1]
        qp = svc.query("SELECT qp FROM run.artifacts_qp").table.to_pylist()
        assert qp == [{"qp": 7}]
        svc.query("SELECT count() FROM run.runs")
        assert svc.query("SELECT v FROM source.demo_thing").table.to_pylist() == [{"v": 1}]
        assert calls == [1]  # cached per run by fingerprint
    finally:
        svc.close()


def test_describe_lists_source_tables_after_a_query_that_did_not_need_them(tmp_path):
    svc = _source_service(tmp_path, [])
    try:
        svc.query("SELECT count() FROM run.runs")
        names = {(t.schema, t.name) for t in svc.describe()}
        assert ("source", "demo_thing") in names and ("run", "artifacts_qp") in names
    finally:
        svc.close()


def test_a_restart_then_a_source_query_rebuilds_it(tmp_path):
    calls: list[int] = []
    svc = _source_service(tmp_path, calls)
    try:
        svc.query("SELECT v FROM source.demo_thing")
        svc._submit(svc._reset)
        assert svc.query("SELECT v FROM source.demo_thing").table.to_pylist() == [{"v": 1}]
        svc._submit(svc._reset)
        svc.query("SELECT count() FROM run.runs")
        assert svc.query("SELECT v FROM source.demo_thing").table.to_pylist() == [{"v": 1}]
    finally:
        svc.close()


def test_tables_by_run_reports_source_tables_only_when_asked(tmp_path):
    calls: list[int] = []
    svc = _source_service(tmp_path, calls)
    try:
        assert "source.demo_thing" not in svc._tables_by_run(["f"])["f"]
        assert calls == []
        tables = svc._tables_by_run(["f"], needs=frozenset({"registry", "artifacts"}))["f"]
        assert {"source.demo_thing", "run.artifacts_qp"} <= tables
    finally:
        svc.close()


def test_describe_cold_lists_lazy_tables_without_building_them(tmp_path, monkeypatch):
    from fabricgym._reporting.workspace import workspace as wsmod

    def refuse(*args, **kwargs):
        raise AssertionError("describe built a lazy part")

    monkeypatch.setattr(wsmod, "registry_tables", refuse)
    monkeypatch.setattr(wsmod, "artifact_frames", refuse)
    calls: list[int] = []
    svc = _source_service(tmp_path, calls)
    try:
        infos = {(t.schema, t.name): t for t in svc.describe()}
        assert infos[("source", "demo_thing")].pending
        assert infos[("run", "artifacts_qp")].columns[-1] == ("qp", "")
        assert calls == []
    finally:
        svc.close()


def test_describe_reuses_filled_caches_for_real_columns_without_rebuilding(tmp_path):
    calls: list[int] = []
    svc = _source_service(tmp_path, calls)
    try:
        svc._tables_by_run(["f"], needs=frozenset({"registry", "artifacts"}))
        assert calls == [1]
        infos = {(t.schema, t.name): t for t in svc.describe()}
        thing = infos[("source", "demo_thing")]
        assert thing.columns == [("run_id", "Nullable(String)"), ("v", "Nullable(Int64)")]
        assert not thing.pending
        assert infos[("run", "artifacts_qp")].columns[-1] == ("qp", "Nullable(Int64)")
        assert calls == [1]
    finally:
        svc.close()


def test_a_raising_source_shows_its_error_only_after_a_query_builds_it(tmp_path):
    import pandas as pd

    from fabricgym._reporting.sources import SourceSpec
    from tests.unit.reporting.workspace.conftest import finished_run

    finished_run(tmp_path, "f", tags={"workload": "demo"})

    def boom(loader):
        raise RuntimeError("nope")

    sources = SourceRegistry()
    sources.register(SourceSpec(name="demo.broken", builder=boom))
    sources.register(SourceSpec(name="demo.ok", builder=lambda loader: pd.DataFrame({"v": [1]})))
    svc = QueryService(
        SqlWorkspace(tmp_path, source_registry=sources, role_registry=RoleRegistry())
    )
    try:
        before = next(t for t in svc.describe() if t.name == "demo_broken")
        assert before.note is None and before.pending
        assert svc.query("SELECT v FROM source.demo_ok").table.to_pylist() == [{"v": 1}]
        # Building demo_ok leaves demo_broken unbuilt: still pending, no error yet.
        assert next(t for t in svc.describe() if t.name == "demo_broken").pending
        with pytest.raises(QueryError, match="UNKNOWN_TABLE"):
            svc.query("SELECT v FROM source.demo_broken")  # built, and its builder raised
        after = next(t for t in svc.describe() if t.name == "demo_broken")
        assert after.note.startswith("f: SourceBuildError") and after.note.endswith(": nope")
        assert not after.pending
    finally:
        svc.close()


def test_has_column_in_table_on_a_lazy_source_table(tmp_path):
    svc = _source_service(tmp_path, [])
    try:
        sql = "SELECT hasColumnInTable('source', 'demo_thing', 'v') AS h"
        assert svc.query(sql).table.to_pylist() == [{"h": 1}]
    finally:
        svc.close()


def test_has_column_in_table_on_a_lazy_artifact_table(tmp_path):
    svc = _source_service(tmp_path, [])
    try:
        sql = "SELECT hasColumnInTable('run', 'artifacts_qp', 'qp') AS h"
        assert svc.query(sql).table.to_pylist() == [{"h": 1}]
    finally:
        svc.close()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count() AS n FROM otel.otel_logs WHERE LogAttributes['source'] = 'x'",
        "SELECT count() AS n FROM otel.otel_logs WHERE ServiceName = 'role'",
        "SELECT count() AS n FROM otel.otel_logs WHERE Body LIKE 'artifacts_%'",
        "SELECT count() AS n FROM otel.otel_logs WHERE Body LIKE 'source.%'",
    ],
)
def test_otel_queries_with_schema_like_strings_build_no_lazy_part(tmp_path, monkeypatch, sql):
    from fabricgym._reporting.workspace import workspace as wsmod

    built: list[str] = []
    for name in ("registry_tables", "artifact_frames"):
        real = getattr(wsmod, name)

        def counted(*args, _real=real, _name=name, **kwargs):
            built.append(_name)  # build() swallows a raise, so record instead
            return _real(*args, **kwargs)

        monkeypatch.setattr(wsmod, name, counted)
    calls: list[int] = []
    svc = _source_service(tmp_path, calls)
    try:
        assert svc.query(sql).table.to_pylist() == [{"n": 0}]
        assert built == [] and calls == []
    finally:
        svc.close()


def _two_source_service(tmp_path, calls):
    import pandas as pd

    from fabricgym._reporting.sources import SourceSpec
    from tests.unit.reporting.workspace.conftest import finished_run

    finished_run(tmp_path, "f", tags={"workload": "demo"})
    sources = SourceRegistry()
    for name in ("cheap", "dear"):
        sources.register(
            SourceSpec(
                name=f"demo.{name}",
                builder=lambda loader, _n=name: calls.append(_n) or pd.DataFrame({"v": [1]}),
            )
        )
    return QueryService(
        SqlWorkspace(tmp_path, source_registry=sources, role_registry=RoleRegistry())
    )


def test_a_source_query_builds_only_the_table_it_names(tmp_path):
    calls: list[str] = []
    svc = _two_source_service(tmp_path, calls)
    try:
        assert svc.query("SELECT v FROM source.demo_cheap").table.to_pylist() == [{"v": 1}]
        assert calls == ["cheap"]
        sql = "SELECT hasColumnInTable('source', 'demo_dear', 'v') AS h"
        assert svc.query(sql).table.to_pylist() == [{"h": 1}]
        assert calls == ["cheap", "dear"]
        svc.query("SELECT v FROM source.demo_cheap JOIN source.demo_dear USING run_id")
        assert calls == ["cheap", "dear"]
        # After a restart the session is empty, but the per-run cache is not.
        svc._submit(svc._reset)
        assert svc.query("SELECT v FROM source.demo_dear").table.to_pylist() == [{"v": 1}]
        assert calls == ["cheap", "dear"]
        infos = {t.name: t for t in svc.describe() if t.schema == "source"}
        assert not infos["demo_dear"].pending and not infos["demo_cheap"].pending
    finally:
        svc.close()


def _count_lazy_builds(monkeypatch) -> dict[str, int]:
    """Count calls to the workspace's lazy builders, still building for real."""
    from fabricgym._reporting.workspace import workspace as wsmod

    built = {"registry_tables": 0, "artifact_frames": 0}
    for name in built:
        real = getattr(wsmod, name)

        def counted(*args, _real=real, _name=name, **kwargs):
            built[_name] += 1
            return _real(*args, **kwargs)

        monkeypatch.setattr(wsmod, name, counted)
    return built


def test_run_list_queries_build_no_registry_or_artifact_tables(tmp_path, monkeypatch):
    # A run list reads run.runs only; source.*, role.* and run.artifacts_* are
    # built per finished run and cost seconds each on a real tree.
    built = _count_lazy_builds(monkeypatch)
    calls: list[int] = []
    svc = _source_service(tmp_path, calls)
    try:
        assert [e.run_id for e in svc.entries()] == ["f"]
        svc.query("SELECT groupUniqArray(workload) AS workloads FROM run.runs")
        assert svc.query("SELECT count() AS n FROM run.runs").table.to_pylist() == [{"n": 1}]
        svc.query("SELECT run_id, started FROM run.runs ORDER BY started DESC LIMIT 50")
        assert built == {"registry_tables": 0, "artifact_frames": 0} and calls == []
    finally:
        svc.close()


def test_each_query_naming_an_unbuilt_source_builds_registry_tables_once(tmp_path, monkeypatch):
    built = _count_lazy_builds(monkeypatch)
    calls: list[str] = []
    svc = _two_source_service(tmp_path, calls)
    try:
        svc.describe()
        assert built["registry_tables"] == 0
        svc.query("SELECT v FROM source.demo_cheap")
        assert built["registry_tables"] == 1
        svc.query("SELECT v FROM source.demo_dear")
        assert built["registry_tables"] == 2 and calls == ["cheap", "dear"]
    finally:
        svc.close()


def test_an_artifact_column_empty_in_every_row_is_queryable_as_null_strings(tmp_path):
    import pandas as pd

    from tests.unit.reporting.workspace.conftest import finished_run

    # pyarrow reads an all-empty CSV column as type null, which chDB refuses in a table.
    finished_run(
        tmp_path, "f", artifacts={"t1_qp": pd.DataFrame({"qp": [7], "Reordered Rx": [None]})}
    )
    svc = QueryService(_ws(tmp_path))
    try:
        rows = svc.query(
            "SELECT qp, `Reordered Rx` AS rx, toTypeName(`Reordered Rx`) AS t FROM run.artifacts_qp"
        )
        assert rows.table.to_pylist() == [{"qp": 7, "rx": None, "t": "Nullable(String)"}]
    finally:
        svc.close()


def test_a_table_that_failed_to_build_reports_its_build_error(tmp_path, monkeypatch):
    import pandas as pd

    from fabricgym._reporting.workspace import workspace as ws_module
    from tests.unit.reporting.workspace.conftest import finished_run

    finished_run(tmp_path, "f", artifacts={"t1_qp": pd.DataFrame({"qp": [7]})})
    real_load = ws_module.load_arrow

    def failing_load(session, name, table):
        if name.endswith("artifacts_qp"):
            raise RuntimeError("Code: 370. DB::Exception: boom in qp")
        real_load(session, name, table)

    monkeypatch.setattr(ws_module, "load_arrow", failing_load)
    svc = QueryService(_ws(tmp_path))
    try:
        with pytest.raises(QueryError) as err:
            svc.query("SELECT * FROM run.artifacts_qp")
        message = str(err.value)
        assert "UNKNOWN_TABLE" in message  # chDB's own text stays
        assert "run.artifacts_qp could not be built: " in message and "boom in qp" in message
    finally:
        svc.close()
