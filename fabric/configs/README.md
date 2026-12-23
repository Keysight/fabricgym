# Config Templates

Config templates define configurations that get deployed to network nodes.
Each template is a `.conf.tmpl` file with YAML frontmatter and a config body.

## File Format

```
---
file_kind: config_template
name: my-config              # Referenced by profile's `routing:` field
config_path: /etc/my.conf    # Where to write on the node
start_command: my-daemon     # Command to run after writing
constants:                   # Template-owned constants (optional)
  asn_base: 65001
  mtu: 9216
expand:                      # Expansion blocks (optional)
  peer_configs:
    over: fabric_peers       # Built-in: iterate fabric-facing neighbors
    template:
      - "neighbor {peer_ip} remote-as {peer_asn}"
---
# Config body with {variable} placeholders
router id {router_id};
mtu {mtu}
{peer_configs}
```

## How It Works

1. Profile sets `routing:` to reference one or more templates by name
2. At deploy time, the renderer loads each template and resolves variables
3. Expansion blocks are evaluated — each produces a `{name}` body variable
4. Scalar constants and topology primitives are resolved in the body
5. Each resolved config is written to `config_path` and `start_command` is run

Profiles can reference a single template or a list:

```yaml
# Single template (string shorthand)
routing: bird-bgp

# Multiple templates (composed in order)
routing:
  - nxos-rocev2-qos
  - nxos-bgp
```

Each template is independently resolved and written to its own `config_path`.

## Expansion Blocks

Expansion blocks repeat template lines once per item in a collection.
Each block has a name, an iteration source (`over`), and template lines.
The joined result is available as `{name}` in the body.

### Sources

**`fabric_peers`** — built-in, iterates over fabric-facing neighbors.
Template lines have access to peer variables (see table below).

```yaml
expand:
  peer_configs:
    over: fabric_peers
    template:
      - "neighbor {peer_ip} remote-as {peer_asn}"
```

**`interfaces`** — built-in, iterates over this node's interfaces that have
an address in the plan, fabric and host links alike, in interface order.
Template lines have access to interface variables (see table below). The
FRR template builds its redistribution prefix-list from it:

```yaml
expand:
  fabric_subnets:
    over: interfaces
    template:
      - "ip prefix-list FABRICGYM-FABRIC permit {network}/{prefix_len}"
```

**Constants list** — any other `over` value is looked up in `constants`.
The value must be a list of dicts; each dict's keys become template variables.

```yaml
constants:
  headroom_tiers:
    - {speed: 100G, monitor: 1500, exceed: 800, drop: 1800}
    - {speed: 400G, monitor: 375, exceed: 200, drop: 450}
expand:
  headroom_entries:
    over: headroom_tiers
    template:
      - "  port-speed {speed} monitor-threshold {monitor} exceed-threshold {exceed} drop-threshold {drop}"
```

Multiple expansion blocks can coexist in one template:

```yaml
expand:
  peer_configs:
    over: fabric_peers
    template:
      - "neighbor {peer_ip}"
  headroom_entries:
    over: headroom_tiers
    template:
      - "  port-speed {speed} threshold {monitor}"
```

## Writing Templates

**Templates must be valid for all nodes that use them.** The same template
runs on spines (no host interfaces) and leaves (with host interfaces).
Write config that is correct regardless — use daemon features that
auto-discover interfaces rather than conditional logic.

For example, BIRD's `protocol direct { ipv4; }` advertises all directly
connected subnets. On spines this is a no-op (no host subnets). On leaves
it picks up host subnets automatically. No conditionals needed.

**Don't rely on line stripping or conditional inclusion.** If a variable
might be empty, write the config so that line is still valid syntax.

## Available Variables

### Body variables (resolved once per node)

| Variable | Description | Example |
|---|---|---|
| `{fabric_ip}` | Node's primary fabric IP | `10.0.0.1` |
| `{router_id}` | The node's `router_id` from the bound (stamped at build or adopted), else `{fabric_ip}` | `10.0.0.1` |
| `{node_name}` | Node name | `spine1` |
| `{node_index}` | Stable index (alphabetical) | `5` |
| `{node_tier}` | Topology tier (1=spine, 0=leaf, -1=host) | `1` |
| `{node_role}` | Role string | `spine` |
| `{local_asn}` | The node's `bgp_asn` from the bound, else `asn_base + node_index` | `65006` |
| `{asn_base}` | From `constants.asn_base` | `65001` |
| `{<name>}` | Any scalar constant from frontmatter | `9216` |
| `{<block>}` | Joined output of an expansion block | (multiline) |

### Peer variables (in `fabric_peers` expansion templates)

| Variable | Description | Example |
|---|---|---|
| `{peer_ip}` | Neighbor's IP on the shared link | `10.0.0.1` |
| `{peer_name}` | Neighbor node name | `leaf1` |
| `{peer_index}` | Neighbor's stable index | `3` |
| `{peer_tier}` | Neighbor's tier | `0` |
| `{peer_asn}` | The neighbor's `bgp_asn` from the bound, else `asn_base + peer_index` | `65004` |
| `{local_asn}` | This node's ASN | `65006` |
| `{asn_base}` | From `constants.asn_base` | `65001` |
| `{node_index}` | This node's index | `5` |

### Interface variables (in `interfaces` expansion templates)

| Variable | Description | Example |
|---|---|---|
| `{interface}` | The node's interface name | `Ethernet0` |
| `{ip}` | Its address | `10.0.0.1` |
| `{prefix_len}` | Its prefix length | `31` |
| `{network}` | The network address of its subnet | `10.0.0.0` |
| `{peer_name}` | The node at the other end of the link | `spine1` |
| `{is_host_link}` | `true` when either end is a host, else `false` | `false` |

### Constants (from frontmatter)

The `constants` map in frontmatter defines template-owned values.
Scalar constants are available as `{name}` variables in the template body.
List-of-dict constants are used as iteration sources for expansion blocks.

`asn_base` is special — it also drives ASN computation for `{local_asn}`
and `{peer_asn}` when the bound carries no `bgp_asn` for that node. Build
stamps `bgp_asn` from the same formula on `allocate`, and `fabric adopt`
records the switch's own, so a template renders the ASN the switch runs.

```yaml
constants:
  asn_base: 65001          # scalar → {asn_base} in body + ASN derivation
  ecmp_seed: 55555         # scalar → {ecmp_seed} in body
  headroom_tiers:          # list → expansion source only
    - {speed: 100G, threshold: 1500}
```

## Literal Braces

The template resolver uses regex-based substitution: only `{word}`
patterns are treated as variables. Literal braces in config syntax
(e.g., BIRD's `protocol device {}`) pass through unchanged — no
escaping needed.
