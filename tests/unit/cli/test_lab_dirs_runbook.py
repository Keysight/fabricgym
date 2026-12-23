"""Lab-dir resolution runbook: real CLI commands in a sandbox, checked against a golden doc.

Every scenario in ``SECTIONS`` builds a fresh sandbox (a copy of the shipped
library at ``<sandbox>/fabricgym/fabric``, sibling lab repos, a real
``config/labs.yaml``), runs one ``fabricgym ...`` command through the
real Typer app, and records the exit code, the output and every file the
command created, modified or deleted. The rendered page is
tests/unit/cli/golden/lab-dirs-runbook.md; regenerate it with::

    FABRICGYM_UPDATE_GOLDEN=1 uv run pytest tests/unit/cli/test_lab_dirs_runbook.py

Without the variable the test renders the page in memory and fails with a
unified diff if it differs from the committed file. To add a case, append a
``Scenario`` to the right section; ids are stable, so never renumber.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import pytest
from rich.console import Console
from typer.testing import CliRunner

from fabricgym._config.installation.payload import nos_shipped_files
from fabricgym._infrastructure.fabric.fabric_checks import BandwidthProbe

REPO = Path(__file__).resolve().parents[3]
GOLDEN = Path(__file__).parent / "golden" / "lab-dirs-runbook.md"
REGEN = "FABRICGYM_UPDATE_GOLDEN=1 uv run pytest tests/unit/cli/test_lab_dirs_runbook.py"
WIDTH = 2000  # wide enough that no line wraps, whatever the sandbox path length
WORKSPACE = "fabricgym"
LIB = f"{WORKSPACE}/fabric"
LAB_A = "lab-a-fabricgym/fabric"
LAB_B = "lab-b-fabricgym/fabric"
TWO_LABS = "lab_dirs:\n  - ../lab-a-fabricgym\n  - ../lab-b-fabricgym\n"
ONE_LAB = "lab_dirs:\n  - ../lab-a-fabricgym\n"


class _Inherit:
    """Sentinel: use the section's default config / labs."""


INHERIT: Any = _Inherit()
DIR = object()  # a files-mapping value: create an empty directory


@dataclass(frozen=True)
class Link:
    """A files-mapping value: a symlink to ``target`` (relative to the link's dir)."""

    target: str


# ---------------------------------------------------------------------------
# File contents used by the scenarios
# ---------------------------------------------------------------------------


def spec(name: str) -> str:
    """A containerlab point-to-point fabric that builds offline with the default site."""
    return (
        f"fabric: {name}\ntopology: point_to_point\nsize: {{ hosts: 2 }}\n"
        "roles:\n  host: { nos: linux }\n"
    )


def clab_site(name: str) -> str:
    return f"site: {name}\nwhere: containerlab\n"


def phys_spec(name: str) -> str:
    return f"fabric: {name}\ntopology: clos\nsize: {{spines: 2, leaves: 2, hosts_per_leaf: 0}}\n"


def phys_site(name: str) -> str:
    return (
        f"site: {name}\nwhere: physical\ninventory:\n"
        "  spines: [spine-a.example.com, spine-b.example.com]\n"
        "  leaves: [leaf-a.example.com, leaf-b.example.com]\n"
        "  credentials: lab\n"
    )


def example_lab_site(name: str) -> str:
    """The shipped example-lab site (pairs with examples/physical-sonic-frr), renamed."""
    text = (REPO / "fabric" / "examples" / "sites" / "example-lab.yaml").read_text()
    return text.replace("site: example-lab", f"site: {name}")


CREDS = "file_kind: credentials\ncredentials:\n  lab: {method: ssh_agent, username: admin}\n"
SHIPPED_CREDS = (
    "file_kind: credentials\ncredentials:\n  sonic-admin: {method: ssh_agent, username: admin}\n"
)


def bound_phys(name: str = "t", platform: str = "physical") -> str:
    return (
        f"file_kind: bound_topology\nname: {name}\ntemplate: clos\nparams: {{}}\n"
        f"platform: {platform}\ncredentials: lab\nnodes:\n"
        "- name: spine1\n  role: spine\n  tier: 1\n  profile: sonic-spine-frr\n  kind: sonic\n"
        "  nos_version: '202012'\n  interfaces:\n"
        "  - {name: Eth0, port_index: 1, peer: leaf1, peer_port: Eth0, ip: 10.0.0.0, "
        "prefix_len: 31}\n"
        "  bgp_asn: 65001\n  router_id: 10.0.0.1\n  host: spine-a\n  credential_ref: lab\n"
        "links:\n- {src_node: spine1, src_port: Eth0, dst_node: leaf1, dst_port: Eth0}\n"
    )


def bound_clab(name: str = "t", credentials: Optional[str] = None, platform="containerlab") -> str:
    creds = f"credentials: {credentials}\n" if credentials else ""
    return (
        f"file_kind: bound_topology\nname: {name}\ntemplate: point_to_point\nparams: {{}}\n"
        f"platform: {platform}\n{creds}nodes: []\nlinks: []\n"
    )


def deployed(name: str = "t", platform: str = "containerlab", credentials=None) -> str:
    creds = f"credentials: {credentials}\n" if credentials else ""
    return (
        f"file_kind: deployed_topology\nname: {name}\nstate: deployed\nplatform: {platform}\n"
        f"{creds}nodes: []\nlinks: []\nplatform_stash: {{}}\n"
    )


RUN_WRITES_NOTE = (
    "`run` is stubbed after topology resolution, so this page records no writes for it. A "
    "real run writes its results under `runs/` in the results root (`results/` in the "
    "workspace, or `$FABRICGYM_RESULTS_ROOT`) and, when it deploys a bound topology, "
    "`.fabricgym/last-deployed.yaml` in the cwd; neither goes into a lab dir. What can: "
    "while a run holds an impairment applied, it records it in "
    "`fabric/impairments/<topology>.yaml` of the topology's hierarchy (a lab, or the "
    "library), and an entry a killed run never restored stays there until "
    "`fabricgym impairments recover`. The file goes once its last entry is restored; the "
    "`fabric/impairments/` dir and its `.gitignore` stay."
)

CLAB_TOPOLOGY = (
    "name: tiny\ntopology:\n  defaults:\n    kind: linux\n  nodes:\n"
    "    leaf1: { group: leaf }\n    h1: {}\n    h2: {}\n"
    "  links:\n"
    '    - endpoints: ["leaf1:eth1", "h1:eth1"]\n'
    '    - endpoints: ["leaf1:eth2", "h2:eth1"]\n'
)


# ---------------------------------------------------------------------------
# Scenario table
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    why: str
    cmd: str  # as typed after `fabricgym`; `<sandbox>` is replaced by the sandbox path
    files: dict[str, Any] = field(default_factory=dict)  # sandbox-relative path -> text | DIR
    config: Any = INHERIT  # config/labs.yaml text; None = no file
    labs: Any = INHERIT  # lab repo roots created (with an empty fabric/) under the sandbox
    cwd: str = "fabricgym"
    note: str = ""
    surprise: str = ""  # why this behaviour may not be what the user wants


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    intro: str
    scenarios: list[Scenario]
    config: Optional[str] = TWO_LABS
    labs: tuple[str, ...] = ("lab-a-fabricgym", "lab-b-fabricgym")


SECTIONS: list[Section] = [
    Section(
        "A",
        "Config (`labs.yaml`)",
        "How `config/labs.yaml` is read. Each scenario runs `fabric init demo`, "
        "which has no input file, so where it writes shows which lab dirs were loaded.",
        config=None,
        labs=(),
        scenarios=[
            Scenario(
                "A1",
                "No config file",
                "With no config there are no lab dirs; the library is the write target.",
                "fabric init demo",
                labs=("lab-a-fabricgym",),
                note="lab-a-fabricgym exists but is not listed, so it is ignored.",
            ),
            Scenario(
                "A2",
                "One `~/` entry",
                "`~` expands to the home directory; one lab dir is the write target.",
                "fabric init demo",
                config="lab_dirs:\n  - ~/labs/lab-a-fabricgym\n",
                files={"home/labs/lab-a-fabricgym/fabric": DIR},
            ),
            Scenario(
                "A3",
                "A `~/` entry and a relative entry",
                "Relative entries resolve against the FabricGym repo; two labs need `--lab-dir`.",
                "fabric init demo",
                config="lab_dirs:\n  - ~/labs/lab-a-fabricgym\n  - ../lab-b-fabricgym\n",
                files={"home/labs/lab-a-fabricgym/fabric": DIR},
                labs=("lab-b-fabricgym",),
            ),
            Scenario(
                "A4",
                "Two entries, `--lab-dir` picks one",
                "`--lab-dir` takes the lab root, spelled relative to the cwd.",
                "fabric init demo --lab-dir ../lab-b-fabricgym",
                config="lab_dirs:\n  - ~/labs/lab-a-fabricgym\n  - ../lab-b-fabricgym\n",
                files={"home/labs/lab-a-fabricgym/fabric": DIR},
                labs=("lab-b-fabricgym",),
            ),
            Scenario(
                "A5",
                "Old `write_path` / `read_paths` keys",
                "No compatibility mode: the error prints the equivalent `lab_dirs:` block.",
                "fabric init demo",
                config=(
                    "write_path: ~/labs/lab-a-fabricgym/fabric\n"
                    "read_paths:\n  - ../lab-b-fabricgym/fabric\n  - ./fabric\n"
                ),
                files={"home/labs/lab-a-fabricgym/fabric": DIR},
                labs=("lab-b-fabricgym",),
                note="`./fabric` (the library) is dropped, and `~/` is kept as typed.",
            ),
            Scenario(
                "A6",
                "Entry ending in `/fabric`",
                "A lab dir is always the repo root; the error suggests the root.",
                "fabric init demo",
                config="lab_dirs:\n  - ../lab-a-fabricgym/fabric\n",
                labs=("lab-a-fabricgym",),
            ),
            Scenario(
                "A7",
                "Entry with no `fabric/` child",
                "A directory that is not a lab repo is rejected at load.",
                "fabric init demo",
                config="lab_dirs:\n  - ../lab-c-fabricgym\n",
                files={"lab-c-fabricgym/README.md": "a lab repo with no fabric/ yet\n"},
            ),
            Scenario(
                "A8",
                "Entry that does not exist",
                "A typo in `lab_dirs` fails the same way as a missing `fabric/`.",
                "fabric init demo",
                config="lab_dirs:\n  - ../lab-typo-fabricgym\n",
                surprise='A typo reads as a layout problem: a directory that does not exist gets the same "has no fabric/ subdirectory" message as one that exists without `fabric/`.',
            ),
            Scenario(
                "A9",
                "Nested lab dirs",
                "A lab inside another lab would put every inner file in two hierarchies.",
                "fabric init demo",
                config="lab_dirs:\n  - ../lab-a-fabricgym\n  - ../lab-a-fabricgym/inner-lab\n",
                files={"lab-a-fabricgym/inner-lab/fabric": DIR},
                labs=("lab-a-fabricgym",),
            ),
            Scenario(
                "A10",
                "The FabricGym repo listed as a lab dir",
                "The library is always searched and never listed.",
                "fabric init demo",
                config="lab_dirs:\n  - .\n",
            ),
            Scenario(
                "A11",
                "A lab dir inside the FabricGym repo",
                "Nesting is rejected against the FabricGym repo as well as other labs.",
                "fabric init demo",
                config="lab_dirs:\n  - ./labs/lab-a-fabricgym\n",
                files={"fabricgym/labs/lab-a-fabricgym/fabric": DIR},
            ),
            Scenario(
                "A12",
                "The same lab listed twice, two spellings",
                "Entries are compared after resolving, so spelling does not hide a duplicate.",
                "fabric init demo",
                config="lab_dirs:\n  - ../lab-a-fabricgym\n  - <sandbox>/lab-a-fabricgym\n",
                labs=("lab-a-fabricgym",),
            ),
            Scenario(
                "A13",
                "`lab_dirs` given as a string, not a list",
                "A one-lab config written without the list dash.",
                "fabric init demo",
                config="lab_dirs: ../lab-a-fabricgym\n",
                labs=("lab-a-fabricgym",),
            ),
            Scenario(
                "A14",
                "Empty config file",
                "An empty file is the same as no file.",
                "fabric init demo",
                config="",
            ),
            Scenario(
                "A15",
                "Run from a lab repo instead of the FabricGym repo",
                "The library and the config come from the workspace, wherever the command runs.",
                "fabric build p2p",
                cwd="lab-a-fabricgym",
                config=ONE_LAB,
                labs=("lab-a-fabricgym",),
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
                note="The cwd does not matter: the workspace's library and config are read, "
                "so lab A is a lab dir and the bound lands there.",
            ),
            Scenario(
                "A16",
                "A lab and a symlink to it, both listed",
                "Two spellings of one directory, one of them through a symlink.",
                "fabric init demo",
                config="lab_dirs:\n  - ../lab-a-fabricgym\n  - ../lab-a-link\n",
                labs=("lab-a-fabricgym",),
                files={"lab-a-link": Link("lab-a-fabricgym")},
                surprise=(
                    "Containment never resolves symlinks, so the symlinked spelling counts as "
                    "a second lab instead of being rejected as listed twice."
                ),
            ),
        ],
    ),
    Section(
        "B",
        "Naming a primary input",
        "How the spec named on `fabric build` is found. Labels match `.yaml` files by "
        "path suffix across every lab dir, the library and the shipped examples; a path "
        "to an existing file skips the search.",
        scenarios=[
            Scenario(
                "B1",
                "Bare label",
                "The everyday spelling.",
                "fabric build p2p",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "B2",
                "Label with `.yaml`",
                "Typing the suffix resolves the same file as the bare label.",
                "fabric build p2p.yaml",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "B3",
                "Label with a kind directory",
                "Extra leading path components narrow the suffix match.",
                "fabric build specs/p2p",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "B4",
                "`fabric/specs/p2p.yaml`",
                "Looks like a path into the library, but no such file exists there.",
                "fabric build fabric/specs/p2p.yaml",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
                note="Not a file relative to the cwd, so it is a label, and lab A's file "
                "ends with those components.",
            ),
            Scenario(
                "B5",
                "Label naming the lab",
                "The full suffix from the lab repo's name down.",
                "fabric build lab-a-fabricgym/fabric/specs/p2p",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "B6",
                "Absolute path",
                "An existing file is exact and skips the search.",
                "fabric build <sandbox>/lab-a-fabricgym/fabric/specs/p2p.yaml",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "B7",
                "Relative path into a lab",
                "A path relative to the cwd that lands inside a lab dir.",
                "fabric build ../lab-a-fabricgym/fabric/specs/p2p.yaml",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "B8",
                "Relative path in the FabricGym repo, outside `fabric/`",
                "A draft kept in the repo but outside the library has no hierarchy.",
                "fabric build ./drafts/p2p-draft.yaml",
                files={"fabricgym/drafts/p2p-draft.yaml": spec("p2p-draft")},
                surprise="The error says several lab dirs are configured, but not the actual reason: the input lies outside every lab dir.",
            ),
            Scenario(
                "B9",
                "Label in two labs",
                "Ambiguity lists every match with the shortest unique suffix.",
                "fabric build p2p",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                    f"{LAB_B}/specs/p2p.yaml": spec("p2p"),
                },
            ),
            Scenario(
                "B10",
                "Using the suggested suffix",
                "The tip from B9, typed back.",
                "fabric build lab-b-fabricgym/fabric/specs/p2p",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                    f"{LAB_B}/specs/p2p.yaml": spec("p2p"),
                },
            ),
            Scenario(
                "B11",
                "Label in a lab and in the library",
                "A lab file named like a shipped example does not override it.",
                "fabric build p2p-linux",
                files={f"{LAB_A}/specs/p2p-linux.yaml": spec("p2p-linux")},
            ),
            Scenario(
                "B12",
                "Suffix matching aligns on whole components",
                "`p2p` must not match `lab-p2p.yaml` or the shipped `p2p-linux.yaml`.",
                "fabric build p2p",
                files={f"{LAB_A}/specs/lab-p2p.yaml": spec("lab-p2p")},
            ),
            Scenario(
                "B13",
                "`p2p.yaml` in the cwd and `p2p` in a lab",
                "An existing path wins over a label.",
                "fabric build p2p.yaml",
                files={
                    "fabricgym/p2p.yaml": spec("p2p"),
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                },
                note="The cwd file is outside every lab dir, so with two labs it needs "
                "`--lab-dir`; lab A's p2p is never considered.",
                surprise="A stray `p2p.yaml` in the cwd silently wins over lab A's `specs/p2p.yaml`, and the error neither names the file it picked nor says that file is outside every lab dir.",
            ),
            Scenario(
                "B14",
                "Bare `p2p` with `p2p.yaml` in the cwd",
                "Only the exact typed path is checked; `p2p` is not a file in the cwd.",
                "fabric build p2p",
                files={
                    "fabricgym/p2p.yaml": spec("p2p"),
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                },
            ),
            Scenario(
                "B15",
                "A spec named like a lab dir",
                "`lab-a-fabricgym.yaml` in lab B is matched by its own name.",
                "fabric build lab-a-fabricgym",
                files={f"{LAB_B}/specs/lab-a-fabricgym.yaml": spec("lab-a-fabricgym")},
            ),
            Scenario(
                "B16",
                "Typing a lab dir's name as a label",
                "No spec has that name; a directory is never a match.",
                "fabric build lab-a-fabricgym",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "B17",
                "A non-`.yaml` file `p2p` next to `p2p.yaml`",
                "Labels only match `.yaml` files.",
                "fabric build p2p",
                files={
                    f"{LAB_A}/specs/p2p": "notes, not a spec\n",
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                },
            ),
            Scenario(
                "B18",
                "A `.yml` spec, by label",
                "Labels only match `.yaml`, so a `.yml` file is invisible to a label.",
                "fabric build p2p",
                files={f"{LAB_A}/specs/p2p.yml": spec("p2p")},
            ),
            Scenario(
                "B19",
                "A `.yml` spec, by path",
                "A path to an existing file is exact whatever its extension.",
                "fabric build ../lab-a-fabricgym/fabric/specs/p2p.yml",
                files={f"{LAB_A}/specs/p2p.yml": spec("p2p")},
            ),
            Scenario(
                "B20",
                "Path through a symlink to a lab",
                "The lab's spec, reached through a symlinked directory.",
                "fabric build ../lab-a-link/fabric/specs/p2p.yaml",
                files={
                    "lab-a-link": Link("lab-a-fabricgym"),
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                },
                surprise=(
                    "Containment never resolves symlinks, so this file counts as outside every "
                    "lab dir and needs `--lab-dir`, although it is lab A's spec."
                ),
            ),
        ],
    ),
    Section(
        "C",
        "Where writes land",
        "Writes go to the primary input's hierarchy. A library input adopts a lab through "
        "`--site` or `--lab-dir`; commands with no input use the only lab, or need "
        "`--lab-dir` when there are several.",
        scenarios=[
            Scenario(
                "C1",
                "Lab spec",
                "A lab input writes into its own lab.",
                "fabric build p2p",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "C2",
                "Library example",
                "A library input writes into the library, even with labs configured.",
                "fabric build p2p-linux",
            ),
            Scenario(
                "C3",
                "Library example with a lab A site",
                "The site adopts its lab: read lab A plus the library, write lab A.",
                "fabric build physical-sonic-frr --site lab-a-site",
                files={f"{LAB_A}/sites/lab-a-site.yaml": example_lab_site("lab-a-site")},
            ),
            Scenario(
                "C4",
                "Library example with `--lab-dir`",
                "Explicit adoption of lab B.",
                "fabric build p2p-linux --lab-dir ../lab-b-fabricgym",
            ),
            Scenario(
                "C5",
                "Library example, lab A site, `--lab-dir` lab B",
                "Two different labs chosen at once is an error naming both.",
                "fabric build physical-sonic-frr --site lab-a-site --lab-dir ../lab-b-fabricgym",
                files={f"{LAB_A}/sites/lab-a-site.yaml": example_lab_site("lab-a-site")},
            ),
            Scenario(
                "C6",
                "Lab A spec with `--lab-dir` lab B",
                "A lab input cannot be moved to another lab.",
                "fabric build p2p --lab-dir ../lab-b-fabricgym",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "C7",
                "Lab A spec with `--lab-dir` lab A",
                "Naming the input's own lab is accepted.",
                "fabric build p2p --lab-dir ../lab-a-fabricgym",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "C8",
                "Path outside every lab, two labs",
                "No hierarchy and no way to pick one.",
                "fabric build ../drafts/loose.yaml",
                files={"drafts/loose.yaml": spec("loose")},
                surprise="The error says several lab dirs are configured, but not the actual reason: the input lies outside every lab dir.",
            ),
            Scenario(
                "C9",
                "Path outside every lab, with `--lab-dir`",
                "`--lab-dir` chooses the write target.",
                "fabric build ../drafts/loose.yaml --lab-dir ../lab-b-fabricgym",
                files={"drafts/loose.yaml": spec("loose")},
            ),
            Scenario(
                "C10",
                "Path outside every lab, one lab",
                "The only lab is the write target.",
                "fabric build ../drafts/loose.yaml",
                config=ONE_LAB,
                files={"drafts/loose.yaml": spec("loose")},
            ),
            Scenario(
                "C11",
                "`--lab-dir <root>/fabric`",
                "The trailing `/fabric` is rejected with the root to use instead.",
                "fabric build p2p-linux --lab-dir ../lab-b-fabricgym/fabric",
            ),
            Scenario(
                "C12",
                "`--lab-dir` an unconfigured dir",
                "A file written there would never be read back.",
                "fabric build p2p-linux --lab-dir ../lab-c-fabricgym",
                files={"lab-c-fabricgym/fabric": DIR},
            ),
            Scenario(
                "C13",
                "`--output` label",
                "A bare label lands in the input's hierarchy under `bound/`.",
                "fabric build p2p --output mine",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "C14",
                "`--output` path",
                "Anything with `/` or `.yaml` is a path, taken as given (relative to the cwd).",
                "fabric build p2p --output out/p2p.yaml",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
                surprise="The path is relative to the cwd, so the bound lands in the FabricGym repo outside `fabric/`, where nothing reads it back. The success line prints only the relative path.",
            ),
            Scenario(
                "C15",
                "`--output` bare name with `.yaml`",
                "`mine.yaml` counts as a path, so it lands in the cwd, not in `bound/`.",
                "fabric build p2p --output mine.yaml",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
                surprise="A `.yaml` suffix makes `--output` a cwd-relative path, while on a primary label the suffix is ignored (B2). `mine.yaml` lands in the repo root, not in `bound/`.",
            ),
            Scenario(
                "C16",
                "`init`, no labs",
                "Library-only installs write into the library.",
                "fabric init demo",
                config=None,
            ),
            Scenario(
                "C17",
                "`init`, one lab",
                "The only lab is the write target.",
                "fabric init demo",
                config=ONE_LAB,
            ),
            Scenario(
                "C18",
                "`init`, two labs",
                "No default lab by order.",
                "fabric init demo",
            ),
            Scenario(
                "C19",
                "`init --lab-dir`, two labs",
                "The flag picks the lab.",
                "fabric init demo --lab-dir ../lab-b-fabricgym",
            ),
            Scenario(
                "C20",
                "`init --site`, two labs",
                "Site scaffolds follow the same rule as fabric scaffolds.",
                "fabric init s1 --site",
            ),
            Scenario(
                "C21",
                "`init --site --lab-dir`, two labs",
                "The site lands in the chosen lab's `sites/`.",
                "fabric init s1 --site --lab-dir ../lab-b-fabricgym",
            ),
            Scenario(
                "C22",
                "`import`, no labs",
                "Without `--directory`, import writes where `init` would.",
                "fabric import ../tiny.clab.yml --emit-site",
                config=None,
                files={"tiny.clab.yml": CLAB_TOPOLOGY},
            ),
            Scenario(
                "C23",
                "`import`, one lab",
                "The only lab is the write target.",
                "fabric import ../tiny.clab.yml --emit-site",
                config=ONE_LAB,
                files={"tiny.clab.yml": CLAB_TOPOLOGY},
            ),
            Scenario(
                "C24",
                "`import`, two labs",
                "No default lab by order.",
                "fabric import ../tiny.clab.yml",
                files={"tiny.clab.yml": CLAB_TOPOLOGY},
            ),
            Scenario(
                "C25",
                "`import --lab-dir`, two labs",
                "The flag picks the lab.",
                "fabric import ../tiny.clab.yml --lab-dir ../lab-b-fabricgym",
                files={"tiny.clab.yml": CLAB_TOPOLOGY},
            ),
            Scenario(
                "C26",
                "`import --directory`, two labs",
                "An explicit output directory needs no lab and uses the flat layout.",
                "fabric import ../tiny.clab.yml --directory ../imported --emit-site",
                files={"tiny.clab.yml": CLAB_TOPOLOGY},
            ),
            Scenario(
                "C27",
                "`import --directory --lab-dir`",
                "The two flags both choose the output, so they conflict.",
                "fabric import ../tiny.clab.yml --directory ../imported "
                "--lab-dir ../lab-b-fabricgym",
                files={"tiny.clab.yml": CLAB_TOPOLOGY},
            ),
        ],
    ),
    Section(
        "D",
        "`--site` naming",
        "`--site` takes an exact site name (`sites/<name>.yaml` in the command's hierarchy, "
        "plus the shipped examples) or a literal path: a value containing `/` or ending "
        "in `.yaml` is a path, relative to the cwd.",
        scenarios=[
            Scenario(
                "D1",
                "Site name",
                "The everyday spelling.",
                "fabric build p2p --site s",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                    f"{LAB_A}/sites/s.yaml": clab_site("s"),
                },
            ),
            Scenario(
                "D2",
                "`--site s.yaml`",
                "Ending in `.yaml` makes it a path relative to the cwd, not a name.",
                "fabric build p2p --site s.yaml",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                    f"{LAB_A}/sites/s.yaml": clab_site("s"),
                },
                surprise="`s.yaml` is read as a path relative to the cwd, not as the site name, and the error does not hint that `--site s` works. Spec labels (B2) and `--credentials` accept the suffix.",
            ),
            Scenario(
                "D3",
                "`--site sites/s`",
                "A `/` makes it a path too, with no `.yaml` added.",
                "fabric build p2p --site sites/s",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                    f"{LAB_A}/sites/s.yaml": clab_site("s"),
                },
                surprise="`sites/s` is also a cwd-relative path, with no `.yaml` added, so it never finds the lab's `sites/s.yaml`.",
            ),
            Scenario(
                "D4",
                "`--site` full relative path",
                "A path to the real file works.",
                "fabric build p2p --site ../lab-a-fabricgym/fabric/sites/s.yaml",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                    f"{LAB_A}/sites/s.yaml": clab_site("s"),
                },
            ),
            Scenario(
                "D5",
                "Site only in another lab, by name",
                "One command never reads across two lab dirs.",
                "fabric build p2p --site s",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                    f"{LAB_B}/sites/s.yaml": clab_site("s"),
                },
            ),
            Scenario(
                "D6",
                "Site only in another lab, by path",
                "The same cross-lab pairing as D5, spelled as a path.",
                "fabric build p2p --site ../lab-b-fabricgym/fabric/sites/s.yaml",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                    f"{LAB_B}/sites/s.yaml": clab_site("s"),
                },
            ),
            Scenario(
                "D7",
                "Site in a lab and in the shipped examples",
                "A lab site named like a shipped example site is a conflict.",
                "fabric build p2p --site example-lab",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                    f"{LAB_A}/sites/example-lab.yaml": example_lab_site("example-lab"),
                },
            ),
            Scenario(
                "D8",
                "`--site local`",
                "The built-in default site, spelled out; never touches disk.",
                "fabric build p2p --site local",
                files={f"{LAB_A}/specs/p2p.yaml": spec("p2p")},
            ),
            Scenario(
                "D9",
                "Library spec, site path into lab A",
                "Adoption also works when the site is given as a path.",
                "fabric build p2p-linux --site ../lab-a-fabricgym/fabric/sites/s.yaml",
                files={f"{LAB_A}/sites/s.yaml": clab_site("s")},
            ),
            Scenario(
                "D10",
                "Library spec, site name in two labs",
                "Adoption needs a unique site.",
                "fabric build p2p-linux --site s",
                files={
                    f"{LAB_A}/sites/s.yaml": clab_site("s"),
                    f"{LAB_B}/sites/s.yaml": clab_site("s"),
                },
            ),
            Scenario(
                "D11",
                "Library spec, shipped example site",
                "A site from the shipped examples does not adopt any lab.",
                "fabric build physical-sonic-frr --site example-lab",
            ),
            Scenario(
                "D12",
                "Site whose platform is only in another lab",
                "The site's `where:` names a platform, a named reference in the hierarchy.",
                "fabric build p2p --site s",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p"),
                    f"{LAB_A}/sites/s.yaml": "site: s\nwhere: physical-lab-b\n",
                    f"{LAB_B}/platforms/physical-lab-b.yaml": "{}\n",
                },
            ),
            Scenario(
                "D13",
                "Spec whose profile is only in another lab",
                "A profile named in the spec is a named reference in the hierarchy.",
                "fabric build p2p",
                files={
                    f"{LAB_A}/specs/p2p.yaml": spec("p2p").replace(
                        "host: { nos: linux }", "host: { profile: lab-b-host }"
                    ),
                    f"{LAB_B}/profiles/lab-b-host.yaml": (
                        REPO / "fabric" / "profiles" / "netshoot-host.yaml"
                    ).read_text(),
                },
            ),
        ],
    ),
    Section(
        "E",
        "Other commands",
        "Each command resolves its primary input, then reads only that hierarchy. "
        "Infrastructure is stubbed (see the top of the page), so these show resolution, "
        "errors and write targets only.",
        scenarios=[
            Scenario(
                "E1",
                "`deploy` a lab bound",
                "The deployed file lands next to the bound, in the same lab.",
                "fabric deploy -t t -o t",
                files={f"{LAB_A}/bound/t.yaml": bound_clab()},
            ),
            Scenario(
                "E2",
                "`deploy` with the platform only in another lab",
                "Platforms resolve in the bound's hierarchy only.",
                "fabric deploy -t t -o t",
                files={
                    f"{LAB_A}/bound/t.yaml": bound_clab(platform="physical-x"),
                    f"{LAB_B}/platforms/physical-x.yaml": "{}\n",
                },
                surprise="This cross-lab error exits 2 with Typer's usage panel; every other cross-lab error is a one-line ✗ with exit 1.",
            ),
            Scenario(
                "E3",
                "`deploy` with the credentials only in another lab",
                "Credentials resolve in the bound's hierarchy only.",
                "fabric deploy -t t -o t",
                files={
                    f"{LAB_A}/bound/t.yaml": bound_clab(credentials="lab"),
                    f"{LAB_B}/credentials/lab.yaml": CREDS,
                },
            ),
            Scenario(
                "E4",
                "`deploy -o` a path",
                "`--output` with a `/` is a path relative to the cwd.",
                "fabric deploy -t t -o out/t.yaml",
                files={f"{LAB_A}/bound/t.yaml": bound_clab()},
                surprise="As with `build --output`, the path is relative to the cwd, so the deployed file lands outside every hierarchy, where `run -t t` will not find it.",
            ),
            Scenario(
                "E5",
                "`drift` in one lab",
                "Bound, platform (library) and credentials (lab A) in one hierarchy.",
                "fabric drift -t t",
                files={
                    f"{LAB_A}/bound/t.yaml": bound_phys(),
                    f"{LAB_A}/credentials/lab.yaml": CREDS,
                },
            ),
            Scenario(
                "E6",
                "`drift` with credentials only in another lab",
                "The bound's embedded credentials label resolves in its own hierarchy.",
                "fabric drift -t t",
                files={
                    f"{LAB_A}/bound/t.yaml": bound_phys(),
                    f"{LAB_B}/credentials/lab.yaml": CREDS,
                },
            ),
            Scenario(
                "E7",
                "`drift --deployed` only in another lab",
                "`--deployed` is a secondary input; it stays in the bound's hierarchy.",
                "fabric drift -t t --desired --deployed d",
                files={
                    f"{LAB_A}/bound/t.yaml": bound_phys(),
                    f"{LAB_A}/credentials/lab.yaml": CREDS,
                    f"{LAB_B}/deployed/d.yaml": deployed("d", "physical"),
                },
            ),
            Scenario(
                "E8",
                "`cleanup` a lab deployed topology",
                "The deployed file is marked destroyed in place.",
                "fabric cleanup -t t",
                files={f"{LAB_A}/deployed/t.yaml": deployed()},
            ),
            Scenario(
                "E9",
                "`cleanup` with the platform only in another lab",
                "The platform lookup is scoped to the deployed file's hierarchy.",
                "fabric cleanup -t t",
                files={
                    f"{LAB_A}/deployed/t.yaml": deployed(platform="physical-x"),
                    f"{LAB_B}/platforms/physical-x.yaml": "{}\n",
                },
            ),
            Scenario(
                "E10",
                "`precheck` with `--lab-dir` of another lab",
                "Every primary-input command applies the same `--lab-dir` rule.",
                "fabric precheck -t t --lab-dir ../lab-b-fabricgym",
                files={f"{LAB_A}/deployed/t.yaml": deployed()},
            ),
            Scenario(
                "E11",
                "`adopt` with credentials only in another lab",
                "Same scoping as drift.",
                "fabric adopt -t t",
                files={
                    f"{LAB_A}/bound/t.yaml": bound_phys(),
                    f"{LAB_B}/credentials/lab.yaml": CREDS,
                },
            ),
            Scenario(
                "E12",
                "`discover` a lab spec with a lab site",
                "The discovered file lands beside the site, in the spec's lab.",
                "fabric discover phys --site lab --credentials lab",
                files={
                    f"{LAB_A}/specs/phys.yaml": phys_spec("phys"),
                    f"{LAB_A}/sites/lab.yaml": phys_site("lab"),
                    f"{LAB_A}/credentials/lab.yaml": CREDS,
                },
            ),
            Scenario(
                "E13",
                "`discover` a library spec with a lab site",
                "The site adopts its lab, so the discovered file lands in lab A.",
                "fabric discover physical-sonic-frr --site lab-a-site --credentials lab",
                files={
                    f"{LAB_A}/sites/lab-a-site.yaml": example_lab_site("lab-a-site"),
                    f"{LAB_A}/credentials/lab.yaml": SHIPPED_CREDS,
                },
            ),
            Scenario(
                "E14",
                "`discover` with the existing discovered file in the library",
                "The library is in the command's hierarchy, so its file is the prior state.",
                "fabric discover phys --site lab --credentials lab",
                files={
                    f"{LAB_A}/specs/phys.yaml": phys_spec("phys"),
                    f"{LAB_A}/sites/lab.yaml": phys_site("lab"),
                    f"{LAB_A}/credentials/lab.yaml": CREDS,
                    f"{LIB}/sites/lab.discovered.yaml": "cables: []\nvrf: {}\n",
                },
                surprise="Without `--apply`, a library discovered file is silently used as the prior state for a lab site. The hard stop asking to move it comes only with `--apply` (E15).",
            ),
            Scenario(
                "E15",
                "`discover --apply` with the existing discovered file in the library",
                "Writing it back anywhere but the lab is a hard stop, not a move.",
                "fabric discover phys --site lab --credentials lab --apply",
                files={
                    f"{LAB_A}/specs/phys.yaml": phys_spec("phys"),
                    f"{LAB_A}/sites/lab.yaml": phys_site("lab"),
                    f"{LAB_A}/credentials/lab.yaml": CREDS,
                    f"{LIB}/sites/lab.discovered.yaml": "cables: []\nvrf: {}\n",
                },
            ),
            Scenario(
                "E16",
                "`discover` with a stale discovered file in another lab",
                "A discovered file in a lab outside the command's hierarchy is not read at all.",
                "fabric discover phys --site lab --credentials lab",
                files={
                    f"{LAB_A}/specs/phys.yaml": phys_spec("phys"),
                    f"{LAB_A}/sites/lab.yaml": phys_site("lab"),
                    f"{LAB_A}/credentials/lab.yaml": CREDS,
                    f"{LAB_B}/sites/lab.discovered.yaml": "cables: []\nvrf: {}\n",
                },
                surprise="The rule is followed, but nothing tells you that a stale discovered file for the same site exists in another lab.",
            ),
            Scenario(
                "E17",
                "`run` a label in one lab",
                "`run` resolves deployed first, then bound, by uniqueness.",
                "run traffic -t t",
                files={
                    f"{LAB_A}/deployed/t.yaml": deployed(credentials="lab"),
                    f"{LAB_A}/credentials/lab.yaml": CREDS,
                },
                note=RUN_WRITES_NOTE,
            ),
            Scenario(
                "E18",
                "`run` a label in two labs",
                "Ambiguity, as for any primary label.",
                "run traffic -t t",
                files={
                    f"{LAB_A}/deployed/t.yaml": deployed(),
                    f"{LAB_B}/deployed/t.yaml": deployed(),
                },
                note=RUN_WRITES_NOTE,
            ),
            Scenario(
                "E19",
                "`run` a topology path outside every lab, two labs",
                "A deployed topology with no impairments and no credentials label needs no "
                "lab: the run resolves none and writes nothing to one. The dangling-impairment "
                "check still reads every lab's ledger for its name.",
                "run traffic -t ../elsewhere/t.yaml",
                files={"elsewhere/t.yaml": deployed()},
                note=RUN_WRITES_NOTE,
            ),
            Scenario(
                "E20",
                "`run` with the old config keys",
                "The migration message, with no traceback.",
                "run traffic -t t",
                config="write_path: ../lab-a-fabricgym/fabric\n",
                files={f"{LAB_A}/deployed/t.yaml": deployed()},
                note=RUN_WRITES_NOTE,
            ),
            Scenario(
                "E21",
                "`lint --profile` a draft outside every lab",
                "Explicit lint files are linted on their own, with no hierarchy.",
                "fabric lint --profile ./draft.yaml",
                files={"fabricgym/draft.yaml": "kind: sonic\n"},
            ),
            Scenario(
                "E22",
                "`lint --profile` an ambiguous label",
                "Lint labels use the same uniqueness rule.",
                "fabric lint --profile p",
                files={
                    f"{LAB_A}/profiles/p.yaml": "kind: sonic\n",
                    f"{LAB_B}/profiles/p.yaml": "kind: sonic\n",
                },
            ),
            Scenario(
                "E23",
                "`fabric list platforms` across labs",
                "Listing enumerates every lab dir and the library; duplicates are flagged "
                "(`--json` here, since the table's column widths depend on the path length).",
                "fabric list platforms --json",
                files={
                    f"{LAB_A}/platforms/physical-lab-a.yaml": "{}\n",
                    f"{LAB_B}/platforms/physical-lab-a.yaml": "{}\n",
                    f"{LAB_B}/platforms/containerlab.yaml": "{}\n",
                },
            ),
            Scenario(
                "E24",
                "`fabric list sites` across labs",
                "Sites span every lab dir, the library and the shipped examples.",
                "fabric list sites --json",
                files={
                    f"{LAB_A}/sites/s.yaml": clab_site("s"),
                    f"{LAB_A}/sites/s.discovered.yaml": "cables: []\nvrf: {}\n",
                    f"{LAB_B}/sites/example-lab.yaml": example_lab_site("example-lab"),
                },
            ),
        ],
    ),
]


# ---------------------------------------------------------------------------
# Stubs for the layers that would touch hosts or containers
# ---------------------------------------------------------------------------

STUBBED_LAYERS = [
    "Platform deployers (containerlab and physical): `deploy` returns an empty deployed "
    "topology, `destroy` only marks the deployed file destroyed (as the real deployers do).",
    "Post-deploy connectivity and bandwidth probes (`_check_connectivity`, `_probe_bandwidth`).",
    "`discover` probes: `discover_for_inventory` returns no cables, `probe_host_vrfs` "
    "returns no VRFs.",
    "`drift` / `adopt` device access: `build_node_executors` returns no executors, "
    "`DriftChecker` finds no drift, `adopt.probe_all` returns the bound unchanged.",
    "`run`: `execute_workload` is replaced by a probe that prints the resolved topology, "
    "then, when the run needs a lab (impairments, `--ignore-dangling-impairments`, a "
    "credentials label, or a bound topology to deploy), calls the real "
    "`_topology_hierarchy` and prints the hierarchy it picks; a run that needs none "
    "resolves no lab. Before anything deploys, every run, lab or not, checks the "
    "fabric's ledger in every configured hierarchy. "
    "Lines it prints start with `(stub)`. Nothing `run` would write (results, "
    "`.fabricgym/last-deployed.yaml`, `fabric/impairments/`) is captured.",
]


class _StubDeployer:
    def __init__(self, **_: Any) -> None:
        pass

    def deploy(self, bound, **_: Any):  # noqa: ANN001
        from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState

        return DeployedTopology(
            name=bound.name,
            state=DeploymentState.DEPLOYED,
            platform=bound.platform,
            nodes=[],
            links=[],
            platform_stash={},
        )

    def destroy(self, deployed, *, reason: str, topology_path=None, **_: Any) -> None:  # noqa: ANN001
        deployed.mark_destroyed(reason, path=topology_path)


def _run_probe(
    *,
    console,  # noqa: ANN001
    topology,  # noqa: ANN001
    workload: str,
    credentials: str | None = None,
    impairments_file=None,  # noqa: ANN001
    ignore_dangling_impairments: bool = False,
    **_: Any,
) -> None:
    from fabricgym._cli.run_execution import (
        _topology_hierarchy,
        detect_topology_type,
        run_needs_lab,
    )
    from fabricgym._domain.fabric.deployed import DeployedTopology

    kind = detect_topology_type(topology)
    console.print(f"(stub) {workload} would run against {topology} ({kind})")
    # A bound topology needs a lab whatever its label; only a deployed one's matters.
    embedded = DeployedTopology.load_yaml(topology).credentials if kind == "deployed" else None
    if not run_needs_lab(
        impairments_file=impairments_file,
        ignore_dangling=ignore_dangling_impairments,
        cred_label=credentials or embedded,
        topo_kind=kind,
    ):
        console.print("(stub) no lab needed: no impairments, credentials label or deploy")
        return
    h = _topology_hierarchy(topology)
    console.print(
        f"(stub) the impairment ledger, credentials and deploy inputs resolve in {h.fabric_dir}"
    )


def _install_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    import fabricgym._cli.fabric as fabric_cli
    import fabricgym._cli.main as main_cli
    import fabricgym._cli.run as run_cli
    import fabricgym._cli.telemetry as telemetry_cli
    from fabricgym._infrastructure.fabric.drift_checker import DriftChecker

    monkeypatch.setattr(
        "fabricgym._infrastructure.fabric.containerlab_deployer.NewContainerlabDeployer",
        _StubDeployer,
    )
    monkeypatch.setattr(
        "fabricgym._infrastructure.fabric.physical_deployer.PhysicalPlatformDeployer",
        _StubDeployer,
    )
    monkeypatch.setattr(fabric_cli, "_check_connectivity", lambda *a, **k: True)
    monkeypatch.setattr(
        fabric_cli,
        "_probe_bandwidth",
        lambda *a, **k: BandwidthProbe(None, "fewer than 2 hosts that can run iperf3"),
    )
    monkeypatch.setattr(fabric_cli, "discover_for_inventory", lambda inv, store: [])
    monkeypatch.setattr(fabric_cli, "probe_host_vrfs", lambda ex: {})
    monkeypatch.setattr(fabric_cli, "build_node_executors", lambda bound, store: ({}, {}))
    monkeypatch.setattr(DriftChecker, "verify", lambda self, *a, **k: None)
    monkeypatch.setattr(DriftChecker, "verify_desired", lambda self, *a, **k: [])
    monkeypatch.setattr(DriftChecker, "verify_attestation", lambda self, *a, **k: [])
    monkeypatch.setattr(
        "fabricgym._infrastructure.fabric.adopt.probe_all", lambda bound, **k: bound
    )
    monkeypatch.setattr("fabricgym._cli.run_execution.execute_workload", _run_probe)
    # Fixed-width, colourless consoles so output never wraps or carries ANSI codes.
    for mod in (fabric_cli, run_cli, telemetry_cli, main_cli):
        monkeypatch.setattr(
            mod, "console", Console(width=WIDTH, color_system=None, highlight=False, soft_wrap=True)
        )
    # configure_logging mutates process-global structlog state; keep it out of other tests.
    monkeypatch.setattr("fabricgym._utils.logging.configure_logging", lambda **k: None)


# ---------------------------------------------------------------------------
# Sandbox, execution, normalization
# ---------------------------------------------------------------------------

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# Every build logs these (template plugins register twice); whether they reach the
# captured output depends on logging state other tests leave behind, so drop them.
_PLUGIN_NOISE = re.compile(r"^Template plugin '[^']+': Template '[^']+' is already registered$")


def _snapshot(root: Path) -> dict[str, str]:
    """sandbox-relative path -> content hash (files) or "<dir>" (directories)."""
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            out[rel] = f"<link {os.readlink(p)}>"
        else:
            out[rel] = "<dir>" if p.is_dir() else hashlib.sha1(p.read_bytes()).hexdigest()
    return out


def _build_sandbox(
    sandbox: Path, library: Path, section: Section, sc: Scenario
) -> tuple[Optional[str], set[str]]:
    shutil.copytree(library, sandbox / LIB)
    shipped = {f"{LIB}/{k}" for k in _snapshot(sandbox / LIB)}
    labs = section.labs if sc.labs is INHERIT else sc.labs
    for lab in labs:
        (sandbox / lab / "fabric").mkdir(parents=True)
    for rel, content in sc.files.items():
        p = sandbox / rel
        if content is DIR:
            p.mkdir(parents=True, exist_ok=True)
        elif isinstance(content, Link):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.symlink_to(content.target)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
    config = section.config if sc.config is INHERIT else sc.config
    if config is not None:
        labs_file = sandbox / WORKSPACE / "config" / "labs.yaml"
        labs_file.parent.mkdir(parents=True, exist_ok=True)
        labs_file.write_text(config.replace("<sandbox>", str(sandbox)))
    return config, shipped


def _normalizer(sandbox: Path):
    forms = sorted({str(sandbox), os.path.realpath(sandbox)}, key=len, reverse=True)
    home = [f"{f}/home" for f in forms]

    def norm(text: str) -> str:
        text = _ANSI.sub("", text)
        for h in home:
            text = text.replace(h, "~")
        for f in forms:
            text = text.replace(f, "<sandbox>")
        lines = [ln.rstrip() for ln in text.splitlines() if not _PLUGIN_NOISE.match(ln)]
        # Typer's error panel pads to the full terminal width; trim the padding.
        lines = [re.sub(r"\s{2,}│$", " │", re.sub(r"─{3,}", "───", ln)) for ln in lines]
        while lines and not lines[-1]:
            lines.pop()
        return "\n".join(lines)

    return norm


def _tree(snapshot: dict[str, str], shipped: set[str]) -> str:
    """Compact tree of the sandbox, hiding the shipped library content."""
    shown = [k for k in snapshot if k not in shipped or k == LIB]
    # Keep only leaves: files, and directories with nothing shown below them.
    leaves = [
        k for k in shown if snapshot[k] != "<dir>" or not any(o.startswith(k + "/") for o in shown)
    ]
    if f"{WORKSPACE}/config/labs.yaml" not in snapshot:
        leaves.append(f"{WORKSPACE}/config/(no labs.yaml)")
    tree: dict[str, Any] = {}
    for k in sorted(leaves):
        node = tree
        parts = k.split("/")
        for i, part in enumerate(parts):
            is_dir = i < len(parts) - 1 or snapshot.get(k) == "<dir>"
            node = node.setdefault(part + ("/" if is_dir else ""), {})
    lines = ["<sandbox>/"]

    def walk(node: dict[str, Any], prefix: str, path: str) -> None:
        items = sorted(node.items())
        for i, (name, child) in enumerate(items):
            last = i == len(items) - 1
            label = name
            if f"{path}{name}".rstrip("/") == LIB:
                label += "  (library; shipped files not shown)"
            value = snapshot.get(f"{path}{name}", "")
            if value.startswith("<link "):
                label += f" -> {value[len('<link ') : -1]}"
            lines.append(f"{prefix}{'└── ' if last else '├── '}{label}")
            walk(child, prefix + ("    " if last else "│   "), f"{path}{name}")

    walk(tree, "", "")
    return "\n".join(lines)


def _writes(before: dict[str, str], after: dict[str, str]) -> str:
    rows: list[str] = []
    for k in sorted(set(before) | set(after)):
        b, a = before.get(k), after.get(k)
        if "<dir>" in (a, b) or str(a).startswith("<link ") or str(b).startswith("<link "):
            continue
        if b is None:
            rows.append(f"+ {k}")
        elif a is None:
            rows.append(f"- {k}")
        elif a != b:
            rows.append(f"~ {k}")
    return "\n".join(rows) if rows else "(nothing written)"


@dataclass
class Outcome:
    tree: str
    config: Optional[str]
    exit_code: int
    output: str
    writes: str
    traceback: Optional[str] = None


def _use_workspace(mp: pytest.MonkeyPatch, workspace: Path) -> None:
    """Make the sandbox's ``fabricgym/`` the installation's workspace, whatever the cwd.

    The bootstrap directory stays the test installation's, outside the sandbox: a run's
    locks are taken there, and are not writes this page records.
    """
    from fabricgym import installation
    from fabricgym._config.installation.api import _reset_current_cache
    from fabricgym._config.installation.record import CoreRecord, InstallRecord

    inst = installation.Installation(
        bootstrap_dir=installation.current().bootstrap_dir,
        workspace=workspace,
        rule="env",
        record=InstallRecord(workspace=str(workspace), fabricgym=CoreRecord(version="0")),
    )
    _reset_current_cache()
    mp.setattr(installation, "open", lambda **_: inst)


def _run(
    sc: Scenario, section: Section, library: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> Outcome:
    from fabricgym._cli.main import app

    # Real path: the cwd is reported resolved, and containment never resolves symlinks.
    sandbox = Path(os.path.realpath(root)) / sc.id.lower()
    config, shipped = _build_sandbox(sandbox, library, section, sc)
    norm = _normalizer(sandbox)
    before = _snapshot(sandbox)
    tree = _tree(before, shipped)
    argv = [a.replace("<sandbox>", str(sandbox)) for a in shlex.split(sc.cmd)]
    with monkeypatch.context() as mp:
        mp.chdir(sandbox / sc.cwd)
        mp.setenv("HOME", str(sandbox / "home"))
        _use_workspace(mp, sandbox / WORKSPACE)
        result = CliRunner().invoke(
            app,
            argv,
            env={
                "COLUMNS": str(WIDTH),
                "FORCE_COLOR": None,
                "NO_COLOR": "1",
                "FABRICGYM_DISABLE_COMPLETION_CHECK": "1",
            },
        )
    tb = None
    if result.exception is not None and not isinstance(result.exception, SystemExit):
        tb = norm("".join(traceback.format_exception(result.exception)))
    return Outcome(
        tree=tree,
        config=config,
        exit_code=result.exit_code,
        output=norm(result.output),
        writes=_writes(before, _snapshot(sandbox)),
        traceback=tb,
    )


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _yaml_block(config: Optional[str], caption: str = "config/labs.yaml") -> str:
    if config is None:
        return "No `config/labs.yaml`.\n"
    if not config.strip():
        return "`config/labs.yaml` exists but is empty.\n"
    return f'```yaml {{caption="{caption}"}}\n{config.rstrip()}\n```\n'


def _glance(section: Section, outcomes: list[Outcome]) -> str:
    """One table row per scenario: command, exit code, files written."""
    rows = ["| Scenario | Command | Exit | Written |", "|---|---|---|---|"]
    for sc, out in zip(section.scenarios, outcomes, strict=True):
        written = out.writes.splitlines()
        cell = "—" if written == ["(nothing written)"] else "<br>".join(f"`{w}`" for w in written)
        rows.append(
            f"| [{sc.id}](#{sc.id.lower()}) {'⚠ ' if sc.surprise else ''}{sc.title} | "
            f"`fabricgym {sc.cmd}` | "
            f"{out.exit_code} | {cell} |"
        )
    return "\n".join(rows) + "\n"


def _render_header() -> str:
    stubs = "\n".join(f"- {s}" for s in STUBBED_LAYERS)
    return f"""# Lab-dir resolution runbook

*How every `fabricgym` command finds its inputs and where it writes, across the
FabricGym library and configured lab dirs. Each scenario below is a real CLI
run in a scratch sandbox; the page is generated and checked by
`tests/unit/cli/test_lab_dirs_runbook.py`, so it always matches the code.*

[TOC]

## How to read this page {{#how-to-read}}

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

{stubs}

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
{REGEN}
```
"""


def _render_scenario(sc: Scenario, out: Outcome, section_config: Optional[str]) -> str:
    parts = [f"### {sc.id}. {sc.title} {{#{sc.id.lower()}}}\n", f"{sc.why}\n"]
    if out.config != section_config:
        parts.append(_yaml_block(out.config))
    parts.append(f'```text {{caption="{sc.id} layout before the command"}}\n{out.tree}\n```\n')
    transcript = f"<sandbox>/{sc.cwd}$ fabricgym {sc.cmd}\n"
    if out.output:
        transcript += f"{out.output}\n"
    transcript += f"[exit {out.exit_code}]"
    parts.append(
        f'```console {{caption="{sc.id} command and output, exit {out.exit_code}"}}\n'
        f"{transcript}\n```\n"
    )
    parts.append(f'```text {{caption="{sc.id} files written"}}\n{out.writes}\n```\n')
    if sc.note:
        parts.append(f"> [!NOTE]\n> {sc.note}\n")
    if sc.surprise:
        parts.append(f"> [!WARNING]\n> **May not be what you want.** {sc.surprise}\n")
    return "\n".join(parts)


def render_runbook(
    library: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, list[str]]:
    """The rendered page, and one entry per scenario that raised instead of exiting."""
    _install_stubs(monkeypatch)
    chunks = [_render_header()]
    crashes: list[str] = []
    for section in SECTIONS:
        chunks.append(f"## {section.id}. {section.title} {{#{section.id.lower()}}}\n")
        chunks.append(f"{section.intro}\n")
        chunks.append(_yaml_block(section.config, "config/labs.yaml (section default)"))
        outcomes = [_run(sc, section, library, root, monkeypatch) for sc in section.scenarios]
        chunks.append(_glance(section, outcomes))
        for sc, out in zip(section.scenarios, outcomes, strict=True):
            if out.traceback is not None:
                crashes.append(f"{sc.id} (fabricgym {sc.cmd}):\n{out.traceback}")
            chunks.append(_render_scenario(sc, out, section.config))
    return "\n".join(chunks), crashes


# Tracked library files that are write targets or local config, not shipped content.
_NOT_SHIPPED = ("fabric/bound/", "fabric/deployed/", "fabric/credentials/")


def _shipped_library(dest: Path) -> Path:
    """Copy the git-tracked library only.

    A developer's untracked or ignored files (local sites, specs, inventories,
    labs.yaml) must never reach the sandbox: they would make the golden
    machine-dependent and could put real lab names into it.
    """
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "fabric"], cwd=REPO, capture_output=True, check=True, text=True
    ).stdout.split("\0")
    for rel in tracked:
        if not rel or rel.startswith(_NOT_SHIPPED):
            continue
        target = dest / Path(rel).relative_to("fabric")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, target)
    # SONiC's profiles and routing template ship from its package, not the repo's fabric/.
    for rel, source in nos_shipped_files().items():
        target = dest / Path(rel).relative_to("fabric")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    return dest


@pytest.mark.unit
def test_lab_dirs_runbook_matches_golden(tmp_path, monkeypatch):
    ids = [sc.id for s in SECTIONS for sc in s.scenarios]
    assert len(ids) == len(set(ids)), "scenario ids must be unique"
    library = _shipped_library(tmp_path / "shipped-fabric")
    rendered, crashes = render_runbook(library, tmp_path / "s", monkeypatch)
    # A traceback is a bug in the CLI, never something to bake into the runbook.
    assert not crashes, "scenarios raised instead of exiting cleanly:\n\n" + "\n\n".join(crashes)
    if os.environ.get("FABRICGYM_UPDATE_GOLDEN") == "1":
        GOLDEN.write_text(rendered)
        return
    assert GOLDEN.exists(), f"missing {GOLDEN}; regenerate with: {REGEN}"
    committed = GOLDEN.read_text()
    if rendered != committed:
        diff = "".join(
            difflib.unified_diff(
                committed.splitlines(keepends=True),
                rendered.splitlines(keepends=True),
                fromfile=str(GOLDEN.relative_to(REPO)),
                tofile="rendered",
            )
        )
        pytest.fail(f"lab-dirs runbook is stale; review and regenerate with: {REGEN}\n{diff}")
