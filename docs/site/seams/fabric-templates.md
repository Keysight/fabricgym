# Topology Templates Seam

A topology template is a fabric shape: given a few size parameters, it
names the switches and hosts and says which ports connect them. A fabric
spec picks one with `topology:` and sizes it with `size:`. The built-in
`clos`, `flat`, `point_to_point` and `rail_optimized` templates are plugins
like any other; this page builds a ring of its own and tests it.

## What core calls, and when {#lifecycle}

1. **At discovery**, core loads every definition in the
   `fabricgym.fabric.templates` group, calls its `template_factory()` once,
   and skips the plugin, with a warning, unless the result has a callable
   `expand`.
2. **Listing and scaffolding** read only the definition: [`fabricgym
   fabric list templates`](../cli/fabric.md#fabric-list-templates) shows
   its parameters, and [`fabricgym fabric init`](../cli/fabric.md#fabric-init)
   rejects a `--size` key the definition does not declare.
3. **At build**, [`fabricgym fabric build`](../cli/fabric.md#fabric-build)
   calls `expand(**size)` with exactly the spec's `size:` keys. Everything
   after that, binding nodes to profiles, allocating addresses and
   deploying, works from the graph `expand` returns.

A template knows nothing about devices, NOS or platforms: those come from
the fabric spec's roles and the site.

## The template {#template}

A template is any object with an `expand` method taking keyword-only size
parameters and returning an `ExpandedGraph`, which satisfies the
[TopologyTemplate][fabricgym.fabric.templates.TopologyTemplate] protocol.
Each `GraphNode` has a unique name, a role (`super_spine`, `spine`, `leaf`,
`rail` or `host`), a tier (`-1` for hosts, `0` for leaf, rail or flat
switches, `1` for spines, `2` for super-spines) and, for a host, the
`group` it hangs off. Each `GraphLink` joins two nodes by port number;
ports start at 1 and are unique per node.

```python {caption="acme_ring/template.py"}
from fabricgym.fabric import NodeRole
from fabricgym.fabric.templates import ExpandedGraph, GraphLink, GraphNode


class RingTemplate:
    def expand(self, *, switches: int = 3, hosts_per_switch: int = 1) -> ExpandedGraph:
        if switches < 3:
            raise ValueError(f"switches must be >= 3, got {switches}")
        if hosts_per_switch < 0:
            raise ValueError(f"hosts_per_switch must be >= 0, got {hosts_per_switch}")
        nodes = [GraphNode(name=f"sw{s}", role=NodeRole.LEAF, tier=0) for s in range(1, switches + 1)]
        links = []
        for s in range(1, switches + 1):
            # Port 1 faces the next switch round the ring, port 2 the previous one.
            links.append(
                GraphLink(src_node=f"sw{s}", src_port=1, dst_node=f"sw{s % switches + 1}", dst_port=2)
            )
            for h in range(1, hosts_per_switch + 1):
                host = f"host{s}_{h}"
                nodes.append(GraphNode(name=host, role=NodeRole.HOST, tier=-1, group=f"sw{s}"))
                links.append(GraphLink(src_node=f"sw{s}", src_port=2 + h, dst_node=host, dst_port=1))
        return ExpandedGraph(nodes=nodes, links=links)
```

`expand` applies its own defaults and checks its own ranges: core passes
only the keys the spec sets and enforces nothing the definition declares.
Raise `ValueError` for a size it cannot build.

## The definition {#definition}

The entry point names a
[TemplateDefinition][fabricgym.fabric.templates.TemplateDefinition]:

```python {caption="acme_ring/template.py (continued)"}
from fabricgym.fabric.templates import TemplateDefinition, TemplateParam

template_definition = TemplateDefinition(
    vendor="acme",
    name="ring",
    description="Switches in a ring, each with its own hosts",
    params=[
        TemplateParam(name="switches", type=int, default=3, help="Switches in the ring", min_value=3),
        TemplateParam(
            name="hosts_per_switch", type=int, default=1, help="Hosts on each switch", min_value=0
        ),
    ],
    template_factory=RingTemplate,
)
```

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.fabric.templates"]
ring = "acme_ring.template:template_definition"
```

Each [TemplateParam][fabricgym.fabric.templates.TemplateParam] documents one
`expand` keyword. `default=...` (Ellipsis) marks it required in the catalog;
any other default should equal `expand`'s own, which is the one that
applies. `min_value` and `max_value` are shown, not enforced.

Once the package is installed, a fabric spec uses the template by name:

```yaml {caption="fabric/specs/my-ring.yaml"}
fabric: my-ring
topology: ring
size: { switches: 4, hosts_per_switch: 1 }
roles:
  leaf: { nos: sonic, routing: frr-bgp }
  host: { nos: linux }
```

`bin/fabricgym fabric list templates` lists every installed template,
yours with its parameters, so you can check that FabricGym found it. Then
build the spec:

```bash
bin/fabricgym fabric build my-ring
```

A role the spec leaves out of `roles:` takes the platform's default. The
fields are in the [Fabric Spec](../config/fabric.md) reference.

## Test it {#test}

Test the graph directly; it is the template's whole contract. Then
register the definition in the running process and check it resolves by
name, which is what a fabric spec's `topology:` does:

```python {caption="tests/test_ring.py"}
import pytest

from fabricgym.fabric import templates


def test_ring_wires_each_switch_to_its_neighbours():
    graph = RingTemplate().expand(switches=4, hosts_per_switch=2)

    switches = [n for n in graph.nodes if n.role == NodeRole.LEAF]
    hosts = [n for n in graph.nodes if n.role == NodeRole.HOST]
    assert len(switches) == 4 and len(hosts) == 8
    assert {h.group for h in hosts} == {"sw1", "sw2", "sw3", "sw4"}

    ring = {(l.src_node, l.dst_node) for l in graph.links if l.dst_node.startswith("sw")}
    assert ring == {("sw1", "sw2"), ("sw2", "sw3"), ("sw3", "sw4"), ("sw4", "sw1")}

    ports = [(l.src_node, l.src_port) for l in graph.links]
    ports += [(l.dst_node, l.dst_port) for l in graph.links]
    assert len(ports) == len(set(ports)), "a port is used twice"


def test_ring_rejects_too_few_switches():
    with pytest.raises(ValueError, match="switches must be >= 3"):
        RingTemplate().expand(switches=2)


def test_definition_registers_and_resolves():
    templates.register(template_definition)
    from fabricgym._domain.fabric.templates.registry import default_registry

    assert default_registry.get("ring") is template_definition
    assert default_registry.get("acme.ring") is template_definition


test_ring_wires_each_switch_to_its_neighbours()
test_ring_rejects_too_few_switches()
test_definition_registers_and_resolves()
```

The last test reads the registry through a private module: the public
surface has `register` but no lookup yet. Under pytest, drop the three
calls at the end; pytest finds the tests itself.

## Names and collisions {#naming}

A template is known by its short name (`ring`) and its qualified name
(`acme.ring`). The short name works while only one installed package
provides it; when two do, a spec must use the qualified name. Hyphens are
read as underscores, so `point-to-point` finds `point_to_point`.

## Reference implementations {#reference}

The built-in templates are complete examples, in
`fabricgym/_domain/fabric/templates/`: `clos.py` (two or three tiers,
spine-leaf full mesh), `rail_optimized.py` (multi-homed GPU hosts),
`flat.py` (one tier of switches) and `point_to_point.py` (two hosts, no
switch).
