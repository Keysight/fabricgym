"""NOS definitions supply core's profile, name and containerlab-import tables.

The literals below are the tables core hard-coded before definitions carried
them; the shipped registry must resolve every entry exactly as they did.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fabricgym._application import fabric_resolver
from fabricgym._application.clab_importer import _nos_for
from fabricgym._application.fabric_defaults import profile_for
from fabricgym._application.fabric_resolver import (
    _default_switch_kind,
    resolve_inventory,
    resolve_template_and_graph,
)
from fabricgym._domain.fabric.platform import PlatformRoleDefaults
from fabricgym._domain.fabric.site import SiteSpec
from fabricgym._domain.fabric.spec import FabricSpec, RoleConfig
from fabricgym._infrastructure.fabric import nos_registry
from fabricgym._infrastructure.fabric.nos_registry import (
    ClabImportRule,
    NosDefinition,
    NosRegistry,
    ProfileRow,
    UnknownNosKind,
)
from tests.platform_helpers import shipped_role_defaults

_PRE_HOIST_PROFILE_TABLE = {
    ("sonic", "spine", frozenset({"bird-bgp"})): "sonic-spine-bgp",
    ("sonic", "leaf", frozenset({"bird-bgp"})): "sonic-leaf-bgp",
    ("sonic", "spine", frozenset({"frr-bgp"})): "sonic-spine-frr",
    ("sonic", "leaf", frozenset({"frr-bgp"})): "sonic-leaf-frr",
    ("sonic", "spine", frozenset()): "sonic-spine",
    ("sonic", "leaf", frozenset()): "sonic-leaf",
    ("sonic-vm", "spine", frozenset({"frr-bgp"})): "sonic-vm-spine-frr",
    ("sonic-vm", "leaf", frozenset({"frr-bgp"})): "sonic-vm-leaf-frr",
    ("linux", "spine", frozenset({"bird-bgp"})): "netshoot-router-bgp",
    ("linux", "leaf", frozenset({"bird-bgp"})): "netshoot-router-bgp",
    ("linux", "spine", frozenset({"bird-bgp-fast"})): "netshoot-router-bgp-fast",
    ("linux", "leaf", frozenset({"bird-bgp-fast"})): "netshoot-router-bgp-fast",
    ("linux", "spine", frozenset()): "netshoot-router",
    ("linux", "leaf", frozenset()): "netshoot-router",
    ("linux", "host", frozenset()): "netshoot-host",
    ("keysight-aresone", "host", frozenset()): "keysight-aresone-host",
    ("nxos-9500v", "spine", frozenset({"nxos-rocev2-qos", "nxos-bgp"})): "nxos-spine-roce",
    ("nxos-9300v", "leaf", frozenset({"nxos-rocev2-qos", "nxos-bgp"})): "nxos-leaf-roce",
}

_PRE_HOIST_KIND_TO_NOS = {
    "linux": "linux",
    "sonic-vs": "sonic",
    "sonic-vm": "sonic",
    "cisco_n9kv": "nxos-9300v",
}

_UNKNOWN_KIND_MESSAGE = (
    "node 'n' has clab kind 'srl', which FabricGym has no NOS for; "
    "supported kinds: cisco_n9kv, linux, sonic-vm, sonic-vs"
)

_ACME = NosDefinition(
    vendor="fabricgym",
    name="acme",
    kind="acme",
    profile_rows=(ProfileRow("acme", "leaf", frozenset(), "acme-leaf"),),
    clab_import=(ClabImportRule("acme_clab", "acme"),),
)


@pytest.fixture
def acme_registry(monkeypatch):
    reg = NosRegistry()
    for existing in nos_registry.default_nos_registry().definitions():
        reg.register(existing, "fabricgym")
    reg.register(_ACME, "fabricgym")
    monkeypatch.setattr(nos_registry, "default_nos_registry", lambda: reg)
    return reg


def test_a_registered_definition_supplies_its_profile_and_import_rows(acme_registry):
    assert profile_for("acme", "leaf", []) == "acme-leaf"
    assert _nos_for("n", "acme_clab", None) == "acme"


def test_a_registered_definition_supplies_its_kind_for_a_nos_name(acme_registry):
    assert fabric_resolver._kind_of("acme") == "acme"


@pytest.mark.parametrize(("key", "profile"), _PRE_HOIST_PROFILE_TABLE.items())
def test_shipped_profile_rows_match_the_pre_hoist_table(key, profile):
    nos, role, presets = key
    assert profile_for(nos, role, sorted(presets)) == profile


def test_shipped_profile_rows_add_nothing_to_the_pre_hoist_table():
    rows = {
        (row.kind, row.role, row.presets): row.profile
        for defn in nos_registry.default_nos_registry().definitions()
        for row in defn.profile_rows
    }
    assert rows == _PRE_HOIST_PROFILE_TABLE


def test_profile_for_an_unknown_combination_keeps_its_message():
    with pytest.raises(ValueError) as exc:
        profile_for("sonic", "host", [])
    assert str(exc.value) == (
        "no shipped profile for nos='sonic' role='host' presets=[]; "
        "author a custom profile under fabric/profiles/ and name it with `profile:`"
    )


def test_profile_for_the_removed_l2_preset_keeps_its_message():
    with pytest.raises(ValueError, match="the 'l2' preset was removed"):
        profile_for("sonic", "leaf", ["l2"])


@pytest.mark.parametrize(("clab_kind", "nos"), _PRE_HOIST_KIND_TO_NOS.items())
def test_shipped_import_rules_match_the_pre_hoist_kind_table(clab_kind, nos):
    assert _nos_for("n", clab_kind, None) == nos
    assert _nos_for("n", clab_kind, "some/image:1") == nos


@pytest.mark.parametrize(
    ("clab_kind", "image", "nos"),
    [
        ("linux", "docker-sonic-vs:202305", "sonic"),
        ("linux", "nicolaka/netshoot", "linux"),
        ("cisco_n9kv", "n9kv-9500:10.4", "nxos-9500v"),
        ("cisco_n9kv", "n9kv-9300:10.4", "nxos-9300v"),
    ],
)
def test_shipped_import_rules_keep_the_image_sniffing(clab_kind, image, nos):
    assert _nos_for("n", clab_kind, image) == nos


def test_an_unknown_clab_kind_keeps_its_message():
    with pytest.raises(ValueError) as exc:
        _nos_for("n", "srl", None)
    assert str(exc.value) == _UNKNOWN_KIND_MESSAGE


@pytest.mark.parametrize(
    ("nos", "kind"),
    [
        (None, "linux"),
        ("linux", "linux"),
        ("sonic", "sonic"),
        ("sonic-vm", "sonic-vm"),
        ("nxos-9300v", "nxos-9300v"),
        ("nxos-9500v", "nxos-9500v"),
        ("keysight-aresone", "ixos"),
    ],
)
def test_kind_of_matches_the_pre_hoist_mapping(nos, kind):
    assert fabric_resolver._kind_of(nos) == kind


def test_kind_of_an_unserved_nos_names_it():
    with pytest.raises(UnknownNosKind, match="nope"):
        fabric_resolver._kind_of("nope")


# --- the inventory's default node kind comes from the platform's role defaults ---

_FABRIC_ROOT = Path(__file__).resolve().parents[3] / "fabric"


@pytest.mark.parametrize(
    ("platform", "kind"),
    [
        ("containerlab", "sonic"),
        ("physical", "sonic"),
        ("physical-l2", "sonic"),
        # nic-host is linux on every role. The task 12 brief resolves the default
        # kind from role_defaults (controller ruling R13), so this is linux where
        # the hard-coded default was sonic; every inventory node carries its own
        # kind, so no node is affected.
        ("nic-host", "linux"),
    ],
)
def test_shipped_platform_default_switch_kind(platform, kind):
    assert _default_switch_kind(platform, shipped_role_defaults(platform)) == kind


def _defaults(leaf: str | None, spine: str | None) -> PlatformRoleDefaults:
    return PlatformRoleDefaults(
        spine=RoleConfig(nos=spine), leaf=RoleConfig(nos=leaf), host=RoleConfig(nos="linux")
    )


def test_default_switch_kind_follows_the_leaf_nos():
    assert _default_switch_kind("p", _defaults("nxos-9300v", "sonic")) == "nxos-9300v"


def test_default_switch_kind_falls_back_to_the_spine_nos():
    assert _default_switch_kind("p", _defaults(None, "sonic-vm")) == "sonic-vm"


def test_default_switch_kind_with_no_switch_nos_names_the_platform_and_the_fix():
    with pytest.raises(ValueError) as exc:
        _default_switch_kind("my-rig", _defaults(None, None))
    message = str(exc.value)
    assert "'my-rig'" in message
    assert "set `nos:` under role_defaults.leaf" in message


def _inventory_for(platform: str, role_defaults: PlatformRoleDefaults):
    spec = FabricSpec.model_validate(
        {
            "fabric": "f",
            "topology": "clos",
            "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
            "roles": {"leaf": {"profile": "sonic-leaf-frr"}},
        }
    )
    site = SiteSpec.model_validate(
        {"site": "s", "where": platform, "inventory": {"leaves": ["leaf-a.example.com"]}}
    )
    _, graph = resolve_template_and_graph(spec)
    return resolve_inventory(
        spec, site, graph, role_defaults=role_defaults, read_dirs=[_FABRIC_ROOT]
    )


def test_resolve_inventory_defaults_to_the_platforms_switch_kind():
    inv = _inventory_for("physical", shipped_role_defaults("physical"))
    assert inv.defaults.kind == "sonic"


def test_resolve_inventory_defaults_to_linux_on_nic_host():
    inv = _inventory_for("nic-host", shipped_role_defaults("nic-host"))
    assert inv.defaults.kind == "linux"


def test_resolve_inventory_refuses_a_platform_with_no_switch_nos():
    with pytest.raises(ValueError, match="'physical'.*set `nos:` under role_defaults.leaf"):
        _inventory_for("physical", _defaults(None, None))
