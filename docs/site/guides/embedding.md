---
nav-order: 8
---
# Embedding FabricGym in a Test Framework

A test framework that already owns its devices and its traffic, such as a
pytest suite or sonic-mgmt, can use FabricGym from Python instead of the
`fabricgym` command. The test keeps its own traffic code; FabricGym
repeats it, computes statistics, collects switch telemetry around it, and
stores the run where `fabricgym results` and the reports find it.

This guide covers the pieces an embedding needs, in the order a fixture
sets them up: a deployed topology, the trial loop, storage, telemetry, and
a pytest example that puts them together. Every name here is public; see
[Stability and Releases](../contributing/stability.md) for what each one
promises.

## What you need from FabricGym {#pieces}

| Piece | Public name | Stability |
|---|---|---|
| The fabric under test | [DeployedTopology][fabricgym.fabric.DeployedTopology], [BoundTopology][fabricgym.fabric.BoundTopology], [CredentialStore][fabricgym.fabric.CredentialStore] | stable |
| A pre-flight check of the lab | [node_executors][fabricgym.fabric.node_executors], [verify_drift][fabricgym.fabric.verify_drift] | stable |
| The trial loop | [trials.run][fabricgym.trials.run], [TrialContext][fabricgym.trials.TrialContext], [TrialRunResult][fabricgym.trials.TrialRunResult] | stable |
| Where results go | [FileSystemRepository][fabricgym.trials.FileSystemRepository] | stable |
| Switch telemetry | [TelemetrySession][fabricgym.telemetry.TelemetrySession], [CollectorSettings][fabricgym.telemetry.CollectorSettings], [TelemetryConfig][fabricgym.telemetry.TelemetryConfig] | stable |
| A methodology's steps, one per test case (see [Methodologies Seam](../seams/methodologies.md#embed)) | [Embedded][fabricgym.methodologies.Embedded] | experimental |

Import each subject as a namespace: `from fabricgym import fabric, trials`.
Nothing under `fabricgym._*` is public, and a framework that imports it
can break on any release.

## The deployed topology {#topology}

`trials.run` takes a `DeployedTopology`: the record `fabricgym fabric
deploy` writes under `fabric/deployed/`, with each node's address, kind
and executor. Build and deploy the fabric with the CLI, as in
[The Fabric Lifecycle](fabric.md), then load the file in the fixture:

```python {.illustrative caption="Loading the records a deploy wrote"}
from pathlib import Path

from fabricgym import fabric

deployed = fabric.DeployedTopology.load_yaml(Path("fabric/deployed/leafspine.yaml"))
bound = fabric.BoundTopology.load_yaml(Path("fabric/bound/leafspine.yaml"))
credentials = fabric.CredentialStore.load_yaml(Path("fabric/credentials/lab.yaml"))
```

`trials.run` uses the topology for telemetry and for the run's tags; the
trial itself addresses its own endpoints. To check that the lab still
matches the design before a session starts, open the executors and run the
drift check. It raises [DriftError][fabricgym.fabric.DriftError] on a
wrong hostname or a missing LLDP neighbour:

```python {.illustrative caption="A pre-flight drift check"}
with fabric.node_executors(bound, credentials) as (executors, adapters):
    fabric.verify_drift(bound, executors, adapters)
```

## The trial loop {#trials}

A *trial* is a callable that runs once and returns a flat mapping of
metric names to numbers. Declare one parameter to receive a
`TrialContext`, which carries `ctx.repetition` and `ctx.save_artifact()`.

```python {.illustrative caption="A trial and the loop around it"}
from fabricgym import trials
from fabricgym.trials import FileSystemRepository, TrialContext


def one_trial(ctx: TrialContext) -> dict[str, float]:
    gbps, seconds, capture = send_traffic()  # the framework's own code
    ctx.save_artifact(f"capture-rep{ctx.repetition}", capture)
    return {"jct_seconds": seconds, "throughput_gbps": gbps}


result = trials.run(
    one_trial,
    topology=deployed,
    repetitions=10,
    storage=FileSystemRepository(results_root=Path("/srv/results").resolve()),
)
assert result.stats["throughput_gbps"].mean > 90.0
```

- **`jct_seconds` is reserved.** It drives adaptive sampling
  (`adaptive_sampling=True` stops once its coefficient of variation is
  under `cv_threshold`), and wall-clock time is used when a trial does
  not return it.
- **Every trial should return the same keys**, each a number or `None`.
- **The result** carries the stored `RunResults`, a `TrialStats` per
  metric, the raw samples, handles to saved artifacts, and a record of
  each impairment that fired.
- A trial that raises fails the run with `WorkloadError`.

The full contract, every argument and every exception, is on the
[trials.run][fabricgym.trials.run] reference page.

## Storage: results are discarded by default {#storage}

> [!WARNING]
> `storage` defaults to `None`, and **`None` keeps nothing**: no run
> directory, no manifest, artifacts in temporary space, and nothing for
> `fabricgym results` to show. FabricGym logs a warning when it happens.
> Pass a repository for every run you want to keep.

| `storage=` | Where the run goes |
|---|---|
| `None` (the default) | memory only |
| `FileSystemRepository()` | the standard results tree, interleaved with CLI runs: `FABRICGYM_RESULTS_ROOT`, else the `results.base_dir` setting, else `<workspace>/results` |
| `FileSystemRepository(results_root=path)` | a results tree of your own. Give an absolute path: a relative one resolves against the working directory when it is used |

With either repository, artifacts land inside the run directory, and a
run that fails before writing its manifest is removed if empty, or moved
to the debug root if it has content. The run is named by a generated
`run_id` in the CLI's format unless you pass one.

## Running without an installation {#no-installation}

A framework often runs where nobody ran `fabricgym setup`. `trials.run`
then needs two things passed in that it would otherwise read from the
installation:

- `ledger_dir`: the directory for the impairment ledger
  (`<ledger_dir>/impairments/<fabric name>.yaml`). Every run checks it for
  impairments an earlier run left applied, whether or not this run
  declares any. Without `ledger_dir` and without an installation, the run
  raises `NoInstallationError`.
- `settings`: the [OtelSettings][fabricgym.trials.OtelSettings], only
  when you pass `otel=True` for a per-run OTLP collector.

`tests/unit/application/test_trials_no_installation.py` pins this
contract.

## Switch telemetry {#telemetry}

[Telemetry](telemetry.md) describes the stack: collectors feeding
Prometheus, range-queried into the run directory when the run ends. An
embedding opens it with a `TelemetrySession`, which checks the stack,
starts each telemetry source the topology's nodes declare, and waits until
every node has fresh data in Prometheus.

```python {.illustrative caption="A telemetry session around a test session"}
from fabricgym.telemetry import TelemetrySession, TelemetryUnavailableError

try:
    with TelemetrySession(deployed, credentials) as session:
        run_the_tests()
        session.refresh()  # after a switch reboot reassigns counter ids
        run_the_tests()
except TelemetryUnavailableError as exc:
    pytest.skip(f"no telemetry stack: {exc}")
```

- **`TelemetryUnavailableError`** means the stack is not there. A caller
  may turn it into a skip. Any later failure is a plain `TelemetryError`
  and should fail the run.
- **Every node, every declared source.** `open()` gates each node on each
  source its kind mapping declares, and raises `TelemetryError` when every
  node declares `none`, because nothing would be recorded. The topology
  must have been built with telemetry declarations (`fabric build`).
- **Refresh after a reboot.** A reboot reassigns a SONiC switch's counter
  ids, so the subscriptions go stale until `refresh()`, which returns
  nothing and raises on failure. The freshness check fails loudly if it is
  forgotten.
- **Closing** stops the collectors this session started. An attached
  collector with `lifecycle: always-on` is left running.

### Attached mode {#attached}

When the framework runs FabricGym inside a container whose `docker` CLI
talks to the host's daemon, as sonic-mgmt's test container does, FabricGym
cannot start a collector with a bind-mounted config. In *attached* mode
the collector and Prometheus are provisioned once on the host, from
`telemetry/attached/` (its `README.md` has the steps), and FabricGym only
rewrites the collector's config and restarts it by name.

```python {.illustrative caption="Attaching to a pre-provisioned collector"}
from pathlib import Path

from fabricgym.telemetry import CollectorSettings, TelemetrySession

collector = CollectorSettings(
    mode="attached",
    config_dir=Path("/srv/fabricgym-attached"),  # bind-mounted into the collector
    container_name="fabricgym-gnmic",
    exporter_url="http://192.0.2.10:9116/metrics",
)
session = TelemetrySession(
    deployed,
    credentials,
    collector=collector,
    prometheus_url="http://192.0.2.10:9090",
)
```

- `config_dir` is required in attached mode.
- `exporter_url` defaults to `http://localhost:9116/metrics`, and
  `prometheus_url` to `http://localhost:9090`. Inside a container,
  `localhost` is usually not the host the stack runs on, so set both.
- Prometheus is never reloaded in attached mode; its scrape interval is
  fixed when the stack is provisioned.
- One attached collector serves one session at a time. A second session
  rewrites the same config and replaces the first one's subscriptions.

The same settings can come from the `telemetry.collector` block of the
[configuration](configuration.md) instead.

### Telemetry in the run directory {#export}

A `TelemetrySession` collects into Prometheus. To get the run window
written into the run directory as `timeseries.parquet`, `trials.run`
needs both `telemetry` and `telemetry_manager`; with either missing,
telemetry is off for the run. A `TelemetrySession` can be the manager: it
implements the orchestrator's telemetry-manager protocol by delegation,
and the run leaves its collector to the session to stop.

```python {.illustrative caption="Handing the session to the trial loop"}
from fabricgym.telemetry import TelemetryConfig

result = trials.run(
    one_trial,
    topology=deployed,
    storage=repository,
    telemetry=TelemetryConfig(prometheus_url="http://192.0.2.10:9090"),
    telemetry_manager=session,
)
```

> [!WARNING]
> The end-of-run export queries the `prometheus_url` of the
> `TelemetryConfig` passed to `trials.run`, which defaults to
> `http://localhost:9090`, not the URL the session was given. Set it to
> the same Prometheus, or the export reads the wrong server. This is on
> [Known Limitations](../contributing/limitations.md).

Core's test suites do not exercise this combination, a `TelemetrySession`
passed as `telemetry_manager`, end to end. The run calls the session's
`ensure_running` and starts the telemetry sources again at its start, which
in attached mode restarts the collector once more.

## A pytest fixture {#pytest}

Put together, a `conftest.py` loads the records once per session, checks
for drift, keeps results in a tree of its own, and wraps the session in
telemetry. The test passes its own traffic as the trial.

```python {.illustrative caption="conftest.py and a test"}
from pathlib import Path

import pytest

from fabricgym import fabric, trials
from fabricgym.telemetry import (
    TelemetryConfig,
    TelemetrySession,
    TelemetryUnavailableError,
)

LAB = Path("/srv/lab")


@pytest.fixture(scope="session")
def lab():
    bound = fabric.BoundTopology.load_yaml(LAB / "fabric/bound/leafspine.yaml")
    deployed = fabric.DeployedTopology.load_yaml(LAB / "fabric/deployed/leafspine.yaml")
    credentials = fabric.CredentialStore.load_yaml(LAB / "fabric/credentials/lab.yaml")
    with fabric.node_executors(bound, credentials) as (executors, adapters):
        fabric.verify_drift(bound, executors, adapters)
    return deployed, credentials


@pytest.fixture(scope="session")
def telemetry(lab):
    deployed, credentials = lab
    try:
        # Managed stack. For attached mode, pass collector= and prometheus_url=
        # here, and the same URL to TelemetryConfig below.
        with TelemetrySession(deployed, credentials) as session:
            yield session
    except TelemetryUnavailableError as exc:
        pytest.skip(f"no telemetry stack: {exc}")


@pytest.fixture(scope="session")
def repository():
    return trials.FileSystemRepository(results_root=LAB / "results")


def test_all_to_all_throughput(lab, telemetry, repository):
    deployed, _ = lab

    def one_trial(ctx: trials.TrialContext) -> dict[str, float]:
        gbps, seconds = run_all_to_all()  # the framework's traffic
        return {"jct_seconds": seconds, "throughput_gbps": gbps}

    result = trials.run(
        one_trial,
        topology=deployed,
        name="all-to-all",
        repetitions=5,
        storage=repository,
        ledger_dir=LAB,
        telemetry=TelemetryConfig(),
        telemetry_manager=telemetry,
        tags={"suite": "nightly"},
    )
    assert result.stats["throughput_gbps"].mean > 90.0
```

The runs land in `/srv/lab/results/runs/`, so `fabricgym results list`
with `FABRICGYM_RESULTS_ROOT=/srv/lab/results` shows them, and reports can
be generated from them as from any CLI run; see
[Working with Results](results.md).

## Testing what reads the results {#testing}

Code that reads the runs a framework stores, such as a report or a
dashboard of your own, can be tested without a fabric.
[fabricgym.testing][fabricgym.testing] writes run directories in the
layout a real run commits: `finished_run` for a manifest with optional
time series and CSV artifacts, and `write_gauge`, `write_logs` and
`write_spans` for OpenTelemetry tables. The namespace is `experimental`.
