from pathlib import Path

import pytest

from fabricgym._infrastructure.clab_import.parser import (
    ClabImportError,
    parse_clab_yaml,
    parse_topology_data,
)

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "clab"


def test_parse_nodes_with_kind_cascade():
    lab = parse_clab_yaml((FIXTURES / "dc-lab.clab.yml").read_text())
    assert lab.name == "dc-lab"
    assert lab.nodes["spine1"].kind == "sonic-vs"
    assert lab.nodes["spine1"].image == "docker-sonic-vs:202305"  # from `kinds:`
    assert lab.nodes["spine1"].startup_config == "configs/spine1.cfg"
    assert lab.nodes["h1"].kind == "linux"  # from defaults
    assert lab.mgmt_ipv4_subnet == "172.20.20.0/24"


def test_legacy_kind_names_read_as_their_current_names():
    lab = parse_clab_yaml("name: t\ntopology:\n  nodes:\n    a: {kind: srl}\n    b: {kind: ceos}\n")
    assert lab.nodes["a"].kind == "nokia_srlinux"
    assert lab.nodes["b"].kind == "arista_ceos"


def test_parse_brief_and_extended_links_with_ips():
    lab = parse_clab_yaml((FIXTURES / "dc-lab.clab.yml").read_text())
    fabric_links = [(lk.a_node, lk.b_node) for lk in lab.links]
    assert ("leaf1", "h1") in fabric_links
    ip_link = next(lk for lk in lab.links if lk.a_node == "leaf1" and lk.b_node == "h1")
    assert ip_link.a_ip == "192.168.10.1/31" and ip_link.b_ip == "192.168.10.0/31"
    ext = next(lk for lk in lab.links if lk.b_node == "h2")
    assert ext.a_ip == "192.168.10.3/31"
    assert ext.b_ip == "192.168.10.2/31"


def test_mgmt_net_links_are_kept_but_flagged():
    lab = parse_clab_yaml((FIXTURES / "dc-lab.clab.yml").read_text())
    mgmt = [lk for lk in lab.links if lk.b_node == "mgmt-net"]
    assert len(mgmt) == 1  # classifier (Task 9) treats these as non-fabric


def test_go_template_rejected():
    with pytest.raises(ClabImportError, match="Go template.*render.*topology-data.json"):
        parse_clab_yaml("name: {{ .lab }}\ntopology: {nodes: {}}")


def test_env_var_expansion(monkeypatch):
    monkeypatch.setenv("FABRICGYM_TEST_IMG", "img:1")
    lab = parse_clab_yaml(
        "name: t\ntopology:\n  nodes:\n    a: {kind: linux, image: ${FABRICGYM_TEST_IMG:-x}}\n"
    )
    assert lab.nodes["a"].image == "img:1"


def test_extended_link_wrong_endpoint_count_raises():
    text = (
        "name: t\n"
        "topology:\n"
        "  nodes: {a: {kind: linux}}\n"
        "  links:\n"
        "    - endpoints:\n"
        "        - {node: a, interface: eth1}\n"
    )
    with pytest.raises(ClabImportError, match=r"expected 2"):
        parse_clab_yaml(text)


def test_parse_topology_data_json():
    lab = parse_topology_data((FIXTURES / "topology-data.json").read_text())
    assert lab.nodes["leaf1"].group == "leaf"
    # real containerlab nests link endpoints under "endpoints": {"a": ..., "z": ...},
    # each with "node"/"interface" and an optional "ipv4" (only present when set).
    assert lab.links[0].a_node == "leaf1" and lab.links[0].b_node == "h1"
    assert lab.links[0].a_ip == "192.168.10.1/31"
    assert lab.links[0].b_ip == "192.168.10.0/31"
    assert lab.links[1].a_ip is None and lab.links[1].b_ip is None


def test_parse_topology_data_link_missing_endpoints_raises():
    text = '{"name": "t", "nodes": {}, "links": [{"no": "endpoints"}]}'
    with pytest.raises(ClabImportError, match="missing endpoints.a/endpoints.z"):
        parse_topology_data(text)


def test_parse_topology_data_link_missing_node_or_interface_raises():
    text = (
        '{"name": "t", "nodes": {}, "links": '
        '[{"endpoints": {"a": {"node": "n1"}, "z": {"node": "n2", "interface": "eth1"}}}]}'
    )
    with pytest.raises(ClabImportError, match="missing node/interface"):
        parse_topology_data(text)


def test_parse_topology_data_link_non_dict_entry_raises():
    text = '{"name": "t", "nodes": {}, "links": ["not a dict"]}'
    with pytest.raises(ClabImportError, match="topology-data link entry must be a dict"):
        parse_topology_data(text)


def test_parse_topology_data_node_non_dict_value_raises():
    text = '{"name": "t", "nodes": {"n1": "not a dict"}, "links": []}'
    with pytest.raises(ClabImportError, match="node 'n1' must be a dict"):
        parse_topology_data(text)
