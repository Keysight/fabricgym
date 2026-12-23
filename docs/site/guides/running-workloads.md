---
nav-order: 3
---
# Running Workloads

Each workload is a `run` subcommand. `bin/fabricgym run --help` lists the
live registry, including any workloads installed plugins add. A plugin that
fails to load still appears, as a stub that says why.

| Workload | Measures |
|---|---|
| `traffic` | iperf3 flows in one of five patterns: `pairs`, `bisection`, `incast`, `ring`, `all-to-all` |
| `connectivity` | Whether every ordered pair of hosts can reach each other, and at what speed |

Both run iperf3 between the topology's hosts and report only what
iperf3 delivered. They do not emulate an application: there is no job
completion time and no ideal to compare against. `fabricgym smoke` runs
`connectivity`.

## Common options

Every workload takes one shared option set, plus its own; check
`bin/fabricgym run <workload> --help`, or [`fabricgym run`](../cli/run.md)
in the Command Line reference.

```bash
bin/fabricgym run traffic -t my-clos \
    --pattern ring --sizes 256,1024 \
    -r 5 \
    --tags "run=baseline,cc=dcqcn"
```

`-t`, `--topology`
: A **bound** or **deployed** topology, as a label or a path. A label is
  resolved across the configured lab directories and the shipped library,
  and must be unique. A fabric spec is not accepted; build it first.

`-m`, `--message-sizes`
: Comma-separated sizes in MB, for workloads that take one. The default
  comes from `workload_defaults.message_sizes_mb` in the configuration
  (256). `traffic` and `connectivity` do not take `-m`; `traffic`
  has its own `--sizes`.

`-r`, `--repetitions`
: Repetitions per size. The default is `workload_defaults.repetitions` (1).

`--tags`
: `key=value` pairs. Tags are the only durable record of why you ran
  something, and the way runs are found, compared and gathered into reports
  later. Tag every run you might want back.

`--generate-report`
: Render an HTML report when the run finishes: the report `--report <id>`
  names, or `reporting.default_report` from the configuration. With neither,
  the command stops before the workload runs and lists the installed report
  ids. `--output-dir` says where it goes.

Useful variations:

- **Adaptive sampling.** `--adaptive-sampling --cv-threshold 10
  --max-repetitions 50` repeats each size until the coefficient of
  variation falls below the threshold, or the cap is reached, instead of a
  fixed `-r`.
- **Telemetry.** The telemetry stack starts with each run; there is no way
  to run without it. `--fresh-telemetry` restarts it and clears its history
  first.
  See [Telemetry](telemetry.md).
- **Lifecycle.** `--destroy` tears the topology down after the run,
  whether the run succeeds or fails. It is valid only for a bound
  topology, one this run deployed itself. `--cicd`
  fails the run if containers exist before or after it.
- **Physical and chassis sites.** `--credentials` overrides the
  credentials recorded in the deployed topology. `--ssh-host` names the
  host of a `nic-host` topology when the run deploys it, and overrides the
  site's `ssh_host:`; one of the two is required there.
  `--measured-bandwidth-gbps` supplies the per-link bandwidth used as the
  denominator for utilization when the built-in iperf3 probe cannot run, as
  on a path through a hardware traffic generator.
- **Output.** `--progress auto|bar|log|off` picks the progress display
  (`auto` draws a bar on a terminal and log lines in a pipe); `-q` silences
  it. `--save-process-logs` keeps each rank's stdout and stderr in the run
  directory.
- **Impairments.** `--impairments <file>` changes the fabric on a schedule
  during the run. See [Impairing a Run](impairments.md).

## The traffic workload

`traffic` runs iperf3 flows between the topology's hosts and reports what
they delivered. `--pattern` says who sends to whom.

```bash
bin/fabricgym run traffic -t my-clos --pattern bisection --duration 20 --parallel 8
bin/fabricgym run traffic -t my-clos --pattern ring --sizes 256,1024
bin/fabricgym run traffic -t my-clos --pattern incast --udp --rate 40
```

`--pattern`
: One of `pairs` (the default), `bisection`, `incast`, `ring`, `all-to-all`.

`--duration`
: Seconds each flow runs (default 10), for `pairs`, `bisection` and
  `incast`. `ring` and `all-to-all` run until their bytes are moved, so they
  refuse it rather than ignore it.

`--parallel`
: Parallel streams per flow, iperf3 `-P` (default 4).

`--sizes`
: Comma-separated MB each flow moves, for `ring` and `all-to-all`, where it
  is required. Timed patterns refuse it rather than ignore it.

`--udp`, `--rate`
: Send UDP instead of TCP. `--rate` is Gbit/s **per sender** and is required
  with `--udp`; it is refused without it. A sender's rate is split across its
  concurrent flows and their streams: in `all-to-all` on N hosts each of a
  host's N-1 flows gets `--rate / (N-1)`, so the host offers `--rate` in total.

Each pattern, what its number means and what it does not:

`pairs`
: Every ordered pair of hosts, one pair at a time, for `--duration`
  seconds. Measures what a single sender-receiver path delivers with the
  fabric otherwise idle. It does not load the spine. Headline
  `throughput_gbps`: the mean over the pairs. Cost: N(N-1) pairs, so
  N(N-1) x `--duration` seconds per repetition.

`bisection`
: Hosts are split by leaf into two halves and each host sends to one in the
  other half, all at once. Measures what the spine carries when traffic
  must cross it. It splits at leaf level only, so it needs hosts on at least
  two leaves; with an odd count the extra hosts sit idle, and `results show`
  lists them. Headline: the sum of what the flows delivered.

`incast`
: Every host but one sends to the same receiver at once (at least three
  hosts). Measures what the receiver's link and the buffers in front of it
  take under many-to-one load. Headline: the sum delivered to the receiver.

`ring`
: Each host sends to the next in a ring, all at once, each flow moving
  `--sizes` MB. Reproduces the bytes of a ring collective, not its step
  timing: there are no steps and no waiting for the previous hop. Headline:
  delivered bytes divided by the time the phase took.

`all-to-all`
: Every ordered pair at once, each flow moving `--sizes` MB. Reproduces the
  bytes of an all-to-all exchange, not its timing. Headline: delivered bytes
  divided by the phase time.

Every flow is checked. A flow that cannot connect, exits non-zero or returns
output that cannot be parsed fails the run, naming the sender, receiver and
iperf3's message; there are no partial averages. A phase that outlives its
time limit (the longest `--duration` plus 30 s, or 300 s for `--sizes` flows)
fails naming every pair still running.

**Utilisation.** `bandwidth_utilization_pct` is reported for `pairs` and
`incast` (and per pair by `connectivity`), where the headline is comparable
to one measured link. For `bisection`, `ring` and `all-to-all` the headline
is an aggregate over many links, so no utilisation is reported.

**Per-flow detail.** Each run writes `artifacts/flows.csv` with one row per
flow (sender, receiver, repetition, size, bytes, seconds, Gbit/s,
retransmits, lost packets, `status`). `bin/fabricgym results show` prints the
per-flow minimum, median and maximum, and any idle hosts.

**Hosts.** iperf3 3.16 or newer must be on every host that sends or
receives; an older or missing iperf3 fails the run before traffic starts,
naming the host and the version found. To fill a 100G link:

- Set MTU 9000 on the fabric interfaces.
- Start with `--parallel 8` or more; one stream rarely fills the link.
- One host rarely fills 400G. A single host's CPU and PCIe usually cap
  below it, so the measured bandwidth can be the limit, not the fabric.

Measured on a two-leaf Clos with 100G links and eight host ports on one
Linux server, MTU 9000 and `--parallel 8`: `pairs` (one flow at a time)
reached 97 Gbit/s on its best pair, with a median of 84 Gbit/s over all 56
pairs. The concurrent patterns, whose senders and receivers all ran on that
one server, totalled 55 to 91 Gbit/s while the fabric's uplinks stayed
below 40 Gbit/s each: the server, not the fabric, was the limit. Spread
concurrent patterns over several servers to load a fabric.

## The connectivity workload

`connectivity` sends a 2 second, single-stream iperf3 flow over every
ordered pair of hosts, one pair at a time, and gives each pair a status in
`flows.csv`:

- `at-speed`: at least 50 % of the topology's measured bandwidth.
- `slow`: reached, but under 50 %. Reported; it does not fail the run.
- `unjudged`: reached, but the run has no measured bandwidth to compare with.
- `unreachable`: iperf3 could not connect within 3 seconds (iperf3's
  `--connect-timeout`), whether the receiver refused or never answered. Any
  unreachable pair fails the run, after the table is written, naming every
  unreachable pair.

Any other failed pair (bad output, a non-zero exit) also fails the run; the
table still holds the pairs that ran before it.

`bin/fabricgym smoke` runs it.

## What a run does

For a **bound** topology, `run` owns the whole lifecycle:

1. Deploys it, and saves a snapshot to `last-deployed.yaml` in the installation's bootstrap
   directory.
2. Measures per-link bandwidth with iperf3, the denominator for utilization
   percentages, unless `--measured-bandwidth-gbps` gives it.
3. Starts the telemetry stack and checks that fresh switch metrics are
   arriving. A run whose telemetry does not come up
   stops here rather than producing an unmonitored result.
4. Runs the workload across its ranks, with progress shown as `--progress`
   says.
5. Exports the run's telemetry into the run directory and writes
   `results/runs/<run_id>/manifest.json`.
6. Renders the report if asked. With `--destroy` it tears the topology
   down, even when an earlier step failed.

For a **deployed** topology (the physical path), `run` skips deploy and
teardown: it checks and measures what `fabric deploy` produced. If the bound
file was edited after that deploy, running by label stops with a topology
conflict rather than measuring a lab that no longer matches its
description. Deploy again, or rebuild, to reconcile them.

If the telemetry export fails at the end of a run, the run fails: a run
without its metrics is not a result. Its directory is kept, with the reason
in `manifest.json`, so you can recover the metrics with
`bin/fabricgym telemetry export <run-id>` while the stack still holds them.

A run that fails before writing its manifest is moved to `results/debug/`
with whatever it had written, so it does not mix with the runs you report
on.

## Next

- [Working with Results](results.md): find, compare and report on runs.
- [Experiments](experiments.md): a methodology of many runs, created once and run until it is complete.
