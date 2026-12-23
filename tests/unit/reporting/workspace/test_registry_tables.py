# tests/unit/reporting/workspace/test_registry_tables.py
import pandas as pd
import pytest

from fabricgym._reporting.roles import RoleBinding, RoleRegistry, RoleSpec
from fabricgym._reporting.schema import Column, TableSchema
from fabricgym._reporting.sources import SourceRegistry, SourceSpec
from fabricgym._reporting.workspace.catalog import scan
from fabricgym._reporting.workspace.registry_tables import registry_tables
from tests.unit.reporting.workspace.conftest import finished_run

pytestmark = pytest.mark.unit


def _registries(calls: list[str]):
    roles = RoleRegistry()
    roles.register(
        RoleSpec(
            name="demo.rates",
            version="1",
            schema=TableSchema(columns=[Column("rate_gbps", float, unit="Gbps")]),
        )
    )
    sources = SourceRegistry()

    def ok(loader):
        calls.append("ok")
        return pd.DataFrame({"rate": [1.5, 2.5]})

    def boom(loader):
        raise RuntimeError("builder exploded")

    sources.register(
        SourceSpec(
            name="demo.rates_src",
            builder=ok,
            provides=[
                RoleBinding(
                    role="demo.rates", adapt=lambda f: f.rename(columns={"rate": "rate_gbps"})
                )
            ],
        )
    )
    sources.register(SourceSpec(name="demo.broken", builder=boom))
    sources.register(SourceSpec(name="other.ignored", builder=ok))
    return sources, roles


def test_sources_and_roles_for_the_runs_workload(tmp_path):
    finished_run(tmp_path, "a", tags={"workload": "demo"})
    (entry,) = scan(tmp_path)
    calls: list[str] = []
    sources, roles = _registries(calls)
    out = registry_tables(entry, source_registry=sources, role_registry=roles)
    assert set(out.sources) == {"demo_rates_src"}
    assert out.sources["demo_rates_src"].column("run_id").to_pylist() == ["a", "a"]
    assert out.roles["demo_rates"].column("rate_gbps").to_pylist() == [1.5, 2.5]
    assert out.role_names == {"demo_rates": "demo.rates"}
    assert "builder exploded" in out.errors["source.demo_broken"]


def test_a_run_of_another_workload_gets_no_plugin_sources(tmp_path):
    finished_run(tmp_path, "a", tags={"workload": "unrelated"})
    (entry,) = scan(tmp_path)
    sources, roles = _registries([])
    out = registry_tables(entry, source_registry=sources, role_registry=roles)
    assert out.sources == {} and out.roles == {}


def test_a_raising_role_adapter_is_recorded_and_yields_no_role_table(tmp_path):
    finished_run(tmp_path, "a", tags={"workload": "demo"})
    (entry,) = scan(tmp_path)
    roles = RoleRegistry()
    roles.register(
        RoleSpec(
            name="demo.rates",
            version="1",
            schema=TableSchema(columns=[Column("rate_gbps", float, unit="Gbps")]),
        )
    )
    sources = SourceRegistry()

    def bad_adapter(frame):
        raise ValueError("adapter exploded")

    sources.register(
        SourceSpec(
            name="demo.rates_src",
            builder=lambda loader: pd.DataFrame({"rate": [1.5]}),
            provides=[RoleBinding(role="demo.rates", adapt=bad_adapter)],
        )
    )
    out = registry_tables(entry, source_registry=sources, role_registry=roles)
    assert "adapter exploded" in out.errors["role.demo_rates"]
    assert "demo_rates" not in out.roles
    assert out.role_names == {}
