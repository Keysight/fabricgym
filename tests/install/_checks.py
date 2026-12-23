"""Checks every scenario shares: the shipped manifest, and the installation being found."""

from __future__ import annotations

import base64
import csv
import io
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from ._container import Container

HOME = "/home/tester"

# The first five lines of the bootstrap directory's fabricgym.yaml (docs/site/contributing/design/installation.md#model).
TRACKING_HEADER = [
    "# FabricGym installation tracking. This file records where the workspace is",
    "# and which versions and files were set up. It is the only configuration in",
    "# this directory, and it is for setup and installation tracking only.",
    "# Every other setting goes in <workspace>/config/ (see fabricgym.local.yaml",
    "# there); `fabricgym setup verify` prints the path. Do not put settings here.",
]

# The header of a fresh config/fabricgym.local.yaml (configuration guide, "The .local rule").
LOCAL_HEADER = (
    "# FabricGym local settings: yours, overriding config/fabricgym.yaml beside it.\n"
    "# Written by `fabricgym setup` from the wizard's answers; the refresh never\n"
    "# changes it. Every available setting: config/fabricgym.local.yaml.example.\n"
)

# configuration.md, "Setting up": setup's block when no later command would find it.
NOT_FOUND_HINT = "Not found from here without --bootstrap-dir or FABRICGYM_BOOTSTRAP_DIR."

GITIGNORE = (
    "results/\nconfig/*.local.*\n!config/*.local.*.example\nconfig/labs.yaml\n"
    "telemetry/gnmic.yaml\ntelemetry/prometheus/scrape.d/\n"
)

# What a bare setup reports under "Created:", in order (docs/site/contributing/design/installation.md#setup; the
# configuration guide's report example), for the default bootstrap directory and workspace.
CREATED_PATHS = [
    f"  {HOME}/.fabricgym",
    f"  {HOME}/.fabricgym/fabricgym.yaml",
    f"  {HOME}/fabricgym",
    f"  {HOME}/fabricgym/results/runs",
    f"  {HOME}/fabricgym/results/reports",
    f"  {HOME}/fabricgym/results/experiments",
    f"  {HOME}/fabricgym/config/labs.yaml",
    f"  {HOME}/fabricgym/.gitignore",
    f"  {HOME}/fabricgym/config/fabricgym.local.yaml",
]

PAYLOAD = "fabricgym/_payload/"
# Read from the package, not copied into the workspace (D9).
NOT_COPIED = PAYLOAD + "workloads/"
# Core's in-wheel NOS packages ship their profiles and config templates from
# their own package data, to the same fabric/ directories (payload.py,
# nos_shipped_files). Named, not matched: a new one should fail here first.
NOS_DATA = re.compile(r"fabricgym/(?:sonic|nxos)/data/(profiles|configs)/(.+)")

_READ_RECORD = (
    "python3 -c 'import importlib.metadata as m;"
    ' print(m.distribution("fabricgym").read_text("RECORD"), end="")\''
)


def nos_workspace_files(tree: Path) -> set[str]:
    """The workspace paths core's NOS packages ship, from a source tree's package data."""
    found = set()
    for path in tree.joinpath("fabricgym").rglob("*"):
        nos = NOS_DATA.fullmatch(path.relative_to(tree).as_posix())
        if nos and path.is_file():
            found.add(f"fabric/{nos[1]}/{nos[2]}")
    return found


def shipped_manifest(c: Container) -> dict[str, str]:
    """The installed wheel's shipped files: workspace-relative path to sha256 hex.

    The wheel has no manifest file of its own, so this is its ``RECORD``
    entries under the payload, minus the files the workspace never receives,
    plus the files core's NOS packages ship, at their workspace paths.
    """
    manifest = {}
    for path, digest, _size in csv.reader(io.StringIO(c.ok(_READ_RECORD).out)):
        # pip appends the .pyc files it compiled with no hash: not from the wheel.
        if not digest:
            continue
        nos = NOS_DATA.fullmatch(path)
        if nos:
            rel = f"fabric/{nos[1]}/{nos[2]}"
        elif path.startswith(PAYLOAD) and not path.startswith(NOT_COPIED):
            rel = path.removeprefix(PAYLOAD)
        else:
            continue
        algorithm, _, encoded = digest.partition("=")
        assert algorithm == "sha256", f"RECORD hash for {path} is {digest!r}"
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        assert rel not in manifest, f"{rel} ships twice"
        manifest[rel] = raw.hex()
    assert manifest, "the installed wheel's RECORD lists no shipped files"
    return manifest


def _component_lines(lines: list[str], start: int) -> list[str]:
    """The indented lines after the installation block's last labelled line."""
    block = []
    for line in lines[start + 1 :]:
        if not line.startswith("  "):
            break
        block.append(line)
    return block


def assert_found(
    c: Container,
    *,
    version: str,
    bootstrap: str,
    workspace: str,
    rule: str,
    cwd: str = "/tmp",
    env: Mapping[str, str] | None = None,
    command: str = "fabricgym",
    not_initialized: Collection[str] = (),
) -> None:
    """``--version`` works and ``setup verify`` from ``cwd`` finds a sound installation.

    The components named in ``not_initialized`` must instead report their first-use
    step as not run, with the fake plugins' ``not initialized`` problem under it
    (configuration guide, "Inspecting and upgrading"); every other component is clean.
    The exit status of ``setup verify`` is not asserted: its environment checks
    fail in a container with no Docker or containerlab.
    """
    shown = c.ok(f"{command} --version", cwd=cwd, env=env).out
    assert f"FabricGym v{version}" in shown.splitlines(), shown

    verify = c.run(f"{command} setup verify", cwd=cwd, env=env)
    report = f"--- stdout\n{verify.out}--- stderr\n{verify.err}"
    lines = verify.out.splitlines()
    settings = f"Settings file:       {workspace}/config/fabricgym.local.yaml"
    for expected in (
        f"Bootstrap directory: {bootstrap} (found by: {rule})",
        f"Workspace:           {workspace}",
        settings,
    ):
        assert expected in lines, f"no line {expected!r}\n{report}"
    components = _component_lines(lines, lines.index(settings))
    assert components, f"no component lines\n{report}"
    for name in not_initialized:
        pattern = re.compile(rf"  {re.escape(name)}: recorded (\S+), installed \1; not initialized")
        at = next((i for i, line in enumerate(components) if pattern.fullmatch(line)), None)
        assert at is not None, f"no not-initialized line for {name}\n{report}"
        assert components[at + 1 : at + 2] == ["    problem: not initialized"], report
        del components[at : at + 2]
    for line in components:
        assert "install pending" not in line and "not initialized" not in line, report
        assert not line.startswith("    problem:"), f"a component has a problem\n{report}"


def report_lines(out: str) -> list[str]:
    """Setup's report: from ``Bootstrap directory:`` through the ``Shipped files:`` line.

    What follows is the installation block and the environment checks, which
    ``setup verify`` also prints.
    """
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Bootstrap directory:"))
    end = next(i for i, line in enumerate(lines) if line.startswith("Shipped files:"))
    return lines[start : end + 1]


def assert_bare_non_interactive(c: Container, manifest: Mapping[str, str], out: str) -> None:
    """What a bare ``setup --non-interactive`` leaves in an empty HOME (docs/site/contributing/design/installation.md#setup)."""
    tracking = c.read("~/.fabricgym/fabricgym.yaml")
    assert tracking.splitlines()[:5] == TRACKING_HEADER
    assert yaml.safe_load(tracking)["workspace"] == f"{HOME}/fabricgym"
    ws = c.tree("~/fabricgym")
    assert {p: ws.get(p) for p in manifest} == dict(manifest)
    # pip byte-compiles the payload's .py files; those .pyc files are not shipped.
    assert not [p for p in ws if "__pycache__" in p or p.endswith(".pyc")]
    assert c.read("~/fabricgym/config/fabricgym.local.yaml") == LOCAL_HEADER + "config_version: 1\n"
    assert yaml.safe_load(c.read("~/fabricgym/config/labs.yaml")) == {"lab_dirs": []}
    assert c.read("~/fabricgym/.gitignore") == GITIGNORE
    for d in ("runs", "reports", "experiments"):
        assert c.exists(f"~/fabricgym/results/{d}"), d
    assert report_lines(out) == [
        f"Bootstrap directory: {HOME}/.fabricgym",
        f"Workspace:           {HOME}/fabricgym",
        "Created:",
        *CREATED_PATHS,
        f"Shipped files: {len(manifest)} added, 0 updated, 0 removed, 0 unchanged",
    ]
    # Setup's installation block names how a later command finds it (configuration
    # guide, "Setting up": the report example and the found-by rule after it).
    lines = out.splitlines()
    assert f"Bootstrap directory: {HOME}/.fabricgym (found by: home)" in lines
    assert NOT_FOUND_HINT not in lines


GUIDE = "docs/site/guides/configuration.md"
_QUESTIONS_HEADING = "### The setup questions {#questions}"
_CODE = re.compile(r"`([^`]*)`")
# An "Allowed answers" cell that is a set of choices: `a` or `b`, `a`, `b` or `c`.
_CHOICES = re.compile(r"`[^`]+`(?:(?:, | or )`[^`]+`)*")


def _quoted(cell: str) -> str:
    match = _CODE.fullmatch(cell)
    assert match, f"{GUIDE}: expected one quoted value in the cell, got {cell!r}"
    return match.group(1)


@dataclass(frozen=True)
class GuideQuestion:
    prompt: str
    default: str
    choices: tuple[str, ...]


def questions_from_guide(repo: Path) -> list[GuideQuestion]:
    """The wizard's questions, in order, from the configuration guide's "The setup questions".

    A default of ``none`` is empty. An "Allowed answers" cell made only of quoted words
    joined by ``or`` or commas is a choice set; any other cell describes free text.
    """
    lines = (repo / GUIDE).read_text().splitlines()
    start = lines.index(_QUESTIONS_HEADING)
    table = next(i for i in range(start, len(lines)) if lines[i].startswith("| Prompt |"))
    questions = []
    for line in lines[table + 2 :]:
        if not line.startswith("|"):
            break
        prompt, default, allowed, _written_to = (c.strip() for c in line.strip("|").split(" | "))
        questions.append(
            GuideQuestion(
                prompt=_quoted(prompt),
                default="" if default == "none" else _quoted(default),
                choices=tuple(_CODE.findall(allowed)) if _CHOICES.fullmatch(allowed) else (),
            )
        )
    assert questions, f"no questions under {_QUESTIONS_HEADING!r} in {GUIDE}"
    return questions


def prompt_line(q: GuideQuestion) -> str:
    """The prompt as the wizard shows it (configuration guide, "The setup questions"):
    choices in brackets, the default in parentheses with ``~`` expanded, then ``: ``."""
    line = q.prompt
    if q.choices:
        line += f" [{'/'.join(q.choices)}]"
    if q.default:
        default = HOME + q.default[1:] if q.default.startswith("~/") else q.default
        line += f" ({default})"
    return line + ": "


INSTALL_PAGE = "docs/site/start/install.md"
_CLONE_HEADING = "### A clone {#clone}"


def clone_instructions(repo: Path) -> list[str]:
    """The fenced ``bash`` blocks under the install page's "A clone", in order."""
    lines = (repo / INSTALL_PAGE).read_text().splitlines()
    start = lines.index(_CLONE_HEADING)
    blocks: list[str] = []
    fence: list[str] | None = None
    for line in lines[start + 1 :]:
        if fence is None:
            if line.startswith("#"):
                break
            if line == "```bash":
                fence = []
        elif line == "```":
            blocks.append("\n".join(fence))
            fence = None
        else:
            fence.append(line)
    assert blocks, f"no bash blocks under {_CLONE_HEADING!r} in {INSTALL_PAGE}"
    return blocks
