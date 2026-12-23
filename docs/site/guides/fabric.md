---
nav-order: 1
---
# The Fabric Lifecycle

A fabric goes from idea to torn-down lab in a fixed order: author the spec,
discover the cable plant (physical sites only), build, deploy, verify, and
tear down. This page walks each step, then the two common paths end to end.
The files each step reads and writes are in [Core Concepts](../start/concepts.md).

## Author

Start a fabric from a scaffold, or from a containerlab file you already
have:

- `bin/fabricgym fabric init my-clos` scaffolds a fabric spec at
  `fabric/specs/my-clos.yaml`: a Clos on containerlab whose switches run
  Linux, so it needs no image beyond those containerlab pulls. Set
  `nos: sonic` in its `roles:` for SONiC switches, after loading SONiC's
  image ([SONiC on containerlab](#sonic-images)).
- `bin/fabricgym fabric init my-lab --site` scaffolds a site file at
  `fabric/sites/my-lab.yaml`. Add `--where` (a platform) and `--endpoints`
  (`linux-host`, `nic-host` or a chassis kind) to scaffold the site for a
  given shape: a chassis kind writes an `inventory.chassis` skeleton to fill
  in, and `nic-host` writes an empty `ssh_host`.
- `bin/fabricgym fabric import clab.yml --name mine` converts an existing
  containerlab file into a spec.

[`fabric init`](../cli/fabric.md#fabric-init) takes `--topology`, `--size`
(only the parameters you want to change, such as `spines=4`) and `--where`
(`containerlab`, `physical`, `physical-l2`, `nic-host`, or any other
platform installed, as `fabric list platforms` shows) to scaffold
something other than the default containerlab Clos. Parameter names vary
by template; `fabric list templates` shows them. The default scaffold builds
offline and deploys as it stands. A physical scaffold leaves the switches'
NOS to the platform (SONiC on the shipped ones) and carries a commented
inventory skeleton to fill in.

[`fabric import`](../cli/fabric.md#fabric-import) also reads a deployed
lab's `topology-data.json`, and `--emit-site` writes a matching containerlab
site beside the spec. Anything it cannot carry over, such as sidecar nodes or
non-fabric links, is listed as skipped rather than dropped silently.

A site file can also carry a `plugins:` mapping of per-plugin settings, keyed
by the plugin's short name, for example an `acme:` entry naming a config
file. Relative paths in it resolve against the site file's directory. Deploy
copies the block into the deployed topology, so change it, rebuild and
redeploy for a methodology to see the change.

A spec can set how often its switches refresh their hardware counters with a
`counter_poll:` block of `port_ms`, `queue_watermark_ms` and `pg_watermark_ms`,
each an interval in milliseconds. List at least one; a group you leave out
keeps the device's own interval. The block cascades field-wise through
`defaults:`, `roles:` and `nodes:`, so a node can refine one group and inherit
the rest. It applies to switch roles only: `roles.host` and host nodes refuse
it, and a `defaults:` block reaches the switches alone. The device's driver must
support counter polling and accept each interval, or `fabric build` refuses the
fabric, naming the node, the group and the range the driver accepts.

SONiC switches support it: `port_ms` from 100 to 30000, `queue_watermark_ms`
and `pg_watermark_ms` from 1000 to 60000. Deploy sets the intervals as runtime
state, its closing `config save` keeps them across a reboot, and `fabric
cleanup` puts back the intervals and on/off states the switch ran with before
deploy, in its saved config and in the running switch. Where the config named
no interval, deploy records the one the switch was running, and cleanup sets
that one again before taking the field out. If the switch showed no running
value for a group, cleanup takes the field out and logs a warning naming the
group: the switch keeps polling as deploy set it until a reload. A `config
reload` to an older saved config wipes the deployed intervals; redeploy to set
them again.

```yaml
roles:
  leaf:
    counter_poll: {port_ms: 1000}
nodes:
  leaf1:
    counter_poll: {queue_watermark_ms: 1000}
```

Lint authored files early and often:

- `bin/fabricgym fabric lint` checks every shipped and custom fabric file.
- `bin/fabricgym fabric lint --bound my-clos` checks a bound topology and
  every file it references.

[`fabric lint`](../cli/fabric.md#fabric-lint) fixes what it can fix
automatically, such as a missing modeline, in place. Pass `--no-fix` to
report those as warnings instead.

## Discover (physical sites only)

Before the first build against a physical site, probe the lab once to
record its cable plant (from LLDP) and each host's NIC layout:

```bash
bin/fabricgym fabric discover my-fabric --site my-lab --credentials lab-store
```

It writes `fabric/sites/my-lab.discovered.yaml`. Commit that file, so later
builds stay offline and reproducible. Run [`fabric discover`](../cli/fabric.md#fabric-discover)
again after re-cabling, with `--apply` to write the result (the first
discover writes without it). It refuses to apply a cable plant strictly
smaller than the recorded one unless you pass `--force`, which guards
against recording a half-up lab.

## Build

- `bin/fabricgym fabric build my-clos` pairs the spec with the built-in
  local site and writes `fabric/bound/my-clos.yaml`.
- `bin/fabricgym fabric build my-fabric --site my-lab` pairs it with a site
  of your own and writes `fabric/bound/my-fabric@my-lab.yaml`.

[`fabric build`](../cli/fabric.md#fabric-build) is pure resolution: no lab
access, nothing written but the bound file. The bound topology is the
complete picture of every node, link, address and profile, ready to deploy
or diff.

A site whose addressing is `source: adopt` leaves L3 empty at build time.
Fill it from the live devices afterwards:

```bash
bin/fabricgym fabric adopt -t my-fabric@my-lab --credentials lab-store --apply
```

## Deploy

```bash
bin/fabricgym fabric deploy -t my-fabric@my-lab -o my-fabric@my-lab
```

[`fabric deploy`](../cli/fabric.md#fabric-deploy) pushes everything the
fabric and site describe: interface attributes, L3, VLANs and SVIs, and
QoS. It writes a deployed topology recording what happened, here
`fabric/deployed/my-fabric@my-lab.yaml`. Both
`--topology` and `--output` are required. On containerlab you rarely call
it yourself: [`run`](running-workloads.md) deploys a bound topology for you.

### One workflow, every node

Deploy converges the objects the model declares, reads the live
configuration back off the box, and **attests** it against what it meant to
end up with:

1. **Converge.** The spec is unconditional: an object FabricGym declares is
   written even if the switch already held a different value there. No
   `--force` is needed, and nothing is lost: each overwritten value is
   journaled in the deployed topology and put back on teardown.
2. **Render the target.** The target is the frozen baseline plus the spec.
   The baseline is the switch's own configuration captured at the *first*
   deploy, or the file named in the site's `initial_config:`. It is frozen
   from then on, so every later deploy renders against the same anchor.
3. **Export and attest.** The live configuration is read back and diffed
   against the rendered target. What that diff may cover is the one setting
   you choose, `convergence:`.

### Convergence policy

`convergence:` is set per site and can be overridden per node in the
[Site File](../config/site.md):

| Policy | For | Attestation covers | On failure |
|---|---|---|---|
| `permissive` (default) | Shared switches | Only the declared objects. The rest of the switch is reported for information and never touched. | Fails loudly. **Never reloads.** |
| `strict` | Dedicated switches | The whole configuration file: any deviation from baseline plus spec counts. | Falls back to a `config reload` of the rendered target, then attests again. Disruptive, so deploy names every strict node up front. |

On Linux nodes both policies behave the same: forced convergence over the
declared objects, verified against discovered state.

The deployed topology keeps the evidence: the frozen baselines, the rendered
targets, each node's attestation and the policy in effect. Teardown and
`fabric drift --deployed` reason from the same anchors deploy used.

### Parallel links in a flat VLAN

In a flat L2 fabric (one `l2:` VLAN), two links between the same pair of
switches would form a broadcast loop, and FabricGym runs no spanning tree.
Deploy therefore bundles them into one LACP PortChannel on both switches,
named `PortChannel<N>` after the lowest member port, with no setting in the
spec. A bundle that already holds your ports is reused under its own name.
FabricGym sets only its MTU and admin state; `min_links`, `fast_rate` and
the rest stay as they were. A bundle FabricGym created is removed on
teardown.

After every switch is configured, deploy waits (60 s by default) for LACP to
bring each bundle up with all members selected, and fails if it does not.
Bundles are supported only between SONiC switches on a physical site.
`fabric build` refuses parallel VLAN links on other node kinds, on
containerlab, when the far end does not join the same links to the VLAN, or
when the switch has no `mtu` (SONiC joins a port to a bundle only when their
MTUs match).
Routed links and host links are not bundled.

### Settings FabricGym does not model

The set of things deploy can converge (interfaces, VLANs and SVIs, QoS
profiles) is deliberately finite. If you need a setting outside it, **put it
in the baseline and run strict.** Strict attests the whole file, so a
setting present in a supplied `initial_config:` (or in a re-blessed captured
baseline) is guaranteed by the fallback reload even though deploy cannot
converge it step by step. Permissive cannot enforce settings it does not
model, by definition; on a shared switch you do not own, there is no
automated answer.

### Guard rails

Stale-deploy refusal
: Deploying over an earlier deploy that was never torn down is refused
  unless you pass `--force`. Tear down first (`fabric cleanup`) in the
  normal case.

Drift gate
: Deploy first checks the live lab against the bound topology and stops on
  a mismatch.

`--rebless-baseline`
: Strict nodes only. After a *deliberate* out-of-band change to a strict
  switch, this captures its current configuration as the new frozen
  baseline instead of failing attestation against the old one. Without it,
  the change reads as drift.

`initial_config:`
: Applies on the first deploy only. On a permissive node it is almost always
  a mistake, since permissive would record the switch's own configuration
  anyway, so deploy warns and asks for confirmation.

`--force` is only about proceeding past drift on the source: adopting
platforms whose live L3 differs from the bound topology, bypassing the
stale-deploy refusal, and accepting a node whose reported hostname no longer
matches the one recorded at the last deploy (checked again at cleanup). It
has nothing to do with overwriting switch configuration, which deploy always
does.

## Verify

- `bin/fabricgym fabric drift -t my-fabric@my-lab` checks hostnames, LLDP
  and L3 against the bound topology, read-only.
- `bin/fabricgym fabric drift -t my-fabric@my-lab --desired` also checks
  interface, VLAN and QoS state.
- `bin/fabricgym fabric drift -t my-fabric@my-lab --desired --deployed my-fabric@my-lab`
  also attests the whole configuration file on strict nodes.
- `bin/fabricgym fabric precheck -t my-fabric@my-lab` checks the deployed
  topology's MTU and link speeds; add `--check-pfc` for PFC.
- `bin/fabricgym fabric adopt -t my-fabric@my-lab` probes L3 and BGP and
  shows the diff; `--apply` writes it back into the bound topology.

[`fabric drift`](../cli/fabric.md#fabric-drift) answers "does the lab
still match what I built?". Run it before you measure, or after
anyone else has touched the lab. [`fabric precheck`](../cli/fabric.md#fabric-precheck)
answers "is this deployment fit to measure?" and exits 1 when it finds
issues.

`--desired` adds a check of the interface, VLAN and QoS state, limited to the
objects FabricGym declares. `--deployed <label>` widens that check for strict
SONiC nodes: it takes the frozen anchors from the named deployed topology,
renders each node's whole-file target again, and diffs it against the live
configuration with the same renderer and differ deploy attests with, so
drift and deploy never disagree. It is read-only, and it needs `--desired`.

`--deployed` only supplies anchors to `--desired`. There is no mode that
checks the lab against the deployed record on its own: the bound topology
stays the one source of what the lab should be.

## Check a lab's setup

- `bin/fabricgym lab status --lab-dir my-lab` says where each fabric and
  site pair of the lab stands, and what to do next.
- `bin/fabricgym lab choices --lab-dir my-lab` lists the values a lab file
  field may take: platforms, NOS names and device kinds, chassis kinds,
  templates, workloads, lab types (each with what it creates, what you fill
  in and the installed workloads that fit it), and the files and credential
  entries a field may name.
- `bin/fabricgym lab init --type <lab type> --lab-dir my-lab` starts a lab of
  one lab type; see [Start a Lab Type](#lab-types).
- `bin/fabricgym lab remove <path> --lab-dir my-lab` deletes a spec or site
  file that `lab status` lists as in no pipeline.
- `bin/fabricgym run <workload> -t <deployed file> --tags smoke=true` is the
  smoke run `lab status` looks for; `lab status` prints it with the pair's
  file filled in.

`lab status` writes nothing. For each pair it reports the files the pair
needs (present, missing or broken, with the reason and the command that
creates a missing one), its steps (shape, first test, details, discover,
build, deploy and smoke) and the workloads that fit its endpoints. Each pair
names its lab type, and each step says in a sentence what it does on that
pair's platform. The first step that is not done is `next`; the ones after it
are `blocked` by it. A lab with no spec has no lab type yet: `lab status` says
so and gives the reason, and lists any spec or site in no pipeline, with why
when it knows (a containerlab lab needs no site file). Add `--json` for the
machine-readable form.

The smoke step is done when the newest run tagged `smoke=true` on the pair's
deployed file (on containerlab, its bound file or the deployed file made
from it) completed and put traffic on the fabric. A run belongs to the pair by the topology file it recorded, not
by the topology's name. A run is tied to the deploy it ran on: after the lab
is deployed again, the step is `next` again and `lab status` says the run
passed on an earlier deploy. What counts as traffic is the workload's own
check, else any bandwidth or byte count above zero in the run's metrics.

### Start a Lab Type {#lab-types}

`lab init --type` writes the spec of a lab that has none, and a site when its
lab type needs one. A lab type is a platform and the endpoints on it, and
`lab choices` lists those on offer, each with a title, a one-line blurb, the
files `lab init` creates and what you fill in afterwards. The values are:

- `containerlab+linux-host`: emulated switches and Linux hosts on this
  machine. It needs no site file, so `lab init` writes only the spec.
- `physical+linux-host`: routed switches you reach over the network, with
  Linux hosts.
- `physical-l2+linux-host`: the same with L2-only switches.
- `nic-host+nic-host`: one host whose NICs are cabled back to back.
- one `physical+<chassis>` and `physical-l2+<chassis>` type for each
  installed traffic-generator chassis kind (today `keysight-aresone`).

Every type but containerlab writes a spec and a site, and the two never
share a name: the spec is named for its shape, `clos-<type>` with the type's
`+` as `-` (`clos-physical-linux-host`), and the site for its place, the lab
directory's name. `--spec-name` and `--site-name` choose others. The two pair
in `lab status` as the lab's only unbuilt spec and site, and a bound file
built from them reads `<spec>@<site>`. `lab init` refuses, writing nothing,
when the type is not on offer, when `--site-name` is given for a type that
writes no site, when a name cannot name a spec or site (it has a `/`, `@` or
`.`, or starts with `-`), when the lab already has a spec, or while a spec or site is in no pipeline; `lab remove` clears such a
file first. Run `lab status` afterwards for what is left to fill in.

## Tear down

```bash
bin/fabricgym fabric cleanup -t my-fabric@my-lab
```

> [!NOTE]
> Without `--topology`, [`fabric cleanup`](../cli/fabric.md#fabric-cleanup)
> tears down every containerlab lab this installation deployed, and lists
> any other lab on the machine without touching it. `--plan` prints what it
> would do, as JSON, and does nothing. With `--topology`, a containerlab lab
> whose running containers belong to someone else (another user's lab under
> the same name) is refused, and `--force` does not change that.

Teardown closes the loop. It releases the lab, undoes what deploy applied,
and marks the deployed topology destroyed so the next deploy is not refused
as stale.

Undo works by **inverse operations**, replaying the journal deploy wrote, so
values FabricGym overwrote come back and a node deploy never touched is torn
down without disruption. On strict nodes, teardown then attests the round
trip against the configuration as deploy first found it, and reloads that
capture only if the inverse operations did not fully land. The reload is the
repair path, not the mechanism.

For everything else a run can leave behind, see
[Troubleshooting](troubleshooting.md#cleaning-up).

## The two paths, end to end

### Containerlab (virtual): the short path

`run` deploys, and can tear down when it finishes.

1. Build an example fabric:

   ```bash
   bin/fabricgym fabric build fabric/examples/containerlab-linux-bgp.yaml
   ```

2. Run a workload on it. `--destroy` tears the lab down afterwards.

   ```bash
   bin/fabricgym run traffic -t containerlab-linux-bgp --pattern ring --sizes 256,1024 -r 3 --destroy
   ```

Each containerlab link gets the smaller of its two nodes' `mtu` (from the
profile, or the fabric's `defaults:`/`roles:`/`nodes:`), so the shipped
Linux profiles run at 1500. Raise `mtu` on both ends for jumbo frames.

#### SONiC on containerlab {#sonic-images}

The SONiC examples (`containerlab-sonic-frr`, `containerlab-sonic-bgp-bird`),
and any spec that sets `nos: sonic` or leaves the switches to the shipped
containerlab platform's default, run SONiC's single-container virtual switch
image, `docker-sonic-vs`, tagged with the profile's `nos_version` (`202505`).
No registry publishes it, so load it from SONiC's build server once, on the
host that runs containerlab. Deploy checks for it before containerlab starts
and, when it is missing, stops with these steps for the node's version:

```bash
curl -L -o docker-sonic-vs.gz \
  'https://sonic-build.azurewebsites.net/api/sonic/artifacts?branchName=202505&platform=vs&target=target/docker-sonic-vs.gz'
docker load -i docker-sonic-vs.gz
docker tag docker-sonic-vs:latest docker-sonic-vs:202505
```

> [!NOTE]
> SONiC builds `docker-sonic-vs` for amd64 only. On an arm64 host, such as
> a Mac with Apple silicon, Docker can only run it under emulation, which
> is much slower. Run it on an amd64 host, or use Linux switches
> (`nos: linux`), whose images run natively on arm64.

`docker-sonic-vs` carries SONiC's dataplane only: it runs no gNMI server, so
its telemetry is the kernel's interface counters (the `netdev` source),
without PFC, queue or buffer counters. For full SONiC, gNMI included, use
the `sonic-vm` NOS: the `containerlab-sonic-vm-frr` example
runs each switch as a SONiC VM in a vrnetlab container, at about 4 GB of
RAM per switch. FabricGym waits for each VM to boot (a few minutes), clears
the VM's factory configuration, and configures it over SSH; gNMI
collection waits for the VM's gnmi service, which starts minutes later.

Pick the model by what you measure:

| Model | Use it for | Not for |
|---|---|---|
| `linux` | dataplane throughput on any host, arm64 included; interface counters from the kernel | PFC, queue and buffer counters; LLDP; SONiC behaviour |
| `sonic` (`docker-sonic-vs`) | dataplane throughput: a leaf-spine example carried about 3.8 Gbit/s host to host; interface counters from the kernel | gNMI and PFC or queue telemetry; LLDP, so `fabric discover` and LLDP drift checks (the image runs no lldpd) |
| `sonic-vm` (vrnetlab) | control plane, configuration, gNMI telemetry and LLDP (each VM is given its node name as hostname, so neighbors tell the switches apart) | throughput: TCP through the VMs reaches only a few Mbit/s |

The VM image, `vrnetlab/sonic_sonic-vs:202511`, is built locally with
[vrnetlab](https://github.com/srl-labs/vrnetlab) from SONiC's VM disk
image. Download the disk image:

```bash
curl -L -o sonic-vs.img.gz \
  'https://sonic-build.azurewebsites.net/api/sonic/artifacts?branchName=202511&platform=vs&target=target/sonic-vs.img.gz'
gunzip sonic-vs.img.gz
```

Then build the container image with vrnetlab's `sonic` directory, as its
README describes, and check that the result is tagged
`vrnetlab/sonic_sonic-vs:202511`, the profile's `nos_version`.

### Physical: the explicit path

Deploy once, run many times, and tear down when you are done.

1. Scaffold the fabric spec, then edit its topology, size and roles. Pass
   `--where physical`: the default containerlab scaffold sets Linux
   switches, which a physical site has no profile for.

   ```bash
   bin/fabricgym fabric init my-fabric --where physical
   ```

2. Scaffold the site file, then edit `where: physical`, the inventory and
   the credentials label, which names a
   [Credential Store](../config/credentials.md). Name the store in the
   site's top-level `credentials: lab-store`; then `credentials init`
   scaffolds that store with an empty entry for each login the site names:

   ```bash
   bin/fabricgym fabric init my-lab --site
   bin/fabricgym credentials init lab-store
   ```

3. Discover the cable plant:

   ```bash
   bin/fabricgym fabric discover my-fabric --site my-lab --credentials lab-store
   ```

4. Build:

   ```bash
   bin/fabricgym fabric build my-fabric --site my-lab
   ```

5. Deploy:

   ```bash
   bin/fabricgym fabric deploy -t my-fabric@my-lab -o my-fabric@my-lab
   ```

6. Run as many workloads as you need, tagging each run:

   ```bash
   bin/fabricgym run traffic -t my-fabric@my-lab --duration 30 --tags phase=baseline
   ```

   ```bash
   bin/fabricgym run traffic -t my-fabric@my-lab --pattern ring --sizes 256,1024 -r 5 --tags phase=baseline
   ```

7. Tear down:

   ```bash
   bin/fabricgym fabric cleanup -t my-fabric@my-lab
   ```

### One host, many NICs (`nic-host`)

The `nic-host` platform is one Linux host with several NICs, each NIC one
fabric host, cabled to whatever is under test (an emulator, a switch, or
each other). Whatever those NICs are cabled to is wired out of band:
FabricGym only addresses the NICs.

It follows the containerlab shape, with no inventory to discover, but the
host must be named. Set `ssh_host:` in the site file, or pass
`--ssh-host user@host` to `fabric deploy`, and to `run` when `run` deploys
a bound topology itself; the flag wins over the site's value, and with
neither, deploy refuses and says which to set:

```yaml {caption="fabric/sites/my-rig.yaml"}
site: my-rig
where: nic-host
ssh_host: user@rig-host
```

Deploy SSHes into the host, flushes each bound interface, adds the address
build gave it and brings it up; every NIC shares one subnet, from the
platform file's `addressing:`. An interface the bound leaves unaddressed is
left alone, with a warning. It records the host in the deployed topology, so
`fabric cleanup`, which flushes the interfaces again, needs no flag.

A platform for a particular rig is a copy of `fabric/platforms/nic-host.yaml`
under its own name, with `deployer: nic-host` kept. A plugin can ship such a
platform file through its [setup component](../seams/setup.md); a site then
names it in `where:` once the plugin is installed.

`fabric/examples/` holds complete fabric and site pairs to copy, for
containerlab (Linux, SONiC, NX-OS), physical SONiC and `nic-host`; its README
lists them.
