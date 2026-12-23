"""Physical renderer — produces per-node SSH command plans."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._infrastructure.fabric.addressing import AddressPlan
from fabricgym._infrastructure.fabric.base_renderer import BaseRenderer
from fabricgym._infrastructure.fabric.nos_adapter import get_adapter


@dataclass
class NodeCommandPlan:
    """Resolved command plan for a single node."""

    node_name: str
    credential_ref: str | None
    control_address: str
    commands: list[str]
    save_command: str | None


class PhysicalRenderer(BaseRenderer):
    """Render BoundTopology into per-node command plans for SSH delivery."""

    def __init__(self, platform, config_dirs: list[Path] | None = None) -> None:
        super().__init__(platform, config_dirs)

    def render_routing_only(self, bound: BoundTopology, plan: AddressPlan) -> list[NodeCommandPlan]:
        """The routing (`node.routing`) commands of each node, as command plans.

        Interface and global config reach a physical node from
        NodeDesiredState through the merge/replace deploy paths, but routing
        daemon config (BGP/FRR) isn't modeled by NodeDesiredState yet, so it
        is rendered here.

        `save_command` is only set when there are actual routing commands
        for this node -- an idempotent re-deploy
        with zero routing changes must not persist an unrelated `config
        save` on a SONiC node (that dumps the switch's entire live runtime
        config to disk, including any other operator's unsaved changes).
        """
        node_map = {n.name: n for n in bound.nodes}
        cmd_plans: list[NodeCommandPlan] = []
        for node in bound.nodes:
            commands: list[str] = []
            if node.routing:
                for routing_name in node.routing:
                    commands.extend(self._resolve_routing(node, plan, node_map, routing_name))
            adapter = get_adapter(node.kind)
            wrapped = adapter.wrap_session(commands)
            control_address = node.host or ""
            cmd_plans.append(
                NodeCommandPlan(
                    node_name=node.name,
                    credential_ref=node.credential_ref,
                    control_address=control_address,
                    commands=wrapped,
                    save_command=adapter.save_command() if commands else None,
                )
            )
        return cmd_plans

    def render_host_routes_only(
        self, bound: BoundTopology, plan: AddressPlan
    ) -> list[NodeCommandPlan]:
        """Push only the `ip route` lines from linux-host `interface_config`.

        Desired-state kinds get interface IPs from the merge/replace deploy
        paths (`ip addr replace`), but the merge/replace desired-state model doesn't
        represent default routes yet -- so the two `ip route` lines from a
        linux host's `host_link_config` (`ip route del default` / `ip
        route add default via {peer_ip}`) are resolved and pushed here.
        The `ip addr add` line from the same profile is deliberately
        dropped: `ip addr add` is not idempotent, and re-pushing it after
        the merge planner's `ip addr replace` already set the same address
        would fail non-zero.
        """
        cmd_plans: list[NodeCommandPlan] = []
        for node in bound.nodes:
            if node.kind != "linux":
                continue
            resolved = self.resolve_interface_config(node, plan)
            commands = [cmd for cmd in resolved if cmd.startswith("ip route")]
            adapter = get_adapter(node.kind)
            wrapped = adapter.wrap_session(commands)
            control_address = node.host or ""
            cmd_plans.append(
                NodeCommandPlan(
                    node_name=node.name,
                    credential_ref=node.credential_ref,
                    control_address=control_address,
                    commands=wrapped,
                    save_command=None,
                )
            )
        return cmd_plans
