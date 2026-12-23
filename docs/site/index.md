---
title: FabricGym
---
# FabricGym

Benchmark data center fabrics with repeatable, reported runs.

FabricGym describes a fabric, deploys it on containers or real switches,
runs workloads against it, collects telemetry while they run, and reports
on the results so runs can be compared. The documentation is in these
sections:

[Getting Started](./start/index.md)
: New to FabricGym? Start here. The mental model, installing it and making
  a first run, and the core concepts and files.

[Guides](./guides/index.md)
: Step-by-step walkthroughs, one per task: building and deploying a
  fabric, running workloads, impairing a run, working with results,
  experiments, telemetry, configuration and troubleshooting. Each one
  follows a task from start to finish with the commands to run. Read the
  one for what you want to do next.

[Plugin Seams](./seams/index.md)
: For plugin authors. Each extension point FabricGym offers: what a
  plugin implements for it, what core calls and when, a worked plugin with
  its test, and what this build has installed.

[API Reference](./reference/index.md)
: Every public Python name, by namespace, generated from the code. For
  embedding FabricGym or writing a plugin.

[Command Line](./cli/index.md)
: Every `fabricgym` command and option, generated from the CLI.

[Configuration and Files](./config/index.md)
: Every field of the files FabricGym reads: fabric specs and site files,
  profiles, the settings file, impairment files and experiment records.

[Plugins in This Build](./plugins/index.md)
: The plugin packages installed where this site was built, each with a
  catalog of what it adds.

[Contributing](./contributing/index.md)
: For working on FabricGym itself. Development setup, the architecture,
  how a run works, the public API and versioning rules, testing, and the
  design of each subsystem: its invariants, the decisions behind it and
  its known limitations.
