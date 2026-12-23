"""Tests for built-in workload definitions (plugin metadata)."""

from fabricgym._domain.workloads.registry import (
    WorkloadCategory,
    WorkloadDefinition,
)


class TestTrafficDefinition:
    def test_identity_and_params(self):
        from fabricgym._infrastructure.workloads.traffic import workload_definition

        assert workload_definition.qualified_name == "fabricgym.traffic"
        params = {p.name: (p.type, p.default) for p in workload_definition.params}
        assert params == {
            "pattern": (str, "pairs"),
            "duration": (int, None),  # unset: 10 s on timed patterns; refused on fixed-bytes
            "parallel": (int, 4),
            "sizes": (str, None),
            "udp": (bool, False),
            "rate": (float, None),
        }
        pattern = next(p for p in workload_definition.params if p.name == "pattern")
        assert pattern.choices == ["pairs", "bisection", "incast", "ring", "all-to-all"]

    def test_contract(self):
        from fabricgym._application.traffic_results import FLOWS_ARTIFACT
        from fabricgym._infrastructure.workloads.traffic import workload_definition

        categories = {cap.category for cap in workload_definition.provides}
        assert categories == {
            WorkloadCategory.BANDWIDTH,
            WorkloadCategory.INCAST,
            WorkloadCategory.BISECTION,
        }
        assert workload_definition.min_endpoints == 2
        assert workload_definition.shared_overrides["message_sizes"].hidden is True
        assert workload_definition.artifacts == [FLOWS_ARTIFACT]
        assert workload_definition.smoke == {"duration": 5}
        assert [d.endpoint for d in workload_definition.drives] == ["linux-host"]

    def test_runner_factory_threads_context(self, tmp_path):
        from fabricgym._domain.workloads.runtime import RuntimeContext
        from fabricgym._infrastructure.workloads.traffic import TrafficRunner, workload_definition

        store = object()
        runner = workload_definition.runner_factory(
            RuntimeContext(credential_store=store, artifacts_dir=tmp_path)  # type: ignore[arg-type]
        )
        assert isinstance(runner, TrafficRunner)
        assert runner.qualified_name == "fabricgym.traffic"
        assert runner.credential_store is store
        assert runner.artifacts_dir == tmp_path


def _core_definitions() -> dict[str, WorkloadDefinition]:
    """Core's own workload entry points (distribution ``fabricgym``), never plugins'."""
    from importlib.metadata import distribution

    eps = [e for e in distribution("fabricgym").entry_points if e.group == "fabricgym.workloads"]
    defs = [e.load() for e in eps]
    return {d.qualified_name: d for d in defs}


def test_core_definitions():
    names = set(_core_definitions())

    assert names == {"fabricgym.traffic", "fabricgym.connectivity"}
    assert "keysight.incast" not in names
    assert "keysight.bisection" not in names
    assert "fabricgym.connectivity" in names
    assert not [n for n, d in _core_definitions().items() if d.vendor == "keysight"]


# Plugin WorkloadDefinitions live, with their tests, in their own packages;
# only the built-ins are tested here.
