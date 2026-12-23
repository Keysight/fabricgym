"""fabricgym.fabric and fabricgym.fabric.templates public namespaces."""

import pytest

pytestmark = pytest.mark.unit


def test_embedder_surface_importable():
    from fabricgym.fabric import (  # noqa: F401
        BoundNode,
        BoundTopology,
        Credential,
        CredentialStore,
        DeclaredAddressing,
        DeclaredSvi,
        DeployedNode,
        DeployedTopology,
        DeploymentState,
        ExecutorConfig,
        FabricError,
        GnmiConfig,
        GnmiMtlsCredential,
        GnmiTlsMode,
        NodeRole,
        PasswordCredential,
    )


def test_templates_surface_importable():
    from fabricgym.fabric.templates import (  # noqa: F401
        ClosTemplate,
        ExpandedGraph,
        GraphLink,
        GraphNode,
        TemplateDefinition,
        TemplateParam,
        TopologyTemplate,
        register,
    )


def test_templates_register_delegates():
    from fabricgym._domain.fabric.templates.registry import default_registry
    from fabricgym.fabric import templates

    definition = templates.TemplateDefinition(
        vendor="test",
        name="shim_probe",
        description="probe",
        params=[],
        template_factory=lambda: None,
    )
    try:
        templates.register(definition)
        assert default_registry.get("shim_probe") is definition
    finally:
        default_registry.clear()


def test_no_registry_instance_exported():
    from fabricgym.fabric import templates

    assert "default_registry" not in templates.__all__
    assert "TemplateRegistry" not in templates.__all__


def test_domain_access_stays_light():
    import subprocess
    import sys

    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from fabricgym import fabric; _ = fabric.BoundTopology; "
            "assert 'fabricgym._infrastructure' not in sys.modules",
        ],
        check=True,
        timeout=60,
    )
