---
nav-order: 2
---
# Architecture

FabricGym is a harness: it deploys a fabric, runs a workload on it, collects
telemetry while the workload runs, stores the result, and reports on stored
results. Everything specific to one kind of traffic, one topology shape or
one report is a plugin, including the ones that ship in core. This page
maps the code. [How a Run Works](run-lifecycle.md) follows one command
through it.

## Why plugins and not a library {#why-plugins}

FabricGym owns the run and calls the plugin, where a library would be
called from the user's own orchestration. That was chosen because:

- **The lifecycle cannot be got wrong.** Core sequences telemetry start,
  the workload, the export and the manifest, so a plugin author cannot
  forget a step or order two wrongly.
- **Every workload gets the same CLI**: `fabricgym run <workload>`, with
  generated `--help` and one set of shared options.
- **Results have one shape**, so statistics, adaptive sampling and reports
  work on every workload without per-workload glue.
- **Plugins are discoverable and shareable**: install the package, and it
  is listed.

The cost is inversion of control, and all-or-nothing adoption for someone
who already has orchestration. [fabricgym.trials.run][fabricgym.trials.run]
is the answer to that: a test that drives its own traffic passes one trial
as a callable and still gets the run lifecycle. It goes through the same
orchestrator, so the library route is a thin layer over the plugin
internals, not a second implementation.

## The package map {#packages}

The wheel ships one import package, `fabricgym`.

| Path | What it holds |
|---|---|
| `fabricgym/_cli/` | Typer commands. Parses arguments, composes the pieces, prints. The console script is `fabricgym._cli.main:main` |
| `fabricgym/_application/` | Orchestration: fabric resolution and build, the run orchestrator, the trial loop, impairment scheduling |
| `fabricgym/_domain/` | Pydantic models and registries with no I/O: fabric, site, bound and deployed topologies, workloads, runs, results, impairment declarations, chart specs |
| `fabricgym/_infrastructure/` | Adapters that touch the outside world: deployers, NOS renderers, workload runners, the telemetry stack and the per-run collector, results storage |
| `fabricgym/_methodologies/` | Methodologies and experiments: the registry, the experiment record and event log, the step runner, and the built-in `link_failure` methodology |
| `fabricgym/_reporting/` | Reports, roles, sources, panels and the HTML renderer |
| `fabricgym/_analysis/` | Statistics, sampling strategies, ECMP analysis |
| `fabricgym/_validation/` | Fabric pre-flight checks, results validation, the fabric-file linter |
| `fabricgym/_config/` | Settings, the lab directory layout, and the installation (`_config/installation/`) |
| `fabricgym/_utils/` | Logging, atomic writes, SSH and Docker helpers |
| `fabricgym/_results/` | The results tree on disk: run directories, ids, protection, queries. Standard library only, apart from one lazy import of the installation to find the results root, so the telemetry exporter container mounts it alone |
| `fabricgym/*.py`, `fabricgym/fabric/` | The **public namespaces**: thin modules that re-export from the packages above |
| `fabricgym/_api_meta.py` | The stability and first version of every public surface |
| `docs-tools/` | `fabricgym-docs`, the generator for this site. A separate, dev-only distribution; never in the wheel |

A leading underscore means private. Nothing outside the repository should
import from an underscore package, and nothing inside promises its names
stay put.

Three data trees at the repository root ship inside the wheel, under
`fabricgym/_payload/`, and `fabricgym setup` copies them into a workspace:

| Tree | Contents |
|---|---|
| `fabric/` | `profiles/`, `platforms/`, `configs/` (config templates), `schemas/`, `examples/` |
| `config/` | `fabricgym.yaml` (the shipped defaults), `schemas/`, the `*.example` files |
| `telemetry/` | The Compose file for the metrics stack, its exporter and the Prometheus configuration |

The `force-include` table in `pyproject.toml` is the exact list. A new file
under one of these trees is not shipped until it is covered there.

## Import bands {#bands}

`tach.toml` sorts the packages into six bands. A band may import the bands
below it, never one above, and no import cycle is allowed anywhere
(`forbid_circular_dependencies = true`). `just tach` checks it, and
`just check-quick` includes it.

| Band | Packages | May import |
|---|---|---|
| nos | `fabricgym.sonic`, the in-wheel NOS package | the public namespace modules only |
| entrypoint | `_cli`, and the public namespace modules | everything below |
| support | `_analysis`, `_validation`, `_reporting`, `_methodologies` | service, domain, foundation |
| service | `_application`, `_infrastructure` | domain, foundation |
| domain | `_domain` | foundation |
| foundation | `_config`, `_utils`, `_results` | nothing of FabricGym's |

Packages in the same band may import each other. The top-level `fabricgym`
package and each public namespace module are also marked `utility`, which
lets any band import them (for `fabricgym.__version__`, say).

The nos band holds a NOS package built like an outside NOS plugin: nothing
in core imports it, since core reaches it through its `fabricgym.nos` entry
point, and it imports only the public modules. The entrypoint band is
closed, so the nos band cannot reach past it into the private bands.
Two checks back this up. `tests/unit/sonic/test_package_boundary.py` also
catches relative and string imports, which tach does not see, and imports
from the top-level `fabricgym` package's own files (such as
`fabricgym/__init__.py` or `fabricgym/_version.py`): that package is
`utility` with no band, so tach's band rule does not apply to them. And
`just nos-gate` (in `just check-quick`) fails on a NOS name (`sonic`, `eos`,
`nxos`, `ceos`, `srlinux`) in a code literal or identifier anywhere in
`fabricgym/` outside the NOS packages; comments, docstrings and
`description=`/`help=` text are exempt, and the sites that must stay are
listed in `tools/nos_gate.py` with their reasons.

What the bands do **not** enforce today:

- **`_application` and `_infrastructure` share the service band.** The
  intent is that orchestration reaches adapters only through `Protocol`
  interfaces it owns. In practice the orchestrator imports
  `WorkloadRunner` from `_infrastructure/workloads/protocols.py`, and
  other crossings exist, so the two were put in one band to make the
  check pass. Do not add new crossings; do not assume the split is clean.
- **`fabricgym.impairments` and `fabricgym.testing` have no entry** in
  `tach.toml`, neither as a module nor as an interface, so tach checks
  nothing about them.
- **Some `fabricgym/` directories are never checked.** The `exclude`
  entries for repo-level directories (`fabric`, `telemetry`, `workloads`,
  `config`, ...) match a directory of that name at any depth, so tach skips
  `fabricgym/fabric/`, `fabricgym/_infrastructure/fabric/`,
  `fabricgym/_infrastructure/telemetry/` and
  `fabricgym/_infrastructure/workloads/` too. Anchoring them (`./fabric`)
  surfaces existing service-to-support imports in those directories, which
  have to be fixed first.
- **The interface lists are hand-maintained.** Each `[[interfaces]]` block
  repeats a namespace's `__all__`. A unit test compares the two for only
  four namespaces (`installation`, `methodologies`, `reporting`, `runs`).

## Public namespaces {#namespaces}

A public namespace is a module that holds no implementation: a map from
each exported name to the private module that defines it, loaded on first
access.

```python {.illustrative caption="fabricgym/trials.py"}
from typing import TYPE_CHECKING

from fabricgym._lazy import ExportMap, lazy_exports

_EXPORTS: ExportMap = {
    "run": ("fabricgym._application.trials", "run_trials"),
    "OtelSettings": "fabricgym._config.settings",
    "TrialRunResult": "fabricgym._application.trials",
}
__all__ = sorted(_EXPORTS)
__getattr__, __dir__ = lazy_exports(globals(), _EXPORTS)

if TYPE_CHECKING:
    from fabricgym._application.trials import TrialRunResult  # noqa: F401
    from fabricgym._application.trials import run_trials as run  # noqa: F401
    from fabricgym._config.settings import OtelSettings  # noqa: F401
```

- **`_EXPORTS`** maps a public name to its module, or to
  `(module, attribute)` when the public name differs from the private one.
- **`__all__`** is the sorted keys. It is the definition of the namespace's
  surface; the reference pages and the surface tests read it.
- **`lazy_exports`** (`fabricgym/_lazy.py`) returns a module-level
  `__getattr__` that imports the private module on first access and caches
  the value in the module's globals, and a matching `__dir__`.
- **The `TYPE_CHECKING` block** repeats the imports so type checkers and
  editors resolve the names. It must be kept in step with `_EXPORTS` by
  hand.

Laziness is a contract, not an optimisation. `import fabricgym` must not
load `_infrastructure`, `_application` or `_cli`, and authoring a report
through `fabricgym.reporting` must not load the run machinery.
`tests/unit/test_lazy_imports.py` checks both in a fresh interpreter.

The root package exports `__version__` and the subject names only, and
loads each subject on attribute access. The documented import style is
`from fabricgym import trials`.

Two namespaces differ:

- `fabricgym.fabric` is a package, so that `fabricgym.fabric.templates`
  can be a namespace under it. Its `__getattr__` handles `templates`
  itself, since a submodule is not an `_EXPORTS` entry.
- `fabricgym.testing` is an ordinary module with real code and an explicit
  `__all__`. It is imported by name and is not a root subject.

`fabricgym/_api_meta.py` records, for every namespace, entry-point group
and top-level CLI command, a stability and the version it first appeared
in. [Public API and Versioning](public-api.md) covers it and the steps for
adding to any of them.

## Registries and entry-point groups {#registries}

Every seam is one entry-point group and one registry that reads it through
`importlib.metadata`. **Built-ins use the same seam**: core's workloads,
templates, impairments, reports, panels and its methodology are entry
points in core's own `pyproject.toml`. There is no private registration
path, which is what keeps the plugin contract honest. When you add a
built-in, add an entry point; do not import and register it by hand.

| Group | Read by | Entry point names |
|---|---|---|
| `fabricgym.workloads` | `WorkloadRegistry` in `_domain/workloads/registry.py` | a `WorkloadDefinition` |
| `fabricgym.fabric.templates` | `TemplateRegistry` in `_domain/fabric/templates/registry.py` | a `TemplateDefinition` |
| `fabricgym.impairments` | `ImpairmentRegistry` in `_domain/impairments/registry.py` | an `ImpairmentDefinition` |
| `fabricgym.methodologies` | `MethodologyRegistry` in `_methodologies/registry.py` | a `Methodology`, or a list |
| `fabricgym.reports`, `fabricgym.roles`, `fabricgym.sources` | `_reporting/discovery.py` | a `Report`, `RoleSpec` or `SourceSpec`, or a list |
| `fabricgym.panels` | `PanelRegistry` in `_reporting/panels.py` | a `Panel`, or a list |
| `fabricgym.setup` | `_config/installation/components.py` | a `SetupComponent` |
| `fabricgym.docs` | `docs-tools/`, not core | a package directory |

Those ten are declared in `_api_meta.ENTRY_POINT_GROUPS`, and
`tests/unit/test_api_meta.py` pins that set against the group constants
core reads.

> [!NOTE]
> An eleventh group name exists in the code: `fabricgym.site_files`
> (`SITE_FILES_GROUP` in `_methodologies/site_files.py`, exported from
> `fabricgym.methodologies`). Core defines its contract but does not read
> the group itself, and it has no entry in `ENTRY_POINT_GROUPS` or a seam
> page today.

How discovery behaves, which every registry follows:

- **Discovery is explicit and idempotent.** A command calls
  `discover_plugins()` when it needs a seam. Calling it twice is safe.
- **A broken plugin never takes the CLI down.** A load failure is logged
  and skipped. For workloads the registry also keeps it in
  `load_failures`, and `fabricgym run` registers a stub subcommand under
  the plugin's name that prints the real error and exits 1, so the user
  does not get "No such command".
- **Names are `vendor.name`.** The qualified name is unique and is what
  manifests store; the short name works while it is unambiguous. See
  [Names](../seams/index.md#naming).

The seam pages under [Plugin Seams](../seams/index.md) document each
contract from the plugin's side.

## Where each concept lives {#vocabulary}

The words are defined for users in
[Core Concepts](../start/concepts.md). This table maps each to the code,
the CLI and the disk. File paths are relative to a `fabric/` tree or to the
results root.

| Concept | In the code | CLI | On disk |
|---|---|---|---|
| Fabric | `FabricSpec`, `_domain/fabric/spec.py` | `fabric init`, `fabric build` | `specs/<fabric>.yaml` |
| Site | `SiteSpec`, `_domain/fabric/site.py` | `fabric build --site` | `sites/<site>.yaml` |
| Bound topology | `BoundTopology`, `_domain/fabric/bound.py` | written by `fabric build` | `bound/<fabric>@<site>.yaml` |
| Deployed topology | `DeployedTopology`, `_domain/fabric/deployed.py` | written by `fabric deploy` | `deployed/<fabric>@<site>.yaml` |
| Target | `Target`, `_methodologies/target.py`: a deployed topology as a methodology sees it | `experiment create --target` | the deployed file |
| Workload | `WorkloadDefinition` (what a plugin publishes) and `Workload` (one run's configuration) | `run <workload>` | none |
| Run | `Run` (being executed), `RunOrchestrator` (executes it), `RunResults` (its results, saved as the manifest), `RunStatus` | `run`, `results` | `runs/<run id>/manifest.json` |
| A run read back | `StoredRun`, `_reporting/resolve.py`: what a report reads | `results show`, `results generate` | the run directory |
| Report | `Report`, `_reporting/report.py` | `results check`, `results generate` | `reports/<run id>/` |
| Methodology | `Methodology`, `_methodologies/values.py` | `methodology list` | none |
| Step | `Step`, `_methodologies/values.py`: one run a plan calls for | previewed by `experiment validate` | none |
| Slot | `Slot`, `_reporting/slots.py`: a place in a report that runs fill | none | none |
| Experiment | `Experiment`, `_methodologies/grouping.py`: built from the results tree whenever needed, never stored | `experiment run <name>` | the runs tagged with its name |
| Experiment record | `ExperimentRecord`, `_methodologies/record.py` | `experiment create` | `experiments/<name>/experiment.yaml`, with `experiment.jsonl` beside it |
| Impairment | `ImpairmentSpec` (a declaration), `ImpairmentDefinition` (a kind) | `run --impairments`, `impairments recover` | the ledger, `impairments/<fabric>.yaml` in the fabric tree |
| Installation | `Installation`, `_config/installation/api.py` | `setup` | the bootstrap directory, `.fabricgym/` |

A bound or deployed file for the built-in local site has no `@<site>` part.
Two tags carry the experiment concepts on a run: `experiment` holds the
experiment's name (`EXPERIMENT_TAG`), and `fabricgym.methodology` holds the
methodology id (`METHODOLOGY_TAG`). Tags match the concept names, with no
aliases.

The directory layout of a `fabric/` tree is data, not convention scattered
through the code: `KINDS` in `_domain/fabric/layout.py` lists every file
kind with its directory, its path pattern and its schema.

## CLI design rules {#cli-rules}

`fabricgym --help` groups the commands into four panels in the order a user
meets them. `_ENTRIES` in `_cli/main.py`, which `_build_app` reads, is the
source.

| Panel | Commands |
|---|---|
| Setup | `setup`, `fabric` |
| Run | `run`, `experiment`, `methodology`, `smoke`, `impairments` |
| Results | `results`, `artifacts` |
| Cleanup | `cleanup` |

`config`, `telemetry` and `version` are hidden from the default help and
shown by `--help-all` (`-H`). They work either way, and the
[Command Line](../cli/index.md) reference documents them, marked
advanced: `collect_cli` in `docs-tools/fabricgym_docs/collect_cli.py` walks
the `--help-all` app (`_build_app(show_all=True)`).

The rules a new command follows:

- **The front door over symmetry.** Top-level help answers "where do I
  start?". It does not list every group.
- **Verbs that carry intent.** `fabric precheck` validates a file before
  use; `fabric drift` checks a live fabric. One verb that chose between
  them by its input was rejected: a missing SSH setting would quietly
  turn a live check into a file check.
- **Guess only when a wrong guess is loud.** The report for a run is never
  inferred from its manifest: one run can satisfy several reports, and a
  wrong report looks like a right one. `results check <report-id>` and
  `results generate <report-id>` take the id, for the same reason each
  workload is an explicit `run` subcommand.
- **One handler per action.** When an action has two command paths, both
  resolve to one function through a registry. Copies with "keep these in
  sync" comments are not allowed.
- **Commands are generated from definitions where they can be.** The `run`
  subcommands do not exist in the source: `build_run_app` in `_cli/run.py`
  makes one per registered workload and builds its options from the
  definition's parameters.
- **Only `setup`, `help` and `version` run without an installation.** Every
  other command opens the installation in `main_callback` and exits 1 with
  the reason when there is none. `--help` on any command is exempt.

### The cleanup registry {#cleanup-registry}

Every area's teardown is reachable two ways, `fabricgym <area> cleanup` and
`fabricgym cleanup <area>`, and both are the same function. The handler
registers itself in its own area module by stacking two decorators:

```python {.illustrative caption="fabricgym/_cli/telemetry.py"}
@telemetry_app.command("cleanup")
@register_cleanup(name="telemetry", summary="Stop the telemetry stack")
def telemetry_cleanup(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompts"),
) -> None: ...
```

`register_cleanup` (`_cli/_cleanup_registry.py`) appends a
`CleanupAction(name, summary, handler, depends_on)` and returns the
function unchanged. A duplicate name raises `ValueError`. `_cli/cleanup.py`
imports each area module to trigger registration, then adds one top-level
subcommand per action. It also defines `cleanup all`, which runs every
action in `depends_on` order, keeps going past a failure, and exits 1 if
any action failed. `--dry-run` lists the actions; `--yes` is forwarded to
each handler that takes one.

The areas today are `fabric` and `telemetry`.

Invariants:

- A cleanup handler lives with its area's other subcommands, never in
  `cleanup.py`, which holds only the registry loop and `all`.
- Each handler is registered once and reachable from exactly two paths
  that resolve to the same function object.
- No `cleanup` or `destroy` command exists outside the registry.
- Adding a teardown edits one source file, the area module, plus the
  area map in the test below, and one import line in `cleanup.py` if the
  area module is new.

`tests/unit/cli/test_cleanup_consistency.py` checks the two paths, the
identity of the handlers, and that no `cleanup` or `destroy` verb bypasses
the registry. Its `AREA_TO_MODULE` map must gain the new area.

**`cleanup` and `stop` are different verbs.** `cleanup` is the area's full
teardown, including peripheral state, and is the only verb mirrored to the
top level. `stop` is narrower and stays local.

| Area | `cleanup` | `stop` |
|---|---|---|
| `fabric` | Destroy a deployed topology | none |
| `telemetry` | Stop the stack and clean up its port forwards | Stop the stack only |

`cleanup all` is meant to touch only running processes and deployed
fabrics, never results, configuration or installed packages. Nothing in
the code enforces that: each handler is trusted to honour it. Keep it true
when you write one.

One trap when calling a Typer handler directly, as `cleanup all` does: an
undeclared argument's default is a Typer option object, which is truthy,
so `if yes:` would pass without the flag. `_resolve_handler_kwargs` in
`cleanup.py` resolves each parameter to its real default first. Reuse it
rather than calling handlers bare.
