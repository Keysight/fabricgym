---
nav-order: 6
---
# Changing a Schema or File Format

Every file FabricGym reads or writes is a Pydantic model first. The JSON
schemas in the repository and the field reference on this site are both
generated from those models, so a format change is a model change plus one
command. This page covers that path, and the three formats where a change
reaches files that already exist on disk.

## From model to reference page {#pipeline}

**Seam:** a Pydantic model in, a committed JSON schema and a generated
reference page out.

```mermaid
flowchart LR
    M[Pydantic model<br/>fabricgym/_domain/...] -->|just gen-schemas| S[fabric/schemas/*.json<br/>config/schemas/*.json]
    M -->|just gen-schemas| D[fabricgym-schema.json]
    S -->|just docs::site| P[Configuration and Files pages]
    S --> E[editor validation<br/>through the YAML modeline]
```

| Step | Command | Writes |
|---|---|---|
| Generate | `just gen-schemas` | `fabric/schemas/*.json`, `config/schemas/*.json`, `fabricgym-schema.json` |
| Check | `just schema-check` | nothing; regenerates and fails if `git diff` shows a change |
| Render | `just docs::site` | the [Configuration and Files](../config/index.md) pages |

The generated files are **committed**. `schema-check` runs in
`just check-ci` and as a commit hook, so a model change without its
regenerated schema cannot be committed.

`scripts/generate_schemas.py` holds the map from schema file to model:

```python {.illustrative caption="scripts/generate_schemas.py"}
_MODEL_MAP: dict[str, type] = {
    "profile.json": DeviceProfile,
    "binding.json": RoleBinding,
    "platform.json": PlatformMapping,
    "bound_topology.json": BoundTopology,
    "deployed_topology.json": DeployedTopology,
    "physical_inventory.json": PhysicalInventory,
    "site.json": SiteSpec,
    "site_discovered.json": SiteDiscovered,
    "fabric.json": FabricSpec,
}
```

| Schema | Source | Note |
|---|---|---|
| `fabric/schemas/<kind>.json`, nine files | `_MODEL_MAP` | `model_json_schema()` of the model |
| `fabric/schemas/credentials.json` | hand-assembled in `generate()` | a `oneOf` over `CREDENTIAL_MODELS`; a credentials file is not one model |
| `config/schemas/fabricgym.json` | `FabricGymSettings` | generated `by_alias` |
| `config/schemas/port_forward.json` | `PortForwardConfig` | generated `by_alias` |
| `config/schemas/labs.json` | `LABS_SCHEMA`, hand-written | `config/labs.yaml` has no model; the schema restates the parser's rules |
| `fabricgym-schema.json` | `describe()` in `_cli/_installation_description.py` | see [below](#description) |

Things the generator does that you would otherwise trip on:

- **`Since:` lines are stripped.** Pydantic copies a model's docstring
  into its schema. `strip_since` removes the version line from every
  `description`, so it never reaches an editor tooltip or a config page.
- **Config schemas accept an empty file.** `_allow_empty_file` adds `null`
  to the root type, because an empty or comment-only YAML file parses to
  `None` and every loader treats that as all defaults.
- **Two lists must agree.** `SCHEMA_FILES` in
  `fabricgym/_validation/topology_lint.py` maps a file kind to its schema
  path, for the linter and the YAML modeline. If it and `_MODEL_MAP` name
  different files, the generator prints a warning. It does not fail.

A field's `Field(description=...)` is its documentation everywhere: the
schema, the editor tooltip and the site page. Write it for a user.

### The site's config pages {#config-pages}

`CONFIG_PAGES` in `docs-tools/fabricgym_docs/render_cli_config.py` lists
each page under [Configuration and Files](../config/index.md), with its
group and where the file lives. Each entry loads its schema one of two
ways:

- `_file_schema("fabric.json")` reads a committed schema from
  `fabric/schemas/`.
- `_model_schema("fabricgym._domain.impairments.spec._File")` takes the
  schema straight from a model, for a format with no committed schema
  file: the impairments file and the experiment record.

A new file format gets a page by adding a `ConfigPage` entry there.

## Checklist for a field change {#checklist}

1. Change the model. Give a new field a default unless every existing
   file must be rewritten.
2. Write or update the field's `description`.
3. `just gen-schemas`, and commit the regenerated files with the change.
4. Update the shipped examples under `fabric/examples/` and the shipped
   profiles and platforms if they use the field. `just lint-fabric`
   lints them.
5. If the model is `BoundTopology` or one it contains, read the next
   section before you go further.
6. `just test-integration`, for the build goldens.

The authoring models, `FabricSpec` and `SiteSpec`, forbid unknown keys
(`extra="forbid"`), so a misspelled key fails at load. Removing or renaming
a field there breaks every user file that has it, with a clear error.

## Bound and deployed topologies {#bound-deployed}

A deployed topology remembers the bound topology it was deployed from, by
hash. `fabricgym run` compares the two and refuses a pair that no longer
matches.

```python {.illustrative caption="fabricgym/_domain/fabric/bound.py"}
def content_hash(self) -> str:
    # Empty plugins and an unset site_dir stay out of the dump so bound
    # topologies from before those fields keep their hash.
    exclude = set()
    if not self.plugins:
        exclude.add("plugins")
    if self.site_dir is None:
        exclude.add("site_dir")
    payload = self.model_dump_json(by_alias=True, exclude_none=False, exclude=exclude)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
```

- Each deployer stores `bound.content_hash()` as the deployed file's
  `bound_source_hash`.
- `resolve_run_topology` recomputes the bound file's hash on every run by
  label and raises `RunTopologyConflict` when they differ.

**The consequence.** The hash is over the *model*, not the file's bytes.
The dump keeps `None` values, so a new field changes the dump of every
bound topology, including ones built before the field existed and loaded
with its default. Add a field to `BoundTopology`, `BoundNode`,
`BoundInterface` or `BoundLink` without care, and after the upgrade every
existing bound and deployed pair fails with "has been modified since ...
was produced", though nobody edited anything.

What to do instead:

| Change | Do |
|---|---|
| A new top-level field on `BoundTopology` | Exclude it from the dump while it holds its default, as `plugins` and `site_dir` are. Old files keep their hash |
| A new field on `BoundNode`, `BoundInterface` or `BoundLink` | There is no exclusion at those levels today. Either extend `content_hash` to exclude it at its default, or accept that every pair must be redeployed, and say so in the release notes |
| A renamed or removed field | Every pair is stale. Users rebuild and redeploy |
| A changed default | Stale for every file that relied on the default |

`tests/unit/domain/fabric/test_bound_content_hash.py` pins the hash, and
`tests/unit/cli/test_run_topology_resolver.py` pins what `run` does with a
stale pair. The escape hatches a user has are to redeploy, or to pass the
deployed file's full path as `--topology`, which skips the comparison.

### The build goldens {#goldens}

`tests/integration/fabric/` pins what `fabric build` produces. There is one
scenario per file in `fabric/examples/`, and one golden per scenario in
`tests/integration/fabric/golden/<name>.bound.yaml`.

- The comparison is by `semantic_hash`: `content_hash()` with `name`,
  `binding` and `credentials` blanked. Both sides are loaded through the
  current model first, so a new field at its default does **not** fail a
  golden. A golden fails when the build's *output* changed.
- A new example needs only its golden.
- Regenerate one with
  `FABRICGYM_UPDATE_GOLDEN=1 uv run pytest tests/integration/fabric/ -k <name>`,
  then run again **without** the variable and read the golden's diff. A
  changed golden means built topologies changed; make sure that is what
  you meant.

## The run manifest {#manifest}

`manifest.json` in a run directory carries `schema_version`, set from
`MANIFEST_SCHEMA_VERSION` in `fabricgym/_domain/schemas_v3.py`.

- **Bump it only when the manifest's shape changes**: a top-level field
  added, removed or renamed, or a shape change inside one. A release that
  leaves the shape alone leaves the constant alone.
- **When it bumps, set it to the current package version.** The two share
  one numbering, so a `schema_version` always names the release that
  introduced that shape, and a reader can test `schema_version >= 0.7.0`
  to mean "written by 0.7.0 or later".
- **It may never be ahead of the package version.**
  `tests/unit/domain/test_schema_version_policy.py` enforces that half.
  The "only on a shape change" half is convention; nothing checks it.

`ManifestV3` in the same module is a Pydantic model of the whole
manifest. `RunResults.to_manifest()` builds the manifest as a dictionary
and validates it against the model before returning it, so a manifest that
drifts from the model fails when it is written, not at a reader. The model
refuses a key it does not name, so a new manifest key needs a field there
as well. The dictionary is written as built, so the bytes on disk do not
depend on how the model would serialise it.

> [!NOTE]
> Only `FileSystemRepository.load` reads a manifest back through the model.
> The CLI and other viewers read the parsed JSON and take
> the keys they show, so they accept a manifest the model would refuse,
> such as one written by an older release or edited by hand.

Old runs are never rewritten, so a reader of manifests must keep working
on every `schema_version` still on disk. Add fields; avoid renaming or
removing them.

## The installation description {#description}

`fabricgym-schema.json` at the workspace root tells an external tool where
every configuration file lives, what kind each is, which schema it is
edited against, and which command makes or removes it. A tool reads it
instead of hard-coding FabricGym's layout. Its fields are documented in
[Installation Description](../reference/installation-description.md).

- It is **built from the constants the code uses**: the lab layout
  (`KINDS` in `_domain/fabric/layout.py`), the credential models, the
  shipped payload and the CLI's exit codes. `describe()` in
  `fabricgym/_cli/_installation_description.py` assembles it, and
  `generate_schemas.py` writes it last, because it lists the schema files.
- It lives in the CLI package because each producer it names is a command
  line of the Typer app.
- **`FORMAT = 1` is a contract.** A change to the description's *shape* is
  a new format number. A change to its *content*, such as a new file
  kind, is not.
- `tests/unit/installation/test_description.py` pins each claim to the
  code: every kind is described, every schema file exists, every producer
  names a real command and flag, and the committed file equals
  `describe()`.

So a change to the directory layout, to a file kind, or to a `fabric`
subcommand's flags can change this file. `just schema-check` catches a
stale one. The design is in [Installation](design/installation.md).
