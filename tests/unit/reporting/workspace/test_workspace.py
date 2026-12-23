import pandas as pd
import pytest

from fabricgym._reporting.roles import RoleRegistry
from fabricgym._reporting.sources import SourceRegistry, SourceSpec
from fabricgym._reporting.workspace.workspace import SqlWorkspace
from tests.unit.reporting.workspace.conftest import T0_NS, finished_run, live_run, write_gauge

pytestmark = pytest.mark.unit
chdb = pytest.importorskip("chdb.session")


@pytest.fixture
def session():
    s = chdb.Session()
    yield s
    s.close()


def _csv(session, sql):
    return str(session.query(sql + " FORMAT CSV")).strip().splitlines()


def _tree(tmp_path):
    a = finished_run(
        tmp_path,
        "2026-10-01T10-00-00",
        tags={"workload": "demo"},
        timeseries=pd.DataFrame(
            {"metric": ["rx"], "timestamp": [1], "value": [2.0], "node": ["s"], "interface": ["e"]}
        ),
        artifacts={"t1_qp": pd.DataFrame({"qp": [7]})},
    )
    write_gauge(a, {"system.gpu.utilization": [(T0_NS, 0.5, {"gpu": "0"})]}, compact=True)
    b = live_run(tmp_path, "2026-10-02T10-00-00")
    write_gauge(b, {"system.gpu.utilization": [(T0_NS, 0.9, {"gpu": "0"})]})
    return a, b


def _registries(calls):
    sources = SourceRegistry()

    def build(loader):
        calls.append(1)
        return pd.DataFrame({"v": [1]})

    sources.register(SourceSpec(name="demo.thing", builder=build))
    return sources, RoleRegistry()


def test_every_schema_carries_run_id(tmp_path, session):
    _tree(tmp_path)
    sources, roles = _registries([])
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    ws.build(session, ws.snapshot(None))
    assert _csv(session, "SELECT run_id, Value FROM otel.otel_metrics_gauge ORDER BY run_id") == [
        '"2026-10-01T10-00-00",0.5',
        '"2026-10-02T10-00-00",0.9',
    ]
    assert _csv(session, "SELECT run_id, state FROM run.runs ORDER BY run_id") == [
        '"2026-10-01T10-00-00","finished"',
        '"2026-10-02T10-00-00","live"',
    ]
    assert _csv(session, "SELECT run_id, metric FROM run.timeseries") == [
        '"2026-10-01T10-00-00","rx"'
    ]
    assert _csv(session, "SELECT run_id, trial, qp FROM run.artifacts_qp") == [
        '"2026-10-01T10-00-00","t1",7'
    ]
    assert _csv(session, "SELECT run_id, v FROM source.demo_thing") == ['"2026-10-01T10-00-00",1']


def test_rebuild_with_same_fingerprint_does_not_rerun_builders(tmp_path, session):
    _tree(tmp_path)
    calls: list[int] = []
    sources, roles = _registries(calls)
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    ws.build(session, ws.snapshot(None))
    ws.build(session, ws.snapshot(None))
    assert calls == [1]


def test_a_new_run_appears_on_the_next_build(tmp_path, session):
    _tree(tmp_path)
    sources, roles = _registries([])
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    ws.build(session, ws.snapshot(None))
    finished_run(tmp_path, "2026-10-03T10-00-00", tags={"workload": "demo"})
    ws.build(session, ws.snapshot(None))
    assert _csv(session, "SELECT count() FROM run.runs") == ["3"]
    assert _csv(session, "SELECT count() FROM source.demo_thing") == ["2"]


def test_scope_limits_every_schema(tmp_path, session):
    _tree(tmp_path)
    sources, roles = _registries([])
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    ws.build(session, ws.snapshot(["2026-10-02T10-00-00"]))
    assert _csv(session, "SELECT DISTINCT run_id FROM otel.otel_metrics_gauge") == [
        '"2026-10-02T10-00-00"'
    ]
    assert _csv(session, "SELECT count() FROM run.runs") == ["1"]


def test_empty_tree_builds_queryable_empty_schemas(tmp_path, session):
    ws = SqlWorkspace(tmp_path, source_registry=SourceRegistry(), role_registry=RoleRegistry())
    ws.build(session, ws.snapshot(None))
    assert _csv(session, "SELECT count() FROM otel.otel_logs") == ["0"]
    assert _csv(session, "SELECT count() FROM run.runs") == ["0"]
    assert _csv(session, "SELECT count() FROM run.timeseries") == ["0"]


def test_describe_and_tables_for(tmp_path, session):
    a, _ = _tree(tmp_path)
    sources, roles = _registries([])
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    entries = ws.snapshot(None)
    ws.build(session, entries)
    infos = {(t.schema, t.name): t for t in ws.describe(session)}
    assert ("otel", "otel_metrics_gauge") in infos
    assert infos[("run", "runs")].columns[0] == ("run_id", "Nullable(String)")
    assert ("source", "demo_thing") in infos
    finished = next(e for e in entries if e.run_id == "2026-10-01T10-00-00")
    assert {
        "otel.otel_metrics_gauge",
        "run.runs",
        "run.timeseries",
        "run.artifacts_qp",
        "source.demo_thing",
    } <= ws.tables_for(finished)
    assert "otel.otel_logs" not in ws.tables_for(finished)


def test_malformed_artifact_leaves_only_that_run_out(tmp_path, session):
    _tree(tmp_path)
    bad = finished_run(
        tmp_path,
        "2026-10-03T10-00-00",
        tags={"workload": "demo"},
        artifacts={"t1_qp": pd.DataFrame({"qp": [1]})},
    )
    (bad / "artifacts" / "t1_qp.csv").write_bytes(b"")
    sources, roles = _registries([])
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    ws.build(session, ws.snapshot(None))
    assert _csv(session, "SELECT run_id FROM run.artifacts_qp") == ['"2026-10-01T10-00-00"']
    assert _csv(session, "SELECT count() FROM source.demo_thing") == ["2"]
    notes = {(t.schema, t.name): t.note for t in ws.describe(session)}
    assert "2026-10-03T10-00-00" in (notes[("run", "artifacts")] or "")


def test_errors_accumulate_per_run_and_all_failed_table_is_listed(tmp_path, session):
    for rid in ("2026-10-01T10-00-00", "2026-10-02T10-00-00"):
        finished_run(tmp_path, rid, tags={"workload": "demo"})
    sources = SourceRegistry()

    def boom(loader):
        raise RuntimeError("nope")

    sources.register(SourceSpec(name="demo.broken", builder=boom))
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=RoleRegistry())
    ws.build(session, ws.snapshot(None))
    info = next(t for t in ws.describe(session) if (t.schema, t.name) == ("source", "demo_broken"))
    assert info.columns == []
    assert "2026-10-01T10-00-00" in info.note and "2026-10-02T10-00-00" in info.note


def test_role_adapter_error_flows_into_notes(tmp_path, session, monkeypatch):
    from fabricgym._reporting.roles import RoleSpec
    from fabricgym._reporting.schema import TableSchema
    from fabricgym._reporting.workspace import workspace as wsmod
    from fabricgym._reporting.workspace.registry_tables import RegistryTables

    finished_run(tmp_path, "2026-10-01T10-00-00", tags={"workload": "demo"})
    monkeypatch.setattr(
        wsmod,
        "registry_tables",
        lambda *a, **k: RegistryTables(
            errors={"role.thing": "KeyError: 'x'"}, attempted={"role.thing"}
        ),
    )
    roles = RoleRegistry()
    roles.register(RoleSpec(name="thing", version="1", schema=TableSchema([])))
    ws = SqlWorkspace(tmp_path, source_registry=SourceRegistry(), role_registry=roles)
    ws.build(session, ws.snapshot(None))
    info = next(t for t in ws.describe(session) if (t.schema, t.name) == ("role", "thing"))
    assert "2026-10-01T10-00-00: KeyError" in info.note


def test_source_table_info_carries_grain(tmp_path, session):
    finished_run(tmp_path, "2026-10-01T10-00-00", tags={"workload": "demo"})
    sources = SourceRegistry()
    sources.register(
        SourceSpec(
            name="demo.trials", builder=lambda loader: pd.DataFrame({"v": [1]}), grain="trial"
        )
    )
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=RoleRegistry())
    ws.build(session, ws.snapshot(None))
    info = next(t for t in ws.describe(session) if (t.schema, t.name) == ("source", "demo_trials"))
    assert info.grain == "trial"
    runs = next(t for t in ws.describe(session) if (t.schema, t.name) == ("run", "runs"))
    assert runs.grain is None


def test_timeseries_nulls_read_as_null_not_zero(tmp_path, session):
    # The exporter's float64 NaN lands in Parquet as a null.
    finished_run(
        tmp_path,
        "r",
        timeseries=pd.DataFrame(
            {
                "metric": ["rx"] * 3,
                "timestamp": [1, 2, 3],
                "value": [1.0, float("nan"), 3.0],
                "node": ["s"] * 3,
                "interface": ["e"] * 3,
            }
        ),
    )
    ws = SqlWorkspace(tmp_path, source_registry=SourceRegistry(), role_registry=RoleRegistry())
    ws.build(session, ws.snapshot(None))
    assert _csv(session, "SELECT value FROM run.timeseries ORDER BY timestamp") == [
        "1",
        "\\N",
        "3",
    ]
    # A file without the label columns still reads them as empty strings, not null.
    assert _csv(session, "SELECT DISTINCT qdisc FROM run.timeseries") == ['""']


def test_the_workspace_reads_the_runs_directory_it_is_given(tmp_path, session):
    finished_run(tmp_path / "runs", "r")
    ws = SqlWorkspace(
        tmp_path / "runs", source_registry=SourceRegistry(), role_registry=RoleRegistry()
    )
    assert ws.runs_dir == tmp_path / "runs"
    assert [e.run_id for e in ws.snapshot(None)] == ["r"]


_ALL = {"registry", "artifacts"}


@pytest.mark.parametrize(
    ("sql", "needs"),
    [
        ("SELECT * FROM run.runs", set()),
        ("SELECT * FROM run.timeseries JOIN otel.otel_logs USING run_id", set()),
        # A bare string names no table: OTel attribute keys and values often
        # read "source" or "role".
        ("SELECT 'source.x', 'run.artifacts_qp' FROM run.runs", set()),
        ("SELECT 'source' AS s", set()),
        ("SELECT 'ROLE' AS s", set()),
        ("SELECT 'artifacts_qp' AS s", set()),
        ("SELECT * FROM otel.otel_logs WHERE LogAttributes['source'] = 'x'", set()),
        ("SELECT * FROM otel.otel_logs WHERE ServiceName = 'role'", set()),
        ("SELECT * FROM otel.otel_logs WHERE Body LIKE 'artifacts_%'", set()),
        ("SELECT * FROM otel.otel_logs WHERE Body LIKE 'source.%'", set()),
        ("SELECT 'sources', 'my artifacts_qp', 'it''s' FROM run.runs", set()),
        ("SELECT 'hasColumnInTable(''otel'', ''x'', ''y'')' AS s", set()),
        ("SELECT 1 -- hasColumnInTable('source', 'x', 'v')", set()),
        # A name-taking function with constant string arguments builds what
        # they name; anything computed builds every lazy part.
        ("SELECT hasColumnInTable('source', 'demo_thing', 'v')", {"source.demo_thing"}),
        ("SELECT hasColumnInTable('source', 'Demo_Thing', 'v')", {"source.demo_thing"}),
        ("SELECT hasColumnInTable('otel', 'otel_logs', 'Body')", set()),
        ("SELECT hasColumnInTable('run', 'artifacts_qp', 'qp')", {"artifacts"}),
        ("SELECT HASCOLUMNINTABLE('role', 't', 'c')", {"role.t"}),
        ("SELECT joinGet('source.demo_thing', 'v', 1)", {"source.demo_thing"}),
        ("SELECT joinGet('run.artifacts_qp', 'v', 1)", {"artifacts"}),
        ("SELECT joinGetOrNull(concat('ru', 'n'), 'v', 1)", _ALL),
        ("SELECT hasColumnInTable('source', {t:String}, 'v')", _ALL),
        ("SELECT hasColumnInTable('source')", _ALL),  # not the documented arity
        ("SELECT hasColumnInTable('h', 'u', 'p', 'source', 't', 'c')", {"source.t"}),
        ("SELECT hasColumnInTable('source', 't', concat('c', 'd'))", {"source.t"}),
        ("SELECT hasColumnInTable(lower('SOURCE'), 't', 'c')", _ALL),
        ("SELECT joinGet('source.t', 'v', toUInt32(run_id))", {"source.t"}),
        ("SELECT joinGet(t, 'v', 1)", _ALL),
        ("SELECT pgTableIsVisible(1)", _ALL),
        ("SELECT 1 -- source.x run.artifacts_qp\nFROM run.runs", set()),
        ("SELECT /* role.y */ 1", set()),
        ("SELECT * FROM source.demo_thing", {"source.demo_thing"}),
        ("SELECT * FROM role . thing", {"role.thing"}),
        ('SELECT * FROM "source".`demo_thing`', {"source.demo_thing"}),
        ("SELECT * FROM ROLE.Thing", {"role.thing"}),
        ("SELECT * FROM source.a JOIN role.b USING run_id", {"source.a", "role.b"}),
        ("SELECT * FROM run.artifacts_qp", {"artifacts"}),
        ("SELECT * FROM run.`artifacts_qp`", {"artifacts"}),
        ("SELECT * FROM system.tables", _ALL),
        ("SELECT * FROM INFORMATION_SCHEMA.tables", _ALL),
    ],
)
def test_query_needs_reads_code_not_strings_or_comments(sql, needs):
    from fabricgym._reporting.workspace.workspace import query_needs

    assert query_needs(sql) == needs


def test_needs_for_tables_names_registry_tables_one_by_one():
    from fabricgym._reporting.workspace.workspace import needs_for_tables

    assert needs_for_tables(["otel.otel_logs", "run.runs"]) == set()
    assert needs_for_tables(["source.Demo_Thing", "role.r", "run.artifacts_qp"]) == {
        "source.demo_thing",
        "role.r",
        "artifacts",
    }


def _per_table_registries(calls):
    """demo.a and demo.b count their builds; demo.b provides role demo.r."""
    from fabricgym._reporting.roles import RoleBinding, RoleSpec
    from fabricgym._reporting.schema import TableSchema

    def builder(name):
        def build(loader):
            calls.append(name)
            return pd.DataFrame({"v": [1]})

        return build

    sources = SourceRegistry()
    sources.register(SourceSpec(name="demo.a", builder=builder("a")))
    sources.register(
        SourceSpec(name="demo.b", builder=builder("b"), provides=[RoleBinding("demo.r")])
    )
    roles = RoleRegistry()
    roles.register(RoleSpec(name="demo.r", version="1", schema=TableSchema([])))
    return sources, roles


def _registry_names(session):
    return _csv(
        session,
        "SELECT concat(database, '.', name) FROM system.tables "
        "WHERE database IN ('source', 'role') ORDER BY 1",
    )


def test_build_loads_only_the_registry_tables_it_is_asked_for(tmp_path, session):
    finished_run(tmp_path, "r1", tags={"workload": "demo"})
    finished_run(tmp_path, "r2", tags={"workload": "demo"})
    calls: list[str] = []
    sources, roles = _per_table_registries(calls)
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    entries = ws.snapshot(None)

    ws.build(session, entries, needs=frozenset({"source.demo_a"}))
    assert sorted(calls) == ["a", "a"]
    assert _registry_names(session) == ['"source.demo_a"']
    pending = {(t.schema, t.name): t.pending for t in ws.describe(session) if t.schema != "otel"}
    assert pending[("source", "demo_a")] is False
    assert pending[("source", "demo_b")] and pending[("role", "demo_r")]

    # A role builds through its provider; the provider's own table stays unbuilt.
    calls.clear()
    ws.build(session, entries, needs=frozenset({"role.demo_r"}))
    assert calls == ["b", "b"]
    assert _registry_names(session) == ['"role.demo_r"', '"source.demo_a"']
    pending = {(t.schema, t.name): t.pending for t in ws.describe(session) if t.schema != "otel"}
    assert pending[("source", "demo_b")] and not pending[("role", "demo_r")]

    calls.clear()
    ws.build(session, entries, needs=frozenset({"source.demo_a", "source.demo_b"}))
    assert calls == ["b", "b"]  # demo_a is already loaded
    calls.clear()
    ws.build(session, entries, needs=frozenset({"registry"}))
    assert calls == []
    assert not any(t.pending for t in ws.describe(session))
    # A name no run can build is harmless.
    ws.build(session, entries, needs=frozenset({"source.nope"}))
    assert calls == []


def test_registry_tables_are_cached_per_run_and_table_across_scopes(tmp_path, session):
    finished_run(tmp_path, "r1", tags={"workload": "demo"})
    finished_run(tmp_path, "r2", tags={"workload": "demo"})
    calls: list[str] = []
    sources, roles = _per_table_registries(calls)
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    r1 = ws.snapshot(["r1"])
    ws.build(session, r1, needs=frozenset({"source.demo_a"}))
    assert calls == ["a"]

    both = ws.snapshot(None)
    ws.build(session, both, needs=frozenset({"source.demo_b"}))
    assert sorted(calls) == ["a", "b", "b"]
    # The scope changed, so r1's demo_a table was dropped, not left stale.
    assert _registry_names(session) == ['"source.demo_b"']
    assert next(t for t in ws.describe(session) if t.name == "demo_a").pending

    calls.clear()
    ws.build(session, both, needs=frozenset({"source.demo_a"}))
    assert calls == ["a"]  # only r2's: r1's demo_a is cached
    assert _csv(session, "SELECT run_id FROM source.demo_a ORDER BY run_id") == [
        '"r1"',
        '"r2"',
    ]


def test_build_notes_are_per_run_and_table_and_survive_partial_builds(tmp_path, session):
    finished_run(tmp_path, "r1", tags={"workload": "demo"})
    finished_run(tmp_path, "r2", tags={"workload": "demo"})

    def boom(loader):
        raise RuntimeError("nope")

    sources = SourceRegistry()
    sources.register(SourceSpec(name="demo.broken", builder=boom))
    sources.register(SourceSpec(name="demo.ok", builder=lambda loader: pd.DataFrame({"v": [1]})))
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=RoleRegistry())
    entries = ws.snapshot(None)
    ws.build(session, entries, needs=frozenset({"source.demo_ok"}))
    assert ws._notes == {}
    ws.build(session, entries, needs=frozenset({"source.demo_broken"}))
    notes = ws._notes["source.demo_broken"]
    assert sorted(n.split(":")[0] for n in notes) == ["r1", "r2"]
    ws.build(session, entries, needs=frozenset({"registry"}))
    ws._built = {}  # what QueryService._reset leaves behind
    ws.build(session, entries, needs=frozenset({"registry"}))
    assert ws._notes["source.demo_broken"] == notes  # replayed, not duplicated
    broken = next(t for t in ws.describe(session) if t.name == "demo_broken")
    assert not broken.pending and broken.note.count("nope") == 2


def test_tables_for_fills_only_the_named_registry_tables(tmp_path):
    finished_run(tmp_path, "r1", tags={"workload": "demo"})
    calls: list[str] = []
    sources, roles = _per_table_registries(calls)
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    (entry,) = ws.snapshot(None)
    tables = ws.tables_for(entry, frozenset({"source.demo_a"}))
    assert "source.demo_a" in tables and "source.demo_b" not in tables
    assert calls == ["a"]
    tables = ws.tables_for(entry, frozenset({"role.demo_r"}))
    assert {"source.demo_a", "role.demo_r"} <= tables and calls == ["a", "b"]
    assert ws.tables_for(entry, frozenset({"registry"})) >= {"source.demo_b"}
    assert calls == ["a", "b", "b"]


def test_build_without_needs_leaves_lazy_schemas_unbuilt_until_asked(tmp_path, session):
    _tree(tmp_path)
    calls: list[int] = []
    sources, roles = _registries(calls)
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    entries = ws.snapshot(None)
    ws.build(session, entries, needs=frozenset())
    assert calls == []
    assert _csv(session, "SELECT count() FROM run.runs") == ["2"]
    ws.build(session, entries, needs=frozenset({"registry"}))
    assert calls == [1]
    assert _csv(session, "SELECT v FROM source.demo_thing") == ["1"]


def _raising_registry_tables(*args, **kwargs):
    raise AssertionError("describe ran the registry builders")


def _raising_artifact_frames(*args, **kwargs):
    raise AssertionError("describe read whole artifact files")


def _spec_registries():
    """A source with a schema, providing a role, whose builder must never run."""
    from fabricgym._reporting.roles import RoleBinding, RoleSpec
    from fabricgym._reporting.schema import Column, TableSchema

    def never(loader):
        raise AssertionError("a builder ran")

    sources = SourceRegistry()
    sources.register(
        SourceSpec(
            name="demo.rates",
            builder=never,
            grain="trial",
            schema=TableSchema(
                [
                    Column("port", str),
                    Column("frames", int),
                    Column("gbps", float, unit="Gbit/s"),
                    Column("up", bool),
                ]
            ),
            provides=[RoleBinding("demo.link_rates")],
        )
    )
    sources.register(SourceSpec(name="other.thing", builder=never))  # not this workload's
    roles = RoleRegistry()
    roles.register(
        RoleSpec(
            name="demo.link_rates",
            version="1",
            schema=TableSchema([Column("port", str), Column("gbps", float, unit="Gbit/s")]),
        )
    )
    roles.register(RoleSpec(name="demo.unprovided", version="1", schema=TableSchema([])))
    return sources, roles


def test_describe_lists_unbuilt_lazy_tables_from_metadata_alone(tmp_path, session, monkeypatch):
    from fabricgym._reporting.workspace import workspace as wsmod

    _tree(tmp_path)
    monkeypatch.setattr(wsmod, "registry_tables", _raising_registry_tables)
    monkeypatch.setattr(wsmod, "artifact_frames", _raising_artifact_frames)
    sources, roles = _spec_registries()
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    ws.build(session, ws.snapshot(None), needs=frozenset())
    infos = {(t.schema, t.name): t for t in ws.describe(session)}

    rates = infos[("source", "demo_rates")]
    assert rates.columns == [
        ("run_id", "Nullable(String)"),
        ("port", "Nullable(String)"),
        ("frames", "Nullable(Int64)"),
        ("gbps", "Nullable(Float64)"),
        ("up", "Nullable(Bool)"),
    ]
    assert rates.grain == "trial" and rates.units == {"gbps": "Gbit/s"}
    assert rates.pending and rates.note is None
    assert ("source", "other_thing") not in infos  # not eligible for workload "demo"

    role = infos[("role", "demo_link_rates")]
    assert role.columns == [
        ("run_id", "Nullable(String)"),
        ("port", "Nullable(String)"),
        ("gbps", "Nullable(Float64)"),
    ]
    assert role.units == {"gbps": "Gbit/s"} and role.grain == "trial" and role.pending
    assert ("role", "demo_unprovided") not in infos

    qp = infos[("run", "artifacts_qp")]
    assert qp.columns == [("run_id", "Nullable(String)"), ("trial", "Nullable(String)"), ("qp", "")]
    assert qp.pending
    assert not infos[("run", "runs")].pending


def test_a_source_without_a_schema_is_listed_with_run_id_until_built(tmp_path, session):
    _tree(tmp_path)
    calls: list[int] = []
    sources, roles = _registries(calls)
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    entries = ws.snapshot(None)
    ws.build(session, entries, needs=frozenset())
    info = next(t for t in ws.describe(session) if (t.schema, t.name) == ("source", "demo_thing"))
    assert info.columns == [("run_id", "Nullable(String)")] and info.pending
    assert calls == []
    ws.build(session, entries, needs=frozenset({"registry"}))
    info = next(t for t in ws.describe(session) if (t.schema, t.name) == ("source", "demo_thing"))
    assert info.columns == [("run_id", "Nullable(String)"), ("v", "Nullable(Int64)")]
    assert not info.pending


def test_core_sources_list_their_builder_columns_unbuilt(tmp_path, session):
    from fabricgym._reporting.tables import TABLE_COLUMNS, default_source_registry

    finished_run(tmp_path, "r", tags={"workload": "demo"})
    ws = SqlWorkspace(
        tmp_path, source_registry=default_source_registry, role_registry=RoleRegistry()
    )
    ws.build(session, ws.snapshot(None), needs=frozenset())
    infos = {(t.schema, t.name): t for t in ws.describe(session)}
    pfc = infos[("source", "fabricgym_pfc_totals")]
    assert [c for c, _ in pfc.columns] == ["run_id", *TABLE_COLUMNS["pfc_totals"]]
    assert pfc.pending and pfc.grain == "run"


def test_spec_types_match_what_the_built_table_reports(tmp_path, session):
    from fabricgym._reporting.roles import RoleBinding, RoleSpec
    from fabricgym._reporting.schema import Column, TableSchema

    finished_run(tmp_path, "r", tags={"workload": "demo"})
    schema = TableSchema(
        [Column("port", str), Column("frames", int), Column("gbps", float), Column("up", bool)]
    )
    sources = SourceRegistry()
    sources.register(
        SourceSpec(
            name="demo.rates",
            builder=lambda loader: pd.DataFrame(
                {"port": ["e1"], "frames": [3], "gbps": [1.5], "up": [True]}
            ),
            schema=schema,
            provides=[RoleBinding("demo.link_rates")],
        )
    )
    roles = RoleRegistry()
    roles.register(RoleSpec(name="demo.link_rates", version="1", schema=schema))
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    entries = ws.snapshot(None)
    ws.build(session, entries, needs=frozenset())
    static = {(t.schema, t.name): t.columns for t in ws.describe(session) if t.schema != "otel"}
    ws.build(session, entries, needs=frozenset({"registry"}))
    built = {(t.schema, t.name): t.columns for t in ws.describe(session) if t.schema != "otel"}
    for key in (("source", "demo_rates"), ("role", "demo_link_rates")):
        assert static[key] == built[key]


def test_an_ambiguous_role_is_noted_without_building(tmp_path, session):
    from fabricgym._reporting.roles import RoleBinding, RoleSpec
    from fabricgym._reporting.schema import TableSchema

    finished_run(tmp_path, "r", tags={"workload": "demo"})

    def never(loader):
        raise AssertionError("a builder ran")

    sources = SourceRegistry()
    for name in ("demo.a", "demo.b"):
        sources.register(SourceSpec(name=name, builder=never, provides=[RoleBinding("demo.x")]))
    roles = RoleRegistry()
    roles.register(RoleSpec(name="demo.x", version="1", schema=TableSchema([])))
    ws = SqlWorkspace(tmp_path, source_registry=sources, role_registry=roles)
    ws.build(session, ws.snapshot(None), needs=frozenset())
    info = next(t for t in ws.describe(session) if (t.schema, t.name) == ("role", "demo_x"))
    assert info.columns == [] and "r: AmbiguousRoleError" in (info.note or "")
