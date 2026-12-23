---
nav-order: 7
---
# OTLP Collection

A workload that already speaks OTLP should not need an adapter to be
recorded. Each run gets its own OpenTelemetry collector; the workload points
its exporter at it, and everything it sends (metrics, logs, traces) lands in
the run directory as Parquet, in the ClickHouse exporter's table layout, and
optionally in external sinks. This is the push-side counterpart of the
pulled switch telemetry in [Telemetry Internals](telemetry.md). For the
user's view see [Telemetry](../../guides/telemetry.md).

**Seam:** OTLP over HTTP or gRPC in; seven Parquet tables under
`<run>/telemetry/otel/`, a `telemetry_otel` manifest block and live
datapoint callbacks out.

## How it works {#architecture}

```
workload ──OTLP──▶ ┌─ collector container (one per run, pinned otelcol-contrib) ─┐
impairment spans ─▶ │ ingest: otlp ▶ memory_limiter ▶ resource ▶                  │
                    │         file/metrics · file/logs · file/traces  (OTLP JSON) │
                    │ sinks:  otlp_json_file(spool) ▶ batch ▶ <sink exporters>    │
                    └──────────────────────┬──────────────────────────────────────┘
                                           │ <run>/telemetry/otel/spool/
                    FabricGym run process  ▼
                    tailer thread ▶ rolling Parquet parts ▶ compacted at run end
                                 └▶ live subscriptions (OtelRun.subscribe)
```

Everything is in `fabricgym/_infrastructure/telemetry/otel/`:

| Module | Owns |
|---|---|
| `collection.py` | `OtelCollection`: ports, container lifecycle, `sync()`, sink drain, loss accounting |
| `collector_config.py` | `render_collector_config()`: the two pipelines |
| `sinks.py` | Sink envelope checks, credential resolution, TCP and schema preflights |
| `tailer.py` | `SpoolTailer`: spool to rows, live subscriptions |
| `mapping.py` | OTLP JSON to the exporter's rows |
| `writer.py` | Rolling parts, compaction, spool compression |
| `reader.py`, `sql.py` | Reading one run; chDB views across runs |
| `schema.py`, `otel-schema-v1.sql` | The schema contract and the pinned image |
| `counters.py`, `encode.py` | The collector's own counters; the span encoder |

The protocol a workload sees, `OtelRun`, and `SpanData` are in
`fabricgym/_domain/otel.py`.

### Ingest pipeline {#ingest}

`otlp` receiver (HTTP and gRPC) → `memory_limiter` → `resource` → one `file`
exporter per signal, each writing OTLP JSON, one export request per line.

- **Only `file` exporters sit here.** The collector's fanout returns every
  exporter's error to the receiver. A sink exporter with a full queue would
  make the receiver answer the producer with a retryable error; the producer
  retries, and the `file` exporter, which already wrote the batch, records
  **duplicate rows**.
- **No `batch` processor.** It acknowledges upstream before exporting, which
  hides export failures from the producer and from loss accounting.
- **`memory_limiter` is a safety valve, not flow control** (`limit_mib` 1024,
  `spike_limit_mib` 256). Any refusal counts as loss and fails the run.
- **`resource`** upserts `fabricgym.run.id` on every resource, so rows stay
  attributable in any store.
- **No spool rotation.** One growing file per signal, so neither the tailer
  nor the sink receiver follows rotations.

### Sink pipeline {#sink-pipeline}

One pipeline per signal that some sink takes: contrib's `otlp_json_file`
receiver tails the spool → `batch` → that signal's sink exporters. With no
sinks the pipeline does not exist.

- A sink that is down stalls only this pipeline.
- `otlp_json_file` reads JSON only, which is why **the spool is OTLP JSON for
  every signal**, metrics included.
- Sink lag is the `file` exporter's `flush_interval` plus the receiver's
  `poll_interval` (200 ms each) on top of `batch`.
- `include_file_name: false`: by default the receiver adds a `log.file.name`
  attribute to every item, and sink rows would then differ from the run
  directory's.

### Tailer and writer {#tailer}

A thread in the run process tails the spool, maps each request to rows,
and writes Parquet.

- **Mapping.** `mapping.py` reproduces the pinned ClickHouse exporter: column
  placement, `ServiceName` from `service.name`, stringified attributes,
  exemplars, events and links as parallel arrays. It reimplements another
  project's logic, so the [golden test](#tests) is the arbiter.
- **Rolling.** Every `roll_interval_s` (default 5) each table with buffered
  rows is written to `parts/<table>/.part-NNNNN.parquet.tmp` and renamed to
  `part-NNNNN.parquet`. A reader that sees a Parquet file before its footer
  is written fails, hence the rename. The interval sets only live lag;
  `sync()` forces a roll.
- **Compaction at run end.** Parts are merged into `<table>.parquet` by
  streaming batches, never in memory; the merge is renamed into place, then
  `parts/<table>/` is deleted. If it fails the parts stay and the run fails.
- **Spool compression** (`*.jsonl.zst`) follows compaction.
- **A partial last line** is left for the next read; one still there at
  `stop()` fails the run.
- **One lock** covers decoding, so subscription callbacks are serialized.
  They run on the tailer thread, or on the caller's thread inside `sync()`
  and `stop()`.

### Run directory {#layout}

```
<run>/telemetry/otel/
  otel_metrics_gauge.parquet        one file per table that received rows
  otel_logs.parquet
  otel_traces.parquet
  spool/                            <signal>.jsonl, zstd-compressed at run end
  collector/                        collector.yaml (no secrets), collector.log
  parts/<table>/part-NNNNN.parquet  only during the run
```

The tables are `otel_metrics_gauge`, `otel_metrics_sum`,
`otel_metrics_histogram`, `otel_metrics_exponential_histogram`,
`otel_metrics_summary`, `otel_logs` and `otel_traces`. An empty table has no
file: readers declare the schema, so it reads as zero rows.

## The workload seam {#seam}

**Seam:** a workload gets an [OtelRun][fabricgym.telemetry.OtelRun] as
[RuntimeContext][fabricgym.workloads.RuntimeContext]`.otel`, or `None`. It
declares nothing. Usage is in [Workloads Seam](../../seams/workloads.md).

- `fabricgym run` always starts a collector, whatever the workload: one code
  path, and impairment spans have a home.
- [trials.run][fabricgym.trials.run] starts one only with `otel=True`
  (default `False`), and raises `ValueError` unless its storage opens a run
  scope. A caller embedded in a container that cannot bind-mount, such as a
  sonic-mgmt test container, would break under an always-on default.

| Member | Contract |
|---|---|
| `endpoint` | OTLP/HTTP base URL on `127.0.0.1`. Known at construction, before anything starts |
| `subscribe(metric_names, callback)` | Each decoded gauge or sum datapoint for those names, as the spool is read. An exception in a callback is captured and re-raised from `sync()`/`stop()` |
| `sync(timeout)` | Completeness barrier; default timeout `sync_timeout_s` (60 s) |
| `read(table)` | One table as Arrow; the compacted file if it exists, else the parts, never both |
| `emit_spans(spans)` | POSTs one OTLP/HTTP JSON request to `/v1/traces`. Raises on non-2xx or transport error; empty is a no-op |

**`sync()`** polls until, for every signal, three counts are equal at one
instant, then forces a roll:

```python {caption="fabricgym/_infrastructure/telemetry/otel/collection.py (excerpt)" .illustrative}
accepted = {s: counters.receiver_accepted(s) for s in SIGNALS}
spooled = {s: counters.exporter_sent(s, f"file/{s}") for s in SIGNALS}
decoded = tailer.drain()
if all(accepted[s] == spooled[s] == decoded[s] for s in SIGNALS):
    tailer.roll_now()
```

- The counts come from the collector's own metrics endpoint, the same
  counters loss accounting uses.
- **Producers must be quiet.** Under continuous traffic the three counts may
  never meet, and `sync()` times out (`TelemetryError`) with nothing lost.
  Mid-run readers use `subscribe`, or `read()` without `sync()`.

**`emit_spans`** is how impairment firings reach the traces table: the
impairment session encodes each firing as a `SpanData`, and `encode.py`, the
codebase's one OTLP encoder, sends it through the normal ingest pipeline. The
span's shape belongs to [Impairments](impairments.md).

**After the run** no handle is needed:
[read_otel_table][fabricgym.telemetry.read_otel_table] reads one run,
[attribute_columns][fabricgym.telemetry.attribute_columns] lifts map keys
into string columns (casting is the consumer's job; the schema keeps no
types), and `RunDataLoader.otel(table)` wraps the read for reports.
[otel_sql_session][fabricgym.telemetry.otel_sql_session] (the `sql` extra,
chDB pinned in `pyproject.toml`) gives `otel.<table>` views across runs. The
views declare the DDL's column types and the session runs in UTC: inferred
types made columns `Nullable` and read nanosecond timestamps as
microseconds.

## Lifecycle {#lifecycle}

Both callers (`fabricgym/_cli/run_execution.py`,
`fabricgym/_application/trials.py`) construct an `OtelCollection` and pass
it to `RunOrchestrator`, which owns `start()`, `stop()` and `abort()`.

**Construction** runs before the run directory's other mkdirs, so a bad sink
config leaves the run scope empty. It checks each sink and resolves its
credentials (`OtelConfigError`), binds four free localhost ports (OTLP HTTP,
OTLP gRPC, metrics, `health_check`), and renders the config in memory.

**`start()`**, after the telemetry preflight:

1. Create `spool/`, `parts/`, `collector/`; write `collector/collector.yaml`.
   The `file` exporter does not create its directory.
2. `otelcol-contrib validate` in the pinned image; failure is an
   `OtelConfigError`.
3. Each sink's TCP preflight, then its schema check if it has one.
4. Sweep stale `fabricgym-otelcol-*` containers. Each carries the label
   `fabricgym.otel.marker`, the absolute path of its run's `.in_progress`
   marker. A missing marker or a dead owner is stale; an unlabelled or
   unreadable one is left alone. "Missing" means the check got a definite
   "no such file": any other error while checking the marker (such as
   another user's marker that this user cannot see) counts as a live owner,
   so the sweep never removes a collector whose owner it cannot positively
   show to be dead. A same-name container with another live
   run's marker is left alone, so the `docker run` below fails loudly.
5. `docker run -d --name fabricgym-otelcol-<run_id>-<hash> --user
   <uid>:<gid>`, with `telemetry/otel/` bind-mounted at `/otel`, sink
   credentials as environment variables, no restart policy. `--network
   host` on Linux; `-p 127.0.0.1:<port>:<port>` per port elsewhere. `<hash>`
   is 8 hex digits of the SHA-256 of the marker path: run ids are unique
   only within one results tree.
6. Wait for `health_check` to answer 200 (`start_timeout_s`, default 30 s;
   fails at once if the container exits), then POST `{}` to `/v1/metrics`
   and require 2xx. An empty envelope writes nothing.
7. Start the tailer.

Any failure runs `abort()` and raises before the workload starts.

**Around the workload** (`fabricgym/_application/orchestrator.py`), one `try`
covers everything from `start()` returning to `stop()`:

- Impairments open after `start()`, so the first firing has a collector.
- On success they close before `stop()`, so restore spans are inside its
  `sync()` barrier.
- On any `BaseException`, Ctrl-C included, impairments close first, then
  `abort()` runs, then the exception is re-raised. When a failed firing
  cancelled the workload, the impairment's error is raised instead.
- `stop()` runs after `completed_at` is recorded, so collector shutdown is
  outside the run's duration and the Prometheus export window.

**`stop()`**:

1. `sync()`.
2. Drain sinks: wait up to `sink_drain_timeout_s` (default 30 s) until each
   sink exporter has sent, failed to send or failed to enqueue as many items
   as the `file` exporter spooled. A shortfall is a sink warning.
3. Snapshot the collector's counters; they vanish with the process.
4. `docker stop -t 30` (SIGTERM flushes the `file` exporters), save
   `collector.log`.
5. Tailer drains to EOF and rolls.
6. Loss accounting, compaction, spool compression.
7. `docker rm -f`, whatever the outcome of 4 to 6.

A failure in 1 to 3 runs `abort()` and re-raises.

**`abort()`** stops the tailer, saves `collector.log`, and removes the
container without a flush. It keeps the spool and the parts, and never
raises. A SIGKILLed run leaves a container that the next run's sweep
removes.

## Loss accounting {#loss}

`OtelCollection._finish()` compares the counter snapshot with the tailer's
counts, per signal.

| Check | On failure |
|---|---|
| Receiver refused = 0 (only `memory_limiter` refuses) | Run fails |
| `file` exporter `send_failed` = 0 | Run fails |
| Receiver accepted = `file` exporter sent | Run fails |
| Tailer decoded ≥ `file` exporter sent | Run fails |
| Tailer decoded = Parquet rows written, summed over the signal's tables | Run fails |
| The spool ends on a complete line | Run fails |
| Compaction and spool compression succeed | Run fails; parts and spool kept |
| Sink `send_failed` + `enqueue_failed` = 0 | Warning, per sink |
| Sink handled = spooled within the drain timeout | Warning, per sink |

- Run failures raise `OtelLossError` before the manifest is saved, so the
  run is filed as failed with its data intact.
- **Producers must be quiet before `stop()`.** An item arriving after
  `sync()` can be counted as accepted before the next flush, and the run
  fails with "accepted N but spooled M".
- Drops on the producer's side are the producer's to judge and are not
  counted.
- The manifest's `telemetry_otel` block holds `status`, `schema_version`,
  `collector_version`, `collector_image`, `endpoint`, per-signal `accepted`,
  `spooled`, `decoded`, `refused`, rows per table, and per-sink results.
  Sink warnings also go to the manifest's top-level `warnings` list.

## Sinks {#sinks}

A sink is configuration, not code: an exporter type in the pinned image, the
signals it takes, and that exporter's config, passed through verbatim. The
fields are under `telemetry.otel` in the
[settings file](../../config/fabricgym-yaml.md).

```yaml {caption="fabricgym.local.yaml"}
telemetry:
  otel:
    sinks:
      - name: shared
        exporter: clickhouse
        signals: [metrics, logs, traces]
        preflight: clickhouse.example.com:9000       # required TCP check
        schema_check: http://clickhouse.example.com:8123
        env:
          CH_PASSWORD: clickhouse.password           # <credential entry>.<field>
        config:
          endpoint: tcp://clickhouse.example.com:9000
          database: otel
          create_schema: false
          password: ${env:CH_PASSWORD}
```

- **Secrets come only from the credential store**, through `env`. An inline
  value under a secret-looking key, an `${env:VAR}` not declared in `env`,
  and a missing credential are each an `OtelConfigError`. The rendered
  `collector.yaml` holds only the references.
- **Schema preflight** is registered per exporter type in `SCHEMA_CHECKS`;
  only `clickhouse` has one. Over ClickHouse's HTTP interface, every table
  the sink's signals need must exist with exactly the DDL's column names and
  types. `schema_check` on a type with no check is an error, so nobody
  believes they are protected when they are not.
- **`clickhouse` rules:** `create_schema: false` and `schema_check` are
  required; `json: true` and table-name overrides are refused. The exporter's
  own tables have second-precision metric times.
  `fabricgym telemetry otel ddl [--database NAME]` prints the DDL to apply.
- A sink named so that `<exporter>/<name>` collides with a component
  FabricGym renders (`file/<signal>`, `otlp_json_file/<signal>`) is refused.

Every sink problem found before the workload starts is an error, whether
at settings load, construction, `otelcol-contrib validate`, a preflight or
collector start (an exporter that fails to start). Only a sink that fails
mid-run warns, in the manifest.

## Schema contract {#schema}

The contract is FabricGym's own DDL, `otel-schema-v1.sql`, versioned
separately from the collector (`SCHEMA_VERSION = 1`).

- It is the exporter's `create_schema` DDL at the pinned version with one
  change: the metric tables' `StartTimeUnix`, `TimeUnix` and
  `Exemplars.TimeUnix` stay `DateTime64(9)`.
- **Why:** since v0.157.0 the exporter declares those columns `DateTime`,
  second precision, with no option to keep nanoseconds. That would quantize
  a run's timing and make two samples in one second indistinguishable. Logs
  and traces were already `DateTime64(9)`.
- `schema.py` parses the SQL; Arrow schemas and chDB view structures are
  derived from it, never written by hand. `MATERIALIZED` columns are
  skipped.
- `otel_traces_trace_id_ts` and its materialized view are ClickHouse-side
  indexes. They are in the printed DDL but not in the run directory, and the
  schema check does not require them.
- The image is pinned in code, not configurable:

```python {caption="fabricgym/_infrastructure/telemetry/otel/schema.py" .illustrative}
SCHEMA_VERSION = 1
COLLECTOR_VERSION = "0.162.0"
COLLECTOR_IMAGE = f"otel/opentelemetry-collector-contrib:{COLLECTOR_VERSION}"
```

**To bump the collector:** diff the new exporter's DDL against
`otel-schema-v1.sql`, re-run the golden and corpus tests, and either confirm
the schema is unchanged or cut `otel-schema-v2.sql`. Old runs can be
re-converted from their spool.

## Collector behaviours the code depends on {#verify}

Each was observed on `otel/opentelemetry-collector-contrib:0.162.0`.
Re-check them on a bump.

| Behaviour | Consequence |
|---|---|
| With `create_schema: false`, an unreachable ClickHouse does not stop the collector starting | The TCP and schema preflights are required |
| The `file` exporter does not create its directory; SIGTERM flushes it | `start()` step 1; `docker stop` in `stop()` |
| `otlp_json_file` drops its unread tail on SIGTERM | The sink-drain step |
| `otlp_json_file`'s `accepted_metric_points` counts metrics, not data points | The drain compares sink exporters, not that receiver |
| Counters have no `_total` suffix; `send_failed` series are absent while zero | A missing series reads as 0 |
| An empty envelope returns 200 and writes nothing | The endpoint probe |
| `Map` columns are stored sorted by key; duplicate keys keep OTLP order | `mapping.py` sorts |
| A top-level NaN or ±Inf attribute is `NaN`, `Infinity`, `-Infinity`; one inside a kvlist or array blanks the whole value to `''` | `mapping.py` |
| `otlpjsonfile` is a deprecated alias of `otlp_json_file` | `SPOOL_RECEIVER` uses the new name |
| `retry_on_failure` rejects a `max_elapsed_time` below `initial_interval` or `max_interval` | Set all three when shortening a sink's retry |

Attributes are stored as strings: int `'3'`, bool `'true'`, double `'0.25'`,
array and kvlist as JSON, bytes as base64. An integer datapoint lands in
`Value` as a Float64.

## Decisions {#decisions}

1. **Intercept with a collector, not hooks in the workload.** The seam is an
   OTLP endpoint URL, so a workload needs no FabricGym code and a collector
   tier could slot in later.
2. **Stock otelcol-contrib, not a custom build.** Nothing needed is missing;
   a custom build adds a Go toolchain and per-release upkeep. *Rejected:* a
   Go Parquet exporter in a custom build; the exporter's row mapping is
   internal to its module and would be copied anyway.
3. **`file` spool plus a FabricGym tailer.** The first hop is a local append
   and the spool is replayable, so loss checks are equalities. *Rejected:*
   an `otlphttp` exporter into an in-process receiver; it puts an HTTP
   server in the durable path, needs a `file_storage` queue (a spool by
   another route), and splits loss accounting with no replay. *Reverse by*
   adding that exporter; the seam is unchanged.
4. **One Docker container per run.** Docker is already required. *Rejected:*
   a native binary as a subprocess; download, checksum and cache code would
   be ours. *Reverse* behind `OtelCollection`.
5. **Always on for CLI runs.** *Reverse with* a workload capability flag.
6. **Completeness through `sync()`**, not a new workload phase. It shares
   counters with loss accounting. *Alternative:* a post-run finalize phase.
7. **Generic live subscriptions.** Collection knows nothing about any
   workload's metrics; the workload turns datapoints into progress events,
   which impairment triggers anchor on. No polling of a store.
8. **Sinks read the spool.** *Rejected:* sinks in the ingest pipeline
   (duplicates, [above](#ingest)); deduplicating in the tailer (hides the
   symptom while the producer still logs drops); a second collector per run
   (two containers, still needs a JSON spool).
9. **The spool is kept, compressed.** Parquet is a lossy projection:
   attribute values become strings. The spool allows re-conversion after a
   mapping fix or schema bump. *Reverse by* deleting it after loss
   accounting passes.
10. **Compact at run end; parts only under `parts/`.** A finished run holds
    at most seven Parquet files.
11. **Sinks are config, not a plugin seam.** Every per-sink element is data,
    and any contrib exporter works. *Reverse with* a seam when a sink needs
    code, such as a FabricGym-managed store; that sink would fail the run.
12. **Sink problems before the workload are errors; mid-run only warns.** The
    operator can fix them before spending lab time.
13. **Own DDL, current collector.** *Rejected:* pinning v0.156.0, the last
    release with nanosecond metric times. *Reverse by* adopting the
    exporter's schema if it restores them.
14. **No Prometheus forward.** Nothing reads pushed data from Prometheus.
    *Reverse with* a `prometheusremotewrite` sink, no code.
15. **chDB as the SQL layer, as an optional extra.** *Rejected:* DuckDB; it
    ran 12 of the 25 corpus queries and truncated nanoseconds to
    microseconds silently.

## Known limitations {#limitations}

- **Plain controller host only.** A caller inside a container cannot
  bind-mount run-directory paths into a container it starts, and a
  collector on another host is not supported.
- **Attribute value types are not kept in Parquet.** The spool keeps them.
- **Spool size.** About 122 B per bare datapoint as JSON, several times
  that with attributes, before run-end compression.
- **`sync()` and `stop()` need quiet producers** ([seam](#seam),
  [loss accounting](#loss)).
- **One chDB session per process.** A view over a live run's parts does not
  follow compaction's rename; re-create the session after the run. A run
  directory whose path contains `*`, `?`, `{` or `}` is refused.
- **A collector failure mid-run is detected, not survived.**
- **A failed run can lose its restore spans.** `abort()` does not flush.
  `impairments.json` in the run directory still has the record.
- **Live subscriptions deliver gauge and sum points only.**

## Key files and tests {#tests}

| Behaviour | Pinned by |
|---|---|
| Mapping equals the real `clickhouse` exporter, row for row, including spans from `emit_spans` | `tests/integration/otel/test_golden.py` |
| 25 query shapes return identical rows under chDB and ClickHouse | `tests/integration/otel/test_corpus.py`, `corpus.jsonl` |
| Idle run, killed collector, sink outage with zero duplicates, sink drain, pre-start sink errors | `tests/integration/otel/test_failures.py` |
| Lifecycle, `sync()`, loss checks, sweep | `tests/unit/infrastructure/telemetry/otel/test_collection.py` |
| Arrow schemas against the DDL; nanosecond metric times | `.../otel/test_schema.py` |
| Mapping edge cases | `.../otel/test_mapping.py` |
| Sink envelope and credential rules | `.../otel/test_sinks.py` |
| Orchestrator ordering | `tests/unit/application/test_orchestrator_otel.py` |
| `otel=True` | `tests/unit/application/test_trials_otel.py` |

The integration tests need Docker; see [Testing](../testing.md). To build a
run directory in a plugin's tests without a collector, use
[write_spool][fabricgym.testing.write_spool].
