"""One gNMI capability table: each kind's telemetry profile (spec §7).

The collector's device filter and the build's acceptance of a site ``gnmi:``
block read the same profiles, so the two cannot disagree about a kind.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from fabricgym._application.fabric_resolver import (
    resolve_inventory,
    resolve_template_and_graph,
)
from fabricgym._domain.fabric.deployed import DeployedNode
from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.site import SiteSpec
from fabricgym._domain.fabric.spec import FabricSpec, GnmiSpec
from fabricgym._infrastructure.fabric.nos_registry import default_nos_registry
from fabricgym._infrastructure.telemetry import exporter, gnmi_profile
from fabricgym._infrastructure.telemetry.gnmic import (
    GnmicAdapter,
    GnmiConfigError,
    _profile,
)
from fabricgym.telemetry import GnmiBuildContext, GnmiProfile
from tests.platform_helpers import shipped_role_defaults
from tests.unit.infrastructure.telemetry.helpers import make_node

_FABRIC_ROOT = Path(__file__).resolve().parents[4] / "fabric"

COLLECTED = ("sonic", "sonic-vm", "ceos", "nokia_srlinux")
REFUSED = ("nxos-9300v", "nxos-9500v", "linux")


def _site_with_gnmi(kind_role: str) -> tuple[FabricSpec, SiteSpec]:
    spec = FabricSpec.model_validate(
        {
            "fabric": "f",
            "topology": "clos",
            "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
            "roles": {"spine": {"routing": "frr-bgp"}, "leaf": {"routing": "frr-bgp"}},
        }
    )
    site = SiteSpec.model_validate(
        {
            "site": "s",
            "where": "physical",
            "inventory": {
                "spines": ["s-a.example.com"],
                "leaves": ["l-a.example.com"],
                "hosts": ["h-a.example.com"],
                "credentials": "admin",
                "cables": [],
            },
            "nodes": {kind_role: {"gnmi": {"port": 8080, "tls_mode": "insecure"}}},
        }
    )
    return spec, site


@pytest.mark.parametrize("kind", COLLECTED + REFUSED)
def test_collector_and_build_agree_for_every_kind(kind: str) -> None:
    """A kind is collected exactly when the build accepts its ``gnmi:`` block."""
    from fabricgym._application.fabric_resolver import accepted_gnmi_block

    collected = _profile(kind) is not None
    block = GnmiSpec(port=8080, tls_mode=GnmiTlsMode.INSECURE)
    if kind in COLLECTED:
        assert collected
        assert accepted_gnmi_block("sw1", kind, block) is not None
    else:
        assert not collected
        with pytest.raises(
            ValueError,
            match=f"^node 'sw1': kind '{kind}' has no gNMI support; remove its gnmi: block$",
        ):
            accepted_gnmi_block("sw1", kind, block)


def test_gnmi_block_on_a_host_fails_the_build() -> None:
    spec, site = _site_with_gnmi("host1")
    _, graph = resolve_template_and_graph(spec)
    with pytest.raises(ValueError, match="node 'host1': kind 'linux' has no gNMI support"):
        resolve_inventory(
            spec,
            site,
            graph,
            role_defaults=shipped_role_defaults(site.where),
            read_dirs=[_FABRIC_ROOT],
        )


def test_example_lab_gnmi_on_a_sonic_leaf_still_builds() -> None:
    spec = FabricSpec.model_validate(
        yaml.safe_load((_FABRIC_ROOT / "examples" / "physical-sonic-frr.yaml").read_text())
    )
    site = SiteSpec.model_validate(
        yaml.safe_load((_FABRIC_ROOT / "examples" / "sites" / "example-lab.yaml").read_text())
    )
    _, graph = resolve_template_and_graph(spec)
    inv = resolve_inventory(
        spec,
        site,
        graph,
        role_defaults=shipped_role_defaults(site.where),
        read_dirs=[_FABRIC_ROOT],
    )
    assert inv is not None
    leaf2 = inv.nodes["leaf2"].gnmi
    assert leaf2 is not None and leaf2.credential_ref == "leaf-b-gnmi"


def test_registry_answers_profiles_by_kind_and_alias() -> None:
    reg = default_nos_registry()
    sonic = reg.telemetry_profile("sonic")
    assert sonic is not None and sonic is reg.telemetry_profile("sonic-vm")
    assert sonic.port == 8080 and sonic.subscribe and sonic.supports_mtls
    assert sonic.startup_wait_s == {"sonic-vm": 600}
    assert reg.telemetry_profile("ceos") is gnmi_profile.CORE_PROFILES["ceos"]
    srl, ceos = reg.telemetry_profile("nokia_srlinux"), reg.telemetry_profile("ceos")
    assert srl is not None and srl.port == 57400
    assert ceos is not None and ceos.port == 6030
    for kind in REFUSED + ("no-such-kind",):
        assert reg.telemetry_profile(kind) is None


def _record(calls: list[tuple[list[DeployedNode], GnmiBuildContext]]):
    def build(devices: list[DeployedNode], ctx: GnmiBuildContext) -> dict[str, Any]:
        calls.append((devices, ctx))
        return {"targets": {d.name: {"address": ctx.resolve_connection(d)[0]} for d in devices}}

    return build


def test_a_profile_builder_is_dispatched_for_its_kind(monkeypatch) -> None:
    calls: list = []
    monkeypatch.setitem(
        gnmi_profile.CORE_PROFILES,
        "fakeos",
        GnmiProfile(label="FakeOS", port=4242, build=_record(calls)),
    )
    node = make_node("f1", "fakeos", "192.0.2.9", role=NodeRole.LEAF)
    config, mode = GnmicAdapter()._build_config_dict([node])
    assert mode == "subscribe"
    assert config == {"targets": {"f1": {"address": "192.0.2.9:4242"}}}
    [(devices, ctx)] = calls
    assert devices == [node]
    assert isinstance(ctx, GnmiBuildContext)
    assert ctx.config_error is GnmiConfigError
    assert ctx.credentials(node) == ("admin", "admin")


def test_a_profile_with_its_own_builder_is_not_mixed(monkeypatch) -> None:
    """The refusal names the profile from its label, not a hard-coded NOS."""
    monkeypatch.setitem(
        gnmi_profile.CORE_PROFILES,
        "fakeos",
        GnmiProfile(label="FakeOS", port=4242, build=_record([])),
    )
    with pytest.raises(ValueError, match="Mixed kinds with FakeOS"):
        GnmicAdapter()._build_config_dict(
            [
                make_node("f1", "fakeos", "192.0.2.9", role=NodeRole.LEAF),
                make_node("c1", "ceos", "192.0.2.10", role=NodeRole.LEAF),
            ]
        )


def test_mtls_on_a_profile_without_mtls_names_the_kind() -> None:
    node = make_node("c1", "ceos", "192.0.2.10", role=NodeRole.LEAF)
    node = node.model_copy(
        update={
            "gnmi": GnmiConfig(port=6030, tls_mode=GnmiTlsMode.MTLS_VERIFY, credential_ref="lab")
        }
    )
    with pytest.raises(GnmiConfigError, match="kind 'ceos'.*mTLS"):
        GnmicAdapter()._build_config_dict([node])


def test_prefix_targets_come_from_the_profiles(monkeypatch) -> None:
    reg = default_nos_registry()
    sonic = reg.telemetry_profile("sonic")
    assert sonic is not None
    assert reg.all_prefix_targets() >= sonic.prefix_targets
    assert "COUNTERS_DB" in reg.all_prefix_targets()
    assert exporter._extract_node({"target": "FAKE_DB", "source": "sw1"}) == "FAKE_DB"
    monkeypatch.setitem(
        gnmi_profile.CORE_PROFILES,
        "fakeos",
        GnmiProfile(label="FakeOS", port=4242, prefix_targets=frozenset({"FAKE_DB"})),
    )
    assert "FAKE_DB" in reg.all_prefix_targets()
    assert exporter._extract_node({"target": "FAKE_DB", "source": "sw1"}) == "sw1"


def test_a_definition_profile_for_a_core_profiled_kind_is_refused() -> None:
    """A plugin serving a kind core already profiles must not be silently
    shadowed by core's profile (nor shadow it): the lookup names both."""
    from fabricgym._infrastructure.fabric.nos_registry import NosDefinition, NosRegistry

    reg = NosRegistry()
    reg.register(
        NosDefinition(
            vendor="acme",
            name="ceos",
            kind="ceos",
            telemetry=GnmiProfile(label="Acme cEOS", port=6030),
        )
    )
    with pytest.raises(
        ValueError,
        match=r"kind 'ceos' has two gNMI profiles: core's \(cEOS\) and 'acme\.ceos''s "
        r"\(Acme cEOS\)",
    ):
        reg.telemetry_profile("ceos")


def test_a_definition_without_a_profile_keeps_core_profile() -> None:
    from fabricgym._infrastructure.fabric.nos_registry import NosDefinition, NosRegistry

    reg = NosRegistry()
    reg.register(NosDefinition(vendor="acme", name="ceos", kind="ceos"))
    assert reg.telemetry_profile("ceos") is gnmi_profile.CORE_PROFILES["ceos"]
