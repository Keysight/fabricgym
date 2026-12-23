---
nav-order: 9
---
# Configuration

An installation of FabricGym is two directories: a **bootstrap directory**,
`.fabricgym`, which records what was set up, and a **workspace**, the
directory you work in, which holds the settings, the fabric files and the
results. `fabricgym setup` creates both. This page explains what is in each,
how a command finds them from any directory, and where every setting goes.

## The bootstrap directory {#bootstrap}

The bootstrap directory is a directory named `.fabricgym`. It holds one
configuration file, `fabricgym.yaml`, and the state files FabricGym writes
for itself: logs, process ids, and a plugin's working files under
`plugins/`.

That `fabricgym.yaml` is installation tracking and nothing else. It records
where the workspace is, which versions of FabricGym and of each plugin were
set up, and a hash of every shipped file copied into the workspace. Because
it is easy to mistake for a settings file, `setup` writes a comment at the
top that says so:

```yaml {caption="~/.fabricgym/fabricgym.yaml"}
# FabricGym installation tracking. This file records where the workspace is
# and which versions and files were set up. It is the only configuration in
# this directory, and it is for setup and installation tracking only.
# Every other setting goes in <workspace>/config/ (see fabricgym.local.yaml
# there); `fabricgym setup verify` prints the path. Do not put settings here.
workspace: /home/you/fabricgym
fabricgym:
  version: 1.0.0
  editable: false
  fingerprint: null
plugins: {}
files:
  config/fabricgym.yaml: 650b26da04bbda6e03078fea9aee1b71934c67dbb74d82fb0582043edb83f199
  fabric/profiles/sonic-leaf-frr.yaml: 3f9c...
```

The only edit to it that is supported is the `workspace:` line.

## The workspace {#workspace}

The workspace mirrors the repository's own layout. This is what
`fabricgym setup --non-interactive` creates in `~/fabricgym`:

```text
~/fabricgym/
├── config/
│   ├── fabricgym.yaml              shipped defaults of the settings
│   ├── fabricgym.local.yaml        your settings
│   ├── fabricgym.local.yaml.example
│   ├── labs.yaml                   lab_dirs: more fabric/ trees
│   ├── labs.yaml.example
│   ├── port_forward.yaml           shipped defaults
│   └── *.local.*.example           templates for the .local files
├── fabric/
│   ├── profiles/  platforms/  configs/  schemas/  examples/    shipped, copied
│   └── specs/  sites/  bound/ ...                              yours, on first write
├── results/
│   ├── runs/  reports/  experiments/
├── telemetry/                      the Docker Compose project
└── .gitignore
```

`fabric/` plays the role a clone's `./fabric` does: it is the fabric library
that every fabric command searches, and what you author goes beside the
shipped files. Directories for authored and generated files (`specs/`,
`sites/`, `bound/`, `deployed/`, `credentials/`) appear the first time
something is written there. See [Labels and file
layout](../start/concepts.md#labels-and-file-layout).

The shipped files are copies, and FabricGym remembers a hash of each as it
copied it. When you upgrade FabricGym or a plugin, the next command refreshes
the copies you have not touched and prints what it did. A file you changed is
left alone, with the new shipped version written beside it as
`<name>.shipped` to compare against.

The refresh prints one line to standard error, with the number of files it
added, updated and removed:

```text
NOTICE: refreshed the workspace's shipped files: 0 added, 1 updated, 0 removed
```

A file you changed gets a line of its own:

```text
NOTICE: kept your changed config/port_forward.yaml; the shipped version is beside it as port_forward.yaml.shipped
```

## Three files named `fabricgym.yaml` {#three-files}

Three files carry that name or its `.local` variant. They do different jobs
in different places:

| File | What it is | Who writes it |
|---|---|---|
| `<bootstrap dir>/fabricgym.yaml` | installation tracking only | `setup` and the refresh; you edit only `workspace:` |
| `<workspace>/config/fabricgym.yaml` | the shipped defaults of the settings | `setup` and the refresh; do not edit it |
| `<workspace>/config/fabricgym.local.yaml` | your settings, overriding the defaults beside it | the `setup` wizard, and you by hand |

`fabricgym setup verify` prints the path of the one you edit:

```text
FabricGym Installation

Bootstrap directory: ~/.fabricgym (found by: home)
Workspace:           ~/fabricgym
Settings file:       ~/fabricgym/config/fabricgym.local.yaml
  fabricgym: recorded 1.0.0, installed 1.0.0
```

## The `.local` rule {#local-rule}

A file in `config/` that ships with defaults has your overrides in a `.local`
twin beside it, and a `.local` file is always yours: setup and the refresh
never change one that exists. The files, by setting:

| Defaults (shipped) | Your overrides | Holds |
|---|---|---|
| `fabricgym.yaml` | `fabricgym.local.yaml` | every FabricGym setting |
| `port_forward.yaml` | `port_forward.local.yaml` | the port-forwards for a remote lab's telemetry |
| none | `labs.yaml` | `lab_dirs:`, the lab repos to search |

`labs.yaml` has no shipped default, so it has no `.local` twin; setup creates
it empty from `labs.yaml.example`. The `*.example` files show the shape of
each file; copy one to the name without `.example` to start it.

The workspace's `.gitignore` already lists `results/`, `config/*.local.*` and
`config/labs.yaml`, so you can make the workspace a git repository without
committing your settings or results. It keeps the `.example` templates tracked.

Settings are read in this order, the first that sets a value winning:

1. Command-line flags.
2. `config/fabricgym.local.yaml`, yours.
3. `config/fabricgym.yaml`, the shipped defaults.

Every field is in the [fabricgym.yaml](../config/fabricgym-yaml.md).
The setup wizard writes only the answers that differ from their defaults, so
a fresh local file is nearly empty:

```yaml {caption="config/fabricgym.local.yaml"}
# FabricGym local settings: yours, overriding config/fabricgym.yaml beside it.
# Written by `fabricgym setup` from the wizard's answers; the refresh never
# changes it. Every available setting: config/fabricgym.local.yaml.example.
config_version: 1
```

`setup` writes the file from the wizard's answers. Running it again shows your
current answers as the defaults and writes every answer you change, listing
each as `Updated <file>:` followed by `key: old -> new`. Settings the wizard
does not ask about, and answers you leave alone, stay as they are, and the
refresh never touches the file. `--non-interactive` gives no answers, so it
never changes it. Comments in the file are not kept. Edit the file by hand, or
run `fabricgym config upgrade` for the settings added since it was written.

Every key in either file must be one FabricGym defines. A key it does not
(a section a release removed, say, or a typo), a value it does not accept, or
a file that is not YAML stops every command but `setup`, `help` and
`version` before it starts, with one line on standard error and exit status
1. The line names the file, the key's dotted location and the fix:

```text
invalid settings: unknown key 'old_section' in ~/fabricgym/config/fabricgym.local.yaml: remove it
```

An invalid value gives the reason instead, as in `invalid value for
'telemetry.fabricgym_exporter_port' in <file>: Input should be greater than or equal to
1024; fix or remove it`. A bad value from a `FABRICGYM_*` variable names the
environment variables instead of a file.

### What usually goes in the local file {#local-settings}

`hosts:`
: Per-host SSH settings: `user`, `alias` and `key_file`.
  `fabricgym config add-host <hostname>` adds one.

`telemetry:`
: The Prometheus URL and the exporter port, for example when they are
  port-forwarded from a remote lab; the gNMI collector's mode; and the OTLP
  collector's external sinks. See [Telemetry](telemetry.md).

`workload_defaults:`
: What `run` uses when you pass no flag: `message_sizes_mb`, `repetitions`,
  `quiet` and `progress`.

`reporting.default_report`
: The report `run --generate-report` renders unless `--report` names
  another. There is no default: with neither set, `--generate-report` stops
  before the workload runs and lists the installed report ids.

`results.base_dir`
: The results root, which holds `runs/`, `reports/` and `experiments/`. The
  default is `results`. See [Where results go](#results).

## How a command finds the installation {#discovery}

Every command, from any directory, resolves the bootstrap directory once.
The first rule that matches wins:

1. The `--bootstrap-dir DIR` option, or the `FABRICGYM_BOOTSTRAP_DIR`
   environment variable. A value ending in `.fabricgym` names that directory;
   any other value is the directory that holds it (see
   [Naming a bootstrap directory](#bootstrap-value)). This is for
   containers, CI, wrapper scripts and the processes an experiment starts.
2. A `.fabricgym` directory in the current directory: a **portable install**.
3. `~/.fabricgym`: a **system install**. Run from `~`, where the current
   directory's `.fabricgym` is this one, it is found by `home`.
4. None of these: the command prints the message below and exits. This is
   true of every command except `setup`, `--help`, `--version` and shell
   completion.

```text
No FabricGym installation found (looked for ./.fabricgym and ~/.fabricgym).
Run: fabricgym setup
```

Only the current directory is checked, not its parents, so a stray
`.fabricgym` in some parent directory never captures a command meant for
another installation. A directory counts as an installation only when its
`fabricgym.yaml` has a `workspace:` entry; an older `~/.fabricgym` that holds
only state files reads as not set up.

Paths you type on the command line, such as `--config` or `--out`, resolve
against the current directory, as paths do. Only the places FabricGym looks
by itself come from the installation.

## Setting up {#setup}

With no options, `fabricgym setup` asks for the workspace directory
(default `~/fabricgym`), then the bootstrap directory (default
`~/.fabricgym`), then the settings questions (see
[The setup questions](#questions)), and ends by printing the
installation it found, as `setup verify` does, and checking the environment.
It exits 1 when an installation check fails; the environment checks (Docker,
Compose, containerlab, a virtualenv) only report. `--non-interactive` takes the defaults without asking.
Running `setup` again keeps the installation it finds, shows your answers as
the defaults and refreshes the shipped files.

```bash
fabricgym setup --non-interactive
```

```text
Bootstrap directory: ~/.fabricgym
Workspace:           ~/fabricgym
Created:
  ~/.fabricgym
  ~/.fabricgym/fabricgym.yaml
  ~/fabricgym
  ~/fabricgym/results/runs
  ~/fabricgym/results/reports
  ~/fabricgym/results/experiments
  ~/fabricgym/config/labs.yaml
  ~/fabricgym/.gitignore
  ~/fabricgym/config/fabricgym.local.yaml
Shipped files: 89 added, 0 updated, 0 removed, 0 unchanged

FabricGym Installation

Bootstrap directory: ~/.fabricgym (found by: home)
Workspace:           ~/fabricgym
Settings file:       ~/fabricgym/config/fabricgym.local.yaml
  fabricgym: recorded 1.0.0, installed 1.0.0
```

The `found by:` rule in that block is how a later command, run where you ran
setup, would find the installation just made: `env`, `cwd` or `home`, as
in [How a command finds the installation](#discovery). The global
`fabricgym --bootstrap-dir` sets `FABRICGYM_BOOTSTRAP_DIR` for the command,
so it shows as `env`; `setup --bootstrap-dir` is not seen by a later command.
When no rule would find it, or one would find another installation, the
block says `none` and ends with a line saying so. The checks still run on the
installation just made, and still decide the exit status:

```text
Bootstrap directory: /work/lab/.fabricgym (found by: none)
Workspace:           ~/fabricgym
Settings file:       ~/fabricgym/config/fabricgym.local.yaml
  fabricgym: recorded 1.0.0, installed 1.0.0
Not found from here without --bootstrap-dir or FABRICGYM_BOOTSTRAP_DIR.
```

A file of yours already at the path of a shipped file is left alone, and the
shipped file is not added. The report says so after the `Shipped files:` line,
and the file counts as neither added nor unchanged:

```text
Shipped files: 88 added, 0 updated, 0 removed, 0 unchanged
  not added fabric/examples/p2p-linux.yaml: your fabric/examples/p2p-linux.yaml has its name; rename yours to get it
```

`--dry-run` prints the same report with `Would create:` for `Created:`, a
`Dry run: nothing was written.` line first, and no installation block or
environment checks after it:

```bash
fabricgym setup --non-interactive --dry-run
```

```text
Dry run: nothing was written.

Bootstrap directory: ~/.fabricgym
Workspace:           ~/fabricgym
Would create:
  ~/.fabricgym
  ~/.fabricgym/fabricgym.yaml
  ~/fabricgym
  ~/fabricgym/results/runs
  ~/fabricgym/results/reports
  ~/fabricgym/results/experiments
  ~/fabricgym/config/labs.yaml
  ~/fabricgym/.gitignore
  ~/fabricgym/config/fabricgym.local.yaml
Shipped files: 89 added, 0 updated, 0 removed, 0 unchanged
```

The options are in the [`fabricgym setup`](../cli/setup.md). `--dir DIR`
names the workspace (default the recorded one, else `~/fabricgym`). `--bootstrap-dir DIR` names where the bootstrap directory
goes, by the rule in [Naming a bootstrap directory](#bootstrap-value). `--dry-run` prints what a refresh would do and
writes nothing. A `--dir` that differs from the workspace an installation
already records is refused: moving a workspace is a directory move plus an
edit of `workspace:` in the bootstrap directory's `fabricgym.yaml`.

### The setup questions {#questions}

The wizard asks these, in this order. Each prompt shows its choices in
brackets and its default in parentheses, then waits after a colon, as in
`Quiet mode by default? [yes/no] (no): `; Enter takes the default. A default
written here with `~` is shown expanded, as `/home/you/fabricgym`. Before the
bootstrap directory it notes that `.` makes a portable install. The SSH
username is asked only when you name a host.

| Prompt | Default | Allowed answers | Written to |
|---|---|---|---|
| `Workspace directory` | `~/fabricgym` | any directory | `workspace:` in the bootstrap directory's `fabricgym.yaml` |
| `Bootstrap directory` | `~/.fabricgym` | a directory, by [Naming a bootstrap directory](#bootstrap-value); `.` for a portable install | where `fabricgym.yaml` goes |
| `SSH host that deploys connect to, such as the one Linux host of a nic-host platform (empty to skip; you are asked again when a deploy first needs it)` | none | a host name, or nothing to skip | `hosts` |
| `SSH username for that host` | none | a user name | `hosts.<host>.user` |
| `Where to store experiment results (runs, reports, experiments)?` | `results` | a path, as in [Where results go](#results) | `results.base_dir` |
| `Auto-cleanup containers after experiments?` | `yes` | `yes` or `no` | `containerlab.cleanup_after_run` |
| `Default message sizes in MB, comma-separated (256; 256,1024; 256,512,1024,2048; or your own)` | `256` | one or more positive sizes, comma-separated | `workload_defaults.message_sizes_mb` |
| `Repetitions per size` | `1` | a whole number of at least 1 | `workload_defaults.repetitions` |
| `Quiet mode by default?` | `no` | `yes` or `no` | `workload_defaults.quiet` |

An installed plugin with questions of its own adds them after these, in the
same form, and its answer is written to the setting the question names (see
[Setup Components Seam](../seams/setup.md)).

Each answer is checked as you give it. A bad one prints the error and the
same question is asked again at once. The error has the form
`Setup answer <key>=<text!r>: <reason>.`, where `<key>` is the setting and
`<text!r>` your answer, quoted:

```text
Repetitions per size (1): 0
Setup answer workload_defaults.repetitions='0': give a whole number of at least 1.
Repetitions per size (1):
```

The wizard needs a terminal to ask in. When standard input is not one (a
pipe, a file, a CI job), `fabricgym setup` prints this on standard error,
exits 1 and creates nothing:

```text
fabricgym setup asks questions, but standard input is not a terminal.
Run it in a terminal, or add --non-interactive to take the defaults.
```

### Naming a bootstrap directory {#bootstrap-value}

Every way of naming the bootstrap directory follows one rule: the wizard's
answer, `fabricgym setup --bootstrap-dir`, the global `fabricgym
--bootstrap-dir` and `FABRICGYM_BOOTSTRAP_DIR`. A value whose last component
is `.fabricgym` names that directory; any other value is the directory in which
`.fabricgym/` is created or looked for. A leading `~` is expanded and a
relative value is taken from the current directory. A trailing `/` makes no
difference.

| Given | Bootstrap directory |
|---|---|
| `~/.fabricgym` (the wizard's default) | `~/.fabricgym` |
| `.` | `./.fabricgym` |
| `~/lab` | `~/lab/.fabricgym` |
| `~/lab/.fabricgym` (what the profile block exports) | `~/lab/.fabricgym` |

### A portable install {#portable}

`fabricgym setup --portable` is `--bootstrap-dir . --dir .`: the bootstrap
directory goes in the current directory, nothing is written to `~`, and the
current directory is the workspace as well. Everything lives in one
directory you can copy or archive:

```bash
mkdir lab && cd lab
fabricgym setup --portable --non-interactive
```

Its `fabricgym.yaml` points to the workspace relatively, so the copy keeps
working wherever it lands:

```yaml {caption="lab/.fabricgym/fabricgym.yaml"}
workspace: .
```

The workspace is never derived from the bootstrap directory. `--dir` names it
and defaults to the recorded workspace, else `~/fabricgym`, however you name
the bootstrap directory: `fabricgym setup --bootstrap-dir DIR`, `fabricgym
--bootstrap-dir DIR setup`, or `FABRICGYM_BOOTSTRAP_DIR=DIR fabricgym setup`. So
`--bootstrap-dir .` alone puts the bootstrap directory here and the workspace at
`~/fabricgym`, as answering `.` to the wizard does; `--portable` is the spelling
for both here, and cannot be combined with `--dir`. A `--dir` at or below the
directory that holds `.fabricgym` (`--bootstrap-dir . --dir fg`) is recorded
relative to it.

A portable install is found only when you run `fabricgym` from the directory
that holds it. Nothing else searches for it, so `setup` ends such an install
with a warning, and the lines that fix it:

```text
WARNING: this installation's bootstrap directory is ~/lab/.fabricgym.
FabricGym finds it only when run from ~/lab, or when
FABRICGYM_BOOTSTRAP_DIR=~/lab/.fabricgym is set. There is no other search.

Once the variable is set it wins over every other rule, so every command, from any directory, uses this bootstrap directory.
To set it, add these lines to ~/.zshenv:

# >>> fabricgym bootstrap directory >>>
export FABRICGYM_BOOTSTRAP_DIR="/home/you/lab/.fabricgym"
# <<< fabricgym bootstrap directory <<<
```

Interactively, `setup` offers to add the block to your shell's profile; it
shows the exact lines and the file and edits nothing without a yes. The
question is
`Write them to /home/you/.zshenv? [y/n] (n): `, with the file the lines go in;
Enter, or `n`, writes nothing.
Non-interactively it prints them, and `--add-to-profile` applies them. A
clone's own `.fabricgym` gets neither the warning nor the lines, because
`bin/fabricgym` sets the variable for every command. The
file is chosen from `$SHELL` so that scripts see the variable too: `~/.zshenv`
for zsh, the first of `~/.bash_profile`, `~/.bash_login` and `~/.profile`
that exists for bash (else a new `~/.profile`). With any other `SHELL`, or none,
setup prints the lines, and with `--add-to-profile` it prints them, exits with
status 1 and says on stderr how to name the shell. With `SHELL` unset or empty:

```text
--add-to-profile cannot choose a profile file: SHELL is not set. Run setup again with SHELL=/bin/bash or SHELL=/bin/zsh, or add the lines above to your shell's profile yourself.
```

With any other value, for example `/bin/fish`:

```text
--add-to-profile cannot choose a profile file: SHELL is /bin/fish, which is neither bash nor zsh. Run setup again with SHELL=/bin/bash or SHELL=/bin/zsh, or add the lines above to your shell's profile yourself.
```

The block is replaced in place on a later run and never appended twice;
a `FABRICGYM_BOOTSTRAP_DIR` line you wrote yourself is left alone. To remove
the setting, delete the block.

### Environment variables {#environment}

`FABRICGYM_BOOTSTRAP_DIR`
: Names the bootstrap directory to use, by the rule in
  [Naming a bootstrap directory](#bootstrap-value). It outranks the current
  directory and `~`, and `--bootstrap-dir` outranks it. A leading `~` is
  expanded, so a quoted value works.

`FABRICGYM_RESULTS_ROOT`
: Names the results root, whatever the installation says; runs go in its
  `runs/`. See [Where results go](#results).

### A clone {#clone}

A clone of the repository is its own workspace: `just setup` runs
`setup --portable` in it, so the clone's `fabric/`, `config/` and `telemetry/`
are the shipped files and nothing is copied or refreshed. `bin/fabricgym`
points at the clone's `.fabricgym` itself, so it works from any directory.

## Shell completion {#completion}

`fabricgym setup install-completion` installs completion for the shell it
runs in, or for the one `--shell` names, and prints where it wrote the script:

```text
bash completion installed in /home/you/.bash_completions/fabricgym.sh
Completion will take effect once you restart the terminal.
```

A new shell then completes `fabricgym se` to `fabricgym setup`. In zsh the
first Tab press after a new shell starts loads the completion and the second
one completes. Installing completion needs no installation of FabricGym.

When the installed script no longer matches the current version, every command
warns on stderr, and the rest of the command runs as usual:

```text
[fabricgym] Shell completion is out of date. Regenerate: fabricgym setup install-completion --shell bash
  (silence: export FABRICGYM_DISABLE_COMPLETION_CHECK=1)
```

The shell name in the warning is the one whose script is out of date.

## Where results go {#results}

Results live in one directory, the results root. It holds `runs/`, where
every run directory goes, and beside it `reports/`, `experiments/`,
`aggregations/` and `protected_runs.json`. The root is the first that applies
of:

1. The `FABRICGYM_RESULTS_ROOT` environment variable, as given.
2. The `results.base_dir` setting. A relative value is relative to the
   workspace, an absolute one is used as it is, and a leading `~` is
   expanded.
3. `<workspace>/results`, the default: `results.base_dir` is `results`.

`results.base_dir` and `FABRICGYM_RESULTS_ROOT` mean the same thing, and runs
always go in the root's `runs/`. The `./results` that older versions of the
setup wizard wrote is the default, so it needs no change. A relative path is
resolved from the workspace and never from the directory you ran the command
in. Run output goes to the workspace, never to a lab repository, which holds
configuration only.

This command reads the runs in `/data/fg/runs`:

```bash
FABRICGYM_RESULTS_ROOT=/data/fg fabricgym results latest
```

## Fabric files and lab directories {#labs}

Where fabric commands look for specs, sites and the other fabric files is the
workspace's `fabric/` plus any lab directories you list in
`config/labs.yaml`:

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ~/labs/lab-a-fabricgym
  - ~/labs/lab-b-fabricgym
```

Each entry is the root of a lab repository, whose `fabric/` tree has the same
shape as the workspace's. A relative entry is resolved against the workspace.
See [Labels and file layout](../start/concepts.md#labels-and-file-layout) for
how names are resolved.

A lab file kept at `fabric/fabric.local.yaml` by an earlier version is moved
to `config/labs.yaml` the first time any command refreshes the installation,
with a `NOTICE` saying so; the old path is not read afterwards.

## Inspecting and upgrading {#inspecting}

- `fabricgym setup verify` prints the installation it found, by which rule,
  and the recorded and installed versions of FabricGym and each plugin, then
  checks the environment. Each has a line of its own, indented as in
  [the setup report](#setup): `acme-pairs: recorded 1.0.0, installed 1.0.0`.
  A plugin whose first-use step has not run adds `; not initialized` to its
  line, and each problem the plugin reports follows on a line of its own,
  `problem: <text>`, indented further.
- `fabricgym config show` prints the merged settings.
- `fabricgym config upgrade` prompts for the settings added since your local
  file was written.

The `config` group is hidden from the default help; `fabricgym -H` shows it.

### After an upgrade {#upgrading}

Installing a newer FabricGym, or a plugin, needs no command of your own: the
next invocation compares the versions it recorded with the installed ones
and refreshes the shipped files by hash, printing what it did on standard
error. A wheel older than the version that set the installation up is
refused, naming both versions; an editable install runs and warns on every
command, since switching to an older branch is routine. A refresh waits
while a run is in progress (`NOTICE: refresh deferred, run <id> in
progress`), and a second `fabricgym run` against the same installation is
refused until the first finishes. The processes a run starts are part of it
and carry its version: if FabricGym is upgraded under an experiment, the next
step fails and says so, and running the experiment again continues it on
the new version.

A plugin whose install failed is recorded as pending, the failure is printed,
and it is retried on the next invocation; commands that do not use it keep
working. A plugin's own files and first-use step are described in
[Setup Components Seam](../seams/setup.md).
