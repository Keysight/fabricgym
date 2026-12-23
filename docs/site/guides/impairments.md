---
nav-order: 4
---
# Impairing a Run

An impairment is a declared, timed change to the fabric during a run, such
as a link taken down ten seconds in, or a set of GPUs power-capped for two
minutes, that FabricGym always undoes. The undo survives a crashed or killed
run: what a dead run left applied is recorded on disk, blocks the next run on
that fabric, and is put back by one command.

## Concepts

::: defs
Impairment
: A named change to one target in the fabric, such as "`leaf1` `eth1`
  down". Undone by restore.

Kind
: Which adapter applies and restores it, such as `clab-link`. Installed
  plugins can add kinds through the
  [Impairments Seam](../seams/impairments.md).

Trigger
: When it fires: an anchor, an offset after it, an optional hold before
  restore, and a tolerance on timing. Optionally a period, to fire again and
  again.

Anchor
: The event a trigger waits for: the run's start, a trial's start or end,
  or a progress event a workload reports, such as an epoch or an iteration.

Ledger
: The per-fabric record of every impairment currently applied, which lets a
  later command find and undo one a dead run left behind.
:::

## Declaring impairments

Declare impairments in a YAML file and pass it to `run`:

```yaml {caption="impairments.yaml"}
impairments:
  - name: leaf1-uplink
    kind: clab-link
    target: {node: leaf1, interface: eth1}
    trigger:
      anchor: {kind: run_start}
      offset: 10.0        # seconds after the anchor
      hold: 5.0           # restore after this long; omit to hold until the run ends
      tolerance: 0.25     # allowed error, in seconds, on when it takes effect
  - name: rack-power-cycle
    kind: gpu-power-cap
    target: {hosts: [gpu01, gpu02], gpus: all}
    params: {power_limit_w: 300}
    trigger:
      anchor: {kind: run_start}
      offset: 60.0
      hold: 30.0
      period: 60.0        # fire again every 60 s
      count: 5            # at most five firings; omit to repeat until the run ends
      tolerance: 5.0
```

```bash
bin/fabricgym run traffic -t my-clos --impairments impairments.yaml
```

Every field is in the [Impairments File](../config/impairments.md) reference.
The kinds core ships:

| Kind | Target | Params | Does |
|---|---|---|---|
| `clab-link` | `{node, interface}` on a containerlab node | none | `ip link set <interface> down`, and back up on restore. The peer sees loss of carrier, as on a real link failure. |
| `clab-rate` | as `clab-link` | `rate`, such as `1gbit` | Caps the interface's egress rate with a `tc` token bucket, and lifts the cap on restore. Egress only: cap a link both ways with one declaration per end. Refused on an interface that already has a root qdisc. |
| `switch-link` | `{node, interfaces: [...]}` on a node whose NOS has a driver | none | Admin-downs the ports through the switch's driver, and brings back only those that were admin-up before. |
| `switch-ecn-mark-all` | `{node, interfaces: [...], queue}` on a node whose NOS has a driver | none | Repoints the named queue of each port at a profile that marks every ECN-capable packet, and puts the prior marking back on restore. |
| `gpu-power-cap` | `{hosts: [...], gpus: all \| [index, ...]}` | `power_limit_w` | Caps GPU power with `nvidia-smi`, and restores the prior limit. |
| `gpu-clock-lock` | as `gpu-power-cap` | `sm_clock_mhz`, optionally `mem_clock_mhz` | Locks GPU clocks, and unlocks or restores them. |

A `switch-link` restore waits for more than the ports. Verify holds until
each of the node's ports is back in the oper state it had before the
impairment (15 s), and until every bundle (port-channel) the ports belong to
has re-formed (60 s, since LACP is slower than carrier). Both deadlines run
from the start of verify, so verify takes at most 60 s. A port that is not
back fails verify at its own 15 s deadline; a bundle that has not re-formed fails verify with its
name and the driver's problem lines. Only a bundle that was healthy before the
impairment is waited on, so one that was already degraded cannot fail the
restore. The verify record lists `bundles_reformed` (bundle to seconds from the
start of verify) and, when the driver cannot report bundles,
`bundles_unknown` with the reason.

A `switch-ecn-mark-all` target names the queue (an integer, 0 or more); the
test says which traffic class it is attacking, FabricGym does not guess. While
the impairment is injected, packets on that queue that are not ECN-capable are
dropped, so run it only against traffic that negotiates ECN. Before anything
changes, the driver reads each port's current marking, and that record goes
into the restore spec. Restore puts it back, including on ports a failed
inject left half-changed, and is safe to repeat. Verify re-reads the marking
and fails naming each port that does not match what it was. The change is not
saved to the switch's startup configuration, so a reboot also clears it.

The GPU kinds reach their hosts over SSH and need `sudo -n nvidia-smi`
without a password prompt. They warn, without failing, when a GPU's
persistence mode is off, since the driver may then reset a cap on an idle
GPU (`sudo nvidia-smi -pm 1` fixes it).

### Anchors

| Anchor `kind` | Available on |
|---|---|
| `run_start` | every run |
| `trial_start`, `trial_end` | runs driven from Python with a trial callback |
| a progress level (`iteration`, `epoch`, ...) | workloads that report that level and declare how promptly they report it |

None of the built-in workloads reports progress levels yet, so on
`fabricgym run traffic` and its siblings, anchor on `run_start`. A plugin
workload's page in the [Workloads Seam](../seams/workloads.md) shows the
levels it reports.

A progress anchor fires each time its level takes a **new** value while every
key in `match` holds: `{kind: iteration, match: {size: 3, iteration: 7}}`
fires once, when iteration 7 of size 3 starts; with no `iteration` key in
`match` it fires at the start of every iteration.

### Timing

`tolerance`
: How late the impairment may take effect. It must cover the anchor's
  fidelity (how late the event can be reported) plus the kind's actuation
  fidelity (how long applying it can take). A tighter tolerance is rejected
  before the run starts, naming both numbers. `run_start` adds 0.005 s;
  `clab-link` adds 0.15 s.

`hold`
: How long it stays applied. A firing never outlives the scope its anchor
  arrived in, a trial or the run: it is restored there even if `hold` has not
  expired, and the record says it was cut short.

`period`, `count`
: Fire again every `period` seconds, measured from the previous firing's
  scheduled time so late firings do not drift the cycle; at most `count`
  times. A period needs a `hold` shorter than it by at least the kind's
  actuation fidelity, so restore can take effect between firings. A periodic
  trigger on a progress anchor must name its own level in `match`
  (`{kind: epoch, match: {epoch: 1}}`), so it starts one cycle, not one per
  epoch.

Once a run is accepted, timing never fails it. A firing that landed outside
its tolerance, never fired, or was cut short is recorded and warned about.

### From Python

The same declarations are typed objects in [`fabricgym.impairments`][fabricgym.impairments].
A file's shape (fields, trigger rules and unique names) is checked when it is
loaded; whether the kinds exist and the targets and anchors fit the run is
checked when the run starts.

```python
from pathlib import Path

from fabricgym import impairments

Path("impairments.yaml").write_text("""
impairments:
  - name: leaf1-uplink
    kind: clab-link
    target: {node: leaf1, interface: eth1}
    trigger:
      anchor: {kind: run_start}
      offset: 10.0
      hold: 5.0
      tolerance: 0.25
""")
specs = impairments.load_impairments_file(Path("impairments.yaml"))
assert [s.name for s in specs] == ["leaf1-uplink"]

flap = impairments.ImpairmentSpec(
    name="leaf1-uplink-flap",
    kind="clab-link",
    target={"node": "leaf1", "interface": "eth1"},
    trigger=impairments.Trigger(
        anchor=impairments.Anchor(kind="run_start"),
        hold=2.0,
        period=10.0,
        count=3,
        tolerance=0.25,
    ),
)
```

A trigger that breaks a shape rule fails as it is built:

```python
try:
    impairments.Trigger(
        anchor=impairments.Anchor(kind="run_start"), period=10.0, tolerance=0.25
    )
except ValueError as exc:
    assert "period needs a hold" in str(exc)
```

Pass the list to [`trials.run()`][fabricgym.trials.run] as
`impairments=[...]`. A declaration with no `trigger` is fired by hand from a
trial callback, through `ctx.impairments["<name>"].inject()` and
`.restore()`; only a callback run accepts one.

To change several at the same moment, such as one link per switch, pass
their handles to
[`impairments.inject_together()`][fabricgym.impairments.inject_together]
and [`impairments.restore_together()`][fabricgym.impairments.restore_together]:

```python {.illustrative}
links = [ctx.impairments[name] for name in ("leaf1-up", "leaf2-up")]
impairments.inject_together(links)
try:
    ...  # measure with both links down
finally:
    impairments.restore_together(links)
```

The device changes go out together, and each firing is recorded on its own
with the batch it belongs to. If one inject fails, only that one is
restored; the others stay applied until you restore them or the run ends,
and the error names every impairment that failed. If a check before any
change fails, nothing is injected.

## When a run is refused

A run is refused before it changes anything on the fabric when:

- a declaration is invalid: an unknown kind, a target not in the topology, an
  anchor the run does not report, or a tolerance tighter than the two
  fidelities together. On the CLI every check that needs no topology runs
  before any automatic deploy, so a mistyped kind never deploys a fabric.
- a kind's read-only preflight fails, such as an unreachable host or
  missing `sudo` rights.
- an earlier run on the same fabric was killed with an impairment still
  applied. This blocks **every** run on that fabric, impaired or not, until
  you recover it, or pass `--ignore-dangling-impairments`, which records in
  the manifest what was ignored.

## What a run records

Each firing is recorded in the run directory's `impairments.json` and the
manifest's `impairments` block: when its anchor arrived, when it was
scheduled, when it took effect and by how much it missed. Anything that fired
late, never fired or was cut short is also listed in the manifest's
`warnings`.

Each firing is also sent to the run's OpenTelemetry collector as an
`impairment.<name>` span, so it lands beside the run's metrics in the run
directory and in every external sink. Every `fabricgym run` has a collector,
and `trials.run(otel=True)` starts one. A span that cannot be sent fails the
run.

## Recovering what a killed run left behind

| Command | Does |
|---|---|
| `bin/fabricgym impairments list [<fabric>]` | Shows what is still applied, per deployed topology, and whether the run that applied it is live, dead or on another host. |
| `bin/fabricgym impairments recover <fabric>` | Restores and verifies everything not held by a live run, then clears it. `--force` includes entries owned by another host; `--credentials` supplies credentials for SSH targets. |
| `bin/fabricgym impairments forget <fabric> <impairment>` | Clears one entry without touching the fabric, after you restored it by hand. |

`<fabric>` is the deployed topology's name. See the
[`impairments` commands](../cli/impairments.md).
