import pytest
from fabricgym_docs.collect_api import collect_api, ns_dir


@pytest.fixture(scope="module")
def api():
    return collect_api()


def by_page(api):
    return {o.page: o for o in api.objects}


def by_qual(api):
    out = {}
    for o in api.objects:
        for q in (o.qualname, *o.aliases):
            out[q] = o
    return out


def test_every_namespace_and_export_is_collected(api):
    import importlib

    from fabricgym._api_meta import NAMESPACES

    assert {n.name for n in api.namespaces} == set(NAMESPACES)
    q = by_qual(api)
    for ns in NAMESPACES:
        mod = importlib.import_module(ns)
        for name in mod.__all__:
            namespace = next(n for n in api.namespaces if n.name == ns)
            assert f"{ns}.{name}" in q or name in namespace.submodules, f"{ns}.{name} is missing"
    assert api.errors == []


def test_experiment_is_a_dataclass_with_its_fields(api):
    exp = by_qual(api)["fabricgym.methodologies.Methodology"]
    assert exp.kind == "dataclass"
    assert exp.page == "reference/methodologies/Methodology.md"
    names = [m.name for m in exp.fields]
    assert names[:3] == ["id", "title", "params"] and "run_key" in names
    report = next(m for m in exp.fields if m.name == "report")
    assert report.default == "None"
    assert next(m for m in exp.fields if m.name == "id").default is None  # required


def test_dataclass_without_docstring_has_none(api):
    # The runtime __doc__ of a docstring-less dataclass is its generated
    # signature; that must never pass for documentation.
    exp = by_qual(api)["fabricgym.methodologies.Methodology"]
    assert not exp.doc.summary.startswith("Methodology(")


def test_shared_home_gets_one_page(api):
    cdf = by_qual(api)["fabricgym.reporting.CdfSpec"]
    assert cdf is by_qual(api)["fabricgym.workloads.CdfSpec"]
    assert (
        cdf.shared_home == "chart-specs"
        and cdf.page == "reference/reporting/chart-specs/CdfSpec.md"
    )
    assert set(cdf.homes) == {"fabricgym.reporting", "fabricgym.workloads"}


def test_undeclared_dual_export_is_an_error():
    api = collect_api(shared_homes=())
    assert any("CdfSpec" in e and "shared home" in e for e in api.errors)


def test_same_name_different_objects_stay_apart(api):
    q = by_qual(api)
    assert q["fabricgym.workloads.register"] is not q["fabricgym.fabric.templates.register"]


def test_case_colliding_names_get_distinct_pages(api):
    q = by_qual(api)
    pages = {q["fabricgym.reporting.column"].page, q["fabricgym.reporting.Column"].page}
    assert len({p.lower() for p in pages}) == 2


def test_submodule_export_points_at_its_namespace(api):
    fabric = next(n for n in api.namespaces if n.name == "fabricgym.fabric")
    assert fabric.submodules == {"templates": "fabricgym.fabric.templates"}
    assert ns_dir("fabricgym.fabric.templates") == "fabric/templates"


def test_a_field_documented_twice_is_an_error(module_dir):
    from fabricgym_docs.collect_api import _model_fields
    from griffe import GriffeLoader

    (module_dir / "throwaway_m.py").write_text(
        "from pydantic import BaseModel, Field\n"
        "class M(BaseModel):\n"
        "    x: int = Field(0, description='From Field.')\n"
        "    '''From the docstring.'''\n"
    )
    import throwaway_m

    g = GriffeLoader(docstring_parser="google").load("throwaway_m")["M"]
    errors: list[str] = []
    _model_fields(throwaway_m.M, g, errors, "throwaway_m.M")
    assert errors and "documented twice" in errors[0]


def test_kinds(api):
    q = by_qual(api)
    assert q["fabricgym.methodologies.load_methodology"].kind == "function"
    assert q["fabricgym.methodologies.MethodologyError"].kind == "exception"
    assert q["fabricgym.workloads.WorkloadRunner"].kind in ("protocol", "class")
    assert q["fabricgym.methodologies.METHODOLOGY_TAG"].kind == "constant"
    assert q["fabricgym.reporting.ChartSpec"].kind == "type alias"


def test_sources_are_package_relative_and_cwd_independent(api, monkeypatch, tmp_path):
    sources = {o.qualname: o.source for o in api.objects}
    assert all(s.startswith("fabricgym/") and not s.startswith("/") for s in sources.values())
    monkeypatch.chdir(tmp_path)
    assert {o.qualname: o.source for o in collect_api().objects} == sources


def test_defaults_and_signatures_carry_no_memory_address(api):
    for o in api.objects:
        assert "0x" not in o.signature, o.qualname
        for m in (*o.fields, *o.methods, *o.params):
            assert m.default is None or "0x" not in m.default, f"{o.qualname}.{m.name}"
            assert "0x" not in m.signature, f"{o.qualname}.{m.name}"
    exp = by_qual(api)["fabricgym.methodologies.Methodology"]
    assert next(m for m in exp.fields if m.name == "requires").default == "no_requirements"
