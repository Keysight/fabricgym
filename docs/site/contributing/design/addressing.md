---
nav-order: 2
---
# Addressing

How a fabric's IP plan gets from authoring to the wire: the three
addressing sources, adoption of L3 from a live lab, the declared
addressing a workload plugin validates against, and how a site entry
separates a node's identity from its connection address. The plan itself
is portable fabric intent and the way a site realises it is site policy;
[The Fabric and Site Model](fabric-model.md#addressing-split) says why.

## Where addresses come from {#sources}

| File | Carries |
|---|---|
| Fabric spec `addressing:` | Pool bases and prefixes (`fabric_base`, `host_base`, `fabric_prefix`, `host_prefix`), and explicit per-link overrides in `addressing.links` (`a_ip`/`b_ip`, CIDR). |
| Platform `addressing.source` | The default for that platform: `containerlab` and `nic-host` use `allocate`, `physical` uses `adopt`, `physical-l2` uses `none`. |
| Site `addressing:` | `mode:` overrides the platform's `source`. |

The site's `mode:` overrides the platform's `source` everywhere, not only
at build. Build records it in the bound as `addressing_source`, and
deploy, drift and lint read that field. Only a bound without it falls
back to the platform file's `source`. The field is written only when the
site sets `mode:`, so a bound built without one keeps its content hash
([Stale bound and deployed pairs](#stale-pairs)).

The three sources:

`allocate`
: FabricGym assigns addresses from the pools at `fabric build`, stamps
  them onto the bound topology, and pushes them at deploy. The
  greenfield case.

`adopt`
: The lab already has an addressing scheme. `fabric build` leaves L3
  null, and `fabric adopt` reads the live addresses into the bound
  topology, which then *is* the plan.

`none`
: FabricGym manages no L3 at all: L2-only labs whose data-plane
  endpoints address themselves at run time, such as a traffic-generator
  chassis driven by a workload plugin. VLANs, SVIs and QoS still deploy.
  Declared link IPs are kept as design intent and handed to plugins.

- On every source, explicit `addressing.links` entries are applied to
  the bound after the source step. On `none`, `fabric build` prints a
  note that the declared IPs are intent and will not be configured.
- **Notation rule.** Files people write use CIDR strings
  (`addressing.links`, `l2.svi_ip`). Machine-written files (bound and
  deployed interfaces, the declared-addressing block) use split `ip` and
  `prefix_len` fields. Build and the deployer split the strings, so a
  consumer of a resolved file never re-parses one.

### The allocator's scope {#allocator-scope}

`AddressAllocator` (`fabricgym/_infrastructure/fabric/addressing.py`)
runs only at `fabric build`, and only on an `allocate` source, to stamp
the bound. It never runs at deploy, and never against an `adopt` or
`none` source, whether that comes from the platform or from the site's
`mode:`. Drift checking never calls it.

At deploy both deployers take the address plan from the bound, on
`allocate` and on `adopt`, through `address_plan_from_bound()`. Build
allocated from the platform's pools overlaid with the fabric spec's own
`addressing:` pools and explicit `addressing.links`; the deployer has
only the platform file, which may carry no pools at all, so the bound's
stamped addresses are the plan. A host's `fabric_ip` comes from its first
addressed interface. A missing address is refused by name only where it
matters: on a physical deploy the null-L3 gate refuses a switch interface
without an address (a host interface without one deploys unaddressed, as
on `adopt`; build always stamps both ends of every link), and on
containerlab an interface command that needs an address is refused, per
the interface-command refusal below.

- On a containerlab deploy, `allocate` and `adopt` take the address plan
  from the bound and `none` uses an empty plan. Containerlab assigns
  management addresses itself, so none of them needs the allocator. An
  interface command that needs an address the plan lacks
  (`ip addr add {ip}/{prefix_len}` with no `ip`) is refused, naming each
  interface, instead of rendering as `ip addr add / dev eth1`. On
  `allocate` the remedy is to rebuild the bound with `fabric build`.
- A `nic-host` deploy addresses each NIC from its bound interface. On a
  source of `none` it addresses none, and the bound's IPs go into the
  declared-addressing block instead. The source is the site's recorded
  `mode:` when it sets one, else the platform file's own `source`; the
  deployer reads the file when it is present, and cleanup works without it.

**Seam:** a bound topology in, an `AddressPlan` out, through
`address_plan_from_bound()`. That plan feeds `fabric drift`'s L3
cross-check and both deployers. It seeds each node's `fabric_ip` from
its first interface address for a switch and its first addressed
interface for a host.

This is what lets a `where: physical` site with `mode: allocate` deploy a
fabric spec that carries its own pools onto fresh switches: the physical
platform file has no pools, and deploy never asks it for any. The plan
(fabric subnets, per-link addresses) is part of the fabric and travels in
the bound; the site's mode only says how that site realizes it.

- Rejected: build records its resolved pools in the bound and deploy
  validates against them. The stamped addresses already say everything
  the pools would, and the extra field would have to stay out of the
  content hash.
- Rejected: build refuses `allocate` unless the platform file has pools.
  That moves the plan out of the fabric and into the platform.

## Adoption: the bound topology is the plan {#adoption}

### Why deploy verifies instead of inventing {#why-verify}

Physical deploys once *invented* an L3 plan from the allocator pools and
pushed it, even onto a lab that was already addressed. The failure that
ended that:

1. Deploy reached the first spine and ran, per port, `config interface
   ip add` with an allocator /31, then an MTU change. On SONiC that
   command is *additive*: each port kept its hand-configured address and
   gained a second.
2. The rendered FRR config then failed to load, so the batch raised.
3. The exception unwound before any before-snapshot was recorded.
   Teardown had nothing to restore to, and the switch was left with two
   addresses on each port.

- An allocator's scheme colliding with a lab's own scheme is built into
  that design. The fix is to avoid the collision, not to handle it
  better.
- On `adopt` platforms the bound carries the lab's real addresses, and
  deploy only **verifies** them against the live fabric. Drift is caught
  before anything is pushed, so a half-applied re-addressing cannot
  happen.

The adopted fields are `BoundInterface.ip` / `prefix_len` and
`BoundNode.bgp_asn` / `router_id`. MTU, BFD and NIC tuning are out of
adoption's scope on purpose.

Routing templates render that identity: `{local_asn}` and `{peer_asn}` are
the nodes' `bgp_asn` and `{router_id}` is the node's `router_id`, so a
deploy configures the ASN the switch already runs. Only a node whose bound
carries none falls back to `asn_base` plus its alphabetical index (and its
`fabric_ip`), the same formula build stamps on `allocate`.

### How adopt works {#adopt-mechanics}

`fabric build` makes no device contact; adoption is always a separate
step ([`fabric adopt`](../../cli/fabric.md#fabric-adopt)). Credentials
come from the label the site stamps into `bound.credentials`. `adopt`
and `drift` accept `--credentials` as an override; `deploy` rejects the
flag whenever the bound already embeds a label, naming both, and records
it in the deployed file when the bound has none.

**Probing.** `probe_all` (`fabricgym/_infrastructure/fabric/adopt.py`)
visits every declared node that has an SSH executor. `kind: ixos`
chassis nodes have none and pass through unchanged.

- Switches report interface addresses through the NOS adapter's
  `discover_all_interface_l3`; hosts through one `ip -j -4 addr show`.
- Each node reports its BGP identity through `discover_bgp_identity`,
  which returns `BgpIdentity(asn, router_id)` or `None`.
- **BGP not configured** returns `None`. Normal for plain hosts.
- **bgpd unreachable** raises `BgpdUnreachable`, and adopt fails naming
  the node. A bound never records stale or missing BGP state.

**Atomicity.** Adopt is all-or-nothing.

- Probing stops at the first failing node and raises `AdoptProbeError`,
  naming it.
- Stopping early is also the `MaxAuthTries` guard: with a wrong
  credential, carrying on would send rejected attempts to every further
  switch, which most SSH daemons cut off after about six and write to
  their audit logs.
- The bound is rewritten only after every probe succeeds, and the write
  is atomic, so a crash leaves the previous file intact.

**Diff, then apply.** `compute_adopt_diff` compares only the L3 and BGP
fields, per `(node, interface)` and per node. Without `--apply` the
command prints the diff and leaves the file alone.

### The null-L3 gate {#null-l3-gate}

**Seam:** a bound topology and its addressing source in, nothing or
`BoundL3Incomplete` out. `validate_bound_l3` runs at the start of a
physical deploy and before `fabric drift`. It reads only the bound file and never probes a
device.

```python {.illustrative caption="fabricgym/_infrastructure/fabric/bound_validation.py"}
if addressing_source == "none":
    return
issues: list[str] = []
for node in bound.nodes:
    is_switch = node.role != NodeRole.HOST
    runs_bgp = node.routing is not None and any("bgp" in r for r in node.routing)
    if is_switch:
        for iface in node.interfaces:
            if iface.ip is None or iface.prefix_len is None:
                issues.append(f"{node.name}:{iface.name} missing IP/prefix_len")
    if runs_bgp:
        if node.bgp_asn is None or node.router_id is None:
            issues.append(f"{node.name} missing BGP identity (asn/router_id)")
```

- Every switch interface needs an `ip` and a `prefix_len`.
- Every node whose `routing` names a BGP template needs a `bgp_asn` and
  a `router_id`.
- Hosts may have null IPs: some labs leave host addressing to tooling
  outside FabricGym.
- On `source: none` the gate always passes.

A partial bound is still a valid bound file. The L3 fields are optional,
so it loads; it fails only when a consumer uses it, and the message
points at `fabric adopt --apply`.

### Deploy on each source {#deploy-per-source}

A physical deploy runs the same probe as adopt and diffs it against the
bound.

| Source | L3 differs from the bound | Deploy does |
|---|---|---|
| `adopt` | yes | Raises `DeployDriftHalt` with the diff. Either re-adopt (`fabric adopt --apply`) and deploy again, or pass `--force` to push the bound's plan over the lab, which may blip the data plane. |
| `allocate` | yes | A live interface address, or a live BGP ASN or router ID, that differs from the bound raises `DeployDriftHalt`: pushing would configure the bound's addresses over the device's own, and SONiC adds an interface address rather than replacing it. `--force` pushes anyway, but cannot replace a running ASN (FRR refuses `router bgp <asn>` while another ASN runs), so clear BGP on the device first. An interface or node with no live L3 is not a conflict, so a fresh device deploys. Otherwise logs `deploy_apply_with_diff` and pushes. |
| either | no | Pushes nothing *only if* the desired-state diffs are also empty and every strict node attests clean (`deploy_short_circuit_no_changes`). An empty L3 diff cannot hide L2 or QoS drift. |
| `none` | not probed | Skips the L3 probe and diff. Refuses routing templates (`DeployValidationHalt`): with no fabric IPs there is nothing to render a router-id or neighbours from. |

The source in this table is the effective one: the site's `mode:` when
the bound records it, else the platform's `source`.

[Desired-State Deploy](desired-state-deploy.md) covers
converge-then-attest.

### L3 drift {#l3-drift}

`fabric drift` adds an L3 cross-check (`DriftChecker._check_l3_ips`)
after the hostname and LLDP checks.

- For every switch-side endpoint of every bound link, it compares the
  configured address with the bound, using one bulk address fetch per
  switch. Host endpoints and chassis siblings are skipped.
- A mismatch reports the expected address, the observed one and the
  cable peer. This catches hand-typed address swaps where the cabling is
  right and the IPs are not.
- On `source: none` L3 is skipped. Drift warns instead about any switch
  port that has an IP, since the site says the switch is L2-only.
  `--quiet` suppresses it.
- The source is the bound's recorded `addressing_source` when it has one;
  drift reads the platform file only for a bound without it.

### Stale bound and deployed pairs {#stale-pairs}

`fabric/bound/X.yaml` and `fabric/deployed/X.yaml` normally sit side by
side. `BoundTopology.content_hash()` is a SHA-256 of the canonical JSON
dump: unchanged by YAML whitespace or comment edits, changed by any real
field edit. Deployers stamp it into
`DeployedTopology.bound_source_hash`.

**Seam:** a `--topology` label in, a deployed path (or the built-in
topology) out, through `resolve_run_topology` in `fabricgym/_cli/run.py`.
When a bare label matches both files:

| Hashes | `run` does |
|---|---|
| match | Uses the deployed file, silently. |
| differ | Raises `RunTopologyConflict`. Re-deploy, or pass an explicit path. |
| deployed has none | Uses the deployed file and warns. |

- The hash covers every field, so a new `BoundNode` field changes it for
  rebuilt bounds. Older pairs then raise the conflict once; rebuilding
  and redeploying clears it.
- Exception: an empty `plugins` and an unset `site_dir`, `ssh_host` or
  `addressing_source` stay out of the dump, so bounds written before
  those fields keep their hash. A new optional field needs the same
  treatment or it invalidates every pair.

## Declared addressing {#declared-addressing}

On `source: none` labs two parties hold an IP scheme. The fabric
declares one: per-port host addresses in `addressing.links` and a
gateway SVI in the `l2:` block. The workload plugin provisions endpoint
addresses at run time. If the two disagree, results stop matching the
fabric file; if the plugin's gateway is not the switch SVI, gateway ARP
goes unanswered and RoCEv2 trials blackhole mid-run.

- **Ownership:** the fabric owns design intent, the site owns lab
  reality, the plugin owns runtime provisioning. FabricGym never pushes
  IPs to chassis ports.

### L2 intent lives in the fabric {#l2-intent}

VLAN, membership, tagging and the SVI gateway are fabric design: they
have to agree with `addressing.links`. They belong in the fabric's
`defaults:` / `roles:` / `nodes:` cascade as `L2Config`, not in a
reusable device profile.

- The block merges field by field. The VLAN usually goes at `roles:`
  and `svi_ip` at `nodes:`, because leaves can share a VLAN but never an
  SVI address.
- `svi_ip` is validated as CIDR at build. The result is `BoundNode.l2`.
- A device profile that still carries `l2:` fails to load, pointing at
  the fabric cascade.

### The seam {#declared-seam}

**Seam:** a bound topology and its source in, a `DeclaredAddressing`
or `None` out, through `declared_addressing_from_bound()`. The block
sits at `DeployedTopology.addressing`, on the topology runners already
receive, so a run from a deployed file alone is self-contained. The
plugin-facing API is in the
[Workloads Seam](../../seams/workloads.md#addressing).

- `links`: one `DeclaredLinkAddress` (`node`, `interface`, `ip`,
  `prefix_len`) per bound interface that carries a declared IP.
  `link_for(node, interface)` looks one up; the key is exactly an
  endpoint's name and port.
- `svis`: one `DeclaredSvi` (`node`, `vlan`, `ip`, `prefix_len`,
  `tagged`) per resolved `l2` block with an `svi_ip`. `subnet()` returns
  the gateway network.
- **Present only on `source: none` deploys that declare something.**
  Nothing declared gives `None`, not an empty shell, so "the fabric
  declares nothing" is one `is None` check. On `allocate` and `adopt`
  the block is also `None`: there the interface `ip` fields are managed
  truth and plugins read them directly.
- **It means** declared intent plus the gateway deploy actually put on
  the switch. It is kept apart from the interface fields, which record
  only what deploy configured.
- `member_links` is left out on purpose: it controls switch-port
  membership and no plugin decision depends on it.

One flat L2 fabric, declared and deployed:

```yaml {caption="fabric spec (excerpt)"}
roles:
  leaf:
    nos: sonic
    l2: { vlan: 3, member_links: all, tagged: false }
nodes:
  switch1:
    l2: { svi_ip: 198.51.100.1/24 }
addressing:
  links:
  - { a: [switch1, 1], b: [host1, 1], b_ip: 198.51.100.2/24 }
```

```yaml {caption="deployed topology (excerpt)"}
platform: physical-l2
addressing:
  links:
  - { node: host1, interface: '1.1', ip: 198.51.100.2, prefix_len: 24 }
  svis:
  - { node: switch1, vlan: 3, ip: 198.51.100.1, prefix_len: 24, tagged: false }
nodes:
- name: host1
  interfaces:
  - { name: '1.1', peer: switch1, peer_port: Ethernet64 }   # no ip: unmanaged
```

### Unmanaged is absence {#unmanaged-is-absence}

"FabricGym configured no address here" is written as absence, never as
`ip: ''` with a filler prefix.

- `DeployedInterface.ip` / `prefix_len`, `DeployedNode.fabric_ip` and
  `WorkloadEndpoint.fabric_ip` are all optional, and serialisation
  leaves the unset ones out.
- `DeployedInterface.has_l3()` is the only supported check. Never test
  `ip` for truthiness.
- A deployed file that still contains `ip: ''` is refused at load, with
  a message to re-deploy from the bound. It is not coerced.

### A plugin that owns addressing validates it {#plugin-validates}

The check that a plugin's planned addresses match the declaration lives
in the plugin: only the plugin knows which endpoint maps to which rank
and where each planned address came from. Core ships the typed model and
the lookups. The expected behaviour of such a plugin:

- derive each endpoint's address from the declaration when one exists;
- treat a partial declaration as an error, not as a hint;
- fail before sending anything to the device.

There is no generic gate in core. One would make sense only when a
second plugin that owns addressing appears.

## Host identity and connection address {#host-identity}

A site host entry was once a single `host` string doing two jobs: the
node's **identity** (drift compares the switch's reported hostname and
LLDP system names with its first DNS label) and the **connection**
address SSH and gNMI dial. Labs without DNS for their switches had two
bad options: bind by IP and lose identity checking, or edit
`/etc/hosts` on every machine that runs FabricGym.

### 1. Inline `{name, ip}` entries {#d-name-ip}

Every role list accepts `str | HostBinding`, in both its positional and
map forms. `HostBinding` (`fabricgym/_domain/fabric/site.py`) has `name`
(a hostname or FQDN, never an IP literal) and `ip` (an IP literal, v4 or
v6). Both facts about a switch live in one entry.

### 2. Every form is legal {#d-all-forms}

A name-only string, an IP-only string, `{name}`, `{ip}` and `{name, ip}`
are all accepted; only an empty mapping is rejected. A plain string that
parses as an IP literal means `{ip: s}`.

| Site entry | Dials | Hostname check |
|---|---|---|
| name | name, through DNS | The live first label must equal the name's first label, else `DriftError`. |
| `{name, ip}` | ip | Checked against `name`: identity verified without DNS. |
| ip | ip | Accept and record (decision 3). |

- `host` stays the identity field everywhere downstream. An `ip`
  populates `BoundNode.control_address`, and every place that dials a
  switch uses `control_address or host`.
- `control_address` comes only from the site inventory.
- For LLDP, named peers are compared on system name and port; IP-only
  peers on port only.

### 3. IP-only nodes: accept and record {#d-accept-and-record}

An IP-only node has no expected hostname. Deploy accepts whatever the
switch reports and records it in `DeployedNode.hostname`. It records
the observed hostname for every node it reaches over SSH, validated or
accepted. Chassis nodes are never reached that way, so theirs stays
`None`.

### 4. Who reads the recorded hostname {#d-recorded-hostname}

- **Teardown** (`fabric cleanup`) re-reads each node's hostname before
  restoring configuration. On a mismatch it refuses, naming the node and
  both values; `--force` overrides. Captured configuration is never
  restored onto a switch that has been swapped.
- **The next deploy to the same output path,** even over a destroyed
  record, checks IP-only nodes' live hostnames against the recorded ones
  (`check_prior_hostnames`) and raises `DriftError` unless forced.
  Name-bound nodes are already covered by the normal check.
- Rejected: a standalone mode that checks the lab against the deployed
  record. The bound stays the single source of desired truth.
  `fabric drift --deployed` exists only to supply attestation anchors to
  `--desired`.

### Duplicate hostnames {#duplicate-hostnames}

Without DNS, two switches can legitimately share a hostname, so `name`
has no uniqueness constraint.

- Every check is per node: hostname validation dials each node's own
  address, and LLDP compares expected and observed per link.
- The one name-to-node lookup, discovery's match of system names to
  inventory, fails loudly on an ambiguous name. Authored `cables:` skip
  discovery altogether.
- **Inherent limit:** two switches with the same name and swapped IPs
  pass each other's hostname check. The LLDP port check is what tells
  them apart.

IP handling in this path uses `ipaddress.ip_address()`, which parses v4
and v6 alike. Routing IP literals away from first-label derivation also
avoids splitting on a v6 literal.

## Invariants {#invariants}

- The allocator runs only at `fabric build`, and never on an `adopt` or
  `none` source.
- The site's `mode:` overrides the platform's `source` at build, deploy,
  drift and lint alike.
- Deploy never invents addresses for a lab that has them.
- A bound is rewritten by adopt only after every node probed cleanly.
- An unmanaged address is absent, not empty.
- The bound, never the deployed record, is desired truth.

## Non-goals {#non-goals}

- FabricGym never pushes IPs to chassis ports; the plugin owns them.
- No general "plugins declare, core validates" contract, and no IP
  allocation service for plugins.
- No discovery of nodes the operator did not declare.
- Adoption covers L3 addresses and BGP identity, not the rest of a
  switch's configuration.

## Known limitations {#limitations}

- **Runtime actuals are not recorded.** What a plugin actually
  provisions is not written to the run's artifacts, so IP-keyed data
  cannot be joined back to node names afterwards. The deployed file is
  deliberately not the place for it.
- **Chassis `host:` is still overloaded.** `ChassisSpec.host` is used
  both for system-name derivation and as the connection address. It has
  no `ip:` split, because its value flows into workload plugins.
- **Declared intent leaks into `fabric_ip` on non-chassis hosts.** On
  `source: none`, such a host's `fabric_ip` is taken from its bound
  interface's declared IP: a deploy-time-truth field carrying intent.
- **No single-node re-adopt.** `fabric adopt` always probes the whole
  bound.

## Key files {#key-files}

| Concern | File under `fabricgym/` |
|---|---|
| Addressing models: platform, site, fabric plan | `_domain/fabric/platform.py`, `site.py`, `spec.py` |
| Allocator, `effective_addressing_source`, `address_plan_from_bound`, `declared_addressing_from_bound` | `_infrastructure/fabric/addressing.py` |
| Recording the site's `mode:` in the bound (`stamp_addressing_source`) | `_application/fabric_resolver.py` |
| Adopt probe and diff | `_infrastructure/fabric/adopt.py` |
| Null-L3 gate | `_infrastructure/fabric/bound_validation.py` |
| `BgpIdentity`, `BgpdUnreachable` | `_infrastructure/fabric/nos_adapter.py` |
| Drift halt, hostname recording and checks | `_infrastructure/fabric/physical_deployer.py` |
| L3 and hostname drift checks | `_infrastructure/fabric/drift_checker.py` |
| `content_hash`, `DeclaredAddressing`, `has_l3()` | `_domain/fabric/bound.py`, `deployed.py` |
| Run-topology resolution | `_cli/run.py` |

Tests that pin the behaviour, under `tests/unit/`:
`infrastructure/fabric/test_adopt_probe.py`, `test_adopt_diff.py`,
`test_bound_validation.py`, `test_declared_from_bound.py` and
`test_deploy_short_circuit.py`;
`domain/fabric/test_bound_content_hash.py`,
`test_declared_addressing.py`, `test_addressing_source.py` and
`test_site_host_binding.py`; `cli/test_run_topology_resolver.py` and
`test_run_l3_gate.py`.
