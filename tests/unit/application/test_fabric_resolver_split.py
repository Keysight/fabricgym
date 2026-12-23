from pathlib import Path

import pytest
import yaml

from fabricgym._application.fabric_resolver import (
    bind_inventory_hosts,
    resolve_inventory,
    resolve_spec,
    resolve_template_and_graph,
)
from fabricgym._domain.fabric.inventory import PhysicalInventory
from fabricgym._domain.fabric.site import LOCAL_SITE, SiteSpec
from fabricgym._domain.fabric.spec import FabricSpec
from tests.platform_helpers import shipped_role_defaults

REPO_FABRIC = Path(__file__).resolve().parents[3] / "fabric"


def _write_fabric(tmp_path: Path, name: str, body: dict) -> Path:
    p = tmp_path / f"{name}.yaml"
    p.write_text(yaml.safe_dump({"fabric": name, **body}))
    return p


def _resolve_single_leaf_inventory(site: SiteSpec) -> PhysicalInventory:
    """Resolve a minimal one-spine/one-leaf physical fabric's inventory
    against *site*, mirroring this file's existing single-leaf physical-site
    tests (e.g. `test_physical_site_inventory_keys_are_fabric_names`)."""
    spec = FabricSpec(
        fabric="t",
        topology="clos",
        size={"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
    )
    _template_defn, graph = resolve_template_and_graph(spec)
    inv = resolve_inventory(
        spec, site, graph, role_defaults=shipped_role_defaults(site.where), read_dirs=[]
    )
    assert inv is not None
    return inv


def test_bind_positional_maps_in_tier_order():
    assert bind_inventory_hosts(
        ["spine-a.example.com", "spine-b.example.com"], ["spine1", "spine2"]
    ) == {"spine1": "spine-a.example.com", "spine2": "spine-b.example.com"}


def test_bind_positional_uses_natural_sort_not_lexicographic():
    """>=10 nodes/role: lexicographic sort would put 'spine10' before
    'spine2'; natural sort must bind positionally by numeric order."""
    fabric_nodes = [f"spine{i}" for i in range(12, 0, -1)]  # deliberately unsorted input
    hosts = [f"spine-{i}.example.com" for i in range(1, 13)]
    bound = bind_inventory_hosts(hosts, fabric_nodes)
    assert bound["spine2"] == "spine-2.example.com"
    assert bound["spine10"] == "spine-10.example.com"


def test_bind_positional_orders_every_digit_run_like_the_matcher():
    """A digit run mid-name sorts numerically too, so the resolver binds in
    the same order the inventory matcher zips: rack2-leaf1 before
    rack10-leaf1. Sorting on trailing digits alone put rack10 first."""
    bound = bind_inventory_hosts(["first", "second"], ["rack10-leaf1", "rack2-leaf1"])
    assert bound == {"rack2-leaf1": "first", "rack10-leaf1": "second"}


def test_bind_positional_count_mismatch_is_loud():
    with pytest.raises(ValueError, match="2 fabric nodes .* 1 host"):
        bind_inventory_hosts(["spine-a.example.com"], ["spine1", "spine2"])


def test_bind_map_requires_fabric_names():
    with pytest.raises(ValueError, match="unknown fabric node 'leaf-b'"):
        bind_inventory_hosts({"leaf-b": "leaf-b.example.com"}, ["leaf1", "leaf2"])


def test_local_site_build_resolves_clos(tmp_path: Path):
    spec_path = _write_fabric(
        tmp_path,
        "t1",
        {
            "topology": "clos",
            "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 1},
            "roles": {"spine": {"nos": "sonic", "version": "202305", "routing": "bird-bgp"}},
        },
    )
    resolved = resolve_spec(spec_path, site=LOCAL_SITE, read_dirs=[REPO_FABRIC])
    assert resolved.platform_name == "containerlab"
    assert resolved.inventory is None


def test_physical_site_inventory_keys_are_fabric_names(tmp_path: Path):
    spec_path = _write_fabric(
        tmp_path,
        "t2",
        {"topology": "clos", "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 0}},
    )
    site = SiteSpec.model_validate(
        {
            "site": "mylab",
            "where": "physical",
            "inventory": {
                "credentials": "sonic-admin",
                "spines": ["spine-a.example.com"],
                "leaves": {"leaf1": "leaf-b.example.com"},
                "cables": [{"a": ["spine1", "Ethernet96"], "b": ["leaf1", "Ethernet96"]}],
            },
        }
    )
    resolved = resolve_spec(spec_path, site=site, read_dirs=[REPO_FABRIC])
    assert resolved.inventory is not None
    assert set(resolved.inventory.nodes) == {"spine1", "leaf1"}
    assert resolved.inventory.nodes["leaf1"].host == "leaf-b.example.com"


def test_site_node_override_unknown_name_suggests_binding(tmp_path: Path):
    spec_path = _write_fabric(
        tmp_path,
        "t3",
        {"topology": "clos", "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 0}},
    )
    site = SiteSpec.model_validate(
        {
            "site": "mylab",
            "where": "physical",
            "inventory": {
                "spines": ["spine-a.example.com"],
                "leaves": ["leaf-b.example.com"],
                "cables": [{"a": ["spine1", "e1"], "b": ["leaf1", "e1"]}],
            },
            "nodes": {"leaf-b": {"gnmi": {"port": 8080}}},
        }
    )
    with pytest.raises(ValueError, match=r"unknown node 'leaf-b'.*did you mean leaf1"):
        resolve_spec(spec_path, site=site, read_dirs=[REPO_FABRIC])


def test_authored_and_discovered_cable_conflict_is_loud(tmp_path: Path):
    from fabricgym._domain.fabric.discovered import SiteDiscovered

    spec_path = _write_fabric(
        tmp_path,
        "t5",
        {"topology": "clos", "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 0}},
    )
    site = SiteSpec.model_validate(
        {
            "site": "mylab",
            "where": "physical",
            "inventory": {
                "credentials": "sonic-admin",
                "spines": ["spine-a.example.com"],
                "leaves": ["leaf-b.example.com"],
                "cables": [{"a": ["spine1", "Ethernet96"], "b": ["leaf1", "Ethernet96"]}],
            },
        }
    )
    discovered = SiteDiscovered(
        cables=[{"a": ["spine1", "Ethernet96"], "b": ["leaf1", "Ethernet100"]}]
    )
    with pytest.raises(ValueError, match=r"conflicts.*Ethernet96.*Ethernet100"):
        resolve_spec(spec_path, site=site, read_dirs=[REPO_FABRIC], discovered=discovered)


def test_authored_cable_duplicate_a_endpoint_names_site_file(tmp_path: Path):
    """Two AUTHORED cables conflicting on the same `a` endpoint must not blame
    "discovered" — neither side came from a discover run."""
    spec_path = _write_fabric(
        tmp_path,
        "t6",
        {"topology": "clos", "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 0}},
    )
    site = SiteSpec.model_validate(
        {
            "site": "mylab",
            "where": "physical",
            "inventory": {
                "credentials": "sonic-admin",
                "spines": ["spine-a.example.com"],
                "leaves": ["leaf-b.example.com"],
                "cables": [
                    {"a": ["spine1", "Ethernet96"], "b": ["leaf1", "Ethernet96"]},
                    {"a": ["spine1", "Ethernet96"], "b": ["leaf1", "Ethernet100"]},
                ],
            },
        }
    )
    with pytest.raises(ValueError, match=r"site file lists cable.*twice") as exc_info:
        resolve_spec(spec_path, site=site, read_dirs=[REPO_FABRIC])
    assert "discovered" not in str(exc_info.value)


def test_explicit_topology_resolves(tmp_path: Path):
    spec_path = _write_fabric(
        tmp_path,
        "t4",
        {
            "topology": "explicit",
            "graph": {
                "nodes": [
                    {"name": "sw1", "role": "leaf"},
                    {"name": "h1", "role": "host"},
                ],
                "links": [{"a": ["sw1", 1], "b": ["h1", 1]}],
            },
        },
    )
    resolved = resolve_spec(spec_path, site=LOCAL_SITE, read_dirs=[REPO_FABRIC])
    graph = resolved.template_defn.template_factory().expand()
    assert {n.name for n in graph.nodes} == {"sw1", "h1"}


class TestHostBindingResolution:
    """{name, ip} site entries populate host (identity) + control_address (dial)."""

    def _site_with_leaves(self, leaves):
        # Mirror the file's existing minimal physical SiteSpec construction.
        from fabricgym._domain.fabric.site import SiteInventorySpec, SiteSpec

        return SiteSpec(
            site="t",
            where="physical",
            inventory=SiteInventorySpec(credentials="c", leaves=leaves),
        )

    def test_name_ip_entry_sets_both_fields(self):
        from fabricgym._domain.fabric.site import HostBinding

        site = self._site_with_leaves([HostBinding(name="leaf-a.example.com", ip="192.0.2.10")])
        inv = _resolve_single_leaf_inventory(site)  # file-local helper; see step 3
        node = inv.nodes["leaf1"]
        assert node.host == "leaf-a.example.com"
        assert node.control_address == "192.0.2.10"

    def test_plain_string_entries_have_no_control_address(self):
        for entry in ["leaf-a.example.com", "192.0.2.10"]:
            inv = _resolve_single_leaf_inventory(self._site_with_leaves([entry]))
            node = inv.nodes["leaf1"]
            assert node.host == entry
            assert node.control_address is None
