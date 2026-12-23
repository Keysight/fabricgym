# Lab-dir resolution runbook

*How every `fabricgym` command finds its inputs and where it writes, across the
FabricGym library and configured lab dirs. Each scenario below is a real CLI
run in a scratch sandbox; the page is generated and checked by
`tests/unit/cli/test_lab_dirs_runbook.py`, so it always matches the code.*

[TOC]

## How to read this page {#how-to-read}

The rules are in
[Named building blocks and lab directories](../../../../docs/site/contributing/design/fabric-model.md#lab-dirs).
This page shows what they do, one command at a time.

Every scenario starts from a fresh sandbox:

- `<sandbox>/fabricgym/` is the FabricGym repo and the cwd, unless a scenario
  says otherwise. Its `fabric/` is the **library**, a copy of the shipped
  `fabric/` tree (examples, profiles, platforms, configs, schemas). The layout
  trees omit those shipped files and show only what the scenario added.
- `<sandbox>/lab-a-fabricgym/` and `<sandbox>/lab-b-fabricgym/` are lab repos,
  each with a `fabric/` subtree.
- `fabricgym/config/labs.yaml` is a real config file. Each section
  shows its default; a scenario that uses a different one shows it.
- `~` is `<sandbox>/home`.

Each section opens with a table of its scenarios at a glance. Each scenario
then gives the layout before the command, the command with its cwd,
the exit code and output, and the files the command created (`+`), modified
(`~`) or deleted (`-`), found by comparing the sandbox before and after.
Output is captured at a wide terminal with colour off, and the sandbox path is
replaced by `<sandbox>`. Two kinds of noise are removed: the four
`Template plugin '...' is already registered` warnings every `build` prints,
and the padding of Typer's error panel.

Commands that would touch hosts or containers run against stubs, so these
scenarios show resolution, error messages and write targets, not
infrastructure:

- Platform deployers (containerlab and physical): `deploy` returns an empty deployed topology, `destroy` only marks the deployed file destroyed (as the real deployers do).
- Post-deploy connectivity and bandwidth probes (`_check_connectivity`, `_probe_bandwidth`).
- `discover` probes: `discover_for_inventory` returns no cables, `probe_host_vrfs` returns no VRFs.
- `drift` / `adopt` device access: `build_node_executors` returns no executors, `DriftChecker` finds no drift, `adopt.probe_all` returns the bound unchanged.
- `run`: `execute_workload` is replaced by a probe that prints the resolved topology, then, when the run needs a lab (impairments, `--ignore-dangling-impairments`, a credentials label, or a bound topology to deploy), calls the real `_topology_hierarchy` and prints the hierarchy it picks; a run that needs none resolves no lab. Before anything deploys, every run, lab or not, checks the fabric's ledger in every configured hierarchy. Lines it prints start with `(stub)`. Nothing `run` would write (results, `.fabricgym/last-deployed.yaml`, `fabric/impairments/`) is captured.

Scenarios whose behaviour may not be what you want carry a
"May not be what you want" callout, and a ⚠ in their section's table.

> [!NOTE]
> This page drops the four `Template plugin '...' is already registered`
> warnings that every `fabric build` prints, in the real CLI too. They come
> from template plugins registering twice, not from lab dirs, and whether they
> reach captured output depends on logging state, so keeping them would make
> the page unstable.

To regenerate after a behaviour change, run this and review the diff:

```text
FABRICGYM_UPDATE_GOLDEN=1 uv run pytest tests/unit/cli/test_lab_dirs_runbook.py
```

## A. Config (`labs.yaml`) {#a}

How `config/labs.yaml` is read. Each scenario runs `fabric init demo`, which has no input file, so where it writes shows which lab dirs were loaded.

No `config/labs.yaml`.

| Scenario | Command | Exit | Written |
|---|---|---|---|
| [A1](#a1) No config file | `fabricgym fabric init demo` | 0 | `+ fabricgym/fabric/specs/demo.yaml` |
| [A2](#a2) One `~/` entry | `fabricgym fabric init demo` | 0 | `+ home/labs/lab-a-fabricgym/fabric/specs/demo.yaml` |
| [A3](#a3) A `~/` entry and a relative entry | `fabricgym fabric init demo` | 1 | — |
| [A4](#a4) Two entries, `--lab-dir` picks one | `fabricgym fabric init demo --lab-dir ../lab-b-fabricgym` | 0 | `+ lab-b-fabricgym/fabric/specs/demo.yaml` |
| [A5](#a5) Old `write_path` / `read_paths` keys | `fabricgym fabric init demo` | 1 | — |
| [A6](#a6) Entry ending in `/fabric` | `fabricgym fabric init demo` | 1 | — |
| [A7](#a7) Entry with no `fabric/` child | `fabricgym fabric init demo` | 1 | — |
| [A8](#a8) ⚠ Entry that does not exist | `fabricgym fabric init demo` | 1 | — |
| [A9](#a9) Nested lab dirs | `fabricgym fabric init demo` | 1 | — |
| [A10](#a10) The FabricGym repo listed as a lab dir | `fabricgym fabric init demo` | 1 | — |
| [A11](#a11) A lab dir inside the FabricGym repo | `fabricgym fabric init demo` | 1 | — |
| [A12](#a12) The same lab listed twice, two spellings | `fabricgym fabric init demo` | 1 | — |
| [A13](#a13) `lab_dirs` given as a string, not a list | `fabricgym fabric init demo` | 1 | — |
| [A14](#a14) Empty config file | `fabricgym fabric init demo` | 0 | `+ fabricgym/fabric/specs/demo.yaml` |
| [A15](#a15) Run from a lab repo instead of the FabricGym repo | `fabricgym fabric build p2p` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [A16](#a16) ⚠ A lab and a symlink to it, both listed | `fabricgym fabric init demo` | 1 | — |

### A1. No config file {#a1}

With no config there are no lab dirs; the library is the write target.

```text {caption="A1 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── (no labs.yaml)
│   └── fabric/  (library; shipped files not shown)
└── lab-a-fabricgym/
    └── fabric/
```

```console {caption="A1 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✓ Wrote <sandbox>/fabricgym/fabric/specs/demo.yaml
  Next: fabricgym fabric build <sandbox>/fabricgym/fabric/specs/demo.yaml
[exit 0]
```

```text {caption="A1 files written"}
+ fabricgym/fabric/specs/demo.yaml
```

> [!NOTE]
> lab-a-fabricgym exists but is not listed, so it is ignored.

### A2. One `~/` entry {#a2}

`~` expands to the home directory; one lab dir is the write target.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ~/labs/lab-a-fabricgym
```

```text {caption="A2 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
└── home/
    └── labs/
        └── lab-a-fabricgym/
            └── fabric/
```

```console {caption="A2 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✓ Wrote ~/labs/lab-a-fabricgym/fabric/specs/demo.yaml
  Next: fabricgym fabric build ~/labs/lab-a-fabricgym/fabric/specs/demo.yaml
[exit 0]
```

```text {caption="A2 files written"}
+ home/labs/lab-a-fabricgym/fabric/specs/demo.yaml
```

### A3. A `~/` entry and a relative entry {#a3}

Relative entries resolve against the FabricGym repo; two labs need `--lab-dir`.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ~/labs/lab-a-fabricgym
  - ../lab-b-fabricgym
```

```text {caption="A3 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── home/
│   └── labs/
│       └── lab-a-fabricgym/
│           └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="A3 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ several lab dirs are configured (~/labs/lab-a-fabricgym, <sandbox>/lab-b-fabricgym); pass --lab-dir <lab root> to choose which one this command uses
[exit 1]
```

```text {caption="A3 files written"}
(nothing written)
```

### A4. Two entries, `--lab-dir` picks one {#a4}

`--lab-dir` takes the lab root, spelled relative to the cwd.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ~/labs/lab-a-fabricgym
  - ../lab-b-fabricgym
```

```text {caption="A4 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── home/
│   └── labs/
│       └── lab-a-fabricgym/
│           └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="A4 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric init demo --lab-dir ../lab-b-fabricgym
✓ Wrote <sandbox>/lab-b-fabricgym/fabric/specs/demo.yaml
  Next: fabricgym fabric build <sandbox>/lab-b-fabricgym/fabric/specs/demo.yaml
[exit 0]
```

```text {caption="A4 files written"}
+ lab-b-fabricgym/fabric/specs/demo.yaml
```

### A5. Old `write_path` / `read_paths` keys {#a5}

No compatibility mode: the error prints the equivalent `lab_dirs:` block.

```yaml {caption="config/labs.yaml"}
write_path: ~/labs/lab-a-fabricgym/fabric
read_paths:
  - ../lab-b-fabricgym/fabric
  - ./fabric
```

```text {caption="A5 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── home/
│   └── labs/
│       └── lab-a-fabricgym/
│           └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="A5 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ <sandbox>/fabricgym/config/labs.yaml: 'write_path' and 'read_paths' were replaced by 'lab_dirs' (a list of lab repo roots; fabric/ is implied, and the workspace's own fabric/ is always searched). Replace them with:

lab_dirs:
  - ~/labs/lab-a-fabricgym
  - ../lab-b-fabricgym
[exit 1]
```

```text {caption="A5 files written"}
(nothing written)
```

> [!NOTE]
> `./fabric` (the library) is dropped, and `~/` is kept as typed.

### A6. Entry ending in `/fabric` {#a6}

A lab dir is always the repo root; the error suggests the root.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ../lab-a-fabricgym/fabric
```

```text {caption="A6 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
└── lab-a-fabricgym/
    └── fabric/
```

```console {caption="A6 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ <sandbox>/fabricgym/config/labs.yaml: lab dir '../lab-a-fabricgym/fabric' has no fabric/ subdirectory. List the lab repo root and drop the trailing /fabric: <sandbox>/lab-a-fabricgym
[exit 1]
```

```text {caption="A6 files written"}
(nothing written)
```

### A7. Entry with no `fabric/` child {#a7}

A directory that is not a lab repo is rejected at load.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ../lab-c-fabricgym
```

```text {caption="A7 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
└── lab-c-fabricgym/
    └── README.md
```

```console {caption="A7 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ <sandbox>/fabricgym/config/labs.yaml: lab dir '../lab-c-fabricgym' (<sandbox>/lab-c-fabricgym) has no fabric/ subdirectory
[exit 1]
```

```text {caption="A7 files written"}
(nothing written)
```

### A8. Entry that does not exist {#a8}

A typo in `lab_dirs` fails the same way as a missing `fabric/`.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ../lab-typo-fabricgym
```

```text {caption="A8 layout before the command"}
<sandbox>/
└── fabricgym/
    ├── config/
    │   └── labs.yaml
    └── fabric/  (library; shipped files not shown)
```

```console {caption="A8 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ <sandbox>/fabricgym/config/labs.yaml: lab dir '../lab-typo-fabricgym' (<sandbox>/lab-typo-fabricgym) has no fabric/ subdirectory
[exit 1]
```

```text {caption="A8 files written"}
(nothing written)
```

> [!WARNING]
> **May not be what you want.** A typo reads as a layout problem: a directory that does not exist gets the same "has no fabric/ subdirectory" message as one that exists without `fabric/`.

### A9. Nested lab dirs {#a9}

A lab inside another lab would put every inner file in two hierarchies.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ../lab-a-fabricgym
  - ../lab-a-fabricgym/inner-lab
```

```text {caption="A9 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
└── lab-a-fabricgym/
    ├── fabric/
    └── inner-lab/
        └── fabric/
```

```console {caption="A9 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ <sandbox>/fabricgym/config/labs.yaml: <sandbox>/lab-a-fabricgym and <sandbox>/lab-a-fabricgym/inner-lab are nested; lab dirs must not contain each other or the workspace
[exit 1]
```

```text {caption="A9 files written"}
(nothing written)
```

### A10. The FabricGym repo listed as a lab dir {#a10}

The library is always searched and never listed.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - .
```

```text {caption="A10 layout before the command"}
<sandbox>/
└── fabricgym/
    ├── config/
    │   └── labs.yaml
    └── fabric/  (library; shipped files not shown)
```

```console {caption="A10 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ <sandbox>/fabricgym/config/labs.yaml: lab dir <sandbox>/fabricgym is the workspace itself; lab dirs must not be nested with each other or the workspace
[exit 1]
```

```text {caption="A10 files written"}
(nothing written)
```

### A11. A lab dir inside the FabricGym repo {#a11}

Nesting is rejected against the FabricGym repo as well as other labs.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ./labs/lab-a-fabricgym
```

```text {caption="A11 layout before the command"}
<sandbox>/
└── fabricgym/
    ├── config/
    │   └── labs.yaml
    ├── fabric/  (library; shipped files not shown)
    └── labs/
        └── lab-a-fabricgym/
            └── fabric/
```

```console {caption="A11 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ <sandbox>/fabricgym/config/labs.yaml: the workspace and <sandbox>/fabricgym/labs/lab-a-fabricgym are nested; lab dirs must not contain each other or the workspace
[exit 1]
```

```text {caption="A11 files written"}
(nothing written)
```

### A12. The same lab listed twice, two spellings {#a12}

Entries are compared after resolving, so spelling does not hide a duplicate.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ../lab-a-fabricgym
  - <sandbox>/lab-a-fabricgym
```

```text {caption="A12 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
└── lab-a-fabricgym/
    └── fabric/
```

```console {caption="A12 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ <sandbox>/fabricgym/config/labs.yaml: lab dir <sandbox>/lab-a-fabricgym is listed twice
[exit 1]
```

```text {caption="A12 files written"}
(nothing written)
```

### A13. `lab_dirs` given as a string, not a list {#a13}

A one-lab config written without the list dash.

```yaml {caption="config/labs.yaml"}
lab_dirs: ../lab-a-fabricgym
```

```text {caption="A13 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
└── lab-a-fabricgym/
    └── fabric/
```

```console {caption="A13 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ <sandbox>/fabricgym/config/labs.yaml: 'lab_dirs' must be a list, got str
[exit 1]
```

```text {caption="A13 files written"}
(nothing written)
```

### A14. Empty config file {#a14}

An empty file is the same as no file.

`config/labs.yaml` exists but is empty.

```text {caption="A14 layout before the command"}
<sandbox>/
└── fabricgym/
    ├── config/
    │   └── labs.yaml
    └── fabric/  (library; shipped files not shown)
```

```console {caption="A14 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✓ Wrote <sandbox>/fabricgym/fabric/specs/demo.yaml
  Next: fabricgym fabric build <sandbox>/fabricgym/fabric/specs/demo.yaml
[exit 0]
```

```text {caption="A14 files written"}
+ fabricgym/fabric/specs/demo.yaml
```

### A15. Run from a lab repo instead of the FabricGym repo {#a15}

The library and the config come from the workspace, wherever the command runs.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ../lab-a-fabricgym
```

```text {caption="A15 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
└── lab-a-fabricgym/
    └── fabric/
        └── specs/
            └── p2p.yaml
```

```console {caption="A15 command and output, exit 0"}
<sandbox>/lab-a-fabricgym$ fabricgym fabric build p2p
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="A15 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

> [!NOTE]
> The cwd does not matter: the workspace's library and config are read, so lab A is a lab dir and the bound lands there.

### A16. A lab and a symlink to it, both listed {#a16}

Two spellings of one directory, one of them through a symlink.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ../lab-a-fabricgym
  - ../lab-a-link
```

```text {caption="A16 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-a-link -> lab-a-fabricgym
```

```console {caption="A16 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ several lab dirs are configured (<sandbox>/lab-a-fabricgym, <sandbox>/lab-a-link); pass --lab-dir <lab root> to choose which one this command uses
[exit 1]
```

```text {caption="A16 files written"}
(nothing written)
```

> [!WARNING]
> **May not be what you want.** Containment never resolves symlinks, so the symlinked spelling counts as a second lab instead of being rejected as listed twice.

## B. Naming a primary input {#b}

How the spec named on `fabric build` is found. Labels match `.yaml` files by path suffix across every lab dir, the library and the shipped examples; a path to an existing file skips the search.

```yaml {caption="config/labs.yaml (section default)"}
lab_dirs:
  - ../lab-a-fabricgym
  - ../lab-b-fabricgym
```

| Scenario | Command | Exit | Written |
|---|---|---|---|
| [B1](#b1) Bare label | `fabricgym fabric build p2p` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [B2](#b2) Label with `.yaml` | `fabricgym fabric build p2p.yaml` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [B3](#b3) Label with a kind directory | `fabricgym fabric build specs/p2p` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [B4](#b4) `fabric/specs/p2p.yaml` | `fabricgym fabric build fabric/specs/p2p.yaml` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [B5](#b5) Label naming the lab | `fabricgym fabric build lab-a-fabricgym/fabric/specs/p2p` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [B6](#b6) Absolute path | `fabricgym fabric build <sandbox>/lab-a-fabricgym/fabric/specs/p2p.yaml` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [B7](#b7) Relative path into a lab | `fabricgym fabric build ../lab-a-fabricgym/fabric/specs/p2p.yaml` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [B8](#b8) ⚠ Relative path in the FabricGym repo, outside `fabric/` | `fabricgym fabric build ./drafts/p2p-draft.yaml` | 1 | — |
| [B9](#b9) Label in two labs | `fabricgym fabric build p2p` | 1 | — |
| [B10](#b10) Using the suggested suffix | `fabricgym fabric build lab-b-fabricgym/fabric/specs/p2p` | 0 | `+ lab-b-fabricgym/fabric/bound/p2p.yaml` |
| [B11](#b11) Label in a lab and in the library | `fabricgym fabric build p2p-linux` | 1 | — |
| [B12](#b12) Suffix matching aligns on whole components | `fabricgym fabric build p2p` | 1 | — |
| [B13](#b13) ⚠ `p2p.yaml` in the cwd and `p2p` in a lab | `fabricgym fabric build p2p.yaml` | 1 | — |
| [B14](#b14) Bare `p2p` with `p2p.yaml` in the cwd | `fabricgym fabric build p2p` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [B15](#b15) A spec named like a lab dir | `fabricgym fabric build lab-a-fabricgym` | 0 | `+ lab-b-fabricgym/fabric/bound/lab-a-fabricgym.yaml` |
| [B16](#b16) Typing a lab dir's name as a label | `fabricgym fabric build lab-a-fabricgym` | 1 | — |
| [B17](#b17) A non-`.yaml` file `p2p` next to `p2p.yaml` | `fabricgym fabric build p2p` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [B18](#b18) A `.yml` spec, by label | `fabricgym fabric build p2p` | 1 | — |
| [B19](#b19) A `.yml` spec, by path | `fabricgym fabric build ../lab-a-fabricgym/fabric/specs/p2p.yml` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [B20](#b20) ⚠ Path through a symlink to a lab | `fabricgym fabric build ../lab-a-link/fabric/specs/p2p.yaml` | 1 | — |

### B1. Bare label {#b1}

The everyday spelling.

```text {caption="B1 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B1 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B1 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### B2. Label with `.yaml` {#b2}

Typing the suffix resolves the same file as the bare label.

```text {caption="B2 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B2 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p.yaml
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B2 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### B3. Label with a kind directory {#b3}

Extra leading path components narrow the suffix match.

```text {caption="B3 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B3 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build specs/p2p
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B3 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### B4. `fabric/specs/p2p.yaml` {#b4}

Looks like a path into the library, but no such file exists there.

```text {caption="B4 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B4 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build fabric/specs/p2p.yaml
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B4 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

> [!NOTE]
> Not a file relative to the cwd, so it is a label, and lab A's file ends with those components.

### B5. Label naming the lab {#b5}

The full suffix from the lab repo's name down.

```text {caption="B5 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B5 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build lab-a-fabricgym/fabric/specs/p2p
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B5 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### B6. Absolute path {#b6}

An existing file is exact and skips the search.

```text {caption="B6 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B6 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build <sandbox>/lab-a-fabricgym/fabric/specs/p2p.yaml
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B6 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### B7. Relative path into a lab {#b7}

A path relative to the cwd that lands inside a lab dir.

```text {caption="B7 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B7 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build ../lab-a-fabricgym/fabric/specs/p2p.yaml
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B7 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### B8. Relative path in the FabricGym repo, outside `fabric/` {#b8}

A draft kept in the repo but outside the library has no hierarchy.

```text {caption="B8 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   ├── drafts/
│   │   └── p2p-draft.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B8 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build ./drafts/p2p-draft.yaml
✗ several lab dirs are configured (<sandbox>/lab-a-fabricgym, <sandbox>/lab-b-fabricgym); pass --lab-dir <lab root> to choose which one this command uses
[exit 1]
```

```text {caption="B8 files written"}
(nothing written)
```

> [!WARNING]
> **May not be what you want.** The error says several lab dirs are configured, but not the actual reason: the input lies outside every lab dir.

### B9. Label in two labs {#b9}

Ambiguity lists every match with the shortest unique suffix.

```text {caption="B9 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── specs/
            └── p2p.yaml
```

```console {caption="B9 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p
✗ Ambiguous spec: 'p2p' matches 2 files; give more of the path, e.g.:
  <sandbox>/lab-a-fabricgym/fabric/specs/p2p.yaml  ->  lab-a-fabricgym/fabric/specs/p2p
  <sandbox>/lab-b-fabricgym/fabric/specs/p2p.yaml  ->  lab-b-fabricgym/fabric/specs/p2p
[exit 1]
```

```text {caption="B9 files written"}
(nothing written)
```

### B10. Using the suggested suffix {#b10}

The tip from B9, typed back.

```text {caption="B10 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── specs/
            └── p2p.yaml
```

```console {caption="B10 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build lab-b-fabricgym/fabric/specs/p2p
Built topology saved to <sandbox>/lab-b-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B10 files written"}
+ lab-b-fabricgym/fabric/bound/p2p.yaml
```

### B11. Label in a lab and in the library {#b11}

A lab file named like a shipped example does not override it.

```text {caption="B11 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p-linux.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B11 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p-linux
✗ Ambiguous spec: 'p2p-linux' matches 2 files; give more of the path, e.g.:
  <sandbox>/lab-a-fabricgym/fabric/specs/p2p-linux.yaml  ->  specs/p2p-linux
  <sandbox>/fabricgym/fabric/examples/p2p-linux.yaml  ->  examples/p2p-linux
[exit 1]
```

```text {caption="B11 files written"}
(nothing written)
```

### B12. Suffix matching aligns on whole components {#b12}

`p2p` must not match `lab-p2p.yaml` or the shipped `p2p-linux.yaml`.

```text {caption="B12 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── lab-p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B12 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p
✗ Could not resolve spec: specs 'p2p' not found. Searched: <sandbox>/lab-a-fabricgym/fabric/specs, <sandbox>/lab-b-fabricgym/fabric/specs, <sandbox>/fabricgym/fabric/specs, <sandbox>/fabricgym/fabric/examples
[exit 1]
```

```text {caption="B12 files written"}
(nothing written)
```

### B13. `p2p.yaml` in the cwd and `p2p` in a lab {#b13}

An existing path wins over a label.

```text {caption="B13 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   ├── fabric/  (library; shipped files not shown)
│   └── p2p.yaml
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B13 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p.yaml
✗ several lab dirs are configured (<sandbox>/lab-a-fabricgym, <sandbox>/lab-b-fabricgym); pass --lab-dir <lab root> to choose which one this command uses
[exit 1]
```

```text {caption="B13 files written"}
(nothing written)
```

> [!NOTE]
> The cwd file is outside every lab dir, so with two labs it needs `--lab-dir`; lab A's p2p is never considered.

> [!WARNING]
> **May not be what you want.** A stray `p2p.yaml` in the cwd silently wins over lab A's `specs/p2p.yaml`, and the error neither names the file it picked nor says that file is outside every lab dir.

### B14. Bare `p2p` with `p2p.yaml` in the cwd {#b14}

Only the exact typed path is checked; `p2p` is not a file in the cwd.

```text {caption="B14 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   ├── fabric/  (library; shipped files not shown)
│   └── p2p.yaml
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B14 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B14 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### B15. A spec named like a lab dir {#b15}

`lab-a-fabricgym.yaml` in lab B is matched by its own name.

```text {caption="B15 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
        └── specs/
            └── lab-a-fabricgym.yaml
```

```console {caption="B15 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build lab-a-fabricgym
Built topology saved to <sandbox>/lab-b-fabricgym/fabric/bound/lab-a-fabricgym.yaml
[exit 0]
```

```text {caption="B15 files written"}
+ lab-b-fabricgym/fabric/bound/lab-a-fabricgym.yaml
```

### B16. Typing a lab dir's name as a label {#b16}

No spec has that name; a directory is never a match.

```text {caption="B16 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B16 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build lab-a-fabricgym
✗ Could not resolve spec: specs 'lab-a-fabricgym' not found. Searched: <sandbox>/lab-a-fabricgym/fabric/specs, <sandbox>/lab-b-fabricgym/fabric/specs, <sandbox>/fabricgym/fabric/specs, <sandbox>/fabricgym/fabric/examples
[exit 1]
```

```text {caption="B16 files written"}
(nothing written)
```

### B17. A non-`.yaml` file `p2p` next to `p2p.yaml` {#b17}

Labels only match `.yaml` files.

```text {caption="B17 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           ├── p2p
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B17 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B17 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### B18. A `.yml` spec, by label {#b18}

Labels only match `.yaml`, so a `.yml` file is invisible to a label.

```text {caption="B18 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B18 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p
✗ Could not resolve spec: specs 'p2p' not found. Searched: <sandbox>/lab-a-fabricgym/fabric/specs, <sandbox>/lab-b-fabricgym/fabric/specs, <sandbox>/fabricgym/fabric/specs, <sandbox>/fabricgym/fabric/examples
[exit 1]
```

```text {caption="B18 files written"}
(nothing written)
```

### B19. A `.yml` spec, by path {#b19}

A path to an existing file is exact whatever its extension.

```text {caption="B19 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B19 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build ../lab-a-fabricgym/fabric/specs/p2p.yml
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="B19 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### B20. Path through a symlink to a lab {#b20}

The lab's spec, reached through a symlinked directory.

```text {caption="B20 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
├── lab-a-link -> lab-a-fabricgym
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="B20 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build ../lab-a-link/fabric/specs/p2p.yaml
✗ several lab dirs are configured (<sandbox>/lab-a-fabricgym, <sandbox>/lab-b-fabricgym); pass --lab-dir <lab root> to choose which one this command uses
[exit 1]
```

```text {caption="B20 files written"}
(nothing written)
```

> [!WARNING]
> **May not be what you want.** Containment never resolves symlinks, so this file counts as outside every lab dir and needs `--lab-dir`, although it is lab A's spec.

## C. Where writes land {#c}

Writes go to the primary input's hierarchy. A library input adopts a lab through `--site` or `--lab-dir`; commands with no input use the only lab, or need `--lab-dir` when there are several.

```yaml {caption="config/labs.yaml (section default)"}
lab_dirs:
  - ../lab-a-fabricgym
  - ../lab-b-fabricgym
```

| Scenario | Command | Exit | Written |
|---|---|---|---|
| [C1](#c1) Lab spec | `fabricgym fabric build p2p` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [C2](#c2) Library example | `fabricgym fabric build p2p-linux` | 0 | `+ fabricgym/fabric/bound/p2p-linux.yaml` |
| [C3](#c3) Library example with a lab A site | `fabricgym fabric build physical-sonic-frr --site lab-a-site` | 0 | `+ lab-a-fabricgym/fabric/bound/physical-sonic-frr@lab-a-site.yaml` |
| [C4](#c4) Library example with `--lab-dir` | `fabricgym fabric build p2p-linux --lab-dir ../lab-b-fabricgym` | 0 | `+ lab-b-fabricgym/fabric/bound/p2p-linux.yaml` |
| [C5](#c5) Library example, lab A site, `--lab-dir` lab B | `fabricgym fabric build physical-sonic-frr --site lab-a-site --lab-dir ../lab-b-fabricgym` | 1 | — |
| [C6](#c6) Lab A spec with `--lab-dir` lab B | `fabricgym fabric build p2p --lab-dir ../lab-b-fabricgym` | 1 | — |
| [C7](#c7) Lab A spec with `--lab-dir` lab A | `fabricgym fabric build p2p --lab-dir ../lab-a-fabricgym` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [C8](#c8) ⚠ Path outside every lab, two labs | `fabricgym fabric build ../drafts/loose.yaml` | 1 | — |
| [C9](#c9) Path outside every lab, with `--lab-dir` | `fabricgym fabric build ../drafts/loose.yaml --lab-dir ../lab-b-fabricgym` | 0 | `+ lab-b-fabricgym/fabric/bound/loose.yaml` |
| [C10](#c10) Path outside every lab, one lab | `fabricgym fabric build ../drafts/loose.yaml` | 0 | `+ lab-a-fabricgym/fabric/bound/loose.yaml` |
| [C11](#c11) `--lab-dir <root>/fabric` | `fabricgym fabric build p2p-linux --lab-dir ../lab-b-fabricgym/fabric` | 1 | — |
| [C12](#c12) `--lab-dir` an unconfigured dir | `fabricgym fabric build p2p-linux --lab-dir ../lab-c-fabricgym` | 1 | — |
| [C13](#c13) `--output` label | `fabricgym fabric build p2p --output mine` | 0 | `+ lab-a-fabricgym/fabric/bound/mine.yaml` |
| [C14](#c14) ⚠ `--output` path | `fabricgym fabric build p2p --output out/p2p.yaml` | 0 | `+ fabricgym/out/p2p.yaml` |
| [C15](#c15) ⚠ `--output` bare name with `.yaml` | `fabricgym fabric build p2p --output mine.yaml` | 0 | `+ fabricgym/mine.yaml` |
| [C16](#c16) `init`, no labs | `fabricgym fabric init demo` | 0 | `+ fabricgym/fabric/specs/demo.yaml` |
| [C17](#c17) `init`, one lab | `fabricgym fabric init demo` | 0 | `+ lab-a-fabricgym/fabric/specs/demo.yaml` |
| [C18](#c18) `init`, two labs | `fabricgym fabric init demo` | 1 | — |
| [C19](#c19) `init --lab-dir`, two labs | `fabricgym fabric init demo --lab-dir ../lab-b-fabricgym` | 0 | `+ lab-b-fabricgym/fabric/specs/demo.yaml` |
| [C20](#c20) `init --site`, two labs | `fabricgym fabric init s1 --site` | 1 | — |
| [C21](#c21) `init --site --lab-dir`, two labs | `fabricgym fabric init s1 --site --lab-dir ../lab-b-fabricgym` | 0 | `+ lab-b-fabricgym/fabric/sites/s1.yaml` |
| [C22](#c22) `import`, no labs | `fabricgym fabric import ../tiny.clab.yml --emit-site` | 0 | `+ fabricgym/fabric/sites/tiny-clab.yaml`<br>`+ fabricgym/fabric/specs/tiny.yaml` |
| [C23](#c23) `import`, one lab | `fabricgym fabric import ../tiny.clab.yml --emit-site` | 0 | `+ lab-a-fabricgym/fabric/sites/tiny-clab.yaml`<br>`+ lab-a-fabricgym/fabric/specs/tiny.yaml` |
| [C24](#c24) `import`, two labs | `fabricgym fabric import ../tiny.clab.yml` | 1 | — |
| [C25](#c25) `import --lab-dir`, two labs | `fabricgym fabric import ../tiny.clab.yml --lab-dir ../lab-b-fabricgym` | 0 | `+ lab-b-fabricgym/fabric/specs/tiny.yaml` |
| [C26](#c26) `import --directory`, two labs | `fabricgym fabric import ../tiny.clab.yml --directory ../imported --emit-site` | 0 | `+ imported/sites/tiny-clab.yaml`<br>`+ imported/tiny.yaml` |
| [C27](#c27) `import --directory --lab-dir` | `fabricgym fabric import ../tiny.clab.yml --directory ../imported --lab-dir ../lab-b-fabricgym` | 1 | — |

### C1. Lab spec {#c1}

A lab input writes into its own lab.

```text {caption="C1 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C1 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="C1 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### C2. Library example {#c2}

A library input writes into the library, even with labs configured.

```text {caption="C2 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C2 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p-linux
Built topology saved to <sandbox>/fabricgym/fabric/bound/p2p-linux.yaml
[exit 0]
```

```text {caption="C2 files written"}
+ fabricgym/fabric/bound/p2p-linux.yaml
```

### C3. Library example with a lab A site {#c3}

The site adopts its lab: read lab A plus the library, write lab A.

```text {caption="C3 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── sites/
│           └── lab-a-site.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C3 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build physical-sonic-frr --site lab-a-site
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/physical-sonic-frr@lab-a-site.yaml
  Binding:
    leaf1 → leaf-a.example.com
    leaf2 → leaf-b.example.com (gnmi: mtls-verify)
    spine1 → spine-a.example.com
    spine2 → spine-b.example.com
[exit 0]
```

```text {caption="C3 files written"}
+ lab-a-fabricgym/fabric/bound/physical-sonic-frr@lab-a-site.yaml
```

### C4. Library example with `--lab-dir` {#c4}

Explicit adoption of lab B.

```text {caption="C4 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C4 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p-linux --lab-dir ../lab-b-fabricgym
Built topology saved to <sandbox>/lab-b-fabricgym/fabric/bound/p2p-linux.yaml
[exit 0]
```

```text {caption="C4 files written"}
+ lab-b-fabricgym/fabric/bound/p2p-linux.yaml
```

### C5. Library example, lab A site, `--lab-dir` lab B {#c5}

Two different labs chosen at once is an error naming both.

```text {caption="C5 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── sites/
│           └── lab-a-site.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C5 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build physical-sonic-frr --site lab-a-site --lab-dir ../lab-b-fabricgym
✗ --lab-dir ../lab-b-fabricgym selects <sandbox>/lab-b-fabricgym, but site 'lab-a-site' lives in <sandbox>/lab-a-fabricgym
[exit 1]
```

```text {caption="C5 files written"}
(nothing written)
```

### C6. Lab A spec with `--lab-dir` lab B {#c6}

A lab input cannot be moved to another lab.

```text {caption="C6 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C6 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --lab-dir ../lab-b-fabricgym
✗ spec <sandbox>/lab-a-fabricgym/fabric/specs/p2p.yaml lives in <sandbox>/lab-a-fabricgym, so --lab-dir ../lab-b-fabricgym conflicts with it
[exit 1]
```

```text {caption="C6 files written"}
(nothing written)
```

### C7. Lab A spec with `--lab-dir` lab A {#c7}

Naming the input's own lab is accepted.

```text {caption="C7 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C7 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --lab-dir ../lab-a-fabricgym
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="C7 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### C8. Path outside every lab, two labs {#c8}

No hierarchy and no way to pick one.

```text {caption="C8 layout before the command"}
<sandbox>/
├── drafts/
│   └── loose.yaml
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C8 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build ../drafts/loose.yaml
✗ several lab dirs are configured (<sandbox>/lab-a-fabricgym, <sandbox>/lab-b-fabricgym); pass --lab-dir <lab root> to choose which one this command uses
[exit 1]
```

```text {caption="C8 files written"}
(nothing written)
```

> [!WARNING]
> **May not be what you want.** The error says several lab dirs are configured, but not the actual reason: the input lies outside every lab dir.

### C9. Path outside every lab, with `--lab-dir` {#c9}

`--lab-dir` chooses the write target.

```text {caption="C9 layout before the command"}
<sandbox>/
├── drafts/
│   └── loose.yaml
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C9 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build ../drafts/loose.yaml --lab-dir ../lab-b-fabricgym
Built topology saved to <sandbox>/lab-b-fabricgym/fabric/bound/loose.yaml
[exit 0]
```

```text {caption="C9 files written"}
+ lab-b-fabricgym/fabric/bound/loose.yaml
```

### C10. Path outside every lab, one lab {#c10}

The only lab is the write target.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ../lab-a-fabricgym
```

```text {caption="C10 layout before the command"}
<sandbox>/
├── drafts/
│   └── loose.yaml
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C10 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build ../drafts/loose.yaml
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/loose.yaml
[exit 0]
```

```text {caption="C10 files written"}
+ lab-a-fabricgym/fabric/bound/loose.yaml
```

### C11. `--lab-dir <root>/fabric` {#c11}

The trailing `/fabric` is rejected with the root to use instead.

```text {caption="C11 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C11 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p-linux --lab-dir ../lab-b-fabricgym/fabric
✗ --lab-dir takes the lab root; drop the trailing /fabric: <sandbox>/lab-b-fabricgym
[exit 1]
```

```text {caption="C11 files written"}
(nothing written)
```

### C12. `--lab-dir` an unconfigured dir {#c12}

A file written there would never be read back.

```text {caption="C12 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
├── lab-b-fabricgym/
│   └── fabric/
└── lab-c-fabricgym/
    └── fabric/
```

```console {caption="C12 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p-linux --lab-dir ../lab-c-fabricgym
✗ --lab-dir ../lab-c-fabricgym is not a configured lab dir; add it to lab_dirs in config/labs.yaml, or a file written there would never be read back
[exit 1]
```

```text {caption="C12 files written"}
(nothing written)
```

### C13. `--output` label {#c13}

A bare label lands in the input's hierarchy under `bound/`.

```text {caption="C13 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C13 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --output mine
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/mine.yaml
[exit 0]
```

```text {caption="C13 files written"}
+ lab-a-fabricgym/fabric/bound/mine.yaml
```

### C14. `--output` path {#c14}

Anything with `/` or `.yaml` is a path, taken as given (relative to the cwd).

```text {caption="C14 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C14 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --output out/p2p.yaml
Built topology saved to out/p2p.yaml
[exit 0]
```

```text {caption="C14 files written"}
+ fabricgym/out/p2p.yaml
```

> [!WARNING]
> **May not be what you want.** The path is relative to the cwd, so the bound lands in the FabricGym repo outside `fabric/`, where nothing reads it back. The success line prints only the relative path.

### C15. `--output` bare name with `.yaml` {#c15}

`mine.yaml` counts as a path, so it lands in the cwd, not in `bound/`.

```text {caption="C15 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C15 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --output mine.yaml
Built topology saved to mine.yaml
[exit 0]
```

```text {caption="C15 files written"}
+ fabricgym/mine.yaml
```

> [!WARNING]
> **May not be what you want.** A `.yaml` suffix makes `--output` a cwd-relative path, while on a primary label the suffix is ignored (B2). `mine.yaml` lands in the repo root, not in `bound/`.

### C16. `init`, no labs {#c16}

Library-only installs write into the library.

No `config/labs.yaml`.

```text {caption="C16 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── (no labs.yaml)
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C16 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✓ Wrote <sandbox>/fabricgym/fabric/specs/demo.yaml
  Next: fabricgym fabric build <sandbox>/fabricgym/fabric/specs/demo.yaml
[exit 0]
```

```text {caption="C16 files written"}
+ fabricgym/fabric/specs/demo.yaml
```

### C17. `init`, one lab {#c17}

The only lab is the write target.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ../lab-a-fabricgym
```

```text {caption="C17 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C17 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✓ Wrote <sandbox>/lab-a-fabricgym/fabric/specs/demo.yaml
  Next: fabricgym fabric build <sandbox>/lab-a-fabricgym/fabric/specs/demo.yaml
[exit 0]
```

```text {caption="C17 files written"}
+ lab-a-fabricgym/fabric/specs/demo.yaml
```

### C18. `init`, two labs {#c18}

No default lab by order.

```text {caption="C18 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C18 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init demo
✗ several lab dirs are configured (<sandbox>/lab-a-fabricgym, <sandbox>/lab-b-fabricgym); pass --lab-dir <lab root> to choose which one this command uses
[exit 1]
```

```text {caption="C18 files written"}
(nothing written)
```

### C19. `init --lab-dir`, two labs {#c19}

The flag picks the lab.

```text {caption="C19 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C19 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric init demo --lab-dir ../lab-b-fabricgym
✓ Wrote <sandbox>/lab-b-fabricgym/fabric/specs/demo.yaml
  Next: fabricgym fabric build <sandbox>/lab-b-fabricgym/fabric/specs/demo.yaml
[exit 0]
```

```text {caption="C19 files written"}
+ lab-b-fabricgym/fabric/specs/demo.yaml
```

### C20. `init --site`, two labs {#c20}

Site scaffolds follow the same rule as fabric scaffolds.

```text {caption="C20 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C20 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric init s1 --site
✗ several lab dirs are configured (<sandbox>/lab-a-fabricgym, <sandbox>/lab-b-fabricgym); pass --lab-dir <lab root> to choose which one this command uses
[exit 1]
```

```text {caption="C20 files written"}
(nothing written)
```

### C21. `init --site --lab-dir`, two labs {#c21}

The site lands in the chosen lab's `sites/`.

```text {caption="C21 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="C21 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric init s1 --site --lab-dir ../lab-b-fabricgym
✓ Wrote <sandbox>/lab-b-fabricgym/fabric/sites/s1.yaml
  Next: fabricgym fabric build <fabric> --site s1
[exit 0]
```

```text {caption="C21 files written"}
+ lab-b-fabricgym/fabric/sites/s1.yaml
```

### C22. `import`, no labs {#c22}

Without `--directory`, import writes where `init` would.

No `config/labs.yaml`.

```text {caption="C22 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── (no labs.yaml)
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
├── lab-b-fabricgym/
│   └── fabric/
└── tiny.clab.yml
```

```console {caption="C22 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric import ../tiny.clab.yml --emit-site
imported 3 nodes, 2 links → <sandbox>/fabricgym/fabric/specs/tiny.yaml
site: tiny-clab scaffolded → <sandbox>/fabricgym/fabric/sites/tiny-clab.yaml
[exit 0]
```

```text {caption="C22 files written"}
+ fabricgym/fabric/sites/tiny-clab.yaml
+ fabricgym/fabric/specs/tiny.yaml
```

### C23. `import`, one lab {#c23}

The only lab is the write target.

```yaml {caption="config/labs.yaml"}
lab_dirs:
  - ../lab-a-fabricgym
```

```text {caption="C23 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
├── lab-b-fabricgym/
│   └── fabric/
└── tiny.clab.yml
```

```console {caption="C23 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric import ../tiny.clab.yml --emit-site
imported 3 nodes, 2 links → <sandbox>/lab-a-fabricgym/fabric/specs/tiny.yaml
site: tiny-clab scaffolded → <sandbox>/lab-a-fabricgym/fabric/sites/tiny-clab.yaml
[exit 0]
```

```text {caption="C23 files written"}
+ lab-a-fabricgym/fabric/sites/tiny-clab.yaml
+ lab-a-fabricgym/fabric/specs/tiny.yaml
```

### C24. `import`, two labs {#c24}

No default lab by order.

```text {caption="C24 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
├── lab-b-fabricgym/
│   └── fabric/
└── tiny.clab.yml
```

```console {caption="C24 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric import ../tiny.clab.yml
✗ several lab dirs are configured (<sandbox>/lab-a-fabricgym, <sandbox>/lab-b-fabricgym); pass --lab-dir <lab root> to choose which one this command uses
[exit 1]
```

```text {caption="C24 files written"}
(nothing written)
```

### C25. `import --lab-dir`, two labs {#c25}

The flag picks the lab.

```text {caption="C25 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
├── lab-b-fabricgym/
│   └── fabric/
└── tiny.clab.yml
```

```console {caption="C25 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric import ../tiny.clab.yml --lab-dir ../lab-b-fabricgym
imported 3 nodes, 2 links → <sandbox>/lab-b-fabricgym/fabric/specs/tiny.yaml
[exit 0]
```

```text {caption="C25 files written"}
+ lab-b-fabricgym/fabric/specs/tiny.yaml
```

### C26. `import --directory`, two labs {#c26}

An explicit output directory needs no lab and uses the flat layout.

```text {caption="C26 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
├── lab-b-fabricgym/
│   └── fabric/
└── tiny.clab.yml
```

```console {caption="C26 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric import ../tiny.clab.yml --directory ../imported --emit-site
imported 3 nodes, 2 links → ../imported/tiny.yaml
site: tiny-clab scaffolded → ../imported/sites/tiny-clab.yaml
[exit 0]
```

```text {caption="C26 files written"}
+ imported/sites/tiny-clab.yaml
+ imported/tiny.yaml
```

### C27. `import --directory --lab-dir` {#c27}

The two flags both choose the output, so they conflict.

```text {caption="C27 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
├── lab-b-fabricgym/
│   └── fabric/
└── tiny.clab.yml
```

```console {caption="C27 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric import ../tiny.clab.yml --directory ../imported --lab-dir ../lab-b-fabricgym
✗ --directory and --lab-dir are mutually exclusive
[exit 1]
```

```text {caption="C27 files written"}
(nothing written)
```

## D. `--site` naming {#d}

`--site` takes an exact site name (`sites/<name>.yaml` in the command's hierarchy, plus the shipped examples) or a literal path: a value containing `/` or ending in `.yaml` is a path, relative to the cwd.

```yaml {caption="config/labs.yaml (section default)"}
lab_dirs:
  - ../lab-a-fabricgym
  - ../lab-b-fabricgym
```

| Scenario | Command | Exit | Written |
|---|---|---|---|
| [D1](#d1) Site name | `fabricgym fabric build p2p --site s` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p@s.yaml` |
| [D2](#d2) ⚠ `--site s.yaml` | `fabricgym fabric build p2p --site s.yaml` | 1 | — |
| [D3](#d3) ⚠ `--site sites/s` | `fabricgym fabric build p2p --site sites/s` | 1 | — |
| [D4](#d4) `--site` full relative path | `fabricgym fabric build p2p --site ../lab-a-fabricgym/fabric/sites/s.yaml` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p@s.yaml` |
| [D5](#d5) Site only in another lab, by name | `fabricgym fabric build p2p --site s` | 1 | — |
| [D6](#d6) Site only in another lab, by path | `fabricgym fabric build p2p --site ../lab-b-fabricgym/fabric/sites/s.yaml` | 1 | — |
| [D7](#d7) Site in a lab and in the shipped examples | `fabricgym fabric build p2p --site example-lab` | 1 | — |
| [D8](#d8) `--site local` | `fabricgym fabric build p2p --site local` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p.yaml` |
| [D9](#d9) Library spec, site path into lab A | `fabricgym fabric build p2p-linux --site ../lab-a-fabricgym/fabric/sites/s.yaml` | 0 | `+ lab-a-fabricgym/fabric/bound/p2p-linux@s.yaml` |
| [D10](#d10) Library spec, site name in two labs | `fabricgym fabric build p2p-linux --site s` | 1 | — |
| [D11](#d11) Library spec, shipped example site | `fabricgym fabric build physical-sonic-frr --site example-lab` | 0 | `+ fabricgym/fabric/bound/physical-sonic-frr@example-lab.yaml` |
| [D12](#d12) Site whose platform is only in another lab | `fabricgym fabric build p2p --site s` | 1 | — |
| [D13](#d13) Spec whose profile is only in another lab | `fabricgym fabric build p2p` | 1 | — |

### D1. Site name {#d1}

The everyday spelling.

```text {caption="D1 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── sites/
│       │   └── s.yaml
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="D1 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --site s
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p@s.yaml
[exit 0]
```

```text {caption="D1 files written"}
+ lab-a-fabricgym/fabric/bound/p2p@s.yaml
```

### D2. `--site s.yaml` {#d2}

Ending in `.yaml` makes it a path relative to the cwd, not a name.

```text {caption="D2 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── sites/
│       │   └── s.yaml
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="D2 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --site s.yaml
✗ site 's.yaml': [Errno 2] No such file or directory: 's.yaml'
[exit 1]
```

```text {caption="D2 files written"}
(nothing written)
```

> [!WARNING]
> **May not be what you want.** `s.yaml` is read as a path relative to the cwd, not as the site name, and the error does not hint that `--site s` works. Spec labels (B2) and `--credentials` accept the suffix.

### D3. `--site sites/s` {#d3}

A `/` makes it a path too, with no `.yaml` added.

```text {caption="D3 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── sites/
│       │   └── s.yaml
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="D3 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --site sites/s
✗ site 'sites/s': [Errno 2] No such file or directory: 'sites/s'
[exit 1]
```

```text {caption="D3 files written"}
(nothing written)
```

> [!WARNING]
> **May not be what you want.** `sites/s` is also a cwd-relative path, with no `.yaml` added, so it never finds the lab's `sites/s.yaml`.

### D4. `--site` full relative path {#d4}

A path to the real file works.

```text {caption="D4 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── sites/
│       │   └── s.yaml
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="D4 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --site ../lab-a-fabricgym/fabric/sites/s.yaml
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p@s.yaml
[exit 0]
```

```text {caption="D4 files written"}
+ lab-a-fabricgym/fabric/bound/p2p@s.yaml
```

### D5. Site only in another lab, by name {#d5}

One command never reads across two lab dirs.

```text {caption="D5 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── sites/
            └── s.yaml
```

```console {caption="D5 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --site s
✗ site 's': sites 's' is not in this command's hierarchy (<sandbox>/lab-a-fabricgym/fabric, <sandbox>/fabricgym/fabric, <sandbox>/fabricgym/fabric/examples) but exists in another lab dir: <sandbox>/lab-b-fabricgym/fabric/sites/s.yaml. One command never reads across two lab dirs; move or copy it into the same lab.
[exit 1]
```

```text {caption="D5 files written"}
(nothing written)
```

### D6. Site only in another lab, by path {#d6}

The same cross-lab pairing as D5, spelled as a path.

```text {caption="D6 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── sites/
            └── s.yaml
```

```console {caption="D6 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --site ../lab-b-fabricgym/fabric/sites/s.yaml
✗ site ../lab-b-fabricgym/fabric/sites/s.yaml lives in <sandbox>/lab-b-fabricgym, but this command's hierarchy is <sandbox>/lab-a-fabricgym. One command never reads across two lab dirs; move or copy the site into the same lab.
[exit 1]
```

```text {caption="D6 files written"}
(nothing written)
```

### D7. Site in a lab and in the shipped examples {#d7}

A lab site named like a shipped example site is a conflict.

```text {caption="D7 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── sites/
│       │   └── example-lab.yaml
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="D7 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --site example-lab
✗ site 'example-lab': sites 'example-lab' resolves in multiple roots: <sandbox>/lab-a-fabricgym/fabric/sites/example-lab.yaml, <sandbox>/fabricgym/fabric/examples/sites/example-lab.yaml. Rename one — a custom variant takes a new name, it does not shadow a shipped name by search order.
[exit 1]
```

```text {caption="D7 files written"}
(nothing written)
```

### D8. `--site local` {#d8}

The built-in default site, spelled out; never touches disk.

```text {caption="D8 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="D8 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --site local
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p.yaml
[exit 0]
```

```text {caption="D8 files written"}
+ lab-a-fabricgym/fabric/bound/p2p.yaml
```

### D9. Library spec, site path into lab A {#d9}

Adoption also works when the site is given as a path.

```text {caption="D9 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── sites/
│           └── s.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="D9 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build p2p-linux --site ../lab-a-fabricgym/fabric/sites/s.yaml
Built topology saved to <sandbox>/lab-a-fabricgym/fabric/bound/p2p-linux@s.yaml
[exit 0]
```

```text {caption="D9 files written"}
+ lab-a-fabricgym/fabric/bound/p2p-linux@s.yaml
```

### D10. Library spec, site name in two labs {#d10}

Adoption needs a unique site.

```text {caption="D10 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── sites/
│           └── s.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── sites/
            └── s.yaml
```

```console {caption="D10 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p-linux --site s
✗ site 's' found in multiple roots
  sites 's' resolves in multiple roots: <sandbox>/lab-a-fabricgym/fabric/sites/s.yaml, <sandbox>/lab-b-fabricgym/fabric/sites/s.yaml. Rename one — a custom variant takes a new name, it does not shadow a shipped name by search order.
[exit 1]
```

```text {caption="D10 files written"}
(nothing written)
```

### D11. Library spec, shipped example site {#d11}

A site from the shipped examples does not adopt any lab.

```text {caption="D11 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="D11 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric build physical-sonic-frr --site example-lab
Built topology saved to <sandbox>/fabricgym/fabric/bound/physical-sonic-frr@example-lab.yaml
  Binding:
    leaf1 → leaf-a.example.com
    leaf2 → leaf-b.example.com (gnmi: mtls-verify)
    spine1 → spine-a.example.com
    spine2 → spine-b.example.com
[exit 0]
```

```text {caption="D11 files written"}
+ fabricgym/fabric/bound/physical-sonic-frr@example-lab.yaml
```

### D12. Site whose platform is only in another lab {#d12}

The site's `where:` names a platform, a named reference in the hierarchy.

```text {caption="D12 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── sites/
│       │   └── s.yaml
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── platforms/
            └── physical-lab-b.yaml
```

```console {caption="D12 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p --site s
✗ platforms 'physical-lab-b' is not in this command's hierarchy (<sandbox>/lab-a-fabricgym/fabric, <sandbox>/fabricgym/fabric) but exists in another lab dir: <sandbox>/lab-b-fabricgym/fabric/platforms/physical-lab-b.yaml. One command never reads across two lab dirs; move or copy it into the same lab.
[exit 1]
```

```text {caption="D12 files written"}
(nothing written)
```

### D13. Spec whose profile is only in another lab {#d13}

A profile named in the spec is a named reference in the hierarchy.

```text {caption="D13 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── specs/
│           └── p2p.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── profiles/
            └── lab-b-host.yaml
```

```console {caption="D13 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric build p2p
✗ Could not find profile 'lab-b-host'
  profiles 'lab-b-host' is not in this command's hierarchy (<sandbox>/lab-a-fabricgym/fabric, <sandbox>/fabricgym/fabric) but exists in another lab dir: <sandbox>/lab-b-fabricgym/fabric/profiles/lab-b-host.yaml. One command never reads across two lab dirs; move or copy it into the same lab.
  Hint: add the profile to a fabric/profiles/ dir (or a configured fabric read root).
[exit 1]
```

```text {caption="D13 files written"}
(nothing written)
```

## E. Other commands {#e}

Each command resolves its primary input, then reads only that hierarchy. Infrastructure is stubbed (see the top of the page), so these show resolution, errors and write targets only.

```yaml {caption="config/labs.yaml (section default)"}
lab_dirs:
  - ../lab-a-fabricgym
  - ../lab-b-fabricgym
```

| Scenario | Command | Exit | Written |
|---|---|---|---|
| [E1](#e1) `deploy` a lab bound | `fabricgym fabric deploy -t t -o t` | 0 | `+ lab-a-fabricgym/fabric/deployed/t.yaml` |
| [E2](#e2) ⚠ `deploy` with the platform only in another lab | `fabricgym fabric deploy -t t -o t` | 2 | — |
| [E3](#e3) `deploy` with the credentials only in another lab | `fabricgym fabric deploy -t t -o t` | 1 | — |
| [E4](#e4) ⚠ `deploy -o` a path | `fabricgym fabric deploy -t t -o out/t.yaml` | 0 | `+ fabricgym/out/t.yaml` |
| [E5](#e5) `drift` in one lab | `fabricgym fabric drift -t t` | 0 | — |
| [E6](#e6) `drift` with credentials only in another lab | `fabricgym fabric drift -t t` | 1 | — |
| [E7](#e7) `drift --deployed` only in another lab | `fabricgym fabric drift -t t --desired --deployed d` | 1 | — |
| [E8](#e8) `cleanup` a lab deployed topology | `fabricgym fabric cleanup -t t` | 0 | `~ lab-a-fabricgym/fabric/deployed/t.yaml` |
| [E9](#e9) `cleanup` with the platform only in another lab | `fabricgym fabric cleanup -t t` | 1 | — |
| [E10](#e10) `precheck` with `--lab-dir` of another lab | `fabricgym fabric precheck -t t --lab-dir ../lab-b-fabricgym` | 1 | — |
| [E11](#e11) `adopt` with credentials only in another lab | `fabricgym fabric adopt -t t` | 1 | — |
| [E12](#e12) `discover` a lab spec with a lab site | `fabricgym fabric discover phys --site lab --credentials lab` | 0 | `+ lab-a-fabricgym/fabric/sites/lab.discovered.yaml` |
| [E13](#e13) `discover` a library spec with a lab site | `fabricgym fabric discover physical-sonic-frr --site lab-a-site --credentials lab` | 0 | `+ lab-a-fabricgym/fabric/sites/lab-a-site.discovered.yaml` |
| [E14](#e14) ⚠ `discover` with the existing discovered file in the library | `fabricgym fabric discover phys --site lab --credentials lab` | 0 | — |
| [E15](#e15) `discover --apply` with the existing discovered file in the library | `fabricgym fabric discover phys --site lab --credentials lab --apply` | 1 | — |
| [E16](#e16) ⚠ `discover` with a stale discovered file in another lab | `fabricgym fabric discover phys --site lab --credentials lab` | 0 | `+ lab-a-fabricgym/fabric/sites/lab.discovered.yaml` |
| [E17](#e17) `run` a label in one lab | `fabricgym run traffic -t t` | 0 | — |
| [E18](#e18) `run` a label in two labs | `fabricgym run traffic -t t` | 1 | — |
| [E19](#e19) `run` a topology path outside every lab, two labs | `fabricgym run traffic -t ../elsewhere/t.yaml` | 0 | — |
| [E20](#e20) `run` with the old config keys | `fabricgym run traffic -t t` | 1 | — |
| [E21](#e21) `lint --profile` a draft outside every lab | `fabricgym fabric lint --profile ./draft.yaml` | 1 | — |
| [E22](#e22) `lint --profile` an ambiguous label | `fabricgym fabric lint --profile p` | 1 | — |
| [E23](#e23) `fabric list platforms` across labs | `fabricgym fabric list platforms --json` | 0 | — |
| [E24](#e24) `fabric list sites` across labs | `fabricgym fabric list sites --json` | 0 | — |

### E1. `deploy` a lab bound {#e1}

The deployed file lands next to the bound, in the same lab.

```text {caption="E1 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── bound/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E1 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric deploy -t t -o t
Deploying t to containerlab...
Checking fabric connectivity...
Fabric connectivity: OK
Measuring fabric bandwidth...
Warning: bandwidth not measured: fewer than 2 hosts that can run iperf3
Deployed topology saved to <sandbox>/lab-a-fabricgym/fabric/deployed/t.yaml
[exit 0]
```

```text {caption="E1 files written"}
+ lab-a-fabricgym/fabric/deployed/t.yaml
```

### E2. `deploy` with the platform only in another lab {#e2}

Platforms resolve in the bound's hierarchy only.

```text {caption="E2 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── bound/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── platforms/
            └── physical-x.yaml
```

```console {caption="E2 command and output, exit 2"}
<sandbox>/fabricgym$ fabricgym fabric deploy -t t -o t
Usage: fabricgym fabric deploy [OPTIONS]
Try 'fabricgym fabric deploy -h' for help.
╭─ Error ───╮
│ Invalid value: Cannot deploy: platforms 'physical-x' is not in this command's hierarchy (<sandbox>/lab-a-fabricgym/fabric, <sandbox>/fabricgym/fabric) but exists in another lab dir: <sandbox>/lab-b-fabricgym/fabric/platforms/physical-x.yaml. One command never reads across two lab dirs; move or copy it into the same lab. │
╰───╯
[exit 2]
```

```text {caption="E2 files written"}
(nothing written)
```

> [!WARNING]
> **May not be what you want.** This cross-lab error exits 2 with Typer's usage panel; every other cross-lab error is a one-line ✗ with exit 1.

### E3. `deploy` with the credentials only in another lab {#e3}

Credentials resolve in the bound's hierarchy only.

```text {caption="E3 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── bound/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── credentials/
            └── lab.yaml
```

```console {caption="E3 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric deploy -t t -o t
✗ Could not resolve credentials: credentials 'lab' is not in this command's hierarchy (<sandbox>/lab-a-fabricgym/fabric, <sandbox>/fabricgym/fabric) but exists in another lab dir: <sandbox>/lab-b-fabricgym/fabric/credentials/lab.yaml. One command never reads across two lab dirs; move or copy it into the same lab.
[exit 1]
```

```text {caption="E3 files written"}
(nothing written)
```

### E4. `deploy -o` a path {#e4}

`--output` with a `/` is a path relative to the cwd.

```text {caption="E4 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── bound/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E4 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric deploy -t t -o out/t.yaml
Deploying t to containerlab...
Checking fabric connectivity...
Fabric connectivity: OK
Measuring fabric bandwidth...
Warning: bandwidth not measured: fewer than 2 hosts that can run iperf3
Deployed topology saved to out/t.yaml
[exit 0]
```

```text {caption="E4 files written"}
+ fabricgym/out/t.yaml
```

> [!WARNING]
> **May not be what you want.** As with `build --output`, the path is relative to the cwd, so the deployed file lands outside every hierarchy, where `run -t t` will not find it.

### E5. `drift` in one lab {#e5}

Bound, platform (library) and credentials (lab A) in one hierarchy.

```text {caption="E5 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── bound/
│       │   └── t.yaml
│       └── credentials/
│           └── lab.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E5 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric drift -t t
✓ Drift check passed: 1 nodes, 0 links (hostname + LLDP + L3)
[exit 0]
```

```text {caption="E5 files written"}
(nothing written)
```

### E6. `drift` with credentials only in another lab {#e6}

The bound's embedded credentials label resolves in its own hierarchy.

```text {caption="E6 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── bound/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── credentials/
            └── lab.yaml
```

```console {caption="E6 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric drift -t t
✗ Could not resolve credentials: credentials 'lab' is not in this command's hierarchy (<sandbox>/lab-a-fabricgym/fabric, <sandbox>/fabricgym/fabric) but exists in another lab dir: <sandbox>/lab-b-fabricgym/fabric/credentials/lab.yaml. One command never reads across two lab dirs; move or copy it into the same lab.
[exit 1]
```

```text {caption="E6 files written"}
(nothing written)
```

### E7. `drift --deployed` only in another lab {#e7}

`--deployed` is a secondary input; it stays in the bound's hierarchy.

```text {caption="E7 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── bound/
│       │   └── t.yaml
│       └── credentials/
│           └── lab.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── deployed/
            └── d.yaml
```

```console {caption="E7 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric drift -t t --desired --deployed d
✗ Could not resolve deployed: deployed 'd' is not in this command's hierarchy (<sandbox>/lab-a-fabricgym/fabric, <sandbox>/fabricgym/fabric) but exists in another lab dir: <sandbox>/lab-b-fabricgym/fabric/deployed/d.yaml. One command never reads across two lab dirs; move or copy it into the same lab.
[exit 1]
```

```text {caption="E7 files written"}
(nothing written)
```

### E8. `cleanup` a lab deployed topology {#e8}

The deployed file is marked destroyed in place.

```text {caption="E8 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── deployed/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E8 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric cleanup -t t
Destroying t (containerlab)...
✓ Topology t destroyed.
[exit 0]
```

```text {caption="E8 files written"}
~ lab-a-fabricgym/fabric/deployed/t.yaml
```

### E9. `cleanup` with the platform only in another lab {#e9}

The platform lookup is scoped to the deployed file's hierarchy.

```text {caption="E9 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── deployed/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── platforms/
            └── physical-x.yaml
```

```console {caption="E9 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric cleanup -t t
Destroying t (physical-x)...
✗ platform 'physical-x': platforms 'physical-x' is not in this command's hierarchy (<sandbox>/lab-a-fabricgym/fabric, <sandbox>/fabricgym/fabric) but exists in another lab dir: <sandbox>/lab-b-fabricgym/fabric/platforms/physical-x.yaml. One command never reads across two lab dirs; move or copy it into the same lab.
[exit 1]
```

```text {caption="E9 files written"}
(nothing written)
```

### E10. `precheck` with `--lab-dir` of another lab {#e10}

Every primary-input command applies the same `--lab-dir` rule.

```text {caption="E10 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── deployed/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E10 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric precheck -t t --lab-dir ../lab-b-fabricgym
✗ topology <sandbox>/lab-a-fabricgym/fabric/deployed/t.yaml lives in <sandbox>/lab-a-fabricgym, so --lab-dir ../lab-b-fabricgym conflicts with it
[exit 1]
```

```text {caption="E10 files written"}
(nothing written)
```

### E11. `adopt` with credentials only in another lab {#e11}

Same scoping as drift.

```text {caption="E11 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── bound/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── credentials/
            └── lab.yaml
```

```console {caption="E11 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric adopt -t t
✗ Could not resolve credentials: credentials 'lab' is not in this command's hierarchy (<sandbox>/lab-a-fabricgym/fabric, <sandbox>/fabricgym/fabric) but exists in another lab dir: <sandbox>/lab-b-fabricgym/fabric/credentials/lab.yaml. One command never reads across two lab dirs; move or copy it into the same lab.
[exit 1]
```

```text {caption="E11 files written"}
(nothing written)
```

### E12. `discover` a lab spec with a lab site {#e12}

The discovered file lands beside the site, in the spec's lab.

```text {caption="E12 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── credentials/
│       │   └── lab.yaml
│       ├── sites/
│       │   └── lab.yaml
│       └── specs/
│           └── phys.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E12 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric discover phys --site lab --credentials lab
  Wrote discovered facts to <sandbox>/lab-a-fabricgym/fabric/sites/lab.discovered.yaml
[exit 0]
```

```text {caption="E12 files written"}
+ lab-a-fabricgym/fabric/sites/lab.discovered.yaml
```

### E13. `discover` a library spec with a lab site {#e13}

The site adopts its lab, so the discovered file lands in lab A.

```text {caption="E13 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── credentials/
│       │   └── lab.yaml
│       └── sites/
│           └── lab-a-site.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E13 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric discover physical-sonic-frr --site lab-a-site --credentials lab
  Wrote discovered facts to <sandbox>/lab-a-fabricgym/fabric/sites/lab-a-site.discovered.yaml
[exit 0]
```

```text {caption="E13 files written"}
+ lab-a-fabricgym/fabric/sites/lab-a-site.discovered.yaml
```

### E14. `discover` with the existing discovered file in the library {#e14}

The library is in the command's hierarchy, so its file is the prior state.

```text {caption="E14 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
│       └── sites/
│           └── lab.discovered.yaml
├── lab-a-fabricgym/
│   └── fabric/
│       ├── credentials/
│       │   └── lab.yaml
│       ├── sites/
│       │   └── lab.yaml
│       └── specs/
│           └── phys.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E14 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric discover phys --site lab --credentials lab
  Run with --apply to write changes.
[exit 0]
```

```text {caption="E14 files written"}
(nothing written)
```

> [!WARNING]
> **May not be what you want.** Without `--apply`, a library discovered file is silently used as the prior state for a lab site. The hard stop asking to move it comes only with `--apply` (E15).

### E15. `discover --apply` with the existing discovered file in the library {#e15}

Writing it back anywhere but the lab is a hard stop, not a move.

```text {caption="E15 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
│       └── sites/
│           └── lab.discovered.yaml
├── lab-a-fabricgym/
│   └── fabric/
│       ├── credentials/
│       │   └── lab.yaml
│       ├── sites/
│       │   └── lab.yaml
│       └── specs/
│           └── phys.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E15 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric discover phys --site lab --credentials lab --apply
✗ The existing discovered file is at <sandbox>/fabricgym/fabric/sites/lab.discovered.yaml, outside this command's hierarchy (<sandbox>/lab-a-fabricgym/fabric). Move it into <sandbox>/lab-a-fabricgym/fabric/sites and re-run.
[exit 1]
```

```text {caption="E15 files written"}
(nothing written)
```

### E16. `discover` with a stale discovered file in another lab {#e16}

A discovered file in a lab outside the command's hierarchy is not read at all.

```text {caption="E16 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── credentials/
│       │   └── lab.yaml
│       ├── sites/
│       │   └── lab.yaml
│       └── specs/
│           └── phys.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── sites/
            └── lab.discovered.yaml
```

```console {caption="E16 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric discover phys --site lab --credentials lab
  Wrote discovered facts to <sandbox>/lab-a-fabricgym/fabric/sites/lab.discovered.yaml
[exit 0]
```

```text {caption="E16 files written"}
+ lab-a-fabricgym/fabric/sites/lab.discovered.yaml
```

> [!WARNING]
> **May not be what you want.** The rule is followed, but nothing tells you that a stale discovered file for the same site exists in another lab.

### E17. `run` a label in one lab {#e17}

`run` resolves deployed first, then bound, by uniqueness.

```text {caption="E17 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       ├── credentials/
│       │   └── lab.yaml
│       └── deployed/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E17 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym run traffic -t t
(stub) traffic would run against <sandbox>/lab-a-fabricgym/fabric/deployed/t.yaml (deployed)
(stub) the impairment ledger, credentials and deploy inputs resolve in <sandbox>/lab-a-fabricgym/fabric
[exit 0]
```

```text {caption="E17 files written"}
(nothing written)
```

> [!NOTE]
> `run` is stubbed after topology resolution, so this page records no writes for it. A real run writes its results under `runs/` in the results root (`results/` in the workspace, or `$FABRICGYM_RESULTS_ROOT`) and, when it deploys a bound topology, `.fabricgym/last-deployed.yaml` in the cwd; neither goes into a lab dir. What can: while a run holds an impairment applied, it records it in `fabric/impairments/<topology>.yaml` of the topology's hierarchy (a lab, or the library), and an entry a killed run never restored stays there until `fabricgym impairments recover`. The file goes once its last entry is restored; the `fabric/impairments/` dir and its `.gitignore` stay.

### E18. `run` a label in two labs {#e18}

Ambiguity, as for any primary label.

```text {caption="E18 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── deployed/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── deployed/
            └── t.yaml
```

```console {caption="E18 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym run traffic -t t
✗ 't' matches 2 files; give more of the path, e.g.:
  <sandbox>/lab-a-fabricgym/fabric/deployed/t.yaml  ->  lab-a-fabricgym/fabric/deployed/t
  <sandbox>/lab-b-fabricgym/fabric/deployed/t.yaml  ->  lab-b-fabricgym/fabric/deployed/t
[exit 1]
```

```text {caption="E18 files written"}
(nothing written)
```

> [!NOTE]
> `run` is stubbed after topology resolution, so this page records no writes for it. A real run writes its results under `runs/` in the results root (`results/` in the workspace, or `$FABRICGYM_RESULTS_ROOT`) and, when it deploys a bound topology, `.fabricgym/last-deployed.yaml` in the cwd; neither goes into a lab dir. What can: while a run holds an impairment applied, it records it in `fabric/impairments/<topology>.yaml` of the topology's hierarchy (a lab, or the library), and an entry a killed run never restored stays there until `fabricgym impairments recover`. The file goes once its last entry is restored; the `fabric/impairments/` dir and its `.gitignore` stay.

### E19. `run` a topology path outside every lab, two labs {#e19}

A deployed topology with no impairments and no credentials label needs no lab: the run resolves none and writes nothing to one. The dangling-impairment check still reads every lab's ledger for its name.

```text {caption="E19 layout before the command"}
<sandbox>/
├── elsewhere/
│   └── t.yaml
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E19 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym run traffic -t ../elsewhere/t.yaml
(stub) traffic would run against ../elsewhere/t.yaml (deployed)
(stub) no lab needed: no impairments, credentials label or deploy
[exit 0]
```

```text {caption="E19 files written"}
(nothing written)
```

> [!NOTE]
> `run` is stubbed after topology resolution, so this page records no writes for it. A real run writes its results under `runs/` in the results root (`results/` in the workspace, or `$FABRICGYM_RESULTS_ROOT`) and, when it deploys a bound topology, `.fabricgym/last-deployed.yaml` in the cwd; neither goes into a lab dir. What can: while a run holds an impairment applied, it records it in `fabric/impairments/<topology>.yaml` of the topology's hierarchy (a lab, or the library), and an entry a killed run never restored stays there until `fabricgym impairments recover`. The file goes once its last entry is restored; the `fabric/impairments/` dir and its `.gitignore` stay.

### E20. `run` with the old config keys {#e20}

The migration message, with no traceback.

```yaml {caption="config/labs.yaml"}
write_path: ../lab-a-fabricgym/fabric
```

```text {caption="E20 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── deployed/
│           └── t.yaml
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E20 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym run traffic -t t
✗ <sandbox>/fabricgym/config/labs.yaml: 'write_path' and 'read_paths' were replaced by 'lab_dirs' (a list of lab repo roots; fabric/ is implied, and the workspace's own fabric/ is always searched). Replace them with:

lab_dirs:
  - ../lab-a-fabricgym
[exit 1]
```

```text {caption="E20 files written"}
(nothing written)
```

> [!NOTE]
> `run` is stubbed after topology resolution, so this page records no writes for it. A real run writes its results under `runs/` in the results root (`results/` in the workspace, or `$FABRICGYM_RESULTS_ROOT`) and, when it deploys a bound topology, `.fabricgym/last-deployed.yaml` in the cwd; neither goes into a lab dir. What can: while a run holds an impairment applied, it records it in `fabric/impairments/<topology>.yaml` of the topology's hierarchy (a lab, or the library), and an entry a killed run never restored stays there until `fabricgym impairments recover`. The file goes once its last entry is restored; the `fabric/impairments/` dir and its `.gitignore` stay.

### E21. `lint --profile` a draft outside every lab {#e21}

Explicit lint files are linted on their own, with no hierarchy.

```text {caption="E21 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   ├── draft.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
└── lab-b-fabricgym/
    └── fabric/
```

```console {caption="E21 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric lint --profile ./draft.yaml
  [x] draft.yaml: name: Field required
  [x] draft.yaml: nos_version: Field required
  [x] draft.yaml: nos_interface_naming: Field required
Lint failed: 3 error(s), 0 warning(s)
[exit 1]
```

```text {caption="E21 files written"}
(nothing written)
```

### E22. `lint --profile` an ambiguous label {#e22}

Lint labels use the same uniqueness rule.

```text {caption="E22 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── profiles/
│           └── p.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── profiles/
            └── p.yaml
```

```console {caption="E22 command and output, exit 1"}
<sandbox>/fabricgym$ fabricgym fabric lint --profile p
✗ Ambiguous profile: 'p' matches 2 files; give more of the path, e.g.:
  <sandbox>/lab-a-fabricgym/fabric/profiles/p.yaml  ->  lab-a-fabricgym/fabric/profiles/p
  <sandbox>/lab-b-fabricgym/fabric/profiles/p.yaml  ->  lab-b-fabricgym/fabric/profiles/p
[exit 1]
```

```text {caption="E22 files written"}
(nothing written)
```

### E23. `fabric list platforms` across labs {#e23}

Listing enumerates every lab dir and the library; duplicates are flagged (`--json` here, since the table's column widths depend on the path length).

```text {caption="E23 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── platforms/
│           └── physical-lab-a.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── platforms/
            ├── containerlab.yaml
            └── physical-lab-a.yaml
```

```console {caption="E23 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric list platforms --json
[
  {
    "name": "containerlab",
    "source": "conflict",
    "root": "<sandbox>/fabricgym/fabric/platforms",
    "conflict_roots": [
      "<sandbox>/lab-b-fabricgym/fabric/platforms",
      "<sandbox>/fabricgym/fabric/platforms"
    ]
  },
  {
    "name": "nic-host",
    "source": "shipped",
    "root": "<sandbox>/fabricgym/fabric/platforms"
  },
  {
    "name": "physical",
    "source": "shipped",
    "root": "<sandbox>/fabricgym/fabric/platforms"
  },
  {
    "name": "physical-l2",
    "source": "shipped",
    "root": "<sandbox>/fabricgym/fabric/platforms"
  },
  {
    "name": "physical-lab-a",
    "source": "conflict",
    "root": "<sandbox>/lab-a-fabricgym/fabric/platforms",
    "conflict_roots": [
      "<sandbox>/lab-a-fabricgym/fabric/platforms",
      "<sandbox>/lab-b-fabricgym/fabric/platforms"
    ]
  }
]
[exit 0]
```

```text {caption="E23 files written"}
(nothing written)
```

### E24. `fabric list sites` across labs {#e24}

Sites span every lab dir, the library and the shipped examples.

```text {caption="E24 layout before the command"}
<sandbox>/
├── fabricgym/
│   ├── config/
│   │   └── labs.yaml
│   └── fabric/  (library; shipped files not shown)
├── lab-a-fabricgym/
│   └── fabric/
│       └── sites/
│           ├── s.discovered.yaml
│           └── s.yaml
└── lab-b-fabricgym/
    └── fabric/
        └── sites/
            └── example-lab.yaml
```

```console {caption="E24 command and output, exit 0"}
<sandbox>/fabricgym$ fabricgym fabric list sites --json
[
  {
    "name": "example-aresone-lab",
    "where": "physical-l2",
    "source": "shipped",
    "root": "<sandbox>/fabricgym/fabric/examples/sites"
  },
  {
    "name": "example-gpu-rack",
    "where": "physical-l2",
    "source": "shipped",
    "root": "<sandbox>/fabricgym/fabric/examples/sites"
  },
  {
    "name": "example-lab",
    "where": "physical",
    "source": "conflict",
    "root": "<sandbox>/fabricgym/fabric/examples/sites",
    "conflict_roots": [
      "<sandbox>/lab-b-fabricgym/fabric/sites",
      "<sandbox>/fabricgym/fabric/examples/sites"
    ]
  },
  {
    "name": "example-nic-host",
    "where": "nic-host",
    "source": "shipped",
    "root": "<sandbox>/fabricgym/fabric/examples/sites"
  },
  {
    "name": "s",
    "where": "containerlab",
    "source": "custom",
    "root": "<sandbox>/lab-a-fabricgym/fabric/sites"
  }
]
[exit 0]
```

```text {caption="E24 files written"}
(nothing written)
```
