---
nav-order: 7
---
# Telemetry

A run collects telemetry two ways:

- **Pulled node metrics.** A Prometheus stack, run with Docker Compose
  from `telemetry/`, scrapes collectors that read the fabric's nodes: gNMI
  for switches that serve it, and kernel interface counters for
  containerlab nodes. Prometheus listens on `localhost:9090`; the URL is
  configurable. At the end of each run, the run's window is exported to
  `timeseries.parquet` in the run directory.
- **Pushed OpenTelemetry data.** Every `fabricgym run` starts its own OTLP
  collector, and a workload that speaks OpenTelemetry sends its metrics, logs
  and traces there. The collector writes them into the run directory, under
  `telemetry/otel/`, as Parquet tables queryable with any
  Parquet-aware SQL tool.
  From Python, `trials.run(otel=True)` starts one.

You rarely manage either yourself: each `run` starts the stack as needed and
leaves it running for the next run. The collectors that feed it run only
while a run does: the run starts each and removes it when it ends, however
it ends, so no gNMI subscription stays open on the switches. After a run,
Prometheus keeps the run's history but gets no new samples.

One gNMI collector and one stack fit on a host, because their ports are
fixed. If another user's are running, a run or `telemetry start` stops and
names that user instead of taking them over.

## What a run expects to record

Each node's kind mapping, on the platform it is deployed to, declares which
telemetry sources cover it, and a workload declares the sources it pushes.
`fabric build` writes each node's declaration into the bound topology. A run
passes telemetry only when **every** expectation recorded data: each node
from each source it declares, and the workload from each source it
declares. A fabric that expects no gNMI does not fail for its absence; one
that expects it fails without it.

| Source | Covers | Collects |
|---|---|---|
| `gnmi` | switches | gNMI Subscribe on the switch's own paths |
| `netdev` | containerlab nodes, hosts included | the kernel's interface counters for the fabric ports, read from the node's container |
| `otlp` | the workload | metrics and logs the workload pushes over OpenTelemetry. Trace spans do not count: they cannot be attributed to the workload |

A kind that is deliberately not collected declares `none`. A run where every
node declares `none` and the workload declares nothing is refused before
anything deploys, with "Nothing would be recorded". That includes `run -t
localhost` with a core workload.

### Writing a telemetry declaration

In a platform file's `kind_mappings:`, every entry needs a `telemetry` key,
either a list of sources or `none`; an empty list is refused. The same kind
differs by platform, so the key lives in the mapping:

```yaml {.illustrative}
kind_mappings:
  linux:
    clab_kind: linux
    image_template: "alpine:3.20"
    telemetry: [netdev]      # or: telemetry: none
```

`fabric build` and `fabric lint` refuse an entry without it (naming the kind
and the file), an unknown source (listing the known ones), and a source the
platform cannot provide: `netdev` works only on containerlab, `gnmi` needs
the kind to have a gNMI profile. A workload that pushes OpenTelemetry data
declares `otlp` on its definition.

A topology built before declarations existed is refused at run start:
build it again, and deploy it again if it was deployed.

## Telemetry is checked before the workload starts

Before a run's workload starts, FabricGym checks that **fresh** metrics are
arriving from **each** expected node, no more than 60 seconds old. One live
node does not stand in for a dead one. A run whose telemetry does not come up
stops there with what it found, rather than producing a result nobody can
explain. There is no option to run without it.

After the workload, each source reports which nodes recorded data in the
run window. A node that expected data and recorded none fails the run, with
the source's diagnosis. The run still exports what was recorded first, so
the data is kept. `results show` has a Telemetry section with each source's
expected and recorded nodes; a run whose telemetry was disabled (possible
only from the Python API) shows as "unmonitored".

To run the freshness check without a workload, for example while debugging a
shared lab:

```bash
bin/fabricgym telemetry verify -t my-fabric@my-lab
```

It starts each declared source, checks every node of every source, and
removes the collectors again, pass or fail. It refuses a topology built
before declarations existed.

A run fails the same way if its OpenTelemetry collector loses data that was
sent to it: a result with silent gaps is worse than no result. A failure of
an external sink only warns.

## Managing the stack

The `telemetry` group is hidden from the default help (`bin/fabricgym -H`
shows it):

- `bin/fabricgym telemetry start` starts the stack; `status` and `stop`
  check on it and stop it. `stop` also removes this installation's gNMI
  collector and netdev reader if a run left them behind.
- `bin/fabricgym telemetry stop --remove-volumes` stops it and deletes the
  metrics history too. A plain `stop` keeps the history on disk but out of
  reach: Prometheus stores it in an anonymous Docker volume, and the next
  `start` creates a new container with a new, empty volume. To pause the
  stack and keep its history, `docker stop` and `docker start` its
  containers instead.
- `bin/fabricgym telemetry export <run-id>` exports a run's metrics to
  Parquet again.
- `bin/fabricgym telemetry port-forward start` opens SSH tunnels to a
  remote lab's stack; `stop` and `status` manage them.

`telemetry export` rebuilds a run's `timeseries.parquet` from Prometheus,
which keeps the run's window while the stack is up and has not been
stopped since the run. Use it
when a run's own export failed; `--step` sets the query resolution (1 s by
default).

`run --fresh-telemetry` restarts the stack and clears its history before a
run.

## Node collection

gNMI collection is wired through the [Site File](../config/site.md): which
switches to subscribe to, with which credentials and TLS settings.

What collects each kind is its mapping's declaration on the platform:

| Kind | Telemetry |
|---|---|
| `sonic` on a physical site | `gnmi`: Subscribe on COUNTERS_DB, settings from the site file |
| `sonic-vm` on containerlab (SONiC as a vrnetlab VM) | `gnmi`: Subscribe on COUNTERS_DB, port 8080 without TLS. The first Get waits up to 10 minutes for the VM's gnmi service, which starts minutes after boot |
| `sonic` on containerlab (`docker-sonic-vs`) | `netdev`: kernel interface counters (the image runs no gNMI server) |
| `linux` on containerlab, switches and hosts | `netdev` |
| `linux` on a physical site, or as a NIC host | `none` |
| `nxos-9300v`, `nxos-9500v` on containerlab | `none` |
| `ceos`, `nokia_srlinux` | `gnmi`: Subscribe on OpenConfig paths, where their platform declares it |

The `netdev` reader serves the kernel's counters for each node's fabric
ports under the same `fabricgym_iface_*` names gNMI uses, so reports work
unchanged. The kernel has no PFC, queue or buffer counters, so a report
that needs them shows them as missing. The first run that uses it builds
the reader's image. It is a container on the telemetry stack's network,
named `fabricgym-netdev-<id8>`, started and removed by the run.

When FabricGym runs inside a container that cannot create containers of its
own, the collector can be provisioned outside it and attached to instead,
with `telemetry.collector.mode: attached` in the
[configuration](configuration.md).

## External sinks

The OTLP collector can also forward what it receives to external sinks, such
as a shared ClickHouse, configured under `telemetry.otel.sinks` in the
configuration. A sink is configuration only: an exporter type, the signals it
takes, and the exporter's own settings. Secrets reach it only from the
[Credential Store](../config/credentials.md). To create a ClickHouse sink's tables:

```bash
bin/fabricgym telemetry otel ddl
```
