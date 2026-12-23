---
nav-order: 4
---
# Public API and Versioning

FabricGym's public surface is declared, not implied: every public thing is
listed in one file with a stability and the version it first appeared in,
and the documentation build fails on anything missing. This page says what
is public, the rules a public name follows, and the steps for adding one.
What each stability promises a user, the versioned file formats and how
a release is cut are in [Stability and Releases](stability.md).

## What is public {#surface}

| Surface | Defined by | Reference |
|---|---|---|
| Python names | the `__all__` of each public namespace | [API Reference](../reference/index.md) |
| Entry-point groups | `ENTRY_POINT_GROUPS` in `_api_meta.py` | [Plugin Seams](../seams/index.md) |
| CLI commands and options | the Typer app in `_cli/main.py` | [Command Line](../cli/index.md) |
| File formats | the Pydantic models behind the JSON schemas, and the run manifest | [Configuration and Files](../config/index.md) |
| The installation description | `fabricgym-schema.json`, format 2 | [Installation Description](../reference/installation-description.md) |

Everything else is private: any module or package whose name starts with
an underscore. The underscore is the signal that travels with the wheel.
`tach.toml` and the surface tests back it up in the repository.

The public namespaces today are `fabricgym.analysis`, `fabric`,
`fabric.templates`, `impairments`, `installation`, `methodologies`,
`reporting`, `runs`, `telemetry`, `testing`, `trials` and `workloads`.
How one is built is in [Architecture](architecture.md#namespaces).

## Stability and version {#stability}

`fabricgym/_api_meta.py` holds four tables. Each value is a stability,
`stable`, `experimental` or `deprecated`, and the version the surface was
added in.

```python {.illustrative caption="fabricgym/_api_meta.py"}
NAMESPACES: Final[dict[str, tuple[Stability, str]]] = {
    "fabricgym.analysis": _STABLE,
    "fabricgym.impairments": _EXPERIMENTAL,
    "fabricgym.runs": _EXPERIMENTAL_V017,
}

# Exports whose stability differs from their namespace's.
EXPORTS: Final[dict[str, Stability]] = {
    "fabricgym.reporting.Panel": "experimental",
}
```

| Table | Keyed by | Inheritance |
|---|---|---|
| `NAMESPACES` | namespace | none; every namespace has an entry |
| `EXPORTS` | `namespace.Name` | an export without an entry has its namespace's stability |
| `ENTRY_POINT_GROUPS` | group name | none |
| `CLI_COMMANDS` | command path without `fabricgym` | a subcommand has its nearest declared ancestor's (`command_meta`) |

- `FIRST_DOCUMENTED` is `v1.0.0`: everything in the first public release
  carries that version.
- What had shipped before then started `stable`; what was still in
  development started `experimental`. A surface is promoted by editing
  this file.
- An `EXPORTS` entry must differ from its namespace's stability. A unit
  test rejects one that only repeats it.
- No surface is `deprecated` today.

The site shows both values as badges on every reference, seam and command
page.

## `Since:` lines {#since}

The version of an *export* is not in `_api_meta.py`. It is a line in the
export's docstring:

```python {.illustrative caption="fabricgym/_application/exceptions.py"}
class TelemetryError(FabricGymError):
    """Telemetry collection failed.

    Since: v1.0.0
    """
```

The rules, enforced by `problems` in `docs-tools/fabricgym_docs/check.py`:

- Every export has exactly one `Since:` line, in the form `vX.Y.Z`.
- A member (field, method, parameter) inherits its parent's version. Give
  it a `Since:` of its own only when it was added later. A member's
  version may not be earlier than its parent's.
- A Pydantic field's version goes in `json_schema_extra={"since": "vX.Y.Z"}`,
  so that `description` stays clean.
- The line never reaches a reader. The docs strip it before rendering, and
  `strip_since` in `fabricgym/_utils/schema.py` removes it from every
  generated JSON schema.

### One release ahead {#one-ahead}

Tag a new export with the release that **will ship it**, not the version
in `pyproject.toml` today. Between releases the package still carries the
last release's version, so the check lets a `Since:` run one release
ahead: the next patch, the next minor, or the next major.

| Package version | `Since:` accepted | `Since:` refused |
|---|---|---|
| `1.2.0` | up to `v1.2.0`, plus `v1.2.1`, `v1.3.0`, `v2.0.0` | `v1.4.0`, `v1.2.2` |
| `1.3.0.dev0` | up to `v1.3.0` | anything newer |
| any, in a release build | up to the version being built | anything newer |

- A `.dev` version already names the release it is building, so it allows
  nothing past that release.
- A release build is a tag build (`is_release_build`): `GITHUB_REF_TYPE`
  is `tag`, as GitHub Actions sets it on a tag push. It is exact: the
  version being built is the release itself.

`docs-tools/tests/test_check.py` pins each row.

## The docstring ratchets {#ratchets}

Two counts may only go down. Each is a number in a file, compared by
`just docs::check`.

| File | Counts | Today |
|---|---|---|
| `docs-tools/docstring-baseline.txt` | exports with no summary, the placeholder summary `Undocumented.`, or no `Since:` line | 0 |
| `docs-tools/detail-baseline.txt` | fields, methods and parameters with no description, plus objects with neither a body nor an example | 0 |

- Constants, enums, exceptions and type aliases need no body; a summary
  describes them in full.
- Above the baseline, the check fails and names the count. Below it, the
  check passes and tells you to lower the number in the file to lock the
  gain in.
- Both stand at zero, so in practice the rule is: **every new export, and
  every member of it, is documented when it lands.**

## Docstring conventions {#docstrings}

Docstrings are Google style, and the reference pages are generated from
them.

- **The first paragraph is the summary.** It is what grids, search results
  and the sidebar show, so it must stand alone.
- **The rest is the body**, then `Args:`, `Returns:`, `Raises:`,
  `Example:`.
- **Fields.** A dataclass or `Protocol` field takes an attribute docstring.
  A Pydantic field takes `Field(description=...)`, which also feeds the
  JSON schemas. A field documented both ways fails the build.
- **Links** in docstring prose are explicit reference links, written
  ``[`Step`][]`` or ``[the plan][fabricgym.methodologies.Step]``. One that
  does not resolve, or resolves to two objects, fails the build.
- **Comments are never read.** A `# comment` above a field documents
  nothing.

### `Example:` {#examples}

An `Example:` section holds a short lead-in and a fenced `python` block.
**It is executed** by the docs tests, each example in a namespace of its
own, so an example that drifts from the API fails.

````python {.illustrative caption="fabricgym/_application/trials.py"}
def run_trials(trial, *, topology, repetitions=5):
    """Run ``trial`` repeatedly under FabricGym's trial loop.

    Example:
        A trial that times a transfer:

        ```python {.illustrative}
        from fabricgym import trials

        result = trials.run(one_trial, topology=deployed, repetitions=10)
        ```

    Since: v1.0.0
    """
````

Mark a fence `{.illustrative}` only when it cannot run where the docs are
built: it needs a lab, a container runtime or a vendor package. An
illustrative fence is still compiled, and its top-level `fabricgym` imports
still run, so a renamed export fails it too. The same rule covers `python`
fences on hand-written pages; see [Documentation](docs.md).

## Naming rules {#naming}

- **One home per name.** Every public name lives in exactly one namespace.
  Placement follows the subject, not the count: a namespace of one name is
  fine when the subject is real. The one declared exception is the chart
  specs, exported from both `reporting` and `workloads` and listed as a
  shared home in `docs-tools/fabricgym_docs/config.py`. An undeclared
  second export fails the build.
- **A namespace reads correctly on its own.** The documented import is
  `from fabricgym import <subject>`, then `subject.Name`. Choose names
  that read well with the prefix: `trials.run`, not `trials.run_trials`.
- **PEP 8 by kind.** Classes `CapWords`, functions `snake_case`, constants
  `UPPER_SNAKE`.
- **Contributions are named `vendor.name`.** The qualified name is what a
  manifest stores. Built-ins use the vendor `keysight` or `fabricgym`.
  See [Names](../seams/index.md#naming).
- **A plugin's entry-point object is `<kind>_definition`** where the seam
  takes one definition: `workload_definition`, `template_definition`. A
  module that holds several prefixes each, as core's impairments do
  (`clab_link_definition`). The seams that take a value or a list use a
  constant named for the value, as core's own do (`WORKLOAD_DIAGNOSTICS`,
  `METHODOLOGY`, `PANELS`).
- **A plugin distribution is `fabricgym-<name>`**, with exactly one dash:
  `fabricgym-acme`. A second dash reads as a deeper hierarchy than exists.

## Breaking changes {#breaking}

What a release may change is set by each surface's stability, on
[Stability and Releases](stability.md#levels): a `stable` surface breaks
only in a major release, an `experimental` one may break in a minor
release with a changelog entry. For a change you are making:

- **Deprecate before you remove.** A `stable` name to be removed or
  renamed is marked `deprecated` in `_api_meta.py`, and in the changelog,
  in at least one minor release before the major release that removes it
  ([Deprecation](stability.md#deprecation)). A rename keeps the old name
  working, forwarding to the new one, until then.
- **Say so in the commit and the changelog.** A breaking change says
  `Breaking: ...` in its commit body and has an entry under Unreleased in
  `CHANGELOG.md`.
- **Names stored on disk are the hardest to change.** A workload's
  qualified name is in every manifest it produced, and reports find a
  run's plugin by it. Renaming one strands old runs.
- **Two formats are versioned on their own**: the run manifest
  (`MANIFEST_SCHEMA_VERSION`) and the installation description (format 2).
  See [Changing a Schema or File Format](schemas.md).

## Checklists {#checklists}

Each list ends with `just docs::check`, which fails on a missed step.

### Add an export to a namespace {#add-export}

1. Write the object in its private module, with a docstring: a summary,
   a body or an `Example:`, and `Since:` set to the release that will
   ship it.
2. Add it to the namespace's `_EXPORTS` map, and to its `TYPE_CHECKING`
   import block.
3. Add it to that namespace's `expose` list in `tach.toml`, if the
   namespace has an `[[interfaces]]` block.
4. If it should be `experimental` in a `stable` namespace, add it to
   `EXPORTS` in `_api_meta.py`.
5. Run `uv run pytest tests/unit/test_public_api_surface.py tests/unit/test_lazy_imports.py tests/unit/test_api_meta.py`.

### Add a namespace {#add-namespace}

1. Create `fabricgym/<subject>.py` on the pattern of `fabricgym/trials.py`.
2. Add the subject to `_SUBJECTS` in `fabricgym/__init__.py`, and to the
   package docstring.
3. Add it to `NAMESPACES` in `_api_meta.py`.
4. Add a `[[modules]]` entry (`layer = "entrypoint"`, `utility = true`)
   and an `[[interfaces]]` block to `tach.toml`.
5. Add it to `REFERENCE_ORDER` in `docs-tools/fabricgym_docs/config.py`.
   A namespace with no place there fails the build.
6. Update the tests that list the namespaces: `NAMESPACES` and
   `test_root_exports_version_and_subjects_only` in
   `tests/unit/test_public_api_surface.py`.

### Add an entry-point group {#add-group}

1. Define the group name as a constant beside the registry that reads it,
   and read it through `importlib.metadata.entry_points(group=...)`.
2. Register core's own contributions as entry points in `pyproject.toml`.
   Built-ins use the seam; see [Architecture](architecture.md#registries).
3. Add the group to `ENTRY_POINT_GROUPS` in `_api_meta.py`.
4. Add the constant to the set in
   `test_groups_are_exactly_the_ones_core_reads`
   (`tests/unit/test_api_meta.py`).
5. Describe the seam in `SEAMS` in `docs-tools/fabricgym_docs/seams.py`,
   and write its page under `docs/site/seams/`, with a worked plugin and
   a test that needs no lab.
6. Follow the discovery rules: idempotent, and a plugin that fails to load
   is logged and skipped, never fatal.

### Add a CLI command {#add-command}

1. Write the command in its area's module under `fabricgym/_cli/`. Keep it
   thin: parse, call into `_application`, print.
2. A new **top-level group** is an `_Entry` in `_ENTRIES` in
   `_cli/main.py`: its module, its help panel, and whether it gets the
   hidden `help` command. The module is imported only when an app is built
   with the group, so keep its heavy imports out of the other groups' modules.
   Then add it to `CLI_COMMANDS` in `_api_meta.py`: a visible top-level
   command with no entry fails a unit test.
3. A new **subcommand** inherits its group's stability and version. Add
   an entry of its own only when it differs.
4. A teardown goes through the cleanup registry; see
   [Architecture](architecture.md#cleanup-registry).
5. Check the [CLI design rules](architecture.md#cli-rules), then read the
   generated page under [Command Line](../cli/index.md) in a local site
   build. The help text is the documentation.

## The tests that pin the surface {#tests}

| Test | Pins |
|---|---|
| `tests/unit/test_public_api_surface.py` | every name in every `__all__` resolves in a fresh interpreter and is collected by the reference; the root exports only `__version__` and the subjects; four namespaces match their `tach.toml` interface; selected public classes are the very objects core raises and reads |
| `tests/unit/test_lazy_imports.py` | `import fabricgym` loads no `_infrastructure`, `_application` or `_cli`; `analysis` and `reporting` do not pull in the run machinery; `fabric.templates` resolves cold |
| `tests/unit/test_api_meta.py` | `NAMESPACES` equals the public subjects; `ENTRY_POINT_GROUPS` equals the groups core reads plus `fabricgym.docs`; core publishes only declared groups; every visible top-level command is declared; every value is well formed |
| `docs-tools/tests/test_check.py` | the `Since:` rules and both ratchets |
| `just tach` | nothing imports a name through a namespace that its interface does not expose |

The surface tests run each import in a subprocess on purpose. Importing a
submodule earlier in the same session can bind a name onto its parent as
a side effect and hide a broken lazy shim.
