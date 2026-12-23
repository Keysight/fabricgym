"""Shipped-defaults registry + role merge."""

from __future__ import annotations

import pytest

from fabricgym._application.fabric_defaults import (
    expand_role,
    merge_role,
    profile_for,
)
from fabricgym._domain.fabric.spec import L2Config, RoleConfig
from fabricgym._infrastructure.fabric.nos_registry import default_nos_registry
from tests.platform_helpers import shipped_role_defaults

# The role defaults each shipped platform file carries. Changing a row changes
# what every fabric that omits `routing:`/`nos:` builds on that platform.
_SHIPPED_ROLE_DEFAULTS = {
    "containerlab": {
        "spine": {"nos": "sonic", "version": "202305", "routing": "bird-bgp"},
        "leaf": {"nos": "sonic", "version": "202305", "routing": "bird-bgp"},
        "host": {"nos": "linux"},
    },
    "physical": {
        "spine": {"nos": "sonic", "version": "202012", "routing": "frr-bgp"},
        "leaf": {"nos": "sonic", "version": "202012", "routing": "frr-bgp"},
        "host": {"nos": "linux"},
    },
    "physical-l2": {
        "spine": {"nos": "sonic", "version": "202012"},
        "leaf": {"nos": "sonic", "version": "202012"},
        "host": {"nos": "linux"},
    },
    "nic-host": {
        "spine": {"nos": "linux"},
        "leaf": {"nos": "linux"},
        "host": {"nos": "linux"},
    },
}


@pytest.mark.parametrize("platform", sorted(_SHIPPED_ROLE_DEFAULTS))
def test_shipped_platform_role_defaults(platform):
    rd = shipped_role_defaults(platform)
    assert rd.model_dump(mode="json", exclude_none=True) == _SHIPPED_ROLE_DEFAULTS[platform]


def test_platform_defaults_routing():
    assert shipped_role_defaults("containerlab").spine.routing == "bird-bgp"
    assert shipped_role_defaults("physical").spine.routing == "frr-bgp"


def test_physical_l2_defaults_have_no_routing():
    """physical-l2 is addressing source: none — there are never fabric IPs
    to render a routing template from, so a routing default would make
    every default build on this platform undeployable (deploy refuses
    routing-on-source-none with DeployValidationHalt). A spec can't unset
    a default (merge_role drops None overrides), so the default itself
    must be empty."""
    for role in ("spine", "leaf"):
        assert getattr(shipped_role_defaults("physical-l2"), role).routing is None


@pytest.mark.parametrize(
    "nos,role,presets,expected",
    [
        ("sonic", "spine", ["bird-bgp"], "sonic-spine-bgp"),
        ("sonic", "leaf", ["bird-bgp"], "sonic-leaf-bgp"),
        ("sonic", "spine", ["frr-bgp"], "sonic-spine-frr"),
        ("sonic", "leaf", ["frr-bgp"], "sonic-leaf-frr"),
        ("sonic", "spine", [], "sonic-spine"),
        ("sonic", "leaf", [], "sonic-leaf"),
        ("linux", "spine", ["bird-bgp"], "netshoot-router-bgp"),
        ("linux", "leaf", [], "netshoot-router"),
        ("linux", "host", [], "netshoot-host"),
        ("nxos-9500v", "spine", ["nxos-rocev2-qos", "nxos-bgp"], "nxos-spine-roce"),
        ("nxos-9300v", "leaf", ["nxos-rocev2-qos", "nxos-bgp"], "nxos-leaf-roce"),
    ],
)
def test_profile_for(nos, role, presets, expected):
    assert profile_for(nos, role, presets) == expected


def test_profile_for_unknown_raises():
    with pytest.raises(ValueError):
        profile_for("sonic", "host", ["frr-bgp"])


def test_a_nos_core_does_not_ship_is_named_by_profile_instead():
    # A plugin's host image is not a NOS token core knows; its profile file,
    # shipped into the workspace, is named with `profile:`.
    with pytest.raises(ValueError, match=r"nos='acme-os'.*name it with `profile:`"):
        profile_for("acme-os", "host", [])


def test_merge_role_field_level():
    # gNMI is site plumbing now (SiteNodeSpec.gnmi); RoleConfig no longer
    # carries it, so the cascade merge is plain field-level override.
    base = RoleConfig(nos="sonic", version="202012", routing="frr-bgp")
    over = RoleConfig(routing="bird-bgp")
    merged = merge_role(base, over)
    assert merged.nos == "sonic"  # inherited
    assert merged.version == "202012"  # inherited
    assert merged.routing == "bird-bgp"  # overridden


def test_expand_role():
    assert expand_role("spine") == ["spine", "super_spine"]
    assert expand_role("leaf") == ["leaf", "rail"]
    assert expand_role("host") == ["host"]


def test_gnmi_capable():
    reg = default_nos_registry()
    assert reg.telemetry_profile("sonic") is not None and reg.telemetry_profile("linux") is None


def test_merge_role_deep_merges_l2():
    # roles: tier declares the VLAN; nodes: tier refines with the gateway.
    base = RoleConfig(l2=L2Config(vlan=3, tagged=False))
    over = RoleConfig(l2=L2Config(svi_ip="192.168.3.1/24"))
    merged = merge_role(base, over)
    assert merged.l2 is not None
    assert merged.l2.vlan == 3
    assert merged.l2.svi_ip == "192.168.3.1/24"
    assert merged.l2.tagged is False


def test_merge_role_l2_one_sided():
    with_l2 = RoleConfig(l2=L2Config(vlan=100))
    without = RoleConfig()
    assert merge_role(without, with_l2).l2.vlan == 100
    assert merge_role(with_l2, without).l2.vlan == 100
    assert merge_role(without, without).l2 is None


def test_l2_preset_removed_with_pointer():
    with pytest.raises(ValueError, match="l2:"):
        profile_for("sonic", "leaf", ["l2"])


@pytest.mark.parametrize("role", ["spine", "leaf"])
def test_bird_bgp_fast_is_an_opt_in_linux_preset(role):
    assert profile_for("linux", role, ["bird-bgp-fast"]) == "netshoot-router-bgp-fast"
    # The stock preset is untouched.
    assert profile_for("linux", role, ["bird-bgp"]) == "netshoot-router-bgp"


def test_bird_bgp_fast_template_and_profile_ship_and_agree():
    from pathlib import Path

    import yaml

    from fabricgym._domain.fabric.config_template import ConfigTemplate
    from fabricgym._domain.fabric.profile import DeviceProfile

    fabric = Path(__file__).resolve().parents[3] / "fabric"
    tmpl = ConfigTemplate.load_by_name("bird-bgp-fast", read_dirs=[fabric])
    assert tmpl.name == "bird-bgp-fast"
    assert "merge paths" in tmpl.body
    # Without a short kernel scan time BIRD leaves a stale kernel route for up to a minute
    # after a link failure: a forwarding loop that reads as a 50 s outage.
    assert "scan time 1" in tmpl.body
    assert "connect retry time" in str(tmpl.expand)  # the timers ride on each peer line
    profiles = fabric / "profiles"
    raw = yaml.safe_load((profiles / "netshoot-router-bgp-fast.yaml").read_text())
    assert DeviceProfile.model_validate(raw).routing == ["bird-bgp-fast"]
