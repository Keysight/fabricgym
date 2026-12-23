from __future__ import annotations

import ipaddress
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator

from fabricgym._domain.fabric.gnmi import GnmiConfig
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._utils.yaml_load import safe_load


class DeploymentState(str, Enum):
    """Lifecycle state of a `DeployedTopology`: `deployed`, `failed`, or `destroyed`.

    Since: v1.0.0
    """

    DEPLOYED = "deployed"
    """Deploy finished; the topology is live and usable by `run`."""
    FAILED = "failed"
    """Deploy stopped partway; the record holds what was done so destroy can undo it."""
    DESTROYED = "destroyed"
    """Torn down; `destroyed_at` and `destroyed_by` say when and why."""


class ExecutorConfig(BaseModel, extra="allow"):
    """Executor configuration stored as plain data. Extra fields (container_id, host, user, etc.) are allowed.

    It records how to run commands on a deployed node; the workload layer
    turns it into a live executor. The extra keys each `type` uses:
    'docker' needs `container_id`; 'ssh' needs `host` and takes `interface`
    (the fabric NIC) and `vrf`; 'ixos' carries `host` only and gets no
    executor, because the traffic generator owns the chassis.

    Since: v1.0.0
    """

    type: str = Field(
        description=(
            "Executor kind: 'docker' (containerlab node), 'ssh' (a lab device or host "
            "reached over SSH) or 'ixos' (traffic-generator chassis, which no executor is "
            "built for)."
        )
    )
    credential_ref: str | None = Field(
        default=None,
        description=(
            "Name of the SSH credential in the topology's credential store; None for "
            "'docker' and for SSH that relies on the user's own SSH setup."
        ),
    )


def _legacy_empty_ip_message(field: str) -> str:
    return (
        f"{field}: '' is no longer written for unmanaged interfaces; the "
        "field is omitted instead — re-deploy from the bound topology "
        "to regenerate this file"
    )


class DeployedInterface(BaseModel):
    """One physical interface on a `DeployedNode` as it exists after deploy (IP, peer, speed mode).

    Use [has_l3][fabricgym.fabric.DeployedInterface.has_l3] to ask whether
    the interface is addressed; an absent `ip` means fabricgym does not
    manage its L3, not that it has none.

    Since: v1.0.0
    """

    name: str = Field(description="NOS interface name (e.g. 'Ethernet0', 'eth1').")
    ip: str | None = Field(
        default=None,
        description=(
            "Interface IP address without prefix, as deployed. Absent when fabricgym "
            "does not manage this interface's L3; an empty string is rejected."
        ),
    )
    prefix_len: int | None = Field(
        default=None, description="Prefix length for `ip`; set together with it."
    )
    peer: str = Field(description="Name of the node at the other end of the link.")
    peer_port: str = Field(description="NOS interface name of the peer's end of the link.")
    peer_ip: str | None = Field(
        default=None,
        description=(
            "The peer interface's IP address without prefix (the next hop across this "
            "link); None when the peer's L3 is unmanaged."
        ),
    )
    l1_speed_mode: str | None = Field(
        default=None,
        description="L1 speed mode carried from the bound interface; None leaves the port as is.",
    )

    @field_validator("ip")
    @classmethod
    def _reject_legacy_empty_ip(cls, v: str | None) -> str | None:
        if v == "":
            raise ValueError(_legacy_empty_ip_message("ip"))
        return v

    def has_l3(self) -> bool:
        """True when this interface carries a managed/known L3 address.

        The single blessed check for unmanaged-vs-addressed — never test
        ``ip`` truthiness directly."""
        return self.ip is not None and self.prefix_len is not None


class DeployedNode(BaseModel):
    """One device as actually deployed: reported hostname, executor config, gNMI config, interfaces.

    Identity fields (`name` through `nos_version`) are copied from the
    [BoundNode][]; the rest are what the deployer observed or allocated.
    Workloads, telemetry and impairments address nodes through this record.

    Since: v1.0.0
    """

    name: str = Field(description="Fabric node name, as in the bound topology.")
    role: NodeRole = Field(description="Role the template gave this node.")
    tier: int = Field(
        description=(
            "Layer in the template's hierarchy: -1 for hosts under switches, 0 for "
            "leaf/rail/flat switches, 1 for spines, 2 for super-spines."
        )
    )
    group: str | None = Field(
        default=None,
        description=(
            "For hosts, the switch they hang off (e.g. 'leaf1'); see "
            "`DeployedTopology.hosts_by_group`. None for switches and rail-optimized hosts."
        ),
    )
    profile: str = Field(description="Name of the device profile the node was built from.")
    kind: str = Field(description="Device kind, e.g. 'sonic', 'linux' or 'ixos'.")
    nos_version: str = Field(description="NOS version the profile targets.")
    fabric_ip: str | None = Field(
        default=None,
        description=(
            "The node's address on the data-plane fabric: for a host, its first fabric "
            "interface's IP; for a switch, the IP of its first interface. Workloads "
            "send traffic to it. None when L3 is unmanaged."
        ),
    )
    control_address: str = Field(
        description=(
            "Management address commands and gNMI reach the node on: the container's "
            "management IPv4 on containerlab; the site's dial address or host on "
            "physical platforms. Empty when nothing was known."
        )
    )
    hostname: str | None = Field(
        default=None,
        description=(
            "Hostname the node reported at deploy time (normalized first label); "
            "destroy and subsequent deploys re-check it. None for chassis nodes "
            "fabricgym never SSHes."
        ),
    )
    interfaces: list[DeployedInterface] = Field(
        description="The node's interfaces, one per link end."
    )
    executor: ExecutorConfig = Field(description="How to run commands on this node.")
    gnmi: GnmiConfig | None = Field(
        default=None,
        description=(
            "gNMI connection settings carried from the bound node; None means telemetry "
            "uses the kind's default port with no TLS."
        ),
    )

    telemetry: list[str] | None = Field(
        default=None,
        description=(
            "Telemetry sources expected from this node, resolved at build from its kind "
            "mapping; [] when its kind is declared `none`; absent on files built before "
            "declarations existed."
        ),
    )

    @field_validator("fabric_ip")
    @classmethod
    def _reject_legacy_empty_fabric_ip(cls, v: str | None) -> str | None:
        if v == "":
            raise ValueError(_legacy_empty_ip_message("fabric_ip"))
        return v


class DeployedLink(BaseModel):
    """One cabled link between two `DeployedNode` ports, with its allocated subnet.

    Copied from the bound topology's links. Per-end addresses live on the
    [DeployedInterface][] records, not here.

    Since: v1.0.0
    """

    src_node: str = Field(description="Node at the template's source end of the link.")
    src_port: str = Field(description="NOS interface name on `src_node`.")
    dst_node: str = Field(description="Node at the template's destination end of the link.")
    dst_port: str = Field(description="NOS interface name on `dst_node`.")
    subnet: str | None = Field(
        default=None,
        description=(
            "The link's subnet in CIDR form. No deployer sets it today, so it is always "
            "None; read addresses from the interfaces instead."
        ),
    )


class DeclaredLinkAddress(BaseModel):
    """One declared per-port address (design intent from `addressing.links`).

    Recorded for a platform that does not manage interface L3, so a tool
    that programs the port itself (a traffic-generator chassis, say) can
    check its plan against what the fabric author declared.

    Since: v1.0.0
    """

    node: str = Field(description="Fabric node name the address belongs to.")
    interface: str = Field(description="NOS interface name on `node`.")
    ip: str = Field(description="Declared IP address, without prefix.")
    prefix_len: int = Field(description="Prefix length of the declared address.")


class DeclaredSvi(BaseModel):
    """One deployed SVI gateway (from the fabric's `l2:` intent).

    Hosts on the VLAN use it as their gateway; `subnet()` gives the network
    their addresses must fall in.

    Since: v1.0.0
    """

    node: str = Field(description="Switch the SVI is configured on.")
    vlan: int = Field(description="VLAN id the SVI serves.")
    ip: str = Field(description="Gateway IP address, without prefix.")
    prefix_len: int = Field(description="Prefix length of the gateway address.")
    tagged: bool = Field(
        description="True when the VLAN's member ports carry it tagged, False for untagged."
    )

    def subnet(self) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
        """Return the network the gateway address belongs to (e.g. 192.0.2.0/24)."""
        return ipaddress.ip_interface(f"{self.ip}/{self.prefix_len}").network


class DeclaredAddressing(BaseModel):
    """Declared design intent + deployed gateway reality on platforms where
    fabricgym does not manage interface L3 (`addressing.source: none`).

    Written by the physical deployer from the bound topology; the interface
    `ip:`/`prefix_len` fields stay deploy-time truth (absent = unmanaged) —
    this block is the *declared* scheme a runtime provisioner (e.g. a traffic
    generator that programs a hardware chassis) validates its plan against.
    Notation rule: resolved artifacts carry split ip + prefix_len fields
    (CIDR strings live only in authored intent).

    Since: v1.0.0
    """

    links: list[DeclaredLinkAddress] = Field(
        default=[],
        description="Declared per-port addresses, one per interface that has one.",
    )
    svis: list[DeclaredSvi] = Field(
        default=[], description="SVI gateways from the fabric's `l2:` blocks."
    )

    def link_for(self, node: str, interface: str) -> DeclaredLinkAddress | None:
        """Return the declared address for one node interface, or None if it has none.

        Args:
            node: Fabric node name.
            interface: NOS interface name on that node.
        """
        for link in self.links:
            if link.node == node and link.interface == interface:
                return link
        return None


class DeployedTopology(BaseModel):
    """The live deployment record written after `fabricgym deploy`: nodes, links, and state.

    This is what `fabricgym run` executes against: workloads find their
    endpoints, telemetry its gNMI targets and destroy its teardown data
    here. It is derived from a [BoundTopology][] and remembers which one
    through `bound_source_hash`, so a run can refuse a deployed record whose
    bound file has since changed. Tests and harnesses that already have a
    live fabric can construct one in memory instead of deploying.

    Since: v1.0.0
    """

    file_kind: str = Field(
        default="deployed_topology",
        description="File-type marker for YAML tooling; always 'deployed_topology'.",
    )
    name: str = Field(description="Topology name, the same as the bound topology's.")
    state: DeploymentState = Field(description="Where the deployment is in its lifecycle.")
    platform: str = Field(
        description=(
            "Platform the topology was deployed on (e.g. 'containerlab', 'physical', "
            "'nic-host'). Destroy uses `deployer` when set, else this platform's file."
        )
    )
    deployer: str | None = Field(
        default=None,
        description=(
            "The deployer that realized this topology (the platform file's `deployer:`). "
            "Cleanup builds the same deployer from it without reading the platform file; "
            "files written before this field resolve it from the platform file."
        ),
    )
    nodes: list[DeployedNode] = Field(description="Every deployed node, hosts included.")
    links: list[DeployedLink] = Field(description="Every cabled link, as in the bound topology.")
    measured_bandwidth_gbps: float | None = Field(
        default=None,
        description=(
            "Host-to-host bandwidth in Gbit/s, measured with iperf3 after deploy or given "
            "with `--measured-bandwidth-gbps` (which wins). Reports use it as the 100% "
            "mark for utilization. None when not measured."
        ),
    )
    platform_stash: dict[str, Any] = Field(
        default={},
        description=(
            "Deployer-private data keyed by platform, kept for destroy and redeploy: "
            "containerlab's lab name, topology file and containers; the physical "
            "deployer's before/after snapshots, credential refs and deploy baselines; the "
            "nic-host deployer's SSH host. Not a stable interface."
        ),
    )
    addressing: DeclaredAddressing | None = Field(
        default=None,
        description=(
            "Declared addresses and SVI gateways, written only when the platform does not "
            "manage interface L3 (`addressing.source: none`); None otherwise."
        ),
    )
    bound_source_hash: str | None = Field(
        default=None,
        description=(
            "`BoundTopology.content_hash()` of the bound topology this was deployed from. "
            "`run` refuses the pair when the bound file's hash no longer matches; None "
            "skips that check with a warning."
        ),
    )
    credentials: str | None = Field(
        default=None,
        description=(
            "Credentials-file label carried from the bound topology, so `run` can load the "
            "credential store without `--credentials`."
        ),
    )
    plugins: dict[str, dict[str, Any]] = Field(
        default={},
        description="The site's per-plugin settings, carried from the bound topology; a methodology reads them through `Target.plugin_settings`.",
    )
    site_dir: str | None = Field(
        default=None,
        description="Absolute directory of the site file, carried from the bound topology; relative paths in `plugins` resolve against it.",
    )
    deployed_at: str | None = Field(
        default=None,
        description=(
            "ISO 8601 UTC time the topology was deployed; set by every deploy and kept by "
            "cleanup. A run's manifest records it, so a result names the deploy it ran on."
        ),
    )
    destroyed_at: str | None = Field(
        default=None,
        description="ISO 8601 UTC time the topology was destroyed; None until then.",
    )
    destroyed_by: str | None = Field(
        default=None,
        description=(
            "Why it was destroyed, e.g. 'cleanup_command', 'run_destroy_flag' or "
            "'smoke_test'; None until then."
        ),
    )

    def mark_destroyed(self, reason: str, path: Path | None = None) -> None:
        """Mark this topology as destroyed and optionally re-save to disk."""
        self.state = DeploymentState.DESTROYED
        self.destroyed_at = datetime.now(timezone.utc).isoformat()
        self.destroyed_by = reason
        if path is not None:
            self.save_yaml(path)

    def hosts(self) -> list[DeployedNode]:
        """Return the host-role nodes, in node order."""
        return [n for n in self.nodes if n.role == NodeRole.HOST]

    def hosts_by_group(self) -> dict[str, list[DeployedNode]]:
        """Return the hosts grouped by the switch they hang off.

        Keys are `DeployedNode.group` values; hosts with no group (e.g. on a
        rail-optimized fabric) go under `"__ungrouped__"`.
        """
        groups: dict[str, list[DeployedNode]] = {}
        for node in self.hosts():
            key = node.group or "__ungrouped__"
            groups.setdefault(key, []).append(node)
        return groups

    def save_yaml(self, path: Path) -> None:
        """Serialize to YAML. Domain stays pure — callers wanting the
        yaml-language-server modeline should invoke
        `fabricgym._validation.topology_lint.TopologyLinter().fix_modeline(path, "deployed_topology")`
        after save.

        Writes atomically so a crash / disk-full mid-write leaves the prior
        file untouched rather than producing a truncated topology that the
        loader would treat as valid.
        """
        from fabricgym._utils.atomic import atomic_write_text

        atomic_write_text(
            path,
            yaml.dump(
                self.model_dump(mode="json", exclude_none=True),
                default_flow_style=False,
                sort_keys=False,
            ),
        )

    @classmethod
    def load_yaml(cls, path: Path) -> DeployedTopology:
        """Load and validate a deployed topology YAML file.

        Raises:
            pydantic.ValidationError: If the file does not match the model,
                including files from older releases that wrote `ip: ''`
                for unmanaged interfaces.
        """
        data = safe_load(path.read_text())
        return cls.model_validate(data)

    def to_artifact_dict(self) -> dict[str, Any]:
        """Trimmed projection for the per-run topology.json sibling.

        Carries only the identity, link graph, and per-switch metadata that
        downstream report/visualization consumers need. Excludes deployment-side
        details (executor configs, credential refs, platform_stash) that
        shouldn't leak into report archives.
        """
        return {
            "name": self.name,
            "platform": self.platform,
            "nodes": [
                {
                    "name": n.name,
                    "role": n.role.value,
                    "tier": n.tier,
                    "group": n.group,
                    "control_address": n.control_address,
                    "nos_version": n.nos_version,
                }
                for n in self.nodes
            ],
            "links": [
                {
                    "src_node": lk.src_node,
                    "src_port": lk.src_port,
                    "dst_node": lk.dst_node,
                    "dst_port": lk.dst_port,
                }
                for lk in self.links
            ],
        }

    @staticmethod
    def is_bound_topology(obj: object) -> bool:
        """Return True when *obj* is a [BoundTopology][] rather than a deployed one.

        Args:
            obj: Any object, typically a topology loaded from a path that may be
                either kind.
        """
        from fabricgym._domain.fabric.bound import BoundTopology

        return isinstance(obj, BoundTopology)
