---
title: Installation Description
---
# Installation Description

`fabricgym-schema.json`, at the root of every workspace, describes the
installation for tools: where each configuration file lives, which schema
it is edited against, which kinds of file a lab holds, and which command
makes or removes each one.

`fabricgym setup` writes it, and the refresh that runs on later commands
keeps it current, like every other file setup ships.

The file is for tools, not for editing by hand. A tool that shows or
edits FabricGym's files, such as an editor or a viewer, reads this file
instead of building in FabricGym's layout. When a later FabricGym moves
a file or adds a kind, the description changes with it and the tool
follows.

FabricGym generates the file from the same constants and models its own
commands use, and its tests check each claim the file makes against
that code: each path pattern classifies the paths the commands write,
each schema file exists, and each command exists with the options it
lists.

## Format 2 {#format}

`format` is `2`. A tool that reads format 2 refuses any other number.
A change to the shape below is a new format; adding values (a new kind,
a new installation file) is not.

The file is one JSON object:

::: defs
`format`
: The format number, `2`.

`fabricgym_version`
: The FabricGym version that wrote the file.

`part_pattern`
: A regular expression every name part matches: a fabric name, a site
  name, a credentials label. A part holds no `/`, `@` or `.`, and does not
  start with `-`, so it can never be read as a command-line option.

`resolution`
: `{"unique_across": ["lab", "workspace"]}`: a label is looked up in the
  workspace's `fabric/` and in every lab, and a label found in more than
  one is an error. "Lab" here means every lab in `labs.yaml`, as core
  resolves today; `--lab-dir` does not narrow the search.

`lab_dir`
: `fabric_subdir` is the directory a lab root holds (`fabric`), and
  `create` lists the directories inside it that a new lab starts with.

`installation_files`
: The files under the workspace's `config/` a tool may show, each with an
  `id`, its `path` relative to the workspace and its `schema`. The lab list, `config/labs.yaml`,
  also carries `lab_list`: the key that holds the entries (`lab_dirs`),
  that a relative entry resolves against the workspace, that `~` expands,
  that each root must hold `fabric/`, and that nesting and duplicate
  entries are refused.

`kinds`
: One entry per kind of file in a lab's `fabric/` tree, described below.

`exit_codes`
: Exit codes that mean the same for every command. `plugin_namespace_changed`
  (`4`): a plugin package declares a different namespace from the one
  FabricGym recorded, and nothing ran, or the plugin namespace record is
  unreadable (the message names the file). The error text names the package
  and the `fabricgym plugins accept <package>` command a person runs in a
  terminal.

`lab_commands`
: Commands a tool runs against a lab that belong to no file kind, by name,
  each an `argv` (with `{lab}` for the lab root) and an `effect`. `choices`
  (`fabricgym lab choices --lab-dir <lab> --json`) prints the current values
  of every `choices` source: a `sources` object keyed by source name (each a
  list of `{value, description, origin}`, sorted by value, where `origin` is
  `shipped`, `lab`, `workspace` or `plugin:<distribution>`; a `shapes` row, a
  lab type, also carries `platform`, `endpoints`, `words`, `scaffold`,
  `title`, `blurb`, `recommended`, `featured` and `rank` (the rows come
  sorted by `rank`), `creates` (the file kinds `init` writes: `spec`, or
  `spec` and `site`), `fill_in` (plain phrases for what the user supplies
  afterwards), `first_tests` (each fitting workload with the phrases of the
  site settings it needs) and `workloads`, the installed workloads that fit
  the type by the rule `status` uses, possibly none) and the entry names of each credential store under
  `entries.credentials`, never their values. A shape's `platform` and
  `endpoints` fill the site scaffold's `{where}` and `{endpoints}`
  placeholders, which is what its `scaffold` holds. It resolves the sources
  when it runs, so a plugin installed after setup appears.
  `status` (`fabricgym lab status --lab-dir <lab> --json`) prints where the lab
  stands, and writes nothing: `{format: 2, lab_dir, pipelines, edges,
  unpaired, warnings, no_lab_type, init_blockers}`. `no_lab_type` is
  `{reason}` for a lab with no spec of its own and no pipeline, else `null`;
  `init_blockers` is the lines `init` would refuse with now (empty when it
  may run); each `unpaired` entry may carry a `why`. Each pipeline (a fabric/site pair) has its `lab_type` (a
  `shapes` value) and `lab_type_title`, its `platform`
  (the site's `where`) and `endpoint` kind (a chassis kind, `nic-host` or
  `linux-host`), its `bound` and `deployed` files, its `needs` (each `{kind, path, state, reason, field, scaffold}`, where
  `state` is `present`, `missing` or `broken`, `path` is relative to `fabric/`
  and `scaffold` is the argv that creates a missing file), its `steps` in order
  (`shape`, `first-test`, `details`, `discover`, `build`, `deploy`, `smoke`,
  each `done`, `next`, `blocked` with `blocked_by`, or `not-needed`, a
  `does` sentence for a needed step, an
  `action` naming a description command: `scaffold`, `producer` or `smoke`,
  and for an open step the `reason` it is not done, such as `fabric
  build-status`'s reason) and its `first_test`: the workloads that fit its
  shape, each with its plugin, whether it declared the endpoints it drives
  (`declared_drives`; a workload that declares none fits Linux hosts, and one that
  declares `Drive(TRAFFIC_GENERATOR)` fits any chassis lab whose chassis kind is an
  installed emulator NOS), whether
  it is ready, what it still has `missing` (each a need: a site setting, or,
  as `{kind: "workload", field: "options/<name>"}`, a `run` option the
  workload requires and its smoke preset does not supply), and, when ready,
  the `smoke_argv` of its smoke run. That argv names the topology by the
  path of a file, not a label: the pipeline's deployed file, else on a
  platform whose run deploys a bound file itself (containerlab) its bound
  file. Its `smoke` is the newest run tagged `smoke=true` on that file, or
  `null`: `{run_id, result_id, workload, completed, traffic, reason,
  current_deploy, when}`, where `completed` means the run finished with no
  validation errors, `traffic` that the workload's traffic check says
  traffic flowed, `reason` the check's reason or what failed,
  `current_deploy` that it ran on the deployed file's current deploy, and
  `when` the run's timestamp. A run belongs to the pipeline by the lab and
  file its manifest records (on containerlab, its bound file or the deployed
  file made from it). `edges` are every reference between
  the lab's files (`{from_path, field, to_path, to_entry, resolved}`),
  `unpaired` the specs and sites in no pipeline, and `warnings` the non-fatal
  problems (a workload plugin that failed to load, a lab file that does not
  parse, a site chassis kind no installed NOS plugin provides), one line each.
  `init` (`fabricgym lab init --type {type} --lab-dir <lab>`) writes the
  spec, and the site when the lab type's `creates` has one, of a lab that has
  no lab type; `{type}` is a `shapes` value. It refuses, writing nothing,
  for a type not on offer, a `--site-name` for a type that writes no site, a
  name that cannot name a spec or site (the spec's is `clos-<type>` and the
  site's the lab directory's unless `--spec-name` or `--site-name` gives one),
  and then for each of `status`'s
  `init_blockers`. It prints `✓ Wrote <path>` for each file it wrote and a
  `Next:` line.
  `remove` (`fabricgym lab remove {path} --lab-dir <lab>`) deletes one spec
  or site file in the lab's own `fabric/` that `status` lists in `unpaired`,
  and prints `✓ Removed <path>`.

`shipped`
: Every file setup ships, as a sorted list of paths relative to the
  workspace. Shipped is a property of a file, not of a kind: a profile of
  your own sits beside the shipped ones in `fabric/profiles/`.
:::

## Kinds {#kinds}

Each entry in `kinds` describes one kind of lab file: `fabric-spec`,
`site`, `site-discovered`, `bound-topology`, `deployed-topology`,
`credentials`, `profile`, `platform`, `config-template`, `binding` and
`physical-inventory`.

::: defs
`kind`
: The kind's stable name.

`origin`
: `authored` for a file a person writes, `generated` for one a command
  writes.

`shared`
: `true` for shared setup: a file a lab may keep in the workspace for every
  lab to use (credentials, profiles, platforms, config templates). `false`
  for a pipeline's own files (specs, sites, bindings, inventories and what
  is built from them), which belong in a lab.

`schema`
: The kind's JSON schema, relative to the workspace, or `null` when the
  kind has none.

`patterns`
: The paths of the kind, relative to `fabric/`, with name parts in
  braces: `specs/{fabric}.yaml`, `bound/{fabric}@{site}.yaml`. A pattern
  may carry `defaults` for a part its path omits: `bound/{fabric}.yaml` is
  the bound file of the `local` site. No path matches two patterns.

`inputs`
: The kinds a generated file is made from, and how each is found: `by`
  `parts` pairs files that share name parts, and `by` `hash` pairs them by
  a field (a deployed file's `bound_source_hash` equals the content hash
  of the bound file it came from). An input may be `optional`.

`references`
: The fields that name another file by label, as a list of
  `{"path", "kind"}`, so a tool can show the credentials file with the
  files that use it. `path` is slash-separated, with `*` for any key or
  list index: a fabric spec names profiles at `defaults/profile`,
  `roles/*/profile` and `nodes/*/profile`. An optional `entry_of` names
  the field whose file holds the value: `{"path":
  "inventory/chassis/credentials", "kind": "credentials", "entry_of":
  "credentials"}` is a login inside the credentials file the site's
  `credentials` names.

`choices`
: Where a tool gets the values a field takes, as a list of `{"path",
  "source"}` (same path syntax). Every reference has a choice: `files:<kind>`
  lists the labels of that kind's files, and `entries:credentials` lists
  the logins in the credentials file an `entry_of` reference points to.
  A platform reference takes `platforms` instead. The other sources are
  listed under [Choice Sources](#choice-sources). A field with a fixed set
  of values has no choice: its schema's `enum` lists them.

`producer`, `scaffold`, `teardown`
: Commands: `producer` makes a generated file, `scaffold` starts an
  authored one, and `teardown` removes what a deployed file stands for.
  Each is described below.

`forget`
: For the deployed kind, a command that marks a deployed file destroyed
  and touches nothing else, for a deploy `teardown` cannot remove (an
  unreachable switch, a broken Docker). Its `plan` prints, in the
  teardown plan's shape with `forget: true`, the teardown steps that are
  then left undone, or an empty list and `plan_error` when the teardown
  cannot be planned. A tool confirms before running it; optional.

`preview`
: A command that prints what `producer` would write, without writing it
  (for the bound kind, `fabric build ... --print`). Same placeholders and
  `effect` rules as `producer`; optional.

`staleness`
: How an out-of-date generated file is detected: with a command
  (`argv`, run once for the whole lab when `batch` is true), or `by`
  `hash` when a field no longer matches its input's content hash.

`secrets`
: Paths to secret fields, such as `credentials/*/password`, where `*`
  stands for any entry name. A tool masks them. Empty for most kinds.
:::

## Choice Sources {#choice-sources}

What each `choices` source yields, as `lab_commands.choices` prints it:

::: defs
`files:<kind>`
: The labels of that kind's files in the lab and the workspace.

`entries:credentials`
: The entry names of the credential store the `entry_of` field names.

`platforms`
: The platform files' names: the values of a site's `where`.

`nos`
: NOS names and aliases, such as `sonic` or `keysight-aresone`: the
  values of a fabric spec's `nos` fields.

`nos-kinds`
: Device kinds, such as `sonic` or `ixos`: the values of a profile's
  `kind`.

`chassis-kinds`
: The NOS names of the emulator chassis an installed NOS provides.

`credential-methods`
: The kinds of credential entry, such as `password` or `ssh_key`: the
  values of an entry's `method` in a credential store.

`templates`
: The topology templates, by their command-line names.

`workloads`
: The installed workloads, by their command-line names.

`shapes`
: The lab shapes offered for the installed platforms and chassis kinds.
:::

## Commands {#commands}

A command is an `argv`, the arguments that follow `fabricgym`, and an
`effect`: `local` (writes files only), `reads-lab` (connects to lab
equipment without changing it), `changes-lab` or `tears-down`. A tool
runs the list as it is, never through a shell.

Arguments in braces are placeholders. Four need no declaration:
`{fabric}` and `{site}` come from the name parts of the file, or from the
pipeline the command runs for (for example, `discover`'s `{fabric}`);
`{label}` is the
bound label (`{fabric}` for the `local` site, else `{fabric}@{site}`),
and `{lab}` is the lab root. Every other placeholder is declared under
`placeholders`, with where its value comes from: `"from": "field"` reads
a field of an input file, and `"from": "user"` is typed by the user and
must match `pattern`. A list inside `argv` is an optional group, left
out when any placeholder in it has no value.

A command may also carry:

::: defs
`needs_acceptance`
: When the command exits with `exit_code`, it printed a warning a person
  must accept. A tool shows the warning and, if it is accepted, runs the
  command again with `add_argv` appended.

`plan`
: For a teardown, a command that prints what the teardown would do and
  changes nothing; for a forget, what it would leave undone.
:::

## Example {#example}

The `deployed-topology` entry, as FabricGym writes it:

```json
{
  "kind": "deployed-topology",
  "origin": "generated",
  "shared": false,
  "schema": "fabric/schemas/deployed_topology.json",
  "patterns": [
    {"path": "deployed/{fabric}@{site}.yaml"},
    {"path": "deployed/{fabric}.yaml", "defaults": {"site": "local"}}
  ],
  "inputs": [
    {"kind": "bound-topology", "by": "parts"},
    {"kind": "bound-topology", "by": "hash", "field": "bound_source_hash"}
  ],
  "producer": {
    "argv": ["fabric", "deploy", "-t", "{label}", "-o", "{label}", "--lab-dir", "{lab}",
             ["--ssh-host", "{ssh_host}"]],
    "effect": "changes-lab",
    "placeholders": {
      "ssh_host": {"from": "user", "label": "SSH host (platforms deployed to one host)",
                   "pattern": "^[A-Za-z0-9_.@:-]+$", "optional": true}
    },
    "needs_acceptance": {"exit_code": 3, "add_argv": ["--yes"]}
  },
  "staleness": {"by": "hash", "field": "bound_source_hash"},
  "teardown": {
    "argv": ["cleanup", "fabric", "-t", "{label}", "--lab-dir", "{lab}"],
    "effect": "tears-down",
    "plan": ["cleanup", "fabric", "-t", "{label}", "--lab-dir", "{lab}", "--plan"]
  },
  "secrets": []
}
```

The [Configuration and Files](../config/index.md) pages describe the
fields of each file the description points to.
