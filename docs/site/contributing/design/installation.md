---
nav-order: 4
---
# Workspace and Installation

What a `pip install fabricgym` leaves on disk, and how every command finds
it. An installation is a **bootstrap directory** (`.fabricgym`, tracking
and state) and the **workspace** it points to (settings, the fabric
library, results, the telemetry project). `fabricgym setup` creates both;
every later command finds them, checks versions, and refreshes the shipped
files by hash. Core and every plugin install through the same mechanism.

This page is the why and the internals. For the layout, the commands and
every message, see [Configuration](../../guides/configuration.md); for a
plugin's side, [Setup Components Seam](../../seams/setup.md).

## Principles {#principles}

Every file a command touches is one of four kinds. The kind decides who may
write it and where it lives.

| Kind | Examples | Owner |
|---|---|---|
| **Shipped** | profiles, platforms, config templates, schemas, example specs, default settings, a plugin's recipes | the package, or a plugin |
| **Authored** | fabric specs, sites, credentials, inventories, settings overrides | the user |
| **Generated** | bound and deployed topologies, impairment ledgers, results, reports, experiment records, state files | FabricGym, for the user |
| **Repository only** | tests, docs, scripts | contributors |

Site-packages is read-only and not where a user looks, so a wheel cannot
hold the first three. Three things follow:

1. **Something has to be created.** The fabric resolver reads a directory
   tree, and a lab author edits those files, so the shipped files must
   exist as files.
2. **Writes need a named place.** The current directory is the wrong
   default: `cd ~/Downloads && fabricgym run` would put a results tree
   there.
3. **A command must find that place from anywhere**, without being told
   each time.

## The Model {#model}

**Seam:** discovery inputs (a flag, an environment variable, the current
directory, the home directory) in; an `Installation` (bootstrap directory,
workspace, the rule that found it, the tracking record) out.

- **The bootstrap directory** is a directory named `.fabricgym`. It holds
  the tracking file `fabricgym.yaml`, the lock files, and state: `logs/`,
  `tmp/`, `last-deployed.yaml`, port-forward process files, and each
  plugin's `plugins/<name>/`.
- **The workspace** mirrors the repository's layout: `config/`, `fabric/`,
  `results/`, `telemetry/`. Its `fabric/` is the fabric library, so the
  resolver's rules are the same in a clone and in an installed workspace.
- **Portable** and **system** describe only where the bootstrap directory
  is found: `./.fabricgym` or `~/.fabricgym`. Both hold the same tracking
  file, and the workspace is whatever its `workspace:` pointer says.

The tracking file is a Pydantic model, `InstallRecord` in `record.py`:
the pointer, core's version, and a `PluginRecord` per plugin (`version`,
`editable`, `fingerprint`, `initialized`, `pending`, `note`, `files`). A
plugin's file hashes sit under its own record, so a refresh of core never
deletes the files of a plugin that failed to load.

### Where the Logic Lives {#library}

**Seam:** the CLI parses arguments, prompts and prints; `fabricgym.installation`
does everything else, so an embedding program can do all that `fabricgym
setup` does.

| Module in `fabricgym/_config/installation/` | Owns |
|---|---|
| `locate.py` | discovery, and the rule for a bootstrap value |
| `record.py` | the tracking file, and encoding the workspace pointer |
| `payload.py` | which files ship (`SHIPPED`), where they come from, hashes |
| `refresh.py` | the per-file hash rules |
| `versions.py` | the version verdicts and the run pin |
| `reconcile.py` | planning and applying install and refresh across components |
| `components.py` | the `fabricgym.setup` component model and its hooks |
| `locks.py` | the four `flock` files |
| `wizard.py`, `profile.py` | the setup questions as data; the shell profile block |
| `notices.py` | `NOTICE` events and sinks |
| `api.py` | `open`, `current`, `setup`, `refresh`, `verify`, `ensure_initialized`, `results_root` |

- `open()` finds the installation, applies the version rules and refreshes.
  `current()` is the same discovery without the refresh, cached per
  process; every reader of the workspace calls `current()`.
- The cache key is (`FABRICGYM_BOOTSTRAP_DIR`, working directory, home
  directory), so a process that changes one sees the installation that now
  applies. It is not synchronized between threads and does not notice the
  tracking file changing under it; the refresh happens at start.
- A library function that needs an installation raises
  `NoInstallationError`. A function handed every location it needs
  (`trials.run(settings=, ledger_dir=)`, `ResultManager(results_root=)`,
  `FABRICGYM_RESULTS_ROOT`) never looks for one.

## Discovery {#discovery}

The order and the messages are in the guide's
[How a command finds the installation](../../guides/configuration.md#discovery).
What the code adds:

- A flag or variable that names no installation raises, naming that path.
  It never falls through to the later rules.
- The global `--bootstrap-dir` sets `FABRICGYM_BOOTSTRAP_DIR` in the
  process, so the flag and the variable are one rule and child processes
  inherit it.
- Paths are compared as spelled: normalised, symlinks not resolved. Run
  from `~`, `./.fabricgym` is the system install and reports `home`.
- **`--help` needs no installation, on any command.** The top-level
  callback opens the installation before the subcommand parses, and Click
  hands that callback none of the subcommand's arguments. So
  `fabricgym/_cli/main.py` reads `sys.argv[1:]`, and any `-h` or `--help`
  before a `--` skips the check. A program that calls the app in-process
  with its own argument list is judged by the process's `sys.argv`, not
  that list; tests set `sys.argv` to the command line they model. To
  reverse: a group subclass overriding `parse_args`, which is
  Typer-internal.

## Setup {#setup}

**Seam:** a workspace path, a bootstrap value and answers in; a
`SetupReport` out. `fabricgym setup` only asks the questions and prints the
report. Options and prompts are in [Setting up](../../guides/configuration.md#setup)
and the [`setup`](../../cli/setup.md) reference.

- `setup` never overwrites a file that exists. On an installation it finds,
  it keeps it and forces a refresh of every component.
- Order: tracking file, each component's shipped files and `install` (core
  first), the results directories and scaffold files, then each plugin's
  `initialize` that has not run.
- `fabricgym.local.yaml` is written from the answers that differ from each
  question's default, so a setting is not pinned to a value that merely
  equals the default. A rerun writes each answer that differs from the
  file; `--non-interactive` gives no answers, so it never changes the file.
- Bad answers are refused before anything is written.
- Questions are data (`Question`), with `depends_on` for one that only
  applies after an earlier answer (the SSH user, once a host is named).
- `setup` holds the install lock exclusively, through plugin `initialize`.
  A run in progress refuses it.
- The telemetry project ships piece by piece, not as one directory. Runs
  write `telemetry/gnmic.yaml` (device credentials) and
  `telemetry/prometheus/scrape.d/` into it, and in a clone the workspace
  is the repository, so a whole-directory entry would package them. The
  wheel's `force-include` list in `pyproject.toml` mirrors `SHIPPED`.
- `PACKAGED_ASSETS` is empty: core ships no host-side scripts in the wheel.

## Versions and Refresh {#versions}

**Seam:** the recorded version and fingerprint and the running ones in; one
of four verdicts out.

`judge()` in `versions.py` compares the two for one component:

| Running against recorded | Wheel | Editable install |
|---|---|---|
| Newer | `refresh` | `refresh` |
| Same | `same` | `refresh` when the payload fingerprint differs, else `same` |
| Older | `refuse` (`InstallationTooOldError`) | `warn`, on every invocation |

Every invocation runs it for core and each plugin: a file read and a
metadata lookup. With nothing to do it takes no lock and writes nothing.

The refresh rules, per shipped path (`refresh.py`), first match wins:

| Workspace file | Result |
|---|---|
| Is the payload source itself (a clone; not the NOS packages' files, below) | not copied, hashed or recorded |
| A `.local.` file that is not an `*.example` | never written or removed |
| Missing | added, unless a lab dir holds the same `fabric/<kind>/<name>.yaml`: skipped, reported |
| Content equals the shipped content | up to date; the shipped hash is recorded |
| Not recorded, content differs | a collision: skipped, reported |
| Hash equals the recorded hash | replaced with the shipped version |
| Otherwise | the user's: left alone, shipped version written beside it as `<name>.shipped` |
| Recorded, no longer shipped | removed if unmodified, else left and reported |

- The lab collision check is the resolver's own rule: the same kind and
  name directly under `fabric/<kind>/`, not a search at any depth.
- A stale `<name>.shipped` is deleted only when its content equals the old
  or new shipped version, so one the user edited stays.
- The resolver ignores `.shipped` files: it reads only `.yaml` and exact
  template suffixes.
- Writes go to a temporary file and are renamed over the target.
- Inside another command (`strict=False`), a workspace that cannot be
  written emits a `refresh-failed` notice and the command continues.
- A version change does not re-run a plugin's `initialize`, which can take
  minutes. The plugin's `check` reports a stale environment instead.

Locks, all `flock`, dropped by the kernel when the process dies. When more
than one is taken the order is install, initialize, record.

| File | Held | By |
|---|---|---|
| `<bootstrap>/lock` | exclusive | a refresh, `setup` |
| `<bootstrap>/lock` | shared | a run, for its duration |
| `<bootstrap>/run.lock` | exclusive | the process that starts a run; holds the run's id |
| `<bootstrap>/record.lock` | exclusive, briefly | every re-read and write of the tracking file |
| `<bootstrap>/plugins/<name>/initialize.lock` | exclusive | one plugin's `initialize` |

- `initialize` has its own lock, not the install lock: it changes no
  shipped file, and a plugin's first use can be inside a run, which holds
  the install lock shared. Concurrent first uses run the step once.
- The exclusive install lock is polled (every 50 ms), not blocked on: a
  concurrent refresh is short and is waited for, a run is not.

### Developing in a Clone {#clone}

In a clone the payload is the source the wheel is built from, and the
refresh must never undo a developer's edit.

- `payload_source()` answers where the payload comes from: package data
  under `fabricgym/_payload` when present, else the working tree.
- **A workspace that is the clone:** each file is its own shipped version,
  so nothing is copied, hashed or refreshed. The exception is the files
  core's NOS packages ship (`fabricgym/<nos>/data/`): their workspace paths
  (`fabric/profiles/`, `fabric/configs/`) are not where the clone keeps
  them, so they are copied there, git-ignored, and recorded under the hash
  rules like any installed workspace's.
- **A workspace that is not the clone** (a system install on the clone's
  editable package): the hash rules apply unchanged.
- A version does not change on every commit, so an editable install also
  compares a fingerprint, a hash of every payload file's name and hash,
  recorded beside the version. A wheel's payload is fixed by its version.
- An editable component older than recorded is never forced: copying its
  payload or recording its version would hide the warning and revert newer
  files.
- `bin/fabricgym` exports `FABRICGYM_BOOTSTRAP_DIR=<clone>/.fabricgym` when
  the clone is an installation and the variable is unset. `just setup` runs
  `setup --portable --non-interactive --quiet`; the post-checkout hook runs
  it, so it must never prompt.

## Upgrading While a Run Is in Progress {#upgrade-during-run}

A run that spans processes must not change versions halfway. `pip` and `uv`
do not consult FabricGym's locks, so the change is detected, not prevented.

- `held_for_run()` (`api.py`) takes the run lock with the run's id, then
  the install lock shared, and sets `FABRICGYM_PINNED_VERSION` and
  `FABRICGYM_BOOTSTRAP_DIR` for every process the run starts.
- The pin is the version of the code the process loaded. A child compares
  it with the installed metadata, as strings: normalising could hide a
  real change. On a mismatch its step fails, naming both versions.
- The starting process keeps the code it loaded, so the step in progress
  finishes; only the next process notices. An experiment resumes from the
  runs in the results store, so running it again continues it.
- A process that carries the pin is part of that run: it takes neither
  lock and never refreshes.
- A second top-level run retries the run lock for 200 ms before it is
  refused. `RunLock.holder()` probes by briefly taking the lock, and must
  not cause a false refusal.
- A refresh that finds a run holding the lock emits `refresh deferred, run
  <id> in progress` and does nothing.
- `fabricgym experiment run` holds the lock under the experiment's name;
  `fabricgym run` under its run id.

## Plugin Components {#plugins}

A plugin publishes one `SetupComponent` in the `fabricgym.setup` entry-point
group. The hooks and their order are in
[What core calls, and when](../../seams/setup.md#what-core-calls).

- Core's component is built in (`core_component()`), always first; an entry
  point naming `fabricgym` is ignored. Plugins follow, sorted by name.
- A broken entry point is skipped with a warning and a notice.
- **Installed later or upgraded:** the next invocation finds a component
  missing from the record, or newer than recorded, and runs its payload
  copy and `install`.
- **An install that fails** is recorded `pending` with the failure as
  `note`, announced, and retried on the next invocation. Its `initialized`
  flag carries over.
- **An `initialize` that fails during `setup`** does not stop the others.
  `setup` raises `PluginInitializeFailed` with the report at the end. The
  CLI prints one line per failed plugin, at most 160 characters, and
  writes the full errors to `<bootstrap>/logs/setup-initialize.log` when
  any was longer.
- **A decline** (`InitializeDeclined`) records its reason as the note and
  gets no repeating notice.
- The library never prints. `emit()` logs `installation_notice` and calls
  each sink; a sink that raises is logged and skipped.

## The Installation Description {#description}

`fabricgym-schema.json`, at the workspace root, tells tools where things
are. Its format is in
[Installation Description](../../reference/installation-description.md).

- It is a payload file, refreshed by hash; nothing writes it at run time.
- It is generated: `scripts/generate_schemas.py` writes it from
  `describe()` in `fabricgym/_cli/_installation_description.py`; `just
  schema-check` fails when the committed file is stale.
- `describe()` lives in the CLI layer because it describes CLI commands,
  and the foundation layer (`fabricgym._config`) may not import the fabric
  layout.
- It lists only git-tracked files (`shipped_files(tracked_only=True)`), so
  the committed file is the same on every checkout.
- References name fields by path (`roles/*/profile`), so nested fields are
  addressable. A site's logins are listed by `LOGIN_PATHS`
  (`fabricgym/_domain/fabric/site_logins.py`), which the description turns
  into `entry_of` references.

## Invariants {#invariants}

- Nothing guesses a location from the working directory or the git top
  level.
- Only the current directory and `~` are searched; never an ancestor.
- A directory is an installation only when its `fabricgym.yaml` has a
  `workspace:` entry.
- The bootstrap directory holds no settings.
- A `.local.` file is never written by the refresh, and never ships.
- A file the user changed is never overwritten or removed.
- No hook can prompt: `SetupContext` has no way to.
- A notice precedes any installation work done inside another command.
- A process carrying `FABRICGYM_PINNED_VERSION` never refreshes.

## Decisions {#decisions}

### D1. Setup copies the shipped tree into the workspace {#d1}

The workspace's `fabric/` is the library, so the resolver needs no second
path and a lab author edits real files.
- Rejected: reading the library read-only from the package. It needs a
  rule for where writes go, and a copied example beside a shipped one
  collides under the uniqueness rule.
- Cost: upgrades do not reach the copies; the refresh exists for that.
- Reverse: read the shipped tree from the package and stop copying; the
  resolver is the only place that knows where the library is.

### D2. Discovery is flag or variable, the current directory, `~`, else an exception {#d2}

- Rejected: falling back to the working directory for writes (silently
  the wrong place); creating a default installation on first use (files
  where nobody chose); walking up to ancestors (a stray `.fabricgym`
  captures another installation's command).
- Reverse: drop a rule; each is independent.

### D3. `.fabricgym/` is the marker; `workspace:` in its `fabricgym.yaml` makes it an installation {#d3}

- Older versions left a `~/.fabricgym/` of state files, which must read as
  "not set up".
- It stays a directory, not a single file: it also holds the locks and
  state.

### D4. A bootstrap value names `.fabricgym`, or the directory to create it in {#d4}

One rule (`bootstrap_dir_from()`) for the wizard's answer, both
`--bootstrap-dir` options, the variable and `setup(bootstrap_dir=)`. So
tracking and state always live in a directory named `.fabricgym`.
- Reverse: a value always names the bootstrap directory itself.

### D5. The workspace is never derived from the bootstrap directory {#d5}

`--dir` defaults to the recorded workspace, else `~/fabricgym`, whatever
`--bootstrap-dir` says, as the wizard asks the two independently.
`--portable` spells `--bootstrap-dir . --dir .`.
- Rejected: a named bootstrap directory puts the workspace beside it.
- Reverse: restore that rule in `setup_locations()` and `_target()`.

### D6. A pointer at or below the bootstrap directory's parent is stored relative {#d6}

Copying or moving a portable install keeps it working. `~/.fabricgym`
always stores an absolute path, even for a workspace below `~`.
- Reverse: absolute everywhere; a copied portable install is then edited.

### D7. `setup` creates the installation; there is no new verb {#d7}

- Rejected: `install` reads as `pip install`; `init` collides with
  `fabric init`.

### D8. Tracking in the bootstrap directory; settings in the workspace, overrides in `.local` {#d8}

A clone and an installed workspace read the same two files. `.local` is
kept for every override file, even with no checked-in default, for one
rule with no exceptions. The lab-dirs file is `config/labs.yaml`: it is
configuration, and has no shipped default, so no `.local` twin.
- Rejected: defaults read from the package, which gives a clone and an
  installation different layouts.
- Reverse (lab-dirs only): keep `fabric/fabric.local.yaml`.

### D9. An older wheel is refused; an older editable install warns {#d9}

Older code cannot know what a newer version wrote. Switching a clone to an
older branch is routine and must not block, so it warns on every
invocation, which makes odd behaviour traceable.
- Rejected: letting an older wheel run against newer files.

### D10. The refresh runs on any invocation, with no questions, including from the API {#d10}

It only replaces files whose hash shows they are untouched, holds a lock,
and reports what it did. The first `installation.open()` after an upgrade
writes in the workspace; the embedding program owns that location.
- Rejected: requiring `setup` after every upgrade, which leaves a stale
  workspace until someone remembers.
- Reverse: refuse with "run `fabricgym setup`" instead; one branch.

### D11. `results.base_dir` and `FABRICGYM_RESULTS_ROOT` both name the results root {#d11}

The root holds `runs/`, `reports/`, `experiments/`, `aggregations/` and
`protected_runs.json`. An explicit `results_root=` is the root too. No
parameter named `base_dir` means the runs directory, and no code reaches
above the directory it was given.
- Rejected: both name the runs directory (the variable's name says root);
  the variable names the root and the setting the runs directory (two
  meanings); dropping the setting.
- Reverse: a `runs_dir=` parameter plus a separate, required
  `results_root=`.

### D12. One mechanism for every component; the payload ships in the wheel {#d12}

One copy, hash and refresh path to test. A file that leaves the payload is
removed when unmodified, so trimming it needs no special handling.
- Rejected: downloading the payload at `setup`. It ties `setup` to the
  network and to a source serving exactly the installed version, which the
  hash refresh depends on.
- Reverse: a download step behind the same `SHIPPED` list.

### D13. A plugin's install asks no questions; the heavy step is a separate `initialize` {#d13}

The automatic install runs inside another command, which may be a child
process, a script or a pipe. What cannot be defaulted (a licence server, a
credential) is configuration: the plugin's own preflight reports it.
`install` must be quick; `initialize` runs at first use or from `setup`,
after a notice. See [No questions asked](../../seams/setup.md#no-questions).
- Rejected: an interactive-only install left pending behind a standing
  notice. The plugin is unusable until someone runs `setup`.

### D14. Embedding without an installation passes locations explicitly {#d14}

`trials.run(settings=, ledger_dir=)`; with neither and no installation the
call raises.
- Rejected: package-default settings and a guessed ledger location, which
  hide a missing installation.

### D15. A run pins its version and detects an upgrade {#d15}

See [above](#upgrade-during-run). A failed step and a re-run that
continues fit how experiments already resume.
- Rejected: making the upgrade fail, which FabricGym cannot do.

### D16. A bootstrap directory outside `~` warns, and offers a profile block {#d16}

The block goes between two marker comments, is replaced in place and never
duplicated, and is written only on a yes or `--add-to-profile`. An
assignment of the variable outside the block is left alone. zsh gets
`~/.zshenv`; bash the first of `~/.bash_profile`, `~/.bash_login`,
`~/.profile` that exists; any other shell is print-only.
- A clone's own `.fabricgym` gets neither: `bin/fabricgym` sets the
  variable, and a profile block would point every `fabricgym` on the
  machine at the clone.

## Non-Goals and Limitations {#non-goals}

- **Shared installations.** A bootstrap directory is one user's.
- **Windows.** Paths, `flock` and the shell wrapper assume POSIX.
- **Moving a workspace by command.** `setup` refuses a `--dir` that
  differs from the recorded one. Move the directory and edit `workspace:`
  by hand.
- **Uninstalling.** Remove the workspace and the bootstrap directory. A
  removed plugin's files stay.
- **Merging edits into an upgraded shipped file.** The new version is
  written beside the changed file.
- **Shell completion uses Typer's private `completion_init()`**
  (`fabricgym/_cli/_completion.py`), because the app is built with
  `add_completion=False`. The `typer` range in `pyproject.toml` bounds it.

## Several Installations on One Host {#shared-host}

Each installation has its own bootstrap directory and workspace, but a run
also touches resources that are one per machine or per user. Containerlab
labs, the managed gNMI collector and the telemetry Compose project carry the
installation's identity (see [lab ownership](#lab-ownership) and
[the collector and the stack](#telemetry-ownership)); for the rest, FabricGym
assumes that what it finds by a fixed name or port is its own.

| Resource | Why it is shared |
|---|---|
| Telemetry Compose project | per installation, `fabricgym-<id8>`, but its Prometheus port is fixed, so one stack runs per host; a start refuses another installation's ([below](#telemetry-ownership)) |
| Prometheus host port | fixed at 9090 in the Compose file; the other services' ports are settings |
| Managed gNMI collector | per installation, `fabricgym-gnmic-<id8>`, but on fixed host port 9116, so one runs per host; a start refuses another installation's running collector ([below](#telemetry-ownership)) |
| Netdev reader | per installation, `fabricgym-netdev-<id8>`, on the telemetry stack's Compose network with no published port, so each installation's reader coexists; removed by `telemetry stop` and `cleanup telemetry` only when its `fabricgym.bootstrap` label is this installation's ([below](#telemetry-ownership)) |
| Containerlab labs | containers are named from the fabric's name, so two users deploying one shipped example ask for the same names, and the second deploy collides. `fabric cleanup` with no `--topology` removes only this installation's labs ([below](#lab-ownership)) |
| Run-id counter | `runs/.id_counter` is read and written without a lock; it matters when two installations share a results root |
| Files in `~` | completion scripts and the profile block: one `fabricgym` command per user |

Per run and safe: the OTLP collector container (`fabricgym-otelcol-<run>-…`)
and the locks in the bootstrap directory, which serialize one installation
only.

### Installation identity and lab ownership {#lab-ownership}

An installation's identity is its resolved bootstrap directory, with a short
form `<id8>`, the first 8 hex digits of its SHA-256
(`fabricgym/_config/installation/identity.py`). It needs no field in
`fabricgym.yaml`, and no two installations share one. What an installation
creates outside its own files carries the labels `fabricgym.bootstrap` (the
resolved path), `fabricgym.user` (the login name) and
`fabricgym.installation` (`<id8>`), plus `fabricgym.component` and
`fabricgym.run` where they apply. Deploy writes the first three into the
rendered topology's `topology.defaults.labels`, which containerlab copies
onto every node container. They are not in the bound, so its content hash
does not move.

A containerlab container is **this installation's** when either holds:

1. its `fabricgym.bootstrap` label is this installation's resolved bootstrap
   directory, or
2. it has no `fabricgym.bootstrap` label, and containerlab's own
   `clab-topo-file` label, the absolute host path of the topology file, lies
   under this installation's `<bootstrap>/tmp/`, where deploy writes every
   rendered file. This covers labs deployed before the labels existed, with
   no migration. The clab tier checks on every run that containerlab writes
   that label with the host path.

Ownership is decided per lab (containerlab's `containerlab` label), not per
container: a lab whose containers disagree is not ours. `fabric cleanup`
without `--topology` destroys each owned lab with
`containerlab destroy -t <its clab-topo-file>` (or, when that file is gone,
`docker rm -f` on that lab's containers, and says so) and marks every
deployed file that records that topology file destroyed, with
`destroyed_by: cleanup_command`. It lists every other lab with its name and
owner user, never the owner's bootstrap path. For a lab that is probably
FabricGym's and probably this user's (another or a removed installation of
theirs), it prints the `containerlab destroy -t <file>` line and does not run
it. There is no flag that removes a lab that is not ours, and `--force` does
not override the rule. `--plan` builds the same plan from `docker ps` and
`docker inspect` alone and prints it as JSON; executing the plan runs exactly
its steps.

Destroying one recorded lab, with `fabric cleanup --topology`,
`run --destroy` or the smoke test's teardown, starts with a `verify-owner` step.
`containerlab destroy -t` selects containers by the lab name in the file,
and that name is the fabric's, so an old deployed file could otherwise
destroy a same-named lab that someone else deployed after this one died. If
the lab's running containers fail the rule above, the destroy refuses,
naming their owner user, removes nothing and leaves the deployed file as it
is. `--force`, which concerns a recorded hostname mismatch on physical
nodes, does not override it. A lab with no running containers passes, and
the file is marked destroyed as before. `--plan` with `--topology` lists the
step first.

Rejected: removing only the labs the deployed files name (it misses labs
whose record was overwritten, such as a run's `last-deployed.yaml`, and a
shared lab dir holds other users' files anyway), and per-installation lab
names (deferred: every container name would change).

### The gNMI collector and the telemetry stack {#telemetry-ownership}

Both hold fixed host ports, so a host has one slot for each, whoever fills
it. Before these rules a start removed any container named
`fabricgym-gnmic` (another user's collector, or an attached stack's, which
has the same default name), and every workspace's stack was Compose project
`telemetry`, so `telemetry stop` from one workspace stopped another's.

**The managed collector** (`_infrastructure/telemetry/managed_collector.py`)
is `fabricgym-gnmic-<id8>`, labelled with the three identity labels,
`fabricgym.component=gnmi-collector` and, when a run starts it,
`fabricgym.run=<the run's in-progress marker>`. A start, and a session's
refresh, looks at every container labelled as a gNMI collector plus any
named `fabricgym-gnmic`:

| Candidate | What the start does |
|---|---|
| this installation's label, or `fabricgym-gnmic` with this workspace's `telemetry/gnmic.yaml` as a bind-mount source (a collector from before the labels) | removes it, then starts its own |
| another installation's, whose run marker is gone or names a dead process | removes it and logs the owner user. Only a definite missing file counts as gone: a marker this user may not read counts as alive, the OTel collector's rule (`run_marker_is_stale`) |
| any other running collector, an attached stack's included | refuses with `TelemetryError`, naming the container and its owner user (or "not started by this installation"), and removes nothing |
| any other exited collector | leaves it: it holds neither the port nor the name |

A managed run stops its own collector however it ends (success, failure,
the pre-flight errors and Ctrl-C), from the orchestrator's `finally`, so its
gNMI subscriptions never outlive the run; Prometheus gets no new post-run
samples. A managed `TelemetrySession` stops it on close, `telemetry verify`
when the check ends, and `cleanup telemetry` (so `cleanup all`) removes it.
Attached mode is unchanged: the operator's named collector is stopped only
by its session's `gated` teardown, never by the orchestrator.

**The netdev reader** (`_infrastructure/telemetry/netdev_source.py`) is
`fabricgym-netdev-<id8>`, labelled with the identity labels and
`fabricgym.component=netdev-reader`. It holds no host port, so it needs no
slot: it joins the stack's Compose network and Prometheus scrapes it by
name. A start removes this installation's reader first. The orchestrator
removes it in its `finally`, a managed `TelemetrySession` on close,
`telemetry verify` when the check ends, and `telemetry stop` and `cleanup
telemetry` remove it too, only when the `fabricgym.bootstrap` label is
this installation's; another installation's is left alone.

**The Compose project** (`_infrastructure/telemetry/docker_manager.py`) is
`fabricgym-<id8>`, passed with `-p` on every call, and the compose file
labels every service with the identity labels, which `up` fills in from the
environment. A stack started before the change still runs as `telemetry`. It
is this installation's when Compose's `com.docker.compose.project.working_dir`
label is this project directory: it is used under that name until its first
`down`, and every later start uses the new one. A start (`ensure_running`,
`telemetry start`) refuses while another installation's stack, or a
`telemetry` project from another directory, is running, naming the owner
user or "another workspace". The attached stack is its operator's project,
`attached`, and FabricGym never stops it.

Deferred: a per-installation collector port and Prometheus port, which would
let two installations collect at once. They need the generated scrape job
and the Prometheus port to follow the installation, and are not worth it
while nearly every host has one installation.

## Key Files and Tests {#files}

| Path | What |
|---|---|
| `fabricgym/installation.py` | the public namespace |
| `fabricgym/_config/installation/` | the library ([table above](#library)) |
| `fabricgym/_cli/setup.py`, `fabricgym/_cli/main.py` | the wrapper and the startup check |
| `bin/fabricgym`, `justfile` (`setup`, `init`) | the clone's entry points |
| `tests/unit/installation/` | the library's unit tests; `test_description.py` pins the description to the code |
| `tests/unit/cli/test_startup_check.py` | discovery from the CLI, and the commands that need no installation |
| `tests/install/` | installs the built wheel into an empty container; see [Testing](../testing.md) |

The install tier takes its expected prompts and messages from
[Configuration](../../guides/configuration.md) and finds two sections by
their heading lines (`tests/install/_checks.py`), so user-facing setup text
changes in the guide first, and those headings keep their text and ids.
