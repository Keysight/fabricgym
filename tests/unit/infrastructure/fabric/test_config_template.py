"""Tests for config template loading, variable resolution, and routing integration."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from fabricgym._application.template_resolver import TemplateResolver
from fabricgym._domain.fabric.config_template import ConfigTemplate, ExpansionBlock
from tests.fabric_paths_helpers import workspace_is
from tests.platform_helpers import ROLE_DEFAULTS


def _decoded_body(cmd: str) -> str:
    """Decode the base64-encoded body from a routing write command.

    Commands have the form: ``sh -c 'echo <b64> | base64 -d > <path>'``.
    """
    # The second whitespace-separated token of the inner command is the b64.
    inner = cmd[cmd.index("'") + 1 : cmd.rindex("'")]
    encoded = inner.split()[1]
    return base64.b64decode(encoded).decode("utf-8")


# ---------------------------------------------------------------------------
# ConfigTemplate loading
# ---------------------------------------------------------------------------


class TestConfigTemplateLoad:
    def test_load_valid_template(self, tmp_path: Path):
        path = tmp_path / "test.conf.tmpl"
        path.write_text(
            "---\n"
            "file_kind: config_template\n"
            "name: test\n"
            "config_path: /etc/test.conf\n"
            "start_command: test-daemon\n"
            "expand:\n"
            "  peer_configs:\n"
            "    over: fabric_peers\n"
            "    template:\n"
            "      - 'neighbor {peer_ip} as {peer_asn}'\n"
            "---\n"
            "router id {fabric_ip};\n"
            "{peer_configs}\n"
        )
        tmpl = ConfigTemplate.load(path)
        assert tmpl.name == "test"
        assert tmpl.config_path == "/etc/test.conf"
        assert tmpl.start_command == "test-daemon"
        assert "peer_configs" in tmpl.expand
        assert tmpl.expand["peer_configs"].over == "fabric_peers"
        assert len(tmpl.expand["peer_configs"].template) == 1
        assert "router id {fabric_ip}" in tmpl.body
        assert "{peer_configs}" in tmpl.body

    def test_load_without_expansions(self, tmp_path: Path):
        path = tmp_path / "simple.conf.tmpl"
        path.write_text(
            "---\n"
            "file_kind: config_template\n"
            "name: simple\n"
            "config_path: /etc/simple.conf\n"
            "start_command: simple-daemon\n"
            "---\n"
            "config line 1\n"
            "config line 2\n"
        )
        tmpl = ConfigTemplate.load(path)
        assert tmpl.expand == {}
        assert "config line 1" in tmpl.body

    def test_load_missing_frontmatter_raises(self, tmp_path: Path):
        path = tmp_path / "bad.conf.tmpl"
        path.write_text("just some text without frontmatter\n")
        with pytest.raises(ValueError, match="frontmatter"):
            ConfigTemplate.load(path)

    def test_load_by_name(self, tmp_path: Path):
        configs_dir = tmp_path / "configs"
        configs_dir.mkdir()
        (configs_dir / "bird-bgp.conf.tmpl").write_text(
            "---\nfile_kind: config_template\nname: bird-bgp\n"
            "config_path: /etc/bird.conf\nstart_command: bird\n"
            "---\nbird config body\n"
        )
        tmpl = ConfigTemplate.load_by_name("bird-bgp", read_dirs=[tmp_path])
        assert tmpl.name == "bird-bgp"

    def test_load_by_name_not_found(self, tmp_path: Path):
        (tmp_path / "configs").mkdir()
        with pytest.raises(FileNotFoundError, match="nonexistent"):
            ConfigTemplate.load_by_name("nonexistent", read_dirs=[tmp_path])

    def test_body_preserves_braces(self, tmp_path: Path):
        """Literal braces in config body (e.g., BIRD syntax) are preserved."""
        path = tmp_path / "braces.conf.tmpl"
        path.write_text(
            "---\nfile_kind: config_template\nname: braces\n"
            "config_path: /etc/test.conf\nstart_command: test\n"
            "---\n"
            "protocol device {}\n"
            "protocol kernel { ipv4 { export all; }; }\n"
        )
        tmpl = ConfigTemplate.load(path)
        assert "protocol device {}" in tmpl.body
        assert "{ export all; }" in tmpl.body

    def test_load_constants_list_expansion(self, tmp_path: Path):
        """Expansion blocks can iterate over a list defined in constants."""
        path = tmp_path / "expand.conf.tmpl"
        path.write_text(
            "---\n"
            "file_kind: config_template\n"
            "name: expand-test\n"
            "config_path: /etc/test.conf\n"
            "start_command: test\n"
            "constants:\n"
            "  speeds:\n"
            "    - {speed: 100G, threshold: 1500}\n"
            "    - {speed: 400G, threshold: 375}\n"
            "expand:\n"
            "  speed_entries:\n"
            "    over: speeds\n"
            "    template:\n"
            "      - '  port-speed {speed} threshold {threshold}'\n"
            "---\n"
            "headroom\n"
            "{speed_entries}\n"
        )
        tmpl = ConfigTemplate.load(path)
        assert "speed_entries" in tmpl.expand
        assert tmpl.expand["speed_entries"].over == "speeds"
        assert isinstance(tmpl.constants["speeds"], list)


# ---------------------------------------------------------------------------
# Template resolver: literal braces survive resolution
# ---------------------------------------------------------------------------


class TestTemplateResolverBraces:
    """Verify the regex-based resolver handles non-variable braces correctly."""

    def test_literal_braces_pass_through(self):
        resolver = TemplateResolver()
        template = "protocol device {}"
        result = resolver.resolve_deploy_time(template, {"ip": "10.0.0.1"})
        assert result == "protocol device {}"

    def test_mixed_variables_and_literal_braces(self):
        resolver = TemplateResolver()
        template = "protocol kernel { ipv4 { export all; }; } router id {ip};"
        result = resolver.resolve_deploy_time(template, {"ip": "10.0.0.1"})
        assert result == "protocol kernel { ipv4 { export all; }; } router id 10.0.0.1;"

    def test_unknown_variables_preserved(self):
        resolver = TemplateResolver()
        template = "id {fabric_ip}; peer {peer_configs}"
        result = resolver.resolve_deploy_time(template, {"fabric_ip": "10.0.0.1"})
        assert result == "id 10.0.0.1; peer {peer_configs}"

    def test_build_time_preserves_deploy_time_vars(self):
        resolver = TemplateResolver()
        template = "ip addr add {ip}/{prefix_len} dev {interface}"
        result = resolver.resolve_build_time(template, {"interface": "eth1"})
        assert result == "ip addr add {ip}/{prefix_len} dev eth1"

    def test_build_time_literal_braces_pass_through(self):
        resolver = TemplateResolver()
        template = "config { setting = {mtu}; }"
        result = resolver.resolve_build_time(template, {"mtu": "9000"})
        assert result == "config { setting = 9000; }"

    def test_peer_config_with_braces(self):
        """BIRD BGP peer config has many literal braces."""
        resolver = TemplateResolver()
        template = "protocol bgp {peer_name} { local as {local_asn}; neighbor {peer_ip} as {peer_asn}; ipv4 { import all; export all; }; }"
        result = resolver.resolve_deploy_time(
            template,
            {
                "peer_name": "leaf1",
                "local_asn": "65001",
                "peer_ip": "10.0.0.1",
                "peer_asn": "65002",
            },
        )
        assert (
            result
            == "protocol bgp leaf1 { local as 65001; neighbor 10.0.0.1 as 65002; ipv4 { import all; export all; }; }"
        )


# ---------------------------------------------------------------------------
# Routing integration in BaseRenderer
# ---------------------------------------------------------------------------


class TestRoutingRendering:
    """Test that routing config templates are resolved into exec commands."""

    def _make_config_template(self, tmp_path: Path) -> Path:
        configs_dir = tmp_path / "fabric" / "configs"
        configs_dir.mkdir(parents=True)
        (configs_dir / "test-routing.conf.tmpl").write_text(
            "---\n"
            "file_kind: config_template\n"
            "name: test-routing\n"
            "config_path: /etc/test.conf\n"
            "start_command: test-daemon\n"
            "constants:\n"
            "  asn_base: 65001\n"
            "expand:\n"
            "  peer_configs:\n"
            "    over: fabric_peers\n"
            "    template:\n"
            "      - 'neighbor {peer_ip} remote-as {peer_asn}'\n"
            "---\n"
            "hostname {fabric_ip}\n"
            "{peer_configs}\n"
        )
        return configs_dir

    def test_routing_generates_write_and_start_commands(self, tmp_path: Path, monkeypatch):
        configs_dir = self._make_config_template(tmp_path)
        workspace_is(monkeypatch, tmp_path)  # the library

        from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
        from fabricgym._domain.fabric.graph import NodeRole
        from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
        from fabricgym._infrastructure.fabric.addressing import AddressAllocator
        from fabricgym._infrastructure.fabric.base_renderer import BaseRenderer

        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="test",
            addressing=AddressingConfig(
                source="allocate",
                fabric_base="10.0.0.0/16",
                host_base="10.1.0.0/16",
            ),
            kind_mappings={"linux": KindMapping(config_method="exec", telemetry="none")},
        )

        spine = BoundNode(
            name="spine1",
            role=NodeRole.SPINE,
            tier=1,
            profile="s",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
            ],
            routing=["test-routing"],
        )
        leaf = BoundNode(
            name="leaf1",
            role=NodeRole.LEAF,
            tier=0,
            profile="s",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
                BoundInterface(name="eth2", port_index=2, peer="host1", peer_port="eth1"),
            ],
            routing=["test-routing"],
        )
        host = BoundNode(
            name="host1",
            role=NodeRole.HOST,
            tier=-1,
            group="leaf1",
            profile="l",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth2"),
            ],
        )
        from fabricgym._domain.fabric.bound import BoundLink

        # Real links so the allocator assigns interface IPs (and from them,
        # per-node fabric_ips) — routing templates that reference {fabric_ip}
        # refuse to render without one.
        bound = BoundTopology(
            name="test",
            template="clos",
            params={"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
            platform="test",
            nodes=[spine, leaf, host],
            links=[
                BoundLink(src_node="spine1", src_port="eth1", dst_node="leaf1", dst_port="eth1"),
                BoundLink(src_node="leaf1", src_port="eth2", dst_node="host1", dst_port="eth1"),
            ],
        )
        plan = AddressAllocator(platform.addressing).allocate(bound)
        renderer = BaseRenderer(platform)

        # Test spine commands (has routing, no host-facing interfaces)
        spine_cmds = renderer.resolve_node_commands(spine, plan, bound)
        config_write_cmds = [c for c in spine_cmds if "sh -c" in c]
        start_cmds = [c for c in spine_cmds if c == "test-daemon"]
        assert len(config_write_cmds) == 1
        assert len(start_cmds) == 1
        assert "/etc/test.conf" in config_write_cmds[0]
        assert "neighbor" in _decoded_body(config_write_cmds[0])  # expansion resolved
        # Test leaf commands (has routing + host-facing interfaces)
        leaf_cmds = renderer.resolve_node_commands(leaf, plan, bound)
        leaf_config_cmds = [c for c in leaf_cmds if "sh -c" in c]
        assert len(leaf_config_cmds) == 1
        assert "hostname" in _decoded_body(leaf_config_cmds[0])  # body resolved

        # Test host commands (no routing)
        host_cmds = renderer.resolve_node_commands(host, plan, bound)
        assert not any("sh -c" in c for c in host_cmds)
        assert not any("test-daemon" in c for c in host_cmds)

    def test_constants_list_expansion(self, tmp_path: Path, monkeypatch):
        """Expansion blocks over constants lists resolve correctly."""
        configs_dir = tmp_path / "fabric" / "configs"
        configs_dir.mkdir(parents=True)
        (configs_dir / "expand-test.conf.tmpl").write_text(
            "---\n"
            "file_kind: config_template\n"
            "name: expand-test\n"
            "config_path: /etc/test.conf\n"
            "start_command: test\n"
            "constants:\n"
            "  speeds:\n"
            "    - {speed: 100G, threshold: 1500}\n"
            "    - {speed: 400G, threshold: 375}\n"
            "expand:\n"
            "  speed_entries:\n"
            "    over: speeds\n"
            "    template:\n"
            "      - '  port-speed {speed} threshold {threshold}'\n"
            "---\n"
            "headroom\n"
            "{speed_entries}\n"
        )
        workspace_is(monkeypatch, tmp_path)  # the library

        from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
        from fabricgym._domain.fabric.graph import NodeRole
        from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
        from fabricgym._infrastructure.fabric.addressing import AddressAllocator
        from fabricgym._infrastructure.fabric.base_renderer import BaseRenderer

        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="test",
            addressing=AddressingConfig(
                source="allocate",
                fabric_base="10.0.0.0/16",
                host_base="10.1.0.0/16",
            ),
            kind_mappings={"linux": KindMapping(config_method="exec", telemetry="none")},
        )
        node = BoundNode(
            name="leaf1",
            role=NodeRole.LEAF,
            tier=0,
            profile="s",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
            ],
            routing=["expand-test"],
        )
        spine = BoundNode(
            name="spine1",
            role=NodeRole.SPINE,
            tier=1,
            profile="s",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
            ],
        )
        bound = BoundTopology(
            name="test",
            template="clos",
            params={"spines": 1, "leaves": 1},
            platform="test",
            nodes=[node, spine],
            links=[],
        )
        plan = AddressAllocator(platform.addressing).allocate(bound)
        renderer = BaseRenderer(platform)

        cmds = renderer.resolve_node_commands(node, plan, bound)
        config_cmd = [c for c in cmds if "sh -c" in c][0]
        body = _decoded_body(config_cmd)
        assert "port-speed 100G threshold 1500" in body
        assert "port-speed 400G threshold 375" in body

    def test_multiple_routing_templates(self, tmp_path: Path, monkeypatch):
        """Multiple routing templates each produce their own config file."""
        configs_dir = tmp_path / "fabric" / "configs"
        configs_dir.mkdir(parents=True)
        (configs_dir / "qos.conf.tmpl").write_text(
            "---\n"
            "file_kind: config_template\n"
            "name: qos\n"
            "config_path: /etc/qos.conf\n"
            "start_command: echo qos\n"
            "---\n"
            "qos for {node_name}\n"
        )
        (configs_dir / "bgp.conf.tmpl").write_text(
            "---\n"
            "file_kind: config_template\n"
            "name: bgp\n"
            "config_path: /etc/bgp.conf\n"
            "start_command: echo bgp\n"
            "---\n"
            "bgp for {node_name}\n"
        )
        workspace_is(monkeypatch, tmp_path)  # the library

        from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
        from fabricgym._domain.fabric.graph import NodeRole
        from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
        from fabricgym._infrastructure.fabric.addressing import AddressAllocator
        from fabricgym._infrastructure.fabric.base_renderer import BaseRenderer

        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="test",
            addressing=AddressingConfig(
                source="allocate",
                fabric_base="10.0.0.0/16",
                host_base="10.1.0.0/16",
            ),
            kind_mappings={"linux": KindMapping(config_method="exec", telemetry="none")},
        )
        node = BoundNode(
            name="leaf1",
            role=NodeRole.LEAF,
            tier=0,
            profile="s",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
            ],
            routing=["qos", "bgp"],
        )
        spine = BoundNode(
            name="spine1",
            role=NodeRole.SPINE,
            tier=1,
            profile="s",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
            ],
        )
        bound = BoundTopology(
            name="test",
            template="clos",
            params={"spines": 1, "leaves": 1},
            platform="test",
            nodes=[node, spine],
            links=[],
        )
        plan = AddressAllocator(platform.addressing).allocate(bound)
        renderer = BaseRenderer(platform)

        cmds = renderer.resolve_node_commands(node, plan, bound)
        config_cmds = [c for c in cmds if "sh -c" in c]
        assert len(config_cmds) == 2
        assert "/etc/qos.conf" in config_cmds[0]
        assert "qos for leaf1" in _decoded_body(config_cmds[0])
        assert "/etc/bgp.conf" in config_cmds[1]
        assert "bgp for leaf1" in _decoded_body(config_cmds[1])


# ---------------------------------------------------------------------------
# Edge cases: expansion blocks
# ---------------------------------------------------------------------------


class TestExpansionEdgeCases:
    """Edge cases for the general expansion mechanism."""

    @pytest.fixture()
    def _rendering_deps(self, tmp_path, monkeypatch):
        """Provide common rendering infrastructure for edge-case tests."""
        from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
        from fabricgym._domain.fabric.graph import NodeRole
        from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
        from fabricgym._infrastructure.fabric.addressing import AddressAllocator
        from fabricgym._infrastructure.fabric.base_renderer import BaseRenderer

        configs_dir = tmp_path / "fabric" / "configs"
        configs_dir.mkdir(parents=True)
        workspace_is(monkeypatch, tmp_path)  # the library

        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="test",
            addressing=AddressingConfig(
                source="allocate",
                fabric_base="10.0.0.0/16",
                host_base="10.1.0.0/16",
            ),
            kind_mappings={"linux": KindMapping(config_method="exec", telemetry="none")},
        )
        leaf = BoundNode(
            name="leaf1",
            role=NodeRole.LEAF,
            tier=0,
            profile="s",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
            ],
        )
        spine = BoundNode(
            name="spine1",
            role=NodeRole.SPINE,
            tier=1,
            profile="s",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
            ],
        )
        bound = BoundTopology(
            name="test",
            template="clos",
            params={"spines": 1, "leaves": 1},
            platform="test",
            nodes=[leaf, spine],
            links=[],
        )
        plan = AddressAllocator(platform.addressing).allocate(bound)
        renderer = BaseRenderer(platform)
        self.configs_dir = configs_dir
        self.leaf = leaf
        self.bound = bound
        self.plan = plan
        self.renderer = renderer

    def _write_tmpl(self, name: str, content: str) -> None:
        (self.configs_dir / f"{name}.conf.tmpl").write_text(content)

    def _render(self, tmpl_name: str) -> str:
        """Render a template and return the decoded config body."""
        self.leaf.routing = [tmpl_name]
        cmds = self.renderer.resolve_node_commands(self.leaf, self.plan, self.bound)
        config_cmds = [c for c in cmds if "sh -c" in c]
        assert len(config_cmds) == 1
        return _decoded_body(config_cmds[0])

    @pytest.mark.usefixtures("_rendering_deps")
    def test_expansion_over_missing_constant_raises(self):
        """Referencing a constants key that doesn't exist raises ValueError."""
        self._write_tmpl(
            "bad-ref",
            "---\n"
            "file_kind: config_template\n"
            "name: bad-ref\n"
            "config_path: /etc/test.conf\n"
            "start_command: test\n"
            "expand:\n"
            "  entries:\n"
            "    over: nonexistent\n"
            "    template:\n"
            "      - 'line {val}'\n"
            "---\n"
            "{entries}\n",
        )
        with pytest.raises(ValueError, match="not found.*built-in source.*fabric_peers"):
            self._render("bad-ref")

    @pytest.mark.usefixtures("_rendering_deps")
    def test_expansion_over_scalar_constant_raises(self):
        """A constants key that is a scalar (not a list) raises ValueError."""
        self._write_tmpl(
            "scalar-ref",
            "---\n"
            "file_kind: config_template\n"
            "name: scalar-ref\n"
            "config_path: /etc/test.conf\n"
            "start_command: test\n"
            "constants:\n"
            "  mtu: 9000\n"
            "expand:\n"
            "  entries:\n"
            "    over: mtu\n"
            "    template:\n"
            "      - 'mtu {val}'\n"
            "---\n"
            "{entries}\n",
        )
        with pytest.raises(ValueError, match="mtu.*list of dicts"):
            self._render("scalar-ref")

    @pytest.mark.usefixtures("_rendering_deps")
    def test_expansion_over_empty_list(self):
        """An empty constants list produces an empty expansion (no crash)."""
        self._write_tmpl(
            "empty-list",
            "---\n"
            "file_kind: config_template\n"
            "name: empty-list\n"
            "config_path: /etc/test.conf\n"
            "start_command: test\n"
            "constants:\n"
            "  items: []\n"
            "expand:\n"
            "  entries:\n"
            "    over: items\n"
            "    template:\n"
            "      - 'row {x}'\n"
            "---\n"
            "before\n"
            "{entries}\n"
            "after\n",
        )
        cmd = self._render("empty-list")
        assert "before" in cmd
        assert "after" in cmd
        assert "row" not in cmd

    @pytest.mark.usefixtures("_rendering_deps")
    def test_multiline_template_per_item(self):
        """Each item can expand multiple template lines."""
        self._write_tmpl(
            "multi-line",
            "---\n"
            "file_kind: config_template\n"
            "name: multi-line\n"
            "config_path: /etc/test.conf\n"
            "start_command: test\n"
            "constants:\n"
            "  vlans:\n"
            "    - {id: 10, name: mgmt}\n"
            "    - {id: 20, name: data}\n"
            "expand:\n"
            "  vlan_configs:\n"
            "    over: vlans\n"
            "    template:\n"
            "      - 'vlan {id}'\n"
            "      - '  name {name}'\n"
            "---\n"
            "{vlan_configs}\n",
        )
        cmd = self._render("multi-line")
        assert "vlan 10" in cmd
        assert "name mgmt" in cmd
        assert "vlan 20" in cmd
        assert "name data" in cmd

    @pytest.mark.usefixtures("_rendering_deps")
    def test_scalar_and_list_constants_coexist(self):
        """Scalar constants resolve in body; list constants drive expansions."""
        self._write_tmpl(
            "mixed",
            "---\n"
            "file_kind: config_template\n"
            "name: mixed\n"
            "config_path: /etc/test.conf\n"
            "start_command: test\n"
            "constants:\n"
            "  mtu: 9216\n"
            "  speeds:\n"
            "    - {speed: 100G}\n"
            "expand:\n"
            "  speed_lines:\n"
            "    over: speeds\n"
            "    template:\n"
            "      - 'speed {speed}'\n"
            "---\n"
            "mtu {mtu}\n"
            "{speed_lines}\n",
        )
        cmd = self._render("mixed")
        assert "mtu 9216" in cmd
        assert "speed 100G" in cmd

    @pytest.mark.usefixtures("_rendering_deps")
    def test_multiple_expansion_blocks(self):
        """Multiple expansion blocks in one template each resolve independently."""
        self._write_tmpl(
            "multi-expand",
            "---\n"
            "file_kind: config_template\n"
            "name: multi-expand\n"
            "config_path: /etc/test.conf\n"
            "start_command: test\n"
            "constants:\n"
            "  asn_base: 65001\n"
            "  speeds:\n"
            "    - {speed: 400G}\n"
            "expand:\n"
            "  peer_configs:\n"
            "    over: fabric_peers\n"
            "    template:\n"
            "      - 'neighbor {peer_ip}'\n"
            "  speed_lines:\n"
            "    over: speeds\n"
            "    template:\n"
            "      - 'port-speed {speed}'\n"
            "---\n"
            "{peer_configs}\n"
            "{speed_lines}\n",
        )
        cmd = self._render("multi-expand")
        assert "neighbor" in cmd
        assert "port-speed 400G" in cmd

    @pytest.mark.usefixtures("_rendering_deps")
    def test_no_expansion_blocks(self):
        """A template with no expand blocks still resolves body variables."""
        self._write_tmpl(
            "no-expand",
            "---\n"
            "file_kind: config_template\n"
            "name: no-expand\n"
            "config_path: /etc/test.conf\n"
            "start_command: test\n"
            "constants:\n"
            "  mtu: 1500\n"
            "---\n"
            "hostname {node_name}\n"
            "mtu {mtu}\n",
        )
        cmd = self._render("no-expand")
        assert "hostname leaf1" in cmd
        assert "mtu 1500" in cmd

    @pytest.mark.usefixtures("_rendering_deps")
    def test_fabric_peers_expansion_skips_host_peers(self):
        """fabric_peers expansion only includes fabric-facing neighbors."""
        from fabricgym._domain.fabric.bound import BoundInterface, BoundNode
        from fabricgym._domain.fabric.graph import NodeRole

        self._write_tmpl(
            "peers-only",
            "---\n"
            "file_kind: config_template\n"
            "name: peers-only\n"
            "config_path: /etc/test.conf\n"
            "start_command: test\n"
            "constants:\n"
            "  asn_base: 65001\n"
            "expand:\n"
            "  peer_configs:\n"
            "    over: fabric_peers\n"
            "    template:\n"
            "      - 'neighbor {peer_name}'\n"
            "---\n"
            "{peer_configs}\n",
        )
        # Add a host to the topology
        host = BoundNode(
            name="host1",
            role=NodeRole.HOST,
            tier=-1,
            group="leaf1",
            profile="h",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth2"),
            ],
        )
        # Give leaf a host-facing interface
        self.leaf.interfaces.append(
            BoundInterface(name="eth2", port_index=2, peer="host1", peer_port="eth1"),
        )
        self.bound.nodes.append(host)

        cmd = self._render("peers-only")
        assert "neighbor spine1" in cmd
        assert "host1" not in cmd

    def _readdress(self) -> None:
        from fabricgym._domain.fabric.bound import BoundLink
        from fabricgym._infrastructure.fabric.addressing import AddressAllocator

        # The fixture's topology has no links, so its plan addresses nothing.
        links = [BoundLink(src_node="spine1", src_port="eth1", dst_node="leaf1", dst_port="eth1")]
        if any(n.name == "host1" for n in self.bound.nodes):
            links.append(
                BoundLink(src_node="leaf1", src_port="eth2", dst_node="host1", dst_port="eth1")
            )
        self.bound.links = links
        self.plan = AddressAllocator(self.renderer._platform.addressing).allocate(self.bound)

    def _add_host(self):
        from fabricgym._domain.fabric.bound import BoundInterface, BoundNode
        from fabricgym._domain.fabric.graph import NodeRole

        host = BoundNode(
            name="host1",
            role=NodeRole.HOST,
            tier=-1,
            group="leaf1",
            profile="h",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth2"),
            ],
        )
        self.leaf.interfaces.append(
            BoundInterface(name="eth2", port_index=2, peer="host1", peer_port="eth1"),
        )
        self.bound.nodes.append(host)
        self._readdress()

    def _subnet(self, node: str, iface: str) -> str:
        import ipaddress

        ip = self.plan.get_ip(node, iface)
        plen = self.plan.get_prefix_len(node, iface)
        return str(ipaddress.ip_interface(f"{ip}/{plen}").network)

    @pytest.mark.usefixtures("_rendering_deps")
    def test_interfaces_expansion_iterates_addressed_interfaces(self):
        self._write_tmpl(
            "ifaces",
            "---\n"
            "file_kind: config_template\n"
            "name: ifaces\n"
            "config_path: /etc/test.conf\n"
            "expand:\n"
            "  lines:\n"
            "    over: interfaces\n"
            "    template:\n"
            "      - '{interface} {ip}/{prefix_len} net {network}/{prefix_len}"
            " peer {peer_name} host {is_host_link}'\n"
            "---\n"
            "{lines}\n",
        )
        self._add_host()
        body = self._render("ifaces")
        lines = body.splitlines()
        assert len(lines) == 2
        fabric = f"net {self._subnet('leaf1', 'eth1')} peer spine1 host false"
        host = f"net {self._subnet('leaf1', 'eth2')} peer host1 host true"
        assert lines[0].startswith(f"eth1 {self.plan.get_ip('leaf1', 'eth1')}/")
        assert lines[0].endswith(fabric)
        assert lines[1].startswith("eth2 ") and lines[1].endswith(host)

    @pytest.mark.usefixtures("_rendering_deps")
    def test_interfaces_expansion_skips_an_interface_without_an_address(self):
        from fabricgym._domain.fabric.bound import BoundInterface

        self._write_tmpl(
            "ifaces2",
            "---\n"
            "file_kind: config_template\n"
            "name: ifaces2\n"
            "config_path: /etc/test.conf\n"
            "expand:\n"
            "  lines:\n"
            "    over: interfaces\n"
            "    template:\n"
            "      - '{interface}'\n"
            "---\n"
            "{lines}\n",
        )
        # A port the plan never addressed (no peer in the topology).
        self.leaf.interfaces.append(
            BoundInterface(name="eth9", port_index=9, peer="nowhere", peer_port="eth1")
        )
        self._readdress()
        assert self._render("ifaces2").splitlines() == ["eth1"]

    @pytest.mark.usefixtures("_rendering_deps")
    def test_frr_bgp_redistributes_only_the_nodes_link_subnets(self):
        repo_tmpl = (
            Path(__file__).resolve().parents[4] / "fabricgym/sonic/data/configs/frr-bgp.conf.tmpl"
        )
        self._write_tmpl("frr-bgp", repo_tmpl.read_text())
        self._add_host()
        self.leaf.routing = ["frr-bgp"]
        cmds = self.renderer.resolve_node_commands(self.leaf, self.plan, self.bound)
        body = _decoded_body(next(c for c in cmds if "base64 -d" in c))
        entries = [ln for ln in body.splitlines() if ln.startswith("ip prefix-list")]
        assert entries == [
            f"ip prefix-list FABRICGYM-FABRIC permit {self._subnet('leaf1', 'eth1')}",
            f"ip prefix-list FABRICGYM-FABRIC permit {self._subnet('leaf1', 'eth2')}",
        ]
        assert "32.0.0.0" not in body


# ---------------------------------------------------------------------------
# Edge cases: routing field coercion
# ---------------------------------------------------------------------------


class TestRoutingCoercion:
    """Verify routing field accepts str, list, and None in both models."""

    def test_profile_routing_string_coerced_to_list(self):
        from fabricgym._domain.fabric.profile import DeviceProfile

        p = DeviceProfile(
            name="t",
            kind="linux",
            nos_version="1",
            nos_interface_naming="eth{n}",
            routing="bird-bgp",
        )
        assert p.routing == ["bird-bgp"]

    def test_profile_routing_list_preserved(self):
        from fabricgym._domain.fabric.profile import DeviceProfile

        p = DeviceProfile(
            name="t",
            kind="linux",
            nos_version="1",
            nos_interface_naming="eth{n}",
            routing=["qos", "bgp"],
        )
        assert p.routing == ["qos", "bgp"]

    def test_profile_routing_none_preserved(self):
        from fabricgym._domain.fabric.profile import DeviceProfile

        p = DeviceProfile(name="t", kind="linux", nos_version="1", nos_interface_naming="eth{n}")
        assert p.routing is None

    def test_bound_node_routing_string_coerced_to_list(self):
        from fabricgym._domain.fabric.bound import BoundNode
        from fabricgym._domain.fabric.graph import NodeRole

        n = BoundNode(
            name="n",
            role=NodeRole.LEAF,
            tier=0,
            profile="p",
            kind="linux",
            nos_version="1",
            interfaces=[],
            routing="bird-bgp",
        )
        assert n.routing == ["bird-bgp"]

    def test_bound_node_routing_none_no_commands(self, tmp_path, monkeypatch):
        """A node with routing=None produces no config write commands."""
        from fabricgym._domain.fabric.bound import BoundInterface, BoundNode, BoundTopology
        from fabricgym._domain.fabric.graph import NodeRole
        from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
        from fabricgym._infrastructure.fabric.addressing import AddressAllocator
        from fabricgym._infrastructure.fabric.base_renderer import BaseRenderer

        monkeypatch.chdir(tmp_path)
        platform = PlatformMapping(
            role_defaults=ROLE_DEFAULTS,
            name="test",
            addressing=AddressingConfig(
                source="allocate",
                fabric_base="10.0.0.0/16",
                host_base="10.1.0.0/16",
            ),
            kind_mappings={"linux": KindMapping(config_method="exec", telemetry="none")},
        )
        node = BoundNode(
            name="leaf1",
            role=NodeRole.LEAF,
            tier=0,
            profile="s",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
            ],
            routing=None,
        )
        spine = BoundNode(
            name="spine1",
            role=NodeRole.SPINE,
            tier=1,
            profile="s",
            kind="linux",
            nos_version="1",
            interfaces=[
                BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
            ],
        )
        bound = BoundTopology(
            name="test",
            template="clos",
            params={},
            platform="test",
            nodes=[node, spine],
            links=[],
        )
        plan = AddressAllocator(platform.addressing).allocate(bound)
        renderer = BaseRenderer(platform)
        cmds = renderer.resolve_node_commands(node, plan, bound)
        assert not any("sh -c" in c for c in cmds)


# ---------------------------------------------------------------------------
# Edge cases: ConfigTemplate model
# ---------------------------------------------------------------------------


class TestExpansionBlockModel:
    """Verify ExpansionBlock and ConfigTemplate model constraints."""

    def test_expansion_block_requires_over_and_template(self):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            ExpansionBlock(over="fabric_peers")  # type: ignore[call-arg]
        with pytest.raises(ValidationError):
            ExpansionBlock(template=["x"])  # type: ignore[call-arg]

    def test_expansion_block_valid(self):
        block = ExpansionBlock(over="fabric_peers", template=["neighbor {peer_ip}"])
        assert block.over == "fabric_peers"
        assert block.template == ["neighbor {peer_ip}"]

    def test_config_template_expand_parsed_from_yaml(self, tmp_path: Path):
        """Full round-trip: YAML with expand block loads correctly."""
        path = tmp_path / "rt.conf.tmpl"
        path.write_text(
            "---\n"
            "file_kind: config_template\n"
            "name: rt\n"
            "config_path: /etc/rt.conf\n"
            "start_command: rt\n"
            "constants:\n"
            "  asn_base: 65001\n"
            "  items:\n"
            "    - {a: 1, b: 2}\n"
            "expand:\n"
            "  peers:\n"
            "    over: fabric_peers\n"
            "    template:\n"
            "      - 'peer {peer_ip}'\n"
            "  rows:\n"
            "    over: items\n"
            "    template:\n"
            "      - '{a} {b}'\n"
            "---\n"
            "{peers}\n{rows}\n"
        )
        tmpl = ConfigTemplate.load(path)
        assert len(tmpl.expand) == 2
        assert tmpl.expand["peers"].over == "fabric_peers"
        assert tmpl.expand["rows"].over == "items"
        assert isinstance(tmpl.constants["items"], list)


def test_base_renderer_uses_explicit_config_dirs(tmp_path: Path):
    from fabricgym._domain.fabric.platform import AddressingConfig, KindMapping, PlatformMapping
    from fabricgym._infrastructure.fabric.base_renderer import BaseRenderer

    cfg = tmp_path / "configs"
    cfg.mkdir()
    (cfg / "my-bgp.conf.tmpl").write_text(
        "---\nfile_kind: config_template\nname: my-bgp\n"
        "config_path: /etc/x.conf\nstart_command: x\n---\nbody {node_name}\n"
    )
    platform = PlatformMapping(
        role_defaults=ROLE_DEFAULTS,
        name="t",
        addressing=AddressingConfig(
            source="allocate",
            fabric_base="10.0.0.0/16",
            host_base="10.1.0.0/16",
        ),
        kind_mappings={"linux": KindMapping(config_method="exec", telemetry="none")},
    )
    renderer = BaseRenderer(platform, config_dirs=[tmp_path])
    tmpl = renderer._load_config_template("my-bgp")
    assert tmpl.name == "my-bgp"
