# Impairments Seam

An impairment is a declared, timed change to a fabric during a run, such
as a link taken down or a GPU power-capped, with a restore that survives a
killed run. Core owns *when* and *whether*: triggers, the restore ledger,
recovery. An adapter owns only *how*: apply one change, undo it, and check
it was undone. This page builds an adapter of its own and tests it; for
declaring impairments on a run, see [Impairing a Run](../guides/impairments.md).

## What core calls, and when {#lifecycle}

Users declare impairments in a YAML file passed to `fabricgym run
--impairments`, or in a list given to `trials.run(impairments=...)`; the
fields are in the [Impairments File](../config/impairments.md) reference.
For each declaration whose `kind:` names your adapter:

1. **Validation, offline.** `validate(spec, topology)` checks the
   declaration's `target` and `params` against the deployed topology and
   returns error strings. Core checks the trigger against your
   `actuation_fidelity_s`.
2. **Preflight, read-only.** If the definition has one,
   `preflight(spec, ctx)` checks the live targets. It never changes
   anything.
3. **Session start.** `adapter_factory(spec, ctx)` builds one adapter per
   declaration.
4. **Each firing.** Core calls `prepare()`, then `restore_spec()`, writes
   that to the fabric's ledger, and only then calls `inject()`. When the
   hold ends, or the trial or run that anchored it ends, it calls
   `restore()` then `verify()`, and clears the ledger entry when both
   succeed. If `inject()` raises, core restores.
5. **After a crash.** [`fabricgym impairments
   recover`](../cli/impairments.md#impairments-recover) reads the ledger
   in a later process, rebuilds each adapter with
   `from_restore_spec(restore_spec, credential_store)`, and calls
   `restore()` and `verify()`.

An adapter never reads the clock, watches events or touches the ledger.

## The adapter {#adapter}

An adapter satisfies the [Impairment][fabricgym.impairments.Impairment]
protocol: `inject()`, `restore()`, `verify()` and `restore_spec()`, plus
`prepare()` when it has prior state to read. Each action returns an
[ActionRecord][fabricgym.impairments.ActionRecord] of wall-clock
nanoseconds, which core stores and compares with telemetry.

Three rules make the restore guarantee hold:

- **`restore()` is idempotent.** Recovery may call it on a target that
  was already restored before the crash.
- **`restore_spec()` is self-sufficient.** It returns, as JSON-ready data,
  everything another process needs to restore: the target, and the state
  to return to.
- **Restore returns to the prior state, read before inject.** Read it in
  `prepare()`, without changing anything. Never restore to an assumed
  default.

An action that spans several targets, such as a rack's hosts, acts on all
of them and records each in the record's `per_target`. When any target
fails, raise [ActionFailed][fabricgym.impairments.ActionFailed] with that
record once every target has finished: core stores it in the firing's
record, so the targets that succeeded stay on file next to the one that
failed.

The example caps a switch's rate. `SHAPER` stands in for the device: a
real adapter would read and set the rate over SSH or the device's API,
with credentials from `ctx.credential_store`.

```python {caption="acme_ratecap/adapter.py"}
import time

from fabricgym.impairments import ActionRecord

SHAPER = {"leaf1": 100}  # stands in for each switch's rate limit, in Gbps


class RateCap:
    def __init__(self, node: str, gbps: int | None, prior: int | None = None):
        self.node, self.gbps, self.prior = node, gbps, prior

    @classmethod
    def from_spec(cls, spec, ctx):
        return cls(spec.target["node"], spec.params["gbps"])

    @classmethod
    def from_restore_spec(cls, data, credential_store):
        return cls(data["node"], None, prior=data["prior"])

    def prepare(self):
        self.prior = SHAPER[self.node]

    def restore_spec(self):
        return {"node": self.node, "prior": self.prior}

    def _set(self, gbps: int, detail: str) -> ActionRecord:
        started = time.time_ns()
        SHAPER[self.node] = gbps
        return ActionRecord(started_ns=started, completed_ns=time.time_ns(), detail=detail)

    def inject(self):
        return self._set(self.gbps, f"capped at {self.gbps} Gbps")

    def restore(self):
        return self._set(self.prior, f"back to {self.prior} Gbps")

    def verify(self):
        started = time.time_ns()
        if SHAPER[self.node] != self.prior:
            raise RuntimeError(f"{self.node} is at {SHAPER[self.node]} Gbps, not {self.prior}")
        return ActionRecord(started_ns=started, completed_ns=time.time_ns())
```

`verify()` here checks once. A real device may take time to settle, so a
real `verify()` polls until the prior state shows or its own timeout
passes, and raises then.

## The definition {#definition}

The entry point names an
[ImpairmentDefinition][fabricgym.impairments.ImpairmentDefinition]. Its
`name` is the `kind:` users write:

```python {caption="acme_ratecap/adapter.py (continued)"}
from fabricgym.impairments import ImpairmentDefinition


def validate(spec, topology):
    errors = []
    if spec.target.get("node") not in {n.name for n in topology.nodes}:
        errors.append(f"target.node {spec.target.get('node')!r} is not in the topology")
    gbps = spec.params.get("gbps")
    if not isinstance(gbps, int) or gbps < 1:
        errors.append("params.gbps must be a positive integer")
    return errors


rate_cap_definition = ImpairmentDefinition(
    vendor="acme",
    name="rate-cap",
    description="Cap a switch's rate, then restore the rate it had.",
    actuation_fidelity_s=0.05,
    verify_timeout_s=5.0,
    validate=validate,
    adapter_factory=RateCap.from_spec,
    from_restore_spec=RateCap.from_restore_spec,
)
```

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.impairments"]
rate-cap = "acme_ratecap.adapter:rate_cap_definition"
```

::: defs
`actuation_fidelity_s`
: A bound, in seconds, from an `inject()` or `restore()` call to the
  effect being in place. Validation rejects a trigger whose `tolerance`
  is smaller than this plus its anchor's fidelity. Measure it; do not
  guess low.

`verify_timeout_s`
: How long `verify()` may take. Core does not enforce it, so the adapter
  must.

`validate`
: Offline checks only; it must not touch the fabric.

`preflight`
: Optional read-only checks against the live targets, given the same
  [ImpairmentContext][fabricgym.impairments.ImpairmentContext] as the
  factory. Facts it reads can go in `ctx.facts` for the adapters.
:::

An adapter may also define `audit(record, otel)`, called once per firing
when the session closes, to check the firing against the run's own
telemetry. It reports through `ctx.warn` and never raises into the run.

A declaration then uses the kind:

```yaml {caption="impairments.yaml"}
impairments:
  - name: slow-leaf
    kind: rate-cap
    target: {node: leaf1}
    params: {gbps: 10}
    trigger:
      anchor: {kind: trial_start}
      offset: 0.5
      hold: 2.0
      tolerance: 0.25
```

## Where an adapter ships {#where}

| The adapter needs | Ship it in |
|---|---|
| Only FabricGym's own executors (Docker, SSH) and a standard tool | Core, like `clab-link`, `clab-rate`, `gpu-power-cap` and `gpu-clock-lock` |
| A third-party API that a workload plugin already wraps | That workload plugin, beside its workload |
| A third-party API no workload plugin wraps | A plugin of its own, holding only the impairment |

One distribution can register under both `fabricgym.workloads` and
`fabricgym.impairments`.

## Test it {#test}

The first test walks the adapter through what core does, in the same
order, including recovery by a fresh adapter built from the restore spec
alone. It uses only the public API:

```python {caption="tests/test_ratecap.py"}
import json

from fabricgym.fabric import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
    NodeRole,
)
from fabricgym.impairments import Anchor, ImpairmentContext, ImpairmentSpec, Trigger

leaf = DeployedNode(
    name="leaf1",
    role=NodeRole.LEAF,
    tier=0,
    profile="sonic-leaf",
    kind="sonic",
    nos_version="any",
    control_address="leaf1",
    interfaces=[],
    executor=ExecutorConfig(type="docker", container_id="leaf1"),
)
TOPOLOGY = DeployedTopology(
    name="one-leaf", state=DeploymentState.DEPLOYED, platform="containerlab", nodes=[leaf], links=[]
)
SPEC = ImpairmentSpec(
    name="slow-leaf",
    kind="rate-cap",
    target={"node": "leaf1"},
    params={"gbps": 10},
    trigger=Trigger(anchor=Anchor(kind="trial_start"), tolerance=0.25),
)


def test_validate_names_each_problem():
    assert validate(SPEC, TOPOLOGY) == []
    bad = SPEC.model_copy(update={"target": {"node": "leaf9"}, "params": {"gbps": 0}})
    assert len(validate(bad, TOPOLOGY)) == 2


def test_a_crashed_run_is_restored_from_the_ledger_alone():
    adapter = rate_cap_definition.adapter_factory(SPEC, ImpairmentContext(topology=TOPOLOGY))
    adapter.prepare()
    ledger_entry = json.loads(json.dumps(adapter.restore_spec()))  # as stored
    adapter.inject()
    assert SHAPER["leaf1"] == 10

    # The run dies here. A later process has only the ledger entry.
    recovered = rate_cap_definition.from_restore_spec(ledger_entry, None)
    recovered.restore()
    recovered.restore()  # idempotent
    recovered.verify()
    assert SHAPER["leaf1"] == 100


test_validate_names_each_problem()
test_a_crashed_run_is_restored_from_the_ledger_alone()
```

The second runs the adapter under core's own scheduler, through
[trials.run][fabricgym.trials.run] with a trial function that records the
rate it sees. It needs no lab and no installation: the trial drives no traffic,
and `ledger_dir` names the fabric directory whose `impairments/` holds the
ledger. Without it the ledger goes where the installation's fabric paths say,
and the call raises when there is no installation.

```python {caption="tests/test_ratecap.py (continued)"}
import tempfile
from pathlib import Path

from fabricgym import trials
from fabricgym._domain.impairments.registry import default_registry


def test_the_cap_holds_for_each_trial_and_is_restored():
    default_registry.register(rate_cap_definition)
    seen = []

    def trial(ctx):
        seen.append(SHAPER["leaf1"])
        return {"jct_seconds": 0.01}

    with tempfile.TemporaryDirectory() as ledger_dir:
        result = trials.run(
            trial,
            topology=TOPOLOGY,
            repetitions=3,
            impairments=[SPEC],
            ledger_dir=Path(ledger_dir),
        )

    assert seen == [10, 10, 10]
    assert SHAPER["leaf1"] == 100
    assert [r["inject"]["detail"] for r in result.impairments] == ["capped at 10 Gbps"] * 3


test_the_cap_holds_for_each_trial_and_is_restored()
```

`fabricgym.impairments` has no `register` function yet, so the test adds the
definition to the registry through a private module; an installed plugin
is found through its entry point instead. Under pytest, drop the calls at
the end of each block.
