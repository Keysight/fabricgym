---
nav-order: 11
---
# Design

A design page is the why behind one subsystem: the invariants the code
keeps, the decisions that shaped it with the alternatives that were
rejected, and the limits it is known to have. The guides say how to use a
feature and the reference lists every field; these pages say why it is
built this way, so a change can keep what matters.

## How to read one {#how-to-read}

Every page has the same shape:

1. **Purpose.** What the subsystem is for, in a few lines.
2. **How it works.** The modules that own each part. A bold **Seam:**
   line states a boundary as "X in, Y out".
3. **Invariants.** What must stay true. Break one and something
   downstream is wrong without failing.
4. **Decisions.** Each with its reason, the alternatives rejected, and
   how to reverse it where that is known. Read these before reopening a
   choice.
5. **Known limitations.** What is not built or not validated.
6. **Key files.** Where the code lives, and the tests that pin it.

Snippets are quoted from the code and captioned with their path. When
you change a subsystem, change its page in the same commit.

## The pages {#pages}

- [The Fabric and Site Model](fabric-model.md): the portable fabric, the per-target site, and how files resolve across lab directories.
- [Addressing](addressing.md): the three addressing sources, and why deploy verifies an existing lab's L3 instead of inventing one.
- [Desired-State Deploy](desired-state-deploy.md): what deploy owns on a switch, the frozen baseline, attestation and teardown.
- [Installation](installation.md): the workspace, what setup installs into it, and how it is refreshed.
- [Impairments](impairments.md): timed changes to a fabric during a run, and the restore ledger that survives a killed run.
- [Telemetry](telemetry.md): how switch and host metrics are collected and tied to a run.
- [OpenTelemetry Collection](otel-collection.md): the per-run collector and where its signals are stored.
- [Reporting](reporting.md): how runs become tables, figures and report pages.
- [Runs and the Workspace](runs-workspace.md): the results store, run manifests, and how runs are found.
- [Methodologies](methodologies.md): the value a plugin publishes for a procedure of many runs, and what the runner asks of it.
- [Experiments](experiments.md): the record of one methodology on one target, and the loop that runs and resumes it.
- [The Link-Failure Methodology](link-failure.md): the built-in methodology, and what a virtual result does and does not mean.
