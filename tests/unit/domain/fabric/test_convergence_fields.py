import pytest
from pydantic import ValidationError

from fabricgym._application.fabric_resolver import stamp_convergence, stamp_credentials
from fabricgym._domain.fabric.bound import BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.profile import DeviceProfile
from fabricgym._domain.fabric.site import SiteNodeSpec, SiteSpec
from fabricgym._domain.fabric.spec import L2Config

pytestmark = pytest.mark.unit


def _node(name: str) -> BoundNode:
    return BoundNode(
        name=name,
        role=NodeRole.LEAF,
        tier=1,
        profile="p",
        kind="sonic",
        nos_version="202012",
        interfaces=[],
    )


def _bound(*nodes: BoundNode) -> BoundTopology:
    return BoundTopology(
        name="t",
        template="clos",
        params={},
        platform="physical",
        nodes=list(nodes),
        links=[],
    )


def test_profile_l2_block_rejected_with_pointer():
    with pytest.raises(ValidationError, match="moved to the fabric file"):
        DeviceProfile.model_validate(
            {
                "name": "p",
                "kind": "sonic",
                "nos_version": "202012",
                "nos_interface_naming": "Ethernet{n}",
                "l2": {"vlan": 100},
            }
        )


def test_bound_node_convergence_defaults_to_permissive() -> None:
    assert _node("leaf1").convergence == "permissive"


def test_stamp_convergence_site_level_and_override() -> None:
    site = SiteSpec(
        site="s",
        where="physical",
        convergence="strict",
        nodes={"leaf2": SiteNodeSpec(convergence="permissive")},
    )
    stamped = stamp_convergence(_bound(_node("leaf1"), _node("leaf2")), site)
    policies = {n.name: n.convergence for n in stamped.nodes}
    assert policies == {"leaf1": "strict", "leaf2": "permissive"}


def test_stamp_convergence_defaults_permissive_when_site_silent() -> None:
    site = SiteSpec(site="s", where="physical")
    stamped = stamp_convergence(_bound(_node("leaf1")), site)
    assert stamped.nodes[0].convergence == "permissive"


def test_stamp_convergence_resolves_initial_config_relative_to_site_dir(tmp_path) -> None:
    """`initial_config:` is authored relative to the site file; the bound
    carries the absolute path so deploy never needs the site file again."""
    cfg = tmp_path / "leaf1-golden.json"
    cfg.write_text("{}")
    site = SiteSpec.model_validate(
        {
            "site": "lab",
            "where": "physical",
            "nodes": {"leaf1": {"convergence": "strict", "initial_config": "leaf1-golden.json"}},
        }
    )
    site._source_dir = tmp_path
    stamped = stamp_convergence(_bound(_node("leaf1")), site)
    node = next(n for n in stamped.nodes if n.name == "leaf1")
    assert node.initial_config == str(cfg.resolve())
    assert node.convergence == "strict"


def test_stamp_convergence_leaves_initial_config_unset_when_site_silent() -> None:
    site = SiteSpec(site="s", where="physical")
    stamped = stamp_convergence(_bound(_node("leaf1")), site)
    assert stamped.nodes[0].initial_config is None


def test_stamp_credentials_from_site() -> None:
    """The site's top-level credentials label flows into the bound — deploy
    copies bound.credentials into the deployed artifact and `run` loads the
    CredentialStore from there, so without this stamp every site-built
    fabric forces --credentials at run time."""
    site = SiteSpec(site="s", where="physical", credentials="my-lab-creds")
    stamped = stamp_credentials(_bound(_node("leaf1")), site)
    assert stamped.credentials == "my-lab-creds"


def test_stamp_credentials_noop_when_site_silent() -> None:
    site = SiteSpec(site="s", where="physical")
    stamped = stamp_credentials(_bound(_node("leaf1")), site)
    assert stamped.credentials is None


def test_stamp_credentials_rejects_inline_dict() -> None:
    site = SiteSpec(site="s", where="physical", credentials={"a": {"method": "password"}})
    with pytest.raises(ValueError, match="label"):
        stamp_credentials(_bound(_node("leaf1")), site)


def test_l2_profile_config_rejects_bad_member_links() -> None:
    with pytest.raises(ValidationError):
        L2Config(vlan=3, member_links="sideways")  # type: ignore[arg-type]
