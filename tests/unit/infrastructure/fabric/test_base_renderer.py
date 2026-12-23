"""Tests for BaseRenderer routing config emission."""

from __future__ import annotations

import base64
import shlex
from pathlib import Path
from unittest.mock import patch

import pytest

from fabricgym._domain.fabric.bound import BoundInterface, BoundNode
from fabricgym._domain.fabric.config_template import ConfigTemplate
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig, PlatformMapping
from fabricgym._infrastructure.fabric.addressing import AddressPlan
from fabricgym._infrastructure.fabric.base_renderer import BaseRenderer
from tests.platform_helpers import ROLE_DEFAULTS


def _make_platform() -> PlatformMapping:
    return PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="physical",
        addressing=AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
            fabric_prefix=31,
            host_prefix=24,
        ),
        kind_mappings={},
    )


def _leaf_node(name: str = "leaf1") -> BoundNode:
    return BoundNode(
        name=name,
        role=NodeRole.LEAF,
        tier=0,
        profile="sonic-leaf-frr",
        kind="sonic",
        nos_version="202012",
        interfaces=[],
    )


@pytest.mark.unit
class TestResolveRoutingBodyRequiresFabricIp:
    """A routing template that references {fabric_ip} must refuse to render
    when the address plan has none — the old silent `or ""` fallback
    produced `bgp router-id ` (blank), which the switch's vtysh rejects
    only after the invalid config file has already been pushed."""

    def _renderer(self) -> BaseRenderer:
        # Real in-repo templates (fabric/configs) so the test exercises the
        # actual frr-bgp body, not a synthetic one.
        return BaseRenderer(_make_platform(), config_dirs=[Path("fabric")])

    def test_raises_when_plan_has_no_fabric_ip(self) -> None:
        node = _leaf_node()
        with pytest.raises(ValueError) as exc_info:
            self._renderer()._resolve_routing_body(
                node, AddressPlan(), {node.name: node}, "frr-bgp"
            )
        message = str(exc_info.value)
        assert "leaf1" in message
        assert "frr-bgp" in message
        assert "fabric_ip" in message

    def test_renders_when_plan_has_fabric_ip(self) -> None:
        node = _leaf_node()
        plan = AddressPlan()
        plan.set_fabric_ip(node.name, "10.0.0.1")
        body, _tmpl = self._renderer()._resolve_routing_body(
            node, plan, {node.name: node}, "frr-bgp"
        )
        assert "bgp router-id 10.0.0.1" in body


def _linked_pair(
    *, leaf_asn: int | None, leaf_rid: str | None, spine_asn: int | None
) -> tuple[BoundNode, BoundNode, AddressPlan]:
    """leaf1:Ethernet0 (10.0.0.1) -- spine1:Ethernet0 (10.0.0.0), with the
    given BGP identity on each node (None: the bound carries none)."""
    leaf = _leaf_node().model_copy(
        update={
            "interfaces": [
                BoundInterface(name="Ethernet0", port_index=1, peer="spine1", peer_port="Ethernet0")
            ],
            "bgp_asn": leaf_asn,
            "router_id": leaf_rid,
        }
    )
    spine = BoundNode(
        name="spine1",
        role=NodeRole.SPINE,
        tier=1,
        profile="sonic-spine-frr",
        kind="sonic",
        nos_version="202012",
        interfaces=[
            BoundInterface(name="Ethernet0", port_index=1, peer="leaf1", peer_port="Ethernet0")
        ],
        bgp_asn=spine_asn,
    )
    plan = AddressPlan()
    plan.set_ip("leaf1", "Ethernet0", "10.0.0.1", 31)
    plan.set_ip("spine1", "Ethernet0", "10.0.0.0", 31)
    plan.set_fabric_ip("leaf1", "10.0.0.1")
    plan.set_fabric_ip("spine1", "10.0.0.0")
    return leaf, spine, plan


@pytest.mark.unit
class TestRoutingUsesTheBoundsBgpIdentity:
    """Routing templates render the BGP identity the bound carries (stamped
    at build or adopted from the switches), not one derived from the node's
    position among all node names, which differs from what an adopted switch
    runs and shifts whenever a node is added."""

    def _renderer(self) -> BaseRenderer:
        return BaseRenderer(_make_platform(), config_dirs=[Path("fabric")])

    def test_adopted_asns_and_router_id_are_rendered(self) -> None:
        leaf, spine, plan = _linked_pair(leaf_asn=65009, leaf_rid="192.0.2.9", spine_asn=65011)
        body, _tmpl = self._renderer()._resolve_routing_body(
            leaf, plan, {"leaf1": leaf, "spine1": spine}, "frr-bgp"
        )
        assert "router bgp 65009" in body
        assert "bgp router-id 192.0.2.9" in body
        assert "neighbor 10.0.0.0 remote-as 65011" in body

    def test_without_a_bound_identity_the_position_formula_still_applies(self) -> None:
        # Sorted names: leaf1 (index 0), spine1 (index 1); asn_base 65001.
        leaf, spine, plan = _linked_pair(leaf_asn=None, leaf_rid=None, spine_asn=None)
        body, _tmpl = self._renderer()._resolve_routing_body(
            leaf, plan, {"leaf1": leaf, "spine1": spine}, "frr-bgp"
        )
        assert "router bgp 65001" in body
        assert "bgp router-id 10.0.0.1" in body
        assert "neighbor 10.0.0.0 remote-as 65002" in body


@pytest.mark.unit
class TestResolveRoutingShellSafety:
    """S3: routing config must not be injectable via body content."""

    @pytest.mark.parametrize(
        "body",
        [
            "single'quote",  # Used to break the outer `sh -c '...'`.
            "EOF",  # Used to terminate the prior heredoc early.
            "nested\n  'quote' \"double\" $(rm -rf /)",
            "",  # Empty body.
        ],
    )
    def test_routing_command_is_shell_safe(self, body: str) -> None:
        renderer = BaseRenderer(_make_platform())
        tmpl = ConfigTemplate(
            name="bird",
            body="IGNORED",
            config_path="/etc/bird.conf",
            start_command="bird",
        )

        with patch.object(renderer, "_resolve_routing_body", return_value=(body, tmpl)):
            cmds = renderer._resolve_routing(
                node=None,  # type: ignore[arg-type]
                plan=None,  # type: ignore[arg-type]
                node_map={},
                routing_name="bird",
            )

        # Write command + optional start command.
        assert cmds[0].startswith("sh -c '")
        # The outer single-quoted argument must still parse as one token
        # regardless of body content (the prior heredoc form broke here).
        tokens = shlex.split(cmds[0])
        assert tokens[0] == "sh"
        assert tokens[1] == "-c"
        inner = tokens[2]
        # Inner command should be a base64 decode into the config path.
        assert "| base64 -d > /etc/bird.conf" in inner
        # And the encoded segment must round-trip to the original body.
        # Format: "echo <b64> | base64 -d > <path>"
        encoded_token = inner.split()[1]
        assert base64.b64decode(encoded_token).decode("utf-8") == body

    def test_appends_start_command(self) -> None:
        renderer = BaseRenderer(_make_platform())
        tmpl = ConfigTemplate(
            name="bird",
            body="IGNORED",
            config_path="/etc/bird.conf",
            start_command="bird -d",
        )
        with patch.object(renderer, "_resolve_routing_body", return_value=("protocol bgp;", tmpl)):
            cmds = renderer._resolve_routing(
                node=None,  # type: ignore[arg-type]
                plan=None,  # type: ignore[arg-type]
                node_map={},
                routing_name="bird",
            )
        assert cmds[-1] == "bird -d"


@pytest.mark.unit
class TestResolveRoutingRealShellRoundTrip:
    """S3 end-to-end: the emitted `sh -c` command, when executed in a real
    shell with real base64, must reproduce the body byte-for-byte. The
    upstream unit tests only verify the emission; this test executes it.
    """

    @pytest.mark.parametrize(
        "body",
        [
            "single'quote",
            "EOF\nstill inside",  # Heredoc-terminator literal.
            "nested\n  'quote' \"double\" $(rm -rf /)",
            "line1\nline2\nline3",
            "",
            # Pathological: every shell-special char plus a literal null.
            "';\"$`|&<>!*?[](){}\\\n\t",
            # Large-ish body to exercise echo/ARG_MAX headroom (~4KB).
            "protocol bgp {\n" + "  # comment\n" * 500 + "}\n",
        ],
    )
    def test_emitted_command_reproduces_body_via_real_shell(
        self, body: str, tmp_path: Path
    ) -> None:
        import subprocess

        renderer = BaseRenderer(_make_platform())
        target = tmp_path / "config.out"
        tmpl = ConfigTemplate(
            name="bird",
            body="IGNORED",
            config_path=str(target),
            start_command=None,
        )

        with patch.object(renderer, "_resolve_routing_body", return_value=(body, tmpl)):
            cmds = renderer._resolve_routing(
                node=None,  # type: ignore[arg-type]
                plan=None,  # type: ignore[arg-type]
                node_map={},
                routing_name="bird",
            )

        # Run the emitted write command in a real shell — this is the
        # actual failure mode the old heredoc form had.
        write_cmd = cmds[0]
        subprocess.run(write_cmd, shell=True, check=True, timeout=10)

        assert target.read_text() == body, (
            f"round-trip mismatch for body repr={body!r}\n"
            f"cmd: {write_cmd}\n"
            f"got: {target.read_text()!r}"
        )
