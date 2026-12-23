---
nav-order: 1
---
# The Fabric and Site Model

A benchmarking setup is split into a portable **fabric** file (what to
build) and a per-target **site** file (where it lands). `fabric build`
resolves the pair into one bound topology, and nothing after build sees
the pair. This page is the why behind that split, how a pair resolves,
how files are found across lab directories, and what was rejected. For
the operator's view see [The Fabric Lifecycle](../../guides/fabric.md);
for every field see the [Fabric Spec](../../config/fabric.md) and
[Site File](../../config/site.md) references.

## Why split at all {#why-split}

Everything in a fabric description is either **portable intent**
(topology, roles, NOS, routing, MTU, QoS, the IP plan) or **per-target
plumbing** (platform, hostnames, credentials, cables, gNMI endpoints,
management addressing).

- One file holding both mixes design and cable-plant concerns at the
  same altitude.
- Many small files (profile, binding, platform, inventory, and more) were
  impossible to hold in your head.
- The split keeps exactly one authored file per concern, and two other
  features depend on it: a containerlab import can only ever produce the
  intent half, and a methodology's `requires` can only check the intent
  half.

Each fabric is **one** file. Device knowledge (profiles, config
templates, platforms) stays in named, shipped building blocks that the
fabric file selects by name ([Named building blocks](#lab-dirs)).

## The layers {#layers}

| Layer | Answers | Owned by | File | Model |
|---|---|---|---|---|
| Fabric | what to build | network designer | `specs/<fabric>.yaml` | `FabricSpec` |
| Site | where it lands | lab operator | `sites/<site>.yaml` | `SiteSpec` |
| Methodology | what to run and measure | benchmark author | none: a Python value | [Methodologies](methodologies.md) |

**Seam:** a `FabricSpec` and a `SiteSpec` in, a `BoundTopology` out
(`fabric/bound/<fabric>@<site>.yaml`, or `<fabric>.yaml` for the built-in
`local` site). `deploy`, `run`, `drift` and `adopt` read bound and
deployed files and never see the pair.

### Fabric file {#fabric-file}

Topology (`clos`, `flat`, `point_to_point`, `rail_optimized` or
`explicit`), `size`, the `defaults:` / `roles:` / `nodes:` cascade
(`nos`, `version`, `mtu`, `routing`/`presets` or `profile`, `qos`, `l2`,
and per-node verbatim `config:`), and the addressing **plan**. Nothing
here names a lab: no `where`, hostnames, cables, chassis, credentials,
gNMI endpoints or management subnets.

- Every model in the authoring layer sets `extra="forbid"`, so a
  misplaced site field fails at load instead of being ignored.

### Site file {#site-file}

`where` (the name of a platform file; `containerlab`, `physical`,
`physical-l2` and `nic-host` ship), `inventory` (role host lists, cables,
chassis, default credentials), per-node plumbing under `nodes:` (gNMI,
`credential_ref`, `convergence`, `initial_config`), the addressing
**mode**, the credentials label, an `ssh_host` for a
platform whose deployer drives one host (build copies it into the bound,
and `fabric deploy --ssh-host` overrides it), and an optional `plugins:`
mapping of per-plugin settings keyed by the plugin's short name.

- The platform file names its **deployer** (`deployer:`; when omitted,
  the platform's own name, or `physical` for a `physical-*` name). Core
  ships three deployers, `containerlab`, `physical` and `nic-host`, and
  code asks what the deployer needs (an inventory, credentials, an SSH
  host) rather than testing the platform name, so a lab's own platform
  file behaves like the deployer it names.

- Deploy copies `plugins:`, with the site file's directory, into the
  deployed topology. A methodology reads its block through
  `Target.plugin_settings`, validated by the plugin's own model. Relative
  paths in it resolve against the site file's directory. Core does not
  interpret the block.
- A built-in **`local` site** (containerlab on local Docker,
  `mode: allocate`) is used when `--site` is omitted, so a virtual fabric
  needs no site file. It never touches disk:

```python {.illustrative caption="fabricgym/_domain/fabric/site.py"}
LOCAL_SITE = SiteSpec(site="local", where="containerlab")
```

### Addressing: plan in the fabric, mode in the site {#addressing-split}

- The **plan** (`fabric_base`, `host_base`, prefixes, explicit per-link
  IPs in `addressing.links`) is part of the fabric's identity. Fabric IPs
  appear in results and telemetry, so redeploying elsewhere must
  reproduce the same L3 design for results to stay comparable: two
  deployments of one fabric use the same subnets wherever they run.
- The **mode** (`allocate`, `adopt`, `none`) describes how one site
  realises or supersedes that plan, so it lives in the site. The default mode comes from `where`.

[Addressing](addressing.md) covers the three modes.

## Binding site hosts to fabric nodes {#binding}

Each role list (`spines`, `leaves`, `super_spines`, `rails`, `hosts`) is
either positional or an explicit `{fabric_node: host}` map. Every
physical build prints the resulting node → host table.

- A positional list binds that role's fabric nodes in **natural sort
  order of the node names**, so `spine2` precedes `spine10`. It is not
  the order the nodes are written in. Counts must match.
- When node order carries meaning (a plugin that maps hosts to servers
  in node order, say), use the explicit map.

A host entry separates **identity** (the name checked against the
switch's reported hostname and LLDP system name) from **connection**
(the address SSH and gNMI dial): `leaf-a.example.com`,
`{name: leaf-a, ip: 192.0.2.10}` for labs without DNS, or a bare
`192.0.2.10`. Downstream, `BoundNode.host` is the identity and
`BoundNode.control_address` the dial override. The forms and their
checks are under [Host identity](addressing.md#host-identity).

## Resolution {#resolution}

### The role cascade {#role-cascade}

For each role, build merges four tiers, lowest priority first. The
bottom tier is the `role_defaults:` block of the platform file that the
site's `where:` names. Every platform file must carry it, with an entry
for `spine`, `leaf` and `host`; there is no built-in fallback.

```python {.illustrative caption="fabricgym/_application/fabric_resolver.py"}
rc = role_defaults.for_role(logical_role)  # the platform file's role_defaults:
if spec.defaults is not None:
    _reject_tier_config(spec.defaults, "defaults")
    rc = _merge_tier(rc, spec.defaults)
if logical_role in spec.roles:
    _reject_tier_config(spec.roles[logical_role], f"roles.{logical_role}")
    rc = _merge_tier(rc, spec.roles[logical_role])
if node_key is not None and node_key in spec.nodes:
    rc = _merge_tier(rc, spec.nodes[node_key])
```

- Merging is field-wise. `l2` is the one sub-model, and its fields merge
  too, so a `nodes:`-tier `l2:` refines the `roles:`-tier block.
- An override cannot unset a default: a `None` field is dropped before
  the merge. That is why a platform with no routing has no routing
  default at all, below.
- Verbatim `config:` is accepted only at the `nodes:` tier.
- The resolved `nos`, role and routing/presets pick a shipped profile
  from the profile rows of the installed NOS plugins' definitions, read by
  `profile_for` in `fabricgym/_application/fabric_defaults.py` (see
  [Writing a NOS Plugin](../nos-adapters.md#profile-rows)). A `profile:`
  field names one directly instead. Setting `profile` together with `nos`, `presets`
  or `routing` is an error, not a silent precedence.
- The logical roles are `spine`, `leaf` and `host`; `super_spine` takes
  the `spine` configuration and `rail` the `leaf` one.

### The default-routing pin {#default-routing}

| `where` | Switch default | Why |
|---|---|---|
| `containerlab` | SONiC with `bird-bgp` | BIRD writes the kernel FIB, which is what a virtual switch forwards with. |
| `physical` | SONiC with `frr-bgp` | FRR's routes reach the ASIC through `fpmsyncd`. |
| `physical-l2` | SONiC, no routing | The addressing mode is `none`, so there are never fabric IPs to render a routing template from, and deploy refuses routing without addressing. |
| `nic-host` | Linux on every role, no routing | Each fabric node is one NIC of a single Linux host, and whatever the NICs are cabled to is wired out of band; deploy only addresses the NICs over SSH. |

These rows are the `role_defaults:` blocks of the shipped platform files
in `fabric/platforms/`. Changing one changes what every fabric that omits
`routing:` deploys. `tests/unit/application/test_fabric_defaults.py` pins
them.

### Build is offline {#build-offline}

`fabric build` never touches a device. Live facts come from explicit
verbs:

- `fabric discover <fabric> --site <site>` probes LLDP and host VRFs and
  writes `sites/<site>.discovered.yaml`, a visible, tool-owned file meant
  to be committed beside the site. Build merges it with the authored
  `inventory.cables`; an entry present in both with different peers
  fails, showing both values.
  Discovery probes only the nodes the site declares. Walking LLDP out from
  a seed node to find undeclared switches and hosts was rejected: the
  operator declares every node, so a stray neighbour never joins the
  fabric.
- `fabric adopt` reads existing L3 from the devices for `mode: adopt`
  sites; build leaves L3 unset for them.

The bound never contains secrets. It carries per-node `credential_ref`
names and the site's credentials label, which `deploy` and `run` resolve
against the credential store.

## Named building blocks and lab directories {#lab-dirs}

**A value is inline; a block of config text is a named file.** Profiles
(`profiles/*.yaml`), config templates (`configs/*.conf.tmpl`) and
platforms (`platforms/*.yaml`) are named files. The fabric file never
inlines a config body or a command list.

Every tree FabricGym reads has the same shape, `<root>/fabric/<kind>/`:

- The workspace is the **library**. Its `fabric/` is always searched and
  never listed. It holds the shipped profiles, platforms, templates and
  examples, and whatever you author beside them.
- A **lab dir** is the root of a lab's own repository, listed in the
  workspace's `config/labs.yaml`. `fabric/` is always implied; the rest
  of the repo belongs to the lab and FabricGym never reads it.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ~/labs/lab-a
  - ~/labs/lab-b
```

- Order in `lab_dirs` carries no meaning. `~` expands; relative entries
  resolve against the workspace.
- A lab dir without a `fabric/` child is an error. If the path itself
  ends in `/fabric`, the error says to list the lab root.
- With no `config/labs.yaml`, or an empty one, there are no lab dirs and
  the library is also the write target.
- Nested trees are rejected at load: a lab dir inside another, or inside
  the workspace, or containing it. Every file in the inner tree would
  belong to both.
- The retired `write_path` and `read_paths` keys fail, printing the
  equivalent `lab_dirs:` block. There is no compatibility mode.

### Uniqueness, not order {#uniqueness}

One rule covers every by-name lookup: no match is "not found", naming
what was searched; one match resolves; two or more is an error listing
every match. There is no first-match anywhere. A variant gets a new
name; it never shadows a shipped file. The library takes part like any
lab dir, so a lab file named like a shipped one is a collision, not an
override.

**Seam:** a name and a kind in, exactly one path out, or an error. Two
functions in `fabricgym/_config/fabric_paths.py` apply it.

`resolve_label`: **labels typed on the command line** (fabric, bound
and deployed primary inputs) match by path suffix over `.yaml` files in
every tree.

- `x` matches `bound/x.yaml`; `lab-a/fabric/bound/x` matches only lab
  A's. An ambiguous label lists every match with the shortest unique
  suffix for each.
- A path to an existing file is exact and skips the search.
- A label typed with `.yaml` or with path components resolves to the
  same file as the bare label.
- `--site` takes an exact site name, resolved as a named reference, or a
  path: a value containing `/` or ending in `.yaml` is a path.

`resolve_named`: **named references from files, and secondary inputs**
(profiles, platforms, config templates, sites, credentials, and
`drift --deployed`) look for exactly `<kind>/<name><suffix>` inside the
command's hierarchy.

- A name found in two places raises `FabricNameConflict`, asking for a
  rename.
- A name found only in a different lab dir raises
  `FabricNameCrossHierarchy`, naming that lab's file.

### One hierarchy per command {#one-hierarchy}

A command's **hierarchy** is the lab dir that holds its primary input
(the file named on the command line), read together with the library.
One command never reads across two lab dirs.

- A primary input in a lab dir reads that lab dir and the library.
  `--lab-dir` on such a command must name that same lab.
- A primary input in the library reads the library, and **adopts** a lab
  in two ways. With `--site` (`build`, `discover`), the site resolves by
  uniqueness across every lab dir, the library and the shipped examples;
  if it lives in lab L, the hierarchy is L. With `--lab-dir L`, L is the
  hierarchy explicitly. A `--site` in a different lab than `--lab-dir`
  is an error naming both.
- **Only the site adopts.** Credentials, profiles and platforms never
  move the hierarchy.
- Secondary inputs stay in the command's hierarchy. `drift --deployed`
  resolves inside the bound's hierarchy; it is not a second primary
  input.

`--lab-dir <root>` is accepted on the `fabric` subcommands that take a
primary input, and on `init` and `import`. It takes a lab root, never
its `fabric/` subdirectory, and must name a configured lab dir: a file
written to an unconfigured directory would never be read back. The
workspace root is also accepted and names the library, which is always
read: Studio passes every lab's root this way, its Workspace lab included,
and an experiment on a library fabric names it for its impairment ledger.

### Where writes land {#writes}

| Command shape | Write target |
|---|---|
| Has a primary input (`build`, `deploy`, `drift`, `discover`, ...) | The primary input's hierarchy. Building `fabric/examples/x.yaml` writes to the library's `fabric/bound/` unless its `--site` or `--lab-dir` picks a lab. `discover` writes `sites/<site>.discovered.yaml` there; an existing discovered file in a different hierarchy is a hard stop asking to move it. |
| No lab input (`init`, `init --site`, `import` without `--directory`, or a primary given as a path outside every hierarchy) | Exactly one lab dir configured: that one. Several: `--lab-dir` is required. None: the library. |
| `--output <path>` given | That path. |

A bound or deployed file therefore always lands in the lab dir its
inputs came from.

`run` has no `--lab-dir`, and a library topology does not adopt a lab.
A run resolves its lab only when it needs one:

- `--impairments` (even an empty file) or
  `--ignore-dangling-impairments`, which both record in the lab's
  ledger;
- a credentials label to resolve (`--credentials`, or the one the
  topology carries);
- a bound topology to deploy.

Only then is a topology path outside every lab dir, with several labs
configured, an error. A deployed topology with none of those needs no
lab and writes nothing to one. The dangling-impairment check still runs
on every run: it reads that fabric's ledger in every lab.

### Rejected alternatives {#lab-dirs-rejected}

- **A lab file overriding a library file of the same name.** It reverses
  the building-block rule and brings back silent shadowing, with only a
  log line to show it.
- **Defaulting no-input commands to the first listed lab dir.** It
  reintroduces the order dependence this design removes.
- **Naming each lab dir in config and passing `--lab <name>`.** A path
  needs no new vocabulary.
- **Accepting `write_path` / `read_paths` with a deprecation warning.**
  These are local, uncommitted files; a one-time edit per machine is
  cheaper than carrying two models.
- **Lab dirs written as `<root>/fabric`,** or accepting both forms. The
  root reads as "the lab", matches the library's shape, and marks
  `fabric/` as FabricGym's subtree inside a repo the lab owns. Two
  spellings of one directory is the ambiguity the rest of this design
  errors on.
- **"A library primary reads only the library."** It made building a
  shipped example against a lab's site impossible. The `--site`, or an
  explicit `--lab-dir`, chooses the lab instead.

## Hosts-only fabrics {#hosts-only-fabrics}

A rack of servers whose switches FabricGym does not manage is a fabric
of hosts and nothing else: `topology: explicit` with `graph.links: []`,
a site with `where: physical-l2`, and an inventory of the hosts. The
shipped pair is `fabric/examples/hosts-only-gpu-rack.yaml` with
`fabric/examples/sites/example-gpu-rack.yaml`.

- **A link-less host deploys.** A `role: host` node with no interfaces
  gets an SSH executor with no fabric interface. Any other role with no
  interfaces is refused, naming the nodes, before deploy connects to
  anything or writes anything.
- **The executor's `interface` is optional, and nothing falls back to
  the management interface.** Whatever binds fabric traffic or looks up
  a fabric IP (the iperf3, traffic and connectivity runners) refuses a
  node without one, naming the node. No NIC name is written into the
  site by hand: with no links there is nothing to verify it against.
- **Drift skips LLDP on link-less nodes.** There is no cabling to check.
  The hostname check stays; binding a host by IP avoids it.
- **Deploy's bandwidth step is skipped,** and its warning reads "need >=
  2 hosts" even on a rack of three: the count is of iperf3-capable
  hosts.

> [!WARNING]
> Do not fake a link to make a hosts-only rack look like a fabric. The
> host profiles' link configuration rewrites the host's default route,
> which can cut a server off the network.

## The built-in `localhost` topology {#localhost}

`--topology localhost` resolves to a topology FabricGym generates
rather than reads, for smoke runs with no fabric. It works from any
directory and from an installed package.

```python {.illustrative caption="fabricgym/_domain/fabric/builtin.py"}
node = DeployedNode(
    name=LOCALHOST,
    role=NodeRole.HOST,
    tier=-1,
    profile="builtin",
    kind="linux",
    nos_version="unknown",
    control_address="127.0.0.1",
    interfaces=[],
    executor=ExecutorConfig.model_validate({"type": "ssh", "host": "127.0.0.1"}),
)
```

- The executor factory runs a local address as a local executor, so
  nothing uses SSH.
- **The name is reserved,** both `localhost` and `localhost@<site>`.
  Label resolution scans every tree first and fails at once, naming the
  file, if any spec, bound or deployed file claims a reserved name, even
  when another label was asked for. `fabric build` refuses to produce
  one.
- **Impairments are refused on it.** They need a topology in a lab for
  their ledger, and a smoke run should never leave anything to restore.
  Validation rejects them for `trials.run()` too.
- It resolves no lab and writes nothing to one.

## Decisions {#decisions}

### 1. One-shot containerlab import {#d-import}

`fabric import` converts a `.clab.yml`, or a deployed lab's
`topology-data.json`, into a fabric file (and with `--emit-site` a
site) once. The fabric file is the source of truth afterwards.

- Rejected: a live `from_clab:` reference re-read on every build.
- Roles come from `--role`, then the clab `group:`, then name patterns.
  Link IPs are lifted into `addressing.links`.
- **What survives:** wiring, authored addressing and startup-configs.
  **What does not:** container-runtime detail (binds, env, exec hooks,
  sidecars). Whatever cannot be carried over is printed and written as
  comments in the emitted file, never dropped silently.

### 2. Two authored files {#d-two-files}

Not one file with sections, and not a multi-site map inside the fabric.
Deploying an existing fabric to a new target means writing one new site
file and editing nothing else.

### 3. Explicit graph joins at the expanded graph {#d-explicit}

`topology: explicit` (a `graph:` of named nodes and `[node, port]`
links) is the import target and the escape hatch for shapes the
templates cannot express.

- Every template expands to an `ExpandedGraph`, and nothing downstream
  remembers which template produced it. The explicit graph joins the
  pipeline at that same seam.
- Import always emits `explicit`. Recognising a template shape in an
  imported graph is not built; it would be readability only.

### 4. Startup-configs are preserved verbatim {#d-verbatim}

A node may carry `config: {mode: verbatim, source: <path>, nos: <nos>}`,
only at the `nodes:` tier.

- `verbatim` and `managed` are exclusive per node: a verbatim node gets
  none of FabricGym's routing or QoS rendering.
- Blobs are bound to a NOS and its interface names, so build fails when
  the blob's recorded `nos` differs from the node's resolved NOS.
- `BoundNode.config_mode` defaults to `managed`, so older bound files
  load unchanged.

### 5. Infragraph is not the core model {#d-infragraph}

Infragraph has no deployment concepts (credentials, management
endpoints, device config), no containerlab path, and its extension
mechanism is untyped string annotations. FabricGym's Pydantic models
stay the source of truth.

- The explicit graph is kept mappable onto Infragraph's
  `Infrastructure` (roles and MTU as annotations, links with typed
  bandwidth), so an export adapter stays a small, separate addition.
- Reversal: if Infragraph adopts typed, namespaced extensions and
  stabilises, it becomes an accepted *input* format through an adapter,
  not a rewrite.

### 6. A methodology's `requires` is a callable {#d-requires}

`requires` is a function over the deployed topology, not a declarative
mapping of fabric keys. Real methodologies needed checks that
declarative keys (`qos`, `mtu`, `routing`) could not state. Those keys
are already typed in the fabric, and `BoundNode.qos` records the
resolved QoS profile, so a helper that returns a `requires` callable
from them remains possible. See [Methodologies](methodologies.md).

### 7. Fabric node names are canonical {#d-canonical-names}

Node names come from the fabric (template-generated `spine1`, `leaf2`,
or the explicit graph's names) and are the key everywhere: fabric
`nodes:`, site `nodes:`, site `cables:`, reports, telemetry labels and
containerlab container names.

- Site inventory never derives node names from hostnames: a fabric must
  be authorable without knowing any site's hosts.
- A `nodes:` key is a fabric node name on every platform. A key matching
  no node fails the build listing the valid names, with a "did you mean
  `leaf2` → `leaf-b.example.com`?" hint when the key looks like a host's
  first DNS label.
- Operators who want their own names as node names write an
  explicit-graph fabric.
- **Reversal,** if canonical names prove unworkable for operators: a
  site-level `rename:` map. It is not built.

### 8. No `workload` addressing source {#d-no-workload-source}

Traffic-generator fabrics (a chassis in `inventory.chassis`) build
without reference to any workload.

- A workload cannot drive the port fan-out: workloads declare no port
  count, speed or lane budget, and consume whatever endpoints the
  topology provides, one rank per port. The fan-out is an operator
  decision, expressed in the chassis block and the cable plant.
- So `build` takes no `--workload`, one bound serves every workload, and
  the workload-against-fabric check stays at `run` time
  (`requires_l3_addressing` against the topology).
- L2 and emulator sites use `mode: none`, the `physical-l2` default; the
  workload owns chassis-side L3 at run time. A separate `workload`
  source would have been `none` under another name.
- Consistency is enforced instead: a host role resolving to an emulator
  NOS requires an `inventory.chassis` block, and a chassis block
  requires an emulator kind.

### 9. `--lab-dir` accepts the workspace root, naming the library {#d-lab-dir-workspace}

Studio passes every lab's root as `--lab-dir`, including the Workspace lab,
where the shipped examples live, and an experiment on a library fabric
names it for its ledger.

- The library is always read, so a file written there is read back.
- **Rejected:** `--lab-dir` takes only `lab_dirs` entries. The Workspace lab
  could then run no commands.
- **Reversal:** refuse the workspace root again and have callers omit
  `--lab-dir` for library inputs.

## Known limitations {#limitations}

- A lab cannot reuse a shipped file's name, for building blocks and
  labels alike.
- Files a lab repo keeps outside its `fabric/` subtree are invisible.
- `lint` with explicit files (`--profile`, `--binding`, `--platform`,
  `--credentials`, `--bound`) resolves each on its own, with no
  `--lab-dir` and no single hierarchy. It validates files individually.
- A disconnected explicit graph does not warn. Unknown link endpoints
  and port collisions do fail the build.
- No pass-through of containerlab binds, env, exec hooks or sidecars,
  and no re-export of an authored fabric as an editable containerlab
  file. FabricGym renders containerlab YAML to deploy, but that output
  is not a round-trip format.

## Key files {#key-files}

| Path | Holds |
|---|---|
| `fabricgym/_domain/fabric/spec.py`, `site.py` | `FabricSpec`, `SiteSpec`, `HostBinding` |
| `fabricgym/_domain/fabric/platform.py` | `PlatformMapping`: the platform file, its `deployer:` and `role_defaults:` |
| `fabricgym/_application/fabric_defaults.py` | The profile table and the role vocabulary |
| `fabricgym/_application/fabric_resolver.py` | The cascade, host binding, emulator consistency |
| `fabricgym/_config/fabric_paths.py` | Lab dirs, both lookups, reserved names |
| `fabricgym/_domain/fabric/builtin.py` | The `localhost` topology |
| `fabricgym/_application/clab_importer.py` | Containerlab import |

Tests that pin the behaviour: `tests/unit/config/test_fabric_paths.py`
and `test_fabric_paths_reserved.py`;
`tests/unit/cli/test_fabric_lab_dirs.py`, `test_run_lazy_lab.py`,
`test_run_localhost.py` and `test_fabric_build_reserved.py`;
`tests/unit/application/test_fabric_resolver_split.py`,
`test_fabric_defaults.py` and `test_clab_importer.py`.
