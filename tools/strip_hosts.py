"""Strip host nodes from a BoundTopology YAML.

When a physical lab has a single multi-NIC host but the clos template
generates one logical host per NIC (e.g. an 8-NIC host → 8 host nodes),
the bound topology doesn't match the actual layout. Until a
multi-rank-per-host abstraction exists, this script removes host nodes +
host-facing leaf interfaces + host-facing links so deploy only touches
switches.
"""

from __future__ import annotations

import sys
from pathlib import Path

from fabricgym._domain.fabric.bound import BoundTopology


def strip_hosts(path: Path) -> BoundTopology:
    bound = BoundTopology.load_yaml(path)
    host_names = {n.name for n in bound.nodes if n.role.value == "host"}

    kept_nodes = []
    for node in bound.nodes:
        if node.name in host_names:
            continue
        kept_ifaces = [i for i in node.interfaces if i.peer not in host_names]
        kept_nodes.append(node.model_copy(update={"interfaces": kept_ifaces}))

    kept_links = [
        lk for lk in bound.links if lk.src_node not in host_names and lk.dst_node not in host_names
    ]

    return bound.model_copy(update={"nodes": kept_nodes, "links": kept_links})


if __name__ == "__main__":
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    stripped = strip_hosts(src)
    stripped.save_yaml(dst)
    print(f"stripped: {len(stripped.nodes)} nodes, {len(stripped.links)} links -> {dst}")
