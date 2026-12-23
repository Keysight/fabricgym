import pytest
from fabricgym_docs.bundles import (
    Bundle,
    banner,
    non_public,
    public_gate,
    read_bundle,
)
from fabricgym_docs.collect_catalog import DistCatalog
from md2html_check import scoped_catalog


def _bundles(cat):
    return {d: read_bundle(cat.dists[d])[0] for d in cat.dists if cat.dists[d].bundle_module}


def test_read_bundle(fixture_plugin):
    cat = scoped_catalog()
    bundle, errors = read_bundle(cat.dists["fixture-plugin"])
    assert errors == []
    assert bundle.public is False
    assert "index.md" in bundle.pages and "# Fixture plugin" in bundle.pages["index.md"]


def test_public_build_refuses_private_plugin(fixture_plugin):
    cat = scoped_catalog()
    bundles = _bundles(cat)
    errors = public_gate(cat, bundles)
    assert any("fixture-plugin" in e and "public: true" in e for e in errors)
    assert not any(e.startswith("fabricgym ") for e in errors)
    assert "fixture-plugin" in non_public(cat, bundles)
    assert "fabricgym" not in non_public(cat, bundles)


def test_public_true_passes_the_gate(fixture_plugin):
    cat = scoped_catalog()
    bundles = _bundles(cat)
    bundles["fixture-plugin"].public = True
    assert public_gate(cat, bundles) == []
    assert non_public(cat, bundles) == []


def test_undeclared_counts_as_not_public(fixture_plugin):
    cat = scoped_catalog()
    cat.dists["fixture-plugin"].bundle_module = None  # no bundle at all
    assert any("fixture-plugin" in e for e in public_gate(cat, {}))
    bundles = {"fixture-plugin": Bundle("fixture-plugin", None)}
    assert any("fixture-plugin" in e for e in public_gate(cat, bundles))


def test_core_needs_no_declaration(fixture_plugin):
    cat = scoped_catalog()
    assert not any("fabricgym contributes" in e for e in public_gate(cat, {}))


def _dist_with_index(tmp_path, monkeypatch, text):
    pkg = tmp_path / "throwaway_bundle"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "index.md").write_text(text)
    monkeypatch.syspath_prepend(str(tmp_path))
    import throwaway_bundle

    return DistCatalog("throwaway-dist", "1", "", bundle_module=throwaway_bundle)


@pytest.mark.parametrize("value", ["yes", "True", "1", "'true'", '"true"'])
def test_only_a_real_boolean_true_is_public(tmp_path, monkeypatch, value):
    dist = _dist_with_index(tmp_path, monkeypatch, f"---\npublic: {value}\n---\n# X\n")
    bundle, errors = read_bundle(dist)
    assert bundle is not None and bundle.public is None
    assert errors and "true or false" in errors[0]


def test_a_real_boolean_true_is_public(tmp_path, monkeypatch):
    dist = _dist_with_index(tmp_path, monkeypatch, "---\npublic: true\n---\n# X\n")
    assert read_bundle(dist)[0].public is True


def test_no_front_matter_is_undeclared(tmp_path, monkeypatch):
    dist = _dist_with_index(tmp_path, monkeypatch, "# no front matter\n")
    bundle, errors = read_bundle(dist)
    assert bundle is not None and bundle.public is None and errors == []


def test_bundle_without_index_is_an_error(tmp_path, monkeypatch):
    dist = _dist_with_index(tmp_path, monkeypatch, "x")
    (tmp_path / "throwaway_bundle" / "index.md").unlink()
    bundle, errors = read_bundle(dist)
    assert bundle is None and "no index.md" in errors[0]
    assert read_bundle(DistCatalog("x", "1", ""))[0] is None


def test_banner_names_them():
    text = banner(["fabricgym-a", "fabricgym-b"])
    assert text.startswith("> [!WARNING]\n") and "fabricgym-a, fabricgym-b" in text


@pytest.mark.parametrize(
    ("text", "errors"),
    [
        ("---\n---\npublic: true\n", False),
        ("---\n# x\npublic: true\n", True),
        ("---\nmeta:\n  public: true\n---\n", False),
        ("---\npublic: false\npublic: true\n---\n", True),
    ],
)
def test_front_matter_cannot_be_spoofed(tmp_path, monkeypatch, text, errors):
    dist = _dist_with_index(tmp_path, monkeypatch, text)
    bundle, found = read_bundle(dist)
    assert bundle is not None and bundle.public is not True
    assert bool(found) is errors


def test_a_dist_that_fails_to_load_is_not_public(fixture_broken):
    from fabricgym_docs.collect_catalog import collect_catalog

    cat = collect_catalog()
    assert "fixture-broken" in cat.dists
    assert any("fixture-broken" in e for e in public_gate(cat, {}))
    assert "fixture-broken" in non_public(cat, {})


@pytest.mark.parametrize(
    ("text", "errors"),
    [
        ("---\npublic:true\n---\n", True),
        ("---\npublic: true\n----\n", True),
        ("---\npublic: true\n--- \n", True),
        ("﻿---\npublic: true\n---\n", True),
        ("---\n\tpublic: true\n---\n", False),
        ("---\npublic: true # comment\n---\n", True),
    ],
)
def test_malformed_front_matter_is_not_public(tmp_path, monkeypatch, text, errors):
    dist = _dist_with_index(tmp_path, monkeypatch, text)
    bundle, found = read_bundle(dist)
    assert bundle is not None and bundle.public is not True
    assert bool(found) is errors


def test_plain_front_matter_is_public(tmp_path, monkeypatch):
    dist = _dist_with_index(tmp_path, monkeypatch, "---\ntitle: X\npublic: true\n---\n# X\n")
    bundle, found = read_bundle(dist)
    assert bundle.public is True and found == []


def test_a_bundles_own_site_shell_is_ignored(fixture_plugin, tmp_path):
    from fabricgym_docs.assemble import BuildOptions, stage_pages

    bundle, errors = read_bundle(scoped_catalog().dists["fixture-plugin"])
    assert errors == []
    assert "shell.md" not in bundle.pages and "index.md" in bundle.pages
    pages = stage_pages(BuildOptions(out=tmp_path / "out")).pages
    assert "plugins/fixture-plugin/guides/index.md" in pages
    assert "plugins/fixture-plugin/guides/shell.md" not in pages
    assert "shell.md" not in pages["plugins/fixture-plugin/index.md"]


def test_uppercase_md_is_a_page_not_an_asset(tmp_path, monkeypatch):
    dist = _dist_with_index(tmp_path, monkeypatch, "# X\n")
    (tmp_path / "throwaway_bundle" / "Notes.MD").write_text("# Notes\n")
    bundle, _ = read_bundle(dist)
    assert bundle is not None
    # A page is leak-scanned in a public build; an asset is not.
    assert "Notes.MD" in bundle.pages and "Notes.MD" not in bundle.assets
