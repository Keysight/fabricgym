---
nav-order: 3
---
# Desired-State Deploy

How `fabric deploy` turns a bound topology into switch and host
configuration on physical platforms: one desired-state model, one
converge → export → attest → fallback workflow with two knobs, an
applier per NOS, a readiness gate, and teardown by inverse operations.
The operator's view, with the flags and guard rails, is in
[The Fabric Lifecycle](../../guides/fabric.md); this page does not
repeat it.

## Scope {#scope}

Anything the fabric and site model can describe, the physical deployer
can deploy.

| Area | Modelled as | Pushed by |
|---|---|---|
| Interface admin state, MTU | `DesiredInterface` | NOS applier |
| Interface IPv4 address | `DesiredInterface.ip` / `prefix_len` | NOS applier |
| VLANs, (vlan, port) membership, SVIs | `vlans`, `vlan_members`, `svis` | NOS applier |
| QoS profile (`roce-lossless` only) | `DesiredQos` | SONiC applier, as a config_db overlay |
| Counter polling intervals | `DesiredCounterPoll` | SONiC applier, as `FLEX_COUNTER_TABLE` fields |
| BGP routing | not in the model | The routing templates, `PhysicalRenderer.render_routing_only`, after the applier loop |
| Linux-host default routes | not in the model | `PhysicalRenderer.render_host_routes_only`, alongside routing |

- NOS coverage: **SONiC** (full) and **Linux** (`ip` and `bridge`; also
  what the containerlab tests exercise).
- `ixos` chassis nodes get no executor at all: the workload drives the
  chassis.
- Nodes with `config_mode: verbatim` are rejected on physical deploys.
- Port speed is not modelled. `DesiredQos.speed_mbps` (from the node's
  `qos_speed_mbps` default, 100000 if unset) only sizes buffers. It follows
  SONiC's `PORT.speed` convention, megabits: 100000 is 100G.

## The desired-state model {#desired-state-model}

**Seam:** a `BoundTopology` and an `AddressPlan` in, one NOS-neutral
`NodeDesiredState` per `sonic` or `linux` node out, through
`build_desired_states(bound, plan)`. It is the single answer to "what
configuration does this topology imply". Both policies, drift and
teardown verification all consume it, so they cannot disagree.

- `interfaces`: one per bound interface, with the node's `mtu` default,
  `admin_up=True`, and the plan's IP and prefix.
- `vlans`, `vlan_members`, `svis`: from the bound `l2` block.
  `member_links` picks member ports by peer role (`host`, `fabric` or
  `all`). `svi_ip` must be CIDR or the build fails.
- `qos`: the node's `qos:` profile name, applied to all its bound ports.
- `counter_poll`: the node's `counter_poll:` intervals in milliseconds, from
  the fabric spec's cascade. Switches only; a group left unset is left as the
  device has it.

### The ownership set {#ownership-set}

The objects a `NodeDesiredState` names are the **ownership set**: our
ports' attributes, our VLAN ids, our (vlan, port) memberships, our SVIs,
our IPs, our QoS keys and the counter-polling fields of the groups the spec
sets. Nobody declares ownership. It is derived from
the spec and nothing else.

- **Discovery is scoped to it.** `discover_desired_scope` returns a
  `LiveNodeState` holding only owned objects, so the diff can never plan
  the removal of something it does not own.
- **Membership is owned per (vlan, port) pair,** so FabricGym can own
  its ports' membership in a VLAN that also carries ports it does not
  own.
- **A VLAN member port owns its router interface.** SONiC refuses a
  VLAN member that has any `INTERFACE` entry, with or without an IP, and
  a shared switch often leaves bare ones on unused ports. For a port the
  spec makes a VLAN member and does not address, discovery reads that
  port's `INTERFACE` entry and the diff plans a `delete`: deploy removes
  its CIDRs and the entry before adding the membership, journals the
  entry's fields and CIDRs, and teardown recreates them. The journal is
  kept even when the node's batch fails part-way. No other port's
  `INTERFACE` entry is read. Like a forced overwrite, a removal is
  recorded only by the deploy that made it: a `--force` re-deploy over a
  record that was never destroyed finds nothing to remove and replaces the
  record, so the earlier removal is no longer restored.
- **Parallel VLAN links own a bundle.** Two or more VLAN-member links
  between the same pair of switches would loop, and core has no spanning
  tree, so `build_desired_states` groups them into one LACP bundle
  (`PortChannel<N>`, N the numeric suffix of the lowest member) and the
  VLAN membership names the bundle instead of the members. Both ends
  derive the same group from the same links. Build refuses a bundle on a
  non-SONiC node, on containerlab, and a group the far end does not make
  too. The bundle is owned field by field, as `PORT` is: only `mtu` and
  `admin_status` of `PORTCHANNEL|<name>`, plus `PORTCHANNEL_MEMBER` for our
  ports, the bundle's VLAN membership and `PORTCHANNEL_INTERFACE`. Every
  other setting of a reused bundle (`min_links`, `fast_rate`, `lacp_key`,
  ...) stays as found. A bundle core creates starts from the
  `config portchannel add` defaults (admin up, MTU 9100, `lacp_key` auto,
  `fast_rate` false, `min_links` 1) and is owned whole, so teardown
  deletes it.
- **Reuse and name resolution.** Discovery reads the bundles that hold
  our member ports. If they sit in one existing bundle, its name replaces
  the default for the whole deploy (VLAN member key, ownership keys,
  stash); in several, the bundle holding the lowest-numbered member wins.
  If none, the default name is created, or the next free `PortChannel<N>`.
  Moving a port of ours out of another bundle, removing a foreign member
  from a reused bundle, dropping member ports' VLAN memberships and
  clearing a reused bundle's IPs are all journaled deletes, restored at
  teardown. A bundle's MTU reaches its members, and SONiC refuses
  `config interface mtu` on a member, so a member's MTU is set only while
  it is outside the bundle, and to the bundle's MTU: SONiC adds a member
  only when the two match. Build refuses a bundle on a node with no
  `mtu`, since a new bundle starts at 9100 whatever its members have.
- On SONiC, `fabricgym.sonic.state.owned_configdb_keys` spells the set as
  config_db keys. `PORT` is owned per field, never the whole row: a PORT
  row also carries lanes, speed and FEC, which the model never touches.
  A bundle member's `PORT|<port>|mtu` is not owned: the bundle's
  `PORTCHANNEL|<name>|mtu` governs, and SONiC leaves member PORT rows
  alone when the bundle's MTU changes.

```python {.illustrative caption="fabricgym/sonic/attest.py"}
PORT_OWNED_FIELDS = ("mtu", "admin_status")
```

- **Scoping exception:** SONiC's global QoS tables (`BUFFER_POOL` and
  the like) are switch-wide. A lossless profile cannot be applied
  without writing state other users' ports consume. See
  [Known limitations](#known-limitations).

### The diff {#diff}

`compute_state_diff(desired, live)` is pure.

- An owned object that is absent produces a `create` op.
- An owned object with a different value produces a `modify` op that
  records `before`. That record is the teardown journal.
- Equal objects produce nothing. QoS values are compared as canonical
  JSON, so key order never causes a phantom diff.
- Deploy always calls it with `force=True`
  ([decision 4](#d-unconditional)). The `force=False` branch, which
  reports a mismatch as a `StateConflict` instead of an op, survives
  only for drift reporting.

## The deploy workflow {#deploy-workflow}

Every deploy and re-deploy runs the same sequence on every desired-state
node. Strict and permissive differ only in what attestation covers and
what a failed attestation does. The code is
`PhysicalPlatformDeployer.deploy` in
`fabricgym/_infrastructure/fabric/physical_deployer.py`.

**Pre-flight** (nothing written yet):

- verbatim nodes are rejected;
- the [null-L3 gate](addressing.md#null-l3-gate) runs;
- routing templates on a `source: none` platform raise
  `DeployValidationHalt`;
- a node with no interfaces that is neither a host nor a chassis raises
  `DeployValidationHalt`, naming it (a link-less host deploys);
- the hostname and LLDP identity check runs, including the hostname
  recorded for IP-only nodes at the previous deploy;
- on `source: adopt`, L3 drift raises `DeployDriftHalt` unless `--force`.

**Pass 1, plan** (per node, read-only):

1. Capture the full live configuration (`fetch_config_snapshot`). This
   capture is the teardown restore point.
2. Discover the owned scope and diff it against the desired state. Each
   overwrite is logged as `deploy_law_overwrite`.
3. SONiC only: resolve the [baseline](#baseline-resolution), render
   `target = baseline ⊕ spec` with `render_replace_config`, and on
   strict nodes attest the capture against the target. This catches
   out-of-scope drift the owned diff cannot see.

**Short-circuit.** If the L3 diff, every owned diff and every strict
pass-1 attestation are all empty, deploy writes nothing.

- It still re-stamps the stash. The CLI always overwrites the deployed
  file, so returning without it would erase the frozen baselines and the
  next deploy would capture afresh.
- On `source: none` there is no L3 diff, so the global short-circuit
  never fires there. Each node still skips its own push when its diff is
  empty.

**Pass 2, apply** (per node):

1. **Converge.** A non-empty diff goes through the adapter's
   `plan_merge_commands` and is pushed. The ops are journaled as
   `applied_ops`.
2. **Export and attest.** SONiC re-fetches the live configuration and
   attests it against the rendered target: whole-file on strict
   (`attest_full`), owned-scope on permissive (`attest_owned`). Linux
   has no file to attest, so it re-discovers the owned scope and
   re-diffs.
3. **Fallback** (strict SONiC only). A non-empty attestation logs each
   diff line, reloads the rendered target, waits on the
   [readiness gate](#readiness-gate) and attests again. A second failure
   raises `DeployAttestationHalt`.

A permissive owned-scope mismatch raises `DeployAttestationHalt` at once
and never reloads. Out-of-scope differences are logged as information.

Routing templates and host default routes are pushed after the loop,
once any reload has settled.

**Partial failure.** If a node fails after another node's write already
landed, deploy raises `DeployPartialFailure`. It carries a `FAILED`
deployed topology holding the journal for every node touched so far, and
the CLI persists it, so the `before` values needed for teardown survive.

### Baseline resolution {#baseline-resolution}

The baseline covers everything the spec does not define. It is resolved
per SONiC node; the first match wins:

1. The prior deploy's frozen anchor (`deploy_baselines`), unless
   `--rebless-baseline` was passed.
2. On a first deploy, the node's `initial_config:` file.
   - Strict uses the file as it is. Pass-1 attestation fails against the
     live switch and the ordinary fallback reload converges it. There is
     no special apply path.
   - Permissive records `file ⊕ spec` as the baseline and never reloads
     ([decision 5](#d-permissive-never-reloads)). The CLI warns and asks
     for confirmation first.
3. Otherwise, the fresh capture.

The anchor stays frozen across re-deploys, so an out-of-band change
cannot launder itself into the intended configuration. Absorbing one on
purpose is `--rebless-baseline` ([decision 10](#d-frozen-baselines)).

### Attestation {#attestation}

Attestation is pure, with no device IO. It is the evidence a deploy rests
on: nobody has to trust the delta engine, only an empty diff.
`fabricgym/_infrastructure/fabric/attestation.py` holds the whole-file
comparison and the Linux differ; the owned-scope comparison is the
driver's (`scoped_diff`, `attest_owned`), and SONiC's lives in
`fabricgym/sonic/attest.py`.

- `attest_full(live, target)` compares at `table|key` granularity,
  skipping `VOLATILE_TABLES`.
- Core asks the node's driver for the owned-scope result: `attest_owned`
  on a driver with the `strict` capability, `scoped_diff` for the
  before/after diff. Neither is core code; each NOS decides what its
  owned scope looks like in its own snapshot.
- SONiC's `attest_owned` uses `scoped_configdb_diff`
  (`fabricgym/sonic/attest.py`): a mismatch on an owned key fails,
  anything else goes to `info_lines`. For owned PORT rows only
  `PORT_OWNED_FIELDS` are compared.
- The Linux driver's `scoped_diff` is `linux_scoped_diff`, over the
  `links`, `addrs` and `bridge_vlan` snapshot sections, keyed per device.
  The owned ports plus `br-dcb` and `br-dcb.<vid>` count as owned. Linux
  has no `strict` capability, so it has no `attest_owned`.

```python {.illustrative caption="fabricgym/_infrastructure/fabric/attestation.py"}
VOLATILE_TABLES: frozenset[str] = frozenset()
```

> [!NOTE]
> `VOLATILE_TABLES` is deliberately empty. A table belongs there only
> when SONiC itself rewrites it at runtime in ways no deploy controls.
> Strict has not yet been run against hardware, and its first runs are
> expected to show which tables those are.

## The two knobs {#knobs}

| Knob | Values | Set on | Meaning |
|---|---|---|---|
| Convergence policy | `convergence: permissive` (default) or `strict` | The site, overridable per site node; resolved onto `BoundNode` | What the contract covers. Strict: the whole file, and any deviation from `baseline ⊕ spec` fails. Permissive: the owned set only; the rest of the switch is unknown and never touched. |
| Baseline source | captured (default), or supplied by `initial_config:` | A site node entry; the path is relative to the site file, and the bound stores it absolute | Where "everything the spec does not define" comes from on the first deploy. |

- The knobs are independent. A supplied baseline does not imply a
  reload-first apply, and a captured one does not imply incremental-only.
- Transport is never a user decision.
- On Linux the two policies behave identically.

## Appliers {#appliers}

Each adapter implements the desired-state part of the `NOSAdapter`
protocol (`fabricgym/_infrastructure/fabric/nos_adapter.py`):
`fetch_config_snapshot`, `discover_desired_scope`, `plan_merge_commands`,
`render_replace_config`, `generate_teardown_commands` and
`counters_present`.

### SONiC {#sonic-applier}

- **Discovery:** one `sonic-cfggen -d --print-data` fetch, projected
  down to the owned set.
- **Converge:** the native CLI where SONiC has a runtime handler
  (`config vlan add`, `config vlan member add`, `config interface mtu`,
  `startup` / `shutdown`, `ip add`, `portchannel add` / `member add`), in
  a fixed table order. Bundle admin state uses `config interface
  startup|shutdown`. Bundle MTU is written to config_db
  (`PORTCHANNEL|<name>`), because sonic-utilities refuses `config
  interface mtu` on a PortChannel.
- **Failed batches.** After a failed batch, every op of the plan is
  journaled, and every SONiC undo is guarded (config_db `EXISTS` and
  current-value checks) so it reverses only what actually ran. This covers
  plain ports too. The undo of an op that never ran is a no-op, where an
  unguarded one would corrupt the switch, which is why the journal can be
  total instead of limited to the first deletes.
- **A VLAN's MACs are flushed before its members leave.** Before the
  first `config vlan member del` of a VLAN, teardown runs `fdbclear -v
  Vlan<vid>` and waits up to 15 s for STATE_DB to hold no `FDB_TABLE`
  entries for it. SONiC can otherwise keep the MACs learned on ports that
  left the VLAN in orchagent's FDB record for good and refuse the VLAN
  delete. A flush after the members have left does nothing, because those
  entries' ports are gone. The flush names the VLAN by its alias, since
  orchagent ignores a bare number, and is never switch-wide. It also runs
  when teardown removes our members from a VLAN it keeps. A flush that
  does not take fails the line before any member is removed.
- **VLAN delete waits for a drain.** Teardown polls STATE_DB until the
  VLAN has no `VLAN_MEMBER_TABLE` keys and no learned MACs
  (`FDB_TABLE`) before `config vlan del`, because orchagent can crash
  if a VLAN delete arrives while the VLAN is non-empty. The wait times
  out after 45 s with a failed line naming what is left, and the delete
  is never issued after a timeout.
- **LACP check:** after every node is applied (one end cannot negotiate
  until its peer is pushed), deploy polls APPL_DB `LAG_TABLE` and
  `LAG_MEMBER_TABLE` every 2 s, 60 s by default, until each bundle is
  oper-up and every member is enabled. A timeout fails the deploy loudly
  and never reloads. The check also runs on a no-op redeploy.
- **QoS** keys have no per-key CLI verb, so they are written as a
  config_db overlay through `sonic-cfggen --write-to-db`. Full-range
  `BUFFER_QUEUE` keys are deleted first, because SAI rejects overlapping
  queue ranges.
- **Counter polling** (`counter_poll:`) is written as `POLL_INTERVAL` and
  `FLEX_COUNTER_STATUS enable` on `FLEX_COUNTER_TABLE|PORT`,
  `|QUEUE_WATERMARK` and `|PG_WATERMARK` (one `sonic-db-cli CONFIG_DB HSET`
  per group the spec sets; a group left unset is never touched), the
  fields `counterpoll` writes and `counterpoll show` reads back. Accepted
  ranges, as sonic-utilities' `counterpoll` command enforces them: port
  100 to 30000 ms, queue and PG watermark 1000 to 60000 ms; `fabric build`
  refuses anything outside them. Only those two fields are owned: discovery,
  the diff and attestation ignore any other field of the entry. It is
  runtime state like QoS: a `config reload` to an older config_db wipes it
  and a redeploy reapplies it, and deploy's closing `config save` persists
  it until cleanup. Flex-counter orchestration applies only what a SET
  carries: an `HDEL` of either field, or a `DEL` of the entry, leaves the
  running group unchanged until a reload (seen on SONiC 202511). So for each
  owned field the entry lacks (all of them when it is absent), discovery
  reads the value `FLEX_COUNTER_DB`'s `FLEX_COUNTER_GROUP_TABLE:<group>` runs
  with (one `EVAL` returning the group key's `EXISTS` and both fields), and
  the journal keeps each value it found as `<field>@in_effect`. A missing
  group or field is never guessed: writing a default `disable` would switch
  off a group that was running under another name or after its CONFIG_DB
  entry was deleted. For such a field cleanup only removes it (or `DEL`s an
  entry that was absent) and logs a warning naming the group, so polling
  stays as deploy set it until a reload. Cleanup writes the journaled
  fields back with `HSET`, including the in-effect value of each field
  deploy added, and then `HDEL`s those fields: the running group returns to
  its prior value and CONFIG_DB to the baseline, and an entry that was
  absent goes with its last field. `FLEX_COUNTER_TABLE` stays out of
  `REPLACE_TABLES`, so a strict target keeps every baseline group and
  field and only patches the owned fields in.
- Every plan ends with `config save -y`, so the on-disk config_db never
  lags the running state.
- **Target renderer** (`render_replace_config`): preserve by default.
  Every table outside `REPLACE_TABLES` is copied verbatim from the
  baseline, which keeps `DEVICE_METADATA`, `MGMT_*`, AAA, `FEATURE` and
  breakout intact. The listed tables are rebuilt from the desired state,
  and the owned PORT fields are patched in place. A bundle member's MTU
  is patched only if the baseline does not already have it in its bundle,
  as the merge plan sets it only before joining. A desired port missing
  from the baseline's PORT table raises.
- A config_db cannot be generated from scratch without cutting off
  management access. That is why the baseline exists at all.
- **Reload:** copy the document to `/etc/sonic/config_db.json`, then
  `config reload -y`. Used only by the strict fallback and the strict
  teardown heal.

```python {.illustrative caption="fabricgym/sonic/state.py"}
REPLACE_TABLES = frozenset(
    {
        "VLAN",
        "VLAN_MEMBER",
        "VLAN_INTERFACE",
        "INTERFACE",
        "BUFFER_POOL",
        "BUFFER_PROFILE",
        "BUFFER_PG",
        "BUFFER_QUEUE",
        "QUEUE",
        "WRED_PROFILE",
        "SCHEDULER",
        "PORT_QOS_MAP",
    }
)
```

Extending the model to a new table means adding it here deliberately.

### Linux {#linux-applier}

- Discovery and the snapshot come from `ip -j link`, `ip -j -4 addr` and
  `bridge -j vlan`.
- Converge uses idempotent `ip` and `bridge` commands against a
  `vlan_filtering` bridge `br-dcb`, with SVIs as `br-dcb.<vid>` and no
  save step.
- QoS raises. `render_replace_config` raises: Linux has no whole-file
  configuration.
- Strict on Linux is therefore forced convergence over the declared
  scope, verified against discovered state.
- `counters_present` is always true.

## The readiness gate {#readiness-gate}

`config reload` restarts the switch's forwarding services, disrupts the
data plane for minutes and clears counters. `await_node_ready`
(`fabricgym/_infrastructure/fabric/readiness.py`) is outcome-based, not
a fixed sleep. It probes first and sleeps after, every 10 s up to a
900 s timeout, until:

- every desired interface with `admin_up` reports oper-up, and
- `COUNTERS_DB`'s port-name map has an entry for every owned port. It
  checks **presence, not advancement**: counters do not tick without
  traffic.

Probe errors are swallowed and retried, since SSH bounces mid-reload. A
timeout raises `NodeNotReady`. The elapsed recovery time is logged, so
per-site recovery is measured, not folklore. The gate runs only after a
reload.

## Teardown {#teardown}

`_platform_destroy` undoes the journal in reverse, restoring `before` on
modifies and deleting what deploy created. A node deploy never touched
has nothing to undo and tears down with no disruption. After the undo:

- **Strict SONiC:** attest the live configuration against the stashed
  pre-deploy *capture*, not the frozen render baseline. On a mismatch,
  log the diff, reload the capture and wait on the readiness gate. The
  reload is the heal path, not the mechanism.
- **Permissive, and Linux under either policy:** a scoped round-trip
  check of the post-teardown snapshot against the capture. Owned keys
  must match exactly: a mismatch means the journal was wrong. Unowned
  differences are informational, since other users may have changed
  shared configuration meanwhile.

Teardown runs in reverse applied order: the VLAN's MACs flushed, VLAN
membership off, our members out of the bundle, moved and foreign members
back, the bundle deleted if core created it (its owned fields restored if
reused), then IPs and router interfaces restored.

Teardown is best-effort per node, and fails loudly at the end.

- A failure on one node never blocks the rest: that node's remaining
  steps (including its `config save`) are skipped and the other nodes are
  still torn down.
- Node failures (an undo batch that fails, or a teardown that cannot be
  planned) and round-trip failures, including a verify or heal step that
  throws, accumulate across all nodes and are raised once at the end,
  naming each node and its error. `cleanup fabric` then exits non-zero and
  the deployed record is not marked destroyed, so cleanup can be rerun
  once the equipment is fixed. A rerun is safe: every undo is guarded or
  idempotent, so already-restored config is skipped.
- A node absent from `convergence_policies` predates the feature and is
  skipped with a warning.
- A stash written with the older `deploy_modes: merge|replace` key is
  read as `permissive` / `strict`.

## The deploy stash {#deploy-stash}

Everything deploy decided lives under `platform_stash.physical` in the
deployed topology.

| Key | Contents | Filtered to |
|---|---|---|
| `convergence_policies` | Policy per node | Every desired-state node |
| `config_baselines` | Pre-deploy capture, the teardown restore point | Nodes actually written |
| `applied_ops` | Journaled ops, `before` included | Nodes actually written |
| `deploy_baselines` | Frozen render anchor | Every SONiC node |
| `rendered_targets` | `baseline ⊕ spec` | Every SONiC node |
| `attestations` | Final `AttestationResult` per node | Nodes that reached attestation |
| `desired_states` | The `NodeDesiredState` used | Every desired-state node |

The filtering is load-bearing:

- `config_baselines` drives the CLI's stale-deploy guard: a deploy
  record that is not destroyed and has captured baselines refuses a new
  deploy unless `--force`. Keeping it to touched nodes is what lets an
  idempotent re-deploy through.
- `convergence_policies` is *not* filtered, so teardown can tell "never
  part of this feature" (absent: loud skip) from "untouched" (present,
  no ops: silent skip).
- `deploy_baselines` is not filtered either. The anchor must survive a
  no-op re-deploy or the freeze thaws.

## Drift {#drift-check}

`fabric drift --desired` calls `DriftChecker.verify_desired`: it
rebuilds the desired states, discovers the owned scope and reports every
absent or differing owned object, writing nothing. `--deployed` adds
`verify_attestation`: for strict SONiC nodes it renders the target again
from the named deploy's `deploy_baselines` and runs the same
`attest_full` deploy uses, so drift and deploy cannot disagree.

## Settings outside the model {#settings-outside-the-model}

When a setting that matters falls outside the ownership set, the
supported answer is to **put it in the baseline and run strict**. Strict
attests the whole file, so an unmodelled setting in a supplied or
re-blessed baseline is enforced by the fallback reload, though the
planner cannot converge it incrementally.

- A setting that recurs across users graduates into the modelled
  vocabulary. The vocabulary grows by maintainer decision, not by
  per-user YAML.
- Permissive cannot enforce an unmodelled setting at all. A shared
  switch that needs one has no automated answer.

## Invariants {#invariants}

- One desired-state model answers "what does this topology imply" for
  deploy, drift and teardown.
- The diff never plans a change to an object outside the ownership set.
- Permissive never reloads a switch.
- Every overwrite records its `before` value, and that journal reaches
  disk even when deploy fails part-way.
- A strict baseline changes only by `--rebless-baseline`.
- The restore point is always the live capture, never a supplied file.

## Decisions {#decisions}

### 1. One desired-state model, one applier per NOS {#d-one-model}

Rejected:

- **Parallel render paths per mode.** Two divergent answers to "what
  does this topology imply".
- **Full configuration as the common language, with config-level
  diffing.** config_db deltas do not reliably apply at runtime on older
  SONiC, and Linux has no full-config equivalent.

### 2. Ownership-scoped diff, not whole-switch {#d-ownership-scoped}

A whole-switch diff would plan the removal of other users' ports, VLANs
and QoS.

### 3. One workflow, two knobs {#d-one-workflow}

This replaced a `deploy_mode: replace | merge` pair of push algorithms.

- The two modes differed less than their names claimed: both depended on
  the existing switch configuration, because "replace" preserved the
  baseline's system tables.
- Users trust verification evidence, not the push mechanism. So the
  workflow always converges incrementally and lets attestation decide
  whether a reload is needed.

### 4. The spec is unconditional over the owned scope {#d-unconditional}

The conflict gate (abort unless `--force`) was removed. By construction
the owned set is exactly what the user's spec claims. Overwrites are
journaled, logged and restored on teardown.

### 5. Permissive never reloads, without exception {#d-permissive-never-reloads}

Reloading a switch whose remainder has been declared unknown contradicts
that declaration. A loud failure is the only honest outcome.

For `initial_config:` under permissive, two alternatives were cut:

- **A build-time error.** It punishes a natural combination of knobs.
- **A one-time initialisation reload.** It breaks permissive's promise
  of no disruption.

What survived: warn and confirm, record the file as the baseline, never
reload. The recorded baseline pays off if the node later flips to
strict.

### 6. No `owns:` raw-key escape hatch {#d-no-owns}

Strict plus a baseline already enforces unmodelled settings. A hatch
would have bought convergence without a reload for edge cases, at the
price of a second ownership vocabulary.

### 7. No first-deploy triage {#d-no-triage}

Asking users to accept or reject piles of unknown settings is the
engagement burden this design exists to avoid. The permissive
information lines carry the same content passively.

### 8. `strict` and `permissive`, default `permissive` {#d-naming}

The knob selects contract scope, not an algorithm. Reusing `replace` and
`merge` would misdescribe strict, which converges incrementally when it
can. The default keeps every existing site on its old semantics.

### 9. Readiness is outcome-based {#d-readiness}

The gate checks for counter-entry presence and imposes no hard-coded
duration. The one long recovery observed was a single unattributed
sample, so it is not treated as a property of SONiC.

### 10. Strict baselines are frozen; re-blessing is explicit {#d-frozen-baselines}

A legitimate external change, such as an AAA update or a breakout
change, fails strict attestation by design. Absorbing it is a human
decision.

### 11. Always capture, even with `initial_config:` {#d-always-capture}

The capture is the teardown restore point; the supplied file is only the
deploy baseline. A supplied-baseline deploy therefore reaches a reload
through the ordinary fallback, not a special reload-first branch.

### 12. SSH transport only {#d-ssh-only}

gNMI stays telemetry-only. SONiC's `config apply-patch` is not used
because older target builds predate it. Revisit when the oldest
supported build has it.

## Known limitations {#known-limitations}

- **The strict fallback is disruptive:** `config reload`, cleared
  counters, minutes of recovery. The CLI names every strict SONiC node
  before deploying, and the triggering diff is logged before the reload
  erases it.
- **Global QoS tables are switch-wide.** A permissive deploy with a QoS
  profile overwrites `BUFFER_POOL` and the other global buffer state on
  a shared switch. The change is journaled and restored on teardown, but
  other tenants' ports see it while deployed. Agree it out of band.
- **Some config_db writes take effect only after a service restart.**
  The QoS recipe covers the known cases. A table that silently does not
  apply shows up as a non-empty attestation: strict heals it, permissive
  fails loudly. A silent hazard becomes a detected one, but runtime
  application is still not universal.
- **`REPLACE_TABLES` and `VOLATILE_TABLES` are maintained lists.** A new
  modelled table means updating them on purpose.
- **Linux strict does not clean up.** It uses the same scoped discovery
  as permissive and plans no delete op (only SONiC does), so stray VLAN
  memberships or addresses on a bound NIC that FabricGym did not declare
  are neither detected nor removed. Acceptable for self-provisioned containerlab
  nodes; less-controlled hosts would need a wider ownership scope and a
  delete op.
- **Drift resolves a bundle's name against live state.** A post-deploy
  move of our members into a different bundle is therefore not reported
  as a rename.
- **A bundle MTU change on a strict node reloads once.** Strict renders its
  target from the frozen pre-deploy anchor, which never holds a bundle core
  created in an earlier deploy, so the target sets the members' `PORT|<port>|mtu`
  to the bundle's while live keeps the old value. Pass-1 and post-apply
  attestation report that diff and trigger one fallback `config reload`; the
  node then converges, and later deploys and strict drift are clean. Avoiding
  it would make strict's target depend on live state.
- **Permissive teardown no longer checks bundle members' `PORT` mtu.** Those
  rows are not owned, so the round-trip check reports a difference there as
  info only.
- **Bundles cover SONiC switch-to-switch VLAN links only.** Not routed
  links, host links, Linux switch nodes or containerlab. Build refuses
  them.
- **A changed bound field invalidates old pairs.** See
  [stale pairs](addressing.md#stale-pairs).
- **Hardware validation is incomplete.** The permissive round trip on a
  shared leaf, and the strict first deploy with `initial_config:`
  (fallback reload, `--rebless-baseline`, strict teardown), are covered
  by unit and containerlab tests only. The SONiC `config reload` path
  cannot run in a virtual lab.
- **Not built:** adapters for other switch operating systems (the
  `NOSAdapter` seam supports them); gNMI configuration push; QoS
  vocabularies beyond `roce-lossless`; port speed in the desired state;
  a verbatim-config push for physical nodes.

### Review findings {#review-findings}

Minor defects known in the shipped path, by theme. Read the relevant one
before changing that code.

- **The restore point is recorded after the write.** A node's capture
  and journal enter the stash only once its push returns, and the
  partial-failure handler catches `Exception` only. A crash mid-write,
  or Ctrl-C during a long readiness wait, can lose that node's journal.
- **Permissive nodes are not attested in pass 1.** Drift in a permissive
  node's owned config_db that scoped discovery cannot see rides through
  the zero-write short-circuit unattested.
- **The strict teardown heal is weaker than deploy's fallback.** It
  waits on readiness but does not attest again, and it waits on the
  *desired* state's admin-up ports after reloading the *capture*, so a
  capture with an owned port admin-down stalls for the full timeout.
- **The journal is in diff order, not application order.** The planner
  re-sorts by table. Both teardowns reverse it safely today, but nothing
  pins that.
- **`--rebless-baseline` re-captures every SONiC node's anchor,**
  permissive included, though only strict nodes use it for attestation.
- **Unparseable device output reads as a state, not an error.** Linux
  JSON that fails to parse reads as "everything absent"; unparseable
  counter output reads as "not ready" and stalls the readiness poll; the
  readiness gate's blanket retry also hides a genuine bug for the full
  timeout. SONiC discovery reports only the first IPv4 on a port, so a
  stray extra address can mask a desired one.
- **The desired-state model under-validates.** Nothing ties an
  interface's `ip` to its `prefix_len` (a half-specified address is a
  silent no-op), and a peer missing from the bound is treated as
  fabric-facing.
- **`initial_config:` has rough edges.** A missing or malformed file
  surfaces as a traceback; the stored absolute path makes a bound file
  machine-specific; on a node that is not SONiC the field is inert.
- **`fabric drift --desired` runs before the identity check,** so it can
  report drift against a switch that may be misidentified.
- **`--force` covers several escalations at once:** L3 drift on adopt
  platforms, the stale-deploy refusal, and a recorded-hostname mismatch.
  An operator who wants one gets all three.
- **Dormant:** a `source: none` platform with Linux hosts would push a
  default-route delete and then fail on an add with no gateway. No
  shipped profile or platform reaches it.

## Key files {#key-files}

| Path under `fabricgym/` | Holds |
|---|---|
| `_domain/fabric/desired.py` | The model: `NodeDesiredState`, `LiveNodeState`, `MergeOp` |
| `_infrastructure/fabric/desired_state.py` | `build_desired_states` |
| `_infrastructure/fabric/state_diff.py` | `compute_state_diff` |
| `_infrastructure/fabric/attestation.py` | `attest_full`, `VOLATILE_TABLES`, `linux_scoped_diff` |
| `sonic/attest.py` | `attest_owned`, `scoped_configdb_diff`, `PORT_OWNED_FIELDS` |
| `_infrastructure/fabric/readiness.py` | `await_node_ready` |
| `_infrastructure/fabric/physical_deployer.py` | Deploy, the stash, teardown |
| `sonic/state.py`, `sonic/qos.py`, `_infrastructure/fabric/nos/linux.py` | The appliers |
| `_infrastructure/fabric/drift_checker.py` | `verify_desired`, `verify_attestation` |

Tests that pin the behaviour, under
`tests/unit/infrastructure/fabric/`: `test_desired_state.py`,
`test_state_diff.py`, `test_attestation.py`, `test_readiness.py`,
`test_physical_deploy_modes.py`, `test_deploy_short_circuit.py`,
`test_physical_replace_destroy.py`, `test_sonic_state.py`,
`test_sonic_replace.py`, `test_sonic_merge_plan.py`, `test_sonic_qos.py`,
`test_linux_state.py` and `test_drift_desired.py`. The CLI guards are in
`tests/unit/cli/test_fabric_deploy_guards.py`, and
`tests/clab/test_desired_state_linux.py` runs the Linux round trip
against containers.
