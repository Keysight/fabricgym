import json

from fabricgym_docs import assemble
from fabricgym_docs.assemble import BuildOptions, build, derived_shell, mounts, stage_pages


def test_stage_holds_only_what_is_generated(fixture_plugin, tmp_path):
    st = stage_pages(BuildOptions(out=tmp_path / "out"))
    assert st.errors == []
    for p in (
        "seams/index.md",
        "reference/index.md",
        "cli/index.md",
        "config/index.md",
        "plugins/index.md",
        "plugins/fixture-plugin/index.md",
        "plugins/fabricgym/index.md",
    ):
        assert p in st.pages, p
    # The hand-written pages are mounted where they live, not staged; so are
    # the shell and the build metadata.
    for p in ("start/index.md", "shell.md", "_shell.md", "_build.md"):
        assert p not in st.pages, p
    assert (
        st.inventory["objects"]["fabricgym.methodologies.Step"]
        == "reference/methodologies/Step.html"
    )


def test_only_hand_pages_that_need_resolving_are_staged(fixture_plugin, tmp_path):
    internal = stage_pages(BuildOptions(out=tmp_path / "out"))
    # Only a page that cites the API is staged, resolved; every other page,
    # the home page among them, is mounted as written. A public build stages
    # the same pages.
    hand = assemble._hand_pages()
    assert "guides/impairments.md" in internal.rewritten
    assert "][fabricgym." not in internal.pages["guides/impairments.md"]
    assert "index.md" not in internal.rewritten
    for key in internal.rewritten:
        assert "][fabricgym." in hand[key] and internal.pages[key] != hand[key], key
    public = stage_pages(BuildOptions(public=True, out=tmp_path / "out"))
    assert public.rewritten == internal.rewritten


def test_no_build_mounts_the_repository_documents(fixture_plugin, tmp_path):
    internal = BuildOptions(out=tmp_path / "out")
    public = BuildOptions(public=True, out=tmp_path / "out")
    for opts in (internal, public):
        assert not any(f'source="{assemble.DOCS}"' in m for m in mounts(opts, tmp_path, {}))
    assert any(
        "fixture-plugin" in e for e in stage_pages(public).errors
    )  # refuses the private plugin


def test_internal_build_shows_the_banner():
    shell = "---\nsite: true\n---\n[[content]]\n"
    out = derived_shell(shell, assemble.DOCS, "v1", ["fixture-plugin"], only=False, public=False)
    # The banner follows the shell's front matter, so the shell stays a shell.
    head, _, rest = out.partition("\n---\n")
    assert head.startswith("---\nsite: true") and rest.lstrip().startswith("> [!WARNING]")
    assert "Internal build" in out and "fixture-plugin" in out
    assert 'version: "v1"' in head


def test_public_shell_has_no_banner():
    shell = "---\nsite: true\n---\n[[content]]\n"
    out = derived_shell(shell, assemble.DOCS, "v1", ["fixture-plugin"], only=False, public=True)
    assert "[[content]]" in out and "Internal build" not in out


def test_derived_shell_reaches_what_the_committed_one_does(tmp_path):
    (tmp_path / "home.md").write_text("# Home\n")
    shell = (
        "---\nsite: true\nplugins: _style\n---\n"
        '[[mount path="a" source="../src"]]\n\n'
        "[Home](./home.md) [Generated](reference/index.md) [Up](../x.md)\n"
    )
    out = derived_shell(shell, tmp_path, "v1", [], only=False, public=False)
    assert f"plugins: {tmp_path}/_style" in out
    assert f'source="{tmp_path.parent}/src"' in out
    assert f"[Home]({tmp_path}/home.md)" in out  # a file: made absolute
    assert "(reference/index.md)" in out  # a link for the site: read from the site's root
    assert "(../x.md)" in out  # nothing on disk: left to the site's tree


def test_derived_shell_leaves_a_link_to_a_staged_page_for_the_site(tmp_path):
    (tmp_path / "home.md").write_text("# Home\n")
    (tmp_path / "other.md").write_text("# Other\n")
    shell = "---\nsite: true\n---\n[Home](./home.md) [Other](./other.md)\n"
    out = derived_shell(shell, tmp_path, "v1", [], only=False, public=False, staged=["home.md"])
    # The file on disk is not the page the site serves, so an absolute link to
    # it would leave the site for the repository host.
    assert "(./home.md)" in out
    assert f"({tmp_path}/other.md)" in out


def test_only_build_drops_the_shells_mounts():
    shell = '---\nsite: true\n---\n[[mount source="."]]\n\n[[content]]\n'
    out = derived_shell(shell, assemble.DOCS, "v1", [], only=True, public=False)
    assert "[[mount" not in out and "[[content]]" in out


def test_two_builds_are_identical(fixture_plugin, tmp_path):
    a = stage_pages(BuildOptions(out=tmp_path / "a"))
    b = stage_pages(BuildOptions(out=tmp_path / "b"))
    assert (a.pages, a.assets, a.inventory, a.errors) == (b.pages, b.assets, b.inventory, b.errors)
    for text in a.pages.values():
        assert str(assemble.REPO) not in text and str(tmp_path) not in text


def _core_project_urls(monkeypatch, urls: list[str]) -> None:
    class _Meta:
        def get_all(self, name):
            return urls if name == "Project-URL" else None

    monkeypatch.setattr(assemble, "metadata", lambda dist: _Meta())


def test_only_build_links_into_core_docs_url(fixture_plugin, tmp_path, monkeypatch):
    _core_project_urls(monkeypatch, ["Documentation, https://docs.example/fabricgym/"])
    st = stage_pages(BuildOptions(only="fixture-plugin", out=tmp_path / "out"))
    assert not any("Project-URL" in e for e in st.errors)
    assert "plugins/fixture-plugin/index.md" in st.pages and "reference/index.md" not in st.pages
    # A site needs a root, and a plugin-only build has no hand-written home.
    assert "index.md" in st.pages


def test_only_build_needs_core_docs_url(fixture_plugin, tmp_path, monkeypatch):
    _core_project_urls(monkeypatch, ["Homepage, https://example.invalid/"])
    st = stage_pages(BuildOptions(only="fixture-plugin", out=tmp_path / "out"))
    assert any("Project-URL: Documentation" in e for e in st.errors)


def test_build_writes_a_site(fixture_plugin, tmp_path):
    out = tmp_path / "site"
    assert build(BuildOptions(out=out)) == 0
    assert (out / "reference/methodologies/Methodology.html").exists()
    assert json.loads((out / "inventory.json").read_text())["version"].startswith("v")
    # The hand-written pages are read where they live.
    assert (out / "index.html").exists() and (out / "start/index.html").exists()


def test_broken_plugin_aborts_the_build(fixture_broken, tmp_path):
    errors = stage_pages(BuildOptions(out=tmp_path / "out")).errors
    assert any(e.startswith("fixture-broken:") for e in errors)
    assert build(BuildOptions(out=tmp_path / "site")) == 1


def _public_fixture(monkeypatch):
    real = assemble.read_bundle

    def read(dist):
        bundle, errors = real(dist)
        if bundle is not None:
            bundle.public = True
        return bundle, errors

    monkeypatch.setattr(assemble, "read_bundle", read)


def _add_asset(monkeypatch, name, data):
    real = assemble.read_bundle

    def read(dist):
        bundle, errors = real(dist)
        if bundle is not None:
            bundle.assets[name] = data
        return bundle, errors

    monkeypatch.setattr(assemble, "read_bundle", read)


def test_public_build_scans_text_assets(fixture_plugin, tmp_path, monkeypatch):
    _public_fixture(monkeypatch)
    st = stage_pages(BuildOptions(public=True, out=tmp_path / "out"))
    assert "plugins/fixture-plugin/guides/notes.txt" in st.assets
    # A documentation-range address is not private: the asset is clean.
    assert not any("notes.txt" in e for e in st.errors)
    _add_asset(monkeypatch, "leak.txt", b"the leaf at 10.1.2.7\n")
    errors = stage_pages(BuildOptions(public=True, out=tmp_path / "out")).errors
    assert any(e.startswith("plugins/fixture-plugin/guides/leak.txt:1:") for e in errors)


def test_internal_build_does_not_scan_assets(fixture_plugin, tmp_path, monkeypatch):
    _add_asset(monkeypatch, "leak.txt", b"the leaf at 10.1.2.7\n")
    assert stage_pages(BuildOptions(out=tmp_path / "out")).errors == []


def test_undecodable_text_asset_is_an_error(fixture_plugin, tmp_path, monkeypatch):
    _public_fixture(monkeypatch)
    real = assemble.read_bundle

    def read(dist):
        bundle, errors = real(dist)
        if bundle is not None:
            bundle.assets["bad.svg"] = b"\xff\xfe\x00"
        return bundle, errors

    monkeypatch.setattr(assemble, "read_bundle", read)
    errors = stage_pages(BuildOptions(public=True, out=tmp_path / "out")).errors
    assert any("bad.svg" in e and "UTF-8" in e for e in errors)


def test_catalog_page_error_is_collected(fixture_plugin, tmp_path, monkeypatch):
    def boom(dist, inv, guides, roles=None):
        raise ValueError(f"{dist.name}: bad help text")

    monkeypatch.setattr(assemble, "catalog_page", boom)
    errors = stage_pages(BuildOptions(out=tmp_path / "out")).errors
    assert "fixture-plugin: bad help text" in errors


def test_rebuild_removes_stale_files(fixture_plugin, tmp_path):
    out = tmp_path / "site"
    assert build(BuildOptions(out=out)) == 0
    (out / "start" / "stale.html").write_text("old")
    (out / "stale.txt").write_text("old")
    assert build(BuildOptions(out=out)) == 0
    assert not (out / "stale.txt").exists() and not (out / "start" / "stale.html").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["site"]


def test_non_docs_out_is_refused_and_left_intact(fixture_plugin, tmp_path):
    out = tmp_path / "mine"
    out.mkdir()
    (out / "precious.txt").write_text("keep")
    assert build(BuildOptions(out=out)) == 1
    assert (out / "precious.txt").read_text() == "keep"


def test_failing_build_leaves_previous_out(fixture_plugin, tmp_path, monkeypatch):
    out = tmp_path / "site"
    assert build(BuildOptions(out=out)) == 0
    (out / "marker.txt").write_text("previous")
    monkeypatch.setattr(assemble, "_md2html", lambda: "false")
    assert build(BuildOptions(out=out)) == 1
    assert (out / "marker.txt").read_text() == "previous"
    assert (out / "inventory.json").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["site"]


def test_users_own_new_and_stage_dirs_survive(fixture_plugin, tmp_path):
    for name in ("site.new", "site.stage"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "mine.txt").write_text("mine")
    assert build(BuildOptions(out=tmp_path / "site")) == 0
    for name in ("site.new", "site.stage"):
        assert (tmp_path / name / "mine.txt").read_text() == "mine"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["site", "site.new", "site.stage"]


def test_symlinked_out_is_refused(fixture_plugin, tmp_path, capsys):
    real = tmp_path / "real"
    assert build(BuildOptions(out=real)) == 0
    link = tmp_path / "link"
    link.symlink_to(real)
    assert build(BuildOptions(out=link)) == 1
    assert "symlink" in capsys.readouterr().out
    assert link.is_symlink() and (real / "inventory.json").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["link", "real"]


def test_successful_build_leaves_no_temp_siblings(fixture_plugin, tmp_path):
    assert build(BuildOptions(out=tmp_path / "site")) == 0
    assert build(BuildOptions(out=tmp_path / "site")) == 0
    assert [p.name for p in tmp_path.iterdir()] == ["site"]


_STAGE_TO_JSON = """
import base64, json, sys
from pathlib import Path
from fabricgym_docs.assemble import BuildOptions, stage_pages
st = stage_pages(BuildOptions(out=Path(sys.argv[1])))
json.dump(
    {
        "pages": st.pages,
        "assets": {k: base64.b64encode(v).decode() for k, v in sorted(st.assets.items())},
        "inventory": st.inventory,
        "errors": st.errors,
    },
    sys.stdout,
    sort_keys=True,
)
"""


def test_stage_is_identical_across_processes(tmp_path):
    """Spec 10.4: the same inputs give the same pages under any hash seed."""
    import json
    import os
    import subprocess
    import sys

    from conftest import FIXTURES

    def stage(seed: str) -> dict:
        env = {**os.environ, "PYTHONHASHSEED": seed}
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(FIXTURES), env.get("PYTHONPATH")]))
        done = subprocess.run(
            [sys.executable, "-c", _STAGE_TO_JSON, str(tmp_path / "out")],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(done.stdout)

    a, b = stage("1"), stage("2")
    assert "plugins/fixture-plugin/index.md" in a["pages"]
    assert a == b


def test_only_accepts_any_spelling_of_the_name(fixture_plugin, tmp_path):
    st = stage_pages(BuildOptions(only="fixture_plugin", out=tmp_path / "out"))
    errors = st.errors
    assert "plugins/fixture-plugin/index.md" in st.pages
    assert not any("matches no installed distribution" in e for e in errors)


def test_only_with_an_unknown_name_is_an_error(fixture_plugin, tmp_path):
    errors = stage_pages(BuildOptions(only="nosuchdist", out=tmp_path / "out")).errors
    [e] = [e for e in errors if "matches no installed distribution" in e]
    assert "'nosuchdist'" in e and "fixture-plugin" in e


def test_text_asset_suffixes_ignore_case(fixture_plugin, tmp_path, monkeypatch):
    _public_fixture(monkeypatch)
    real = assemble.read_bundle

    def read(dist):
        bundle, errors = real(dist)
        if bundle is not None:
            bundle.assets["diagram.SVG"] = b"<svg><text>10.1.2.7</text></svg>"
        return bundle, errors

    monkeypatch.setattr(assemble, "read_bundle", read)
    errors = stage_pages(BuildOptions(public=True, out=tmp_path / "out")).errors
    assert any(e.startswith("plugins/fixture-plugin/guides/diagram.SVG:1:") for e in errors)


def test_site_build_wraps_pages(fixture_plugin, tmp_path):
    out = tmp_path / "site"
    assert build(BuildOptions(out=out)) == 0
    page = (out / "reference/methodologies/Methodology.html").read_text()
    assert 'data-section="reference"' in page and "md2html-pages" in page
    assert 'aria-current="page"' in page and "md2html-breadcrumb" in page
    assert (out / "md2html-search.js").exists()
    # The on-this-page rail lists the page's own headings.
    assert page.count('class="toc"') == 1 and "#fields" in page
    toc = page[page.index('<nav class="toc"') :]
    toc = toc[: toc.index("</nav>")]
    assert "<nav" not in toc[len("<nav") :]  # one landmark, not one nav in another
    assert "[[toc]]" in assemble.DEFAULT_SHELL.read_text()
    # The shell's layout plugin is staged and applied: md2html inlines its CSS.
    assert ".topbar .md2html-search" in page and '<header class="topbar">' in page
    # FabricGym's look is applied after the layout, with a theme toggle in the top bar.
    assert "FabricGym's look" in page and 'class="md2html-theme-toggle"' in page
    # The root page has no section, so md2html fills its sidebar with the
    # whole site; the layout must not hide it.
    home = (out / "index.html").read_text()
    sidebar = home[home.index('<nav class="sidebar"') :]
    assert "reference/index.html" in sidebar[: sidebar.index("</nav>")]
    assert "html:not([data-section])" not in home
    assert "dataclass" in (out / "md2html-search.js").read_text()
    # Neither the shell nor the build metadata is a page.
    assert not (out / "_shell.html").exists() and not list(out.rglob("_build.html"))
    # The internal-build banner is on every page, not only the index.
    for html in ("index.html", "reference/methodologies/Methodology.html", "plugins/index.html"):
        assert "Internal build" in (out / html).read_text(), html


def test_missing_shell_is_a_build_error(fixture_plugin, tmp_path, capsys):
    out = tmp_path / "site"
    opts = BuildOptions(out=out, shell=tmp_path / "no-such-shell.md")
    assert build(opts) == 1
    assert "no-such-shell.md" in capsys.readouterr().out
    assert not out.exists()


def test_a_hand_page_reaches_a_generated_page_and_back(fixture_plugin, tmp_path):
    """Links written for the site, to pages that exist only in it, resolve:
    a guide to a command page and a seam page, a seam page to a guide."""
    out = tmp_path / "site"
    assert build(BuildOptions(out=out)) == 0
    guide = (out / "guides/results.html").read_text()
    assert 'href="../cli/results.html#results-generate"' in guide
    assert 'href="../seams/reports.html"' in guide
    seam = (out / "seams/methodologies.html").read_text()
    assert 'href="../guides/experiments.html"' in seam
    # The page whose API references are resolved here is the staged copy.
    assert (out / "guides/impairments.html").exists()
