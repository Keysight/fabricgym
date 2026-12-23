"""Workload declarations the Lab Setup Guide reads: drives, smoke, traffic check, site block."""

import pytest
from pydantic import BaseModel

from fabricgym._cli.run import SHARED_RUN_OPTIONS, _shared_params
from fabricgym._domain.workloads.registry import WorkloadDefinition, WorkloadRegistry
from fabricgym.workloads import Drive, SiteSettings, TrafficVerdict, traffic_flowed

pytestmark = pytest.mark.unit


def _core_registry() -> WorkloadRegistry:
    from fabricgym._infrastructure.workloads import connectivity, traffic

    reg = WorkloadRegistry()
    for mod in (connectivity, traffic):
        reg.register(mod.workload_definition)
    return reg


def test_defaults_declare_nothing():
    d = WorkloadDefinition(
        vendor="acme",
        name="t",
        description="",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,
    )
    assert d.drives == () and d.smoke is None and d.traffic_check is None
    assert d.site_settings is None


def test_site_settings_holds_block_and_model():
    class M(BaseModel):
        x: int = 1

    s = SiteSettings(block="acme", model=M)
    assert s.block == "acme" and s.model is M
    assert TrafficVerdict(flowed=True, reason="r").flowed


def test_traffic_flowed_on_throughput():
    v = traffic_flowed({"throughput_gbps": 9.4})
    assert v.flowed and "throughput_gbps" in v.reason


def test_traffic_flowed_on_sweep():
    assert traffic_flowed(
        {
            "sweep_results": [
                {"size_bytes": 1024, "busbw_gbps": 0.0},
                {"size_bytes": 2048, "busbw_gbps": 3.1},
            ]
        }
    ).flowed


def test_traffic_flowed_on_bytes():
    assert traffic_flowed({"total_data_transferred_bytes": 5}).flowed


def test_no_traffic_names_why():
    v = traffic_flowed({"throughput_gbps": 0.0})
    assert not v.flowed and "throughput_gbps" in v.reason


def test_no_values_says_so():
    v = traffic_flowed({})
    assert not v.flowed and "no bandwidth or byte count in the run's metrics" in v.reason


def test_core_workloads_declare_drives_and_smoke():
    reg = _core_registry()
    assert reg.get("fabricgym.traffic").drives == (Drive("linux-host"),)
    assert reg.get("fabricgym.traffic").smoke == {"duration": 5}
    assert reg.get("fabricgym.connectivity").drives == (Drive("linux-host"),)


def test_shared_run_options_match_what_run_builds():
    base = WorkloadDefinition(
        vendor="acme", name="t", description="", provides=[], params=[],
        runner_factory=lambda ctx: None,
    )  # fmt: skip
    assert SHARED_RUN_OPTIONS == frozenset(p.name for p in _shared_params(base))
    assert {"message_sizes", "repetitions"} <= SHARED_RUN_OPTIONS


def test_core_smoke_keys_are_params_or_shared_options():
    for defn in _core_registry().all():
        names = {p.name for p in defn.params} | SHARED_RUN_OPTIONS
        assert set(defn.smoke) <= names, defn.qualified_name
