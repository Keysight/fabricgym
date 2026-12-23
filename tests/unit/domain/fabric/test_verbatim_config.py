import pytest

from fabricgym._domain.fabric.bound import BoundNode
from fabricgym._domain.fabric.spec import FabricSpec
from tests.platform_helpers import shipped_role_defaults


def test_bound_node_defaults_to_managed():
    # Old bound YAMLs (no config fields) must load unchanged.
    node = BoundNode.model_validate(
        {
            "name": "leaf1",
            "role": "leaf",
            "tier": 0,
            "profile": "sonic-leaf-frr",
            "kind": "sonic",
            "nos_version": "202012",
            "interfaces": [],
        }
    )
    assert node.config_mode == "managed" and node.config_source is None


def test_verbatim_spec_parses():
    spec = FabricSpec.model_validate(
        {
            "fabric": "f",
            "topology": "clos",
            "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
            "nodes": {
                "leaf1": {
                    "config": {"mode": "verbatim", "source": "f.configs/leaf1.cfg", "nos": "sonic"}
                }
            },
        }
    )
    assert spec.nodes["leaf1"].config.mode == "verbatim"


def test_verbatim_nos_mismatch_is_loud(tmp_path):
    # resolve a spec where leaf1 has a verbatim config recorded nos: nokia_srlinux
    # while the leaf role resolves to sonic -> ValueError naming both NOSes and
    # the --no-verbatim-config escape hatch.
    from pathlib import Path

    import yaml

    from fabricgym._application.fabric_resolver import resolve_spec
    from fabricgym._domain.fabric.site import LOCAL_SITE

    repo_fabric = Path(__file__).resolve().parents[4] / "fabric"
    p = tmp_path / "f.yaml"
    p.write_text(
        yaml.safe_dump(
            {
                "fabric": "f",
                "topology": "clos",
                "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
                "nodes": {
                    "leaf1": {
                        "config": {
                            "mode": "verbatim",
                            "source": "f.configs/leaf1.cfg",
                            "nos": "nokia_srlinux",
                        }
                    }
                },
            }
        )
    )
    with pytest.raises(
        ValueError, match="verbatim.*nokia_srlinux.*sonic.*re-import with --no-verbatim-config"
    ):
        resolve_spec(p, site=LOCAL_SITE, read_dirs=[repo_fabric])


def test_role_level_config_is_rejected():
    # role-level `config:` would silently apply only to nodes also listed
    # under `nodes:`; reject it loudly at resolve time instead.
    from fabricgym._application.fabric_resolver import resolve_binding, resolve_template_and_graph
    from fabricgym._domain.fabric.site import LOCAL_SITE

    spec = FabricSpec.model_validate(
        {
            "fabric": "f",
            "topology": "clos",
            "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
            "roles": {
                "leaf": {"config": {"mode": "verbatim", "source": "f.configs/leaf.cfg"}},
            },
        }
    )
    _, graph = resolve_template_and_graph(spec)
    with pytest.raises(ValueError, match=r"roles\.leaf: config: is per-node only"):
        resolve_binding(
            spec, LOCAL_SITE, graph, role_defaults=shipped_role_defaults(LOCAL_SITE.where)
        )


def test_defaults_level_config_is_rejected():
    # Same rule at the `defaults:` tier.
    from fabricgym._application.fabric_resolver import resolve_binding, resolve_template_and_graph
    from fabricgym._domain.fabric.site import LOCAL_SITE

    spec = FabricSpec.model_validate(
        {
            "fabric": "f",
            "topology": "clos",
            "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
            "defaults": {"config": {"mode": "verbatim", "source": "f.configs/all.cfg"}},
        }
    )
    _, graph = resolve_template_and_graph(spec)
    with pytest.raises(ValueError, match=r"defaults: config: is per-node only"):
        resolve_binding(
            spec, LOCAL_SITE, graph, role_defaults=shipped_role_defaults(LOCAL_SITE.where)
        )
