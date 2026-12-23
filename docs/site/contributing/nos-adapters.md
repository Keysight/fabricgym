---
nav-order: 8
---
# Writing a NOS Plugin

This page is for adding support for a network operating system: a switch
FabricGym can build into a fabric, deploy configuration to, read during a
run and collect telemetry from. A NOS is a plugin. It registers one
[NosDefinition][fabricgym.fabric.NosDefinition] under the `fabricgym.nos`
entry point group, and core reaches it only through that registration: core
holds no list of NOS kinds and names no NOS in its code.

The page covers the definition, the driver interface, what each deploy path
calls, the files a NOS ships, the rules that keep a plugin from taking over
another's kinds, and how to test a NOS without a switch. The SONiC and NX-OS
support in core's own wheel are built the same way, as the packages
`fabricgym.sonic` and `fabricgym.nxos`; both import only core's public
modules, exactly as an outside plugin does, so they are the worked examples.

> [!NOTE]
> The NOS interface is public and **experimental**: every name below is
> exported from `fabricgym.fabric` or `fabricgym.telemetry` and may change
> in a minor release. Open an issue before building on it
> ([Contributing](index.md#proposing-a-change)).

## Registering a Definition {#registering}

A plugin's `pyproject.toml` names its definition under the entry point
group:

```toml {caption="pyproject.toml"}
[project.entry-points."fabricgym.nos"]
acmeos = "acme_fabricgym.acmeos:NOS_DEFINITION"
```

The value is a `NosDefinition`. Its `vendor` is the plugin's namespace, so
the package must declare that namespace (see
[Plugin Seams](../seams/index.md#namespace)); `vendor` and `name` form
the `qualified_name` the registry stores it under and every error names.
Core's own definitions use the reserved `fabricgym` vendor.

```python {.illustrative caption="acme_fabricgym/acmeos/__init__.py"}
from fabricgym.fabric import (
    ClabImportRule,
    NosDefinition,
    ProfileRow,
    package_kind_mappings,
    package_shipped_files,
)

from acme_fabricgym.acmeos.driver import AcmeDriver

NOS_DEFINITION = NosDefinition(
    vendor="acme",
    name="acmeos",
    kind="acmeos",
    aliases=frozenset({"acmeos-vm"}),
    driver=AcmeDriver,
    kind_mappings=package_kind_mappings(__name__),
    profile_rows=(
        ProfileRow("acmeos", "leaf", frozenset(), "acmeos-leaf"),
        ProfileRow("acmeos", "spine", frozenset(), "acmeos-spine"),
    ),
    clab_import=(ClabImportRule("acme_vr", "acmeos"),),
)
```

### The Definition's Fields {#fields}

| Field | What core uses it for |
|---|---|
| `vendor`, `name` | The `qualified_name`, `vendor.name` |
| `kind` | The node kind the NOS serves: the value a profile's `kind:` holds, and the key of its platform mappings, its driver and its telemetry |
| `aliases` | Further kinds served by the same definition, each with its own platform mapping (SONiC's `sonic-vm`, NX-OS's `nxos-9500v`). An alias is also a `nos:` value of its own |
| `nos_names` | The `nos:` values a fabric file may write that resolve to `kind`, and the names a discovered inventory reports. Empty means `{kind}`. The traffic generator's definition uses `keysight-aresone` for its kind `ixos` |
| `driver` | A factory taking no arguments that returns the driver (see [The Driver](#driver)), or `None` for a kind configured only by a platform's own config method, such as a containerlab startup config |
| `kind_capabilities` | Per-kind override of the driver's `capabilities`, for an alias that shares the driver but not what it can do. SONiC's `sonic-vm` alias overrides to no capabilities. Every key must be one of the definition's kinds |
| `profile_rows` | Default-profile rules (see [Profile Rows](#profile-rows)) |
| `kind_mappings` | Per deployer, per kind, the raw platform kind-mapping entry (see [Platform Kind Mappings](#kind-mappings)) |
| `clab_import` | Rules for importing a containerlab topology (see [Containerlab Import Rules](#clab-import)) |
| `telemetry` | The gNMI profile, or `None` when FabricGym does not collect from the NOS (see [Telemetry](#telemetry)) |
| `shipped_files` | Workspace files the NOS ships, for core's own NOS packages only (see [Shipped Files](#shipped-files)) |

The definition checks itself when built: a `kind_capabilities` key, a
`kind_mappings` kind, a profile row's `nos:` value or an import rule's NOS
that is not the definition's own raises `ValueError` naming the definition.

### From `nos:` to a Driver {#tokens}

A NOS is named twice: once by the user, in the fabric file, and once by
the profile that configures it. Most of the work is deciding which one a
piece of code keys on.

```mermaid
flowchart LR
    N["fabric file<br/>roles: leaf: {nos: sonic}"] -->|profile_rows| P["profile<br/>sonic-leaf-frr"]
    P -->|kind| K["kind: sonic"]
    K --> M["platform kind_mappings"]
    K --> A["driver"]
    K --> T["telemetry GnmiProfile"]
```

| Step | Where | What happens |
|---|---|---|
| The **`nos` value** | a fabric file's `defaults:`, `roles:` or `nodes:` block, or a platform's `role_defaults:` | The role cascade resolves one value per role, such as `sonic`, `linux`, `nxos-9300v` or `keysight-aresone` |
| Value to profile | the definitions' `profile_rows` | `(nos, logical role, presets)` picks a shipped profile, such as `("sonic", "leaf", {"frr-bgp"})` to `sonic-leaf-frr`. A combination with no row fails the build and tells the user to name a profile with `profile:` |
| Value to kind | the definitions' `nos_names` and `aliases` | Used where no profile is picked, such as the default switch kind of a discovered inventory |
| The profile's **`kind`** | `kind:` in `fabric/profiles/<name>.yaml` | Copied onto every bound and deployed node. From here on, code keys on `kind` |
| Kind to platform | the platform's merged `kind_mappings` | How a node of that kind is realized on the platform: image, containerlab kind, `config_method` |
| Kind to driver and collector | the definition serving the kind | Its `driver` and its `telemetry` |

A kind no installed plugin serves fails the build with
[UnknownNosKind][fabricgym.fabric.UnknownNosKind], naming the kind and the
installed NOS plugins. A kind whose definition has no driver fails the build
on a platform that configures nodes through a driver (the physical
platforms). On containerlab, a node whose kind has no mapping fails the
build naming the node, the kind, the platform and its deployer (see
[Platform Kind Mappings](#kind-mappings)).

`fabricgym fabric list profiles` shows each profile's NOS and routing.
`fabricgym fabric lint` warns when a profile's kind has no entry in any
platform's `kind_mappings`.

## Claims and Duplicates {#claims}

Each definition claims its kinds and aliases, its `nos:` values (its
`nos_names`, or its kind when that is empty, and its aliases), each profile
row's `(nos, role, presets)` and each import rule's `(clab_kind,
image_contains)`. No two registered definitions may share a claim. When
two do:

- A definition from core's own distribution keeps the claim, and the
  outside plugin is refused.
- Between two outside plugins, both are refused.

The refusal is logged as an error naming every package and definition
involved, and recorded in the registry's load failures, so the user sees
which plugin to remove. A plugin that fails to import, or whose package may
not use its `vendor` namespace, is refused and recorded the same way. None
of these stops core: a broken or clashing plugin never breaks a deploy on
another NOS.

Import rules that overlap without being equal (two `image_contains`
substrings of one image) are both kept, and core's own rules are tried
first.

## The Driver {#driver}

A driver implements [NOSAdapter][fabricgym.fabric.NOSAdapter]. The
definition's `driver` is called with no arguments whenever core needs one,
so a driver holds no per-node state: what a node needs reaches it through
`open_session`. Each method's docstring is the contract; what follows is the
shape.

### Capabilities {#capabilities}

The driver's `capabilities` attribute is a
[DriverCapabilities][fabricgym.fabric.DriverCapabilities]. Core reads it at
build time to decide whether a fabric's settings can be honored on a kind,
and never calls a gated method on a driver that lacks the capability. A
missing or mistyped `capabilities` attribute raises `TypeError` naming the
definition; only a definition with no driver reads as all false.

| Field | Gates |
|---|---|
| `desired_state` | Deploying to the kind on a physical platform at all: interface addresses, MTU and VLANs reach a physical node only through the desired-state methods. Also generic forced convergence for `convergence: strict` |
| `strict` | Whole-file strict convergence: `render_replace_config`, `apply_replace`, the readiness gate, `scoped_diff` and `attest_owned`. A strict node on a kind with neither `strict` nor `desired_state` fails the build |
| `bundles` | Link bundles: `bundle_name`, `next_bundle_name`, `bundle_problems` |
| `qos_vocabularies` | The `qos:` names the kind accepts, applied through `qos_overlay` |
| `counter_poll_ranges_ms` | The `counter_poll:` groups the kind sets, each with its inclusive `(min, max)` interval in milliseconds. Build refuses a group outside the mapping or a value outside its range; empty means the kind sets none |

### Sessions {#sessions}

`open_session(host=, credential=, vrf=)` returns a
[NodeSession][fabricgym.fabric.NodeSession]: whatever connection the driver
wants, an SSH connection or an HTTP client. Opening must not connect. Core
hands the session back as the `executor` or `session` argument of the
driver's own methods and calls `close` when the node is done. Drivers that
talk SSH can return core's
[ManagedSSHExecutor][fabricgym.fabric.ManagedSSHExecutor] from
[open_ssh_session][fabricgym.fabric.open_ssh_session], and check a session
they are handed with [require_ssh][fabricgym.fabric.require_ssh].

> [!WARNING]
> Until the interface gains an `apply_routing` method, core pushes a node's
> rendered routing templates (BGP and similar) and a host's default routes
> itself, by calling `execute_batch(commands: list[str])` on the session.
> A driver for a node with routing templates or host routes must return a
> session that provides `execute_batch`, running the commands in order and
> raising when the batch fails. `ManagedSSHExecutor` does.

### What Each Path Calls {#calls}

| Methods | Called by | For |
|---|---|---|
| `discover_peer_topology`, `discover_port_aliases` | `fabric discover` and every deploy's drift check. `discover_port_aliases` maps what a neighbor reports back to the interface name; return `{}` when the NOS advertises interface names | every node |
| `discover_all_interface_l3`, `discover_bgp_identity` | `fabric adopt`, every deploy on an `adopt` or `allocate` platform, and the L3 drift check | every node |
| `detect_version`, `validate_version`, `discover_interfaces`, `capture_interface_config`, `capture_global_config` | the before-snapshot of every deploy | every node |
| `discover_hostname` | the drift check and destroy, which compare the hostname the node reports with the one recorded | every node |
| `wrap_session`, `save_command` | every command batch, including routing templates | every node |
| `fetch_config_snapshot`, `discover_desired_scope`, `scope_from_snapshot`, `plan_merge_commands`, `plan_batches`, `apply_plan` | the desired-state deploy, `fabric drift` and destroy's dry run | `desired_state` |
| `generate_teardown_commands` | `fabric cleanup` and destroy | `desired_state` |
| `render_replace_config`, `apply_replace`, `counters_present`, `scoped_diff`, `attest_owned` | strict convergence: the baseline, the replacement and its readiness gate, attestation | `strict` |
| `bundle_name`, `next_bundle_name`, `bundle_problems` | naming bundles when the desired state is built and resolved against the live one, and deploy's bundle check once every node is applied | `bundles` |
| `qos_overlay` | the desired-state deploy and drift, for every node; it returns None for a node without `qos:` | `desired_state` (a non-empty overlay needs `qos_vocabularies`) |
| `counter_poll_overlay` | the desired-state deploy and drift, for every node; it returns None for a node without `counter_poll:`. Its ops journal the live fields and the driver's teardown writes them back | `desired_state` (a non-empty overlay needs `counter_poll_ranges_ms`) |

A method for a capability the driver lacks raises
[NotSupportedByDriver][fabricgym.fabric.NotSupportedByDriver]; core's gates
mean it is never reached, so seeing it raised there means a gate is
missing. The two overlay methods are the exception: core asks every
desired-state driver for both, so a driver implements both and returns None
for an overlay it does not support. `owned_snapshot_keys` is reserved for strict-attestation scope:
core does not call it yet.

What the desired-state methods must do (the ownership set, the diff, the
appliers) is in [Desired-State Deploy](design/desired-state-deploy.md).
`LinuxAdapter` (`fabricgym/_infrastructure/fabric/nos/linux.py`) is the
smaller model to copy; the `fabricgym.sonic` package (`driver.py`, with
`state.py`, `apply.py`, `attest.py` and `qos.py`) adds the baseline
renderer, the reload, owned-key attestation and the QoS overlay.

### Switch Reads {#switch-reads}

Methodologies and impairments read a switch through its driver, opened with
[node_driver][fabricgym.fabric.node_driver]: `set_admin_state`,
`oper_state`, `bundles_of`, `ecn_marking`, `set_ecn_mark_all`,
`restore_ecn_marking`, `tx_octets`, `counter_poll_intervals`,
`routing_summary`, `ecmp_width`, `port_mtus` and `ntp_synced`. Each returns a
small public value type (or, for `bundles_of`, a map of bundle to member
ports), not command output.

A driver inherits [SwitchReadsDefault][fabricgym.fabric.SwitchReadsDefault]
and overrides the reads its NOS can answer. Each default raises
`NotSupportedByDriver` naming the method; here that is the normal "cannot
answer on this node" signal, and a check that reads the switch reports it
as a problem rather than failing the run. SONiC's reads are in
`fabricgym/sonic/reads.py`.

Three of these methods change ECN marking on one queue of several ports.
`ecn_marking` returns, per port, an opaque
[EcnMarking][fabricgym.fabric.EcnMarking] record (None when the queue has none)
that core stores without reading. `set_ecn_mark_all` makes the queue mark every
ECN-capable packet without dropping, and `restore_ecn_marking` takes the
records back and undoes the change; it must be safe to repeat and when nothing
was changed. SONiC (`fabricgym/sonic/ecn.py`) keeps the record as the queue's
`wred_profile` name. Mark-all creates a `WRED_FABRICGYM_MARK_ALL` profile (ECN
on, every threshold 0, drop probability 100, all colours enabled) and points
the queues at it; nothing is saved, so a reboot clears it. Restore re-points each
queue, or removes the field when there was none, and deletes the profile only
once no queue references it.

## Platform Kind Mappings {#kind-mappings}

`kind_mappings` maps a deployer (`containerlab`, `physical`: a platform
file's `deployer:`), then a kind, to the raw entry a platform
file's `kind_mappings:` would hold for it. Keep it as package data and load it with
[package_kind_mappings][fabricgym.fabric.package_kind_mappings], which reads
the package's `data/kind_mappings.yaml`.

When a platform file loads, every installed definition's entries for the
platform's deployer go underneath the file's own. **An entry written in the platform
file for a kind replaces the plugin's entry for that kind as a whole**;
fields are not merged. To change one field, such as an image or a login,
copy the whole entry from the plugin's `kind_mappings.yaml` into the
platform file and edit the copy.

Mappings are keyed by deployer, not by the platform file's `name`, which is
only a lab's label for the file: a copy of `containerlab.yaml` saved as
`my-lab.yaml` with `name: my-lab` gets the same plugin mappings, and so do
both shipped physical platforms (`physical`, `physical-l2`) from one
`physical:` entry. A file with no `deployer:` uses its name's default
deployer: its own name, or `physical` for a `physical-*` name.

On a containerlab platform, a node whose kind has no mapping, from the file
or a plugin, fails the build (and the deploy) naming the node, the kind, the
platform and its deployer, rather than deploying a container with no image.
The physical and nic-host deployers never read a node's kind mapping to
configure it: physical does that through its driver, and nic-host
configures only Linux. They still read it for `telemetry`, so every kind on
those platforms needs an entry that declares it, `none` for the kinds
that are not collected (a traffic-generator chassis such as `ixos`, and
physical or nic-host Linux hosts). A kind with no entry fails `fabric
build`, as a node with no declaration would run unmonitored without saying
so.

### Containerlab {#clab}

On containerlab a kind needs no driver. `ContainerlabRenderer.render`
(`fabricgym/_infrastructure/fabric/containerlab_renderer.py`) reads only the
kind's mapping and the profile, so a containerlab-only NOS is data. NX-OS is
the worked example: `fabricgym.nxos` is a definition with no driver.

| `config_method` | What the renderer does | Shipped kinds |
|---|---|---|
| `exec` (the default) | Resolves the profile's `global_config`, `fabric_link_config`, `host_link_config` and routing templates into commands, prefixed with `sleep <boot_delay>` when set and then the mapping's `boot_commands`, and puts them in the node's `exec:` list | `sonic`, `linux` |
| `startup_config` | Assembles the node's global config, interface config and routing templates into one file, `startup-configs/<node>.cfg`, and points the node's `startup-config:` at it | `nxos-9300v`, `nxos-9500v` |
| `ssh` | Emits no `exec:` lines. After `containerlab deploy`, the deployer waits for the container to report healthy and for SSH to answer (`ssh.ready_timeout_s`), runs the mapping's `ssh.prepare_commands`, then the commands `exec` would have resolved, over SSH with the mapping's `ssh` login, prefixing `sudo` when `ssh.sudo` is set. A node that never becomes ready, or a command that fails, fails the deploy naming the node | `sonic-vm` (SONiC as a vrnetlab VM) |

A mapping holds `image_template` (filled with the profile's `nos_version`),
`clab_kind`, `config_method`, a required `telemetry` declaration, and
`boot_delay`, `boot_commands`, `endpoint_format`, `resources` or `env` as
the image needs.

**`telemetry` is required in every kind mapping**, for every deployer: a
list of sources (`[gnmi]`, `[netdev]`) or `none`. It says which telemetry
sources cover nodes of this kind on this platform, and a run passes only
when each recorded data ([Telemetry](../guides/telemetry.md)). An entry
without it, or with an empty list, fails `fabric build` and `fabric lint`
naming the kind, the platform and the file or plugin that supplied it.
Spell unmonitored `none`, so it is always a visible choice. The build also
refuses an unknown source and one the deployer cannot provide: `netdev`
works on containerlab only, and `gnmi` needs the kind to have a gNMI
profile.
`endpoint_format` names the container side of each link by the port's
position when the image creates its own NOS-named ports. When no registry
publishes the image, set `image_source` to how to obtain it, with
`{nos_version}` and `{image}` placeholders: deploy then checks the local
Docker for the image first and, if it is missing, stops before containerlab
starts with those steps, instead of failing on a pull. A node with
`config.mode: verbatim` skips all of this and boots from the file the user
supplied.

### Physical {#physical}

On a physical platform every node is configured through its driver. The
deployer refuses, before touching any device, a node whose kind lacks the
`desired_state` capability (a traffic-generator chassis, which deploy
never logs in to, excepted). A physical NOS therefore has a driver with
`desired_state` and implements the desired-state methods.

## Profile Rows {#profile-rows}

A [ProfileRow][fabricgym.fabric.ProfileRow] says which profile a node gets
when the fabric names its `nos:` but no `profile:`: `ProfileRow(nos, role,
presets, profile)`. `nos` is one of the definition's own `nos:` values (a
`nos_names` entry, its kind or an alias), `role` a logical role (`spine`,
`leaf`, `host`), and the row matches when the fabric's presets equal
`presets`. The profile it names must reach the workspace, usually as one of
the plugin's shipped files.

## Containerlab Import Rules {#clab-import}

`fabricgym fabric import` turns a containerlab topology into a fabric file.
A [ClabImportRule][fabricgym.fabric.ClabImportRule] maps a containerlab
`kind`, optionally narrowed by text in the node's image name, to one of the
definition's `nos:` values. Rules that name an image are tried before rules
that do not, so SONiC's `ClabImportRule("linux", "sonic",
image_contains="docker-sonic-vs")` wins over Linux's plain `linux` rule for
a docker-sonic-vs node. A containerlab kind no rule names stops the import.

## Telemetry {#telemetry}

Which sources collect a kind is declared by the `telemetry` key of its
[kind mapping](#kind-mappings); a kind that declares `gnmi` also needs a
gNMI profile. A NOS that speaks gNMI gives its definition a
[GnmiProfile][fabricgym.telemetry.GnmiProfile] as `telemetry`: a display
`label`, the gNMI `port`, whether it supports Subscribe, default credentials
and startup wait per kind or alias, its prefix target and every prefix
target its subscriptions use (`prefix_targets`), the minimum sample interval
and whether it supports mutual TLS. With it, a mapping can declare `gnmi`
and the build accepts a site node's `gnmi:` block for the kind; without
one, both fail the build.

The profile's `build` writes the NOS's own collector config; without one,
core's generic builder applies (OpenConfig paths, insecure only). A builder
renames the NOS's counters onto core's vocabulary,
[METRIC_NAMES][fabricgym.telemetry.METRIC_NAMES], and takes connections,
TLS, credentials, stream mode and the Prometheus output from its
[GnmiBuildContext][fabricgym.telemetry.GnmiBuildContext]. SONiC's, in
`fabricgym/sonic/telemetry.py`, is the worked example. A profile with its
own builder cannot share a collector config with another profile.

## Shipped Files {#shipped-files}

Profiles, routing templates and other workspace files a NOS needs land in
the user's workspace on `fabricgym setup` and its refresh.

- **An outside plugin** ships them through its own
  [SetupComponent][fabricgym.installation.SetupComponent] in the
  `fabricgym.setup` group, whose `shipped` returns workspace-relative path to
  source file.
- **Core's own NOS packages** set `NosDefinition.shipped_files` instead,
  because they ship in core's distribution and a setup component is named by
  its distribution. Core's setup component includes them.

Either way, [package_shipped_files][fabricgym.fabric.package_shipped_files]
builds the mapping from the package's `data/` directories:
`package_shipped_files(__name__, {"profiles": "fabric/profiles", "configs":
"fabric/configs"})`. Two of core's NOS packages, or one of them and core's
own payload, shipping one workspace path is a packaging error and raises.

## The Boundary {#boundary}

Two gates keep core and the NOS packages apart.

- **tach** puts `fabricgym.sonic` and `fabricgym.nxos` in a `nos` layer
  whose modules may depend only on core's public modules
  (`fabricgym.fabric`, `fabricgym.telemetry` and the other public
  namespaces), and no core module may import them. An outside plugin is
  outside the tree, so it meets the same rule by importing only public
  names.
- **The NOS-name gate** (`just nos-gate`, `tools/nos_gate.py`) fails when
  core code outside the NOS packages names a NOS in a string literal or an
  identifier. Comments, docstrings and documentation strings are exempt; a
  site that must stay is allow-listed with its reason. If a feature seems to
  need `if kind == ...` in core, it needs a capability or a driver method
  instead.

Both run in `just check`.

## Testing {#testing}

None of the tiers below needs switches except the last. What each suite
needs is in [Testing](testing.md).

| What | Where | Pattern |
|---|---|---|
| Core without the NOS | `tests/unit/fakenos/` | `fakenos` is an in-memory NOS: a driver whose devices are dictionaries, registered in place of every shipped switch NOS. Core builds, deploys, checks drift on, attests and destroys a fabric of it with `fabricgym.sonic` never imported. Copy it as the pattern for driving core against a fake of your NOS |
| Driver parsing | `tests/unit/sonic/` (`test_sonic.py`, `test_sonic_lldp.py`, `test_sonic_reads.py`), `tests/unit/infrastructure/fabric/nos/test_linux.py` | A `MagicMock` executor whose `execute_single` returns captured command output; assert on what the method returns and on the commands it sent |
| The definition and registry | `tests/unit/infrastructure/fabric/test_nos_registry.py`, `tests/unit/nxos/test_nxos_definition.py` | Register the definition in a fresh `NosRegistry`; check its kinds, capabilities and claims |
| Desired state and merge plans | `test_desired_state.py`, `test_state_diff.py`, `test_linux_state.py` in `tests/unit/infrastructure/fabric/`, and `tests/unit/sonic/test_sonic_merge_plan.py` | Build a `NodeDesiredState`, diff it against a `LiveNodeState`, check the planned commands |
| The deployer around the driver | `test_physical_deployer.py`, `test_physical_deploy_modes.py`, with `tests/unit/infrastructure/fabric/helpers.py` | Fake drivers and bound topologies from the helpers; no SSH |
| Profile pick | `tests/unit/application/test_fabric_defaults.py` | Each profile row resolves |
| Build output | `tests/integration/fabric/`, one golden per `fabric/examples/` file | `FABRICGYM_UPDATE_GOLDEN=1` writes a new golden; see [Changing a Schema or File Format](schemas.md#goldens) |
| Containerlab, end to end | `tests/clab/` (`just test-clab`, Docker) | Deploys shipped example fabrics and checks addressing, BGP and ping |
| Physical | the lab tiers, on real switches | A maintainer with the hardware runs them before merge |

Record real output once and keep it as test data, as
`tests/unit/sonic/fixtures/` does. Strip hostnames and addresses first, or
replace them with documentation ranges.

## Checklist: a New NOS {#checklist-kind}

Containerlab only:

1. A package with a `NosDefinition` and no driver, registered under
   `fabricgym.nos`, its `vendor` a namespace the package declares.
2. A `containerlab` entry in its `data/kind_mappings.yaml`.
3. Profiles with `kind`, `nos_version` and `nos_interface_naming`, and
   config templates for each `routing:` preset, shipped as workspace files.
4. Profile rows, so a fabric file can say `nos: <value>`, and containerlab
   import rules.
5. An example fabric and its build golden, and `just lint-fabric`.

Physical, in addition:

6. A `physical` entry in `data/kind_mappings.yaml` (it serves every
   `deployer: physical` platform).
7. A driver implementing every `NOSAdapter` method, with
   `DriverCapabilities(desired_state=True, ...)` and whatever else it
   supports, a session that provides `execute_batch` if its nodes carry
   routing templates, and the switch reads it can answer.
8. Unit tests for the driver, and a `fakenos`-style test of core against it.

Telemetry:

9. A `telemetry` declaration in every kind-mapping entry, `none` when the
   kind is not collected.

If the NOS speaks gNMI:

10. A `GnmiProfile` as the definition's `telemetry`, and `gnmi` in the
    mappings that should use it.
11. A `build` if the NOS needs a config builder of its own, mapping its
    counters onto `METRIC_NAMES`.
12. Every prefix target the subscriptions use, in `prefix_targets`; the
    exporter and report loader read them from every profile. See
    [PFC attribution invariants](design/telemetry.md#pfc-attribution-invariants).

## Checklist: a New Switch Metric {#checklist-metric}

A switch counter reaches a report through each of these. Missing one
loses the metric with no error at the step that dropped it, so check
every row. The reasons behind each are in
[Telemetry Internals](design/telemetry.md).

| # | Step | Where |
|---|---|---|
| 1 | Name it in the vocabulary | `METRIC_NAMES` in `fabricgym/_domain/telemetry_metrics.py` (public as `fabricgym.telemetry.METRIC_NAMES`), with its one-line meaning. Every NOS maps its counter onto this name, and the export catalog takes every `fabricgym_*` name from it |
| 2 | Subscribe to it | the NOS profile's own builder (SONiC's `build_subscribe_config` in `fabricgym/sonic/telemetry.py`, on COUNTERS_DB OIDs) or the paths in core's `_build_subscribe_config_generic` in `fabricgym/_infrastructure/telemetry/gnmic.py`. For a Get-only kind, `COUNTER_FIELDS` in `telemetry/gnmi-exporter/gnmi_exporter.py` |
| 3 | Rename it | in the NOS's builder: `_SAI_TO_OPENCONFIG_RENAMES` in `fabricgym/sonic/telemetry.py`, for a SONiC SAI counter. Unmapped, it reaches Prometheus under its raw name and never reaches Parquet |
| 4 | Check the export catalog | `GNMIC_METRICS` in `fabricgym/_infrastructure/telemetry/exporter.py` lists every `METRIC_NAMES` entry, so a `fabricgym_*` name needs no entry of its own; another name must be added there. A metric not listed is never written to `timeseries.parquet` |
| 5 | Scope its labels | by name prefix in the same file: `fabricgym_iface_*` keeps neither `priority` nor `queue`, `fabricgym_pfc_*` keeps `priority`, `fabricgym_queue_*` keeps `queue`. A reset-on-read watermark also goes in `WATERMARK_METRICS` |
| 6 | Count it as fresh data | `DATA_SERIES_REGEX` in `fabricgym/_infrastructure/telemetry/verification.py`, only when the metric starts a new name family |
| 7 | Live PromQL, optionally | a rule in `telemetry/prometheus/recording_rules.yml`. Rules never reach Parquet |
| 8 | Read it for a report | a prep in `fabricgym/_reporting/prepare.py` |
| 9 | Publish it as a table | a builder and its columns in `fabricgym/_reporting/tables.py` (`_BUILDERS`, `TABLE_COLUMNS`), which registers it as a `fabricgym.<name>` source; see [Sources Seam](../seams/sources.md) |
| 10 | Test it | `tests/unit/infrastructure/telemetry/test_gnmic*.py` for core's config (`tests/unit/sonic/test_sonic_telemetry.py` and its golden configs for SONiC's), `test_exporter*.py` for the catalog, and the report tests for the prep |

Physical SONiC counters beyond the ones collected today should be probed
on the target image first, with
`scripts/probe_sonic_counters_db_queues.py`; see
[Deferred SONiC counter coverage](design/telemetry.md#deferred-sonic-counter-coverage).
