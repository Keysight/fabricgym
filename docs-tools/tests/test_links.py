import pytest
from fabricgym_docs.collect_api import collect_api
from fabricgym_docs.links import (
    LinkError,
    build_inventory,
    render_annotation,
    rewrite_links,
)


@pytest.fixture(scope="module")
def api():
    return collect_api()


@pytest.fixture(scope="module")
def inv(api):
    return build_inventory(api)


def test_resolve_qualified_and_short(inv):
    assert inv.resolve("fabricgym.methodologies.Step", None) == "fabricgym.methodologies.Step"
    assert inv.resolve("methodologies.Step", None) == "fabricgym.methodologies.Step"
    assert inv.resolve("Step", None) == "fabricgym.methodologies.Step"


def test_ambiguous_short_reference(inv):
    with pytest.raises(LinkError, match="ambiguous.*fabric.templates.register.*workloads.register"):
        inv.resolve("register", None)
    # inside one of the namespaces it means that one
    assert inv.resolve("register", "fabricgym.workloads") == "fabricgym.workloads.register"


def test_shared_home_short_name_is_not_ambiguous(inv):
    assert inv.resolve("CdfSpec", None) in (
        "fabricgym.reporting.CdfSpec",
        "fabricgym.workloads.CdfSpec",
    )


def test_unknown_reference(inv):
    with pytest.raises(LinkError, match="no public name"):
        inv.resolve("NoSuchThing", None)


def test_href_is_relative(inv):
    assert (
        inv.href("reference/methodologies/Methodology.md", "fabricgym.methodologies.Step")
        == "Step.md"
    )
    assert (
        inv.href("seams/workloads.md", "fabricgym.methodologies.Step")
        == "../reference/methodologies/Step.md"
    )


def test_rewrite_links_skips_fences(inv):
    text = "Use [`Step`][] or [the plan][fabricgym.methodologies.Next].\n\n```\n[`Step`][]\n```\n"
    out, errors = rewrite_links(
        text, "reference/methodologies/Methodology.md", "fabricgym.methodologies", inv
    )
    assert errors == []
    assert "[`Step`](Step.md)" in out and "[the plan](Next.md)" in out
    assert out.endswith("```\n[`Step`][]\n```\n")


def test_rewrite_links_reports_errors(inv):
    _, errors = rewrite_links("See [`register`][].", "x.md", None, inv)
    assert errors and "ambiguous" in errors[0]


def test_annotation_links_public_names(api, inv):
    exp = next(o for o in api.objects if o.qualname == "fabricgym.methodologies.Methodology")
    slot = next(m for m in exp.fields if m.name == "slot")
    out = render_annotation(slot.annotation, exp.page, inv)
    assert "[`Slot`](../reporting/Slot.md)" in out
    assert out.startswith("`Callable[[")


def test_inventory_json(inv):
    data = inv.to_json("v0.16.0")
    assert data["version"] == "v0.16.0"
    assert data["objects"]["fabricgym.methodologies.Step"] == "reference/methodologies/Step.html"


def test_code_span_is_literal(inv):
    text = "x `df[a][b]` y"
    out, errors = rewrite_links(text, "x.md", None, inv)
    assert out == text and errors == []


def test_label_with_code_span_resolves(inv):
    out, errors = rewrite_links(
        "[`Step`][] and [the `Step` class][Step]",
        "reference/methodologies/Methodology.md",
        None,
        inv,
    )
    assert errors == []
    assert out == "[`Step`](Step.md) and [the `Step` class](Step.md)"


def test_double_backtick_span_is_literal(inv):
    text = "a ``x ` [a][b]`` z"
    out, errors = rewrite_links(text, "x.md", None, inv)
    assert out == text and errors == []


def test_rewrite_links_leaves_locally_defined_references(inv):
    text = (
        "See [the guide][Guide Link] and [guide link][], and [`Step`][].\n\n"
        "[guide  LINK]: https://example.com/guide\n"
    )
    out, errors = rewrite_links(text, "reference/x.md", None, inv)
    assert errors == []
    assert "[the guide][Guide Link]" in out and "[guide link][]" in out
    assert "[`Step`](" in out  # an undefined label still resolves against the inventory


def test_rel_links_between_staged_pages():
    from fabricgym_docs.md import rel

    assert rel("seams/index.md", "seams/workloads.md") == "workloads.md"
    assert rel("seams/workloads.md", "plugins/p/index.md") == "../plugins/p/index.md"
    assert rel("index.md", "reference/index.md") == "reference/index.md"
    assert rel("plugins/p/index.md", "plugins/p/guides/a.md") == "guides/a.md"
