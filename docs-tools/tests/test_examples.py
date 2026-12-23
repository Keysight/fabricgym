"""The executed examples (docs/site/contributing/docs.md#code)."""

import pytest
from fabricgym_docs.collect_api import collect_api
from fabricgym_docs.examples import (
    SITE,
    docstring_examples,
    is_fenced,
    python_fences,
    run_example,
    run_page,
)


def test_python_fences_skip_illustrative_and_other_languages():
    text = (
        "# P\n\n```python\nx = 1\n```\n\n```bash\nls\n```\n\n"
        '```python {caption="a.py" .illustrative}\nraise SystemExit\n```\n\n'
        "~~~python\ny = x + 1\n~~~\n\n````python\n```\nnested\n```\n````\n"
    )
    fences = python_fences(text)
    assert [(line, code) for line, code in fences][:2] == [(4, "x = 1\n"), (16, "y = x + 1\n")]
    assert fences[2][1] == "```\nnested\n```\n"


def test_a_page_shares_one_namespace_and_reports_the_failing_line(tmp_path):
    page = tmp_path / "p.md"
    page.write_text("```python\nx = 1\n```\n\n```python\nassert x == 2\n```\n")
    with pytest.raises(AssertionError, match=r"p\.md:6"):
        run_page(page)


PAGES = sorted(p for p in SITE.rglob("*.md") if python_fences(p.read_text()))


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(SITE)))
def test_site_examples_run(page, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run_page(page)


def test_an_illustrative_fence_is_compiled_and_runs_only_its_fabricgym_imports(tmp_path):
    page = tmp_path / "p.md"
    page.write_text(
        "```python {.illustrative}\nfrom fabricgym import fabric\nimport my_plugin\nraise SystemExit\n```\n"
    )
    run_page(page)
    page.write_text("```python {.illustrative}\nfrom fabricgym.fabric import NoSuchName\n```\n")
    with pytest.raises(AssertionError, match=r"p\.md:2: .*ImportError"):
        run_page(page)
    page.write_text("```python {.illustrative}\nx = (\n```\n")
    with pytest.raises(AssertionError, match=r"p\.md:2: .*SyntaxError"):
        run_page(page)


def test_a_docstring_example_fenced_after_prose_runs_its_python_fences_only():
    example = "A plugin's runner:\n\n```python\nx = 1\n```\n\nregistered as:\n\n```toml\n[a]\n```\n"
    assert is_fenced(example)
    run_example("pkg.obj", example)
    with pytest.raises(AssertionError, match=r"pkg\.obj:1: .*NameError"):
        run_example("pkg.obj", "undefined_name\n")


EXAMPLES = docstring_examples(collect_api())


@pytest.mark.parametrize(("where", "example"), EXAMPLES, ids=[w for w, _ in EXAMPLES])
def test_docstring_examples_run(where, example, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run_example(where, example)
