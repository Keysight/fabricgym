# Exporters

Small Prometheus exporters that the telemetry stack's
`docker-compose.yml` runs. Each service mounts this directory read-only at
`/app` and runs one script with the stock `python:3.14-slim` image, so
they use the standard library only. Prometheus scrapes them by the job
names in `prometheus/prometheus.yml`; the host ports are configurable
(`FABRICGYM_EXPORTER_PORT`).

Switch telemetry from real devices does not come from here: it is
collected over gNMI, by gnmic in subscribe mode or, for Get-only targets
such as sonic-vs, by the polling exporter in `../gnmi-exporter/`.

| File | Service | What it exports |
|---|---|---|
| `fabricgym_exporter.py` | `fabricgym_exporter`, port 9108 | The latest run's KPIs (ideal ratio, throughput, retransmits, JCT, validation timing), read from its `manifest.json` through the results library (`fabricgym/_results`, mounted alone). |
| `exporter_guards.py` | (imported by `fabricgym_exporter.py`) | Startup check: the exporter exits non-zero when its artifacts root is missing rather than serving empty metrics. |
