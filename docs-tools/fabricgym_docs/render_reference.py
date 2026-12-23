"""Object, namespace and shared-home pages.

An object page reads top down: summary, the import, the body, then members.
Fields are grouped Required and Optional in a defs grid; a member whose
docstring has a body keeps its summary in the grid with a Details link and
gets a subsection after the grid — decided per member from the docstring's
shape, needing no annotation.
"""

from __future__ import annotations

from pathlib import Path

from .collect_api import Api, ApiObject, Member, Namespace, home_dir
from .config import REFERENCE_ORDER, SHARED_HOMES, SharedHome
from .examples import is_fenced
from .links import Inventory, code, detail_anchor, render_annotation, rewrite_links
from .md import badges, breakable, front_matter, rel

_KIND_GROUPS = (
    ("Classes", ("class", "dataclass", "model", "protocol", "enum")),
    ("Exceptions", ("exception",)),
    ("Functions", ("function",)),
    ("Constants and type aliases", ("constant", "type alias")),
)


class _Page:
    def __init__(self, page: str, namespace: str | None, inv: Inventory) -> None:
        self.page, self.namespace, self.inv = page, namespace, inv
        self.errors: list[str] = []
        self.parts: list[str] = []

    def prose(self, text: str) -> str:
        out, errors = rewrite_links(text, self.page, self.namespace, self.inv)
        self.errors += errors
        return out

    def add(self, *chunks: str) -> None:
        self.parts.extend(chunks)

    def text(self) -> str:
        return "\n".join(p.rstrip("\n") + "\n" for p in self.parts)


def _member_entry(
    p: _Page, m: Member, term: str | None = None, suffix: str = "", prefix: str = ""
) -> str:
    """A grid entry. ``term`` replaces the generated term; ``suffix`` follows the
    summary; ``prefix`` keeps the Details anchor unique when pages share one."""
    if term is None:
        is_method = m.kind in ("method", "property")
        term = code(m.signature if is_method and m.signature else m.name)
        ann = "" if is_method else render_annotation(m.annotation, p.page, p.inv)
        if ann:
            term += f": {ann}"
        if m.default is not None and m.kind == "field":
            term += f" = {code(m.default)}"
    summary = p.prose(m.doc.summary) or "*Undocumented.*"
    summary += suffix
    if m.doc.has_detail:
        summary += f" [Details →](#{detail_anchor(m.name, prefix)})"
    return f"{term}\n: {summary}\n"


def _defs(p: _Page, members: list[Member]) -> str:
    return "::: defs\n" + "\n".join(_member_entry(p, m) for m in members) + ":::\n"


def _details(
    p: _Page, members: list[Member], prefix: str = "", labels: dict[str, str] | None = None
) -> list[str]:
    out = []
    for m in members:
        if not m.doc.has_detail:
            continue
        label = m.signature if m.kind in ("method", "property") and m.signature else m.name
        label = (labels or {}).get(m.name, label)
        chunk = f"#### {code(label)} {{#{detail_anchor(m.name, prefix)}}}\n"
        ann = (
            ""
            if m.kind in ("method", "property")
            else render_annotation(m.annotation, p.page, p.inv)
        )
        if ann:
            chunk += f"\n{ann}\n"
        if m.doc.body:
            chunk += "\n" + p.prose(m.doc.body) + "\n"
        for ex in m.doc.examples:
            chunk += "\n" + _example(ex)
        out.append(chunk)
    return out


def _example(ex: str) -> str:
    """A docstring example as Markdown. One that fences its code itself
    (anywhere, after prose too) is shown as written; fencing it again would
    close the outer fence at the inner one's end. Bare code is fenced."""
    return f"{ex.strip()}\n" if is_fenced(ex) else f"```python\n{ex}\n```\n"


def render_object(
    o: ApiObject, stability: str, inv: Inventory, extra: str = ""
) -> tuple[str, list[str]]:
    p = _Page(o.page, o.namespace, inv)
    p.add(
        front_matter(
            title=f"{o.name} · {o.namespace}",
            nav_title=breakable(o.name),
            kind=o.kind,
            namespace=o.namespace,
        )
    )
    p.add(f"# {code(o.name)}\n")
    p.add(badges(o.kind, stability, o.doc.since) + f" {code(o.namespace)}\n")
    if o.doc.summary:
        p.add(p.prose(o.doc.summary) + "\n")
    p.add(f"```python\nfrom {o.namespace} import {o.name}\n```\n")
    if o.signature:
        p.add(f"```python\n{o.signature}\n```\n")
    if o.doc.body:
        p.add(p.prose(o.doc.body) + "\n")
    if o.fields:
        required = [m for m in o.fields if m.default is None]
        optional = [m for m in o.fields if m.default is not None]
        p.add("## Fields {#fields}\n")
        for title, group in (("Required", required), ("Optional", optional)):
            if group:
                p.add(f"::::: group {title}\n" + _defs(p, group) + ":::::\n")
        details = _details(p, o.fields)
        if details:
            p.add("### Details {#field-details}\n", *details)
    if o.params:
        p.add("## Parameters {#parameters}\n", _defs(p, o.params))
        details = _details(p, o.params)
        if details:
            p.add("### Details {#parameter-details}\n", *details)
    if o.returns is not None and o.kind == "function":
        p.add(
            "## Returns {#returns}\n",
            (render_annotation(o.returns, p.page, inv) + " — " + p.prose(o.doc.returns)).strip(" —")
            + "\n",
        )
    if o.doc.raises:
        p.add(
            "## Raises {#raises}\n",
            "::: defs\n"
            + "\n".join(f"{code(t)}\n: {p.prose(d)}\n" for t, d in o.doc.raises)
            + ":::\n",
        )
    if o.methods:
        p.add("## Methods {#methods}\n", _defs(p, o.methods))
        details = _details(p, o.methods)
        if details:
            p.add("### Details {#method-details}\n", *details)
    for ex in o.doc.examples:
        p.add("## Example {#example}\n", _example(ex))
    if extra:
        p.add(extra)
    if o.source:
        p.add(f"*Defined in {code(o.source)}.*\n")
    return p.text(), p.errors


def _listing(p: _Page, objects: list[ApiObject]) -> list[str]:
    out = []
    for title, kinds in _KIND_GROUPS:
        group = sorted((o for o in objects if o.kind in kinds), key=lambda o: o.name)
        if group:
            entries = "\n".join(
                f"[{code(o.name)}]({p.inv.href(p.page, o.qualname)})\n: {p.prose(o.doc.summary) or '*Undocumented.*'}\n"
                for o in group
            )
            out.append(f"## {title}\n\n::: defs\n{entries}:::\n")
    return out


def render_namespace(ns: Namespace, api: Api, inv: Inventory) -> tuple[str, list[str]]:
    p = _Page(ns.page, ns.name, inv)
    p.add(front_matter(title=ns.name, nav_title=ns.name, kind="namespace"))
    p.add(f"# {code(ns.name)}\n", badges(None, ns.stability, ns.since) + "\n")
    if ns.doc.summary:
        p.add(p.prose(ns.doc.summary) + "\n")
    short = ns.name.rsplit(".", 1)
    p.add(f"```python\nfrom {short[0]} import {short[1]}\n```\n")
    if ns.doc.body:
        p.add(p.prose(ns.doc.body) + "\n")
    # A shared home this namespace exports comes first: for the namespace it
    # is under, that makes it the first branch in the sidebar.
    shared = [h for h in SHARED_HOMES if ns.name in h.namespaces]
    if shared:
        entries = "\n".join(
            f"[{h.title}]({rel(p.page, f'{home_dir(h)}/index.md')})\n: {p.prose(h.summary)}\n"
            for h in shared
        )
        p.add(f"## Shared with other namespaces\n\n::: defs\n{entries}:::\n")
    mine = [o for o in api.objects if ns.name in o.homes]
    p.add(*_listing(p, mine))
    if ns.submodules:
        entries = "\n".join(
            f"[{code(n)}]({inv.href(p.page, target)})\n: The {code(target)} namespace.\n"
            for n, target in sorted(ns.submodules.items())
        )
        p.add(f"## Namespaces\n\n::: defs\n{entries}:::\n")
    return p.text(), p.errors


def render_shared_home(home: SharedHome, api: Api, inv: Inventory) -> tuple[str, list[str]]:
    page = f"{home_dir(home)}/index.md"
    p = _Page(page, None, inv)
    p.add(front_matter(title=home.title, kind="shared"))
    p.add(f"# {home.title}\n", p.prose(home.summary) + "\n")
    p.add(
        "Exported from "
        + " and ".join(code(n) for n in sorted(home.namespaces))
        + ": either import works.\n"
    )
    p.add(*_listing(p, [o for o in api.objects if o.shared_home == home.slug]))
    return p.text(), p.errors


#: Hand-written reference pages (file formats, not namespaces), listed on the
#: index after the namespaces. Mounted from docs/site/reference/ as written.
HAND_REFERENCE = Path(__file__).resolve().parents[2] / "docs" / "site" / "reference"


def _hand_section(hand_root: Path) -> str:
    """An index section linking each hand-written page under ``hand_root``,
    described by its first paragraph; empty when there are none (a test
    rendering the generated pages alone)."""
    rows = []
    for source in sorted(hand_root.glob("*.md")):
        text = source.read_text()
        if text.startswith("---\n"):
            text = text[text.index("\n---\n", 3) + 5 :]
        title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), None)
        if title is None:
            raise ValueError(f"{source}: a hand-written reference page needs a '# ' title")
        body = text.split(f"# {title}", 1)[1].strip().split("\n\n", 1)[0]
        summary = " ".join(body.split())
        rows.append(f"[{title}](./{source.name})\n: {summary}\n")
    if not rows:
        return ""
    return "\n## File Formats\n\n::: defs\n" + "\n".join(rows) + ":::\n"


def render_reference_index(
    api: Api, inv: Inventory, hand_root: Path = HAND_REFERENCE
) -> tuple[str, list[str]]:
    entries: dict[str, str] = {
        ns.name: f"[{code(ns.name)}]({inv.href('reference/index.md', ns.name)})\n"
        f": {ns.doc.summary or '*Undocumented.*'}\n"
        for ns in api.namespaces
    }
    errors = [
        f"{name} has no place in REFERENCE_ORDER (fabricgym_docs/config.py)"
        for name in entries
        if name not in REFERENCE_ORDER
    ] + [
        f"REFERENCE_ORDER names {name}, which is not a namespace"
        for name in REFERENCE_ORDER
        if name not in entries
    ]
    listing = "\n".join(entries[n] for n in REFERENCE_ORDER if n in entries)
    return (
        front_matter(title="API Reference", nav_order="4") + "# API Reference\n\n"
        "Canonical import style is `from fabricgym import <subject>`.\n\n"
        f"::: defs\n{listing}:::\n" + _hand_section(hand_root)
    ), errors


def reference_pages(
    api: Api, inv: Inventory, hand_root: Path = HAND_REFERENCE
) -> tuple[dict[str, str], list[str]]:
    from fabricgym._api_meta import export_stability

    from .seams import SEAMS, register_snippet, seam_slug

    def snippet(group: str, page: str) -> str:
        seam = SEAMS[group]
        link = rel(page, f"seams/{seam_slug(group)}.md")
        return (
            f'## Published through {{#published-through}}\n\n```toml {{caption="pyproject.toml"}}\n'
            f"{register_snippet(group)}```\n\nSee the [{seam.title} Seam]({link}).\n"
        )

    group_of = {seam.expects: group for group, seam in SEAMS.items() if seam.expects}
    index, errors = render_reference_index(api, inv, hand_root)
    pages: dict[str, str] = {"reference/index.md": index}
    errors = list(api.errors) + errors
    for ns in api.namespaces:
        pages[ns.page], e = render_namespace(ns, api, inv)
        errors += e
    for home in SHARED_HOMES:
        pages[f"{home_dir(home)}/index.md"], e = render_shared_home(home, api, inv)
        errors += e
    for o in api.objects:
        group = next((group_of[q] for q in (o.qualname, *o.aliases) if q in group_of), None)
        pages[o.page], e = render_object(
            o,
            export_stability(o.namespace, o.name),
            inv,
            extra=snippet(group, o.page) if group else "",
        )
        errors += e
    return dict(sorted(pages.items())), errors
