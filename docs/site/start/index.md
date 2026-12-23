---
nav-order: 1
---
# Getting Started

FabricGym is a testing and telemetry harness for data center network
fabrics. You describe a fabric, deploy it on containers or real switches,
run workloads against it, collect telemetry while they run, and generate
reports you can compare across runs. It measures what traffic delivers across the fabric,
such as per-flow and aggregate bandwidth and how flows share links,
rather than packets per second.

## The mental model

FabricGym separates **what** you build from **where** it lands, and it
manages the whole lifecycle of both. In the diagram, each box is a file
FabricGym reads or writes, and each arrow is the command that takes you
from one to the next.

```mermaid
flowchart LR
  site["Site file<br>where it lands"] --- join@{ shape: sm-circ }
  spec["Fabric spec<br>what to build"] --- join
  join -->|fabric build| bound["Bound topology<br>every node, link<br>and address"]
  bound -->|fabric deploy| deployed["Deployed topology<br>what was applied"]
  deployed -->|"run #lt;workload#gt;"| results["Run results<br>results/runs/#lt;run_id#gt;/"]
  deployed -->|fabric cleanup| clean["The lab as<br>deploy found it"]
  bound -. "run, on containerlab:<br>deploys for you" .-> results
```

- **`fabric build`** pairs the two specs into a bound topology. It is
  offline: it needs no access to the lab.
- **`fabric deploy`** pushes the configuration and records what it applied.
  On containerlab you rarely call it yourself: `run` deploys a bound
  topology for you, the dashed arrow, and can tear it down after.
- **`run`** drives a workload over the deployed fabric and writes the
  traffic results, telemetry and artifacts into a run directory.
- **`fabric cleanup`** undoes what deploy applied.

The same fabric spec, say "a 2-spine, 2-leaf Clos running BGP", can be
paired with different sites: containerlab containers on a laptop, real
switches in a lab, or a many-NIC host. Results from all of them share one
schema and one reporting pipeline.

A single run is the combination of a bound topology and the flags you pass
to `run`: the workload, message sizes, repetitions and tags. A procedure of
many runs, such as a sweep with a report at the end, is a methodology. An
[experiment](../guides/experiments.md) applies one to a fabric: you create
it once, then run it until it is complete.

## Where to go next

- [Install and First Run](install.md): install FabricGym and run the smoke test.
- [Core Concepts](concepts.md): the words FabricGym uses, from fabric to
  experiment, and the files it reads and writes.
- [Guides](../guides/index.md): the fabric lifecycle, running workloads,
  impairing a run, results and experiments, and extending FabricGym with
  plugins.
- [API Reference](../reference/index.md): every public Python name, generated
  from the code.
