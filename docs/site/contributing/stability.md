---
nav-order: 5
---
# Stability and Releases

This page says what a FabricGym version number promises you, what each
stability level allows to change, which file formats carry a version of
their own, and how a release is cut. The mechanics a contributor follows
when adding a public name are in
[Public API and Versioning](public-api.md).

## What the version number covers {#semver}

FabricGym uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html)
for its public API, as the header of `CHANGELOG.md` says. The public API
is:

- the names exported from the `fabricgym.*` namespaces;
- the `fabricgym` command line: its commands and options;
- the `fabricgym.*` entry-point groups that plugins register in;
- the file formats FabricGym documents under
  [Configuration and Files](../config/index.md), and the run manifest.

Anything in a module or package whose name starts with an underscore is
private, and no release promises anything about it. Import
`from fabricgym import trials`, never `from fabricgym._application ...`.

## Stability levels {#levels}

Every public namespace, entry-point group and top-level CLI command has a
stability, declared in `fabricgym/_api_meta.py` and shown as a badge on its
page. An export can differ from its namespace; a subcommand takes its
group's. There are three values.

| Stability | What it tells you |
|---|---|
| `stable` | Safe to build on. A breaking change waits for the next major release |
| `experimental` | Usable, still settling. Expect it to change, and pin the minor version if you depend on it |
| `deprecated` | Still works, and is going away. Move off it |

What a release of each kind may do:

| Release | `stable` surface | `experimental` surface |
|---|---|---|
| Patch (`1.0.1`) | bug fixes only | bug fixes |
| Minor (`1.1.0`) | additions: a new export, a new optional field, a new command or option | additions, and breaking changes, recorded in the changelog |
| Major (`2.0.0`) | breaking changes: a name removed or renamed, a required field added, a changed meaning | anything |

A surface moves from `experimental` to `stable` by an edit to
`_api_meta.py`. Today `fabricgym.impairments`,
`installation`, `methodologies`, `runs` and `testing` are experimental, as
are some names inside `reporting`, `telemetry` and `workloads`, the
`experiment`, `methodology` and `impairments` commands, and six of the
entry-point groups. The badge on each reference page is the current
answer.

### Deprecation {#deprecation}

A `stable` name is removed or renamed only in a major release, and only
after at least one minor release in which it is marked `deprecated`: its
reference page shows the badge struck through, and the changelog says what
replaces it. A renamed name keeps working, forwarding to its replacement,
until the major release that removes it.

FabricGym does not yet emit a `DeprecationWarning` for a deprecated name,
so the badge and the changelog are where a deprecation shows. No surface is
`deprecated` today.

## File formats with their own version {#formats}

Most files FabricGym reads are validated against a Pydantic model and the
JSON schema generated from it, and they follow the rules above: a new
optional field is a minor change, a removed or renamed one is breaking.
A few formats also write a version number into the file itself, because
files of that kind outlive the release that wrote them.

| Format | Where the number lives | Moves when | Readers |
|---|---|---|---|
| Run manifest (`manifest.json`) | `schema_version`, from `MANIFEST_SCHEMA_VERSION` in `fabricgym/_domain/schemas_v3.py` | the manifest's shape changes; it is then set to the package version of that release | see [below](#old-runs) |
| Installation description (`fabricgym-schema.json`) | `format`, from `FORMAT` in `fabricgym/_cli/_installation_description.py` | the description's shape changes. New content, such as a new file kind, keeps format 2 | external tools pin the format they understand |
| Site-files reply (`fabricgym.site_files` plugins) | `format`, required to be `1` by `SITE_FILES_SCHEMA` in `fabricgym/_methodologies/site_files.py` | the reply's shape changes | `site_files_problem` refuses any other number |
| Report sidecar | `schema_version`, from `SIDECAR_SCHEMA_VERSION` in `fabricgym/_reporting/sidecar.py`, now `2` | the meaning or shape of a field changes; 2 changed the verdict of a report without criteria from `unevaluable` to `no_criteria` | core writes it and does not read it back |
| Per-run OpenTelemetry tables | `schema_version` in the manifest's OTel block, from `SCHEMA_VERSION` in `fabricgym/_infrastructure/telemetry/otel/schema.py`, now `1` | the table layout in `otel-schema-v1.sql` changes | recorded for readers; core does not branch on it |

The installation description also records `fabricgym_version`, the
release that wrote it.

### Older runs {#old-runs}

Run directories are never rewritten. A run made by an older release stays
as it was written, and newer releases keep reading it:

- `MANIFEST_SCHEMA_VERSION` names the release that introduced the shape
  a manifest has, so `schema_version >= "0.20.0"` (compared as versions)
  means "has the fields that release added".
  `tests/unit/domain/test_schema_version_policy.py` keeps it from ever
  being ahead of the package version.
- Fields are added with defaults, so `FileSystemRepository.load` reads an
  older manifest through today's model, with the newer fields at their
  defaults.
- The CLI's `results` commands read the parsed JSON and take the keys they
  show, so they accept older manifests too.

A bound and deployed topology pair is different: it is checked by a hash
over the model, and a model change can make an existing pair stale. A
release where that happens says so, and you rebuild and redeploy.
[Changing a Schema or File Format](schemas.md#bound-deployed) has the
detail.

## How a release is cut {#release}

The version lives in one place, `version` in `pyproject.toml`;
`fabricgym.__version__` reads it from the installed package metadata. A release is one commit and one tag.

1. **Bump the version.** The release commit changes `pyproject.toml`,
   `uv.lock` (run `uv lock`) and `fabricgym-schema.json`, which records
   the version (`just gen-schemas`). If the manifest's shape changed since
   the last release, it also sets `MANIFEST_SCHEMA_VERSION` to the new
   version.
2. **Move the changelog.** Entries collect under `## [Unreleased]` in
   `CHANGELOG.md`; the release gives them a version heading and a date,
   and updates the comparison links at the bottom.
3. **Check the `Since:` lines.** Between releases a new export may carry
   the next release's version ([One release ahead](public-api.md#one-ahead)).
   In a release build the check is exact, so every `Since:` must be at or
   below the version being tagged.
4. **Tag** the commit `vX.Y.Z` and push the tag.

A pushed `v*` tag starts two workflows.

`.github/workflows/release.yml`
: Fails unless the tag equals `v` plus the version in `pyproject.toml`.
  Builds the sdist and wheel with `uv build`, installs the wheel into a
  clean environment and runs `fabricgym --version`, then runs
  `just docs::test` and `just docs::check` in release mode, checks that no
  plugin is installed, and builds the public docs site. The built
  distributions are kept as a workflow artifact. Its publish job uploads
  them to PyPI through trusted publishing, and is skipped until a
  maintainer enables it; the steps are in the comment at the top of the
  file.

`.github/workflows/docs-publish.yml`
: Builds the public docs site from the tag, in an environment with core
  and no plugins, and publishes it to GitHub Pages. It publishes one
  version, at the site root, and only from `Keysight/fabricgym`: in a
  fork it builds the site without publishing it.

The package version moves to a `.dev0` of the next release only when
breaking work starts on `main`; otherwise it stays at the last release
until the next release commit.

### Plugins and core releases {#plugins}

Core's CI never runs a plugin's test suite. A plugin pins a core version
and takes core's breaking changes when it raises that pin. Its tests use
real core objects, through `fabricgym.testing` and the public namespaces,
not copies of them, so raising the pin surfaces every break at once.
