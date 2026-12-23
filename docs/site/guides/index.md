---
nav-order: 2
---
# Guides

A guide is a walkthrough of one task, from start to finish, with the
commands to run and what to expect from each. Where the reference sections
list every command and field, a guide shows which ones a task needs and in
what order. If you are new, start with
[Getting Started](../start/index.md) for the mental model and a first run.

[The Fabric Lifecycle](fabric.md)
: Author a fabric, discover a physical lab, build, deploy, verify and tear
  down; the containerlab and physical paths end to end.

[Importing an Existing containerlab Lab](importing-containerlab.md)
: Turn a containerlab topology into a fabric file, choose each node's
  NOS, and deploy it through FabricGym.

[Running Workloads](running-workloads.md)
: The built-in workloads, the options they share, and what a run does from
  deploy to manifest.

[Impairing a Run](impairments.md)
: Take a link down or cap GPU power on a schedule during a run, with a
  guaranteed restore.

[Working with Results](results.md)
: Find runs by tag, inspect them, and generate reports.

[Experiments](experiments.md)
: A procedure of many runs, such as a sweep with a report at the end:
  create an experiment from a methodology, validate it, and run it.

[Telemetry](telemetry.md)
: The switch-metrics stack, the per-run OpenTelemetry collector, and what
  happens when telemetry does not come up.

[Embedding FabricGym in a Test Framework](embedding.md)
: Drive the trial loop, storage and switch telemetry from a test
  framework's own fixtures, with a pytest example.

[Configuration](configuration.md)
: The settings files, their precedence, and what goes in your local one.

[Troubleshooting](troubleshooting.md)
: Cleaning up after a run, and the problems people meet most.

To add workloads, impairment kinds, reports and more as plugins, see
[Plugin Seams](../seams/index.md): one page per seam, each with a worked
plugin and its test.
