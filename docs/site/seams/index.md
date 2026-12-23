# Plugin Seams

A plugin is an ordinary Python package that adds to FabricGym: a workload,
a topology template, an impairment, a report, a viewer panel, its own
documentation. Every addition goes through a *seam*, one entry-point
group each, and the built-in workloads, templates, impairments and reports
use the same seams. There is no private path for core's own.

Each seam's page shows what a plugin implements, what core calls and
when, a worked plugin with a test that needs no lab, and what this build
has installed. One distribution can contribute to as many seams as it
needs: a workload plugin commonly brings its impairments, sources, a
report and a docs bundle with it.

## How a plugin is found {#entry-points}

A plugin registers each contribution in its `pyproject.toml`, under the
seam's [entry-point group](https://packaging.python.org/en/latest/specifications/entry-points/).
The value names an object in the package, of the type the seam expects:

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.workloads"]
pairs = "acme_pairs.workload:workload_definition"

[project.entry-points."fabricgym.docs"]
docs = "acme_pairs.docs"
```

Installing the package is the whole of registration. When a command
needs a seam, FabricGym reads that group through `importlib.metadata`,
loads each entry point, and adds what it finds to the seam's registry. The
entry point's own name (`pairs` above) is only a label; FabricGym uses
the name the object carries.

The workload, template and impairment seams take one definition per entry
point. The reporting seams (methodologies, reports, roles, sources,
panels) take one value or a list of them. The docs seam names a
package directory.

## Declaring a namespace {#namespace}

Every plugin package declares one namespace, and everything it registers
(report ids, role, source and panel names, methodology ids, impairment
kinds, fabric template names, a workload's `vendor.name`) must sit under
it. The declaration is an entry point in the `fabricgym.namespace` group:
the entry point's name is the namespace, and its value is the package's
top-level module.

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.namespace"]
"acme.pairs" = "acme_pairs"
```

A namespace is one or more dot-separated segments, each matching
`[a-z][a-z0-9_]*`, such as `acme` or `acme.pairs`. `fabricgym` and anything
under it is reserved for core. FabricGym reads the declaration from the
installed package's metadata, so it knows a package's namespace without
importing the package.

An id is under a namespace when it equals the namespace or starts with it
and a dot. The dot is the boundary: `acme` covers `acme.sweep` and
`acme.pairs.latency`, and does not cover `acmex.sweep`. Discovery refuses
anything outside the package's namespace and logs an error naming the
package, its namespace and the id.

Discovery refuses more than that:

- A package that registers anything without declaring a namespace has
  everything it registers refused.
- Two installed packages whose namespaces are equal, or one inside the
  other (`acme` and `acme.pairs`), are both refused. Refusing both keeps the
  result independent of install order.
- A package with more than one declaration, or a malformed or reserved
  namespace, is refused.

`fabricgym plugins list` shows each installed package with its version and
namespace, then every package discovery refused and why.

### The first-seen pin {#namespace-pin}

The first time FabricGym sees a package it records the package and its
namespace in `plugin-namespaces.json` in the installation directory.
Recording a first sighting is silent. At program start (the CLI, a viewer,
a trial) the declared namespaces are checked against the record. If a
package now declares a different namespace, or a namespace recorded for one
package is now declared by another, FabricGym stops before anything runs
and exits with code 4, with an error like this:

```text {.no-highlight}
error: acme-pairs now declares namespace 'acme.v2'; it declared 'acme'
when FabricGym first saw it. A plugin update that changes its namespace
changes what it may register. If you expect this change:
    fabricgym plugins accept acme-pairs
```

Uninstalling a package keeps its record, so reinstalling it with another
namespace is still caught. Two commands manage the record, and both work
while a pin mismatches:

| Command | Effect |
|---|---|
| `fabricgym plugins accept <package>` | pins the namespace the package declares now, replacing the recorded one |
| `fabricgym plugins forget <package>` | drops the record on purpose; the package is pinned again on next sight |

A record that cannot be read is an error naming the file; FabricGym never
overwrites it. A program that embeds FabricGym calls
[verify_plugin_namespaces][fabricgym.installation.verify_plugin_namespaces]
once at start and handles `PluginNamespaceChanged` and `PinRecordError`; the
installation description publishes the exit code as
`exit_codes.plugin_namespace_changed`. Without an installation there is no
record, so the pin check is skipped and the namespace rule still applies.

A declared namespace is a claim, not an identity. The pin catches a
namespace that changes under a package already seen; it does not judge a
package that arrives declaring a misleading one, which `plugins list`
shows.

## Names {#naming}

Every contribution has a short name and a qualified one:

- the **qualified name**, `vendor.name` (`acme.pairs`), is unique across
  everything installed, and always works;
- the **short name** (`pairs`) works while only one installed package
  provides it. When two do, FabricGym says the name is ambiguous, lists
  the qualified names, and the user picks one.

Built-ins use the vendor `fabricgym` (`fabricgym.traffic`,
`fabricgym.workload_diagnostics`). Pick a vendor that is yours, and keep
a contribution's name stable: it is stored in run manifests, and reports
find a run's plugin by it.

## Validation on discovery {#validation}

Each entry point is checked as it loads:

1. It must resolve to the type the seam expects, a `WorkloadDefinition`
   for a workload, for instance.
2. A template's `template_factory` is called once, and must return an
   object with a callable `expand`.
3. A qualified name already registered by another package is refused.

A contribution that fails a check, or whose import raises, is logged as a
warning and skipped. One broken plugin never takes the CLI down with it,
so when something you installed does not appear, look for that warning.

## What the docs site shows {#docs-site}

This site is generated from what is installed where it is built, so an
installed plugin appears without anyone editing core's pages:

- **A catalog page** per package, under Plugins, listing every
  contribution by seam: a workload's options with a sample command line,
  its artifacts, the sources and roles it provides, its reports, panels,
  methodologies, impairments and templates.
- **The seam pages**, these pages, one per entry-point group, each ending
  with an **Installed in this build** table linking every contribution to
  its catalog entry.
- **The plugin's own pages**, when it ships a docs bundle, listed on its
  catalog page. See [Documentation Bundles Seam](docs.md).
