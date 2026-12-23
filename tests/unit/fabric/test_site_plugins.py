from unittest.mock import MagicMock, patch

from fabricgym._application.fabric_resolver import stamp_plugins
from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.platform import AddressingConfig, PlatformMapping
from fabricgym._domain.fabric.site import SiteSpec, load_site_spec
from tests.platform_helpers import ROLE_DEFAULTS
from tests.unit.infrastructure.fabric.helpers import bound_two_node, matching_adapter

# Computed from the code before `plugins` and `site_dir` existed.
_PRE_PLUGINS_HASH = "fd8669eefeea3d85db3a6fa4df8d899d7cbb481b54e9dfe83bade62af8ab9011"


def test_content_hash_unchanged_without_plugins():
    bound = BoundTopology(
        name="t",
        template="clos",
        params={"spines": 1},
        platform="physical",
        credentials="c",
        site="s",
        nodes=[],
        links=[],
    )
    assert bound.content_hash() == _PRE_PLUGINS_HASH
    stamped = bound.model_copy(update={"plugins": {"acme": {"level": 1}}, "site_dir": "/x"})
    assert stamped.content_hash() != _PRE_PLUGINS_HASH


def test_site_plugins_reach_deployed_topology(tmp_path):
    from fabricgym._infrastructure.fabric.physical_deployer import PhysicalPlatformDeployer

    (tmp_path / "lab.yaml").write_text(
        "site: lab\nwhere: physical\nplugins:\n  acme:\n    config: kt.yaml\n"
    )
    site = load_site_spec(str(tmp_path / "lab.yaml"), [])
    assert site.plugins == {"acme": {"config": "kt.yaml"}}

    bound = stamp_plugins(bound_two_node(), site)
    assert bound.plugins == {"acme": {"config": "kt.yaml"}}
    assert bound.site_dir == str(tmp_path.resolve())

    platform = PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="physical",
        addressing=AddressingConfig(source="adopt"),
        kind_mappings={},
    )
    deployer = PhysicalPlatformDeployer(platform, MagicMock())
    with (
        patch("fabricgym._infrastructure.fabric.physical_deployer.build_node_executors") as be,
        patch("fabricgym._infrastructure.fabric.physical_deployer.DriftChecker") as dc,
        patch("fabricgym._infrastructure.fabric.physical_deployer.probe_all", return_value=bound),
    ):
        be.return_value = (
            {"spine1": MagicMock(), "leaf1": MagicMock()},
            {"spine1": matching_adapter(), "leaf1": matching_adapter()},
        )
        dc.return_value.verify.return_value = {}
        deployed = deployer.deploy(bound)
    assert deployed.plugins == bound.plugins
    assert deployed.site_dir == bound.site_dir


def test_stamp_plugins_noop_for_site_without_plugins():
    bound = bound_two_node()
    assert stamp_plugins(bound, SiteSpec(site="s", where="physical")) == bound
