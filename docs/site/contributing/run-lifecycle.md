---
nav-order: 3
---
# How a Run Works

One run is one execution of one workload on one deployed topology, stored
as a run directory with a manifest. This page follows
`fabricgym run <workload> --topology <label>` from the command line to that
directory, naming the function that owns each phase, what makes it refuse,
and what it writes. The user's view of the same thing is in
[Running Workloads](../guides/running-workloads.md).

Two layers share the work:

- **The CLI composes.** `_cli/run.py` and `_cli/run_execution.py` resolve
  the topology, deploy it if needed, claim the run directory, and build
  every object the run needs.
- **The orchestrator sequences.** `RunOrchestrator.execute` in
  `_application/orchestrator.py` starts telemetry, runs the workload, and
  writes the results. It knows nothing about a terminal.

The rule throughout: **a check that can fail runs before anything it would
waste.** Report ids, impairment declarations and collector configuration
are all validated before the workload starts, and most of them before the
run directory holds a single file.

## The phases {#phases}

| # | Phase | Owner | Refuses with |
|---|---|---|---|
| 1 | Build the command | `build_run_app`, `_cli/run.py` | a stub command for a plugin that failed to load |
| 2 | Take the run lock | `held_for_run`, `_cli/run.py` | another run holds this installation |
| 3 | Resolve the topology | `resolve_run_topology`, `_cli/run.py` | not found, ambiguous label, stale bound and deployed pair |
| 4 | Pre-flight, before any deploy | `execute_workload`, `_cli/run_execution.py` | unknown report id, dangling impairments, a bad declaration, a topology not in the deployed state |
| 5 | Deploy, for a bound topology | `execute_workload` | deployer errors |
| 6 | Claim the run directory and build the run | `execute_workload` | L3 addressing missing, bad collector configuration, impairment target checks |
| 7 | Validate the run | `Run.validate_ready`, `_domain/run.py` | `ValidationError` |
| 8 | Start telemetry, check data is flowing | `RunOrchestrator.execute` | `TelemetryError` |
| 9 | Start the per-run collector | `OtelCollection.start` | `OtelConfigError`, `TelemetryError` |
| 10 | Open impairments, run the workload | `RunOrchestrator.execute` | the workload's error, or `ImpairmentError` |
| 11 | Close impairments, stop the collector | `RunOrchestrator.execute` | `ImpairmentError`, collector data loss |
| 12 | Write the manifest and artifacts | `FileSystemRepository.save`, then the orchestrator | `StorageError` |
| 13 | Export the time series | `RunOrchestrator.execute` | `TelemetryError` |
| 14 | Report and teardown, if asked | `execute_workload` | a report refusal is printed, not raised |

Any exception that reaches the end of `execute_workload` is printed as
`Run failed: ...` and the process exits 1. `typer.Exit` and
`typer.BadParameter` pass through unchanged so usage errors keep their
form.

## 1. Build the command {#command}

The `run` subcommands are not in the source. `build_run_app` calls
`default_registry.discover_plugins()` and makes one Typer command per
registered workload. `_workload_command` builds the command's signature
from the `WorkloadDefinition`: the workload's own parameters first, then
the shared options from `_shared_params`. A definition can hide or
re-default a shared option through `shared_overrides`.

A plugin whose entry point failed to load still gets a command, from
`_failed_plugin_command`. It accepts any arguments, prints the load error
and exits 1.

Workload parameters travel as one dictionary keyed by the workload's
qualified name, `Workload.extra["vendor.name"]`. Built-ins use the same
route; the runner reads its parameters from there.

## 2. Take the run lock {#lock}

`held_for_run` holds the installation for the length of the command. A
second top-level run in the same installation is refused with
`RunInProgressError`, and a pending refresh of the installation waits. A
process the run itself starts is part of that run and takes no lock.

## 3. Resolve the topology {#topology}

`resolve_run_topology` turns `--topology` into a path, or into the built-in
`localhost` topology, which exists only in memory.

- A path to an existing file is used as given.
- A label is looked up in `deployed/` first, then `bound/`, across the
  workspace's own `fabric/` tree and every configured lab. A label found
  in two places raises `FabricLabelAmbiguous`.
- When both a deployed file and its bound counterpart exist, their hashes are
  compared: the deployed file's `bound_source_hash` against the bound
  file's `content_hash()`. A mismatch raises `RunTopologyConflict`: the
  bound file was edited after the deploy, and the run will not guess
  which one you meant. A deployed file with no recorded hash is used,
  with a warning.

[Changing a Schema or File Format](schemas.md#bound-deployed) explains why
that hash makes a field change to `BoundTopology` a compatibility matter.

## 4. Pre-flight, before any deploy {#preflight}

`execute_workload` runs these in order, and each one exits before anything
is deployed or written:

1. **The workload exists** in the registry.
2. **The report id resolves**, when `--generate-report` is given.
   `load_report` runs now, not after the workload, so a mistyped id costs
   nothing.
3. **The topology file is a bound or deployed topology**, told apart by its
   `file_kind` (`detect_topology_type`). Anything else is refused.
4. **A deployed topology is in the `deployed` state.** A destroyed one is
   refused with the time it was destroyed.
5. **`--destroy` is only accepted with a bound topology**, because the run
   only tears down what it deployed.
6. **The workload's own check passes.** A definition with a `preflight`
   has it called now; a `WorkloadError` from it refuses the run with its
   message. This is where a plugin checks that its vendor packages are
   installed, since `runner_factory` is only called after the deploy.
7. **No impairments are dangling.** `impairments_before_deploy` reads this
   fabric's ledger in every configured `fabric/` tree. An entry an earlier
   run left applied raises `DanglingImpairments` unless
   `--ignore-dangling-impairments` is given. This runs on every run, with
   or without `--impairments`.
8. **Impairment declarations are valid** as far as they can be checked
   without a deployed topology: `validate_impairments(specs, topology=None, ...)`.
   A mistyped `kind:` never deploys.

A run resolves which lab it belongs to only when it needs one
(`run_needs_lab`): for its impairment ledger, a credentials label, or a
bound topology's deploy inputs. The credential store is loaded here, and
`--credentials` overrides the label embedded in the topology file.

## 5. Deploy, for a bound topology {#deploy}

When `--topology` resolved to a bound file, the run deploys it:
`_load_deployer(bound.platform, ...)` then `deployer.deploy(bound)`. The
result is saved at once to `last-deployed.yaml` in the bootstrap directory,
so a run that fails later, without `--destroy`, still leaves something to
clean up with. A deploy that fails partway is not rolled back: the error is
followed by the deployer's `deploy_failure_hint`, which says what may be
left behind and how to remove it. Then `measure_bandwidth` probes the link
bandwidth, unless `--measured-bandwidth-gbps` supplied it.

> [!WARNING]
> Without `--destroy`, a run that auto-deployed leaves the topology
> deployed, whether it succeeds or fails. With it, the run tears the
> topology down however it ends: success, failure, a refusal or Ctrl-C.
> A teardown that fails prints the deployed file and
> `fabricgym cleanup fabric -t <file>`; it fails a run that otherwise
> succeeded, and leaves a failed run's own error and exit code.

After this step every run holds a `DeployedTopology`, whichever way it
arrived. One last gate: a node whose executor names a credential, with no
credential store loaded, is a `BadParameter`.

## 6. Claim the run directory and build the run {#scope}

The run id is the local time, formatted `%Y-%m-%dT%H-%M-%S`
(`RUN_ID_FORMAT`). `storage.manager.run_scope(run_id)` claims
`<results root>/runs/<run id>/` and writes a marker beside it,
`.in_progress.<run id>`, holding this process's PID.

- **The granted id may differ from the requested one.** If that second is
  taken, the scope advances to the next free one. The code reads the id
  back from `scope.run_dir.name`, and everything after uses that.
- **The scope decides the directory's fate on exit** (`RunScope` in
  `fabricgym/_results/run_scope.py`):

  | State at exit | Result |
  |---|---|
  | a valid `manifest.json` exists | the directory is kept |
  | the directory is empty | it is removed |
  | content but no valid manifest | it is moved to `<results root>/debug/<run id>/` |

- **A killed process is swept later.** The next run finds a marker whose
  PID is dead and applies the same rule. A live PID is left alone.

That table is why the next checks run **before any `mkdir`**: a refusal
then leaves an empty directory, which is removed, not filed for triage.

1. `validate_l3_addressing`: a workload whose definition has
   `requires_l3_addressing` (the default) is refused on a topology whose
   interfaces carry no addresses.
2. `OtelCollection(...)`: constructing the per-run collector validates its
   sink configuration and credentials. It writes nothing yet.
3. `impairment_session(...)`: the full declaration checks against the
   deployed topology (`session.validate()`), then the read-only live
   target checks (`session.check_targets()`).

Only then are `artifacts/` and `plugins/<vendor.name>/` created, and the
objects built: a `RuntimeContext` for the plugin, the runner from
`workload_def.runner_factory(ctx)`, the telemetry manager from
`create_telemetry_manager()`, the `RunOrchestrator`, and the `Run`. A CLI
run always has telemetry enabled.

## 7 and 8. Validate, start telemetry, check freshness {#telemetry}

`RunOrchestrator.execute` first calls `run.validate_ready()`: the topology
has nodes, it has hosts if the workload needs endpoints, and the workload
and telemetry configurations are valid. Errors raise `ValidationError`.

Then telemetry, in four steps:

1. **Expectations.** Before anything deploys, the run groups every node's
   declared telemetry sources (from its kind mapping, recorded at `fabric
   build`) and adds the workload's. When nothing at all is expected, the
   run is refused with "Nothing would be recorded"; `run -t localhost` with
   a core workload is one such run. A topology built before nodes declared
   their telemetry is refused with "rebuild it (`fabric build`)", or, for a
   deployed topology, "rebuild and redeploy it (`fabric build`, then
   `fabric deploy`)". The set
   goes into the manifest's `telemetry.expected`.
2. `telemetry.ensure_running(fresh_start=...)` brings up the metrics stack
   if it is not up. `--fresh-telemetry` restarts it, which clears its
   history. The stack is shared between runs and is **not** stopped when
   the run ends.
3. **Start the sources.** Each expected node source (`gnmi`, `netdev`)
   starts for exactly the nodes that expect it. Any failure here raises
   `TelemetryError`: the run aborts rather than produce an unmonitored
   result.
4. **The freshness gate.** A collector container that started proves
   nothing: subscriptions can fail silently while the scrape target still
   reports healthy. So the gate waits until **every** expected node has a
   recent data sample from each source that covers it:

   | Setting | Default |
   |---|---|
   | total wait | 45 s |
   | poll interval | 2 s |
   | newest sample no older than | 60 s |

   On timeout the run raises `TelemetryError` naming the stale nodes of each
   source, with that source's diagnosis. The 45 s covers one full sample
   window of a switch that enforces a 30 s minimum interval; shortening it
   reports "no data" on healthy fabrics.

The export window's start time is recorded only after all of that passes.
After the workload, each started source reports which nodes recorded data in
the window; a missing expectation fails the run, after the recorded data is
exported ([Telemetry Internals](design/telemetry.md#verdict)).

## 9. Start the per-run collector {#collector}

`OtelCollection.start` (`_infrastructure/telemetry/otel/collection.py`)
writes `telemetry/otel/collector/collector.yaml` in the run directory,
validates it with the collector image, runs the sink pre-flights, removes
containers left by dead runs, starts this run's container, waits for it to
be healthy, and probes its endpoint. Any failure calls `abort()`, so no
container is left behind, and raises.

From `start()` returning to `stop()`, every exit path is covered: any
exception, including Ctrl-C, aborts the collector.

## 10. Open impairments and run the workload {#workload}

1. `impairments.open()` builds one adapter per declaration, starts the
   driver thread, and makes SIGTERM raise so a terminated run still
   restores. It publishes the `run_start` lifecycle event.
2. `workload_runner.run(run.workload, run.topology)` runs the workload.
   It returns `WorkloadMetrics`, or a `WorkloadResult` that adds process
   logs, a raw metrics frame and manifest entries.

**How impairments are scheduled.** The orchestrator never fires one. The
session subscribes to one stream of run events (`RunEventStream`):
lifecycle events (`run_start`, `trial_start`, `trial_end`) and the
workload's own progress events, which the CLI tees into the stream when
impairments are active. The `Scheduler` matches each declaration's anchor
against that stream and decides when to fire and release; the driver
thread calls the adapter. A firing that fails cancels the workload through
the hook the runner registered with `ctx.on_cancel`. The design is in
[Impairments](design/impairments.md).

## 11. Close impairments, stop the collector {#close}

On success:

1. `run.completed_at` is set. The run window is now closed; nothing after
   this inflates the duration or the export window.
2. `impairments.close(raise_errors=True)` restores anything still held
   and writes `impairments.json`. A restore failure fails the run.
3. `otel.stop()` syncs, drains the sinks, compacts the tables, and removes
   the container. Durable data loss raises and fails the run.

On failure, in the `except BaseException` block:

- Impairments are restored first. A close-time error is logged, and the
  workload's own error stays the outcome.
- The one exception: if a failed firing cancelled the workload, the
  `ImpairmentError` is raised in place of the workload's error, because
  the firing is why the run stopped.
- `otel.abort()` runs either way.

## 12. Write the manifest and artifacts {#manifest}

The orchestrator assembles a `RunResults`:

- **Tags.** Auto-extracted topology tags merged under the user's, so a
  user tag wins: `fabric` (the topology's whole name), `hosts` (its host
  count), `topology_type` (its platform) and `telemetry_sources`.
- **A result id** from `ResultManager.get_next_id()`: a counter in
  `runs/.id_counter` that never repeats.
- **The environment**, from `capture_environment()`, including the
  installed plugin packages.
- **Plugin artifacts.** A value the runner emitted is kept only if the
  workload's definition declares an `ArtifactSpec` for it; an undeclared
  one is dropped with a warning. Keys are qualified with the plugin's
  `vendor.name`.
- **Plugin owners.** The distribution that owns each plugin namespace the
  run touched.

`FileSystemRepository.save` then writes `manifest.json`, atomically,
through `RunResults.save_to_directory`. After it the orchestrator writes
`topology.json`, the process logs under `logs/`, and `metrics.parquet`
when the workload returned a raw frame.

Empty `artifacts/` and `plugins/` directories are removed afterwards.

## 13. Export the time series {#export}

The manifest is saved again with `telemetry_export_status: "in_progress"`
**before** the export starts. A process killed mid-export then leaves a
manifest that says so, not one with no status at all.

`TimeseriesExporter.export_experiment` writes `timeseries.parquet` for the
run window. The status becomes `success` or `failed: <reason>`, and the
manifest is saved a third time.

A failed export raises `TelemetryError` and fails the run: a run without
its time series is not a result. The run directory stays, with a valid
manifest that records the reason, and the message names the recovery
command, `fabricgym telemetry export <run id>`.

## 14. Report and teardown {#teardown}

Back in `execute_workload`:

- **`--generate-report`** renders the report resolved in phase 4 from the
  run *directory*, through `StoredRun.from_dir`. A report that does not
  apply to this run (`ReportRefused`) is printed with its reasons and
  does not fail the run: the workload ran, and its results are stored.
- **`--destroy`** calls `deployer.destroy` for a topology this run
  deployed, from a `finally`, so it runs on failure too.

Nothing else is torn down. The metrics stack keeps running for the next
run, and a topology the run did not deploy is left as it was.

## What lands on disk {#disk}

```text {caption="<results root>/"}
runs/
  .id_counter                  the result id counter
  .in_progress.<run id>        the marker; removed when the scope exits
  <run id>/
    manifest.json              the results, tags, environment, artifact index
    topology.json              the deployed topology as the run used it
    timeseries.parquet         the metrics export for the run window
    metrics.parquet            only if the workload returned a raw frame
    impairments.json           only if impairments were declared or ignored
    logs/                      only if the workload returned process logs
    artifacts/                 files the workload saved; removed if empty
    plugins/<vendor.name>/     the plugin's private files; removed if empty
    telemetry/otel/            the per-run collector's tables and config
debug/<run id>/                a run that died with content but no manifest
reports/<run id>/              a generated report
```

Outside the results root, a run writes `last-deployed.yaml` in the
bootstrap directory when it deployed, and the impairment ledger,
`impairments/<fabric>.yaml` in the lab's `fabric/` tree, while an
impairment is applied.

`topology.json` includes node management addresses. A results tree is
lab-internal until that is scrubbed.

## The same run from Python {#trials}

[fabricgym.trials.run][fabricgym.trials.run] is `run_trials` in
`_application/trials.py`. It builds the same pieces and calls the same
`RunOrchestrator.execute`, with these differences:

| | `fabricgym run` | `trials.run()` |
|---|---|---|
| Workload | a registered plugin | a callable, wrapped in `CallbackRunner` |
| Topology | resolved and deployed by the CLI | a `DeployedTopology` you pass |
| Storage | always `FileSystemRepository()` | `None` by default: nothing is kept, and a warning says so |
| Metrics stack | always on | off unless you pass a manager |
| Per-run collector | always on | `otel=True`, and needs storage with a run scope |
| Run lock | taken | not taken |
| Run directory rules | as above | the same, when the storage can claim one |
