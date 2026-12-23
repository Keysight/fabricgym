"""Build the site: md2html places the hand-written sources itself, and this
module writes only what exists nowhere in the repository.

The shell's ``[[mount]]`` markers say where the hand-written pages live. What
is written to a scratch directory and mounted beside them is the pages the
code generates (the API reference, command line, configuration, seams and
plugin catalog), plugin bundles, and the one hand-written page whose reference
links need resolving against the API. Nothing in the source tree is edited.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
from collections.abc import Collection
from dataclasses import dataclass
from importlib.metadata import metadata
from importlib.metadata import version as dist_version
from pathlib import Path

from . import md
from .bundles import Bundle, banner, non_public, public_gate, read_bundle
from .collect_api import collect_api
from .collect_catalog import collect_catalog
from .collect_cli import collect_cli
from .leaks import scan
from .links import build_inventory, rewrite_links
from .md import front_matter
from .render_cli_config import WorkloadDocs, cli_pages, config_pages
from .render_reference import reference_pages
from .render_seams import _anchor, catalog_page, catalog_path, seam_pages

REPO = Path(__file__).resolve().parents[2]
DOCS = REPO / "docs"
DEFAULT_SHELL = DOCS / "site" / "shell.md"
DEFAULT_OUT = REPO / "build" / "docs-site"
# Assets that are text; a public build scans them like pages.
TEXT_SUFFIXES = (".svg", ".txt", ".css", ".js", ".json", ".yaml", ".yml", ".csv", ".html")


@dataclass
class BuildOptions:
    public: bool = False
    shell: Path = DEFAULT_SHELL
    out: Path = DEFAULT_OUT
    only: str | None = None


@dataclass
class Stage:
    """What the build writes to scratch, and what it learned on the way."""

    pages: dict[str, str]  # site path -> Markdown, generated or rewritten
    assets: dict[str, bytes]  # site path -> bytes, from plugin bundles
    inventory: dict
    errors: list[str]
    private: list[str]  # installed packages a public build would refuse
    rewritten: list[str]  # hand-written pages staged because their references were resolved


def _hand_pages() -> dict[str, str]:
    """The hand-written pages as written, keyed by path under docs/site. The
    seams/ sources are not pages of their own: seam_pages wraps each in its
    generated seam page."""
    root = DOCS / "site"
    return {
        p.relative_to(root).as_posix(): p.read_text()
        for p in sorted(root.rglob("*.md"))
        if p.name != "shell.md" and p.relative_to(root).parts[0] != "seams"
    }


def _title(page: str, fallback: str) -> str:
    return next((ln[2:].strip() for ln in page.splitlines() if ln.startswith("# ")), fallback)


_MD_LINK = re.compile(r"\]\(([^)\s#]+\.md)(?:#[^)]*)?\)")


def _children(pages: dict[str, str], index: str) -> list[str]:
    """The pages the sidebar puts under ``index``: the others in its
    directory, and the index of each directory directly below it."""
    d = posixpath.dirname(index)
    return [
        key
        for key in pages
        if key != index
        and not posixpath.basename(key).startswith("_")
        and (
            posixpath.dirname(key) == d
            or (posixpath.dirname(posixpath.dirname(key)) == d and key.endswith("/index.md"))
        )
    ]


def _front(text: str, key: str) -> str | None:
    """A flat front matter value, unquoted; ``None`` when the key is absent."""
    if not text.startswith("---\n"):
        return None
    head = text[len("---\n") : text.find("\n---\n", len("---"))]
    for line in head.splitlines():
        if line.startswith(f"{key}:"):
            return line.split(":", 1)[1].strip().strip('"')
    return None


def _has_nav_order(text: str) -> bool:
    return _front(text, "nav-order") is not None


def _linked(pages: dict[str, str], index: str, children: list[str]) -> list[str]:
    """``children`` in the order ``index`` first links them; unlinked ones left out."""
    base = posixpath.dirname(index)
    links = [posixpath.normpath(posixpath.join(base, h)) for h in _MD_LINK.findall(pages[index])]
    return [c for c in dict.fromkeys(links) if c in children]


def _sidebar_order(pages: dict[str, str], index: str) -> list[str]:
    """The pages under ``index`` in the order the sidebar shows them: md2html's
    rule, ``nav-order`` then label, with the order ``order_from_indexes``
    gives a directory that sets none."""
    children = _children(pages, index)
    if any(_has_nav_order(pages[c]) for c in children):
        rank = {
            c: int(_front(pages[c], "nav-order") or 0) for c in children if _has_nav_order(pages[c])
        }
    else:
        rank = {c: n for n, c in enumerate(_linked(pages, index, children))}

    def label(key: str) -> str:
        return (_front(pages[key], "nav-title") or _title(pages[key], key)).lower()

    return sorted(children, key=lambda c: (c not in rank, rank.get(c, 0), label(c)))


def page_tree(pages: dict[str, str], index: str, depth: int = 0) -> list[tuple[str, int]]:
    """``index`` and everything below it, as the sidebar nests and orders them."""
    out = [(index, depth)]
    for key in _sidebar_order(pages, index):
        if posixpath.basename(key) == "index.md":
            out += page_tree(pages, key, depth + 1)
        else:
            out.append((key, depth + 1))
    return out


def _scan_text(pages: dict[str, str], assets: dict[str, bytes]) -> list[str]:
    """Leak-scan pages and text assets; an undecodable text asset is an error."""
    errors: list[str] = []
    texts = dict(pages)
    for rel, data in assets.items():
        if not rel.lower().endswith(TEXT_SUFFIXES):
            continue
        try:
            texts[rel] = data.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"{rel}: a text asset is not valid UTF-8, so it cannot be leak-scanned")
    return errors + scan(texts)


def _canonical(name: str) -> str:
    """A distribution name normalised per PEP 503, so ``--only`` accepts any spelling."""
    return re.sub(r"[-_.]+", "-", name).lower()


def stage_pages(opts: BuildOptions) -> Stage:
    errors: list[str] = []
    version = "v" + dist_version("fabricgym")
    api = collect_api()
    inv = build_inventory(api)
    catalog = collect_catalog()
    errors += catalog.errors
    bundles: dict[str, Bundle] = {}
    for dist in catalog.dists.values():
        b, e = read_bundle(dist)
        errors += e
        if b is not None:
            bundles[dist.name] = b
    if opts.public:
        errors += public_gate(catalog, bundles)
    pages: dict[str, str] = {}
    assets: dict[str, bytes] = {}
    rewritten: list[str] = []
    if opts.only is not None:
        base = _core_docs_url()
        if base is None:
            errors.append(
                "fabricgym declares no Project-URL: Documentation; a plugin-only build "
                "links into core's published docs and needs it"
            )
        else:
            inv.external_base = f"{base.rstrip('/')}/{version}/"
    if opts.only is None:
        # A hand-written page links into the API with the same reference
        # syntax as a docstring, resolved here against this build. Only a page
        # the resolution changes is staged; the rest are mounted as written.
        for key, text in _hand_pages().items():
            resolved, e = rewrite_links(text, key, None, inv)
            errors += e
            if resolved != text:
                pages[key] = resolved
                rewritten.append(key)
        ref, e = reference_pages(api, inv)
        pages.update(ref)
        errors += e
        seams, e = seam_pages(catalog, inv)
        pages.update(seams)
        errors += e
        # Each workload's `fabricgym run` entry links to its package's pages
        # rather than listing every flag.
        # Keyed by both names, since a colliding short name's command is the
        # qualified one.
        workloads = {
            key: WorkloadDocs(
                dist.name,
                f"{catalog_path(dist.name)}#{_anchor('fabricgym.workloads', w)}",
                f"plugins/{dist.name}/guides/usage.md"
                if "usage.md" in getattr(bundles.get(dist.name), "pages", {})
                else None,
                w.vendor,
                w.name,
            )
            for dist in catalog.dists.values()
            for w in dist.contributions.get("fabricgym.workloads", [])
            for key in (w.name, w.qualified_name)
        }
        cli, e = cli_pages(collect_cli(), workloads)
        pages.update(cli)
        errors += e
        pages.update(config_pages())
    else:
        pages["index.md"] = (
            front_matter(title="Plugin Documentation")
            + "# Plugin Documentation\n\n"
            + '[[pages from="page" depth="1"]]\n'
        )
    private = non_public(catalog, bundles)
    if opts.only is not None and not any(
        _canonical(name) == _canonical(opts.only) for name in catalog.dists
    ):
        errors.append(
            f"--only {opts.only!r} matches no installed distribution; available: "
            + ", ".join(sorted(catalog.dists))
        )
    rows = []
    # Every package's roles, so a source can borrow the description of a role
    # another package declares.
    roles = {
        r.name: r
        for d in catalog.dists.values()
        for r in d.contributions.get("fabricgym.roles", [])
    }
    for dist in catalog.dists.values():
        if opts.only is not None and _canonical(dist.name) != _canonical(opts.only):
            continue
        if opts.public and dist.name in private:
            continue
        guides: list[tuple[str, str, int]] = []
        if dist.name in bundles:
            b = bundles[dist.name]
            for rel, text in b.pages.items():
                key = f"plugins/{dist.name}/guides/{rel}"
                # A bundle links into core with the same reference syntax
                # as a docstring, resolved here against this build.
                text, e = rewrite_links(text, key, None, inv)
                errors += e
                pages[key] = text
            # As the sidebar shows them: the bundle's index, its pages beneath.
            prefix = f"plugins/{dist.name}/guides/"
            bundle = {k: t for k, t in pages.items() if k.startswith(prefix)}
            if f"{prefix}index.md" in bundle:
                guides = [
                    (_title(bundle[k], k), k, d) for k, d in page_tree(bundle, f"{prefix}index.md")
                ]
            for rel, data in b.assets.items():
                assets[f"plugins/{dist.name}/guides/{rel}"] = data
        try:
            pages[catalog_path(dist.name)] = catalog_page(dist, inv, guides, roles)
        except ValueError as exc:
            errors.append(str(exc))
        rows.append(
            f"[{dist.name}]({md.rel('plugins/index.md', catalog_path(dist.name))})\n: {dist.summary or '*No summary.*'}\n"
        )
    pages["plugins/index.md"] = (
        front_matter(title="Plugins in This Build", nav_title="Plugins", nav_order="7")
        + "# Plugins in This Build\n\n"
        "Every workload, topology template, impairment, report and panel comes "
        "from an installed package, through one of the "
        f"[Plugin Seams]({md.rel('plugins/index.md', 'seams/index.md')}). "
        "That includes FabricGym's own built-ins: core registers them through "
        "the same seams, so `fabricgym` is listed here beside the plugins. Each "
        "package's page catalogs what it adds.\n\n::: defs\n" + "\n".join(rows) + ":::\n"
    )
    if opts.public:
        # The hand-written pages are read where they live, so scan them here.
        errors += _scan_text(
            {**pages, **{f"site/{k}": t for k, t in _hand_pages().items()}}, assets
        )
    return Stage(pages, assets, inv.to_json(version), errors, private, rewritten)


def _core_docs_url() -> str | None:
    for entry in metadata("fabricgym").get_all("Project-URL") or []:
        label, _, url = entry.partition(",")
        if label.strip().lower() == "documentation":
            return url.strip() or None
    return None


def _md2html() -> str:
    found = os.environ.get("FABRICGYM_DOCS_MD2HTML") or shutil.which("md2html")
    if not found:
        raise SystemExit("fabricgym-docs: md2html not found; run through `just docs::site`")
    return found


def _attrs(**attrs: str) -> str:
    return " ".join(f'{k.replace("_", "-")}="{v}"' for k, v in attrs.items())


def _anchored(shell: str, base: Path, staged: Collection[str] = ()) -> str:
    """The shell as written, with every path in it made absolute against
    ``base``, so the copy in scratch reaches what the committed one does. A
    link to a page in ``staged`` stays as written."""

    def absolute(path: str) -> str:
        return path if os.path.isabs(path) else str(Path(os.path.normpath(base / path)))

    shell = re.sub(
        r'(\[\[mount\b[^\]]*?\bsource=")([^"]+)"',
        lambda m: m.group(1) + absolute(m.group(2)) + '"',
        shell,
    )
    shell = re.sub(
        r"^(plugins:\s*)(\S.*)$",
        lambda m: m.group(1) + ", ".join(absolute(p.strip()) for p in m.group(2).split(",")),
        shell,
        flags=re.M,
    )

    # A link to a file is made absolute so it reaches the file from scratch. A
    # link to nothing on disk is written for the site, and stays relative to
    # be read from the site's root. So does a link to a staged page: the file
    # on disk is not the page the site serves, and a link to it would leave
    # the site for the repository host.
    def link(m: re.Match[str]) -> str:
        target = m.group(1)
        file = target.split("#")[0]
        if os.path.normpath(file) in staged:
            return m.group(0)
        return f"]({absolute(target)})" if (base / file).exists() else m.group(0)

    return re.sub(r"\]\((\.{1,2}/[^)\s]*)\)", link, shell)


def derived_shell(
    text: str,
    base: Path,
    version: str,
    private: list[str],
    only: bool,
    public: bool,
    staged: Collection[str] = (),
) -> str:
    """The committed shell as this build needs it: paths made absolute, the
    build's version in its front matter, a banner after the front matter when
    a package is not public, and, for a plugin-only build, none of the shell's
    mounts (the build mounts its own root). Links to the hand-written pages
    the build stages in their place (``staged``) are left for the site."""
    text = _anchored(text, base, staged)
    if only:
        text = re.sub(r"^\[\[mount\b[^\]]*\]\]\n\n?", "", text, flags=re.M)
    head, sep, rest = text.partition("\n---\n")
    if not sep:
        return banner(private) + text if private and not public else text
    head += f'\nversion: "{version}"'
    body = rest
    if private and not public:
        body = "\n" + banner(private) + "\n" + rest
    return head + sep + body


def mounts(opts: BuildOptions, gen: Path, staged: dict[str, str]) -> list[str]:
    """The ``--mount`` values for what the shell cannot name: the scratch
    directory's top-level pages and directories, and, on an internal build,
    the repository's own documents."""
    out = []
    tops = sorted({k.split("/")[0] for k in staged})
    for top in tops:
        if "/" not in top and top.endswith(".md"):
            # Only a home page is a file at the top: the plugin-only build's
            # root, or a home page whose API references were resolved.
            out.append(
                _attrs(source=gen / top)
                if opts.only is not None
                else _attrs(path="index", source=gen / top)
            )
            continue
        out.append(_attrs(path=top, source=gen / top, nav_sort="links"))
    return out


def build(opts: BuildOptions) -> int:
    st = stage_pages(opts)
    if not opts.shell.is_file():
        st.errors.append(f"the site shell {opts.shell} does not exist or is not a file")
    if st.errors:
        for e in st.errors:
            print(f"fabricgym-docs: {e}")
        return 1
    out = opts.out
    if out.is_symlink():
        print(f"fabricgym-docs: {out} is a symlink; give the real directory as -o")
        return 1
    # Never delete a directory that is not a previous docs build.
    if out.exists() and not (out / "inventory.json").is_file():
        print(
            f"fabricgym-docs: {out} exists and is not a previous docs build "
            "(no inventory.json); refusing to replace it"
        )
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    # Unique scratch directories beside `out` (same filesystem, so renames
    # are atomic), never named so that they could collide with the user's.
    prefix = f".{out.name}."
    new = Path(tempfile.mkdtemp(dir=out.parent, prefix=prefix))
    # The generated pages live under the repository, so they are inside the
    # source root md2html reads and bounds a build to.
    (REPO / "build").mkdir(exist_ok=True)
    scratch = Path(tempfile.mkdtemp(dir=REPO / "build", prefix=".docs-scratch-"))
    old: Path | None = None
    try:
        gen = scratch / "gen"
        for rel, text in st.pages.items():
            target = gen / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        for rel, data in st.assets.items():
            target = gen / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        shell = scratch / "shell.md"
        shell.write_text(
            derived_shell(
                opts.shell.read_text(),
                gen if opts.only is not None else opts.shell.parent,
                st.inventory["version"],
                st.private,
                opts.only is not None,
                opts.public,
                st.rewritten,
            )
        )
        cmd = [_md2html(), "--site", str(shell), "-o", str(new), "--source-root", str(REPO)]
        # A hand-written page that was resolved against the API is mounted
        # from scratch instead of from where it lives.
        for k in st.rewritten:
            cmd += ["--exclude", f"docs/site/{k}"]
        for m in mounts(opts, gen, st.pages):
            cmd += ["--mount", m]
        run = subprocess.run(cmd, capture_output=True, text=True)
        print(run.stderr, end="")
        if run.returncode != 0 or not run.stderr.rstrip().endswith(", 0 warning(s)"):
            print(
                "fabricgym-docs: md2html reported warnings or failed; treating it as a build failure"
            )
            return 1
        (new / "inventory.json").write_text(
            json.dumps(st.inventory, indent=1, sort_keys=True) + "\n"
        )
        # Swap with no moment where neither copy exists: move the old build
        # aside, move the new one in, and only then delete the old one.
        if out.exists():
            old = Path(tempfile.mkdtemp(dir=out.parent, prefix=prefix))
            old.rmdir()
            os.rename(out, old)
        try:
            os.rename(new, out)
        except BaseException:
            if old is not None:
                os.rename(old, out)
                old = None
            raise
        if old is not None:
            shutil.rmtree(old)
            old = None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        shutil.rmtree(new, ignore_errors=True)
        if old is not None and not out.exists():
            os.rename(old, out)
    return 0
