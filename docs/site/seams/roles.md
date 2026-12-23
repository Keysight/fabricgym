# Roles Seam

A role is a named result contract: these columns, with these types and
units, one row per this. A report that binds a chart with `role=` instead
of `source=` renders against whichever installed source fills the role, so
it names no vendor and keeps working when a second provider appears. You
publish a [RoleSpec][fabricgym.reporting.RoleSpec]; a source claims it with
a [RoleBinding][fabricgym.reporting.RoleBinding].

A package can publish roles and nothing else. That is how a shared
vocabulary is meant to ship: one package of contracts that several
providers depend on.

## What core calls, and when

A role has no code of its own; its providers do. When a chart, criterion or
`Need` asks for a role for one run, core:

1. finds the run's eligible sources ([Sources Seam](sources.md#what-core-calls-and-when))
   that list the role in their `provides`;
2. builds that source and passes the frame through the binding's `adapt`
   function, if it has one;
3. validates the result against the role's
   [TableSchema][fabricgym.reporting.TableSchema]: every column present
   with its dtype, and no two rows sharing a `row_grain` key.

Non-conformance is returned as data, not raised. A missing column, a wrong
dtype, a duplicate row or an adapter that throws degrades only the elements
bound to that role, with the reason in their place, and the rest of the
report renders. Two eligible sources claiming one role for the same run is
an authoring conflict with no safe default, and that one raises.

A source can also ask for a table by its full dotted name:
`Need(name="netprobe.pair_latency")` resolves to that source or role. A
name is exact, where a match on the last segment would be ambiguous across
publishers.

In a viewer's SQL workspace, every role a run's sources fill is a SQL table,
`role.<name>` with dots turned to underscores.

## A minimal role and a provider

A vendor-neutral contract for per-pair latency, published by a contracts
package:

```python {caption="netprobe_roles/roles.py"}
from fabricgym import reporting

PAIR_LATENCY = reporting.RoleSpec(
    name="netprobe.pair_latency",
    version="1",
    description="One row per host pair: the pair's p99 probe latency.",
    schema=reporting.TableSchema(
        columns=[
            reporting.Column("pair", str),
            reporting.Column("p99_us", float, unit="us"),
        ],
        row_grain=("pair",),
    ),
)
```

A provider's native frame rarely matches. This pingmesh source records
source and destination separately, in nanoseconds; its binding adapts the
frame into the role's shape and drops every other column, so a chart bound
to the role cannot quietly come to depend on a vendor column:

```python {caption="acme_pingmesh/sources.py"}
import pandas as pd


def build_probes(loader):
    path = loader.run_path / "artifacts" / "t0_probes.csv"
    return reporting.read_artifact(path) if path.exists() else None


def to_pair_latency(frame):
    return pd.DataFrame(
        {
            "pair": frame["src"] + "-" + frame["dst"],
            "p99_us": frame["p99_ns"] / 1000.0,
        }
    )


PROBES = reporting.SourceSpec(
    name="acme.pingmesh.probes",
    builder=build_probes,
    provides=[reporting.RoleBinding("netprobe.pair_latency", adapt=to_pair_latency)],
)
```

A report then binds the role, not the source:

```python
LATENCY_ROLE = reporting.role("netprobe.pair_latency")
chart = reporting.BarSpec(title="p99 by pair", role=LATENCY_ROLE, x="pair", y="p99_us")
```

Role columns are plain strings: a role handle cannot check them at import
the way a source handle does, so they are checked when the report runs.

## Register it

The contracts package publishes the role, and the provider publishes its
source:

```toml {caption="pyproject.toml (contracts package)"}
[project.entry-points."fabricgym.roles"]
pair_latency = "netprobe_roles.roles:PAIR_LATENCY"
```

```toml {caption="pyproject.toml (provider)"}
[project.entry-points."fabricgym.sources"]
probes = "acme_pingmesh.sources:PROBES"
```

Each value is a `RoleSpec` (or `SourceSpec`), or a list of them. Role names
are unique across installed packages.

## Test it

The contract is checked when a report runs; the provider's test is that its
adapter turns a native frame into one that meets the contract.
[role_violations][fabricgym.testing.role_violations] makes the report run's
check, and [finished_run][fabricgym.testing.finished_run] gives the builder
a fixture run to read the native frame from:

```python
from pathlib import Path

from fabricgym import testing

NATIVE = pd.DataFrame(
    {"src": ["h1", "h1"], "dst": ["h2", "h3"], "p99_ns": [21000, 34000], "vendor_flags": [0, 1]}
)


def test_the_adapter_meets_the_contract(tmp_path):
    run = testing.finished_run(
        tmp_path, "run-1", tags={"workload": "pingmesh"}, artifacts={"t0_probes": NATIVE}
    )
    native = PROBES.builder(reporting.RunDataLoader(run))
    (binding,) = PROBES.provides
    adapted = binding.adapt(native)
    assert testing.role_violations(adapted, PAIR_LATENCY) == []
    assert list(adapted.columns) == ["pair", "p99_us"]  # vendor columns dropped
    assert adapted["p99_us"].tolist() == [21.0, 34.0]


def test_the_check_catches_a_native_frame():
    assert testing.role_violations(NATIVE, PAIR_LATENCY) == [
        "column 'pair' is missing from the frame",
        "column 'p99_us' is missing from the frame",
    ]


Path("a").mkdir()
test_the_adapter_meets_the_contract(Path("a"))
test_the_check_catches_a_native_frame()
```

## See also

- [Sources Seam](sources.md): the builders that fill roles.
- [Reports Seam](reports.md): binding a chart to a role.
- The [Column][fabricgym.reporting.Column] and
  [Need][fabricgym.reporting.Need] reference.
