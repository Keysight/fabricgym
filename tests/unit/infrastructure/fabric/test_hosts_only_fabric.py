"""A hosts-only physical fabric builds, binds and deploys without touching the hosts."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from fabricgym._domain.fabric.bound import BoundNode, BoundTopology
from fabricgym._domain.fabric.credentials import CredentialStore, SSHKeyCredential
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
from fabricgym._infrastructure.fabric.executor_factory import create_executor
from fabricgym._infrastructure.fabric.physical_deployer import (
    DeployValidationHalt,
    PhysicalPlatformDeployer,
)
from tests.platform_helpers import ROLE_DEFAULTS
from tests.unit.infrastructure.fabric.helpers import physical_mock_adapter

pytestmark = pytest.mark.unit
REPO = Path(__file__).resolve().parents[4]


def _mapping() -> PlatformMapping:
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="physical-l2",
        addressing=AddressingConfig(source="none"),
        kind_mappings={"linux": KindMapping(config_method="exec", telemetry="none")},
    )


def _store() -> CredentialStore:
    return CredentialStore({"gpu-admin": SSHKeyCredential(username="fg", key_path="/tmp/k")})


def _host(name: str, ip: str, role: NodeRole = NodeRole.HOST) -> BoundNode:
    return BoundNode(
        name=name,
        role=role,
        tier=-1,
        profile="h",
        kind="linux",
        nos_version="22.04",
        interfaces=[],
        global_config=[],
        interface_config={},
        defaults={},
        credential_ref="gpu-admin",
        host=ip,
    )


def _bound(*nodes: BoundNode) -> BoundTopology:
    return BoundTopology(
        name="rack",
        template="explicit",
        params={},
        platform="physical-l2",
        nodes=list(nodes),
        links=[],
    )


@patch(
    "fabricgym._infrastructure.fabric.physical_deployer.probe_all", side_effect=lambda b, **kw: b
)
@patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker")
@patch("fabricgym._infrastructure.fabric.physical_deployer.get_adapter")
@patch("fabricgym._infrastructure.fabric.managed_ssh.ManagedSSHExecutor")
def test_link_less_hosts_deploy_with_no_fabric_interface(
    executor_cls, get_adapter, drift_cls, _probe
):
    drift_cls.return_value.verify.return_value = {}
    executor_cls.return_value = MagicMock()
    get_adapter.return_value = physical_mock_adapter()
    deployed = PhysicalPlatformDeployer(mapping=_mapping(), credential_store=_store()).deploy(
        _bound(_host("gpu01", "192.0.2.21"), _host("gpu02", "192.0.2.22"))
    )
    assert [n.name for n in deployed.nodes] == ["gpu01", "gpu02"]
    for node in deployed.nodes:
        assert node.interfaces == []
        assert "interface" not in (node.executor.model_extra or {})
        assert create_executor(node.executor, credential_store=_store()).interface is None
    # nothing pushed to any host; if this fails, read what was pushed: deploy of a
    # hosts-only fabric must be read-only on the hosts
    assert not executor_cls.return_value.execute_batch.called


def test_link_less_switch_is_a_clean_pre_write_halt():
    deployer = PhysicalPlatformDeployer(mapping=_mapping(), credential_store=_store())
    with pytest.raises(DeployValidationHalt, match="leaf1.*no links"):
        deployer.deploy(
            _bound(_host("gpu01", "192.0.2.21"), _host("leaf1", "192.0.2.30", NodeRole.LEAF))
        )


def test_the_shipped_example_builds_a_hosts_only_bound():
    import yaml

    from fabricgym._application.fabric_resolver import resolve_spec
    from fabricgym._domain.fabric.site import SiteSpec

    site = SiteSpec.model_validate(
        yaml.safe_load((REPO / "fabric/examples/sites/example-gpu-rack.yaml").read_text())
    )
    rs = resolve_spec(
        REPO / "fabric/examples/hosts-only-gpu-rack.yaml", site=site, read_dirs=[REPO / "fabric"]
    )
    graph = rs.template_defn.template_factory().expand()
    assert {n.name for n in graph.nodes} == {"gpu01", "gpu02"} and not graph.links
