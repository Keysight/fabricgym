"""PhysicalInventory: enumerates physical fabric nodes and (optionally) cable plant.

The inventory is the authoritative source for per-node host/credentials/kind on
physical platforms. The build-time matcher consumes it to populate `BoundNode`
fields and rewrite `BoundInterface.name`/`BoundLink.src_port`/`dst_port` from
profile-derived names to real NOS-native names.

Inventories describe a specific lab deployment and are local state, not committed
to git. Reference inventories shipped in the repo end with `.example.yaml`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from fabricgym._domain.fabric.gnmi import GnmiConfig
from fabricgym._domain.fabric.graph import NodeRole

_INVENTORY_KEY_REGEX = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
_DIGIT_RUN = re.compile(r"(\d+)")


def natural_sort_key(name: str) -> tuple[str | int, ...]:
    """Sort key ordering digit runs numerically: host2 < host10, 10-1-2 < 10-1-10.

    ``re.split`` with a capturing group alternates text and digits starting
    with text, so two keys only ever compare str to str and int to int.
    """
    return tuple(int(t) if i % 2 else t for i, t in enumerate(_DIGIT_RUN.split(name)))


def _validate_inventory_key(key: str) -> str:
    if not _INVENTORY_KEY_REGEX.fullmatch(key):
        raise ValueError(
            f"Inventory key '{key}' must match {_INVENTORY_KEY_REGEX.pattern} "
            "(DNS first-label conventions: lowercase, digits, hyphens, no leading/trailing hyphen)"
        )
    return key


class InventoryNode(BaseModel):
    role: NodeRole
    host: str
    control_address: str | None = None
    kind: str | None = None
    credentials: str | None = None
    vrf_per_interface: dict[str, str] | None = None
    chassis: str | None = None
    ports: list[str] = Field(default_factory=list)
    l1_speed_mode: str | None = None
    gnmi: GnmiConfig | None = None


class InventoryNodeGroup(BaseModel):
    """Homogeneous chassis-sibling template; expanded into `nodes` at discover time.

    Use a group when every port on a chassis shares the same role/kind/credentials
    and only the chassis port_id differs. `fabricgym fabric discover` reads the
    chassis-side LLDP table, finds peers whose sysname matches this group, and
    materializes one InventoryNode per observed port_id with key
    ``{group_key}-{port_id with . -> -}``.

    `host` must be a name whose first DNS label is the chassis's LLDP sysname
    (the cable-discovery resolver matches chassis peers that way). When the
    real connection target is an IP, set `sysname:` — expansion will use it as
    the expanded nodes' `host` and you rely on `/etc/hosts` or DNS to resolve
    that name to the IP, the same trick the explicit `nodes:` form uses.

    `chassis` is the tag propagated onto every expanded node so the
    cable-discovery resolver recognizes them as chassis siblings. It defaults
    to the group key when omitted; set it explicitly only when two groups
    need to share one chassis tag (rare).

    `port_count` is the number of chassis ports to materialize. Expansion
    fails if the chassis has fewer cabled ports than that (can't conjure
    cabling); when the chassis has more, the first `port_count` ports in
    natural-numeric order are used and the rest are reported as skipped
    in the returned messages — this lets you run reduced-scale experiments
    against the same cabling. For per-port overrides
    (`vrf_per_interface`, `l1_speed_mode`, a custom key), drop down to explicit
    `nodes:` entries instead — groups are for homogeneous setups only.
    """

    role: NodeRole
    host: str
    sysname: str | None = None
    kind: str | None = None
    credentials: str | None = None
    chassis: str | None = None
    port_count: int = Field(gt=0)


class InventoryLink(BaseModel):
    """A symmetric cable between two physical ports."""

    a: tuple[str, str]
    b: tuple[str, str]

    @field_validator("a", "b", mode="before")
    @classmethod
    def _coerce_endpoint(cls, v: Any) -> tuple[str, str]:
        if isinstance(v, list) and len(v) == 2:
            return (str(v[0]), str(v[1]))
        if isinstance(v, tuple) and len(v) == 2:
            return v
        raise ValueError(f"Inventory link endpoint must be [node, port], got: {v!r}")


class InventoryDefaults(BaseModel):
    kind: str | None = None
    credentials: str | None = None


class PhysicalInventory(BaseModel):
    file_kind: str = "physical_inventory"
    name: str
    defaults: InventoryDefaults = Field(default_factory=InventoryDefaults)
    nodes: dict[str, InventoryNode] = Field(default_factory=dict)
    node_groups: dict[str, InventoryNodeGroup] = Field(default_factory=dict)
    links: list[InventoryLink] = []

    @field_validator("nodes", mode="after")
    @classmethod
    def _validate_node_keys(cls, v: dict[str, InventoryNode]) -> dict[str, InventoryNode]:
        for key in v:
            _validate_inventory_key(key)
        return v

    @field_validator("node_groups", mode="after")
    @classmethod
    def _validate_group_keys(
        cls, v: dict[str, InventoryNodeGroup]
    ) -> dict[str, InventoryNodeGroup]:
        for key in v:
            _validate_inventory_key(key)
        return v

    @model_validator(mode="after")
    def _validate_has_some_nodes(self) -> PhysicalInventory:
        if not self.nodes and not self.node_groups:
            raise ValueError(
                f"Inventory '{self.name}' is empty: declare nodes, node_groups, or both."
            )
        return self

    @model_validator(mode="after")
    def _validate_group_chassis_consistent(self) -> PhysicalInventory:
        """A chassis tag claimed by a group must agree with any explicit
        siblings (host/kind/credentials) declared in `nodes`."""
        for group_key, group in self.node_groups.items():
            group_chassis = group.chassis or group_key
            # `sysname` (if set) is what expansion will use as the node's host;
            # otherwise expanded nodes carry the group's `host` verbatim.
            group_effective_host = group.sysname or group.host
            for node_key, node in self.nodes.items():
                if node.chassis != group_chassis:
                    continue
                if node.host != group_effective_host:
                    raise ValueError(
                        f"Group '{group_key}' and node '{node_key}' share chassis "
                        f"'{group_chassis}' but disagree on host: "
                        f"'{group_effective_host}' vs '{node.host}'."
                    )
                group_kind = group.kind if group.kind is not None else self.defaults.kind
                node_kind = node.kind if node.kind is not None else self.defaults.kind
                if group_kind != node_kind:
                    raise ValueError(
                        f"Group '{group_key}' and node '{node_key}' share chassis "
                        f"'{group_chassis}' but disagree on kind: "
                        f"'{group_kind}' vs '{node_kind}'."
                    )
                group_creds = (
                    group.credentials
                    if group.credentials is not None
                    else self.defaults.credentials
                )
                node_creds = (
                    node.credentials if node.credentials is not None else self.defaults.credentials
                )
                if group_creds != node_creds:
                    raise ValueError(
                        f"Group '{group_key}' and node '{node_key}' share chassis "
                        f"'{group_chassis}' but disagree on credentials: "
                        f"'{group_creds}' vs '{node_creds}'."
                    )
        return self

    @model_validator(mode="after")
    def _validate_unique_hosts(self) -> PhysicalInventory:
        """A host string must be unique unless the sharing nodes declare the same chassis."""
        by_host: dict[str, list[str]] = {}
        for key, node in self.nodes.items():
            by_host.setdefault(node.host, []).append(key)
        for host, keys in by_host.items():
            if len(keys) == 1:
                continue
            chassis_values = {self.nodes[k].chassis for k in keys}
            if None in chassis_values or len(chassis_values) > 1:
                raise ValueError(
                    f"Inventory '{self.name}' has nodes {sorted(keys)} sharing host "
                    f"'{host}' without a common chassis tag; hosts must be unique "
                    "or all sharing nodes must declare the same chassis."
                )
        return self

    @model_validator(mode="after")
    def _validate_chassis_siblings_agree(self) -> PhysicalInventory:
        """All nodes sharing a chassis tag must agree on host/kind/credentials."""
        by_chassis: dict[str, list[str]] = {}
        for key, node in self.nodes.items():
            if node.chassis is not None:
                by_chassis.setdefault(node.chassis, []).append(key)
        for chassis, keys in by_chassis.items():
            hosts = {self.nodes[k].host for k in keys}
            if len(hosts) > 1:
                raise ValueError(
                    f"Chassis '{chassis}' siblings {sorted(keys)} disagree on host: "
                    f"{sorted(hosts)}. All chassis siblings must share one host."
                )
            kinds = {self.kind_for(k) for k in keys}
            if len(kinds) > 1:
                raise ValueError(
                    f"Chassis '{chassis}' siblings {sorted(keys)} disagree on kind: "
                    f"{sorted(kinds)}. All chassis siblings must share one kind."
                )
            creds = {self.credentials_for(k) for k in keys}
            if len(creds) > 1:
                raise ValueError(
                    f"Chassis '{chassis}' siblings {sorted(keys)} disagree on credentials: "
                    f"{sorted(creds)}. All chassis siblings must share one credentials."
                )
        return self

    @model_validator(mode="after")
    def _validate_port_ownership_disjoint(self) -> PhysicalInventory:
        """Within a chassis, no two siblings may claim the same port."""
        by_chassis: dict[str, dict[str, str]] = {}
        for key, node in self.nodes.items():
            if node.chassis is None or not node.ports:
                continue
            owned = by_chassis.setdefault(node.chassis, {})
            for port in node.ports:
                if port in owned and owned[port] != key:
                    raise ValueError(
                        f"Chassis '{node.chassis}' port '{port}' claimed by both "
                        f"'{owned[port]}' and '{key}'. Port ownership must be disjoint."
                    )
                owned[port] = key
        return self

    @model_validator(mode="after")
    def _validate_links_reference_known_nodes(self) -> PhysicalInventory:
        names = set(self.nodes)
        owned_ports: dict[str, set[str]] = {
            k: set(n.ports) for k, n in self.nodes.items() if n.ports
        }
        for link in self.links:
            for end in (link.a, link.b):
                node_key, port = end
                if node_key not in names:
                    raise ValueError(
                        f"Inventory link references unknown node '{node_key}'. "
                        f"Known nodes: {sorted(names)}"
                    )
                if node_key in owned_ports and port not in owned_ports[node_key]:
                    raise ValueError(
                        f"Inventory link uses port '{port}' on node '{node_key}', "
                        f"but '{node_key}' declares ports={sorted(owned_ports[node_key])}. "
                        f"Either the cable is wrong or the port is not owned by this sibling."
                    )
        return self

    def kind_for(self, key: str) -> str:
        if key not in self.nodes:
            raise ValueError(
                f"Inventory '{self.name}' has no node '{key}'. Known nodes: {sorted(self.nodes)}"
            )
        node = self.nodes[key]
        if node.kind is not None:
            return node.kind
        if self.defaults.kind is not None:
            return self.defaults.kind
        raise ValueError(
            f"Inventory node '{key}' has no kind (no per-node override and "
            "inventory.defaults.kind is unset)"
        )

    def credentials_for(self, key: str) -> str:
        if key not in self.nodes:
            raise ValueError(
                f"Inventory '{self.name}' has no node '{key}'. Known nodes: {sorted(self.nodes)}"
            )
        node = self.nodes[key]
        if node.credentials is not None:
            return node.credentials
        if self.defaults.credentials is not None:
            return self.defaults.credentials
        raise ValueError(
            f"Inventory node '{key}' has no credentials (no per-node override and "
            "inventory.defaults.credentials is unset)"
        )

    def nodes_by_role(self, role: NodeRole) -> list[str]:
        """Return inventory keys matching *role* in natural order (leaf2 < leaf10)."""
        return sorted((k for k, n in self.nodes.items() if n.role == role), key=natural_sort_key)

    def expand_node_groups(
        self, observed_chassis_ports: dict[str, set[str]]
    ) -> tuple[PhysicalInventory, list[str]]:
        """Return a new inventory with `node_groups` materialized into `nodes`.

        *observed_chassis_ports* maps a chassis-host first-DNS-label (lowercased)
        to the set of LLDP-reported port_ids on that chassis. Typically the
        caller assembles this from an LLDP probe of every non-chassis node.

        Expansion is **idempotent on a per-group basis**: if any node key
        prefixed ``{group_key}-`` already exists in `nodes`, that group is
        left alone (the operator may have hand-tuned its expanded entries).
        To force re-expansion, delete those node entries and re-run.

        Raises ValueError if a group's chassis isn't seen in LLDP, if the
        chassis has fewer cabled ports than `port_count` (we can't conjure
        cables), or if expansion would produce a key that collides with an
        unrelated existing node. When the chassis has *more* cabled ports
        than `port_count`, the first N in natural-numeric port order are
        used and the rest reported as skipped in the returned messages.
        Returns (new_inventory, info_messages).
        """

        new_nodes = dict(self.nodes)
        messages: list[str] = []
        for group_key, group in self.node_groups.items():
            prefix = f"{group_key}-"
            already_expanded = [k for k in new_nodes if k.startswith(prefix)]
            if already_expanded:
                messages.append(
                    f"Group '{group_key}': {len(already_expanded)} existing node(s) "
                    f"with prefix '{prefix}'; leaving in place (delete them to re-expand)."
                )
                continue

            if group.sysname is not None:
                chassis_label = group.sysname.lower()
                derived_from = f"sysname '{group.sysname}'"
            else:
                chassis_label = group.host.split(".", 1)[0].lower()
                derived_from = f"first DNS label of host '{group.host}'"
            observed = observed_chassis_ports.get(chassis_label)
            if observed is None:
                hint = ""
                if group.sysname is None and chassis_label.isdigit():
                    hint = (
                        "\n  Hint: 'host' appears to be an IP address. Set "
                        "'sysname:' on the group to the chassis's LLDP sysname."
                    )
                raise ValueError(
                    f"Group '{group_key}' expects LLDP sysname '{chassis_label}' "
                    f"({derived_from}), but LLDP saw no peers with that sysname. "
                    "Verify the chassis is cabled, reachable, and that "
                    f"lldp-peer-info is enabled.{hint}"
                )
            if len(observed) < group.port_count:
                raise ValueError(
                    f"Group '{group_key}' declares port_count={group.port_count}, "
                    f"but LLDP observed only {len(observed)} cabled port(s) on "
                    f"chassis '{chassis_label}': "
                    f"{sorted(observed, key=natural_sort_key)}. "
                    "Lower port_count or fix the cabling, then re-run."
                )

            ordered = sorted(observed, key=natural_sort_key)
            selected = ordered[: group.port_count]
            if len(selected) < len(ordered):
                skipped = ordered[group.port_count :]
                messages.append(
                    f"Group '{group_key}': using {len(selected)} of {len(ordered)} "
                    f"cabled port(s) on chassis '{chassis_label}'; skipping "
                    f"{skipped}."
                )

            for port_id in selected:
                expanded_key = f"{group_key}-{port_id.replace('.', '-')}"
                try:
                    _validate_inventory_key(expanded_key)
                except ValueError as exc:
                    raise ValueError(
                        f"Group '{group_key}' would produce invalid key "
                        f"'{expanded_key}' from port_id '{port_id}': {exc}"
                    ) from None
                if expanded_key in new_nodes:
                    raise ValueError(
                        f"Group '{group_key}' expansion would overwrite existing "
                        f"node '{expanded_key}'."
                    )
                new_nodes[expanded_key] = InventoryNode(
                    role=group.role,
                    host=group.sysname or group.host,
                    kind=group.kind,
                    credentials=group.credentials,
                    chassis=group.chassis or group_key,
                    ports=[port_id],
                )
            messages.append(
                f"Group '{group_key}': expanded {len(selected)} node(s) from chassis "
                f"'{chassis_label}'."
            )

        candidate = self.model_copy(update={"nodes": new_nodes})
        return PhysicalInventory.model_validate(candidate.model_dump()), messages

    @classmethod
    def load_yaml(cls, path: Path) -> PhysicalInventory:
        """Load an inventory, validating via Pydantic.

        Uses ruamel.yaml (safe loader) internally; the returned value is a
        plain dict suitable for Pydantic validation. Round-trip formatting
        preservation lives in save_yaml, which reads the source YAML again
        with the round-trip loader to merge new data into the existing shape.
        """
        from ruamel.yaml import YAML  # type: ignore[import-untyped]

        yaml = YAML(typ="safe")
        with path.open() as f:
            data = yaml.load(f)
        return cls.model_validate(data)

    def save_yaml(self, path: Path) -> None:
        """Write the inventory to disk, preserving inline-style formatting
        from an existing file at `path` when possible.

        If `path` already exists, load its YAML with ruamel's round-trip
        loader, replace the inventory fields with this model's values
        (preserving comments + inline style + key order for unchanged keys),
        and write atomically. If `path` does not exist, write a fresh
        default block-style document.

        Tuple keys on nested links become flow-style lists naturally.
        """
        from ruamel.yaml import YAML  # type: ignore[import-untyped]
        from ruamel.yaml.comments import CommentedMap, CommentedSeq  # type: ignore[import-untyped]

        from fabricgym._utils.atomic import atomic_path

        yaml = YAML(typ="rt")
        yaml.default_flow_style = None  # Let ruamel decide per-node.
        yaml.indent(mapping=2, sequence=4, offset=2)
        yaml.width = 200  # Avoid wrapping inline flow-mapped node entries.

        if path.exists():
            with path.open() as f:
                doc = yaml.load(f)
        else:
            doc = None

        new_data = self.model_dump(mode="json")

        # Drop None-valued model fields so the round-trip doesn't inject
        # explicit `kind: null` / `credentials: null` into entries that
        # originally omitted them.
        def _strip_nulls(d: dict[str, Any]) -> dict[str, Any]:
            return {k: v for k, v in d.items() if v is not None}

        new_data["defaults"] = _strip_nulls(new_data["defaults"])
        new_data["nodes"] = {k: _strip_nulls(v) for k, v in new_data["nodes"].items()}
        new_data["node_groups"] = {
            k: _strip_nulls(v) for k, v in new_data.get("node_groups", {}).items()
        }
        if not new_data["node_groups"]:
            new_data.pop("node_groups")

        if doc is None:
            # Fresh file — write a default structure.
            with atomic_path(path) as tmp:
                with tmp.open("w") as f:
                    yaml.dump(new_data, f)
            return

        # Round-trip merge: update keys in place on existing CommentedMaps
        # so comments, anchor usage, and inline style on unchanged subtrees
        # survive. Replacing the value wholesale would lose all of those.
        def _update_in_place(target: CommentedMap, new_values: dict[str, Any]) -> None:
            for k, v in new_values.items():
                target[k] = v
            for k in list(target):
                if k not in new_values:
                    del target[k]

        for key in ("file_kind", "name"):
            doc[key] = new_data[key]

        if isinstance(doc.get("defaults"), CommentedMap):
            _update_in_place(doc["defaults"], new_data["defaults"])
        else:
            doc["defaults"] = new_data["defaults"]

        new_groups = new_data.get("node_groups", {})
        if new_groups:
            old_groups = doc.get("node_groups")
            if not isinstance(old_groups, CommentedMap):
                old_groups = CommentedMap()
                doc["node_groups"] = old_groups
            for gk, gv in new_groups.items():
                existing = old_groups.get(gk)
                if isinstance(existing, CommentedMap):
                    _update_in_place(existing, gv)
                else:
                    old_groups[gk] = CommentedMap(gv)
            for k in list(old_groups):
                if k not in new_groups:
                    del old_groups[k]
        elif "node_groups" in doc:
            del doc["node_groups"]

        old_nodes = doc.get("nodes")
        if not isinstance(old_nodes, CommentedMap):
            old_nodes = CommentedMap()
            doc["nodes"] = old_nodes
        for node_key, node_dict in new_data["nodes"].items():
            existing = old_nodes.get(node_key)
            if isinstance(existing, CommentedMap):
                _update_in_place(existing, node_dict)
            else:
                old_nodes[node_key] = CommentedMap(node_dict)
        for k in list(old_nodes):
            if k not in new_data["nodes"]:
                del old_nodes[k]

        # Rebuild `links` as a CommentedSeq. Cable plant is machine-generated
        # by discover_for_inventory and gets fully regenerated on refresh, so
        # per-link comments aren't meaningful. Preserve flow-style on link
        # entries if the existing first entry was flow-style (homogeneous).
        old_links: list[Any] = list(doc.get("links") or [])
        existing_link_flow = bool(
            old_links and hasattr(old_links[0], "fa") and old_links[0].fa.flow_style()
        )
        new_links_seq = CommentedSeq()
        for link_dict in new_data["links"]:
            link_cm = CommentedMap()
            for endpoint in ("a", "b"):
                seq = CommentedSeq(link_dict[endpoint])
                seq.fa.set_flow_style()
                link_cm[endpoint] = seq
            if existing_link_flow:
                link_cm.fa.set_flow_style()
            new_links_seq.append(link_cm)
        doc["links"] = new_links_seq

        with atomic_path(path) as tmp:
            with tmp.open("w") as f:
                yaml.dump(doc, f)
