from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator

from fabricgym._domain.fabric.gnmi import GnmiConfig
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.spec import CounterPollConfig, L2Config
from fabricgym._utils.yaml_load import safe_load


class BoundInterface(BaseModel):
    """One physical interface on a `BoundNode`: port index, peer, and (if addressed) IP/prefix.

    The builder creates one per link end, so a node has exactly as many
    interfaces as it has links. The deployed counterpart is
    [DeployedInterface][], which adds the peer's address.

    Since: v1.0.0
    """

    name: str = Field(
        description=(
            "NOS interface name (e.g. 'Ethernet0', 'eth1'), from the inventory match on "
            "physical platforms, else from the profile's `nos_interface_naming` applied "
            "to `port_index`."
        )
    )
    port_index: int = Field(
        description=(
            "1-based logical port number the topology template assigned to this link "
            "end; `name` is derived from it."
        )
    )
    peer: str = Field(description="Name of the node at the other end of the link.")
    peer_port: str = Field(description="NOS interface name of the peer's end of the link.")
    ip: str | None = Field(
        default=None,
        description=(
            "Interface IP address without prefix (e.g. '192.0.2.1'), set when the platform "
            "allocates addresses or `addressing.links` declares one. None means L3 on "
            "this interface is not managed by fabricgym."
        ),
    )
    prefix_len: int | None = Field(
        default=None,
        description="Prefix length for `ip` (e.g. 31). Set together with `ip`, else None.",
    )
    l1_speed_mode: str | None = Field(
        default=None,
        description=(
            "L1 speed mode for the port, passed through to the deployed interface for "
            "consumers that program it. Inventory-node value, else the profile default, "
            "else None (leave the port's speed alone)."
        ),
    )


class BoundNode(BaseModel):
    """One device in a `BoundTopology`: role, tier, profile, NOS version, interfaces, and config.

    A bound node is the template's logical node with a device profile, a
    resolved config and (on physical platforms) a real device attached. The
    deploy step reads everything it pushes from here; [DeployedNode][] is
    what it records afterwards.

    Since: v1.0.0
    """

    name: str = Field(
        description=(
            "Fabric node name from the topology template (e.g. 'spine1', 'host3'); the "
            "key every other file uses to refer to this node."
        )
    )
    role: NodeRole = Field(description="Role the template gave this node.")
    tier: int = Field(
        description=(
            "Layer in the template's hierarchy: -1 for hosts under switches, 0 for "
            "leaf/rail/flat switches, 1 for spines, 2 for super-spines. Point-to-point "
            "hosts are tier 0."
        )
    )
    group: str | None = Field(
        default=None,
        description=(
            "For hosts, the switch they hang off (e.g. 'leaf1'); hosts in one group share "
            "a leaf. None for switches and for rail-optimized hosts, which reach every rail."
        ),
    )
    profile: str = Field(description="Name of the device profile this node was built from.")
    kind: str = Field(
        description=(
            "Device kind that selects the NOS adapter and platform mapping, e.g. 'sonic', "
            "'linux' or 'ixos'. The inventory's kind wins over the profile's on physical "
            "platforms."
        )
    )
    nos_version: str = Field(
        description=(
            "NOS version the profile targets. Physical deploys compare it to the version "
            "the device reports (SONiC: substring match; Linux: not checked)."
        )
    )
    interfaces: list[BoundInterface] = Field(
        description="The node's interfaces, one per link end, in template link order."
    )
    global_config: list[str] = Field(
        default=[],
        description=(
            "Node-wide commands from the profile's `global_config`, with build-time "
            "variables filled in; deploy-time variables are resolved at deploy."
        ),
    )
    interface_config: dict[str, list[str]] = Field(
        default={},
        description=(
            "Per-interface commands keyed by interface name, from the profile's "
            "`fabric_link_config` or `host_link_config` (host-facing links). Interfaces "
            "with no commands are absent."
        ),
    )
    routing: list[str] | None = Field(
        default=None,
        description=(
            "Routing preset names from the profile (e.g. ['frr-bgp']). A name containing "
            "'bgp' makes the node need `bgp_asn` and `router_id`. A single string is "
            "accepted and wrapped in a list."
        ),
    )
    startup_config_template: str | None = Field(
        default=None,
        description=(
            "The profile's `startup_config` with `{node_name}` and the merged defaults "
            "filled in, for kinds whose platform pushes a startup config. None when the "
            "profile has none."
        ),
    )
    config_mode: str = Field(
        default="managed",
        description=(
            "'managed': fabricgym renders the node's config from the profile. 'verbatim': "
            "the node boots from the file at `config_source` unchanged (containerlab "
            "renders it as the startup config; physical deploys refuse it)."
        ),
    )
    config_source: str | None = Field(
        default=None,
        description=(
            "Absolute path of the verbatim config file when `config_mode` is 'verbatim'; "
            "None otherwise."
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

    @field_validator("routing", mode="before")
    @classmethod
    def _coerce_routing(cls, v: str | list[str] | None) -> list[str] | None:
        if v is None:
            return None
        if isinstance(v, str):
            return [v]
        return v

    defaults: dict[str, int | str] = Field(
        default={},
        description=(
            "Config variables for this node: the profile's defaults overlaid with the "
            "fabric's defaults/roles/nodes values (e.g. `mtu`, `qos_speed_mbps`). Fills "
            "command templates and desired state."
        ),
    )
    credential_ref: str | None = Field(
        default=None,
        description=(
            "Name of the credential in the topology's credential store used to SSH to "
            "this device. Set from the inventory on physical platforms; None elsewhere."
        ),
    )
    host: str | None = Field(
        default=None,
        description=(
            "Hostname, FQDN or IP of the real device, from the inventory. Its first DNS "
            "label is the identity drift checks compare the device's reported hostname "
            "to (an IP skips that check). None on virtual platforms."
        ),
    )
    control_address: str | None = Field(
        default=None,
        description=(
            "Address to dial for SSH and gNMI when it differs from `host` (the no-DNS "
            "form). When None, `host` is dialed."
        ),
    )
    lldp_advisory: bool | None = Field(
        default=None,
        description=(
            "From the profile: when true, LLDP drift on links toward this node is a "
            "warning instead of a deploy failure (emulator chassis ports whose LLDP is "
            "valid only after a workload session starts)."
        ),
    )
    vrf: str | None = Field(
        default=None,
        description=(
            "Linux VRF that commands on this host run in, from the inventory's "
            "`vrf_per_interface` for the matched NIC. Hosts only; None for switches."
        ),
    )
    bgp_asn: int | None = Field(
        default=None,
        description=(
            "BGP AS number. Allocated as a base (65001, or the routing template's "
            "`asn_base`) plus the node's index in name order when addresses are "
            "allocated; read from the device by `fabric adopt`. None when not routed."
        ),
    )
    router_id: str | None = Field(
        default=None,
        description=(
            "BGP router ID. The node's fabric IP when addresses are allocated; read from "
            "the device by `fabric adopt`. None when not routed."
        ),
    )
    gnmi: GnmiConfig | None = Field(
        default=None,
        description=(
            "How to reach this device's gNMI server, from the site. None means telemetry "
            "uses the kind's default port with no TLS."
        ),
    )
    qos: str | None = Field(
        default=None,
        description=(
            "Named QoS profile from the fabric spec (e.g. 'roce-lossless'). Deploy renders "
            "the matching switch QoS config on SONiC nodes; None means QoS is not managed."
        ),
    )
    convergence: Literal["strict", "permissive"] = Field(
        default="permissive",
        description=(
            "What the deploy contract covers on this node, from the site (node override, "
            "then site level). 'permissive': only spec-declared objects are enforced. "
            "'strict': the whole config is attested against the deploy baseline (SONiC)."
        ),
    )
    initial_config: str | None = Field(
        default=None,
        description=(
            "Absolute path (stamped from the site file's relative `initial_config:`) to "
            "the native config this node's first deploy uses as its baseline; ignored on "
            "later deploys."
        ),
    )
    l2: L2Config | None = Field(
        default=None,
        description=(
            "The fabric's L2 intent for this node (VLAN, members, optional SVI). None "
            "means L2 is not managed."
        ),
    )
    counter_poll: CounterPollConfig | None = Field(
        default=None,
        description=(
            "The fabric's counter polling intervals for this switch. None means polling "
            "is left as the device has it."
        ),
    )


class BoundLink(BaseModel):
    """One cabled link between two `BoundNode` ports in a `BoundTopology`.

    Ports are NOS interface names, so a link can be checked directly against
    the LLDP neighbors a switch reports.

    Since: v1.0.0
    """

    src_node: str = Field(description="Node at the template's source end of the link.")
    src_port: str = Field(description="NOS interface name on `src_node`.")
    dst_node: str = Field(description="Node at the template's destination end of the link.")
    dst_port: str = Field(description="NOS interface name on `dst_node`.")


class BoundTopology(BaseModel):
    """The design-time topology bound to a site: nodes, links, and a content hash used to detect stale deployed/bound pairs.

    `fabricgym fabric build` writes it under `fabric/bound/`, from a fabric
    spec and a site. It is the input to deploy, which turns it into a
    [DeployedTopology][], and to the drift checks
    ([verify_drift][fabricgym.fabric.verify_drift]). Harnesses that drive
    their own devices can also build one in memory and pass it to
    [node_executors][fabricgym.fabric.node_executors].

    Since: v1.0.0
    """

    file_kind: str = Field(
        default="bound_topology",
        description="File-type marker for YAML tooling; always 'bound_topology'.",
    )
    name: str = Field(
        description=(
            "Topology name: the fabric name. The bound file is named `<name>@<site>.yaml` "
            "for any site but `local`."
        )
    )
    template: str = Field(
        description=(
            "Registry name of the topology template the fabric spec's `topology:` named "
            "(e.g. 'clos', 'point_to_point'). Informational."
        )
    )
    params: dict[str, Any] = Field(
        description="Size parameters the template was expanded with (e.g. spines, leaves)."
    )
    platform: str = Field(
        description=(
            "Platform the topology targets: a platform file name, e.g. 'containerlab', "
            "'physical', 'physical-l2' or 'nic-host'. Its `deployer:` selects the deployer."
        )
    )
    binding: str | None = Field(
        default=None,
        description=(
            "Label of the role-binding file used by the multi-file build path; None when "
            "built from a fabric spec."
        ),
    )
    credentials: str | None = Field(
        default=None,
        description=(
            "Credentials-file label from the site, resolved against `fabric/credentials/`. "
            "Deploy copies it into the deployed topology so `run` finds the store."
        ),
    )
    site: str | None = Field(
        default=None,
        description="Name of the site this topology was built for; None for the built-in `local` site.",
    )
    plugins: dict[str, dict[str, Any]] = Field(
        default={},
        description=(
            "The site's per-plugin settings, copied verbatim. Deploy carries them into the "
            "deployed topology, where a methodology reads them through the target."
        ),
    )
    site_dir: str | None = Field(
        default=None,
        description=(
            "Absolute directory of the site file this was built from; relative paths in "
            "`plugins` resolve against it. None when the site was not loaded from a file."
        ),
    )
    ssh_host: str | None = Field(
        default=None,
        description=(
            "The site's `ssh_host`: the one host a deployer that needs it (such as "
            "`nic-host`) SSHes into. `fabric deploy --ssh-host` overrides it."
        ),
    )
    addressing_source: Literal["allocate", "adopt", "none"] | None = Field(
        default=None,
        description=(
            "The site's `addressing.mode`, when it set one: the addressing source this "
            "topology was built with, which deploy, drift and lint use in place of the "
            "platform file's `addressing.source`. None means the platform's `source` "
            "applies."
        ),
    )
    nodes: list[BoundNode] = Field(description="Every node in the topology, hosts included.")
    links: list[BoundLink] = Field(description="Every cabled link in the topology.")

    def content_hash(self) -> str:
        """SHA-256 over a deterministic JSON dump.

        Stable across YAML whitespace/comment edits since pydantic JSON output
        is canonical. Used by `fabricgym run` to detect stale deployed/bound
        pairs. See https://keysight.github.io/fabricgym/contributing/design/addressing.html#stale-pairs
        """
        # Empty plugins, an unset site_dir, ssh_host or addressing_source, and
        # a node's unset telemetry (None, not the declared-none []) or
        # counter_poll stay out of the dump so bound topologies from before
        # those fields keep their hash. A new optional field needs the same.
        exclude: dict[str, Any] = {}
        if not self.plugins:
            exclude["plugins"] = True
        if self.site_dir is None:
            exclude["site_dir"] = True
        if self.ssh_host is None:
            exclude["ssh_host"] = True
        if self.addressing_source is None:
            exclude["addressing_source"] = True
        unset = {
            i: fields
            for i, n in enumerate(self.nodes)
            if (fields := {f for f in ("telemetry", "counter_poll") if getattr(n, f) is None})
        }
        if unset:
            exclude["nodes"] = unset
        payload = self.model_dump_json(by_alias=True, exclude_none=False, exclude=exclude)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def hosts(self) -> list[BoundNode]:
        """Return the host-role nodes, in node order."""
        return [n for n in self.nodes if n.role == NodeRole.HOST]

    def save_yaml(self, path: Path) -> None:
        """Serialize to YAML. Domain stays pure — callers wanting the
        yaml-language-server modeline should invoke
        `fabricgym._validation.topology_lint.TopologyLinter().fix_modeline(path, "bound_topology")`
        after save.

        Writes atomically so a crash / disk-full mid-write leaves the prior
        file untouched rather than producing a truncated topology that the
        loader would treat as valid.
        """
        from fabricgym._utils.atomic import atomic_write_text

        atomic_write_text(path, self.to_yaml_text())

    def to_yaml_text(self) -> str:
        """Return the YAML text :meth:`save_yaml` writes, without the modeline.

        Pure: no file is read or written.

        Since: v1.0.0
        """
        return yaml.dump(
            self.model_dump(mode="json", exclude_none=True),
            default_flow_style=False,
            sort_keys=False,
        )

    @classmethod
    def load_yaml(cls, path: Path) -> BoundTopology:
        """Load and validate a bound topology YAML file.

        Raises:
            pydantic.ValidationError: If the file does not match the model.
        """
        data = safe_load(path.read_text())
        return cls.model_validate(data)
