import pytest
from fabricgym_docs.collect_api import collect_api
from fabricgym_docs.collect_catalog import collect_catalog
from fabricgym_docs.links import build_inventory
from fabricgym_docs.render_seams import catalog_page, seam_pages
from fabricgym_docs.seams import SEAMS, register_snippet, seam_slug
from md2html_check import add_catalog_pages, assert_renders_cleanly, scoped_catalog


def test_seams_are_exactly_the_declared_groups():
    from fabricgym._api_meta import ENTRY_POINT_GROUPS

    assert set(SEAMS) == set(ENTRY_POINT_GROUPS)


def test_catalog_groups_by_distribution(fixture_plugin):
    cat = scoped_catalog()  # errors from other installed distributions are not ours
    assert cat.errors == []
    fx = cat.dists["fixture-plugin"]
    assert fx.version == "1.0" and fx.summary == "A plugin that exists for the docs tests."
    assert [w.name for w in fx.contributions["fabricgym.workloads"]] == ["echo"]
    assert [r.name for r in fx.contributions["fabricgym.roles"]] == ["fixture.echo_latency"]
    assert fx.bundle_module is not None
    hooks = fx.contributions["fabricgym.site_files"]
    assert [(h.name, h.target) for h in hooks] == [("fixture", "fixture_plugin:site_files")]
    core = cat.dists["fabricgym"]
    assert {w.name for w in core.contributions["fabricgym.workloads"]} >= {
        "traffic",
        "connectivity",
    }


def test_broken_plugin_fails_with_its_name(fixture_plugin, monkeypatch):
    import fixture_plugin as fp

    monkeypatch.setattr(fp, "ROLES", ["not a role"])
    errors = collect_catalog().errors
    assert any("fixture-plugin" in e and "fabricgym.roles" in e and "RoleSpec" in e for e in errors)


def test_a_site_files_hook_that_is_not_callable_fails_with_its_name(fixture_plugin, monkeypatch):
    import fixture_plugin as fp

    monkeypatch.setattr(fp, "site_files", {"format": 1})
    errors = collect_catalog().errors
    assert any(
        "fixture-plugin" in e and "fabricgym.site_files" in e and "not callable" in e
        for e in errors
    )


def test_register_snippet():
    assert register_snippet("fabricgym.workloads").startswith(
        '[project.entry-points."fabricgym.workloads"]\n'
    )


def test_pages_render(fixture_plugin, tmp_path):
    api = collect_api()
    inv = build_inventory(api)
    cat = scoped_catalog()
    # Rendered alone, so as if no guide were written (the guides are not staged).
    pages, errors = seam_pages(cat, inv, guides_root=tmp_path / "no-guides")
    assert errors == []
    assert "seams/index.md" in pages and "seams/workloads.md" in pages
    workloads = pages["seams/workloads.md"]
    assert "## Installed in this build" in workloads
    assert "[`echo`](../plugins/fixture-plugin/index.md#workload-echo)" in workloads
    page = catalog_page(cat.dists["fixture-plugin"], inv, guides=[])
    assert "# fixture-plugin" in page
    assert "`--size` · `str` = `1MB`\n: Bytes to send.\n" in page
    assert "One of `fast`, `slow`." in page
    assert "| `latency_us` | `float` | us |" in page
    from fabricgym_docs.render_reference import reference_pages

    add_catalog_pages(pages, cat, inv)
    pages.update(reference_pages(api, inv, hand_root=tmp_path / "no-hand")[0])
    pages.setdefault("seams/index.md", "# Plugin Seams\n")  # core's catalog links it
    assert_renders_cleanly(pages, tmp_path)


def test_seam_rows_are_sorted_by_name_within_a_dist(fixture_plugin):
    inv = build_inventory(collect_api())
    cat = scoped_catalog()
    rows = [
        line.split("]")[0]
        for line in seam_pages(cat, inv)[0]["seams/workloads.md"].splitlines()
        if line.startswith("| [")
    ]
    fixture_row = rows.index("| [`echo`")
    assert rows[:fixture_row] == sorted(rows[:fixture_row])


def test_workload_has_a_sample_command_line(fixture_plugin):
    inv = build_inventory(collect_api())
    page = catalog_page(scoped_catalog().dists["fixture-plugin"], inv, guides=[])
    assert (
        '```bash {caption="Sample command"}\nfabricgym run echo --topology TOPOLOGY --size 1MB\n'
        in page
    )


def test_sample_command_placeholders_are_uppercase():
    # Not <port-location>: the site's shell grammar drops the last letter of a
    # <word> from its highlight (see _sample_command).
    from types import SimpleNamespace

    from fabricgym_docs.render_seams import _sample_command

    w = SimpleNamespace(
        name="ccl",
        params=[
            SimpleNamespace(name="port_location", type=str, default=...),
            SimpleNamespace(name="transport", type=str, default="grpc"),
            SimpleNamespace(name="verbose", type=bool, default=False),
            SimpleNamespace(name="tag", type=str, default=None),
        ],
    )
    assert _sample_command(w) == (
        "fabricgym run ccl --topology TOPOLOGY --port-location PORT_LOCATION --transport grpc"
    )


def test_long_param_help_gets_a_details_entry(fixture_plugin, monkeypatch):
    import fixture_plugin as fp

    monkeypatch.setattr(
        fp.WORKLOAD.params[0], "help", "Bytes to send.\n\nSent in one burst, then echoed back."
    )
    page = catalog_page(
        scoped_catalog().dists["fixture-plugin"], build_inventory(collect_api()), guides=[]
    )
    assert "[Details →](#workload-echo-size)" in page
    assert "#### `--size` {#workload-echo-size}" in page
    assert "Sent in one burst, then echoed back." in page
    assert "[Details →](#workload-echo-mode)" not in page


def test_unloadable_entry_point_is_an_error_naming_it(fixture_broken):
    errors = collect_catalog().errors
    assert any(
        e.startswith("fixture-broken:") and "fabricgym.roles" in e and "'missing'" in e
        for e in errors
    )


def test_a_renamed_implement_export_is_a_named_error(fixture_plugin, monkeypatch):
    import dataclasses

    from fabricgym_docs import render_seams

    group = next(g for g, s in render_seams.SEAMS.items() if s.implement)
    seam = render_seams.SEAMS[group]
    renamed = dataclasses.replace(seam, implement=(*seam.implement, "fabricgym.gone.Renamed"))
    monkeypatch.setitem(render_seams.SEAMS, group, renamed)
    _, errors = seam_pages(scoped_catalog(), build_inventory(collect_api()))
    assert errors == [
        f"seams.py: the {group} seam names fabricgym.gone.Renamed under implement, "
        "which is not a public name"
    ]


def test_table_cells_escape_pipes_and_newlines(fixture_plugin):
    from fabricgym_docs.md import cell

    assert cell("a | b\nc") == "a \\| b c"
    cat = scoped_catalog()
    cat.dists["fixture-plugin"].summary = "Reads | writes\nboth."
    pages, _ = seam_pages(cat, build_inventory(collect_api()))
    [row] = [line for line in pages["seams/docs.md"].splitlines() if "fixture-plugin" in line]
    assert row.endswith("| Reads \\| writes both. |")
    assert row.replace("\\|", "").count("|") == 3


def _source_text(roles=None, **kwargs):
    from fabricgym_docs.links import Inventory
    from fabricgym_docs.render_reference import _Page
    from fabricgym_docs.render_seams import _contribution

    from fabricgym.reporting import SourceSpec

    kwargs.setdefault("builder", lambda loader: None)
    p = _Page("plugins/x/index.md", None, Inventory())
    return _contribution("fabricgym.sources", SourceSpec("x.s", **kwargs), p, roles)


def _visible(text: str) -> str:
    """What a reader sees before hovering: no attribute blocks, so no classes
    and no tips."""
    import re

    return re.sub(r"\]\{[^}]*\}", "]", text)


def _tip(label: str, tip: str, *classes: str) -> str:
    """The start of a chip with a tip, as md.chip writes it (``tip`` may be a prefix)."""
    from fabricgym_docs.md import _attr_value, _escape

    names = " ".join(f".{c}" for c in ("chip", *classes))
    return f'[{_escape(label)}]{{{names} tip="{_attr_value(tip)}'


def test_a_source_shows_its_description_then_chips():
    text = _source_text(description="Each epoch's time, one row per rank.")
    assert (
        "\nEach epoch's time, one row per rank.\n\n" + _tip("per run", "Builds one", "grain")
        in text
    )
    assert _tip("no role", "Fills no role: ", "role") in text


def test_a_source_without_a_description_says_what_its_builder_says():
    def build(loader):
        """One row per epoch, with ``host/rank``
        labels across the run.

        Detail a reader of the list does not need.
        """

    text = _source_text(builder=build)
    assert "\nOne row per epoch, with ``host/rank`` labels across the run.\n\n" in text
    assert "Detail" not in text


def test_a_source_with_no_text_of_its_own_borrows_its_one_role_description():
    from types import SimpleNamespace

    from fabricgym.reporting import RoleBinding

    roles = {"x.role": SimpleNamespace(description="Per-port counters, one row per port.")}
    text = _source_text(roles, provides=[RoleBinding("x.role")])
    assert "\nPer-port counters, one row per port.\n\n" in text
    two = _source_text(roles, provides=[RoleBinding("x.role"), RoleBinding("x.other")])
    assert "Per-port counters" not in two


def test_a_source_with_nothing_to_say_shows_only_its_chips_and_no_placeholder():
    text = _source_text()
    assert text.split("\n", 2)[2].startswith(_tip("per run", "Builds one", "grain"))
    assert "ndocumented" not in text


@pytest.mark.parametrize(
    ("grain", "label", "tip"),
    [
        ("run", "per run", "Builds one table per run, from that run alone."),
        ("trial", "per trial", "Builds one table per run, with a row for each trial"),
        ("run_set", "across runs", "Builds one table across every run in the report"),
    ],
)
def test_a_source_grain_is_a_short_chip_with_a_tip(grain, label, tip):
    from fabricgym.reporting import RoleBinding

    provides = [] if grain == "run_set" else [RoleBinding("x.role")]
    text = _source_text(grain=grain, provides=provides)
    assert _tip(label, tip, "grain") in text
    assert "grain" not in _visible(text).lower()
    if provides:
        assert _tip("x.role", "Fills the x.role role: ", "role") in text


@pytest.mark.parametrize(
    ("label", "tip"),
    [
        ("acme.trafficgen.per_qp_latency", "Fills the acme.trafficgen.per_qp_latency role."),
        ("a*b`c", 'Say "hi" & it\'s <b>x</b> &amp; ends with \\'),
        ("[x](y) a]b", 'back\\"slash'),
    ],
)
def test_a_chip_and_its_tip_render_as_written(label, tip, tmp_path):
    """md2html reads a label as inline Markdown, so md.chip escapes it to keep
    it plain text, a lone bracket included, and takes a tip as written but
    decodes entities, so md.chip encodes the quote, ampersand and backslash;
    both must come back as given."""
    import html
    import re

    from fabricgym_docs.md import chip

    assert_renders_cleanly({"index.md": f"# T\n\n{chip(label, 'k', tip=tip)}\n"}, tmp_path)
    page = (tmp_path / "out" / "index.html").read_text()
    m = re.search(
        r'<span class="chip k md2html-tip-host"[^>]*>(.*?)</span>'
        r'<span class="md2html-tooltip"[^>]*>(.*?)</span>',
        page,
    )
    assert m, page[:2000]
    assert (html.unescape(m.group(1)), html.unescape(m.group(2))) == (label, tip)


def test_a_plain_chip_stays_as_written():
    from fabricgym_docs.md import chip

    assert chip("plain", "k") == "[plain]{.chip .k}"


def test_every_source_grain_has_a_chip():
    import typing

    from fabricgym_docs.render_seams import _GRAIN_CHIPS

    from fabricgym.reporting import SourceSpec

    # Only grain's annotation: the class's others name types it imports lazily.
    annotation = SourceSpec.__annotations__["grain"]
    if isinstance(annotation, str):
        annotation = eval(annotation, {"Literal": typing.Literal})
    grains = typing.get_args(annotation)
    assert grains
    assert set(_GRAIN_CHIPS) == set(grains)


def test_a_seam_page_wraps_its_source(tmp_path):
    (tmp_path / "workloads.md").write_text(
        "---\nnav-order: 1\n---\n# Workloads Seam\n\nA workload is traffic.\n\n"
        "## What core calls {#lifecycle}\n\nIt runs.\n"
    )
    (tmp_path / "index.md").write_text("# Plugin Seams\n\nA plugin adds.\n\n## Names\n\nN.\n")
    pages, _ = seam_pages(scoped_catalog(), build_inventory(collect_api()), guides_root=tmp_path)
    page = pages["seams/workloads.md"]
    # The source's own front matter and title give way to the generated ones.
    assert "nav-order" not in page and page.count("\n# ") == 1
    # Intro, then what you implement, then the source's sections, then the installs.
    order = [
        "A workload is traffic.",
        "## What you implement",
        "## What core calls",
        "## Installed",
    ]
    assert [page.index(s) for s in order] == sorted(page.index(s) for s in order)
    assert 'Register it under `[project.entry-points."fabricgym.workloads"]`' in page
    # A seam with no source still says how to register.
    assert "## Register it {#register}" in pages["seams/roles.md"]
    index = pages["seams/index.md"]
    order = ["A plugin adds.", "## The seams", "[Workloads Seam](workloads.md)", "## Names"]
    assert [index.index(s) for s in order] == sorted(index.index(s) for s in order)


def test_every_seam_has_a_source():
    """Each seam's page is built around a hand-written source, so a new seam
    must come with one (docs/site/contributing/docs.md#sources)."""
    from fabricgym_docs.render_seams import GUIDES
    from fabricgym_docs.seams import SEAMS, seam_slug

    missing = [g for g in SEAMS if not (GUIDES / f"{seam_slug(g)}.md").is_file()]
    assert not missing, f"no source in docs/site/seams/ for {missing}"


def test_orphan_seam_source_is_an_error(tmp_path):
    (tmp_path / "workloads.md").write_text("# Workloads Seam\n\nA workload is traffic.\n")
    (tmp_path / "index.md").write_text("# Seams\n\nThe seam list.\n")
    (tmp_path / "stray.md").write_text("# Stray\n\nNo seam has this.\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "workloads.md").write_text("# Nested\n\nA seam's slug, one level down.\n")
    (tmp_path / "sub" / "index.md").write_text("# Nested index\n\nOnly the top one is exempt.\n")
    _, errors = seam_pages(scoped_catalog(), build_inventory(collect_api()), guides_root=tmp_path)
    orphans = sorted(e.split(":", 1)[0] for e in errors if "no seam in seams.py has this page" in e)
    assert orphans == [
        "docs/site/seams/stray.md",
        "docs/site/seams/sub/index.md",
        "docs/site/seams/sub/workloads.md",
    ], errors


def test_a_plugin_page_stat_tile_links_to_its_section(fixture_plugin):
    from fabricgym_docs.links import build_inventory
    from fabricgym_docs.render_seams import catalog_page

    cat = scoped_catalog()
    dist = cat.dists["fixture-plugin"]
    text = catalog_page(dist, build_inventory(collect_api()), [])
    stats = text[text.index("::: stats\n") : text.index(":::\n", text.index("::: stats\n") + 9)]
    groups = [g for g in SEAMS if dist.contributions.get(g)]
    assert groups
    for g in groups:
        n = len(dist.contributions[g])
        slug = seam_slug(g)
        assert f"[{n}](#{slug})\n: {SEAMS[g].title}\n" in stats
        assert f"{{#{slug}}}" in text  # the section heading the tile links to
