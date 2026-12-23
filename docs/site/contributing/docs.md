---
nav-order: 9
---
# Writing Documentation

How this site is assembled and gated, for someone changing a page, a
docstring or the generator itself. The pages are
[md2html](https://github.com/AdamF-G/md2html) Markdown; `md2html --guide`
prints its authoring guide.

## The shape {#shape}

The site is built by `fabricgym-docs`, a development-only distribution in
`docs-tools/`. It is in core's dev dependency group and never ships in the
`fabricgym` wheel.

```mermaid
flowchart LR
  subgraph plugin[plugin package]
    B[docs bundle: Markdown pages]
    REG[registrations: workloads, reports, ...]
  end
  subgraph gen[fabricgym-docs]
    C[collect] --> R[render] --> A[assemble]
  end
  CORE[core: exports, CLI tree, models, docs/site] --> C
  B --> A
  REG --> C
  A --> MD[md2html site mode] --> OUT[site directory]
```

Three units with one-way dependencies:

1. **Collect** reads sources into plain data, never Markdown
   (`collect_api.py`, `collect_cli.py`, `collect_catalog.py`).
2. **Render** turns that data into Markdown, one template per page type,
   resolving links against a symbol inventory it builds (`render_*.py`,
   `links.py`).
3. **Assemble** writes the generated pages and plugin bundles to a scratch
   directory, and runs md2html in site mode over them and the hand-written
   pages (`assemble.py`).

**Seam:** `BuildOptions` in, a site directory with `inventory.json` out.
Nothing in the source tree is edited.

## What is hand-written and what is generated {#sources}

Hand-written pages are mounted where they live. `docs/site/shell.md`, an
ordinary md2html page marked `site: true`, names `docs/site/` as the root:

```markdown {caption="docs/site/shell.md"}
[[mount source="." exclude="shell.md,_style,seams" nav-sort="links"]]
```

Generated pages are written to a scratch directory under `build/` and each
of its top-level directories is passed to md2html as a `--mount`. A
hand-written page is copied to scratch only when its API reference links
were resolved (see [Links](#links)); the original is then excluded.

| Tab | Directory | Source |
|---|---|---|
| Getting Started | `start/` | Hand-written |
| Guides | `guides/` | Hand-written |
| Plugin Seams | `seams/` | Hybrid: each `docs/site/seams/<slug>.md` is the body of a generated page |
| API Reference | `reference/` | Generated from each public namespace's `_EXPORTS` map and docstrings. A hand-written page in `docs/site/reference/` is listed on the index under File Formats |
| Command Line | `cli/` | Generated from the Typer command tree, read by `fabricgym/_cli/_tree.py` |
| Configuration | `config/` | Generated from the Pydantic models and the JSON schemas in `fabric/schemas/` |
| Plugins | `plugins/<dist-name>/` | Generated catalog per installed distribution, plus that distribution's own bundle |
| Contributing | `contributing/` | Hand-written |

How a seam page is built (`render_seams.py`):

- The generator writes the title, the badges and the front matter. The
  source's own front matter and `# Title` are dropped.
- The source's intro, everything before its first `##` heading, comes
  next.
- **What you implement** is generated from `SEAMS` in `seams.py`.
- The rest of the source follows.
- **Installed in this build** is generated from entry-point discovery.

A file in `docs/site/seams/` that matches no seam's slug fails the build.
A unit test pins `SEAMS` to `ENTRY_POINT_GROUPS` in `fabricgym/_api_meta.py`,
so a new entry-point group cannot ship without a seam page.

## Adding a page or a tab {#adding}

**A page.**

1. Create `docs/site/<section>/<name>.md`, starting with a Title Case
   `# Title`.
2. Link it from the section's `index.md`, in the position it should have in
   the sidebar. The index decides the order: `nav-sort="links"` makes a
   directory's children follow its index page's links, after any page that
   sets `nav-order`.
3. Link to it by its title. A link that names a page uses the page's title
   exactly; a link that is an ordinary noun in a sentence keeps its wording.

A test over the built site fails when an index omits a page the sidebar
puts under it, or lists the pages in a different order.

**A tab.** A top-level directory under `docs/site/` is a tab. Give it an
`index.md` whose front matter sets `nav-order` (the tabs are ordered by
hand; the generated ones use 3 to 7) and, if the title is long, a short
`nav-title`. Add its entry to `docs/site/index.md`, which lists every tab.

**A generated page.** Extend the declaration, not the output:

| To add | Edit |
|---|---|
| A configuration file's page | A `ConfigPage` in `render_cli_config.py` |
| A seam | `SEAMS` in `seams.py`, `ENTRY_POINT_GROUPS` in `_api_meta.py`, and a source in `docs/site/seams/` |
| A public namespace | Its place in `REFERENCE_ORDER` in `config.py`; a namespace missing from it fails the build |
| A CLI command group | `CLI_COMMANDS` in `_api_meta.py`; an undeclared top-level command fails the build |

Generated pages are build outputs and are never committed.

## Content rules {#content}

### Links {#links}

A link into the API, as a page or a docstring writes it:

```markdown
An adapter satisfies the [Impairment][fabricgym.impairments.Impairment] protocol.
```

- **Link to the `.md` source**, never to `.html`.
- **A link into the API is a reference-style link** with the qualified name
  as its target, in a hand-written page, a seam source, a plugin bundle or
  a docstring alike. It is resolved against the inventory, and an unknown
  or ambiguous name fails the build. Inside a docstring the current
  namespace is tried first, so a bare name in backticks with an empty
  target also works there.
- Two forms that look the same are left alone: one that starts inside an
  inline code span, and an ordinary Markdown reference link whose
  definition is on the same page.
- **Prose is never auto-linked.** Type annotations on reference pages are,
  since the collector resolves them to objects.
- **A fragment must land on an id.** md2html does not check fragments; a
  test over the built site does. Give a heading you link to a stable id:
  `## Title {#my-id}`.
- **CLI and configuration pages** exist only in the built site. Link to
  them by the path they will have: `../cli/fabric.md#fabric-build`,
  `../config/impairments.md`.

### Code blocks {#code}

A snippet quoted from the repository, marked so that it is not executed:

````markdown
```python {.illustrative caption="fabricgym/_domain/run.py"}
RUN_ID_FORMAT = "%Y-%m-%dT%H-%M-%S"
```
````

- **Every `python` fence in `docs/site/` is executed** by `just docs::test`,
  top to bottom, the fences of one page sharing one namespace, in a scratch
  working directory.
- **A fence that cannot run here is marked illustrative**: it needs a lab,
  a container runtime, or it quotes code from the repository. An
  illustrative fence is still compiled, and its top-level `fabricgym`
  imports still run, so a renamed export fails it.
- Shell fences (`bash`, `console`) are not run.
- **One block holds what a reader runs at one point.** Every block has a
  Copy button. Alternatives are a list of inline commands, each with what
  it does; steps followed in order are a numbered list with one block per
  step. Output goes in a separate `text` block.

### Warnings are failures {#warnings}

The assembler runs md2html and fails the build unless its last line reports
zero warnings: a missing link target, an unknown container, a bad fence.

### No plugin is named {#no-plugin-names}

Core's pages reach plugins only through generated content: the seam pages'
"Installed in this build" tables and the Plugins tab. A hand-written page
shows a seam with a small fictional plugin of its own.

### Caveats sit next to what they qualify {#caveats}

Put a caveat beside the table, row or snippet it qualifies, and mark an
unverified row in the row itself. A warning in another section does not
reach a reader who lands on the table.

### Write as if the code is on main {#on-main}

A page describes the code as it is on `main`: no "only on branch X",
"unmerged" or "update this when it lands". Dates that stay true after a
merge are fine.

### Cite only tracked files {#tracked-only}

Pages, docstrings and code comments cite only files tracked in this
repository, never a private note, a gitignored plan or another
repository's working files. State the fact, or point at a tracked file
or an issue.

### "Adapter" means a NOS or gNMI adapter {#adapter}

Reserve "adapter" for NOS adapters and the gNMI adapter. A `conftest.py`
that builds FabricGym objects from another tool's fixtures is ordinary
fixture use, not an adapter or a translation layer.

## The docstring contract {#docstrings}

The API Reference is only as good as the docstrings. The versioning rules,
and how a name becomes public at all, are in [Public API](public-api.md);
this is what the site reads.

- **Google style**: a summary line, an optional body, then `Args:`,
  `Returns:`, `Raises:`, `Example:`. The summary is what grids, search
  results and the sidebar show.
- **`Since: vX.Y.Z`** on every export. A member (field, method, parameter)
  inherits its parent's version and carries its own only when it was added
  later. A Pydantic field puts it in `json_schema_extra={"since": ...}`.
- **`Example:` is a fenced `python` block**, executed by `just docs::test`
  in a namespace of its own. Write expected output as an `assert`, not as a
  doctest prompt.
- **Fields**: attribute docstrings on dataclasses and Protocols;
  `Field(description=...)` on Pydantic models. Comments are never read.
- **Detail follows shape.** A member whose docstring is only a summary is
  one grid entry. A member with a body or an example also gets a Details
  subsection. No annotation is needed.
- **One canonical page per object**, at the namespace that exports it. An
  object exported from two namespaces must be listed in a `SharedHome` in
  `config.py`; an undeclared dual export fails the build.

`Since:` is stripped before a docstring reaches a JSON schema, by
`strip_since` in `fabricgym/_utils/schema.py`, which every schema consumer
goes through.

Two ratchets count what the contract cannot fail outright. Both stand at 0
and may only go down:

| File | Counts |
|---|---|
| `docs-tools/docstring-baseline.txt` | Exports with no summary or no `Since:` |
| `docs-tools/detail-baseline.txt` | Fields, methods and parameters with no description, and classes and functions with neither a body nor an example. Constants, enums, exceptions and type aliases need no body |

The gates count presence, not quality. A description says what the member
means and what values it takes; `rack: The rack.` passes the gate and fails
review.

## Determinism {#determinism}

The same inputs give byte-identical staged Markdown, assets and
`inventory.json`, in any process under any hash seed.

- Output is sorted; there are no timestamps and no absolute paths.
- An object's source is shown as a package-relative path, the same string
  from any working directory.
- A default value prints as its literal, or as the `__qualname__` of a
  function or class. A default whose representation carries a memory
  address is a collector error.

A test stages the site in two processes, under `PYTHONHASHSEED=1` and
`PYTHONHASHSEED=2`, and requires identical output.

## Plugin documentation {#plugins}

A plugin ships a directory of pages through the `fabricgym.docs` entry
point, and they are mounted under `plugins/<dist-name>/` beside its
generated catalog. The contract, with a worked bundle and its test, is the
[Documentation Bundles Seam](../seams/docs.md). Core never names a plugin;
discovery is the only path.

## The public gate {#public-gate}

A bare `just docs::site` is an internal build: it includes every installed
distribution, and shows a banner naming those that are not public.
`--public` is the build that is published.

```bash
just docs::site --public -o build/docs-public
```

It adds two checks, both of which fail the build:

**The declaration is fail-closed.** Every distribution other than
`fabricgym` that contributes to a `fabricgym.*` entry-point group must ship
a bundle whose `index.md` front matter says `public: true`. A missing
bundle, a missing key, or `public: false` fails. Only a bare `true` or
`false` is read; `yes`, `True` and quoted values are errors. A distribution
whose entry points fail to load still counts as contributing.

**The leak scan** reads every staged page, every hand-written page, and
every text asset a bundle ships (`.svg`, `.txt`, `.css`, `.js`, `.json`,
`.yaml`, `.yml`, `.csv`, `.html`). It reports:

| Finding | Allowed |
|---|---|
| A private IPv4 address, shared address space `100.64.0.0/10` included | `0.0.0.0/8`, `127.0.0.0/8`, and the documentation ranges `192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`. A range written by its own network address (`10.0.0.0/8`) names no host and passes; a private host address followed by a prefix length, such as `/24`, does not. This page cannot show one, because the scan reads it too |
| Any IPv6 address, global ones too | Loopback, the unspecified address, and `2001:db8::/32` |
| An email address | `example.com`, `example.org`, `example.net` and their subdomains. A name ending in `.yaml`, `.yml`, `.json` or `.toml` is read as a file |

There is no allow-list for the private ranges: that is where real lab
addresses live, so examples use the documentation ranges.

## Commands {#commands}

| Command | Does |
|---|---|
| `just docs::site` | Builds the site into `build/docs-site/`. Options: `--public`, `--shell PATH`, `-o DIR`, `--only DIST` (one plugin's pages, linking into core's published site). These four options are a stable contract: the publishing job calls each tagged version's own recipe |
| `just docs::check` | The gates: docstrings, versions, links, declared surfaces, and a full site build into `build/docs-check/` |
| `just docs::test` | The generator's unit tests, the executed examples, the determinism test, and the checks over a whole built site. Arguments pass through to pytest |
| `just docs::serve [PORT] [BIND]` | Builds into a temporary directory and serves it, by default on `127.0.0.1:8000`, rebuilding when a `.md`, `.py`, `.css`, `.js` or `.json` file under `docs/`, `docs-tools/` or `fabricgym/` changes. A failed rebuild keeps the previous build served. Arguments are positional: `just docs::serve 8111` |
| `just docs::serve-bg`, `just docs::serve-stop` | The same server detached from the terminal, with its log in `build/docs-serve.<pid>.log`, and the command that stops it |

`just check-ci` runs `docs::check`. It does not run `docs::test` or a
public build; run both before you push a documentation change.

**The output directory.** The build renders into a fresh sibling directory
and swaps it in only on success, so a failed build leaves the previous one
as it was. An existing `-o` is replaced only if it holds `inventory.json`,
the mark of a previous docs build; anything else, and any symlink, is
refused.

### md2html {#md2html}

The recipes find md2html through `just docs::_md2html`, which prints the
path of a binary at least as new as `md2html_version` in `docs.just`:

1. the one on `PATH`, if it is new enough;
2. else the one in Go's bin directory, which is often not on `PATH`;
3. else a fresh `go install` of that version. Only this case needs Go.

The path reaches the generator in `FABRICGYM_DOCS_MD2HTML`. The recipes
also unset `FORCE_COLOR`, which would put colour codes in captured output.
To run the generator's tests without `just`:

```bash
FABRICGYM_DOCS_MD2HTML=$(just docs::_md2html) env -u FORCE_COLOR uv run pytest -c docs-tools/pyproject.toml docs-tools/tests
```

`-c` matters: it keeps core's `pytest.ini` from applying to these tests.

## Testing the generator {#testing}

- Collectors run against fixture distributions in `docs-tools/tests/`:
  `.dist-info` directories with their packages, put on `sys.path`. They
  cover a bundle, a `public: false` bundle, a missing declaration, an
  ambiguous name, a dual export with and without a shared home, and an
  entry point that fails to load.
- **Unit tests assert only on the fixtures and core**, never on whatever
  else is installed. A broken third-party plugin fails `docs::check`, not
  an unrelated test.
- Templates are tested on fragments of the rendered Markdown.
- Checks run over a whole built site, for what md2html does not check
  itself: every index lists its sidebar children in sidebar order, every
  fragment link lands on an id, and no page shows an unresolved API
  reference.

## Decisions {#decisions}

| Decision | Why | Rejected |
|---|---|---|
| A custom generator over introspection and griffe, with md2html output | One Markdown dialect for every page; the registry-driven catalog needs custom code anyway | mkdocs with mkdocstrings (a second dialect, no catalog); pure `inspect` (loses attribute docstrings) |
| Plugin docs are merged at build time by discovery | One mechanism for public and internal builds; core names no plugin | Fetching a registry in the browser; plugin sites that only link up |
| Hand-written pages are mounted where they live; only generated pages are written to scratch | A staged copy of the hand-written tree was a second account of the site that had to be kept in step | Staging everything under one root |
| One page per seam: the hand-written guide is the body, wrapped by generated parts | Two pages per seam repeated the registration snippet, and read as unrelated sections | A seam page and a separate guide that link each other |
| The index decides a section's order (`nav-sort="links"`) | One place to order a section, and the index and sidebar cannot drift | A `nav-order` written by each generator |
| Section orders are thematic, not alphabetical; `REFERENCE_ORDER` is declared and fail-closed | A section reads as the job it describes; a new namespace must be placed | Alphabetical; unlisted names sorting last |
| Top tabs plus a section sidebar | A page per export overflows one tree | One sidebar for everything |
| Explicit prose links; annotations auto-linked | Auto-linking backticked names would link a field called `key` to an unrelated export | Linking every backticked name |
| Members inherit their parent's version unless tagged | Tagging every field would bury the few that are newer | A tag on every member |
| The public gate is a fail-closed `public:` declaration in the bundle | Independent of any package index; a forgotten declaration fails | A package-index "private" classifier as the gate |
| Bundle front matter is parsed strictly | It is the public gate; lenient parsing let body text read as `public: true` | A lenient YAML reader |
| The leak scan has no allow-list for private ranges, and covers text assets | Private ranges are where real addresses live; a bundle's assets would otherwise bypass the scan | Allowing private example addresses; scanning pages only |
| A bundle is a package directory, not a Python value | A plugin should not depend on a development-only package to publish docs | A `Bundle` type in `fabricgym-docs` |
| `docs::site` defaults to internal mode | A public default fails in any environment with a non-public plugin installed | Public by default |
| Docs tooling is a `just` module outside the wheel | Docs are a maintainer and author concern | `fabricgym docs` commands. To reverse: a thin CLI over the generator |
| `-o` is swapped in atomically, and replaced only if it is a previous build | Stale internal pages must not survive into a public build; deleting a user-given path is destructive | Deleting `-o` before building |
| Defaults print as literals or `__qualname__` | A `repr()` with a memory address differs between processes | Printing `repr()` |
| One-line catalog contributions are table rows, not headings | The contents rail was dominated by dozens of one-line panels | A heading per contribution |

## Known limitations {#limitations}

- A local build's "Installed in this build" tables and Plugins tab reflect
  your environment, so they differ from the published site's.
- The version gate checks that a `Since:` is present and plausible, not
  that it is right: a new export copied with an old tag passes.
- The version shown, and recorded in `inventory.json`, is the installed
  distribution's, not the release being prepared, until the version bump.
- A plugin-only (`--only`) build needs a real documentation URL in the
  installed `fabricgym` metadata, since it links into core's published
  pages.
- A style cannot add a layout that md2html's site markers cannot express.
- Syntax highlighting covers only the languages md2html has a grammar for;
  an unknown fence language renders plain.
