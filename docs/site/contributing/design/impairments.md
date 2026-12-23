---
nav-order: 5
---
# Impairments

An impairment changes a fabric's state on purpose during a run (a link
taken down, a GPU power-capped) and guarantees the change is undone, even
when the run is killed. This page is the internals: which module owns what,
the ordering rules that make the restore guarantee hold, and why the
trigger, scope and ledger rules are what they are.

For the plugin contract see the [Impairments Seam](../../seams/impairments.md);
for declaring impairments, anchors, timing and recovery from the user's side
see [Impairing a Run](../../guides/impairments.md) and the
[Impairments File](../../config/impairments.md) reference.

## How it works {#how-it-works}

```text
fabricgym/
├── impairments.py              # the public names
├── _domain/impairments/
│   ├── registry.py             # ImpairmentDefinition, Impairment, ActionRecord, ImpairmentRegistry
│   └── spec.py                 # ImpairmentSpec, Trigger, Anchor, load_impairments_file
├── _application/impairments/
│   ├── manager.py              # ImpairmentManager: the only caller of adapters
│   ├── ledger.py               # <fabric dir>/impairments/<topology name>.yaml
│   ├── recovery.py             # recover, forget, fabric_ledgers
│   ├── events.py               # RunEventStream: lifecycle and forwarded progress events
│   ├── scheduler.py            # matches anchors, fires after offset, releases after hold
│   ├── session.py              # preflight, driver thread, SIGTERM, audit, impairments.json
│   ├── spans.py                # firing records to OTLP spans
│   ├── clock.py                # wall-clock seam for scheduling and records
│   └── validation.py           # kinds, targets, anchor support, fidelity against tolerance
├── _cli/impairments.py         # fabricgym impairments list, recover, forget
└── _infrastructure/impairments/
    ├── _clab.py                # {node, interface} targets, shared by the clab kinds
    ├── clab_link.py            # clab-link
    ├── clab_rate.py            # clab-rate
    └── gpu.py                  # gpu-power-cap, gpu-clock-lock
```

```mermaid
flowchart LR
    ORCH[Orchestrator / trial loop] -- lifecycle events --> ES[RunEventStream]
    PB[Progress broker] -- progress events --> ES
    ES --> SCH[Scheduler]
    CTX["ctx.impairments[name]<br/>(manual)"] --> MGR
    SCH --> MGR[ImpairmentManager]
    MGR --> LED[(Ledger)]
    MGR --> AD[Adapter]
    AD --> FAB[(Fabric)]
    MGR --> REC[(impairments.json)]
    MGR -. "spans at close()" .-> OT[(OTLP collector)]
```

**Seam:** events in, `fire(name)` and `release(name)` out. The scheduler is
the only unit that knows about triggers.

**Seam:** `fire` and `release` in, adapter calls and ledger writes out. The
manager is the only unit that calls adapters or writes the ledger.

**Seam:** lifecycle and progress events in, one `RunEvent` stream out. A new
event source adds anchors without changing the scheduler.

`ImpairmentSession` owns one run's impairments. The run's owner (the CLI's
run command, or `trials.run()`) calls `preflight()` and `validate()` before
anything deploys, `check_targets()` once the deployed topology exists,
`open()` just before the workload, and `close()` on every exit path.

## Invariants {#invariants}

The restore guarantee rests on the order inside `ImpairmentManager.fire`:

```python {caption="fabricgym/_application/impairments/manager.py (abridged)" .illustrative}
if prepare is not None:
    prepare()                          # read-only: read the prior state
restore_spec = adapter.restore_spec()
self._ledger.add(
    LedgerEntry(
        name=name,
        kind=self._defs[name].qualified_name,
        restore_spec=restore_spec,
        injected_ns=self._clock.now_ns(),
        owner=self._owner,
    )
)
self._held[name] = rec                 # held from just before inject()
done = adapter.inject()                # on Exception: self._restore(name), then raise
```

- **`prepare()` before the ledger write, the ledger write before
  `inject()`.** The entry on disk already holds the prior state if the
  process dies mid-inject.
- **The entry is cleared only after `restore()` and `verify()` both
  succeed.** A failure of either keeps it.
- **A failed `prepare()` or ledger write changed nothing.** The record's
  `error` starts with `prepare` or `ledger`, and no restore runs.
- **A failed `inject()` is restored anyway,** for every target, in case it
  was half-applied. An interrupt (`KeyboardInterrupt`, `SystemExit`) inside
  `inject()` leaves the name held, so `close()` restores it.
- **An impairment never overlaps itself.** `fire` on a held name raises;
  the scheduler records the match as `skipped_overlap` instead.
- **Adapters decide nothing about time.** No adapter reads the clock,
  watches events or touches the ledger.
- **What can be known before inject is a preflight error.** `validate` is
  offline; `preflight` reads the live targets and changes nothing. A failing
  `inject()` is reserved for what could not be known in advance.
- **`close()` is idempotent and writes `impairments.json` even for a failed
  run.** It is not written when `open()` itself failed.
- **An inactive session never reaches the orchestrator.** Only a session
  with declarations, or with dangling entries it was told to ignore, is
  opened or closed. Every other run records nothing.
- **`ImpairmentManager.close()` attempts every held entry.** An interrupt
  during one restore is re-raised only after the rest were tried.

## Scope and cycles {#scope}

A firing's *scope* is where its anchor arrived: a trial, or the run.

- **A firing never outlives its scope.** A trial-anchored firing
  (`trial_start`, or a progress event inside a trial) is released at that
  trial's end, before the next trial starts. A `run_start`-anchored firing,
  and any progress-anchored firing on a plugin workload run, is released at
  `close()`.
- **A hold that has not expired is cut short there.** The record carries
  `cut_short: true`, `achieved_hold_s`, and at a trial's end
  `next_scope_wait_ns`, how long the next trial waited for the restore. The
  run warns.
- **A trial that ends while the inject is in flight** releases the firing
  as soon as the inject returns, with a note and a warning.
- **A fire still waiting on its offset at its trial's end is dropped,**
  recorded as not fired with its anchor, and warned. A cycle's pending
  repeat is dropped without a record.
- **A periodic trigger runs one cycle per scope.** A `trial_start` cycle on
  a callback run runs again in every trial, `cycle.index` starting at 1 each
  time. A cycle on a plugin workload run has the run as its scope: without
  `count` it runs until `close()`.
- **Repeats are measured from the previous firing's scheduled time,** not
  its actual time, so a late actuation does not drift the cycle.
- **While a cycle runs,** a further anchor match is ignored and flagged
  once in the declaration's `cycles` summary as
  `anchor_ignored_while_cycling`.
- **After a cycle stopped without a failure** (`count_reached` or
  `scope_ended`), a match in a new scope starts a new cycle. A match in the
  *same* scope is recorded as `skipped_after_cycle` with the stop reason and
  warned. It happens when an outer level repeats the anchor's value, for
  example a workload that restarts its epoch count in each repetition.
- **A failed inject or restore stops the cycle for the rest of the run**
  (`action_failed`): the target is in an unknown state. Later matches are
  not recorded, since the run already fails at `close()`.
- **Sweeps are an outer loop.** One run applies fixed `params`; a sweep
  over a level is several tagged runs.

## Triggers and declared fidelity {#triggers}

A trigger is an anchor, an offset, an optional hold and a tolerance; the
fields are in the [Impairments File](../../config/impairments.md) reference
and the anchor table in the [guide](../../guides/impairments.md).

**Matching** (`Scheduler._matches`). A lifecycle anchor fires on each event
of its kind. A progress anchor fires each time its level takes a *new*
value while every key in `match` holds, so `match: {iteration: 7}` fires
once and no `iteration` key fires at every iteration. A re-emitted event
with an unchanged value never fires again. Lifecycle events do not touch
that de-duplication state.

**Fidelity** is a declared bound on timing error, from three places:

| Source | Declared in | Value |
|---|---|---|
| Lifecycle anchors | `LIFECYCLE_FIDELITY_S` in `validation.py` | 0.005 s |
| Progress anchors | `WorkloadDefinition.event_fidelity`, per level label | the workload's bound on how late it reports that boundary; absent means lifecycle anchors only |
| Actuation | `ImpairmentDefinition.actuation_fidelity_s` | the adapter's bound from call to effect |

**Validation** (`validate_impairments`) collects every problem and raises
them together. On the CLI every check that needs no topology runs before any
auto-deploy, so a mistyped kind never deploys a fabric; target checks and
adapter preflight run once the deployed topology exists.

| Check | Rejects |
|---|---|
| Reserved topology | any impairment on the built-in `localhost` topology |
| Kind | a kind that is not registered |
| Target | whatever the definition's `validate` returns |
| Duplicate | the same kind on the same target as another declaration (targets compared as written) |
| Manual | a declaration with no trigger on a run that is not callback-driven |
| Anchor | `trial_start` or `trial_end` on a plugin workload run; a progress level the workload has no `event_fidelity` for |
| Fidelity | anchor fidelity plus actuation fidelity greater than `tolerance` |
| Gap | `period - hold` less than `actuation_fidelity_s` (with 1e-9 of slack for float subtraction) |
| Periodic anchor | a periodic progress anchor whose `match` does not name its own level |

The shape rules (`period` needs `hold`, `hold` less than `period`, `count`
needs `period` and is at least 1) are enforced when the file is parsed.

**Once a run is accepted, timing never fails it.** It records and warns:

| Outcome | Record | Log event |
|---|---|---|
| Fired within tolerance | anchor, scheduled time, action records, `deviation_ns` | none |
| Fired outside tolerance | same, `outside_window: true` | `impairment_outside_window` |
| Anchor never arrived, or scope ended before the offset elapsed | `fired: false` (with the anchor, if it arrived) | `impairment_not_fired` |
| Anchor matched while held | `skipped_overlap` | `impairment_skipped_overlap` |
| Scope ended before `hold` expired | `cut_short`, `achieved_hold_s` | a warning line only |
| A cycle's restore and verify overran its gap | the next firing's `cycle.gap_overrun` and `cycle.gap_s` | a `cycle_gap_overrun` warning line |
| Anchor matched again after the cycle stopped, same scope | `skipped_after_cycle` | `impairment_anchor_after_cycle` |

*Deviation* is the inject's `completed_ns` minus the scheduled time, which
is the anchor's observed time plus the offset. A periodic repeat's scheduled
time is the previous firing's plus `period`, so its deviation is actuation
alone.

## Threads, close and signals {#lifecycle}

- **Two threads act.** Each published event schedules and then ticks on
  the publishing thread; a daemon driver thread named `impairments` ticks
  when the next entry comes due. Ticks are serialized.
- **Only `trial_end` waits.** If the driver is mid-action, any other event
  skips and leaves the work to the driver, so a workload's progress
  publisher never waits on an adapter. `trial_end` ticks blocking, so the
  trial's releases complete before the next `trial_start`. The callback
  runner has already captured the trial's elapsed time, so the wait is not
  measured.
- **Lock order:** the scheduler's tick lock, then the manager's action
  lock. The manager never calls back into the scheduler.
- **Ordering with the collector.** `open()` runs after the run's OTLP
  collector starts, so the first firing has one. `close()` runs before
  `stop()` and before `abort()`, so close-time spans can still be sent; see
  [OTLP Collection](otel-collection.md).
- **Close steps:** stop the driver (joined for up to 30 s), record
  declarations that never fired, restore everything held, audit, emit
  spans, write `impairments.json`.
- **The workload's error stays the outcome.** On a failing run
  `close(raise_errors=False)` logs its own errors. A `BaseException` from it
  goes through: termination wins. The exception is a workload cancelled by
  a failed firing ([below](#failures)).
- **SIGTERM.** `open()` installs a handler that raises, only for a session
  with declarations and only on the main thread; elsewhere it is skipped
  with a debug log. A SIGTERM during `close()` is deferred until the
  restores finish, then raised. SIGKILL and host loss cannot be caught; the
  ledger covers them.

## Batches {#batches}

`fire` holds the action lock across one adapter call, so impairments fired
one by one change the fabric one after another. A scenario that takes
several links down at once (one `switch-link` impairment per switch) would
see them land seconds apart. `ImpairmentManager.fire_many(names, *, anchor,
scheduled_ns)` and `release_many(names, *, note, scope_end_ns)` act on a
batch; a callback trial reaches them through
[`impairments.inject_together`][fabricgym.impairments.inject_together] and
[`impairments.restore_together`][fabricgym.impairments.restore_together].

**One lock for the whole batch.** `fire_many` takes the action lock once
and holds it until every member has finished, so the [invariants](#invariants)
hold unchanged:

- **One firing per name.** Every name is checked (not closed, not held, not
  listed twice) before any adapter call, and no other fire can register a
  name until the batch is done.
- **Nothing slips past `close()`.** `close()` waits on the same lock, so it
  restores every member the batch left held.
- **The ledger before the change.** Every member's entry is written before
  any `inject()` starts.

**Device calls run together, state changes do not.** Inside the lock:

1. Every `prepare()` and `restore_spec()` runs at once on a thread pool of
   at most 16 workers.
2. The ledger entries are written one by one on the calling thread.
3. Every member is registered as held (`fired=False` until its inject
   returns).
4. Every `inject()` runs at once on the pool.

The pool threads run only adapter calls and `_restore`; records, the
`on_fire_failed` callback and the decision what to restore all run on the
calling thread. The ledger's `flock` is per open file, so concurrent
removals from one process are safe. A batch of one uses no pool, and `fire`
and `release` are the one-name case of the same code.

**Failures.** Only the members that failed are undone:

| What fails | What happens |
|---|---|
| A check (closed, held, duplicate, unknown name) | Raised before any `prepare()`. Nothing is recorded. |
| One or more `prepare()` | Nothing is written or injected. The failed records' `error` starts with `prepare`; every other member's starts with `not injected`. |
| A ledger write | The entries this batch already wrote are removed; nothing is injected. The failed record's `error` starts with `ledger`, the rest with `not injected`. |
| One or more `inject()` | Each failed member is restored, as `fire` does; the others stay held. |
| An interrupt in an `inject()`, or in the waiting thread | The batch waits for every in-flight call, records what each did, and re-raises. Every member stays held, a failed one too, so `close()` restores them. |

`on_fire_failed` is called once per failed member, on the calling thread
after its restore, and one `ImpairmentError` then names every failure (the
members' messages, joined by `; `). `release_many` restores every held
member at once, clears each ledger entry only on that member's own success,
skips names not held, and raises one error naming every failed restore once
all have finished.

**Records.** Each member gets its own `FiringRecord`: the shared `anchor`
and `scheduled_ns`, its own inject timing, `deviation_ns` and
`outside_window`, and `batch: {id, names}`, the same for every member. Its
span carries `impairment.batch.id`. A batch of one has no `batch`.

## Ledger and recovery {#ledger}

The ledger is the per-fabric file listing every impairment currently
applied: `<fabric dir>/impairments/<name>.yaml`, where `<name>` is
`DeployedTopology.name`. Each entry holds the impairment name, the adapter's
qualified name, the `restore_spec()`, `injected_ns`, and the owner (host,
pid, process start time, run id).

- **Keyed by the deployed topology's name.** It is the same on the CLI and
  the API and already distinguishes sites. Two deploy labels of one bound
  topology are one physical instance and share a ledger.
- **Where a run writes.** The CLI writes to the fabric hierarchy that
  holds the topology file being run. `trials.run()` writes to `ledger_dir`
  when given; otherwise to the lab named by `lab_dir`, the only configured
  lab, or the workspace's own `fabric/` when no lab is configured. Several
  labs and no `lab_dir` is an error.
- **Read in every hierarchy.** The two surfaces can pick different
  hierarchies for one fabric, so the dangling-entry check reads
  `fabric_ledgers()`: the fabric's ledger in the workspace and in each
  configured lab. An explicit `ledger_dir` is the exception: only that
  ledger is read.
- **One writer at a time.** `add` and `remove` hold an exclusive `flock`
  on the sibling `<name>.yaml.lock` across the read, change and rewrite, so
  two runs cannot drop each other's entries. The lock does not stop two
  runs impairing one fabric; it only keeps both sets of entries.
- **Readers take no lock.** Every write is a temporary file renamed into
  place.
- **No file means nothing dangling.** The file is deleted when its last
  entry clears, and the lock file with it, under the lock. A waiter that
  wakes holding a lock on the deleted file sees that the path names a
  different inode and locks again.
- **Never committed.** Creating `impairments/` writes a `.gitignore`
  containing `*`.
- **A corrupt ledger raises `LedgerCorruptError`** naming the file; it is
  never treated as empty.

**Every run checks the ledgers first,** with or without impairments of its
own, on the CLI and in `trials.run()`, before any auto-deploy. Any entry
refuses the run, and the message gives each entry's owner state:

| Owner | State | Why |
|---|---|---|
| This host, pid alive with the recorded start time | `live` | a run is using the fabric |
| This host, process gone or pid recycled | `dead` | `recover` will restore it |
| Another host | `other_host` | liveness can only be checked on the owner's host, so it is never assumed dead |

A recorded start time that is empty (`ps` failed at write time) or a `ps`
that fails now falls back to the pid check, so a transient failure never
reads a live owner as dead. A container counts as another host when its
hostname differs from the machine it runs on.

The override (`--ignore-dangling-impairments`, or
`ignore_dangling_impairments=True`) runs with a warning and records every
ignored entry in the manifest's `impairments` block.

**Recovery** (`recovery.recover`) walks the entries in order: refuse a
`live` owner, refuse `other_host` without `--force`, rebuild the adapter
with `from_restore_spec()`, `restore()`, `verify()`, remove the entry. It
stops at the first failure and keeps that entry. `forget` removes one entry
without touching the fabric. The commands are in the
[CLI reference](../../cli/impairments.md).

## Failure semantics {#failures}

| What fails | What happens |
|---|---|
| Validation or adapter preflight | The run is refused before anything changes on the fabric. |
| `prepare()` or the ledger write | Nothing changed. The run fails; a triggered firing also cancels the workload. |
| `inject()` raises, on any target | `restore()` is attempted for every target. The run fails; a triggered firing also cancels the workload. |
| One member of a batch fails | Only that member is restored; the rest stay held ([Batches](#batches)). |
| `restore()` raises or `verify()` fails | The ledger entry is kept. The run fails at `close()`, naming the ledger and the `recover` command. The workload is not cancelled. |
| A span cannot be emitted | A run that otherwise succeeded fails. On a run already failing it is logged. |
| Anchor never arrives, fires late, or overlaps | Recorded and warned. The run continues. |
| Workload fails, Ctrl-C, SIGTERM | `close()` restores and verifies everything held. The workload's failure is still the outcome. |
| SIGKILL, host loss | The entry is left behind, and the next run on that fabric is refused until recovery. |

A timed firing fails on the driver or publisher thread while the workload
keeps running, so a workload that can stop mid-flight is told to:

- **The runner registers a cancel hook** through `RuntimeContext.on_cancel`,
  bound to `ImpairmentSession.add_cancel_hook` when the run has impairments.
- **The manager reports each failed fire** through `on_fire_failed(name,
  message)`. The session turns the first one of a *triggered* impairment
  into one call of every hook. A hook registered later is called at once. A
  manual impairment's failure raises into the trial that fired it and
  cancels nothing.
- **A hook only signals.** It runs with the manager's action lock held, so
  it sets an event or signals a child and returns. A raising hook is logged.
- **The outcome is unchanged, only sooner.** The orchestrator sees
  `workload_cancelled`, closes with `raise_errors=True`, and raises the
  `ImpairmentError` chained from the workload's error. If the session has
  not recorded the error yet, it raises the cancel reason itself.

## What a run records {#records}

`impairments.json` holds `declarations`, `firings` (one `FiringRecord` per
firing, skip or miss), `cycles` (one summary per periodic declaration:
`firings` summed over its cycles, `stopped` for the latest cycle with
`action_failed` sticky, `anchor_ignored_while_cycling`) and `warnings`, the
same lines the manifest's top-level `warnings` list gets. A run with no run
directory returns the records on `TrialRunResult.impairments`.

`close()` turns every record into one span through a single
`OtelRun.emit_spans()` call (`spans.firing_spans`):

- **Name** `impairment.<name>`; **status attribute** `impairment.status`,
  one of `fired`, `skipped_overlap`, `skipped_after_cycle`, `inject_failed`,
  `not_fired`. `inject_failed` means the inject ran and may have touched the
  fabric; a `prepare` or `ledger` failure stays `not_fired`.
- **Start and end.** From the inject's start to the last action's end. A
  failed inject starts at its `scheduled_ns`, or for a manual one at its
  restore. A record with no actions is zero-length at its anchor's
  `observed_ns`, or at close time when no anchor arrived. Never at the
  epoch.
- **Events.** One per action that ran, at its `completed_ns`, with
  `target.<target>.ok` per target; an `inject_failed` event carries the
  error.
- **Batches.** A record fired with others carries `batch` (`id`, `names`),
  and its span `impairment.batch.id` ([Batches](#batches)).

**Audit.** An adapter's optional `audit(record, otel)` runs once per fired
record that has both an inject and a restore, after the restores and one
`otel.sync()`. An exception is stored as `{"status": "error"}` with a
warning, and a failed `sync()` skips every audit with one warning. The
result is round-tripped through JSON so a non-JSON value cannot cost the run
its `impairments.json`.

## Built-in kinds {#built-in-kinds}

| Kind | Target | Params | `actuation_fidelity_s` | `verify_timeout_s` |
|---|---|---|---|---|
| `clab-link` | `{node, interface}` | none | 0.15 | 10 |
| `clab-rate` | `{node, interface}` | `rate` | 0.20 | 10 |
| `gpu-power-cap` | `{hosts, gpus}` | `power_limit_w`, `max_hold_s`, `deadman` | 2 | 1 |
| `gpu-clock-lock` | `{hosts, gpus}` | `sm_clock_mhz`, `mem_clock_mhz`, `max_hold_s`, `deadman` | 1 | 1 |

**How the constants were measured.** For `clab-link`, the containerlab test
`test_measure_actuation_fidelity` times 20 down/up cycles through the
adapter (40 actions, each one `docker exec`); the measured p95 was rounded
up to 0.10 s and 0.05 s of margin added. The test asserts the p95 stays
within the declared value, so a slower host fails loudly. `clab-rate` is
measured the same way by `test_measure_clab_rate_actuation_fidelity`: each
action is two `docker exec`s (read the root qdisc, then change it), p95 0.129 s,
rounded up to 0.15 s plus 0.05 s. The GPU constants
were set once, by hand, from 20 timed repetitions each of applying and
reverting a cap and a lock over the adapter's own SSH path, on one GPU on
one host, each constant set to twice the slowest. Nothing re-measures them.

**`clab-link`** runs `ip link set <interface> down` and `up` through the
node's Docker executor. Its restore spec holds the container, the interface
and the administrative state before inject, so restore never brings up a
link that was down to begin with. Only the node-side interface is downed;
the peer sees loss of carrier through the veth.

**`clab-rate`** caps one interface's egress with a token bucket,
`tc qdisc replace dev <interface> root tbf rate <rate> burst <B> latency 50ms`,
and lifts it by deleting the root qdisc.

- **Egress only.** A link capped in both directions is two declarations,
  one per end.
- **`rate` is tc's bit-rate syntax** in `kbit`, `mbit` or `gbit`. `1G`,
  which tc reads as bytes, is refused.
- **The bucket holds 8 ms of traffic, at least 256 KiB.** A bucket smaller
  than a few 64 KiB GSO super-packets caps below the rate on a veth.
- **It replaces only the kernel default qdisc** (handle `0:`). Preflight and
  inject refuse an interface with any other root qdisc, since that could not
  be put back; restore deletes only a `tbf`, does nothing on the default, and
  raises on anything else. So the restore spec needs no prior state.
- **It composes with `clab-link`** on the same interface (different kinds
  may share a target): the qdisc survives `ip link set down` and `up`.

**`gpu-power-cap` and `gpu-clock-lock`** run `nvidia-smi` over SSH on
topology nodes, every host in parallel, one `per_target` entry per host.
They are separate kinds so the two axes stay separable.

- **Preflight** checks, read-only: SSH reaches the host, `sudo -n
  nvidia-smi -L` runs without a prompt, the GPU indices exist, the param is
  in the GPU's reported range, and `sudo -n` permits `systemd-run` and
  `systemctl` unless `params.deadman: false`. Persistence mode off is a
  warning, with the fix `sudo nvidia-smi -pm 1`.
- **Dead-man restore.** Before applying the change each host schedules its
  own restore, so a dead controller does not leave a shared rack capped:
  `sudo -n systemd-run --on-active=<T>s --timer-property=AccuracySec=1s
  --remain-after-exit --unit <unit> <prior-value command>`. `T` is the
  trigger's `hold`, or `params.max_hold_s` when there is no hold (then
  required), plus `DEADMAN_MARGIN_S` (60 s).
- **Restore runs the prior-value command first,** then settles the unit: a
  service that is not loaded has not run, and a waiting timer is stopped. A
  loaded service means the timer fired, reported as `deadman_fired`.
  `--remain-after-exit` is what makes that readable: without it systemd
  unloads a fired transient timer and its service together, which reads
  exactly like a unit never scheduled.
- **A failed settle fails that host's restore,** so the ledger entry is
  kept. A failed prior-value command skips the settle, leaving the pending
  timer as the backstop.
- **Read-back at restore.** Before applying the prior value, restore reads
  each GPU as `held`, `not_held` or `unknown`, as a suffix on the host's
  detail (`restored; readback 0=held 1=held`). Power compares `power.limit`
  with the cap within 0.5 W. `not_held` warns `gpu_cap_not_held`. A failed
  read-back never stops the restore.
- **The clock lock is unreadable.** No `nvidia-smi` field reports a lock,
  only the live clocks. The read-back can prove a lock gone (`clocks.sm`
  above the lock plus `CLOCK_READBACK_MARGIN_MHZ`, 30) but never prove it
  held, since an idle GPU clocks down: at or below that is `unknown`.
- **Audit.** Reads `system.gpu.power.limit` or `system.gpu.clock.sm` from
  the run's gauge table over each firing's window. The first sample that
  departs (power more than `POWER_AUDIT_TOLERANCE_W`, 1 W, from the cap; a
  clock above the lock plus the margin) warns with its time into the
  firing. Per host: `ok`, `departed`, `unknown_unit` (accepted units are
  `W`, `mW` or empty, and `MHz` or empty), `no_telemetry`, or `partial` when
  a targeted GPU has no samples. A GPU without samples is never counted as
  checked.

## Decisions {#decisions}

1. **A dedicated entry-point group from the first adapter.** Rejected:
   injecting from inside a `trials.run()` callback and extracting a seam
   later. A callback cannot guarantee restore when the run dies.
2. **Adapters live by what they depend on.** Rejected: all physical
   adapters in plugins. GPU caps need only SSH and `nvidia-smi`.
3. **`target` and `params` are separate, and one impairment may span
   several targets.** Rejected: one declaration per host, which fires hosts
   one after another under the manager's lock and skews the timestamps.
   Where separate declarations are needed (one kind per switch), a
   [batch](#batches) fires them together.
4. **Triggers are anchor plus offset over an event stream.** Rejected: a
   fixed enum of trigger kinds, where every new concept is scheduler code;
   user predicates, which cannot be declared, validated or recorded.
5. **Reject on fidelity, record and warn on outcome.** A run that cannot
   meet its declared timing is refused up front; an accepted run never fails
   on timing.
6. **The ledger lives with the fabric files, keyed by the deployed
   topology's name.** A run with no storage has no run directory, and a
   later invocation would have to search every results root. Rejected: the
   deploy label as key, which the API does not have; a key that needs no
   topology, which would let a topology-less run skip the dangling check.
7. **Dangling entries block every run on the fabric,** not only runs that
   use impairments, behind an explicit override.
8. **Prior state is read in `prepare()`, before the ledger write.**
   Rejected: reading it inside `inject()`, after the entry was written. The
   entry then lacked it, and a run that crashed mid-inject "recovered" with
   its caps still applied.
9. **Preflight over inject-time discovery.** Rejected: finding a missing
   tool or permission at inject, which fails a run whose workload has
   already started.
10. **Topology-independent validation runs before any auto-deploy.**
11. **Different kinds may share a target; the same kind may not.**
    Different kinds are distinct actuators. The cost is in
    [Known limitations](#limitations).
12. **A firing never outlives its anchor's scope, held or not.** Rejected:
    letting a held firing run past its trial, which impairs the next
    trial's start; releasing a `run_start` firing at the next `trial_end`,
    which ties it to a scope its anchor did not arrive in; firing a dropped
    fire in the next trial.
13. **Periodic triggers repeat on the wall clock.** Rejected: N
    declarations with offsets, which the same-kind-same-target rule
    forbids; cycling aligned to a progress level only.
14. **The gap rule counts actuation only.** Rejected: counting
    `verify_timeout_s`, a worst-case allowance that would reject a 30 s cap
    every 60 s. A verify that overruns is warned as `cycle_gap_overrun`.
15. **One cycle per anchor scope.** Rejected: one cycle per declaration per
    run, which leaves every trial after the first unimpaired; keeping
    `count_reached` sticky across trials, which does the same.
16. **A failed action stops its cycle for the rest of the run.** Rejected:
    carrying on, or restarting in the next scope, which injects onto a
    target in an unknown state.
17. **A periodic anchor must match at most once per scope.** Rejected:
    accepting an anchor without `match` on its own level and ignoring its
    later matches; what a second cycle in one scope means is undefined.
18. **A same-scope match after a cycle stopped is recorded and warned.**
    Rejected: ignoring it silently, which hides that only the first
    repetition was impaired.
19. **A failed triggered firing cancels the workload through a hook the
    runner registers.** Rejected: core signalling a plugin's child process,
    which makes core know one plugin's process model; a cancel token every
    runner polls; letting the cancelled workload's error be the outcome,
    which reports a stop FabricGym asked for as a workload failure. Restore
    failures do not cancel.
20. **GPU kinds carry a host-side dead-man restore.** Rejected: the ledger
    alone, which blocks reuse but leaves a shared rack capped; a separate
    watchdog service.
21. **Persistence mode off is a warning with reset detection.** Rejected:
    a preflight error, which blocks racks that work; enabling it in the
    adapter, which changes host-wide driver state outside the restore
    guarantee.
22. **Read-back states are a suffix on the per-host detail,** so
    `per_target` keeps one entry per host for every kind.
23. **Firings become spans at `close()`, through `OtelRun.emit_spans()`,**
    so the codebase has one OTLP encoder.
24. **A batch takes the action lock once and runs its device calls on a
    pool.** The invariants then hold unchanged. Rejected: a finer lock per
    name, which would have to re-prove the held check, `close()`'s sweep and
    the ledger order. A failed inject in a batch restores only that member
    and keeps the rest held. Rejected: restoring the whole batch, which
    undoes injects that worked, and leaving the failed one held, which keeps
    a half-applied change until `close()`.

**Not built.** Validation rejects the ambiguous forms today, so adding any
of these breaks no declaration: anchor-side repetition ("every 3rd epoch");
event-based restore (`until:` an anchor, or a hold counted in levels);
plugin-exported conditions; irregular, randomized or cross-impairment
schedules; end-relative anchors. Parameter changes within a run stay out by
design.

## Known limitations {#limitations}

- No built-in workload declares `event_fidelity`, and `trials.run()` passes
  none, so progress anchors work only with a plugin workload that declares
  them.
- Below run level, lifecycle anchors exist only on callback runs. A plugin
  workload's repetitions are internal to it, and its whole run is one scope.
- Progress-anchored timing is only as good as the workload's reporting.
- Liveness checks are same-host only.
- On a workload failure the close-time spans can be lost: `abort()` removes
  the collector without a flush. `impairments.json` keeps the same records.
- `gpu-clock-lock` cannot see a lock that was in place before the run. The
  prior state is always "unlocked", and restore resets the clocks.
- Different kinds on one target are accepted, so one kind's restore can
  undo another's effect where their actuators interact. Nothing checks.
- Targets are compared as written. Overlapping but unequal targets (host
  lists sharing a host, `gpus: all` against an index) pass validation.
- A session opened on the main thread and closed on a worker thread cannot
  remove its SIGTERM handler; it stays installed, and this is logged.
- `verify_timeout_s` is declared, not enforced by core.
- The telemetry audit sees the workload's samples at its export interval,
  so a reset that recovers faster is missed.
- The scheduler fires one impairment per tick entry, so triggered
  impairments due at the same moment still go out one after another; only
  a callback trial's `inject_together` batches them today.
- A batch runs adapters' calls in parallel threads. Each impairment has its
  own adapter instance, but anything they share (a connection, a cache in
  `ctx.facts`) must tolerate concurrent use.

## Key files and tests {#key-files}

| Behaviour | Pinned by |
|---|---|
| Fire order, held state, records, warning lines | `tests/unit/application/impairments/test_manager.py` |
| Batches: concurrency, failure policy, interrupts, records | `tests/unit/application/impairments/test_manager_batch.py`, `test_session_batch.py` |
| Matching, offset, hold, scope, cycles | `tests/unit/application/impairments/test_scheduler.py` |
| Locking, atomic writes, owner state | `tests/unit/application/impairments/test_ledger.py`, `test_recovery.py` |
| Preflight, close, SIGTERM, audit, cancel hooks | `tests/unit/application/impairments/test_session.py`, `test_wiring.py` |
| Every validation rejection | `tests/unit/application/impairments/test_validation.py`, `test_validation_localhost.py` |
| Span shapes | `tests/unit/application/impairments/test_spans.py` |
| Adapters against fake executors | `tests/unit/infrastructure/impairments/` |
| A SIGKILLed run: refused, recovered, runs again (no Docker) | `tests/integration/test_impairments_crash.py` |
| A live link down and up, kill mid-hold, the fidelity measurement | `tests/clab/test_impairments_clab.py` |

How to run each tier is in [Testing](../testing.md).
