"""Checks on a whole built site that md2html does not make itself.

An index page lists every page the sidebar puts under it, in the sidebar's
order; the order itself is each section's own choice, and only the agreement
is asserted. Every link into a page's fragment lands on an id, since
md2html never checks fragments. No page lists its contents twice: the
shell's rail is the one list. And every API reference in a page resolved."""

import posixpath
import re
from html.parser import HTMLParser

from fabricgym_docs.assemble import BuildOptions, build


class _Tree(HTMLParser):
    """The links of a page: the sidebar's nested lists as (href, current,
    children) nodes, the top bar's tabs, and the content's links in order."""

    def __init__(self) -> None:
        super().__init__()
        self.sidebar: list[dict] = []
        self.tabs: list[str] = []
        self.content: list[str] = []
        self._where: list[str] = []  # "sidebar", "topbar", or another landmark
        self._stack: list[list[dict]] = []
        self._last: dict | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag in ("nav", "header"):
            cls = a.get("class") or ""
            self._where.append(
                "sidebar" if "sidebar" in cls else "topbar" if "topbar" in cls else tag
            )
        elif tag == "ul" and self._where[-1:] == ["sidebar"]:
            self._stack.append(
                self._last["children"] if self._stack and self._last else self.sidebar
            )
        elif tag == "a" and a.get("href"):
            href = a["href"]
            if self._where[-1:] == ["sidebar"] and self._stack:
                self._last = {"href": href, "current": "aria-current" in a, "children": []}
                self._stack[-1].append(self._last)
            elif "topbar" in self._where:
                self.tabs.append(href)
            elif not self._where:
                self.content.append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("nav", "header") and self._where:
            self._where.pop()
        elif tag == "ul" and self._where[-1:] == ["sidebar"] and self._stack:
            self._stack.pop()


def _resolve(page: str, href: str) -> str | None:
    if "://" in href or href.startswith(("#", "mailto:")):
        return None
    return posixpath.normpath(posixpath.join(posixpath.dirname(page), href.split("#")[0]))


def _node(tree: _Tree, page: str) -> dict | None:
    """The page's own sidebar node; a section index's is the sidebar itself."""
    if posixpath.dirname(page).count("/") == 0:
        return {"href": posixpath.basename(page), "children": tree.sidebar}

    def find(nodes: list[dict]) -> dict | None:
        for n in nodes:
            if n["current"]:
                return n
            if (hit := find(n["children"])) is not None:
                return hit
        return None

    return find(tree.sidebar)


def _children(tree: _Tree, page: str) -> list[str]:
    if page == "index.html":  # the root's children are the section tabs
        return [h for h in (_resolve(page, t) for t in tree.tabs) if h and h != "index.html"]
    node = _node(tree, page)
    return [_resolve(page, c["href"]) for c in node["children"]] if node else []


def _nested_disorder(tree: _Tree, page: str, links: list[str]) -> list[str]:
    """Below the page's children, a list the page shows of some node's
    children follows the sidebar's order too; it need not be complete."""
    first = list(dict.fromkeys(links))
    out = []

    def walk(node: dict) -> None:
        for child in node["children"]:
            kids = [_resolve(page, k["href"]) for k in child["children"]]
            shown = [link for link in first if link in kids]
            if shown != [k for k in kids if k in shown]:
                out.append(
                    f"{page}: under {_resolve(page, child['href'])}, sidebar order {kids}; content order {shown}"
                )
            walk(child)

    node = _node(tree, page) if page != "index.html" else None
    if node:
        walk(node)
    return out


def _in_order(wanted: list[str], links: list[str]) -> bool:
    """``wanted`` appears in ``links`` in order, other links between allowed."""
    it = iter(links)
    return all(any(w == link for link in it) for w in wanted)


def test_every_index_lists_its_sidebar_children_in_sidebar_order(fixture_plugin, tmp_path):
    out = tmp_path / "site"
    assert build(BuildOptions(out=out)) == 0
    problems = []
    for path in sorted(out.rglob("index.html")):
        page = path.relative_to(out).as_posix()
        tree = _Tree()
        tree.feed(path.read_text())
        children = [c for c in _children(tree, page) if c]
        links = [h for h in (_resolve(page, h) for h in tree.content) if h]
        if children and not _in_order(children, links):
            missing = [c for c in children if c not in links]
            listed = [link for link in dict.fromkeys(links) if link in children]
            problems.append(
                f"{page}: sidebar {children}; missing {missing}"
                if missing
                else f"{page}: sidebar order {children}; content order {listed}"
            )
        problems += _nested_disorder(tree, page, links)
    assert problems == [], "\n".join(problems)


def test_the_check_sees_a_reordered_listing():
    assert _in_order(["a", "b"], ["x", "a", "y", "b"])
    assert not _in_order(["a", "b"], ["b", "a"])
    assert _in_order(["a", "b"], ["b", "a", "b"])  # an early mention, then the listing
    assert not _in_order(["a", "b"], ["a"])


def test_every_fragment_link_lands_on_an_id(fixture_plugin, tmp_path):
    out = tmp_path / "site"
    assert build(BuildOptions(out=out)) == 0
    ids = {
        p.relative_to(out).as_posix(): set(re.findall(r'\bid="([^"]+)"', p.read_text()))
        for p in out.rglob("*.html")
    }
    missing = []
    for page, text in ((p.relative_to(out).as_posix(), p.read_text()) for p in out.rglob("*.html")):
        for href, frag in re.findall(r'href="([^"#:]*)#([^"]+)"', text):
            target = _resolve(page, href) if href else page
            if target in ids and frag not in ids[target]:
                missing.append(f"{page} -> {target}#{frag}")
    assert missing == [], "\n".join(sorted(missing))


def test_no_page_repeats_its_contents_rail(fixture_plugin, tmp_path):
    out = tmp_path / "site"
    assert build(BuildOptions(out=out)) == 0
    twice = sorted(
        p.relative_to(out).as_posix()
        for p in out.rglob("*.html")
        if p.read_text().count('<nav class="toc"') > 1
    )
    assert twice == []


def test_no_page_shows_an_unresolved_api_reference(fixture_plugin, tmp_path):
    """A `[label][fabricgym.x]` reference that reaches the HTML as text was
    never resolved; the page's source, code blocks and code spans may show
    the syntax itself."""
    out = tmp_path / "site"
    assert build(BuildOptions(out=out)) == 0
    raw = []
    for p in sorted(out.rglob("*.html")):
        text = re.sub(r"<(textarea|pre|code)\b.*?</\1>", "", p.read_text(), flags=re.S)
        raw += [
            f"{p.relative_to(out).as_posix()}: {m}"
            for m in re.findall(r"\]\[fabricgym[\w.]*\]", text)
        ]
    assert raw == [], "\n".join(raw)
