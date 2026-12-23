# FabricGym - Data Center Network Benchmarking Framework

A Python-first testing and telemetry harness for data center network fabrics: describe a fabric, deploy it on containers or real switches, run AI/ML workloads against it, collect telemetry while they run, and generate reports you can compare across runs. It measures what traffic delivers across the fabric, such as per-flow and aggregate bandwidth and how flows share links, rather than packets per second.

FabricGym is methodology-neutral: a test methodology plugs in as a plugin-published `Methodology`, a plan of many runs with a report that reads them back, and applying one to a fabric makes an experiment. See [Core Concepts](docs/site/start/concepts.md) for how the harness and the methodologies it hosts relate.

## How it works

FabricGym separates **what** you build from **where** it lands:

```text
fabric spec (WHAT) + site file (WHERE)  →  fabric build  →  bound topology
  →  fabric deploy  →  DeployedTopology  →  run <workload>  →  results/runs/<run_id>/
  →  fabric cleanup
```

The same fabric spec, say "a 2-spine, 2-leaf Clos running BGP", pairs with different sites: containerlab on a laptop, physical switches in a lab, or a many-NIC host. Results from all of them share one schema and one reporting pipeline. Workloads, topology templates, impairments, reports and methodologies are all plugins, discovered through Python entry points, so a separate package can add one without changing FabricGym.

## Quick start

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), [just](https://just.systems/), Docker with the Compose V2 plugin and, for virtual fabrics, [containerlab](https://containerlab.dev/) (native or as its Docker image). The CLI runs from a clone of this repository:

```bash
git clone https://github.com/keysight/fabricgym.git fabricgym
cd fabricgym
just init                    # one step: dependencies, git hooks, shell completion, default settings
bin/fabricgym setup verify   # environment health check

bin/fabricgym smoke          # about 30 s: deploys a 2-host virtual network and runs a test
bin/fabricgym results latest # the run's metrics
```

`bin/fabricgym` is a thin wrapper around `uv run fabricgym`. The [install guide](docs/site/start/install.md) has the prerequisite install commands and the rest of a first session.

## Documentation

The docs site is built from this repository with `just docs::site` (or `just docs::serve` to browse it locally). Its pages are Markdown, readable here too:

- **Getting Started:** [Getting Started](docs/site/start/index.md) (the mental model), [Install and First Run](docs/site/start/install.md), [Core Concepts](docs/site/start/concepts.md).
- **Guides:** step-by-step walkthroughs, one per task — [The Fabric Lifecycle](docs/site/guides/fabric.md), [Running Workloads](docs/site/guides/running-workloads.md), [Impairing a Run](docs/site/guides/impairments.md), [Working with Results](docs/site/guides/results.md), [Experiments](docs/site/guides/experiments.md), [Telemetry](docs/site/guides/telemetry.md), [Configuration](docs/site/guides/configuration.md) and [Troubleshooting](docs/site/guides/troubleshooting.md).
- **Extending:** [Plugin Seams](docs/site/seams/index.md), one page per plugin seam, each with a worked plugin and its test.
- **Contributing:** [Contributing](docs/site/contributing/index.md), with [Development Setup](docs/site/contributing/setup.md), [Testing](docs/site/contributing/testing.md), [Architecture](docs/site/contributing/architecture.md), [Design](docs/site/contributing/design/index.md), [Public API and Versioning](docs/site/contributing/public-api.md), [Known Limitations](docs/site/contributing/limitations.md) and [Writing Documentation](docs/site/contributing/docs.md).
- **API Reference, Command Line, Configuration and Files:** every public Python name, CLI command and configuration file, generated from the code when the site is built. Example fabric and site pairs are in [`fabric/examples/`](fabric/examples/README.md).

## Development

```bash
just init        # one-time: dependencies, default settings, git hooks, completion
just check       # lint, typecheck and unit tests
just docs::check # the documentation gates
just             # every recipe
```

Git hooks run ruff on every commit and mypy, the unit tests, the schema check and the docs gates on every push; the post-checkout and post-merge hooks keep dependencies in sync as you pull or switch branches.

## License

FabricGym is licensed under the [Apache License 2.0](LICENSE). Copyright 2025-2026 Keysight Technologies; see [NOTICE](NOTICE).
