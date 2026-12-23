"""Render pages with the docs build's own md2html and require zero warnings."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


def md2html() -> str:
    found = os.environ.get("FABRICGYM_DOCS_MD2HTML") or shutil.which("md2html")
    if not found:
        pytest.skip("md2html not found; run through `just docs::test`, which locates it")
    return found


def assert_renders_cleanly(pages: dict[str, str], tmp_path: Path) -> None:
    stage = tmp_path / "stage"
    for rel, text in pages.items():
        p = stage / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    out = subprocess.run(
        [md2html(), "-o", str(tmp_path / "out"), "-link-depth", "-1", str(stage)],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr
    assert out.stderr.rstrip().endswith(", 0 warning(s)"), out.stderr


# Unit tests assert only on these two distributions, never on whatever else
# happens to be installed in the environment running them.
OWN_DISTS = ("fabricgym", "fixture-plugin")


def scoped_catalog():
    """The catalog narrowed to the fixture and core, errors included."""
    from fabricgym_docs.collect_catalog import Catalog, collect_catalog

    cat = collect_catalog()
    return Catalog(
        {n: d for n, d in cat.dists.items() if n in OWN_DISTS},
        [e for e in cat.errors if e.startswith(tuple(f"{n}:" for n in OWN_DISTS))],
    )


def add_catalog_pages(pages: dict[str, str], cat, inv) -> None:
    """Add every catalog page the seam pages of ``cat`` link to."""
    from fabricgym_docs.render_seams import catalog_page, catalog_path

    for dist in cat.dists.values():
        pages[catalog_path(dist.name)] = catalog_page(dist, inv, guides=[])
