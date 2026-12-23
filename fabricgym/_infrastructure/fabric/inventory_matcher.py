"""InventoryMatcher: maps a logical template graph onto a physical inventory.

For every role (spine, leaf, super-spine, rail, host), picks N inventory
nodes with that role (in natural order of inventory key: leaf2 < leaf10)
and zips them with the naturally sorted template names. For each template link, consumes
one unused cable between the matched physical pair.

Host inventory nodes have two matching modes, chosen by count:

- **Legacy multi-NIC**: if the inventory has fewer host-role nodes than the
  template asks for, all template hosts share the FIRST inventory host node
  (one physical multi-NIC box carrying N logical hosts; cables disambiguate
  per-NIC).
- **One-to-one (chassis siblings)**: if the inventory has at least as many
  host-role nodes as the template asks for, zip them in natural order. Used for AresONE
  chassis siblings where each sibling owns one port.

Both modes go through the same cable-assignment loop. When a node declares
a `ports` list (AresONE siblings), the cable loop only consumes cables
whose sibling-side endpoint is in the owned set. Empty `ports` (linux
hosts) means no port-ownership constraint.

If the inventory has zero host nodes, host links are left unbound
(template-default port names) so virtual-only flows keep working.

Returns a MatchResult lookup struct that the TopologyBuilder consumes at
name-resolution time — not a full BoundTopology, so config-rendering stays
in TopologyBuilder.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from fabricgym._domain.fabric.binding import RoleBinding
from fabricgym._domain.fabric.graph import ExpandedGraph, NodeRole
from fabricgym._domain.fabric.inventory import InventoryLink, PhysicalInventory, natural_sort_key
from fabricgym._domain.fabric.match_result import AssignedNode, MatchResult


class InventoryMatcher:
    def __init__(self, binding: RoleBinding, inventory: PhysicalInventory) -> None:
        self._binding = binding
        self._inventory = inventory

    def match(self, graph: ExpandedGraph) -> MatchResult:
        # 1. Role assignment — group template nodes by role, then pick from the inventory in natural order.
        template_by_role: dict[NodeRole, list[str]] = defaultdict(list)
        for n in graph.nodes:
            template_by_role[n.role].append(n.name)
        # Natural order (spine2 < spine10) on both sides of the zip: a lex
        # sort puts host10 between host1 and host2, binding host2 to the
        # wrong chassis port once a role has ten or more nodes.
        for role in template_by_role:
            template_by_role[role].sort(key=natural_sort_key)

        node_assignments: dict[str, AssignedNode] = {}
        physical_to_inv_key: dict[str, str] = {}
        for role, template_names in template_by_role.items():
            available = self._inventory.nodes_by_role(role)
            if role == NodeRole.HOST:
                if not available:
                    # Virtual-only fallback: no host nodes in the inventory —
                    # leave host links unbound (template-default port names)
                    # so virtual-only flows keep working.
                    continue
                if len(available) < len(template_names):
                    # Legacy many-to-one: all template hosts share the FIRST
                    # inventory host node. The cable plant distributes them to
                    # specific NICs. (Used for a single multi-NIC linux box
                    # carrying multiple template hosts.)
                    inv_key = available[0]
                    inv_node = self._inventory.nodes[inv_key]
                    kind = self._inventory.kind_for(inv_key)
                    creds = self._inventory.credentials_for(inv_key)
                    for tmpl_name in template_names:
                        node_assignments[tmpl_name] = AssignedNode(
                            role=inv_node.role,
                            host=inv_node.host,
                            control_address=inv_node.control_address,
                            kind=kind,
                            credentials=creds,
                            gnmi=inv_node.gnmi,
                        )
                        physical_to_inv_key[tmpl_name] = inv_key
                    continue
                # Else: enough inventory host nodes — fall through to the
                # standard one-to-one natural-order zip used for switches (AresONE
                # chassis siblings land here).
            if len(available) < len(template_names):
                raise ValueError(
                    f"Template requests {len(template_names)} {role.value}s "
                    f"({', '.join(template_names)}); inventory has {len(available)} "
                    f"({', '.join(available)})"
                )
            for tmpl_name, inv_key in zip(template_names, available, strict=False):
                inv_node = self._inventory.nodes[inv_key]
                node_assignments[tmpl_name] = AssignedNode(
                    role=inv_node.role,
                    host=inv_node.host,
                    control_address=inv_node.control_address,
                    kind=self._inventory.kind_for(inv_key),
                    credentials=self._inventory.credentials_for(inv_key),
                    gnmi=inv_node.gnmi,
                )
                physical_to_inv_key[tmpl_name] = inv_key

        # 3. Cable assignment.
        # Build a pool of available cables, indexed by unordered pair of inventory keys.
        cable_pool: dict[frozenset[str], list[InventoryLink]] = defaultdict(list)
        for link in self._inventory.links:
            cable_pool[frozenset({link.a[0], link.b[0]})].append(link)
        # Stable order so the matcher picks deterministically.
        for pair_key in cable_pool:
            cable_pool[pair_key].sort(key=lambda lk: (min(lk.a[1], lk.b[1]), max(lk.a[1], lk.b[1])))

        # Assign cables in deterministic order over template links.
        # Sort template links by (src_node, src_port, dst_node, dst_port) for determinism.
        template_links_sorted = sorted(
            graph.links,
            key=lambda lk: (lk.src_node, lk.src_port, lk.dst_node, lk.dst_port),
        )

        interface_names: dict[tuple[str, int], str] = {}
        used_cables: dict[frozenset[str], set[int]] = defaultdict(set)
        for tlink in template_links_sorted:
            if (
                tlink.src_node not in physical_to_inv_key
                or tlink.dst_node not in physical_to_inv_key
            ):
                # Endpoint not bound to a physical inventory node — happens when
                # the inventory has no hosts and the template includes host links.
                # Leave the link's port names at the template defaults.
                continue
            src_inv = physical_to_inv_key[tlink.src_node]
            dst_inv = physical_to_inv_key[tlink.dst_node]
            pair_key = frozenset({src_inv, dst_inv})
            cable_list_full = cable_pool.get(pair_key, [])

            # Filter: skip already-used cables; and when a sibling has declared
            # ports, only consume cables whose sibling-side endpoint is in that
            # sibling's owned set. Empty ports list = no ownership constraint.
            src_owned = self._inventory.nodes[src_inv].ports
            dst_owned = self._inventory.nodes[dst_inv].ports
            candidates = [
                (i, lk)
                for i, lk in enumerate(cable_list_full)
                if i not in used_cables[pair_key]
                and (not src_owned or (lk.a[1] if lk.a[0] == src_inv else lk.b[1]) in src_owned)
                and (not dst_owned or (lk.a[1] if lk.a[0] == dst_inv else lk.b[1]) in dst_owned)
            ]
            if not candidates:
                raise self._cable_shortage_error(graph, node_assignments, physical_to_inv_key)
            idx, cable = candidates[0]
            used_cables[pair_key].add(idx)
            # Determine which end of the cable is the src_inv side.
            if cable.a[0] == src_inv:
                src_port_real, dst_port_real = cable.a[1], cable.b[1]
            else:
                src_port_real, dst_port_real = cable.b[1], cable.a[1]
            interface_names[(tlink.src_node, tlink.src_port)] = src_port_real
            interface_names[(tlink.dst_node, tlink.dst_port)] = dst_port_real

        # Per-NIC VRF propagation. For each logical host bound to an
        # inventory host whose NIC carries a `vrf_per_interface` mapping,
        # backfill `AssignedNode.vrf` with the VRF for the chosen NIC.
        # Switches never get vrf set (matcher only consults host nodes).
        host_inv_keys = {
            tmpl_name: inv_key
            for tmpl_name, inv_key in physical_to_inv_key.items()
            if node_assignments[tmpl_name].role == NodeRole.HOST
        }
        for tmpl_name, inv_key in host_inv_keys.items():
            inv_node = self._inventory.nodes[inv_key]
            vrf_mapping = inv_node.vrf_per_interface
            if not vrf_mapping:
                continue
            vrf_nic: str | None = None
            for (template_node, _port), real_nic in interface_names.items():
                if template_node == tmpl_name:
                    vrf_nic = real_nic
                    break
            if vrf_nic is None:
                continue
            vrf = vrf_mapping.get(vrf_nic)
            if vrf is None:
                continue
            node_assignments[tmpl_name] = node_assignments[tmpl_name].model_copy(
                update={"vrf": vrf}
            )

        return MatchResult(
            node_assignments=node_assignments,
            interface_names=interface_names,
            physical_to_inv_key=physical_to_inv_key,
        )

    def _cable_shortage_error(
        self,
        graph: ExpandedGraph,
        node_assignments: dict[str, AssignedNode],
        physical_to_inv_key: dict[str, str],
    ) -> ValueError:
        # Count required cables per template-pair
        required: Counter[frozenset[str]] = Counter()
        for lk in graph.links:
            if lk.src_node in physical_to_inv_key and lk.dst_node in physical_to_inv_key:
                required[
                    frozenset({physical_to_inv_key[lk.src_node], physical_to_inv_key[lk.dst_node]})
                ] += 1
        # Count available cables per inventory-pair
        available: Counter[frozenset[str]] = Counter()
        for inv_lk in self._inventory.links:
            available[frozenset({inv_lk.a[0], inv_lk.b[0]})] += 1

        # Build a human-readable role assignment summary
        assignment_lines = []
        for tmpl_name in sorted(physical_to_inv_key):
            inv_key = physical_to_inv_key[tmpl_name]
            assignment_lines.append(f"  {tmpl_name} → {inv_key}")

        # Build a cable-count matrix between assigned spines and assigned leaves
        spines = sorted(
            inv_key
            for tmpl, inv_key in physical_to_inv_key.items()
            if node_assignments[tmpl].role == NodeRole.SPINE
        )
        leaves = sorted(
            inv_key
            for tmpl, inv_key in physical_to_inv_key.items()
            if node_assignments[tmpl].role == NodeRole.LEAF
        )
        if spines and leaves:
            spine_w = max(max(len(s) for s in spines), 6)
            leaf_w = max(max(len(leaf) for leaf in leaves), 4)
            header = " " * (spine_w + 4) + "  ".join(f"{leaf:>{leaf_w}s}" for leaf in leaves)
            matrix_lines = [header]
            for spine in spines:
                row = f"  {spine:<{spine_w}s}"
                for leaf in leaves:
                    cnt = available.get(frozenset({spine, leaf}), 0)
                    row += f"  {cnt:>{leaf_w}d}"
                matrix_lines.append(row)
            matrix = "\n".join(matrix_lines)
        else:
            matrix = "(no spine-leaf pairs to summarize)"

        # Identify which pair is short.
        short_pairs = []
        for pair_key, need in required.items():
            have = available.get(pair_key, 0)
            if have < need:
                short_pairs.append((tuple(sorted(pair_key)), need, have))

        assignment_summary = "\n".join(assignment_lines)
        short_summary = "\n".join(
            f"  pair {a}↔{b}: needs {need}, has {have}" for (a, b), need, have in short_pairs
        )

        # Per-sibling line so the operator knows which `ports:` set to grow
        # when a chassis sibling's port-ownership constraint runs us out of
        # eligible cables.
        sibling_lines = []
        for tmpl_name, inv_key in sorted(physical_to_inv_key.items()):
            inv_node = self._inventory.nodes[inv_key]
            if inv_node.chassis and inv_node.ports:
                sibling_lines.append(
                    f"  {tmpl_name} -> {inv_key} (chassis '{inv_node.chassis}', "
                    f"owns ports {inv_node.ports})"
                )
        sibling_summary = (
            "\n".join(sibling_lines) if sibling_lines else "(no chassis siblings in this match)"
        )

        return ValueError(
            "Cable shortage: template requires more cables between some physical pairs "
            "than the inventory provides.\n\n"
            "Role assignment:\n"
            f"{assignment_summary}\n\n"
            "Cable-count matrix (rows: spines, cols: leaves):\n"
            f"{matrix}\n\n"
            "Shortages:\n"
            f"{short_summary}\n\n"
            "Chassis siblings:\n"
            f"{sibling_summary}\n\n"
            "Fix options:\n"
            "  - rewire the fabric and re-run `fabricgym fabric discover`\n"
            "  - rename inventory keys so the role assignment picks differently\n"
            "  - wait for label-based selection (not yet implemented)"
        )
