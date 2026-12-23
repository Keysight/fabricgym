"""CLI pages, one per top-level command, and config pages, one per file format."""

from __future__ import annotations

import json
import re
import textwrap
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from fabricgym._api_meta import command_meta

from .collect_cli import Command
from .links import code
from .md import badges, front_matter, rel
from .schema_page import SCHEMAS_DIR, render_schema_section

_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _commands(body: str) -> list[str] | None:
    """An example block of commands as list items, one per command, its
    trailing ``# comment`` as the description; ``None`` when any line is not a
    command. The commands are alternatives a reader picks one of, so they are
    never one block a Copy button would paste whole."""
    logical: list[str] = []
    for line in body.splitlines():
        if logical and logical[-1].endswith("\\"):
            logical[-1] = logical[-1][:-1].rstrip() + " " + line.strip()
        elif line.strip():
            logical.append(line.strip())
    items = []
    for line in logical:
        command, _, comment = line.partition(" # ")
        if "fabricgym " not in command:
            return None
        item = f"- {code(' '.join(command.split()))}"
        items.append(f"{item}: {comment.strip()}" if comment.strip() else item)
    return items


def _paragraph(lines: list[str]) -> str:
    """One help paragraph, its lines indented past the first a list of
    commands, or fenced as text when they are not commands."""
    base = _indent(lines[0])
    chunks: list[str] = []
    prose: list[str] = []
    block: list[str] = []

    def flush() -> None:
        if prose:
            chunks.append("\n".join(prose))
            prose.clear()
        if block:
            body = textwrap.dedent("\n".join(block))
            commands = _commands(body)
            if commands is not None:
                chunks.append("\n".join(commands))
            else:
                fence = "~~~~" if "```" in body else "```"
                chunks.append(f"{fence}text\n{body}\n{fence}")
            block.clear()

    for line in lines:
        indented = bool(line.strip()) and _indent(line) > base
        if (indented and prose) or (not indented and block):
            flush()
        (block if indented else prose).append(line)
    flush()
    return "\n\n".join(chunks)


def _help(text: str) -> str:
    """CLI help as Markdown. In a paragraph that is not a list, lines indented
    past its first line (a ``Get started:`` or ``Example:`` block) become a
    list of the commands, or a fenced text block when they are not commands;
    every other line break stays as written."""
    paragraphs = [p.split("\n") for p in re.split(r"\n[ \t]*\n", text)]
    return "\n\n".join(
        "\n".join(lines) if _LIST_ITEM.match(lines[0]) else _paragraph(lines)
        for lines in paragraphs
    )


def _options(cmd: Command) -> str:
    if not cmd.options:
        return ""
    entries = []
    for o in cmd.options:
        term = " ".join(code(n) for n in o.names) + f" · {code(o.type)}"
        if o.default is not None:
            term += f" = {code(o.default)}"
        if o.required:
            term += " · required"
        entries.append(f"{term}\n: {' '.join(o.help.split()) or '*Undocumented.*'}\n")
    return "::: defs\n" + "\n".join(entries) + ":::\n"


@dataclass(frozen=True)
class WorkloadDocs:
    """Where a workload's flags are documented, for its `fabricgym run` entry."""

    dist: str
    """The distribution that contributes it."""
    entry: str
    """Its entry on that distribution's page, ``plugins/<dist>/index.md#...``."""
    usage: str | None = None
    """That distribution's usage guide, when its docs bundle has one."""
    vendor: str = ""
    """Its namespace: `fabricgym run` takes ``<vendor>.<name>`` as well as ``<name>``."""
    name: str = ""
    """Its short name."""


def _workload_section(cmd: Command, level: int, docs: WorkloadDocs, page: str) -> str:
    """A `fabricgym run <workload>` entry: what it is and where its flags are,
    not every flag. A plugin's flags belong on its own pages, where their help
    is written and its links resolve; inlining every workload's would make
    this page as long as all of them together."""
    anchor = cmd.path.removeprefix("fabricgym ").replace(" ", "-")
    shown = cmd.path
    if docs.vendor and cmd.path.rpartition(" ")[2] == docs.name:
        # The short name with its optional namespace: both forms run it.
        shown = f"{cmd.path.rpartition(' ')[0]} [{docs.vendor}.]{docs.name}"
    summary = re.split(r"\n[ \t]*\n", cmd.help.strip(), maxsplit=1)[0] if cmd.help else ""
    links = []
    if docs.usage is not None:
        links.append(f"[Usage guide]({rel(page, docs.usage)})")
    links.append(f"[every flag]({rel(page, docs.entry)})")
    return (
        f"{'#' * level} {code(shown)} {{#{anchor}}}\n\n"
        + (f"{_help(summary)}\n\n" if summary else "")
        + f"From {code(docs.dist)}: "
        + " · ".join(links)
        + ".\n"
    )


def _section(
    cmd: Command,
    level: int,
    workloads: Mapping[str, WorkloadDocs] | None = None,
    page: str = "",
) -> str:
    rel_path = cmd.path.removeprefix("fabricgym ")
    head, _, name = rel_path.rpartition(" ")
    if head == "run" and workloads and name in workloads:
        return _workload_section(cmd, level, workloads[name], page)
    anchor = cmd.path.removeprefix("fabricgym ").replace(" ", "-")
    out = f"{'#' * level} {code(cmd.path)} {{#{anchor}}}\n\n"
    rel = cmd.path.removeprefix("fabricgym ")
    meta = command_meta(rel)
    parent = command_meta(rel.rsplit(" ", 1)[0]) if " " in rel else None
    if (
        meta and parent is not None and meta != parent
    ):  # a subcommand that differs from its parent says so
        out += badges(None, meta[0], meta[1]) + "\n\n"
    if cmd.help:
        out += _help(cmd.help) + "\n\n"
    out += f"```sh\n{cmd.path}{' COMMAND' if cmd.commands else ''} [OPTIONS]\n```\n\n" + _options(
        cmd
    )
    for sub in cmd.commands:
        out += "\n" + _section(sub, min(level + 1, 4), workloads, page)
    return out


ADVANCED_CHIP = "[advanced]{.chip}"
ADVANCED_NOTE = "> [!NOTE]\n> Hidden from `fabricgym --help`; `fabricgym --help-all` lists it."


def cli_pages(
    root: Command, workloads: Mapping[str, WorkloadDocs] | None = None
) -> tuple[dict[str, str], list[str]]:
    """The CLI reference. ``workloads`` maps a `fabricgym run` subcommand's
    name to where its flags are documented; one it holds gets a short entry
    linking there, and any other keeps its full section."""
    pages: dict[str, str] = {}
    errors: list[str] = []
    rows = []
    for cmd in root.commands:
        name = cmd.path.removeprefix("fabricgym ")
        meta = command_meta(name)
        if meta is None:
            errors.append(
                f"CLI command {name!r} has no entry in fabricgym/_api_meta.py CLI_COMMANDS"
            )
        stability, since = meta or (None, None)
        page = (
            front_matter(title=cmd.path, nav_title=name, kind="command")
            + f"# {code(cmd.path)}\n\n"
            + badges("command", stability, since)
            + (f" {ADVANCED_CHIP}\n\n{ADVANCED_NOTE}" if cmd.advanced else "")
            + "\n\n"
            + _section(cmd, 2, workloads, f"cli/{name}.md").split("\n\n", 1)[1]
        )
        pages[f"cli/{name}.md"] = page
        chip = f" {ADVANCED_CHIP}" if cmd.advanced else ""
        rows.append(
            f"[{code(cmd.path)}]({rel('cli/index.md', f'cli/{name}.md')}){chip}\n: {(cmd.help.splitlines() or [''])[0] or '*Undocumented.*'}\n"
        )
    pages["cli/index.md"] = (
        front_matter(title="Command Line", nav_order="5")
        + "# Command Line\n\n"
        + _help(root.help)
        + "\n\n::: defs\n"
        + "\n".join(rows)
        + ":::\n"
    )
    return dict(sorted(pages.items())), errors


def _file_schema(name: str) -> Callable[[], dict[str, Any]]:
    return lambda: dict(json.loads((SCHEMAS_DIR / name).read_text()))


def _model_schema(path: str) -> Callable[[], dict[str, Any]]:
    def load() -> dict[str, Any]:
        import importlib

        from fabricgym._utils.schema import strip_since

        module, name = path.rsplit(".", 1)
        schema = getattr(importlib.import_module(module), name).model_json_schema()
        return dict(strip_since(schema))

    return load


@dataclass(frozen=True)
class ConfigPage:
    """One file format's page, and its entry on the Configuration index."""

    slug: str
    title: str
    group: str
    path: str
    """Where the file lives, shown in the page heading."""
    where: str
    """Where it lives, what writes it and what reads it: the index entry, and
    the page's first paragraph."""
    load: Callable[[], dict[str, Any]]


CONFIG_GROUPS: tuple[tuple[str, str], ...] = (
    (
        "Settings",
        "How FabricGym itself behaves on your machine: hosts, telemetry, workload "
        "defaults. These live in the workspace's `config/` directory, not in a "
        "`fabric/` tree.",
    ),
    (
        "Fabric files",
        "What to build and where. Each lives in a `fabric/` tree, in the workspace's "
        "own or a lab's, under the directory for its kind.",
    ),
    (
        "Run inputs",
        "Files you hand to a single command. They can live anywhere: you pass the path.",
    ),
)

CONFIG_PAGES: tuple[ConfigPage, ...] = (
    ConfigPage(
        "fabricgym-yaml",
        "fabricgym.yaml",
        "Settings",
        "config/fabricgym.yaml",
        "`config/fabricgym.yaml` holds the shipped defaults, copied into the workspace by "
        "`fabricgym setup`. "
        "`config/fabricgym.local.yaml`, which `fabricgym setup` writes and git "
        "ignores, has the same shape and overrides them on your machine.",
        _model_schema("fabricgym._config.settings.FabricGymSettings"),
    ),
    ConfigPage(
        "fabric",
        "Fabric Spec",
        "Fabric files",
        "fabric/specs/<name>.yaml",
        "`fabric/specs/<name>.yaml`. Written by `fabric init` or `fabric import`, "
        "or by hand; read by `fabric build`.",
        _file_schema("fabric.json"),
    ),
    ConfigPage(
        "site",
        "Site File",
        "Fabric files",
        "fabric/sites/<name>.yaml",
        "`fabric/sites/<name>.yaml`. Written by `fabric init --site`, or by hand; "
        "read by `fabric build --site`. Containerlab needs none: without `--site`, "
        "a build uses the built-in `local` site.",
        _file_schema("site.json"),
    ),
    ConfigPage(
        "site-discovered",
        "Discovered Site Facts",
        "Fabric files",
        "fabric/sites/<name>.discovered.yaml",
        "`fabric/sites/<name>.discovered.yaml`, beside its site file. Written by "
        "`fabric discover` for a physical site; commit it, so later builds stay "
        "offline.",
        _file_schema("site_discovered.json"),
    ),
    ConfigPage(
        "credentials",
        "Credential Store",
        "Fabric files",
        "fabric/credentials/<name>.yaml",
        "`fabric/credentials/<name>.yaml`, started by `fabricgym credentials init <name>` "
        "(an entry for each login the lab's sites name) or written by hand; a clone's "
        "git ignores every one. A command finds it by "
        "`--credentials`, by the site file's `credentials:`, or by `credentials_file` "
        "in `fabricgym.yaml`. An inventory host's or a gNMI target's `credential_ref` "
        "names an entry, and an OTLP sink's `env:` takes one field of an entry, as "
        "`<entry>.<field>`. Relative key and certificate paths resolve against the "
        "file's own directory.",
        _file_schema("credentials.json"),
    ),
    ConfigPage(
        "profile",
        "Device Profile",
        "Fabric files",
        "fabric/profiles/<name>.yaml",
        "`fabric/profiles/<name>.yaml`. `fabricgym setup` copies a library of them into the "
        "workspace, and a "
        "lab's own `fabric/profiles/` adds to it. A fabric spec's role picks one by "
        "its `nos` and `routing`, or names it with `profile:`.",
        _file_schema("profile.json"),
    ),
    ConfigPage(
        "platform",
        "Platform Definition",
        "Fabric files",
        "fabric/platforms/<name>.yaml",
        "`fabric/platforms/<name>.yaml`, shipped into the workspace: one per deployment "
        "target a site's `where:` names (`containerlab`, `physical`, `physical-l2`, "
        "`nic-host`, or one a plugin ships).",
        _file_schema("platform.json"),
    ),
    ConfigPage(
        "impairments",
        "Impairments File",
        "Run inputs",
        "<any path>.yaml",
        "Any path, given to `run --impairments`: what to change on the fabric during "
        "that run, and when.",
        _model_schema("fabricgym._domain.impairments.spec._File"),
    ),
    ConfigPage(
        "experiment",
        "Experiment Record",
        "Run inputs",
        "<results root>/experiments/<name>/experiment.yaml",
        "Written by `experiment create` from its arguments, never by hand, and read by "
        "`experiment check`, `validate` and `run` by name. Edit its values only before "
        "the first `run`, which freezes it: from then on an edited record is refused. "
        "Paths in it are absolute.",
        _model_schema("fabricgym._methodologies.record.ExperimentRecord"),
    ),
)

_LAYOUT = """\
```text
~/fabricgym/                            the workspace (`fabricgym setup --dir`)
├── config/
│   ├── fabricgym.yaml                  settings: shipped defaults
│   ├── fabricgym.local.yaml            settings: this machine (not committed)
│   └── labs.yaml                       lab_dirs: more fabric/ trees (not committed)
└── fabric/                             the fabric library, always searched
    ├── specs/<name>.yaml               fabric specs
    ├── sites/<name>.yaml               site files
    ├── sites/<name>.discovered.yaml    discovered site facts
    ├── profiles/<name>.yaml            device profiles (shipped)
    ├── platforms/<name>.yaml           platform definitions (shipped)
    ├── credentials/<name>.yaml         credential stores
    ├── bound/                          written by fabric build
    └── deployed/                       written by fabric deploy
```
"""


def config_pages() -> dict[str, str]:
    pages = {}
    for page in CONFIG_PAGES:
        body = render_schema_section(page.load(), page.title, page.path, level=1)
        heading, _, rest = body.partition("\n\n")
        pages[f"config/{page.slug}.md"] = (
            front_matter(title=page.title, kind="config") + f"{heading}\n\n{page.where}\n\n{rest}"
        )
    sections = []
    for group, intro in CONFIG_GROUPS:
        rows = [
            f"[{p.title}]({rel('config/index.md', f'config/{p.slug}.md')})\n: {p.where}\n"
            for p in CONFIG_PAGES
            if p.group == group
        ]
        sections.append(f"## {group}\n\n{intro}\n\n::: defs\n" + "\n".join(rows) + ":::\n")
    pages["config/index.md"] = (
        front_matter(title="Configuration and Files", nav_title="Configuration", nav_order="6")
        + "# Configuration and Files\n\n"
        "FabricGym reads three kinds of file: settings for FabricGym itself, fabric "
        "files that describe what to build and where, and inputs you hand to a "
        "single run or experiment. In a workspace (the directory `fabricgym setup` "
        "creates) they sit like this:\n\n"
        + _LAYOUT
        + "\nA fabric command looks a file up by label, `my-clos` for "
        "`fabric/specs/my-clos.yaml`, in the workspace's `fabric/` and in every lab "
        "listed under `lab_dirs` in `config/labs.yaml`. Each lab has a "
        "`fabric/` tree of the same shape, so private lab files stay out of the "
        "workspace; a label must match one file only. Bound and deployed topologies "
        "are written by FabricGym, beside the files they came from, and have no "
        "page here.\n\n" + "\n".join(sections)
    )
    return dict(sorted(pages.items()))
