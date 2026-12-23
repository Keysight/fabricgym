---
nav-order: 6
---
# Telemetry Internals

Node telemetry is pulled end to end: a collector exposes Prometheus
metrics, Prometheus scrapes them, and each run's window is range-queried
into `timeseries.parquet` once the workload ends. Which collector covers
which node is declared, not chosen by code: see
[Sources and expectations](#sources). Nothing in a workload records a node
metric directly. Data a workload pushes over OTLP takes a separate path,
described in [OTLP Collection](otel-collection.md). For running and
managing the stack, see the [Telemetry guide](../../guides/telemetry.md).

```text
switches --gNMI--> gnmic collector (:9116) --+
                                             +--scrape--> Prometheus (:9090)
containerlab nodes --/proc/net/dev--> netdev reader (:9117) --+      |
                                                    run window, range-queried at a 1 s step
                                                                     |
                                                       timeseries.parquet (run directory)
                                                                     |
                                              report preps, gap detection, results CLI
```

Prometheus is the live view and its history goes with the stack; the
Parquet file is written at the end of the run and lives in the run
directory.

## Sources and expectations {#sources}

A run knows, before it deploys anything, what telemetry it must record,
from declarations. Core's rule names no NOS and no protocol.

**Declarations.**

- A **kind mapping** declares `telemetry` for its kind on its platform:
  `telemetry: [gnmi]`, `telemetry: [netdev]` or `telemetry: none`. The key is
  required, and an empty list is refused: unmonitored is always a visible
  choice, spelled `none`. The same kind differs by platform, so the key
  lives in the mapping (`sonic` is `[gnmi]` on physical and `[netdev]`
  on containerlab, where it is `docker-sonic-vs`).
- A **workload** declares `telemetry` on its `WorkloadDefinition`: `["otlp"]`
  for one that pushes OpenTelemetry data, nothing for core's iperf3, traffic
  and connectivity.
- `fabric build` resolves each node's declaration and writes it on the node
  as `telemetry`, copied to the deployed node, so a run never looks the
  platform file up again. A bound or deployed topology built before the
  field existed is refused at run start with "rebuild it (`fabric build`)";
  a deployed one is told to "rebuild and redeploy it (`fabric build`, then
  `fabric deploy`)", since a rebuild alone leaves the deployed file as it
  was.
  On the node, `[]` means declared `none`.
- The build refuses an unknown source name (listing the known ones), a
  source the platform's deployer cannot provide (`netdev` on a physical
  platform), and `gnmi` on a kind with no gNMI profile.

**Sources.** The registry of source metadata is
`fabricgym/_domain/telemetry_sources.py`: name, whether it covers nodes or
the workload, the deployers it works with and its health gauge. Runtime
objects live in `fabricgym/_infrastructure/telemetry/`
(`gnmi_source.py`, `netdev_source.py`, `otlp_source.py`) and implement one
protocol, `fabricgym/_application/telemetry_sources.py`:

| Source | Covers | Deployers | Health gauge |
|---|---|---|---|
| `gnmi` | nodes | containerlab, physical | `gnmic_target_state` |
| `netdev` | nodes | containerlab | `fabricgym_netdev_target_up` |
| `otlp` | the workload | any | none |

| Member | Contract |
|---|---|
| `start(nodes, topology)` | Starts collection for exactly the nodes that expect it. A failure fails the run before the workload. |
| `fresh_nodes(nodes)` | Of these nodes, the ones with a data-family sample newer than the freshness budget. |
| `recorded_nodes(nodes, start_ms, end_ms)` | After the workload: the nodes with data in the run window. |
| `diagnose(nodes)` | Text for a failure: logs, raw-name series, stale targets. |
| `stop()` | Called from the orchestrator's `finally`. |

**Expectations.** `expectations_for` (`fabricgym/_domain/telemetry_expectations.py`)
groups the nodes' declared sources and adds the workload's. The set goes
into the manifest's `telemetry.expected` block.

- **Nothing expected is refused before deploy.** When every node declares
  `none` and the workload declares nothing, the run stops with "Nothing
  would be recorded". This is where "at least one type" lands: no rule
  asks for it, and a fabric whose nodes declare sources never reaches it.
  So `fabricgym run -t localhost` with a core workload is refused, and so
  is `TelemetrySession.open()` on a topology whose nodes all declare
  `none`.
- **No type is required by name.** A fabric that expects no gNMI does not
  fail for its absence; one that expects it fails without it.
- **Every type that ran must succeed.** A source that ran and failed fails
  the run, expected or not. The always-on OTLP collector's durable loss is
  the case that matters.
- **No host exception.** Hosts follow whatever their kind mapping declares.

**One gate, three callers.** `fabricgym/_application/telemetry_gate.py`
holds the start, the per-node freshness wait, the verdict and the
diagnosis. The orchestrator, `TelemetrySession` and `telemetry verify` call
it, so one rule serves all three. `telemetry verify` checks every node per
declared source and refuses a topology built before declarations.

**Attached mode** supports `gnmi` only; an expectation it cannot serve
fails at run start with that reason.

## The stack {#stack}

**Seam:** a `TelemetryManager` in, a running stack out, and the telemetry
sources it hands out for the nodes' declarations. The orchestrator depends
only on this protocol (`fabricgym/_application/orchestrator.py`):
`ensure_running` and `node_sources`.

- `TelemetryStackManager` (`fabricgym/_infrastructure/telemetry/__init__.py`)
  drives `telemetry/docker-compose.yml` through `DockerComposeManager`
  (`docker_manager.py`), as this installation's own Compose project,
  `fabricgym-<id8>` ([Installation](installation.md#telemetry-ownership)).
- **Never auto-stopped.** The stack starts when it is down and is left
  running, so Prometheus history spans runs. `fresh_start=True`
  (`run --fresh-telemetry`) does `down` then `up`.
- **The collectors are not compose services.** The gNMI collector is one
  container, `fabricgym-gnmic-<id8>`, started per topology on the host
  network and scraped at `host.docker.internal:9116`. The netdev reader is
  another, `fabricgym-netdev-<id8>`, on the stack's Compose network
  ([below](#netdev)). The run that starts either stops it when the run
  ends, from the orchestrator's `finally` through each source's `stop()`;
  an attached manager is stopped by its session's teardown only.
  `telemetry stop` and `cleanup telemetry` also remove this installation's
  gnmic collector (`ManagedCollector.stop()`) and netdev reader, and leave
  another installation's running.
- **Only the collectors' jobs reach a run.** The compose file's other
  service, `fabricgym_exporter`, publishes the latest run's KPIs for live
  PromQL; none of its metrics is in an export catalog.

### The generated scrape job {#scrape-job}

The gnmi source's `start` writes the collector's scrape job to
`telemetry/prometheus/scrape.d/gnmic.yml`, reloads Prometheus (`POST
/-/reload`, enabled by `--web.enable-lifecycle`), and reads the loaded
interval back from the targets API. The netdev source does the same with
`telemetry/prometheus/scrape.d/netdev.yml`, at the 1 s interval.

| Collector | Scrape interval and timeout | Why |
|---|---|---|
| Subscribe-mode gnmic | `telemetry.scrape_interval_sec` (1 s) | It answers `/metrics` from memory. This interval is the finest resolution an exported metric can have: the export queries at a 1 s step and fills between scrapes, so a coarser scrape shows as repeated values. |
| Polling exporter | `POLLING_SCRAPE_INTERVAL_S` (15 s) | It rebuilds its cache with sequential `gnmic get` calls, which can take 12 s or more on a cold multi-switch fabric. |

- If Prometheus does not report the interval within
  `_SCRAPE_APPLY_TIMEOUT_S` (10 s), the run stops with
  `ScrapeConfigNotLoaded`, naming the file. The running Prometheus is
  another installation's or workspace's, or it runs a compose file from
  before the scrape directory existed. In the last case restarting this
  installation's stack fixes it; `telemetry stop` reaches only that stack, so
  another user's Prometheus is left to its owner.
- `ensure_running` creates `scrape.d` before `compose up`. Docker would
  otherwise create the missing bind-mount source itself, owned by root.

### PFC recording rules {#pfc-recording-rules}

`telemetry/prometheus/recording_rules.yml` sums
`fabricgym_pfc_{in,out}_priority_pkts` across priorities into
`interfaces_interface_ethernet_state_counters_{in,out}_mac_pause_frames`.

- **Why a rule.** Live PromQL gets the OpenConfig per-port name
  without gnmic emitting two metrics from one event.
- **Why `by (source, interface)`.** `source` is the gnmic target name,
  which is the switch's logical name. `target` is always `COUNTERS_DB` on
  these series, so grouping by it would merge every switch.
- **Not on the Parquet path.** The recorded names are not in
  `GNMIC_METRICS`. The report's PFC prep reads `fabricgym_pfc_*` and
  `fabricgym_iface_{in,out}_mac_pause_frames` from Parquet, so it never
  depends on rule-evaluation lag.

## Switch collection {#collection}

**Seam:** a deployed topology in, a collector config and one running
container out. All of it is in
`fabricgym/_infrastructure/telemetry/gnmic.py`, except a NOS profile's own
config builder, which its NOS package supplies (SONiC's is in
`fabricgym/sonic/telemetry.py`) and which core calls with a
`GnmiBuildContext` for connections, TLS, credentials, stream mode and the
Prometheus output. The nodes collected are the ones whose kind mapping
declares `gnmi`; there is no role test. The declaration needs a gNMI
profile (`GnmiProfile`, the NOS definition's `telemetry`, or one of core's
`CORE_PROFILES` for `ceos` and `nokia_srlinux`), which gives the kind's
port, Subscribe support, credentials and builder, and `fabric build`
refuses `gnmi` on a kind without one. A site `gnmi:` block on a kind
without a profile fails the build too.

| Mode | Kinds | Mechanism | Interval in `sample` mode |
|---|---|---|---|
| Poll | a kind that answers Get only; none ships today | the `telemetry/gnmi-exporter/` image shells `gnmic get` and emits `gnmi_interface_*` | 5 s poll (`POLL_INTERVAL`) |
| Subscribe, generic | `ceos`, `nokia_srlinux` | OpenConfig interface, ethernet and oper-status paths, plus qos output queues and VOQs | `SUBSCRIBE_DEFAULT_INTERVAL_S` (5 s) |
| Subscribe, SONiC | `sonic` (physical), `sonic-vm` (vrnetlab VM on containerlab) | one subscription, `target: COUNTERS_DB`, one `COUNTERS/oid:0x…` path per port and queue | `SONIC_COUNTERS_DB_INTERVAL_S` in `fabricgym/sonic/telemetry.py` (1 s) |

- **`sonic-vm`** answers on port 8080 without TLS, as admin/admin. Its
  gnmi service starts minutes after boot, and again after a config reload,
  so the first port-to-OID Get is retried for up to
  the profile's `startup_wait_s` (600 s); physical SONiC fails on the first error.
  Its OpenConfig subscriptions stay silent, which the COUNTERS_DB-only
  builder does not use.
- **Container.** `docker run -d --name fabricgym-gnmic-<id8> --network host`
  with the installation's labels and the config bind-mounted read-only.
  The start first clears the host's one collector slot for it
  (`ManagedCollector.claim_slot()`), removing only this installation's
  collector or another's whose run ended, and refusing any other running one
  ([Installation](installation.md#telemetry-ownership)). Poll mode builds
  its image on first use and never rebuilds it: after editing
  `telemetry/gnmi-exporter/`, remove the image by hand.
- **Fails loudly.** Physical SONiC mixed with other kinds raises
  `ValueError`. TLS on the polling path or the generic builder raises
  `GnmiConfigError` rather than downgrading.

### On-change and sample {#stream-mode}

Every Subscribe subscription streams **on-change** by default
(`telemetry.gnmi_stream_mode`, `_stream_mode()`): the device pushes each
counter as it publishes it, so a series follows the device's own refresh.

- **Why not `sample`.** A device can serve samples from a stale cache. One
  SONiC build sent a notification every second while repeating a queue's
  values for minutes, as its database changed them every 200 ms. Its
  on-change stream matched the database exactly. `sample` remains for a
  device whose on-change stream is broken.
- **Metrics never expire.** An on-change stream sends nothing for a
  counter that does not change, and gnmic's Prometheus output drops a
  metric not updated for 60 s. That would turn a queue's zero drop count
  into missing data, so both builders set `expiration: -1s`
  (`_NEVER_EXPIRE`). `0s` falls back to the 60 s default.
- **Both modes stale.** A build like that would need its queue counters
  read another way. No such collector exists.

### Why physical SONiC subscribes to COUNTERS_DB {#why-counters-db}

One subscription carries interface, PFC, pause and queue counters. The
physical SONiC path has no OpenConfig subscription.

- The OpenConfig target enforces a 30 s minimum sample interval
  (the profile's `min_sample_interval_s`). COUNTERS_DB accepts 1 s and rejects
  anything below it.
- `openconfig-qos` paths crash the SONiC gNMI server, so the SONiC builder
  never includes them. Queue data comes from COUNTERS_DB queue OIDs.
- Through OpenConfig, gnmic emits interface counters under a flattened
  name with the list-key index baked in and no `interface` label, which no
  consumer matches. SAI counters attributed by OID give
  `fabricgym_iface_*` with a real `interface` label.
- Some SONiC builds do not expose MAC pause frames through OpenConfig.
  `SAI_PORT_STAT_PAUSE_{RX,TX}_PKTS` is always there.

### OID resolution and renaming {#oids-and-renames}

- **Resolution.** Config generation runs `gnmic get` for
  `COUNTERS_PORT_NAME_MAP` and `COUNTERS_QUEUE_NAME_MAP` on each switch.
  Queue OIDs are filtered to the ports the topology declares, because a
  chassis-wide subscribe starved COUNTERS_DB. A failure raises
  `SonicOidResolutionError` and aborts the whole config.
- **De-duplication.** OIDs repeat across a homogeneous fleet and gnmic
  sends the one subscription to every target, so the path list is a set.
- **Renames.** `_SAI_TO_OPENCONFIG_RENAMES` (in `fabricgym/sonic/telemetry.py`)
  maps SAI names to `fabricgym_pfc_*`, `fabricgym_iface_*` and
  `fabricgym_queue_*`, every one a name in core's vocabulary,
  `fabricgym.telemetry.METRIC_NAMES`, which is all reports read. An
  unmapped SAI counter reaches Prometheus under its raw name and never
  reaches Parquet.
- **Processor order is fixed:** `sai-extract-N` (pull `oid` and `priority`
  from the value key), then `add-iface-*` and `add-queue-*`, then
  `sai-rename-N`. Attribution must precede the rename, because only the
  un-renamed key carries the OID.
- **Regexes match the path form** of the value key
  (`/COUNTERS/oid:0x…/SAI_…`). gnmic flattens `/` and `:` to `_` only
  after processors run. Processor names must be lowercase.

The three buffer counters stay separate, because platforms differ in which
they populate. The collector never substitutes one for another; which to
chart is the report's decision.

| SAI counter | Metric | Meaning |
|---|---|---|
| `SAI_QUEUE_STAT_SHARED_WATERMARK_BYTES` | `fabricgym_queue_shared_watermark_bytes` | shared-buffer peak, reset on read |
| `SAI_QUEUE_STAT_WATERMARK_BYTES` | `fabricgym_queue_watermark_bytes` | whole-queue peak (reserved plus shared), reset on read |
| `SAI_QUEUE_STAT_CURR_OCCUPANCY_BYTES` | `fabricgym_queue_current_occupancy_bytes` | a snapshot at the poll; reads 0 for millisecond bursts |

A watermark sample is the peak of one device-side poll window (60 s by
default on SONiC), not of the gNMI cadence. The export allows for that:
see [the final watermark window](#final-watermark-window).

The same holds for every counter: a series' real resolution is the
device's counter poll interval, not the scrape or subscription cadence.
Measure it from the spacing between changes in the value, not from the
spacing of timestamps, which follow the scrape.

### PFC attribution invariants {#pfc-attribution-invariants}

Breaking any one leaves the report's PFC section empty while the Parquet
holds thousands of PFC rows. Code comments cite them by these numbers.

- **Defect 1: attribution conditions on `(source, oid)`.** Every
  `add-iface-*` and `add-queue-*` condition is
  `(.tags.source == "<device>") and (.tags.oid == "<hex>")`, never a match
  on `value-names`. gnmic batches a port OID's whole COUNTERS hash into
  one event, so value-name matching lets many processors fire on it; with
  `overwrite: true` the last wins, and every port was tagged with the
  alphabetically last port's name. The `oid` tag holds the bare hex value,
  without the `oid:` prefix.
- **Defect 2: `node` is never a gNMI prefix literal.** Subscribe-mode
  series carry `target=COUNTERS_DB`, the gNMI prefix target, not the
  device. `_extract_node` (`exporter.py`) skips every profile's `prefix_targets` and
  falls back to `source`, so `source` must equal the switch's logical
  name. It does: each gnmic target is named `device.name`. A layout that
  adds a synthetic suffix to target names must strip it before it reaches
  `node`.
- **Defect 3: the loader's node filter rescues degraded rows.**
  `RunDataLoader.timeseries()` (`fabricgym/_reporting/data/loaders.py`)
  drops rows whose `node` is not in the manifest's `node_map`, to discard
  series from other topologies. Rows whose `node` is a prefix literal are
  kept, and so are `gnmic_target_state` rows, whose `target` need not be a
  `node_map` entry. Without the exemptions the filter silently empties
  the PFC prep and [target health](#target-health-and-freshness).

The same batching bleeds `priority` onto interface and queue counters. The
exporter trusts the metric family over the tags: see
[label scoping](#export).

### gNMI auth and TLS {#gnmi-auth-and-tls}

`GnmiTlsMode` (`fabricgym/_domain/fabric/gnmi.py`) is declared per node in
the topology's `gnmi:` block. `_resolve_gnmi_connection` turns it into an
address and gnmic flags:

| `node.gnmi` | Port | Flags |
|---|---|---|
| absent | the kind's default | `--insecure` |
| `tls_mode: insecure` | declared | `--insecure` |
| `tls_mode: skip-verify` | declared | `--skip-verify` |
| `tls_mode: mtls-skip-verify` | declared | `--tls-cert X --tls-key Y --skip-verify` |
| `tls_mode: mtls-verify` | declared | `--tls-cert X --tls-key Y --tls-ca CA` |

- Both mTLS modes need a `credential_ref` that resolves to a
  `GnmiMtlsCredential`; `mtls-verify` also needs its `ca_cert_path`.
  Otherwise `GnmiConfigError`.
- On the Get path, `X`, `Y` and `CA` are the operator's host paths. On the
  subscribe path they are container paths under
  `/etc/fabricgym/gnmi-certs/<node>/`, bind-mounted read-only.
- Per-target TLS keys are written **flat** (`tls-cert`, `tls-key`,
  `tls-ca`, `skip-verify`): gnmic silently ignores a nested `tls:` block.
  It also rejects `insecure: true` beside TLS fields.

Non-goals: probing a switch's gNMI port or TLS posture (declaring is fast
and explicit); minting or rotating certificates.

## The per-node freshness gate {#preflight-freshness-gate}

Before the workload, the orchestrator runs `ensure_running`, starts every
expected source for exactly its nodes, then waits until **every** expected
node of every source has a fresh sample. A failure aborts the run; there is
no opt-out. `telemetry_start_ms` is stamped only after the gate passes.

The wait is per node and per source, so one live node no longer hides a
dead one. A physical fabric where one switch's gNMI is dead fails here,
where the newest sample from another switch used to mask it. It polls for
up to 45 s (`FRESHNESS_TIMEOUT_S`, in `telemetry_gate.py`, every 2 s), then
fails naming the stale nodes of each source.

The gnmi source's `fresh_nodes` runs this query per node, with a sample at
most 60 s old counting as fresh:

```python {caption="fabricgym/_infrastructure/telemetry/verification.py" .illustrative}
DATA_SERIES_REGEX = "gnmi_interface_.*|fabricgym_iface_.*|fabricgym_pfc_.*|fabricgym_queue_.*"

query = (
    "time() - max(timestamp(label_replace("
    f'{{__name__=~"{DATA_SERIES_REGEX}"}}, "mname", "$1", "__name__", "(.*)")))'
)
```

- **Why not `count() > 0`.** A collector can be `up=1` while every
  subscription fails (TLS errors, refused paths). And Prometheus answers an
  instant query from samples up to about five minutes old, so a collector
  that died three minutes ago still "has data".
- **Why `label_replace`.** `timestamp()` drops `__name__`. Sibling metrics
  with the same labels, such as in and out octets on one interface, then
  collapse into duplicate labelsets and Prometheus rejects the query.
  Copying the name into `mname` keeps them distinct. Unit-test fakes
  cannot catch this; it is PromQL evaluation.
- **Why `gnmic_*` does not count.** gnmic's self-metrics stay fresh while
  every device subscription is dead.
- **Why 45 s.** It clears one 30 s OpenConfig sample window plus slack.

On failure the gnmi source's `diagnose` tells three causes apart: no
gnmic series at all, series under raw names (a rename that matched
nothing), and canonical names with stale samples, and appends the tail of
the collector's log, each line truncated to 500 characters because gnmic
logs its whole subscribe request as one line. The netdev source's
diagnosis reports the reader's log and its stale targets.

## The verdict {#verdict}

After the workload, each started source is asked what it recorded in the
run window, and the run passes only when every expectation recorded data
and every node that recorded was still collecting when the window closed.

- **Per node.** A node source's `recorded_nodes` runs one query for the
  whole window, ending at its last instant: a `last_over_time` over a range
  covering the window, evaluated at the window's end, grouped by node.
  A subquery stepping through the window could miss its tail, and would miss
  a window shorter than its step.
- **The end-of-run check.** Data somewhere in the window does not prove a
  source ran to the end: a gNMI collector or netdev reader that dies
  halfway leaves samples behind. So, as the window closes, and before the
  OTLP collector's stop (which can take tens of seconds), each started node
  source takes one freshness reading with the same per-source freshness
  budget as the gate before the workload. A node that recorded data but is
  not fresh then is a miss, "collection stopped mid-run", reported with its
  source's diagnosis like any other. A collector that restarted and
  recovered within the budget is fresh again, and passes. The check has a
  blind spot, listed under [Known limitations](#limitations).
- **The workload.** `otlp` counts metric points and log records the
  workload pushed. Trace spans do **not** count: the manifest cannot
  attribute a span to the workload rather than to FabricGym's own
  impairment spans, so a trace-only workload fails its `otlp` expectation.
- **A miss fails the run** with a `TelemetryError` naming each missing
  `(source, node)` or `(source, workload)` pair, each node that stopped
  mid-run, and their sources' diagnoses.
- **A read-back failure fails the run, after the save.** When Prometheus
  cannot answer what was recorded, or the end-of-run reading, the verdict
  is failed with an `error`; the run is still saved and exported before it
  raises, so the workload's results and `fabricgym telemetry export
  <run_id>` survive.
- **The manifest** gets a `telemetry` block: `status` (`ok` or `failed`),
  `expected` (nodes by source, and the workload's sources), `recorded` and
  `workload_recorded`, plus `stopped_mid_run` (nodes by source) and `error`
  when they apply. `results show` prints it as a Telemetry section. A
  run whose caller passed no telemetry manager records `status: disabled`,
  shown as "unmonitored", never as passed. A topology with no Prometheus
  catalog (a run carried by `otlp` alone) writes no `timeseries.parquet`
  and records `telemetry_export_status: none`, which is not a failure.
- **A failed verdict still exports.** The run exports what was recorded
  first and then raises, so the data of a run that fails its verdict is
  not lost.

## Export to Parquet {#export}

**Seam:** a run directory and a Prometheus URL in, `timeseries.parquet`
out. `TimeseriesExporter` (`exporter.py`) queries each metric over the run
window: the workload's timed window padded by `RUN_WINDOW_BUFFER_MS` (30 s)
on each side.

- **Catalog.** The union of the started sources' metric catalogs
  (`GNMIC_METRICS` for gnmi, `NETDEV_METRICS` for netdev), plus each started
  source's health gauge (`gnmic_target_state`,
  `fabricgym_netdev_target_up`). A metric absent from the catalog never
  reaches Parquet. The gauges are exported so reports can show gaps; they
  never count as data, because both data-family regexes exclude them. The
  `telemetry_sources` tag lists the started sources. There is no
  catalog detection from the tag, and no source with no catalog of its own
  adds one.
- **Schema.** `metric`, `timestamp` (int64 ms), `value` (float64), `node`,
  `interface`, `qdisc`, `priority`, `queue`.
- **Memory-bounded.** One metric per row group, written to a temporary
  file and renamed. Buffering a whole run ran out of memory: an hour at 1 s
  with hundreds of queue series is tens of millions of rows. No data at
  all raises `ExportError`.
- **Node.** `_extract_node` prefers `node`, then `target` unless it is a
  prefix literal, then `source`, then `port_name`.
- **Label scoping.** `_PFC_METRICS` keep `priority`, `_QUEUE_METRICS`
  keep `queue`, `_IFACE_METRICS` keep neither, whatever tags gnmic
  attached. Identical rows are then dropped.
- **Failure is fatal.** The manifest is saved with
  `telemetry_export_status: in_progress` before the export and with
  `failed: …` after one fails, then the run raises `TelemetryError`. The
  run directory stays, and `fabricgym telemetry export <run-id>` rebuilds
  the file while Prometheus holds the window.

### The final watermark window {#final-watermark-window}

The two reset-on-read watermarks (`WATERMARK_METRICS`) are queried to the
workload's end plus `telemetry.watermark_poll_interval_s` (60 s) plus
`WATERMARK_PUBLISH_MARGIN_MS` (5 s). The sample holding the workload's last
peak is published up to one interval after the end; with the 30 s padding
alone it never reached the Parquet.

- If that instant is still ahead, the exporter asks Prometheus whether any
  switch reported a watermark at the workload's end and, if so, sleeps
  until then. Such a run takes up to one interval longer.
- No wait when the export has no watermark metric or no switch reports
  one. A later `telemetry export` is past the instant and does not wait.
- A failed probe fails the export.

Decisions:

- **Wait inside the export**, not after every workload, so only runs whose
  switches expose a watermark pay for it.
- **Extend only the watermark metrics.** The extra minute is idle traffic
  that would dilute every rate chart.
- **The interval is a setting**, not read from the switch: it is
  device-side, and the collector does not subscribe to CONFIG_DB.
- **To reverse:** `telemetry.watermark_poll_interval_s: 0` ends the
  watermarks with the run window and never waits.

> [!WARNING]
> A setting shorter than the switch's real interval loses the final window
> again, with no error. The next run of an experiment can then start inside
> it, so its first watermark sample holds this run's tail.

## Target health and freshness {#target-health-and-freshness}

A switch's gNMI server can crash mid-run and return minutes later. The
Parquet then has a silent gap, which a plot draws as a flat line.

- **Collection.** Both subscribe builders set `enable-metrics: true`, so
  gnmic exposes `gnmic_target_state` (1 up, 0 down, by target). The netdev
  reader exposes `fabricgym_netdev_target_up{node}`. Each started source's
  gauge is exported into Parquet alongside its data.
- **Gaps.** `compute_target_health_gaps()`
  (`fabricgym/_reporting/data/freshness.py`) returns each target's runs of
  `state == 0` inside the run window as `TargetGap`. Spans at most
  `MERGE_THRESHOLD_S` (40 s) apart merge. `has_target_state_data()` tells
  "no gaps" from "no data".
- **Surfacing.** Each gnmic-derived prep in `fabricgym/_reporting/prepare.py`
  logs a `telemetry_gaps_in_plot_window` warning. Core has no rendered
  health panel; the warning and the manifest's `telemetry` block, shown by
  `results show`, are the surfaces.

## The netdev collector {#netdev}

**Seam:** a deployed containerlab topology in, one reader container out,
serving the fabric ports' kernel counters under the `fabricgym_iface_*`
names gNMI uses, so the export, the freshness gate and the reports work
unchanged.

- **Container.** `fabricgym-netdev-<id8>`, with this installation's
  labels, `--pid host`, `--read-only`, no Docker socket and no
  privileges. It joins the telemetry stack's Compose network and serves
  `/metrics` on port 9117; the generated scrape job targets it by container
  name. It is never on the host network: on Docker Desktop, Prometheus
  cannot reach a host-network container, while a container on the Compose
  network it reaches by name.
- **Image.** Built locally from `telemetry/netdev-exporter/` (a Python
  standard-library script on the repo's pinned slim Python image) and
  tagged with a hash of that directory, so an edit rebuilds instead of
  serving a stale image. A run's first use builds it, which is why the
  first smoke run takes longer.
- **Targets.** FabricGym writes a config listing, per node, its container
  ID (from the deployed topology), its name and its fabric ports with their
  container-side names (the kind mapping's `endpoint_format`, or the NOS
  name when unset). The reader finds each container's PID by scanning
  `/proc/*/cgroup` for the ID, and rescans when a PID's `/proc` entry
  disappears, so a restarted container is picked up again; the gap shows
  as missing samples. If the reader's polling loop dies it exits non-zero
  rather than serve stale values.
- **Counters.** Only the listed fabric ports, never `eth0`, `lo` or tunnel
  devices, read every second from the node's own side, so receive is `in`:

  | `/proc/net/dev` field | Metric |
  |---|---|
  | receive bytes | `fabricgym_iface_in_octets` |
  | transmit bytes | `fabricgym_iface_out_octets` |
  | receive errs | `fabricgym_iface_in_errors` |
  | transmit errs | `fabricgym_iface_out_errors` |
  | receive drop | `fabricgym_iface_in_discards` |
  | transmit drop | `fabricgym_iface_out_discards` |
  | receive multicast | `fabricgym_iface_in_multicast_pkts` |

  Labels are `node` and `interface`. Unicast, broadcast and pause counters
  stay absent, because the kernel does not split them and a missing counter
  is never substituted. The reader's `fabricgym_netdev_target_up{node}`
  gauge sits outside the data family.
- **Lifecycle.** Started by the run when any node expects `netdev`, stopped
  from the orchestrator's `finally`, and removed by `telemetry stop` and
  `cleanup telemetry`, only when its `fabricgym.bootstrap` label is this
  installation's ([Installation](installation.md#telemetry-ownership)).
- **Where it works.** Wherever containerlab's containers share a Linux
  kernel with the reader: native Linux and Docker Desktop's VM.
- **Reports.** Host series share the `fabricgym_iface_*` names with switch
  ports, so report preparation selects rows by node as well as interface.
  `prepare_uplink_utilization` filters to the switch nodes in
  `topology.json` before matching uplink names.

## Attached collector mode {#attached-collector-mode}

Attached mode exists for a FabricGym that cannot bind-mount at container
creation. Embedded in a `docker-sonic-mgmt` container, its `docker` CLI
addresses the **host** daemon, so `docker run -v` resolves the source path
on the host, where the config FabricGym just wrote does not exist.
`docker start`, `stop` and `restart` by name carry no paths, and neither
does HTTP.

**Seam:** the same `TelemetryManager` protocol.
`create_telemetry_manager()` (`factory.py`) picks
`AttachedTelemetryManager` (`attached.py`) when `telemetry.collector.mode`
is `attached`. The stack is provisioned once per test server from
`telemetry/attached/`. An embedder uses
[TelemetrySession][fabricgym.telemetry.TelemetrySession]; the settings are
[CollectorSettings][fabricgym.telemetry.CollectorSettings].

Rules:

- **`ensure_running()` never starts anything.** It checks that `docker`
  exists, the collector container exists and Prometheus answers.
  `fresh_start` is ignored with a warning: a shared stack's history is not
  FabricGym's to clear.
- **Starting the gnmi source calls `GnmicAdapter.refresh()`:** regenerate the
  config (with the live OID Get) and stage mTLS files into `config_dir`,
  `docker restart <name>`, then poll the collector's own `/metrics` until
  a data-family sample appears, or raise `TelemetryError` with a log tail.
  A restart empties gnmic's output, so any sample seen is fresh.
- **Prometheus is never reloaded.** Its scrape job is fixed at
  provisioning (5 s in `telemetry/attached/prometheus.yml`), so
  `telemetry.scrape_interval_sec` has no effect here.
- **`deactivate()` stops the collector** under the `gated` lifecycle;
  `always-on` leaves it. `TelemetrySession.close()` calls it, never the
  orchestrator. The collector has no restart policy, so a crash-looping
  one cannot return between sessions.
- **Refresh after a reboot is a correctness requirement.** A reboot
  reassigns SAI OIDs, so the subscriptions go stale. The embedder calls
  `TelemetrySession.refresh()`, which returns nothing and raises on
  failure; the freshness gate fails loudly if it forgets.
- **`open()` tears down on every failure** after the stack check, because
  starting a source may already have restarted the collector. It gates
  every node on every source the topology declares, and raises when every
  node declares `none`. A missing
  stack raises `TelemetryUnavailableError`, which a caller may turn into
  a skip.

Decisions:

- **A second manager class.** Rejected: mode branches inside
  `TelemetryStackManager` (one class with two personalities) and subclass
  overrides (the override points do not line up).
- **Restart, not gnmic's hot-reload API.** A restart is always correct,
  and a gap of a few seconds is fine in a multi-minute run.

## Known limitations {#limitations}

- **A gnmic crash is invisible** to gap detection: no `gnmic_target_state`
  samples exist for that window.
- **Polling targets never show gaps.** The polling exporter emits no
  target-state gauge, and labels its series `target` rather than `source`.
  No shipped kind polls.
- **Core renders no health panel.** Gaps show as log warnings and in
  `results show`'s Telemetry section.
- **NX-OS is uncollected.** Its containerlab links use `Ethernet1/1`
  aliases, which are not Linux netdev names, so `netdev` would need alias
  translation; the NX-OS mappings declare `none`.
- **The gnmic collector is unreachable from Prometheus on Docker Desktop.**
  It runs on the host network and is scraped through
  `host.docker.internal`, which Docker Desktop's Prometheus cannot reach.
  No gNMI kind runs on a Mac today.
- **The netdev reader serves containerlab only.** Physical Linux hosts and
  attached mode declare `none`; PFC, queue and buffer counters do not exist
  in the kernel's counters, so reports that need them show them as missing.
- **The end-of-run check misses a late collection death.** A node whose
  collection dies within roughly its freshness budget minus its sample age
  before the window closes (the last 30-60 s for gNMI's 30 s sampling and
  60 s budget) still reads fresh and passes, because any single reading with
  that budget has the gap; reading after the OTLP collector's stop would
  cause false failures instead.
- **Only the run window is checked.** A target down before the run shows
  only the in-window part of its gap.
- **One failing switch aborts collection** for the whole fabric; there is
  no per-device degraded state.
- **The watermark interval is trusted**, not read per switch (warning
  above).
- **One attached collector serves one session at a time.** Each
  `refresh()` rewrites the same `gnmic.yaml` in `config_dir` and restarts
  the container by name, so a second session sharing the collector replaces
  the first one's subscriptions.
- **Subscribe paths are not qualified per switch image.** A path that
  crashes a switch's gNMI server is found only by running against it;
  gating the collector only shortens the exposure.

### Deferred SONiC counter coverage {#deferred-sonic-counter-coverage}

Buffer-pool and priority-group statistics (`SAI_BUFFER_POOL_STAT_*`, the
priority-group maps) are not collected. They fit the queue-counter design
but have no report consumer and are unverified at fleet path counts. Run
`scripts/probe_sonic_counters_db_queues.py` against the target image
before extending SONiC's `build_subscribe_config`: it discovers the name
maps, runs a timed subscribe and detects the server-crash signature.

## Key files {#key-files}

| Component | Code | Tests under `tests/unit/` |
|---|---|---|
| Stack manager, scrape job | `fabricgym/_infrastructure/telemetry/__init__.py` | `infrastructure/telemetry/test_stack_manager.py` |
| Config generation, collector container, TLS | `…/telemetry/gnmic.py` | `infrastructure/telemetry/test_gnmic*.py` |
| SONiC's builder, OID resolution, renames | `fabricgym/sonic/telemetry.py` | `sonic/test_sonic_telemetry.py`, `sonic/test_sonic_golden_config.py`, `sonic/test_gnmic_sonic_vm.py` |
| Metric vocabulary | `fabricgym/_domain/telemetry_metrics.py` | `infrastructure/telemetry/test_exporter.py` |
| Source registry, expectations | `fabricgym/_domain/telemetry_sources.py`, `fabricgym/_domain/telemetry_expectations.py` | `domain/test_telemetry_sources.py`, `domain/test_telemetry_expectations.py` |
| Source protocol, gate, verdict | `fabricgym/_application/telemetry_sources.py`, `telemetry_gate.py` | `application/test_telemetry_gate.py` |
| gnmi, netdev, otlp sources | `…/telemetry/gnmi_source.py`, `netdev_source.py`, `otlp_source.py` | `infrastructure/telemetry/test_*_source.py` |
| Netdev reader | `telemetry/netdev-exporter/` | `infrastructure/telemetry/test_netdev_*.py` |
| Freshness queries | `…/telemetry/verification.py`, `freshness.py` | `infrastructure/telemetry/test_verification.py` |
| Attached manager, factory | `…/telemetry/attached.py`, `factory.py` | `infrastructure/telemetry/test_attached_manager.py`, `test_gnmic_refresh.py` |
| Exporter, catalogs, watermark window | `…/telemetry/exporter.py` | `infrastructure/telemetry/test_exporter*.py` |
| Embedder session | `fabricgym/_application/telemetry_session.py` | `application/test_telemetry_session.py` |
| Loader node filter (Defect 3) | `fabricgym/_reporting/data/loaders.py` | `reporting/test_loaders_node_filter.py` |
| Gap computation | `fabricgym/_reporting/data/freshness.py` | `reporting/data/test_freshness.py` |
| Settings | `TelemetrySettings`, `CollectorSettings` in `fabricgym/_config/settings.py` | |
| CLI | `fabricgym/_cli/telemetry.py` | `cli/test_telemetry_*.py` |
| Stack, rules, attached stack | `telemetry/docker-compose.yml`, `telemetry/prometheus/`, `telemetry/attached/` | |

How the suites run is in [Testing](../testing.md).
