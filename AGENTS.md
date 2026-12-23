# AGENTS.md

Instructions for coding agents working on FabricGym, and a fast orientation
for people. Contributor depth is on the docs site's Contributing section,
written under `docs/site/contributing/`; [CONTRIBUTING.md](CONTRIBUTING.md)
is the short version.

FabricGym is a Python 3.12+ harness that describes a data center fabric,
deploys it (containerlab, physical switches over SSH, or a many-NIC host),
runs workloads against it, collects telemetry and reports on stored runs.
User documentation is the docs site, written under `docs/site/`.

## Commands

Tasks run through `just` (`just` alone lists them); dependencies through `uv`.

- `just init`: one-time. `setup`, git hooks, and shell completion. It
  appends a line to `~/.zshrc` or `~/.bashrc`; use `just setup` to avoid that.
- `just setup`: dependencies (`uv sync --inexact`, dev group plus the
  `analysis` and `sql` extras) and a portable installation inside the
  clone. The post-checkout and post-merge hooks run it.
- `just check-quick`: ruff, mypy, import bands
- `just check`: the above plus unit tests with coverage (fail-under 90)
- `just check-ci`: lint, fmt-check, schema-check, lint-fabric, typecheck,
  tach, unit (with coverage) + integration tests, then
  `docs::test`, `docs::check` and `docs::public` (the public site build,
  as CI runs it). `docs::public` refuses a venv with plugins installed, so
  in one it fails last; run it from a fresh clone synced with
  `just setup-exact`.
- `just test-unit` / `test-integration`;
  `just test-dev` runs both without coverage
- `just test-clab`: deploys real containerlab labs; needs Docker; opt-in
- `just test-install`: installs the wheel in empty containers; needs
  Docker; opt-in
- `just lint` / `lint-fix` / `fmt` / `fmt-check` / `typecheck` / `tach`
- `just gen-schemas`: regenerate the JSON schemas (`fabric/schemas/`,
  `config/schemas/`, `fabricgym-schema.json`); `just schema-check` fails
  when they are stale
- `just docs::site` / `docs::serve` / `docs::check` / `docs::test`
- One test: `uv run pytest tests/unit/path/to/test_x.py -k name`
- The CLI from a clone: `bin/fabricgym ...` (wraps `uv run fabricgym`)

Send the output of anything long (tests, builds, deploys) to a file and
read the file; do not pipe it through `head` or `tail`.

Git hooks: ruff and ruff-format on commit; mypy, the unit suite, the
schema check and `just docs::check` on push. A push takes minutes; run it
in the background and report its result.

## Layout

    fabricgym/
      analysis.py fabric/ impairments.py installation.py methodologies.py
      reporting.py runs.py telemetry.py testing.py trials.py workloads.py
                        public namespaces: thin, lazily imported re-exports
      _cli/             Typer commands; entry point fabricgym._cli.main:app
      _analysis/ _validation/ _reporting/ _methodologies/
      _application/     orchestration: runs, fabric build and resolution,
                        trials, impairments
      _infrastructure/  adapters: deployers and NOS adapters, workload
                        runners, telemetry, storage
      _domain/          Pydantic models and registries; no I/O
      _config/ _utils/
      _results/         results-directory library (stdlib only; the
                        telemetry exporter mounts it alone)
      _api_meta.py      stability and first version of every public surface
    fabric/             shipped profiles, platforms, config templates,
                        schemas and example fabrics
    config/             default settings and their schemas
    telemetry/          Compose stack, gNMI exporter, attached-mode stack
    workloads/          host-side helper scripts (pktgen)
    docs/site/          hand-written pages of the docs site
    docs-tools/         the site generator (fabricgym_docs); never shipped
    tests/              unit, integration, clab, install

## Import boundaries (tach.toml, `just tach`)

Five bands; a module may import its own band and lower ones, never higher,
and no cycles anywhere:

| Band | Packages |
|---|---|
| entrypoint | `_cli`, the public namespace modules |
| support | `_analysis`, `_validation`, `_reporting`, `_methodologies` |
| service | `_application`, `_infrastructure` |
| domain | `_domain` |
| foundation | `_config`, `_utils`, `_results` |

`_application` and `_infrastructure` share a band, so an application module
may import an adapter today. `_domain` imports nothing above foundation and
does no I/O. `fabricgym.impairments` and `fabricgym.testing` have no
`tach.toml` entry yet, so tach does not police them.

## Public API

- Everything public is exported from exactly one namespace module and
  listed in its `__all__`. Everything else is under an underscore package.
  Plugins and embedders never import `fabricgym._*`.
- To add or remove an export: edit the namespace's `__all__`; edit its
  `[[interfaces]] expose` list in `tach.toml` if it has one; give the
  object a docstring with a one-line summary and a `Since: vX.Y.Z` line.
- A new namespace, entry-point group or CLI command also needs an entry in
  `fabricgym/_api_meta.py` (stable, experimental or deprecated, and the
  version it arrived in).
- `Since:` rules, enforced by `just docs::check`: one per docstring, in the
  form `vX.Y.Z`; a member is never earlier than its parent. Name the
  release that will ship it: between releases the check accepts the next
  patch, minor or major; in a tag build, nothing newer than the version
  being built.
- Undocumented exports and thin docstrings are ratchets
  (`docs-tools/docstring-baseline.txt`, `detail-baseline.txt`): the counts
  may only go down.
- A docstring `Example:` is a fenced `python` block, not `>>>` prompts.
  `just docs::test` runs it. Mark the fence `{.illustrative}` when it needs
  a lab, a container runtime or a vendor wheel.
- `import fabricgym` must stay light: the namespaces load lazily
  (`tests/unit/test_lazy_imports.py`). Docs use `from fabricgym import
  workloads`.
- The version lives only in `pyproject.toml`.
- Versioning and breaking-change policy: `docs/site/contributing/public-api.md`.
  A breaking change says so in the commit body (`Breaking: ...`) and in
  `CHANGELOG.md` under Unreleased.

## Plugins and seams

- A plugin is a Python package that registers objects in entry-point
  groups. The groups are listed in `ENTRY_POINT_GROUPS` in
  `fabricgym/_api_meta.py`: `fabricgym.workloads`,
  `fabricgym.fabric.templates`, `fabricgym.impairments`,
  `fabricgym.methodologies`, `fabricgym.reports`, `fabricgym.panels`,
  `fabricgym.roles`, `fabricgym.sources`, `fabricgym.setup`,
  `fabricgym.docs`.
- The built-ins register through the same groups in `pyproject.toml`.
  Never add a private path for core's own workloads, templates or reports.
- Core carries no knowledge of a particular traffic generator or vendor
  plugin.
- A contribution's qualified name is `vendor.name` and is stored in run
  manifests: do not rename one. The entry-point object is named
  `<kind>_definition`. A plugin distribution is `fabricgym-<name>`, one dash.
- Each seam has a page under `docs/site/seams/` with a worked plugin and a
  test that needs no lab. Keep it true when a contract changes.

## Conventions

- Fail loudly. A missing prerequisite, unreachable interface or absent
  telemetry is an error with a message that says what to do, never a
  silent fallback.
- Workload traffic uses the fabric interface. Nothing falls back to the
  management interface.
- Data crossing a layer is a Pydantic v2 model, not a dict.
- Logs go through structlog with snake_case event names; user-facing CLI
  output goes through the Rich console.
- Files a run depends on (manifest, parquet, bound and deployed
  topologies, reports) are written with `fabricgym/_utils/atomic.py`.
- CLI: a teardown command is registered with `register_cleanup`
  (`fabricgym/_cli/_cleanup_registry.py`) in its own area module and is
  then reachable as `<area> cleanup` and `cleanup <area>`
  (`tests/unit/cli/test_cleanup_consistency.py`). Use only typer's public
  API outside `_cli/_completion.py`
  (`tests/unit/cli/test_typer_public_api.py`). Do not infer a workload or
  a report from its input; the user names it.
- Prose says FabricGym; code, commands, packages and paths say `fabricgym`.
  Environment variables are `FABRICGYM_*`.
- Commits follow Conventional Commits: `type(scope): summary`.
- Fix a defect where it lives, not in the caller that exposed it, and look
  for the same pattern in sibling callers first. If only one caller gets a
  guard, say why the others do not need one.
- Never commit a lab's hostnames, internal domains, addresses, credentials
  or customer names. Lab files live in a separate lab repository that
  `config/labs.yaml` lists; `fabric/credentials/` is gitignored.

## Testing

- Unit tests set `pytestmark = pytest.mark.unit`; markers are strict
  (`pytest.ini`).
- Every test gets its own temporary installation, and real container
  teardown is blocked, by autouse fixtures (`tests/conftest.py`,
  `tests/unit/conftest.py`). Mark a test `no_installation` to opt out. Do
  not read or write the developer's own installation from a test.
- `tests/integration/fabric/` pins the bound topology of every file in
  `fabric/examples/` against a golden. Regenerate with
  `FABRICGYM_UPDATE_GOLDEN=1 uv run pytest tests/integration/fabric/ -k <name>`,
  then run again without the variable and review the diff.
- Run CLI-invoking tests with `env -u FORCE_COLOR` if your shell sets it.
- `pytest.ini` deselects the `clab` and `install` tiers, so a bare
  `uv run pytest` never deploys labs or containers; `just test-clab` and
  `just test-install` select them with `-m`.
- Use documentation addresses (`192.0.2.x`, `example.com`) in tests and docs.
- When mutation-testing, clear bytecode first:
  `find . -name __pycache__ -prune -exec rm -rf {} +`. A value changed and
  reverted within one second can leave a stale `.pyc`.
- Physical deploys, chassis fabrics and GPU impairments cannot be
  exercised without lab hardware. Say which tiers you ran and which you
  could not.

## Documentation

- The site is built from `docs/site/` (md2html Markdown) plus pages
  generated from code: the API reference from docstrings, the command
  reference from Typer help, the file references from Pydantic field
  descriptions, plugin catalogs from entry points. Change the code, not a
  generated page.
- `just docs::check` is the gate; `just docs::serve` previews.
- A known limitation is documented on the page of the feature it limits
  and listed in `docs/site/contributing/limitations.md`.
- Design notes (purpose, invariants, decisions with rejected alternatives,
  known limitations) are in `docs/site/contributing/design/`, one page per
  subsystem. Extend the existing page rather than adding one, and keep it
  current when the code changes.
- Before a placement, dependency or interface decision, read the
  subsystem's design page (its decisions and rejected alternatives), the
  comments next to the rule you are changing and that rule's `git log -S`.
  Do not delete a comment that gives a rationale without addressing it.

## Gotchas

- Changing a field of `BoundTopology` or `BoundNode` changes the content
  hash: existing bound/deployed pairs then raise `RunTopologyConflict`
  until rebuilt and redeployed, and the goldens need regenerating. Say so
  in the change.
- Changing a model that has a JSON schema requires `just gen-schemas`.
- `RunResults.to_manifest()` builds the manifest and validates it against
  `ManifestV3` (`fabricgym/_domain/schemas_v3.py`), which refuses a key it
  does not name: a new manifest key needs a field there too. Bump
  `MANIFEST_SCHEMA_VERSION` when the shape changes.
- `WorkloadMetrics.jct_seconds` is required and must be positive, for every
  workload.
- `just setup` syncs with `--inexact` so plugin packages installed into
  the venv survive; `just setup-exact` prunes them. A venv with plugins
  differs from CI's, which holds only what `uv.lock` names.
- typer is pinned to a tested range because shell completion uses its
  private API. Raising the ceiling means running the unit suite on the new
  version.
- Containerlab may be a native binary or the `ghcr.io/srl-labs/clab`
  image, and it needs privileged Docker access. Check what is available
  before relying on it.
- Check that containerlab can do something (a link type, a kind's
  option, a deploy-time hook) before building a feature on it.
