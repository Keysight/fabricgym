# Documentation Bundles Seam

Every installed plugin gets a generated catalog page on this site, listing
what it contributes. A plugin that has more to say ships its own pages, a
*docs bundle*, and the site mounts them under that catalog page. A bundle
is plain md2html Markdown inside the plugin's package: publishing it
imports nothing from FabricGym.

## Ship a bundle {#bundle}

Put the pages in a package directory, with an `__init__.py` so it is a
package, and name that package in the `fabricgym.docs` entry-point group:

```text
acme_pairs/
  __init__.py
  workload.py
  docs/
    __init__.py
    index.md
    tuning.md
    images/
      pairs.svg
```

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.docs"]
docs = "acme_pairs.docs"
```

Make sure the build backend packages the `.md` files and assets with the
code; most include every file under a package directory by default.

## The `public` declaration {#public}

The bundle's `index.md` must say whether its pages may appear on a public
site, in its front matter:

```markdown {caption="acme_pairs/docs/index.md"}
---
public: true
---
# acme-pairs

Timed transfers between host pairs, and how to tune them.
```

The front matter is the gate that keeps internal pages off a public site,
so it is read strictly:

- The opening `---` is the first line of the file, with no byte-order
  mark before it, and a line of exactly `---` closes it.
- Every line inside is an unindented `key: value`.
- `public` appears at most once, and its value is a bare `true` or
  `false`. `yes`, `True`, `1` and `"true"` are errors, not truths.

A bundle that breaks a rule counts as undeclared, and the build says why.
A plugin that wants only its generated catalog page ships a bundle that
is just this `index.md`, so that it can declare `public: true`.

## Where the pages go {#placement}

Everything a plugin brings is mounted under `plugins/<distribution>/`. Its
catalog page, `plugins/<distribution>/index.md`, shows the plugin's
contributions to every seam (a workload's parameters with a sample command
line, its artifacts, sources and roles, its reports, panels, methodologies,
impairments and templates) and then a **Guides from this package** list
linking the bundle's pages, by their `# ` titles. The pages themselves
land under `plugins/<distribution>/guides/`, in the bundle's own layout,
so relative links between them keep working.

A page in the bundle whose front matter says `site: true` is skipped: a
bundle may carry its own site shell for a standalone build with md2html,
but on this site core's shell wraps every page.

Core's hand-written pages never name a plugin. They reach plugins only
through generated content: each [seam page](index.md)'s
**Installed in this build** table, and the Plugins section.

## Links into core {#links}

Link a FabricGym name with a reference link whose label is the name's
qualified path, the same syntax core's docstrings use:

```markdown
Each run gets a [RuntimeContext][fabricgym.workloads.RuntimeContext].
```

In a full build it resolves to the page on the same site. In a build of
the plugin's pages alone it resolves against the installed FabricGym's
own inventory and links to its published documentation for that version.

## Build it {#build}

The site is built in the FabricGym repository, with the plugin installed
into the same environment:

- `just docs::site` builds the internal site, with every installed
  package.
- `just docs::site --only acme-pairs` builds this plugin's pages alone.
- `just docs::site --public` builds what a public site would publish.

`--only` matches the distribution name however it is spelled (`acme_pairs`
and `ACME-Pairs` both match `acme-pairs`), and an unknown name lists what
is installed. It needs the installed FabricGym to name its published
documentation, and refuses to build until it does.

## Public and internal builds {#public-builds}

**An internal build**, the default, includes every installed package and
puts a banner on every page naming the packages that are not public.

**A public build** fails on any package that contributes to a `fabricgym.*`
group without `public: true`. A missing declaration breaks the build; it
never leaks pages. A package whose entry points fail to load still counts
as contributing, so a broken import cannot hide it from the gate.

A public build also scans every page and text asset it stages (`.svg`,
`.txt`, `.css`, `.js`, `.json`, `.yaml`, `.yml`, `.csv`, `.html`) and fails
on:

- **Private IPv4 addresses**, including `100.64.0.0/10`. Use the
  documentation ranges `192.0.2.0/24`, `198.51.100.0/24` and
  `203.0.113.0/24`; `0.0.0.0/8` and `127.0.0.0/8` are allowed too.
- **IPv6 addresses**, global ones included, except loopback, the
  unspecified address and the documentation range `2001:db8::/32`.
- **Email addresses**, except at `example.com`, `example.org`,
  `example.net` and their subdomains.

A text asset that is not UTF-8 is an error too. Write examples with
documentation addresses from the start, and the scan never fires.

## Test it {#test}

The declaration is the part worth a test in the plugin's own suite, since
a mistake there either blocks a public build or, worse, says `true` on an
internal plugin. This test applies the same rules as the build, reading
the bundle through `importlib.resources` the way the build does:

```python {caption="tests/test_docs_bundle.py"}
import importlib
import sys
from importlib.resources import files
from pathlib import Path


def bundle_public(package: str) -> bool | None:
    """The bundle's declaration: True, False, or None if undeclared."""
    lines = files(package).joinpath("index.md").read_text().split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        return None
    header = lines[1 : lines.index("---", 1)]
    values = [line.removeprefix("public:").strip() for line in header if line.startswith("public:")]
    if len(values) != 1:
        return None
    return {"true": True, "false": False}.get(values[0])


# A bundle on disk, as the plugin would ship it.
docs = Path("acme_pairs/docs")
docs.mkdir(parents=True)
Path("acme_pairs/__init__.py").write_text("")
(docs / "__init__.py").write_text("")
(docs / "index.md").write_text("---\npublic: true\n---\n# acme-pairs\n")
sys.path.insert(0, str(Path.cwd()))
importlib.invalidate_caches()


def test_bundle_declares_itself_public():
    assert bundle_public("acme_pairs.docs") is True


test_bundle_declares_itself_public()

(docs / "index.md").write_text("---\npublic: yes\n---\n# acme-pairs\n")
assert bundle_public("acme_pairs.docs") is None
sys.path.remove(str(Path.cwd()))
```

A plugin that is not public asserts `is False` instead. Under pytest, the
bundle is already installed with the package, so only the function and
the test are needed.
