---
nav-order: 10
---
# Troubleshooting

Every command on this page is a subcommand of `bin/fabricgym`. The code
blocks show it in full; the text leaves the prefix off, so `cleanup all`
means `bin/fabricgym cleanup all`.

## Cleaning up

Everything FabricGym starts registers a cleanup action, and the `cleanup`
command group is the one place to sweep them all.

1. List everything that would be torn down:

   ```bash
   bin/fabricgym cleanup all --dry-run
   ```

2. Run every registered cleanup, in dependency order:

   ```bash
   bin/fabricgym cleanup all
   ```

Or one subsystem at a time. Each subcommand of `cleanup` is a subsystem's
own `cleanup` command, gathered into one group, so either name runs the
same teardown:

| Command | Same as | Does |
|---|---|---|
| [`cleanup fabric -t <deployed>`](../cli/cleanup.md#cleanup-fabric) | [`fabric cleanup`](../cli/fabric.md#fabric-cleanup) | Tears down a deployed topology. |
| [`cleanup telemetry`](../cli/cleanup.md#cleanup-telemetry) | `telemetry cleanup` | Removes this installation's gNMI collector and netdev reader (`fabricgym-netdev-<id8>`), stops its telemetry stack and its port forwards; `--volumes` also deletes the metrics history. |

> [!NOTE]
> Without `--topology`, `cleanup fabric` (or `fabric cleanup`) tears down
> the containerlab labs this installation deployed, and only those. Other
> users' labs and labs FabricGym never deployed are listed and left alone.
> `cleanup fabric --plan` shows what it would remove, as JSON. A lab of
> yours from a bootstrap directory that has since moved or been deleted is
> not this installation's any more: the output prints the
> `containerlab destroy -t <file>` line that removes it.
>
> The same holds for telemetry. `cleanup telemetry` reaches only this
> installation's collector (`fabricgym-gnmic-<id8>`), netdev reader
> (`fabricgym-netdev-<id8>`) and Compose project (`fabricgym-<id8>`), and
> `telemetry stop` only that project and those containers. A run or
> `telemetry start` that finds another user's collector or stack running
> refuses and names that user, and removes nothing of theirs: one collector
> and one Prometheus fit on a host, so wait for theirs to stop.

Impairments a killed run left applied are recovered separately, with
`impairments recover`: see [Impairing a Run](impairments.md#recovering-what-a-killed-run-left-behind).

## Common problems

`run` cannot find my topology
: `run -t` takes a **bound** or deployed topology, not a fabric spec. Run
  `fabric build` first: `fabric/specs/my-clos.yaml` becomes
  `fabric/bound/my-clos.yaml`.

Deploy refused: a previous deploy was not torn down
: Tear the old one down with `fabric cleanup -t <deployed>` rather than
  reaching for `--force`. `--force` also waves through source drift on
  adopt-mode platforms, which you usually want to look at first.

Topology conflict when running by label
: The bound file changed after it was deployed. Tear the old deploy down
  with `fabricgym cleanup fabric -t <deployed>`, then deploy the new bound
  topology, so the lab and its description match.

Cleanup cannot finish
: When a teardown keeps failing (a switch that no longer answers, a
  broken Docker), `fabricgym cleanup fabric -t <deployed> --forget` marks
  the deployed file destroyed and touches nothing else. It first lists
  what cleanup would have done, which is now left as it is: a lab still
  running, switch configuration never restored. Deal with those by hand.
  Add `--plan` to see that list as JSON without changing anything.

A deploy failed partway
: Deploys are not rolled back. The error is followed by what to do: on
  containerlab, `fabricgym cleanup fabric` removes the containers this
  installation started; on lab devices, those configured before the
  failure keep their new configuration, so redeploy or restore their saved
  configuration.

Deploy stopped: an image is not in the local Docker
: Some switch images are published by no registry, so containerlab cannot
  pull them: SONiC's `docker-sonic-vs` (`nos: sonic`) and the vrnetlab SONiC
  VM (`nos: sonic-vm`). Deploy stops before starting anything and prints how
  to load or build the image for the node's `nos_version`. Do that once on
  the host that runs containerlab, or set `nos: linux` on the switches in
  the fabric spec's `roles:` and run `fabric build` again. [SONiC on
  containerlab](fabric.md#sonic-images) compares the choices.

Deploy failed: pull access denied, may require `docker login`
: Containerlab could not pull a node's image: the name or tag is wrong, the
  registry is private, or no registry publishes it. Look for the image
  named in the error with `docker images`: an image you built or loaded
  must be there under exactly that name and tag. For a private registry,
  run `docker login` for it.

`--destroy` rejected
: It applies only to bound topologies. A deployed topology was not created
  by this run, so this run will not destroy it; use `fabric cleanup` when
  you are done measuring.

The run stopped before the workload: telemetry is not flowing
: No fresh metrics reached Prometheus from some expected node. The error
  names each stale node under its source (`gnmi` or `netdev`) and adds that
  source's diagnosis. `telemetry verify -t <deployed>` repeats the check on
  its own and shows the collector's recent logs. A run never goes ahead
  without telemetry.

"Nothing would be recorded"
: Every node's kind declares `telemetry: none` on its platform and the
  workload declares no telemetry, so no run of it could be monitored. That
  includes `run -t localhost` with a core workload. Run against a fabric
  whose nodes declare a source, or give the kind's mapping `telemetry:
  [netdev]` (containerlab) or `[gnmi]` (a switch with a gNMI profile) and
  run `fabric build` again.

"The topology was built before nodes declared their telemetry"
: A bound or deployed topology from before declarations existed. Run
  `fabric build` again; for a deployed topology, then `fabric deploy` it
  again, since the deployed file keeps what its build recorded.

The run failed after the workload: "Telemetry expected and not recorded" or "collection stopped mid-run"
: A node expected data from a source and recorded none in the run window
  (`(netdev, leaf1)` is a node, `(otlp, workload)` the workload), or, for
  "collection stopped mid-run", it recorded data but had no fresh sample
  when the run ended: its collector or reader died during the run. The run
  exported what was recorded before failing, so `timeseries.parquet` is
  there, and `manifest.json` has a `telemetry` block with the expected and
  recorded nodes per source, and the nodes that stopped mid-run;
  `results show` prints it. If the error says what was recorded could not
  be read back, Prometheus did not answer after the workload: the results
  are saved, and `fabricgym telemetry export <run_id>` recovers the
  timeseries while Prometheus still holds the window. The error text carries
  each source's diagnosis. For `netdev` it says, per node, whether
  Prometheus scraped the reader, whether the reader found the node's
  container, and the state and last 30 log lines of the reader. The reader
  is removed when the run ends, so read that text rather than `docker logs`
  afterwards. For `otlp`, check the workload pushed metrics or logs, since
  trace spans do not count.

Every run on a fabric is refused: dangling impairments
: An earlier run was killed with an impairment applied. Run
  `impairments list` to see it and `impairments recover <fabric>` to undo
  it.

`setup verify` fails on Docker Compose
: FabricGym needs the Compose V2 plugin (`docker compose`); the legacy
  `docker-compose` binary is rejected.

A command I read about is not in `--help`
: `config` and `telemetry` are hidden from the default help;
  `bin/fabricgym --help-all` (`-H`) shows them.

Deploy printed a note about strict-convergence nodes
: That is deliberate. On a strict node, a failed attestation falls back to a
  full `config reload`, which disrupts the data plane and clears counters.
  Confirm those nodes are yours alone. Permissive nodes never reload.

Attestation failed on a strict node after I changed it by hand
: If the change was deliberate and should stay, deploy again with
  `--rebless-baseline` to freeze the baseline around it. If it was not,
  the check is doing its job.

A completion warning on every command
: Reinstall completion with `bin/fabricgym setup install-completion`, or set
  `FABRICGYM_DISABLE_COMPLETION_CHECK=1`.

Something is still running after a failed run
: `bin/fabricgym cleanup all --dry-run` shows every leftover FabricGym
  resource, each action's plan of what it would remove and what it would
  leave alone; `cleanup all` sweeps them.
