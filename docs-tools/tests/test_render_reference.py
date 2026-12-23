from fabricgym_docs.collect_api import ApiObject, Member
from fabricgym_docs.docstrings import parse_docstring
from fabricgym_docs.links import Inventory
from fabricgym_docs.render_reference import reference_pages, render_object
from md2html_check import add_catalog_pages, assert_renders_cleanly, scoped_catalog


def tiny():
    o = ApiObject(
        qualname="fabricgym.demo.Thing",
        aliases=(),
        namespace="fabricgym.demo",
        name="Thing",
        defining="fabricgym._demo.Thing",
        kind="dataclass",
        doc=parse_docstring("A thing.\n\nMore about it, see [`Other`][].\n\nSince: v0.16.0"),
        signature="",
        fields=[
            Member("name", "field", "str", None, parse_docstring("Its name.")),
            Member(
                "key", "field", "str", None, parse_docstring("The key.\n\nWhy the key matters.")
            ),
            Member("size", "field", "int", "3", parse_docstring("How big.")),
        ],
        page="reference/demo/Thing.md",
        source="fabricgym/_demo.py",
    )
    inv = Inventory()
    inv.add("fabricgym.demo.Thing", o.page, defining=o.defining)
    inv.add("fabricgym.demo.Other", "reference/demo/Other.md")
    return o, inv


def test_object_page_shape():
    o, inv = tiny()
    page, errors = render_object(o, "experimental", inv)
    assert errors == []
    assert page.startswith(
        '---\nkind: "dataclass"\nnamespace: "fabricgym.demo"\nnav-title: "Thing"\ntitle: "Thing · fabricgym.demo"\n---\n'
    )
    assert "# `Thing`" in page
    assert (
        "[dataclass]{.chip .kind-dataclass} [experimental]{.chip .stability-experimental} [since v0.16.0]{.chip .since}"
        in page
    )
    assert "see [`Other`](Other.md)" in page
    assert "from fabricgym.demo import Thing" in page
    # required and optional groups, outer fence longer than the inner one
    assert "::::: group Required\n::: defs\n" in page and "::::: group Optional\n" in page
    # the D rule: a summary-only field is one entry, a field with a body links to its section
    assert "`name`: `str`\n: Its name.\n" in page
    assert "`key`: `str`\n: The key. [Details →](#key)\n" in page
    assert "#### `key` {#key}\n" in page and "Why the key matters." in page
    assert "`size`: `int` = `3`\n: How big.\n" in page
    assert "*Defined in `fabricgym/_demo.py`.*" in page


def test_object_page_without_details_has_no_details_heading():
    o, inv = tiny()
    o.fields = o.fields[:1]
    page, _ = render_object(o, "experimental", inv)
    assert "### Details" not in page


def test_export_stability_overrides_its_namespace():
    from fabricgym_docs.collect_api import collect_api
    from fabricgym_docs.links import build_inventory

    api = collect_api()
    pages, _ = reference_pages(api, build_inventory(api))
    assert "{.chip .stability-experimental}" in pages["reference/reporting/Slot.md"]
    assert "{.chip .stability-stable}" in pages["reference/reporting/Report.md"]


def test_real_reference_renders_cleanly(tmp_path):
    from fabricgym_docs.collect_api import collect_api
    from fabricgym_docs.links import build_inventory

    api = collect_api()
    # Generated pages alone: the hand-written reference pages are not staged.
    pages, errors = reference_pages(api, build_inventory(api), hand_root=tmp_path / "no-hand")
    assert errors == []
    assert "reference/index.md" in pages and "reference/methodologies/index.md" in pages
    assert "reference/reporting/chart-specs/index.md" in pages
    from fabricgym_docs.render_seams import seam_pages

    inv, cat = build_inventory(api), scoped_catalog()
    # Generated pages alone: a seam's hand-written source links pages not
    # staged here, so render the seams as if none were written.
    pages.update(seam_pages(cat, inv, guides_root=tmp_path / "no-guides")[0])
    add_catalog_pages(pages, cat, inv)  # and the seam pages link to these
    assert_renders_cleanly(pages, tmp_path)


def test_a_parameter_with_a_body_gets_details():
    doc = parse_docstring(
        "Run it.\n\nArgs:\n    n: How many.\n\n        Counted from one, never zero.\n"
        "    m: Plain.\n\nSince: v0.16.0"
    )
    assert doc.params == {"n": "How many.", "m": "Plain."}
    o = ApiObject(
        qualname="fabricgym.demo.run",
        aliases=(),
        namespace="fabricgym.demo",
        name="run",
        defining="fabricgym._demo.run",
        kind="function",
        doc=doc,
        signature="run(n, m)",
        params=[
            Member("n", "param", "int", None, parse_docstring("How many.")),
            Member("m", "param", "int", None, parse_docstring("Plain.")),
        ],
        page="reference/demo/run.md",
        source="fabricgym/_demo.py",
    )
    o.params[0].doc = parse_docstring("How many.\n\n" + doc.param_bodies["n"])
    inv = Inventory()
    inv.add("fabricgym.demo.run", o.page, defining=o.defining)
    page, errors = render_object(o, "experimental", inv)
    assert errors == []
    assert "`n`: `int`\n: How many. [Details →](#n)\n" in page
    assert "### Details {#parameter-details}\n" in page
    assert "#### `n` {#n}\n" in page and "Counted from one, never zero." in page
    assert "#### `m`" not in page


def test_methods_with_detail_get_a_details_heading():
    o, inv = tiny()
    o.methods = [
        Member("go", "method", None, None, parse_docstring("Go.\n\nAnd keep going.")),
        Member("stop", "method", None, None, parse_docstring("Stop.")),
    ]
    page, errors = render_object(o, "experimental", inv)
    assert errors == []
    methods = page.split("## Methods {#methods}\n", 1)[1]
    assert "### Details {#method-details}\n" in methods
    assert methods.index("### Details {#method-details}") < methods.index("#### `go` {#go}")
    assert "And keep going." in methods and "#### `stop`" not in methods


def test_long_names_break_between_words_in_the_sidebar():
    from fabricgym_docs.md import breakable

    zw = "​"
    assert breakable("calculate_confidence_interval") == f"calculate_{zw}confidence_{zw}interval"
    assert breakable("ImpairmentValidationError") == f"Impairment{zw}Validation{zw}Error"
    assert breakable("Step") == "Step" and breakable("METHODOLOGY_TAG") == f"METHODOLOGY_{zw}TAG"


def test_a_member_named_like_a_section_gets_its_own_anchor():
    """A detailed member called `returns` must not reuse the Returns section's
    anchor; the grid link, the heading and the inventory agree on the new one."""
    from fabricgym_docs.collect_api import Api, Namespace
    from fabricgym_docs.docstrings import ParsedDoc
    from fabricgym_docs.links import build_inventory

    o, _ = tiny()
    o.fields = [
        Member("returns", "field", "str", None, parse_docstring("What came back.\n\nIn full."))
    ]
    page, _ = render_object(o, "experimental", tiny()[1])
    assert "[Details →](#member-returns)" in page
    assert "#### `returns` {#member-returns}\n" in page
    assert "{#returns}" not in page
    ns = Namespace(
        "fabricgym.demo", ParsedDoc(), "experimental", "v0.16.0", (), {}, "reference/demo/index.md"
    )
    inv = build_inventory(Api([ns], [o], []))
    assert inv.targets["fabricgym.demo.Thing.returns"] == (o.page, "member-returns")


def test_an_example_already_fenced_is_not_fenced_again():
    o, inv = tiny()
    o.doc = parse_docstring(
        "A thing.\n\nExample:\n    ```python\n    x = 1\n    ```\n\nSince: v0.16.0"
    )
    page, _ = render_object(o, "experimental", inv)
    example = page.split("## Example {#example}\n", 1)[1]
    assert example.count("```") == 2 and "x = 1" in example
    o.doc = parse_docstring("A thing.\n\nExample:\n    x = 1\n\nSince: v0.16.0")
    page, _ = render_object(o, "experimental", inv)
    assert "## Example {#example}\n\n```python\nx = 1\n```\n" in page


def test_index_lists_hand_written_reference_pages(tmp_path):
    from fabricgym_docs.collect_api import collect_api
    from fabricgym_docs.links import build_inventory
    from fabricgym_docs.render_reference import render_reference_index

    api = collect_api()
    (tmp_path / "a-format.md").write_text(
        "---\ntitle: A Format\n---\n# A Format\n\nWhat the file\nholds.\n\nMore.\n"
    )
    index, _ = render_reference_index(api, build_inventory(api), hand_root=tmp_path)
    assert "## File Formats" in index
    assert "[A Format](./a-format.md)\n: What the file holds.\n" in index
    bare, _ = render_reference_index(api, build_inventory(api), hand_root=tmp_path / "none")
    assert "File Formats" not in bare


def test_a_hand_written_reference_page_without_a_title_is_named(tmp_path):
    import pytest
    from fabricgym_docs.render_reference import _hand_section

    (tmp_path / "untitled.md").write_text("Just a paragraph.\n")
    with pytest.raises(ValueError, match=r"untitled\.md: .*needs a '# ' title"):
        _hand_section(tmp_path)
