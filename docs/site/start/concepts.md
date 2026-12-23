---
nav-order: 2
---
# Core Concepts

FabricGym's words build on each other. You build a fabric somewhere, run
workloads over it, and read the runs back in reports. A methodology plans
many runs, and an experiment applies a methodology to a target. This page
introduces each word in that order, then the files that carry a fabric
from idea to cleanup.

## The words

### Fabrics, sites and targets

A **fabric** is what to build: the network's topology, the role of each
node (spine, leaf, host) and how it is addressed. You describe it in a
fabric spec, which names no site, so the same fabric can be built anywhere.

A **site** is where a fabric is built: containerlab on your machine, or a
lab of real switches, with the credentials and wiring needed to reach them.
You describe it in a site file. Containerlab needs none of your own: the
built-in `local` site covers it.

A **target** is a fabric deployed onto a site, ready to carry traffic.
Commands name a target with a label that joins the two, `my-fabric@my-lab`.
A fabric deployed on the local site is named by the fabric alone,
`my-clos`.

### Workloads, runs and reports

A **workload** is the traffic or job sent over a target, such as iperf3
flows or a training job. Workloads are plugins, so a package can add its
own.

A **run** is one execution of a workload on a target. `fabricgym run
<workload>` makes one and stores it in a directory of its own under
`results/runs/`. A run carries **tags**, name and value labels you add with
`--tags`, which are how runs are found again and gathered together.

A **report** is a rendering over a set of runs: the tables and charts drawn
from their results.

### Methodologies, steps and slots

One run rarely answers a question. Measuring how a fabric rides out a link
failure means failing each leaf-spine link in turn, one run per link, with
the fabric checked between runs.

A **methodology** describes a set of runs like that once, as code, so anyone
can reuse it: its parameters, a plan that says which runs to make, the checks made
before and after each run, and optionally a report over the runs. Core
ships `fabricgym.link_failure`, plugins add more, and
`fabricgym methodology list` shows the ones installed.

A **step** is one run the plan calls for: for link failure, the run that
fails one particular link.

A **slot** is the place a step's run fills. Link failure has one slot per
link. A slot has a policy:

- **pick** takes one run, the newest finished one, so rerunning a step
  replaces a suspect result without deleting it. Link failure's slots are
  pick slots.
- **combine** takes every finished run, such as five baseline repeats that
  a report reads together for their spread.

### Experiments

An **experiment** is one named application of a methodology to a target:
failing every link of your Clos in October 2026 could be the experiment
`clos-2026-10`. `fabricgym experiment create` writes its
**experiment record**, `experiments/<name>/experiment.yaml`, which holds the
methodology, the name, the target and the parameters, and validates it.
`fabricgym experiment run` makes the runs that are still missing; run it
again and it continues where it stopped.

Every run an experiment makes is tagged with the experiment's name. That
tag is how a viewer finds the runs again, puts each in its slot and,
once every planned slot is filled, opens the methodology's report.

```mermaid
flowchart LR
  F[Fabric] --> T[Target]
  S[Site] --> T
  E[Experiment] -- applies --> M[Methodology]
  E -- runs on --> T
  M -- plan --> ST[Steps]
  ST -- each makes a --> R[Run]
  W[Workload] -- executed by --> R
  R -- fills --> SL[Slot]
  SL -- chosen runs --> RP[Report]
```

A few rules hold between them:

- An experiment applies exactly one methodology. A methodology can have
  any number of experiments.
- The record can be edited until the first run, which freezes it. A
  changed experiment takes a new name.
- A run belongs to at most one experiment and fills at most one slot. A run
  you start by hand belongs to none, unless you tag it to join one.
- An experiment's start and status are worked out from its runs, and
  nothing stores them. It has no end date: running it again continues it.
- Name an experiment for what sets it apart from the methodology's other
  experiments, such as the fabric and the month.

[Experiments](../guides/experiments.md) walks through creating, running and
resuming one.

## The files

Five files carry a fabric from idea to cleanup. You write the first
two; FabricGym writes the rest.

| File | You get it from | Lives in | What it is |
|---|---|---|---|
| Fabric spec | `fabric init`, `fabric import`, or by hand | `fabric/specs/` | **What** to build: shape, size, per-role NOS and routing. Portable: no site details. |
| Site file | `fabric init --site`, or by hand | `fabric/sites/` | **Where** it lands: platform, inventory, credentials, convergence policy. |
| Discovered site data | `fabric discover` (physical sites only) | `fabric/sites/<site>.discovered.yaml` | The probed cable plant, committed so builds stay offline. |
| Bound topology | `fabric build` | `fabric/bound/` | The fully resolved topology: every node, link, address and profile. |
| Deployed topology | `fabric deploy`, or `run` on containerlab | `fabric/deployed/` | What was realized: state, the pre-deploy configuration captures that teardown restores, rendered targets, attestation results and measured bandwidth. |

### Fabric specs: what

A fabric spec is one YAML file describing shape and roles. A minimal Clos
is a handful of lines:

```yaml {caption="fabric/specs/my-clos.yaml"}
fabric: my-clos
topology: clos                    # clos | flat | point_to_point | rail_optimized | explicit
size: { spines: 2, leaves: 2, hosts_per_leaf: 2 }
roles:
  spine: { nos: sonic, routing: frr-bgp }
  leaf:  { nos: sonic, routing: frr-bgp }
  host:  { nos: linux }
```

Configuration cascades from `defaults:` to `roles:` to `nodes:`, the last
holding per-node overrides keyed by node name. Addressing is allocated
automatically unless you pin it. The spec deliberately holds no hostnames,
credentials or platform details: those are the site's job, which is what
makes one spec deployable anywhere. Every field is in the
[Fabric Spec](../config/fabric.md) reference.

### Site files: where

A site file says where a fabric is built:

- `where:` is `containerlab`, `physical`, `physical-l2` (L2-only devices
  such as traffic-generator chassis), `nic-host` (the NICs of one Linux
  host) or a platform a plugin installs.
- `inventory:` says which real host each fabric node lands on, the cable
  plant, credentials and an optional emulator chassis.
- `convergence:` is `permissive` (the default) or `strict`, per site or
  per node, with an optional per-node `initial_config:` baseline file.
- Addressing realization (`allocate`, `adopt` or `none`) and gNMI wiring.

For containerlab you usually need no site file at all: `--site` defaults to
the built-in `local` site. Every field is in the
[Site File](../config/site.md) reference.

### Profiles, platforms and templates

Three shipped catalogs keep specs short. **Templates** are topology shapes
(`clos`, `flat` and the rest). **Profiles** are per-device NOS and
configuration definitions, picked from a role's `nos` and `routing` or
named with `profile:`. **Platforms** are the ways a fabric can be deployed
(containerlab, physical, nic-host, and any a plugin installs). List them at
any time:

```bash
bin/fabricgym fabric list templates
```

`fabric list` also takes `profiles`, `platforms`, `presets` and `sites`.

### Labels and file layout

Most fabric commands take a path or a bare **label**:
`fabric build my-clos` resolves to `fabric/specs/my-clos.yaml`, and
`run traffic --topology my-clos` resolves against `fabric/bound/`. A
topology built for a site other than the default is named
`<fabric>@<site>.yaml`, and its label, `my-fabric@my-lab`, is how commands
name the target.

To keep fabric definitions outside the workspace, such as private lab
configurations or a team's shared specs, list their roots under `lab_dirs`
in the workspace's `config/labs.yaml` (not committed; `setup` creates it
empty, and `config/labs.yaml.example` shows its shape). Each root has its
own `fabric/` tree. A command reads one lab plus the shipped library and
writes beside its input; `init` and `import` take `--lab-dir` when several
labs are listed. See [Configuration](../guides/configuration.md#labs).

### Runs and results

A run deploys if it must, runs a workload for each repetition, collects
telemetry and writes everything to `results/runs/<run_id>/`: the
manifest, the measured results, telemetry and artifacts. See [Running Workloads](../guides/running-workloads.md) and
[Working with Results](../guides/results.md).
