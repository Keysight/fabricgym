"""Seam pages, one per entry-point group, and catalog pages, one per package."""

from __future__ import annotations

import html
import inspect
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fabricgym._api_meta import ENTRY_POINT_GROUPS

from .collect_api import Member
from .collect_catalog import Catalog, DistCatalog
from .docstrings import parse_docstring
from .links import Inventory, code, rewrite_links
from .md import badges, cell, chip, front_matter, rel
from .render_reference import _details, _member_entry, _Page
from .seams import SEAMS, register_snippet, seam_slug, shape_sentence


def catalog_path(dist_name: str) -> str:
    return f"plugins/{dist_name}/index.md"


def _name(group: str, value: Any) -> str:
    for attr in ("name", "id"):
        if hasattr(value, attr):
            return str(getattr(value, attr))
    return repr(value)


def _anchor(group: str, value: Any) -> str:
    return (
        f"{seam_slug(group).removesuffix('s')}-{_name(group, value)}".lower()
        .replace(".", "-")
        .replace("_", "-")
    )


# Each seam's hand-written page body (docs/site/contributing/docs.md#sources): its lifecycle, a worked
# plugin and its test. The seam page wraps it with what code can tell.
GUIDES = Path(__file__).resolve().parents[2] / "docs" / "site" / "seams"


def _split_source(text: str) -> tuple[str, str]:
    """A hand-written seam source as (intro, sections): the prose between its
    title and its first `##` heading, and everything from that heading on.
    Its front matter and title are the generated page's to write."""
    if text.startswith("---\n"):
        text = text.partition("\n---\n")[2]
    lines = text.splitlines(keepends=True)
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    body = "".join(lines)
    intro, sep, rest = body.partition("\n## ")
    return intro.strip() + "\n", (("## " + rest).strip() + "\n") if sep else ""


def seam_pages(
    catalog: Catalog, inv: Inventory, guides_root: Path = GUIDES
) -> tuple[dict[str, str], list[str]]:
    """One page per seam, and the Plugin Seams index. A seam's page is its
    hand-written source with the generated parts around it: the badges, what
    a plugin implements and the value's shape after the intro, and what this
    build has installed at the end."""
    pages = {}
    rows = []
    errors: list[str] = []
    # Seam pages are flat, so a source in a subdirectory is an orphan too; only
    # the top-level index.md (the seam list) is no seam's page.
    known = {f"{seam_slug(group)}.md" for group in SEAMS} | {"index.md"}
    errors += [
        f"docs/site/seams/{relative}: no seam in seams.py has this page; "
        "rename it to a seam's slug or delete it"
        for relative in sorted(
            source.relative_to(guides_root).as_posix() for source in guides_root.rglob("*.md")
        )
        if relative not in known
    ]
    for group, seam in SEAMS.items():
        page = f"seams/{seam_slug(group)}.md"
        stability, since = ENTRY_POINT_GROUPS[group]
        source = guides_root / f"{seam_slug(group)}.md"
        intro, sections = (
            _split_source(source.read_text()) if source.is_file() else (seam.summary + "\n", "")
        )
        # The source links into the API as a hand-written page does.
        intro, e = rewrite_links(intro, page, None, inv)
        errors += e
        sections, e = rewrite_links(sections, page, None, inv)
        errors += e
        body = [
            front_matter(title=f"{seam.title} Seam", nav_title=seam.title, kind="seam"),
            f"# {seam.title} Seam\n",
            badges("entry-point group", stability, since) + f" {code(group)}\n",
            intro,
        ]
        missing = [q for q in seam.implement if q not in inv.targets]
        errors += [
            f"seams.py: the {group} seam names {q} under implement, which is not a public name"
            for q in missing
        ]
        implement = "## What you implement {#implement}\n\n"
        if seam.implement:
            entries = "\n".join(
                f"[{code(q.rsplit('.', 1)[1])}]({inv.href(page, q)})\n: {code(q)}\n"
                if q not in missing
                else f"{code(q.rsplit('.', 1)[1])}\n: {code(q)}\n"
                for q in seam.implement
            )
            implement += f"::: defs\n{entries}:::\n\n"
        table = f'[project.entry-points."{group}"]'
        implement += (
            f"Register it under {code(table)} in `pyproject.toml`. {shape_sentence(group)}\n"
        )
        body.append(implement)
        if sections:
            body.append(sections)
        else:
            body.append(
                f'## Register it {{#register}}\n\n```toml {{caption="pyproject.toml"}}\n'
                f"{register_snippet(group)}```\n"
            )
        installed = []
        for dist in catalog.dists.values():
            if group == "fabricgym.docs" and dist.bundle_module is not None:
                installed.append(
                    f"| [{code(cell(dist.name))}]({rel(page, catalog_path(dist.name))}) "
                    f"| {cell(dist.summary)} |"
                )
            for value in sorted(dist.contributions.get(group, []), key=lambda v: _name(group, v)):
                link = f"{rel(page, catalog_path(dist.name))}#{_anchor(group, value)}"
                installed.append(
                    f"| [{code(cell(_name(group, value)))}]({link}) | {cell(dist.name)} |"
                )
        body.append(
            "## Installed in this build {#installed}\n\n"
            "Generated from the packages installed where these docs were built.\n"
        )
        body.append(
            "| Name | Package |\n|---|---|\n" + "\n".join(installed) + "\n"
            if installed
            else "*None installed.*\n"
        )
        pages[page] = "\n".join(b.rstrip("\n") + "\n" for b in body)
        rows.append(
            f"[{seam.title} Seam]({rel('seams/index.md', page)})\n: {seam.summary} {code(group)}\n"
        )
    index = guides_root / "index.md"
    intro, sections = _split_source(index.read_text()) if index.is_file() else ("", "")
    intro, e = rewrite_links(intro, "seams/index.md", None, inv)
    errors += e
    sections, e = rewrite_links(sections, "seams/index.md", None, inv)
    errors += e
    pages["seams/index.md"] = (
        front_matter(title="Plugin Seams", nav_order="3")
        + "# Plugin Seams\n\n"
        + (intro + "\n" if intro.strip() else "")
        + "## The seams {#seams}\n\n::: defs\n"
        + "\n".join(rows)
        + ":::\n\n"
        + sections
    )
    return dict(sorted(pages.items())), errors


def _param_defs(params: list[Any]) -> str:
    if not params:
        return "*No parameters.*\n"
    entries = []
    for p in params:
        term = f"{code('--' + p.name.replace('_', '-'))} · {code(getattr(p.type, '__name__', str(p.type)))}"
        if p.default is not None:
            term += f" = {code(str(p.default))}"
        text = " ".join(p.help.split())
        choices = getattr(p, "choices", None)
        if choices:
            text += " One of " + ", ".join(code(c) for c in choices) + "."
        entries.append(f"{term}\n: {text}\n")
    return "::: defs\n" + "\n".join(entries) + ":::\n"


def _schema_table(schema: Any) -> str:
    rows = [
        f"| {code(cell(c.name))} | {code(cell(c.dtype.__name__))} | {cell(c.unit or '')} |"
        for c in schema.columns
    ]
    return "| Column | Type | Unit |\n|---|---|---|\n" + "\n".join(rows) + "\n"


def _sample_command(w: Any) -> str:
    """One real ``fabricgym run`` line: required params as placeholders, defaults as given.

    Placeholders are uppercase (``TOPOLOGY``), not ``<topology>``: the shell
    grammar the site highlights with reads ``<`` as a redirect and its
    argument rule's ``(?!>)`` backtracks one character before ``>``, so the
    last letter of a ``<word>`` drops out of the highlight.
    """
    parts = ["fabricgym", "run", w.name, "--topology", "TOPOLOGY"]
    for prm in w.params:
        if prm.type is bool:
            continue
        flag = "--" + prm.name.replace("_", "-")
        if prm.default is ...:
            parts += [flag, prm.name.upper()]
        elif prm.default is not None:
            parts += [flag, str(prm.default)]
    return " ".join(parts)


def _workload_params(p: _Page, w: Any, anchor: str) -> str:
    """Parameters under the reference pages' rule: a grid, plus Details for a long help."""
    if not w.params:
        return "*No parameters.*\n"
    members, entries, labels = [], [], {}
    for prm in w.params:
        m = Member(prm.name, "field", None, None, parse_docstring(prm.help))
        members.append(m)
        flag = "--" + prm.name.replace("_", "-")
        labels[prm.name] = flag
        term = f"{code(flag)} · {code(getattr(prm.type, '__name__', str(prm.type)))}"
        if prm.default is ...:
            term += " · required"
        elif prm.default is not None:
            term += f" = {code(str(prm.default))}"
        suffix = ""
        if prm.choices:
            suffix = " One of " + ", ".join(code(c) for c in prm.choices) + "."
        entries.append(_member_entry(p, m, term=term, suffix=suffix, prefix=f"{anchor}-"))
    out = "::: defs\n" + "\n".join(entries) + ":::\n"
    details = _details(p, members, prefix=f"{anchor}-", labels=labels)
    return out + ("\n" + "\n".join(details) if details else "")


def _contribution(group: str, v: Any, p: _Page, roles: Mapping[str, Any] | None = None) -> str:
    anchor = _anchor(group, v)
    head = f"### {code(_name(group, v))} {{#{anchor}}}\n"
    if group == "fabricgym.workloads":
        caps = " ".join(chip(c.category.value) for c in v.provides)
        return (
            head
            + f"\n{v.description}\n\n{caps}\n\n"
            + f'```bash {{caption="Sample command"}}\n{_sample_command(v)}\n```\n\n'
            + "**Parameters**\n\n"
            + _workload_params(p, v, anchor)
            + (
                "\n**Artifacts**\n\n| Slug | Name |\n|---|---|\n"
                + "\n".join(f"| {code(cell(a.slug))} | {cell(a.name)} |" for a in v.artifacts)
                + "\n"
                if v.artifacts
                else ""
            )
        )
    if group == "fabricgym.fabric.templates":
        return head + f"\n{v.description}\n\n" + _param_defs(v.params)
    if group == "fabricgym.methodologies":
        fields = "\n".join(
            f"{code(n)}\n: {f.description or '*Undocumented.*'}\n"
            for n, f in v.params.model_fields.items()
        )
        return (
            head
            + f"\n{v.title}"
            + (f" Read by the {code(v.report)} report." if v.report else "")
            + (f"\n\n::: defs\n{fields}:::\n" if fields else "\n")
        )
    if group == "fabricgym.roles":
        return (
            head
            + f"\n{v.description or '*Undocumented.*'} Version {code(v.version)}.\n\n"
            + _schema_table(v.schema)
        )
    if group == "fabricgym.sources":
        label, tip = _GRAIN_CHIPS[v.grain]
        chips = [chip(label, "grain", tip=tip)]
        chips += [
            chip(
                b.role,
                "role",
                tip=f"Fills the {b.role} role: a chart that needs {b.role} gets this table.",
            )
            for b in v.provides
        ]
        if not v.provides:
            chips.append(
                chip("no role", "role", tip="Fills no role: charts bind to this source by name.")
            )
        about = _source_about(v, roles or {})
        return (
            head
            + "\n"
            + (f"{about}\n\n" if about else "")
            + " ".join(chips)
            + "\n"
            + (f"\n{_schema_table(v.schema)}" if v.schema else "")
        )
    return head


def _source_about(v: Any, roles: Mapping[str, Any]) -> str:
    """What a source is, for its entry: its description, else its builder's
    docstring summary, else the description of the one role it fills. Saying
    nothing beats a placeholder; the chips still say what it builds."""
    if v.description:
        return str(v.description)
    summary = parse_docstring(inspect.getdoc(v.builder)).summary
    if summary:
        return summary
    if len(v.provides) == 1:
        role = roles.get(v.provides[0].role)
        if role is not None and role.description:
            return str(role.description)
    return ""


# A source's grain as a chip: a short label, and its meaning on hover. The
# field name means nothing to a reader of a plugin's contributions page.
# Every grain needs an entry here.
_GRAIN_CHIPS = {
    "run": ("per run", "Builds one table per run, from that run alone."),
    "trial": (
        "per trial",
        "Builds one table per run, with a row for each trial in it.",
    ),
    "run_set": (
        "across runs",
        "Builds one table across every run in the report, for numbers that only "
        "mean something across runs, such as a run-to-run spread.",
    ),
}


# Seams whose contributions are a line each: one table row per contribution
# instead of a heading, so the page's on-this-page rail lists topics.
_TABLES: dict[str, tuple[str, Any]] = {
    "fabricgym.impairments": (
        "| Kind | What it changes | Acts within |\n|---|---|---|",
        lambda v: [cell(v.description), f"{v.actuation_fidelity_s:g} s"],
    ),
    "fabricgym.reports": ("| Report | Title |\n|---|---|", lambda v: [cell(v.title)]),
    "fabricgym.site_files": (
        "| Block key | Callable |\n|---|---|",
        lambda v: [code(cell(v.target))],
    ),
    "fabricgym.panels": (
        "| Panel | Title | Kind | Needs |\n|---|---|---|---|",
        lambda v: [
            cell(v.title) + (f" (tab {cell(v.tab)})" if v.tab else ""),
            cell(v.kind),
            ", ".join(code(cell(t)) for t in v.requires.tables) or "nothing",
        ],
    ),
}


def _table(group: str, values: list[Any]) -> str:
    header, columns = _TABLES[group]
    rows = [
        # Raw HTML: a span's label must be plain text, so `[`x`]{#id}` would
        # lose both the code and the anchor the seam pages link to.
        f'| <code id="{_anchor(group, v)}">{html.escape(cell(_name(group, v)))}</code> | '
        + " | ".join(columns(v))
        + " |"
        for v in values
    ]
    return header + "\n" + "\n".join(rows) + "\n"


# Core's own catalog page says why core is listed among the plugins.
_CORE_INTRO = (
    "These are FabricGym's built-ins. They ship with core, but core registers "
    "them the way any plugin does: as entry points in its own `pyproject.toml`, "
    "one per seam. So they are discovered, named and listed exactly like a "
    "plugin's contributions, and a plugin's sit beside them on the same terms. "
    "There is no private path for core's own; see "
    "[Plugin Seams]({extending})."
)


def catalog_page(
    dist: DistCatalog,
    inv: Inventory,
    guides: list[tuple[str, str, int]],
    roles: Mapping[str, Any] | None = None,
) -> str:
    p = _Page(catalog_path(dist.name), None, inv)
    out = [
        front_matter(title=dist.name, kind="plugin"),
        f"# {dist.name}\n",
        f"{chip('package')} {chip('v' + dist.version)}\n",
        (dist.summary or "") + "\n",
    ]
    if dist.name == "fabricgym":
        out.append(_CORE_INTRO.format(extending=rel(p.page, "seams/index.md")) + "\n")
    # Each tile links to its section below; the stylesheet makes the whole
    # tile the link.
    counts = [
        (len(dist.contributions[g]), SEAMS[g].title, seam_slug(g))
        for g in SEAMS
        if dist.contributions.get(g)
    ]
    if counts:
        out.append(
            "::: stats\n" + "\n".join(f"[{n}](#{slug})\n: {t}\n" for n, t, slug in counts) + ":::\n"
        )
    for group, seam in SEAMS.items():
        values = dist.contributions.get(group)
        if not values:
            continue
        out.append(f"## {seam.title} {{#{seam_slug(group)}}}\n")
        ordered = sorted(values, key=lambda v: _name(group, v))
        if group in _TABLES:
            out.append(_table(group, ordered))
        else:
            out.extend(_contribution(group, v, p, roles) for v in ordered)
    if guides:
        out.append(
            "## Guides from this package {#guides}\n\n"
            + "\n".join(
                f"{'  ' * depth}- [{title}]({rel(p.page, path)})" for title, path, depth in guides
            )
            + "\n"
        )
    if p.errors:
        raise ValueError(f"{dist.name}: " + "; ".join(p.errors))
    return "\n".join(o.rstrip("\n") + "\n" for o in out)
