from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from fabricgym._domain.fabric.bound import BoundLink, BoundTopology
from fabricgym._domain.fabric.platform import PlatformMapping
from fabricgym._infrastructure.fabric.addressing import AddressPlan
from fabricgym._infrastructure.fabric.base_renderer import BaseRenderer


def clab_endpoint_names(
    bound: BoundTopology, platform: PlatformMapping
) -> dict[str, dict[str, str]]:
    """``{node: {nos_port: endpoint}}`` for every port whose containerlab link
    endpoint is named differently from its NOS interface name.

    A kind mapping's ``endpoint_format`` names the container side of a link by
    the port's position (``port_index``, 1-based) rather than its NOS name:
    docker-sonic-vs is wired as eth1, eth2, ... and creates its own
    Ethernet0, Ethernet4, ... ports from them.
    """
    names: dict[str, dict[str, str]] = {}
    for node in bound.nodes:
        mapping = platform.kind_mappings.get(node.kind)
        if mapping is None or mapping.endpoint_format is None:
            continue
        renamed = {
            iface.name: mapping.endpoint_format.format(index=iface.port_index)
            for iface in node.interfaces
        }
        renamed = {nos: ep for nos, ep in renamed.items() if nos != ep}
        if renamed:
            names[node.name] = renamed
    return names


@dataclass
class RenderedTopology:
    """Result of rendering a containerlab topology."""

    clab_yaml: str
    startup_configs: dict[str, str] = field(default_factory=dict)


class ContainerlabRenderer(BaseRenderer):
    def __init__(self, platform: PlatformMapping, config_dirs: list[Path] | None = None) -> None:
        super().__init__(platform, config_dirs)

    def render(self, bound: BoundTopology, plan: AddressPlan) -> str:
        """Render containerlab YAML (backward-compatible string return)."""
        return self.render_full(bound, plan).clab_yaml

    def render_full(
        self,
        bound: BoundTopology,
        plan: AddressPlan,
        *,
        labels: Mapping[str, str] | None = None,
    ) -> RenderedTopology:
        """Render containerlab YAML and any startup-config files.

        ``labels`` go in ``topology.defaults.labels``, which containerlab puts on
        every node container: deploy passes the installation's ownership labels
        (``fabricgym._config.installation.identity``), so cleanup can tell this
        installation's labs from anyone else's. They belong to the rendered file
        only, never to the bound, whose content hash they would otherwise move.
        """
        nodes: dict[str, dict] = {}
        startup_configs: dict[str, str] = {}

        for node in bound.nodes:
            kind_mapping = self._platform.kind_mappings.get(node.kind)
            image = kind_mapping.resolve_image(node.nos_version) if kind_mapping else None
            node_config: dict[str, object] = {}

            if kind_mapping and kind_mapping.clab_kind:
                node_config["kind"] = kind_mapping.clab_kind
            if image:
                node_config["image"] = image
            # Stamp clab's `group:` with our role so a re-import of our own
            # output classifies cleanly even when a node's name doesn't match
            # the importer's name-pattern heuristics (docs/site/contributing/design/fabric-model.md#d-import).
            node_config["group"] = node.role.value
            if kind_mapping and kind_mapping.resources:
                for k, v in kind_mapping.resources.items():
                    node_config[k.replace("_", "-")] = v
            if kind_mapping and kind_mapping.env:
                node_config["env"] = dict(kind_mapping.env)

            if node.config_mode == "verbatim":
                # Verbatim node (D4 config-only fidelity): the resolved blob
                # path IS the startup-config; skip the managed template/exec
                # path entirely for this node.
                if not node.config_source:
                    raise ValueError(
                        f"node {node.name!r} has config_mode='verbatim' but no config_source"
                    )
                node_config["startup-config"] = node.config_source
            elif kind_mapping and kind_mapping.config_method == "ssh":
                # A VM image boots its own NOS; the deployer configures it over
                # SSH once it is up (`ssh_commands`), so it gets no exec lines.
                pass
            elif kind_mapping and kind_mapping.config_method == "startup_config":
                # Generate startup-config for vrnetlab nodes (NX-OS, IOS-XR, etc.)
                config_body = self.resolve_startup_config(node, plan, bound)
                if config_body:
                    config_path = f"startup-configs/{node.name}.cfg"
                    startup_configs[config_path] = config_body
                    node_config["startup-config"] = config_path
            else:
                # Exec-based config for Linux containers
                exec_cmds = self.resolve_node_commands(node, plan, bound)
                if kind_mapping:
                    prelude = list(kind_mapping.boot_commands)
                    if kind_mapping.boot_delay > 0:
                        prelude.insert(0, f"sleep {kind_mapping.boot_delay}")
                    exec_cmds = prelude + exec_cmds
                if exec_cmds:
                    node_config["exec"] = exec_cmds

            nodes[node.name] = node_config

        endpoint_names = clab_endpoint_names(bound, self._platform)

        def endpoint(node: str, port: str) -> str:
            return f"{node}:{endpoint_names.get(node, {}).get(port, port)}"

        # Each link takes the smaller of its two nodes' declared MTUs, so the
        # veth matches what the nodes configure; containerlab's own default
        # (9500) would otherwise black-hole full-size frames from a 1500 host.
        declared_mtu = {n.name: n.defaults.get("mtu") for n in bound.nodes}

        def link(lk: BoundLink) -> dict[str, object]:
            entry: dict[str, object] = {
                "endpoints": [
                    endpoint(lk.src_node, lk.src_port),
                    endpoint(lk.dst_node, lk.dst_port),
                ]
            }
            mtus = [
                int(m)
                for m in (declared_mtu.get(lk.src_node), declared_mtu.get(lk.dst_node))
                if m is not None
            ]
            if mtus:
                entry["mtu"] = min(mtus)
            return entry

        links = [link(lk) for lk in bound.links]

        topology: dict[str, object] = {}
        if labels:
            topology["defaults"] = {"labels": dict(labels)}
        topology.update({"nodes": nodes, "links": links})
        clab_yaml = yaml.dump(
            {"name": bound.name, "topology": topology},
            default_flow_style=False,
            sort_keys=False,
        )

        return RenderedTopology(clab_yaml=clab_yaml, startup_configs=startup_configs)
