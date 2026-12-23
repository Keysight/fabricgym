"""fabricgym.workloads public namespace."""

import pytest

pytestmark = pytest.mark.unit


def test_plugin_author_surface_importable():
    from fabricgym.workloads import (  # noqa: F401
        ArtifactSpec,
        ChartSpec,
        DiffSpec,
        ParamOverride,
        ProgressEvent,
        ProgressLevel,
        RuntimeContext,
        Workload,
        WorkloadCapability,
        WorkloadCategory,
        WorkloadDefinition,
        WorkloadEndpoint,
        WorkloadError,
        WorkloadKind,
        WorkloadMetrics,
        WorkloadParam,
        WorkloadResult,
        WorkloadRunner,
        endpoints,
        register,
    )


def test_register_delegates_to_internal_registry():
    from fabricgym import workloads
    from fabricgym._domain.workloads.registry import (
        WorkloadCapability,
        WorkloadCategory,
        WorkloadDefinition,
        default_registry,
    )

    definition = WorkloadDefinition(
        vendor="test",
        name="shim_probe",
        description="Test workload for shim probe",
        provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
        params=[],
        runner_factory=lambda ctx: None,
    )
    try:
        workloads.register(definition)
        assert default_registry.get("shim_probe") is definition
    finally:
        default_registry.clear()


def test_no_registry_instance_exported():
    from fabricgym import workloads

    assert "default_registry" not in workloads.__all__
    assert "WorkloadRegistry" not in workloads.__all__
