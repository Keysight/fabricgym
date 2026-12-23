# Site Files Seam

A site file's `plugins:` mapping holds one block per plugin, which the
plugin reads at run time through
[Target.plugin_settings][fabricgym.methodologies.Target]. A block often
names other files: the plugin's own configuration, which may name more.
Core runs the block and never lists those files, but a tool that shows or
edits a site needs to. You answer for your block by publishing a callable
that says which files it names and how the block itself is shaped.

Core defines the contract and checks replies to it; the tools that show or
edit sites call it. Nothing in a run calls it.

## Where the block comes from and where it goes {#data-flow}

The block travels with the fabric, from the site file to the run, as two
values: the block itself, copied verbatim, and the absolute directory of
the site file. The files the block names stay where they are. Core never
copies, reads or lists them; your plugin opens them at run time, and your
site-files callable is how a tool learns of them.

```mermaid
flowchart LR
    S["site file<br/>plugins.acme"] -->|fabric build| B["bound topology<br/>plugins, site_dir"]
    B -->|fabric deploy| D["deployed topology<br/>plugins, site_dir"]
    D -->|run| T["Target.plugin_settings"]
    S -.->|a tool calls| C["your site-files callable"]
```

| Step | What happens | Code |
|---|---|---|
| Author | `plugins:` in the site file is a mapping from a plugin's short name to a block of any shape. `SiteSpec` does not look inside a block | `SiteSpec.plugins`, `fabricgym/_domain/fabric/site.py` |
| `fabric build` | Copies the mapping into the bound topology's `plugins`, and the site file's directory into its `site_dir`. A site with no `plugins:` leaves both unset | `stamp_plugins`, `fabricgym/_application/fabric_resolver.py` |
| `fabric deploy` | Each deployer (containerlab, physical, NIC host) copies `plugins` and `site_dir` from the bound into the deployed topology it writes | `DeployedTopology.plugins` and `site_dir` |
| A run | A methodology asks its target for the block, validated by a Pydantic model the plugin owns. Relative `Path` fields, nested ones too, resolve against `site_dir` | [Target.plugin_settings][fabricgym.methodologies.Target] |

What follows from it:

- **Editing the block means rebuild and redeploy.** A run reads the
  deployed topology, not the site file. The block is part of the bound
  topology's content hash, so after a rebuild `fabricgym run -t <label>`
  refuses the old deployed file as stale until you deploy again; see
  [Changing a Schema or File Format](../contributing/schemas.md#bound-deployed).
- **A missing block is an empty one.** `plugin_settings` validates `{}`,
  so a model whose fields all have defaults passes, and a required field
  fails with a `TargetError` naming `plugins.<name>` and the field.
- **Paths are relative to the site file**, wherever the build ran. If the
  model has a `Path` field and the deployed topology recorded no site
  directory, `plugin_settings` raises and tells you to redeploy.
- **Files the block names are read where they live**, by your plugin, on
  the machine that runs the methodology. Nothing copies them into the run
  directory.

`fabric build --print` shows the bound file with its `plugins` and
`site_dir`, without writing it.

## What the callable receives and returns {#reply}

The entry point is named for the block's key in `plugins:`, so a site's
`plugins.acme` block is answered by the entry point named `acme`. The
callable receives the site file's absolute path and the parsed block, and
returns a format-1 reply matching
[SITE_FILES_SCHEMA][fabricgym.methodologies.SITE_FILES_SCHEMA]:

```json {caption="a reply for the acme block"}
{
  "format": 1,
  "files": [
    {"path": "/labs/lab-a/fabric/sites/acme.yaml", "kind": "acme-config",
     "label": "acme config", "origin": "authored", "schema": null}
  ],
  "block_schema": {"type": "object"}
}
```

`files`
: Every file the block names, at most 100. Each `path` is absolute and is
  listed whether or not the file exists yet.

`kind`
: `<name>-<id>`, where `<name>` is the entry point's name and `<id>` is
  not empty, so two plugins' kinds never collide.

`origin`
: `authored` for a file a person writes, `generated` for one a tool
  writes.

`schema` and `block_schema`
: A JSON Schema for the file, and one for the block itself, or `null`
  when there is none.

Every key shown is required. Keys the schema does not name are allowed and
ignored. The callable must not raise for anything a user can write in the
block: a block it cannot read is a reply with what it could work out.

## Checking a reply {#check}

[site_files_problem][fabricgym.methodologies.site_files_problem] returns
the first way a reply breaks the contract, or `None`. It checks the schema,
then what a schema cannot say: every path is absolute and resolvable, every
kind has your entry point's name as its prefix, and every schema is itself
a valid JSON Schema. Call it in your own tests:

```python {.illustrative caption="tests/test_site_files.py"}
from fabricgym.methodologies import site_files_problem

from acme_pairs.site import site_files


def test_the_reply_keeps_the_contract(tmp_path):
    reply = site_files(str(tmp_path / "site.yaml"), {"config": "acme.yaml"})
    assert site_files_problem(reply, "acme") is None
```

## Register it {#register}

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.site_files"]
acme = "acme_pairs.site:site_files"
```

For how core treats a site's `plugins:` block at run time, see the
[methodologies design](../contributing/design/methodologies.md#site-files).
