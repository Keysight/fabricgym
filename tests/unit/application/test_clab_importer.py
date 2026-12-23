from pathlib import Path

import pytest

from fabricgym._application.clab_importer import import_lab
from fabricgym._domain.fabric.site import SiteSpec
from fabricgym._domain.fabric.spec import FabricSpec
from fabricgym._infrastructure.clab_import.parser import parse_clab_yaml

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "clab"


def _lab():
    return parse_clab_yaml((FIXTURES / "dc-lab.clab.yml").read_text())


def test_import_emits_valid_explicit_fabric():
    result = import_lab(
        _lab(),
        name=None,
        role_overrides={},
        includes={},
        keep_configs=False,
        read_startup_config=None,
        emit_site=False,
    )
    spec = FabricSpec.model_validate(result.fabric)
    assert spec.topology == "explicit"
    roles = {n.name: n.role for n in spec.graph.nodes}
    assert roles["spine1"] == "spine" and roles["leaf2"] == "leaf" and roles["h1"] == "host"
    # graphite is a sidecar: skipped + reported
    assert "graphite" not in roles
    assert any("graphite" in loss for loss in result.losses)


def test_link_ips_lift_into_addressing_plan():
    result = import_lab(
        _lab(),
        name=None,
        role_overrides={},
        includes={},
        keep_configs=False,
        read_startup_config=None,
        emit_site=False,
    )
    links = result.fabric["addressing"]["links"]
    assert any(link.get("a_ip") == "192.168.10.1/31" for link in links)


def test_unclassifiable_node_names_the_flag():
    lab = _lab()
    lab.nodes["mystery9"] = lab.nodes["h1"].__class__(name="mystery9", kind="linux")
    lab.links.append(lab.links[0].__class__("leaf1", "eth9", "mystery9", "eth1"))
    with pytest.raises(ValueError, match=r"--role 'mystery9=<spine\|leaf\|host>'"):
        import_lab(
            lab,
            name=None,
            role_overrides={},
            includes={},
            keep_configs=False,
            read_startup_config=None,
            emit_site=False,
        )


def test_link_referencing_undefined_node_is_a_loud_loss():
    lab = _lab()
    lab.links.append(lab.links[0].__class__("leaf1", "eth9", "ghost1", "eth1"))
    result = import_lab(
        lab,
        name=None,
        role_overrides={},
        includes={},
        keep_configs=False,
        read_startup_config=None,
        emit_site=False,
    )
    spec = FabricSpec.model_validate(result.fabric)
    assert "ghost1" not in {n.name for n in spec.graph.nodes}
    assert any(
        "leaf1:eth9 <-> ghost1:eth1 references undefined node 'ghost1' — dropped" in loss
        for loss in result.losses
    )


def test_startup_config_url_becomes_loss_not_abort():
    lab = _lab()
    lab.nodes["spine1"].startup_config = "https://example.com/spine1.cfg"

    def _boom(ref: str) -> str:
        raise AssertionError("reader must not be called for a URL startup-config ref")

    result = import_lab(
        lab,
        name=None,
        role_overrides={},
        includes={},
        keep_configs=True,
        read_startup_config=_boom,
        emit_site=False,
    )
    assert "spine1" not in result.configs
    assert "config" not in result.fabric["nodes"]["spine1"]
    assert any(
        "startup-config URL for 'spine1' not fetched; copy it locally" in loss
        for loss in result.losses
    )


def test_startup_configs_become_verbatim_nodes():
    result = import_lab(
        _lab(),
        name=None,
        role_overrides={},
        includes={},
        keep_configs=True,
        read_startup_config=lambda src: f"### {src}",
        emit_site=True,
    )
    node_cfg = result.fabric["nodes"]["spine1"]["config"]
    assert node_cfg["mode"] == "verbatim"
    assert node_cfg["nos"] == "sonic"
    assert result.configs["spine1"] == "### configs/spine1.cfg"
    FabricSpec.model_validate(result.fabric)
    site = SiteSpec.model_validate(result.site)
    assert site.addressing is None
    assert "addressing" not in result.site


def _one_switch_lab(kind: str, image: str | None = None):
    text = (
        "name: one\n"
        "topology:\n"
        "  nodes:\n"
        f"    leaf1: {{kind: {kind}{', image: ' + image if image else ''}}}\n"
        "    h1: {kind: linux}\n"
        "  links:\n"
        "    - endpoints: ['leaf1:eth1', 'h1:eth1']\n"
    )
    return parse_clab_yaml(text)


def _import(lab, **overrides):
    args = {
        "name": None,
        "role_overrides": {},
        "includes": {},
        "keep_configs": False,
        "read_startup_config": None,
        "emit_site": False,
    }
    args.update(overrides)
    return import_lab(lab, **args)


@pytest.mark.parametrize(
    ("kind", "image", "nos"),
    [
        ("linux", None, "linux"),
        ("linux", "nicolaka/netshoot:v0.15", "linux"),
        ("linux", "docker-sonic-vs:202305", "sonic"),
        ("sonic-vs", None, "sonic"),
        ("sonic-vm", None, "sonic"),
        ("cisco_n9kv", "vrnetlab/cisco_n9kv:9300-lite.10.3.1", "nxos-9300v"),
        ("cisco_n9kv", "vrnetlab/cisco_n9kv:9500-lite.10.3.1", "nxos-9500v"),
    ],
)
def test_each_node_keeps_its_nos(kind, image, nos):
    result = _import(_one_switch_lab(kind, image))
    assert result.fabric["nodes"]["leaf1"]["nos"] == nos
    assert result.fabric["nodes"]["h1"]["nos"] == "linux"
    FabricSpec.model_validate(result.fabric)


def test_an_unsupported_kind_stops_the_import_naming_it():
    with pytest.raises(ValueError, match=r"leaf1.*'arista_ceos'.*cisco_n9kv.*linux.*sonic-vs"):
        _import(_one_switch_lab("ceos"))


def test_a_verbatim_config_records_the_mapped_nos():
    lab = _one_switch_lab("sonic-vs")
    lab.nodes["leaf1"].startup_config = "leaf1.cfg"
    result = _import(lab, keep_configs=True, read_startup_config=lambda src: "x")
    node = result.fabric["nodes"]["leaf1"]
    assert node["nos"] == "sonic"
    assert node["config"]["nos"] == "sonic"
