# Workloads Seam

A workload is the traffic a run measures: a set of flows, a traffic engine,
an application. The built-in `iperf3`, `traffic` and `connectivity`
workloads are plugins like any other; this page builds a small one of its
own, `acme.pairs`, and tests it; for running the built-ins, see
[Running Workloads](../guides/running-workloads.md).

## What core calls, and when {#lifecycle}

1. **At start-up**, `fabricgym run` loads every definition in the
   `fabricgym.workloads` entry-point group and adds one subcommand per
   workload: `fabricgym run pairs`, with one option per parameter the
   definition declares (`--streams`), beside the shared options every
   workload gets (`--topology`, `--message-sizes`, `--repetitions` and the
   rest; see [`fabricgym run`](../cli/run.md)).
2. **Before anything deploys**, core calls the definition's `preflight`,
   if it declares one: a check that needs no topology, such as whether the
   plugin's vendor packages are installed. It raises
   [WorkloadError][fabricgym.workloads.WorkloadError] to refuse the run.
3. **At run time**, core builds a [Workload][fabricgym.workloads.Workload]:
   the message sizes, the repetitions, and the plugin's own option values
   under `Workload.extra["acme.pairs"]`. It then builds one
   [RuntimeContext][fabricgym.workloads.RuntimeContext] and calls the
   definition's `runner_factory(ctx)` once.
4. **It calls `runner.run(workload, topology)` once**, with the deployed
   topology. The runner owns the loop over sizes and repetitions, and
   returns [WorkloadMetrics][fabricgym.workloads.WorkloadMetrics], or a
   [WorkloadResult][fabricgym.workloads.WorkloadResult] when it has
   process logs, raw samples or manifest entries to hand back as well.
5. **After the run**, core stores the metrics, promotes the declared
   artifacts into the manifest, and reports and `fabricgym artifacts diff`
   read the plugin's files through the descriptors on its definition.

A runner raises [WorkloadError][fabricgym.workloads.WorkloadError] when the
workload fails. It never touches telemetry, impairments or storage: core
runs those around it.

## The runner {#runner}

A runner is any object with `run(workload, topology)`: it satisfies the
[WorkloadRunner][fabricgym.workloads.WorkloadRunner] protocol by shape, so
it subclasses nothing. Its constructor takes the `RuntimeContext`; use the
fields you need (credentials, `artifacts_dir`, `plugin_dir`, the progress
hook, the run's OTLP collector, `run_id`) and ignore the rest.

The example sends between host pairs. Its `transfer` function stands in
for a real traffic engine, which would reach each host through its
`control_address` and send to its `fabric_ip`; here it computes the time a
100 Gbps link would take, so the page runs anywhere.

```python {caption="acme_pairs/workload.py"}
import pandas as pd

from fabricgym import workloads
from fabricgym.workloads import (
    ProgressEvent,
    RuntimeContext,
    WorkloadError,
    WorkloadMetrics,
    WorkloadResult,
)

QUALIFIED_NAME = "acme.pairs"


def transfer(src_ip: str, dst_ip: str, size_mb: float, streams: int) -> float:
    """Seconds to move size_mb from src to dst. A stand-in for a traffic engine."""
    return size_mb * 8 / 1000 / 100.0


class PairsRunner:
    def __init__(self, ctx: RuntimeContext):
        self.ctx = ctx

    def run(self, workload, topology):
        params = workload.extra.get(QUALIFIED_NAME, {})
        streams = params.get("streams", 1)
        hosts = workloads.endpoints(topology)
        unaddressed = [h.name for h in hosts if h.fabric_ip is None]
        if len(hosts) < 2 or unaddressed:
            raise WorkloadError(
                f"pairs needs two or more addressed hosts; unaddressed: {unaddressed}"
            )
        pairs = list(zip(hosts[0::2], hosts[1::2]))

        rows = []
        sizes = workload.message_sizes_mb
        for i, size in enumerate(sizes, 1):
            for rep in range(1, workload.repetitions + 1):
                self.ctx.progress(
                    ProgressEvent.of(
                        ("size", i, len(sizes), f"{size:g} MB"),
                        ("iteration", rep, workload.repetitions),
                    )
                )
                for src, dst in pairs:
                    seconds = transfer(src.fabric_ip, dst.fabric_ip, size, streams)
                    rows.append(
                        {
                            "pair": f"{src.name}->{dst.name}",
                            "size_mb": size,
                            "repetition": rep,
                            "seconds": seconds,
                            "gbps": size * 8 / 1000 / seconds,
                        }
                    )
        frame = pd.DataFrame(rows)

        manifest = {}
        if self.ctx.artifacts_dir is not None:
            frame.to_csv(self.ctx.artifacts_dir / "run_pairs.csv", index=False)
            manifest = {
                "plugins": {
                    QUALIFIED_NAME: {
                        "trials": [{"tag": "run", "files": {"pairs": "artifacts/run_pairs.csv"}}]
                    }
                }
            }
        metrics = WorkloadMetrics(
            jct_seconds=float(frame["seconds"].sum()),
            throughput_gbps=float(frame["gbps"].mean()),
            artifacts={"pair_count": str(len(pairs))},
        )
        return WorkloadResult(metrics=metrics, manifest_artifacts=manifest)
```

Read your options from `Workload.extra[<vendor.name>]`, always by the
qualified name: `Workload.kind` holds whatever name the user typed, short
or qualified.

## The definition {#definition}

The entry point names a [WorkloadDefinition][fabricgym.workloads.WorkloadDefinition]:

```python {caption="acme_pairs/workload.py (continued)"}
from fabricgym.workloads import (
    ArtifactSpec,
    DiffSpec,
    LineSpec,
    WorkloadCapability,
    WorkloadCategory,
    WorkloadDefinition,
    WorkloadParam,
)

workload_definition = WorkloadDefinition(
    vendor="acme",
    name="pairs",
    description="Timed transfers between host pairs",
    provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
    params=[
        WorkloadParam(name="streams", type=int, default=1, help="Parallel streams per pair"),
    ],
    runner_factory=PairsRunner,
    artifacts=[ArtifactSpec(slug="pair_count", name="Host pairs", show_in_results_show=True)],
    chart_specs=[
        LineSpec(
            title="Throughput by message size",
            source_key="pairs",
            x="size_mb",
            y="gbps",
            color_by="pair",
        )
    ],
    diff_specs=[
        DiffSpec(source_key="pairs", group_by=["pair"], label_template="{pair}", agg="mean")
    ],
    event_fidelity={"size": 0.1, "iteration": 0.1},
)
```

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.workloads"]
pairs = "acme_pairs.workload:workload_definition"
```

Fields worth knowing beyond the obvious:

::: defs
`params`
: Each [WorkloadParam][fabricgym.workloads.WorkloadParam] becomes a
  `fabricgym run pairs` option. `default=...` (Ellipsis) makes it
  required; a `bool` becomes a `--name/--no-name` toggle; a `dict` takes
  the path of a YAML file.

`min_endpoints`
: Fewest hosts the workload runs on (default 2). Run validation
  rejects a smaller topology; 0 accepts a topology with no hosts.

`requires_l3_addressing`
: True (the default) when the runner sends to host IPs. Core then refuses
  to run it on a platform with `addressing.source: none`. Set it False
  when the workload programs its own addressing at run time.

`requires_topology` and `shared_overrides`
: Make `--topology` optional, or hide shared options such as
  `--message-sizes`; see [ParamOverride][fabricgym.workloads.ParamOverride].

`event_fidelity`
: How late, in seconds, the workload reports each progress level. An
  impairment trigger may anchor only on a level listed here. See
  [Choosing `event_fidelity`](#event-fidelity).
:::

### Choosing `event_fidelity` {#event-fidelity}

An impairment trigger can wait for a progress level instead of a fixed
time: "take the link down 2 s into message size 3". Core cannot see your
loop. It sees only your `ctx.progress` calls, and stamps each one with the
time it arrives. `event_fidelity` is your promise about the gap: for each
level label, the most seconds that can pass between the real boundary,
when the step starts, and the `ctx.progress` call that reports it.

What core does with the number:

- **A trigger on a level you do not list is refused** before the run
  starts: "the workload does not report 'size' (no event_fidelity)". An
  empty mapping, the default, allows only the lifecycle anchors:
  `run_start`, plus `trial_start` and `trial_end` on callback runs.
- **The number sets the tightest tolerance a trigger may ask for.**
  Validation adds your level's fidelity to the impairment adapter's
  `actuation_fidelity_s` and refuses a trigger whose `tolerance` is
  smaller, naming all three numbers. The built-in `clab-link` adapter
  declares 0.15 s, so with `"size": 0.1` a trigger on `size` needs a
  tolerance of at least 0.25 s. Lifecycle anchors count 0.005 s.
- **It changes nothing at run time.** The firing is scheduled `offset`
  seconds after your event arrives, and its recorded deviation is measured
  from that schedule.

So the cost of a wrong number is not symmetric:

| Declared | Effect |
|---|---|
| Too high | Safe. Triggers that ask for a tighter tolerance are refused, and the user widens the tolerance |
| Too low | Validation passes, and the impairment lands later in your loop than the user was promised. The run's record does not show it: the deviation is measured from when your event arrived, not from the real boundary |
| Missing | Triggers on that level are refused |

To keep the number small and true:

- **Report at the start of a step, before its work,** as the example's
  runner does: the event for size 2, iteration 1 is sent before the first
  transfer of that iteration.
- **Call `ctx.progress` from the loop itself.** A runner that learns of
  progress by polling a child process declares at least its poll
  interval, plus the time to read and parse what it polled.
- **Measure it.** Time the gap between the boundary and the call in an
  integration test on real hardware, and declare the worst case you saw,
  with margin.
- **Keep labels stable.** The label is what users write in `anchor.kind`
  and `anchor.match`; renaming one breaks their impairment files.

A level you list but never report leaves its trigger waiting: the run
records "never fired: its anchor did not arrive" and lists it in the
manifest's warnings. The anchor's matching rules, from the
[Anchor][fabricgym.impairments.Anchor] model: it fires each time its level
takes a new value while every key in `match` holds, and a periodic trigger
on a progress level must name that level in `match`.

## The addressing view {#addressing}

`workloads.endpoints(topology)` gives one
[WorkloadEndpoint][fabricgym.workloads.WorkloadEndpoint] per host,
describing its first interface. A runner that needs every NIC of a
multi-rail host reads `topology.nodes` itself, and checks an interface's
address with `iface.has_l3()`, never by testing `ip`.

On a platform that does not manage interface addresses
(`addressing.source: none`, an L2-only lab), deployed interfaces carry no
`ip`. When the fabric declares a scheme anyway, per-link addresses or an
SVI gateway, `topology.addressing` carries it as a
[DeclaredAddressing][fabricgym.fabric.DeclaredAddressing], and is None
otherwise. A runner that programs endpoint addresses at run time should
check its plan against it and fail before sending anything, naming each
port that disagrees:

```python
import ipaddress

from fabricgym.fabric import DeclaredAddressing, DeclaredLinkAddress, DeclaredSvi


def check_plan(plan: dict[tuple[str, str], str], addressing: DeclaredAddressing | None):
    """plan maps (node, interface) to the IP the runner will program."""
    if addressing is None:
        return []
    problems = []
    for (node, iface), ip in plan.items():
        declared = addressing.link_for(node, iface)
        if declared is not None and declared.ip != ip:
            problems.append(f"{node}:{iface} plans {ip}, the fabric declares {declared.ip}")
        gateways = [svi.subnet() for svi in addressing.svis]
        if gateways and not any(ipaddress.ip_address(ip) in net for net in gateways):
            problems.append(f"{node}:{iface} plans {ip}, outside every SVI subnet")
    return problems


declared = DeclaredAddressing(
    links=[DeclaredLinkAddress(node="host1", interface="eth1", ip="192.0.2.1", prefix_len=24)],
    svis=[DeclaredSvi(node="leaf1", vlan=10, ip="192.0.2.254", prefix_len=24, tagged=False)],
)
assert check_plan({("host1", "eth1"): "192.0.2.1"}, declared) == []
assert check_plan({("host1", "eth1"): "198.51.100.1"}, declared) == [
    "host1:eth1 plans 198.51.100.1, the fabric declares 192.0.2.1",
    "host1:eth1 plans 198.51.100.1, outside every SVI subnet",
]
```

## Progress reporting {#progress-reporting}

`ctx.progress` is the one progress API a runner sees. It defaults to a
no-op, so a runner that never calls it runs silently. A runner that opts in
emits a [ProgressEvent][fabricgym.workloads.ProgressEvent] of one or more
[ProgressLevel][fabricgym.workloads.ProgressLevel]s, outermost first, as
the example does. Every level needs `total >= 1` and
`0 <= current <= total`; the event raises `ValueError` at construction
otherwise. A single level with `total=1` and a `detail` string reports a
setup phase that has no counts:

```python
ProgressEvent.of(("trial", 1, 1, "configuring test ports"))
```

- **Progress is a side channel.** Core drops a malformed event with one
  `progress_event_invalid` warning per reason, and swaps a renderer that
  raises for a silent one. Neither can change an exit code, a metric or
  an artifact.
- **ETA is observed, not declared.** Core times each level's steps (the
  median of the last 8) and, separately, the gap when an outer level
  advances and the inner one resets (the median of the last 4). An outer
  level's ETA counts both, which matters for a sweep whose per-size setup
  is expensive. The plugin supplies no hint.
- **Display.** `--progress auto` (the default, or `progress:` under
  `workload_defaults` in [`fabricgym.yaml`](../config/fabricgym-yaml.md))
  draws a bar on stderr when stderr is a terminal, and otherwise logs one
  `workload_progress` line per event with the run's other log lines, such
  as `size=3/5(8 MB) iteration=7/20 eta_iteration=52`. `bar`, `log` and
  `off` force a mode; `-q` turns it off.

Progress is in flight only: it is not stored with the results or sent to
telemetry. It does reach impairments, which is what `event_fidelity` is
for.

## Stopping early {#cancel}

When a run's impairment fails to fire on its trigger, the run fails at its
end whatever the workload does, so a runner that can stop mid-flight should.
It registers a hook once, with `ctx.on_cancel(hook)`, and core calls
`hook(reason)` at most once, `reason` being the impairment's error:

- **The hook only signals.** It runs on the impairments' thread, so it sets
  an event or signals a child process and returns; the runner's own thread
  does the stopping.
- **The runner then raises.** Any `Exception` will do. The run fails with
  the impairment's error, chained from the runner's, exactly as it would
  have at the end.
- **Ignoring it is safe.** The default accepts the hook and never calls it,
  and a runner that registers none runs to the end and fails there.

## Artifact descriptors {#plugin-artifact-descriptors}

A plugin's own output reaches `results show`, reports and
`fabricgym artifacts diff` through descriptors on its definition. **The
plugin describes; core renders.** A plugin never supplies code that draws
a chart or computes a diff, and never imports a plotting library.

| Field | Descriptor | Read by |
|---|---|---|
| `artifacts` | [ArtifactSpec][fabricgym.workloads.ArtifactSpec] | Values the runner puts in `WorkloadMetrics.artifacts`. Core stores each as `<vendor.name>.<slug>` in the manifest, and [`results show`](../cli/results.md#results-show) prints those marked `show_in_results_show`. A value with no matching spec is dropped with a warning. |
| `chart_specs` | a [ChartSpec][fabricgym.workloads.ChartSpec]: `LineSpec`, `BarSpec`, `CdfSpec`, `HeatmapSpec`, `ScatterSpec`, `GroupedBarSpec`, `TableSpec`, `ExpandableTableSpec` | The `fabricgym.workload_diagnostics` report, one figure per spec per trial. |
| `diff_specs` | [DiffSpec][fabricgym.workloads.DiffSpec] | [`fabricgym artifacts diff <a> <b> --metric X`](../cli/artifacts.md#artifacts-diff) |

Chart and diff descriptors read files the runner writes into
`ctx.artifacts_dir` and lists in its manifest block,
`plugins.<vendor.name>.trials`: one entry per trial, a `tag` and a
`files` map from a *kind* to a path relative to the run directory. A
descriptor's `source_key` names the kind. A run with no such block falls
back to files named `artifacts/<tag>_<kind>.csv`. A plugin with no
descriptors, or a run without its files, is skipped silently; a declared
column the file lacks fails at render time, naming what is missing.

The price of data over code is a ceiling on what a chart can show. The
answer to a chart no descriptor can express is a new descriptor in core,
not a plugin-side hook.

## The callback workload {#callback-workload}

`fabricgym.callback` is the built-in workload behind
[trials.run][fabricgym.trials.run]: it runs a caller's own per-trial
function under FabricGym's trial loop. Reach for it instead of a plugin
when the traffic setup belongs to one test rather than a reusable engine.
How it differs from a plugin:

- **It has no entry point.** A function cannot arrive through CLI flags,
  so `trials.run()` registers the definition itself, and there is no
  `fabricgym run callback`.
- **It needs no endpoints.** It declares `min_endpoints=0` and
  `requires_l3_addressing=False`, since the function drives its own
  traffic, so a switch-only topology is enough.
- **It reports progress** as one `trial` level, and its
  `trial_start` and `trial_end` events are impairment anchors too.
- **It keeps the numbers.** Per-metric statistics and raw samples go into
  the manifest under `plugins."fabricgym.callback"`, beside the
  wall-clock window of each trial.

## Test it {#test}

Two tests cover the plugin without a lab. The first calls the runner the
way core does, against a topology built in memory, and captures progress
through the context:

```python {caption="tests/test_pairs.py"}
from pathlib import Path

from fabricgym.fabric import (
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
    NodeRole,
)
from fabricgym.workloads import Workload


def host(name: str, ip: str) -> DeployedNode:
    return DeployedNode(
        name=name,
        role=NodeRole.HOST,
        tier=-1,
        profile="linux-host",
        kind="linux",
        nos_version="any",
        fabric_ip=ip,
        control_address=name,
        interfaces=[DeployedInterface(name="eth1", peer="leaf1", peer_port=f"e{name[-1]}")],
        executor=ExecutorConfig(type="docker", container_id=name),
    )


TOPOLOGY = DeployedTopology(
    name="two-hosts",
    state=DeploymentState.DEPLOYED,
    platform="containerlab",
    nodes=[host("host1", "192.0.2.1"), host("host2", "192.0.2.2")],
    links=[],
)


def test_runner_times_each_pair_and_reports_progress(tmp_path: Path):
    events = []
    ctx = RuntimeContext(artifacts_dir=tmp_path, progress=events.append)
    workload = Workload(
        kind="pairs",
        message_sizes_mb=[1, 8],
        repetitions=2,
        extra={"acme.pairs": {"streams": 4}},
    )
    result = workload_definition.runner_factory(ctx).run(workload, TOPOLOGY)

    assert result.metrics.throughput_gbps == 100.0
    assert result.metrics.artifacts == {"pair_count": "1"}
    assert (tmp_path / "run_pairs.csv").is_file()
    assert [e.levels[0].current for e in events] == [1, 1, 2, 2]
```

The second uses [fabricgym.testing][fabricgym.testing] to build a finished
run holding the plugin's file, then renders the diagnostics report over it,
which proves the chart descriptor matches the columns the runner writes:

```python {caption="tests/test_pairs.py (continued)"}
from fabricgym import reporting, testing, workloads


def test_chart_spec_renders_from_a_stored_run(tmp_path: Path):
    workloads.register(workload_definition)
    ctx = RuntimeContext(artifacts_dir=tmp_path)
    workload = Workload(kind="pairs", message_sizes_mb=[1, 8], repetitions=1)
    workload_definition.runner_factory(ctx).run(workload, TOPOLOGY)

    run_dir = testing.finished_run(
        tmp_path / "results",
        "run-1",
        tags={"workload": "acme.pairs", "fabric": "two-hosts"},
        artifacts={"run_pairs": pd.read_csv(tmp_path / "run_pairs.csv")},
    )
    report = reporting.load_report("fabricgym.workload_diagnostics")
    result = reporting.generate(
        report, [reporting.StoredRun.from_dir(run_dir)], output_dir=tmp_path / "out"
    )
    assert "Throughput by message size" in result.html_path.read_text()
```

Under pytest, `tmp_path` is the fixture. This page calls them directly:

```python
for test in (
    test_runner_times_each_pair_and_reports_progress,
    test_chart_spec_renders_from_a_stored_run,
):
    Path(test.__name__).mkdir()
    test(Path(test.__name__))
```

`workloads.register` adds the definition to the running process, which is
what a test needs; an installed plugin is found through its entry point
instead.

### Testing an anchor {#test-anchor}

An impairment anchored on your progress fires only if your runner reports
the level, with the values the trigger names. Core's trigger machinery is
not public, but what it reads is: for each `ctx.progress` call, a mapping
from each level's `label` to its `current`. A unit test captures that
mapping from the runner and checks a trigger against it, without a lab:

```python {caption="tests/test_pairs.py (continued)"}
from fabricgym.impairments import Anchor, Trigger

# "Fire at the first iteration of the second message size."
TRIGGER = Trigger(anchor=Anchor(kind="size", match={"size": 2}), hold=1.0, tolerance=0.5)


def test_the_size_anchor_is_reported(tmp_path: Path):
    seen = []

    def record(event):
        seen.append({level.label: level.current for level in event.levels})

    ctx = RuntimeContext(artifacts_dir=tmp_path, progress=record)
    workload = Workload(kind="pairs", message_sizes_mb=[1, 8, 64], repetitions=3)
    workload_definition.runner_factory(ctx).run(workload, TOPOLOGY)

    anchor = TRIGGER.anchor
    assert anchor.kind in workload_definition.event_fidelity
    matching = [levels for levels in seen if all(levels.get(k) == v for k, v in anchor.match.items())]
    assert {levels[anchor.kind] for levels in matching} == {2}
    assert matching[0] == {"size": 2, "iteration": 1}


Path("anchor").mkdir()
test_the_size_anchor_is_reported(Path("anchor"))
```

The assertions say: the level is declared, the matching events all carry
the anchored value, and the first of them is the step the user meant.
They do not show how late the event comes; that is the measurement in
[Choosing `event_fidelity`](#event-fidelity).

The firing itself is exercised only by a run. On a containerlab fabric,
declare a `clab-link` impairment anchored on your level, run
`fabricgym run <workload> -t <fabric> --impairments <file>`, and read the
firing back from the run directory's `impairments.json`, as described in
[Impairing a Run](../guides/impairments.md). Core's containerlab tests
of a firing, in `tests/clab/test_impairments_clab.py`, show how to read one
back; they anchor on `trial_start` through `trials.run`, and no core test
fires an impairment on a workload's progress level end to end.

## Reference implementations {#reference}

The built-in workloads are complete examples:
`fabricgym/_infrastructure/workloads/iperf3.py` (bandwidth),
`traffic.py` (five patterns on one flow engine, `flows.py`),
`connectivity.py` (a pass or fail check per pair) and `callback.py` (the
trial loop).
