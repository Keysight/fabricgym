---
nav-order: 12
---
# The Link-Failure Methodology

`fabricgym.link_failure` is the built-in methodology: it holds a
collective-like load on a containerlab fabric, takes one leaf-spine link
down inside a known iteration, and repeats that for every such link. It
is the first consumer of [impairments](impairments.md) and of the
[methodology](methodologies.md) seam, and it is virtual on purpose: the
whole loop is proven before it touches hardware. Running it is in the
[Experiments](../../guides/experiments.md) guide.

## Purpose {#purpose}

Hold a load, fail a link mid-iteration, record when it went down and
came back, and score the failure iteration against the steady-state
P99, with loss measured from the traffic generators, not from switch
counters.

### What a virtual result means {#virtual-result}

- **It validates** the orchestration, the timing and the analysis.
- **It does not validate absolute numbers.** The load is TCP on Linux
  routers running BIRD, so the reaction to a failure is TCP's and
  BIRD's, not RoCE's and a hardware switch's.
- **A zero-impact result says the orchestration works, not that a real
  fabric is resilient.** On a virtual fabric the load is bounded by host
  CPU, not link capacity, so losing a path need not slow the collective.

Every run is tagged so it cannot be mistaken for a RoCE result:

```python {.illustrative caption="fabricgym/_methodologies/link_failure/methodology.py"}
TAGS = {"transport": "tcp-iperf3", "fabric_nos": "linux-bird"}
```

## Shape {#shape}

```text
fabricgym/_methodologies/link_failure/
├── collective.py     # ring of fixed-byte iperf3 flows on the shared flow engine
├── analysis.py       # pure: stall, P99, zero-impact, per-link summary
├── convergence.py    # wait until routing and the ring are healthy again
├── methodology.py    # one trials.run per failure location (run_location)
├── report.py         # the fabricgym.link_failure report and its sources
└── definition.py     # METHODOLOGY: the fabricgym.link_failure value, and its preset
```

- The package ships in the wheel and is published through the
  `fabricgym.methodologies` entry-point group. Its fields are tabulated
  under [Link failure as an instance](methodologies.md#link-failure).
- **Each failure location is one callback-workload step.** The runner spawns
  `fabricgym experiment step` for it, and its callback workload calls
  `run_location` through the step context's `run_trials`.
- `analysis.py` and the parsers in `collective.py` have no IO and carry
  the unit tests. The live loop has one containerlab test.
- The fabric it runs on ships as
  `fabric/examples/link-failure-clos.yaml`: 2 spines, 2 leaves, 4 hosts
  per leaf, Linux routers with `routing: bird-bgp-fast`.

**Seam:** a deployed topology in, a list of `Location` out, through
`failure_locations`: every leaf-spine link once, named from the leaf's
side as `leaf1:eth3->spine1`.

- A location's **slug** (`leaf1-eth3-spine1`) is its step name, its slot
  id, its `link_failure.location` tag and part of its run name. The
  label cannot be: a run name containing `:` or `>` is rejected by the
  results model.

`requires` refuses any fabric not on containerlab, because the fault is
a `clab-link` impairment.

## The synthetic collective {#collective}

A ring over the fabric's hosts: host *i* sends a fixed number of bytes
to host *i+1* (mod N), all flows in parallel. One iteration is one ring
transfer, and its job completion time (JCT) is the time until the
slowest flow finishes.

- The ring's flows run on the same iperf3 flow engine as the `traffic`
  workload, through each host's rank executor. Ranks are ordered
  leaf-round-robin, the order the convergence gate uses.
- Each host runs one `iperf3 -s` per ring hop, started once per failure
  location and kept for all its iterations.
- Each iteration starts N clients, `iperf3 -c <peer> -n <bytes> -i 0.1`
  with JSON output.
- The convergence probes (routing and ring health) still reach routers
  and hosts with `docker exec`, not the engine.
- Per flow, iperf3 gives 100 ms interval byte counts and a retransmit
  count. These are the generator-side numbers.
- **Retransmits,** summed over flows, are TCP's stand-in for packets
  lost.

`nbytes` (default `8G` per flow; digits or a `K`, `M` or `G` suffix, powers
of 1024, no decimals and no `T`) is chosen so a healthy iteration takes
a few seconds: 3.3 s on the reference fabric on a quiet laptop. The link
stays down for the rest of the failure iteration, so the iteration
length *is* the link-down window.

### The stall rule {#stall}

**Stall** is the longest stretch of consecutive starved intervals on any
flow, summed by each interval's own duration. An interval is starved
when its rate falls below 5% of that flow's reference rate.

```python {.illustrative caption="fabricgym/_methodologies/link_failure/analysis.py"}
def _flow_stall_s(intervals: Sequence[Interval]) -> float:
    # The last interval is the partial one a fixed-byte transfer ends on.
    body = list(intervals[:-1])
    if not body:
        return 0.0
    moving = [i.rate for i in body if i.rate > 0]
    if not moving:
        return 0.0  # never moved: idle, not stalled
    reference = statistics.median(moving)
    threshold = reference * STALL_FRACTION
    longest = run = 0.0
    for interval in body:
        run = run + interval.seconds if interval.rate < threshold else 0.0
        longest = max(longest, run)
    return longest
```

- **The reference is the median rate of the intervals that carried
  anything:** how fast the flow goes when it moves. A percentile over
  *all* intervals collapses to zero when a stall dominates the flow. An
  earlier version did that and reported 0 s for a 53 s stall.
- **Durations are summed, not counted.** iperf3 reports intervals from
  its send loop, so a blocked sender yields one interval covering the
  whole stall, not a run of empty 100 ms ones.
- The final interval is ignored: a fixed-byte transfer ends on a partial
  one.
- A flow that never moved is idle, not stalled.
- Resolution is 0.1 s.

## Iterations, cycles and the fault {#cycles}

One `trials.run` per failure location. Its repetitions are cycles of
`steady_per_cycle + 1` trials: the steady iterations, then one failure
iteration. The trial derives its role from its repetition number.

**A failure iteration:**

1. start the ring flows and note the start time;
2. after the inject delay, call the impairment's `inject()`: the link is
   down, mid-iteration, for the rest of the iteration;
3. wait for the flows, parse them, compute the metrics;
4. `restore()`, in a `finally`, then wait for
   [convergence](#convergence) before the next cycle.

- **The inject delay is `inject_fraction` (default 0.5) of the median
  JCT of the steady iterations seen so far.** The fault tracks the real
  iteration length, not a guess. The first cycle's steady iterations
  provide that median before the first fault.
- If the fault still lands after the iteration ended, the run fails,
  naming `nbytes`.
- Each trial returns `jct_seconds` itself, so the convergence wait does
  not pollute it.
- The first steady iteration of a run is discarded from the P99
  (connection setup). Steady iterations are pooled across all cycles of
  a run.

### The down-window floor {#min-down}

If the link was down for less than `min_down_s` (default 1 s), the run
fails:

```python {.illustrative caption="fabricgym/_methodologies/link_failure/methodology.py"}
if down_s < self._params.min_down_s:
    raise LinkFailureError(
        f"{self._location.label}: the link was down for only {down_s:.2f} s "
        f"(min_down_s={self._params.min_down_s:g}); raise nbytes so the failure "
        "iteration lasts long enough for the fabric to finish rerouting"
    )
```

- A sub-second window ends before the fabric has finished rerouting, and
  reads as a resilient fabric.
- This was found live: at 2 GB per flow, iterations took 0.9 s, the
  window was 0.3 s, and the zero-impact result meant nothing. The `8G`
  and 1 s defaults come from that run.

**Zero-impact** means the failure iteration's JCT is at or below the
pooled steady P99. The summary reports the *fraction* of cycles that are
zero-impact, not a single verdict.

## Convergence between cycles {#convergence}

After `restore()`, the next cycle may not start until every router's BGP
sessions are Established and every ring neighbour pair answers a ping.

- `wait_converged` polls both once a second, up to `converge_timeout_s`
  (default 90 s), and raises `ConvergenceError` on timeout, which fails
  the run.
- A cycle that starts on an unconverged fabric would silently measure
  the previous fault.
- The gate also runs before a location's first cycle, so a location
  never starts on a fabric the last one left degraded.

## The `bird-bgp-fast` preset {#fast-preset}

Stock BIRD retries a dropped BGP session slowly; recovery after a flap
can take minutes. Twenty or more repetitions per link at that cost is
not a usable loop. `bird-bgp-fast` is a sibling of `bird-bgp` with the
same peering, plus:

```text {caption="fabric/configs/bird-bgp-fast.conf.tmpl (excerpt)"}
protocol bgp {peer_name} { local as {local_asn}; neighbor {peer_ip} as {peer_asn}; connect retry time 2; error wait time 1, 4; keepalive time 3; hold time 9; ipv4 { import all; export all; }; }

protocol kernel { scan time 1; ipv4 { export all; }; merge paths yes limit 4; }
```

- **Short BGP timers:** connect retry, error wait, keepalive and hold.
- **`merge paths`,** so both spines carry equal-cost routes. Without
  ECMP a link failure removes either nothing or everything; with it, a
  real share of paths.
- **A one-second kernel `scan time`.** See below.
- It maps to its own profile, `netshoot-router-bgp-fast`, in the
  [profile table](fabric-model.md#role-cascade).
- It is chosen only by a fabric that names it. `bird-bgp` and every
  fabric that uses it are untouched.

### Why `scan time 1` {#scan-time}

> [!WARNING]
> With `merge paths` and BIRD's default kernel scan, a link failure can
> produce a forwarding loop that lasts until the next scan, up to 60 s.

Without the setting, a live sweep saw 56 s collective iterations on one
spine's links. The cause was neither TCP nor BGP:

1. With `merge paths`, BIRD's own routing table moved to the surviving
   spine at once.
2. The kernel kept a stale ECMP next hop through the dead spine until
   BIRD's next kernel scan, 60 s apart by default.
3. The dead spine had meanwhile switched to a valley route back through
   the other leaf.
4. The two then forwarded the same packets to each other: a loop,
   visible as a traceroute alternating between them.

- The outage scaled with the scan time: about 45 s at the default, about
  3 s at a 2 s scan.
- It was **intermittent**, because it depends on where in the scan cycle
  the failure lands. A single clean run does not rule it out.
- With `scan time 1`, the worst stall in twelve failure iterations was
  4.5 s.

## Results {#results}

Per iteration, saved as a run artifact: location, cycle, index in
cycle, `is_fault`, `jct_s`, `stall_s`, `retransmits`, and for fault
iterations `inject_delay_s`, `t_inject_ns`, `t_restore_ns`, `down_s` and
the steady median of its own cycle. Fault iterations also save their raw
per-flow interval traces.

- The timestamps bracket the adapter calls, so the link actually went
  down up to about 0.2 s after `t_inject_ns` (a `docker exec` round
  trip). The exact action records are in the run's impairment records.

Per location, a `summary` artifact: steady P50 and P99, the failure
JCT's median and maximum, the zero-impact fraction, the failure JCT as a
ratio of its own cycle's steady median, the stall's median and maximum,
and retransmits as the failure median, the steady median and the excess
over it.

- **Retransmits mean nothing without the baseline.** Steady iterations
  retransmit by the thousands with eight flows at line rate.
- **Prefer the per-cycle ratio on a shared host.** Eight parallel flows
  are CPU-bound. In one sweep the steady JCT moved from 3.4 s to 8 s
  with the fabric unchanged, which inflates a pooled P99. The steady
  iterations of a fault's own cycle are adjacent in time, so
  `jct_vs_cycle_steady_median` is not affected.

Runs are tagged `failure_location`, `transport` and `fabric_nos`, plus
`experiment`, `fabricgym.methodology` and `link_failure.location`.

The loop has been run end to end on a containerlab fabric on a laptop:
every leaf-spine link swept, with the link restored and the convergence
gate holding on every cycle, at about 30 s per cycle of five steady
iterations and one failure. Those live runs found four defects no unit
test could (the run name, the down-window floor, the stall reference
and the forwarding loop), which is the case for keeping the
containerlab test.

## The report {#report}

`METHODOLOGY.report` names `fabricgym.link_failure`, a report over one run
per location, so `experiment run` renders it when the plan completes.
It requires the `fabricgym.methodology: fabricgym.link_failure` tag on every
run and refuses others, and it has no criteria: a slowdown is the finding,
not a pass or a fail.

| Section | Shows | Reads |
|---|---|---|
| Slowdown | Per location: steady median, failure median, their ratio, worst stall and zero-impact fraction in a table; the median ratio across locations; a grouped bar chart of steady against cable cut | the `summary` artifact |
| Every round | Job completion time per iteration, one line per location | the `iteration-*` artifacts |
| Conditions | The run's impairments: the cut and any background condition | `impairments.json` |

Two sources, `fabricgym.link_failure.iterations` and
`fabricgym.link_failure.summary`, feed the sections; `.median_slowdown` and
`.conditions` feed the median and the Conditions table. The Every round
chart does not shade the failure iterations: the renderer has no per-round
shading (`LineSpec.shade_column` draws one span).

Known gap: the median slowdown across locations is a one-row table, where a
single large figure would read better. Core has no stat component; adding
one is a renderer change.

## The `readme-demo` preset {#preset}

The methodology publishes one [preset](methodologies.md#values),
`readme-demo`, titled "Cut one cable (README demo)", written for
`examples/link-failure-clos.yaml`. It sets `nbytes: 250M`,
`inject_fraction: 0.2`, `cycles: 5` and one location, `leaf1:eth2->spine2`,
and adds a `clab-rate` impairment at `1gbit` on `eth1` and `eth2` of
`leaf1`, `leaf2`, `spine1` and `spine2`: both ends of all four leaf-spine
links, eight entries in all, each anchored on `run_start`. It takes about
three minutes after the deploy. One location is enough, because every
capped link measured the same.

### Why the links are capped {#why-capped}

On the shipped Clos uncapped, losing one of a leaf's two uplinks slowed
the collective by at most 17% and often not at all, because host CPU, not
link capacity, bounds the load. With every leaf-spine link capped at 1 Gbit
by `clab-rate`, every failure cost 1.49 to 1.83 times the steady job
completion time (median per location 1.49 to 1.74), matching the 1.8 times
expected when the surviving uplink carries twice the flows for 80% of the
iteration: 0.2 + 0.8 x 2.

The capped runs also steady at 6.4 to 7.1 s against about 4 s predicted,
likely because a leaf's four cross-leaf flows do not split evenly over its
two uplinks. The ratio is unaffected, since each failure is compared with
its own cycle's steady median.

## Invariants {#invariants}

- The fault lands inside a known iteration, never between two.
- The link is restored whatever happened to the collective.
- No cycle starts on an unconverged fabric.
- A window shorter than `min_down_s` is an error, never a result.
- Every run carries `transport` and `fabric_nos`.

## Decisions {#decisions}

- **A trial callable, not a registered workload.** A manual impairment
  fired from the trial puts the fault inside a known iteration, which a
  trigger of "trial start plus an offset" cannot express. Reversal:
  promote `collective.py` to a `fabricgym.workloads` entry once the
  shape settles.
- **iperf3 TCP as the generator.** It reuses a tool already on the hosts
  and yields interval series and retransmits for free. Rejected: a
  custom UDP sequence-number probe, which gives exact loss windows but
  is a component to build and ship. It is the follow-on if 100 ms
  resolution proves too coarse.
- **The fault at a fraction of the measured baseline JCT,** not a fixed
  delay, so it tracks the iteration.
- **One run per failure location,** tagged, not one run for the whole
  sweep. A run's P99 then pools like-for-like iterations, and results
  tooling can compare locations.
- **Built into core.** It began as a package outside the wheel, kept out
  until it had a second user. The methodology seam gave it a shape to
  share, so it moved in as that seam's built-in instance and its own
  command line went.
- **Defaults come from a live run.** `nbytes` and `min_down_s` were set
  after a smaller default produced a meaningless window. Reversal: they
  are plain parameters.
- **Fast timers as an opt-in preset,** not a change to `bird-bgp`, so
  every existing fabric and pinned test output is untouched.

## Known limitations {#limitations}

- **ECMP only.** Other load-balancing modes are not reachable on Linux
  routers running BIRD; that axis needs a switch NOS or hardware.
- **Two-tier Clos only.** A leaf uplink is the only reachable location.
  A superspine location needs a three-tier fabric.
- **Stall resolution is 100 ms, and loss is TCP retransmits, not
  packets.** A failure that reroutes in a few milliseconds shows up only
  as excess retransmits.
- **JCT is only as stable as the host.**
- **The fault is administrative.** A `clab-link` link-down is not loss
  of light.
- **Not wired to physical labs.** A switch port-shutdown impairment and
  a RoCE generator are the steps to it.
- **The comparability key omits the target.** It is `nbytes`,
  `steady_per_cycle` and `inject_fraction`. The experiment's name is
  what keeps two fabrics' runs apart.

## Key files {#key-files}

| Path | Holds |
|---|---|
| `fabricgym/_methodologies/link_failure/` | The six modules above |
| `fabric/examples/link-failure-clos.yaml` | The fabric to run it on |
| `fabric/configs/bird-bgp-fast.conf.tmpl` | The fast-reconvergence template |
| `fabric/profiles/netshoot-router-bgp-fast.yaml` | The profile that selects it |

Tests that pin the behaviour: the five files under
`tests/unit/link_failure_methodology/` (analysis, collective parsing,
convergence, the definition and the cycle trial), and the opt-in
`tests/clab/test_link_failure_methodology.py`, which drives a real
containerlab fabric.
