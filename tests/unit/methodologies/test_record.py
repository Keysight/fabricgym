from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel

from fabricgym._methodologies.record import (
    RecordError,
    build_record,
    freeze,
    load_record,
    write_record,
)
from fabricgym._methodologies.registry import MethodologyRegistry
from fabricgym._utils.paths import absolutize_paths
from tests.unit.methodologies.conftest import make_methodology


class Inner(BaseModel, extra="forbid"):
    c: int = 2


class Params(BaseModel, extra="forbid"):
    a: int = 1
    b: Inner = Inner()
    cfg: Path | None = None
    more: list[Path] = []
    levels: dict | list | None = None
    opt: Inner | None = None


@pytest.fixture
def registry():
    r = MethodologyRegistry()
    r.register(make_methodology(params=Params))
    return r


def _build(registry, tmp_path, **kw):
    kw.setdefault("name", "e1")
    kw.setdefault("target", "clos@lab")
    return build_record("test.sweep", root=tmp_path / "res", cwd=tmp_path, registry=registry, **kw)


def test_param_flags_override_file_override_defaults(registry, tmp_path):
    pf = tmp_path / "p.yaml"
    pf.write_text("b: {c: 3}\n")
    loaded = _build(registry, tmp_path, params_file=pf, param_flags=["a=5"])
    assert loaded.record.params["a"] == 5 and isinstance(loaded.record.params["a"], int)
    assert loaded.record.params["b"] == {"c": 3}
    assert loaded.params.a == 5


def test_flag_values_are_typed_yaml(registry, tmp_path):
    loaded = _build(registry, tmp_path, param_flags=["levels=[1, 2]"])
    assert loaded.record.params["levels"] == [1, 2]


def test_errors_name_the_dotted_path(registry, tmp_path):
    with pytest.raises(RecordError, match=r"params\.b\.c"):
        _build(registry, tmp_path, param_flags=["b.c=x"])


def test_flag_into_an_optional_model_left_at_none_builds_it(registry, tmp_path):
    loaded = _build(registry, tmp_path, param_flags=["opt.c=7"])
    assert loaded.record.params["opt"] == {"c": 7}
    assert loaded.params.opt == Inner(c=7)


def test_flag_through_a_scalar_is_still_refused(registry, tmp_path):
    with pytest.raises(RecordError, match=r"'a' is not a mapping"):
        _build(registry, tmp_path, param_flags=["a.c=1"])


def test_unknown_param_is_an_error(registry, tmp_path):
    with pytest.raises(RecordError, match=r"params\.zz"):
        _build(registry, tmp_path, param_flags=["zz=1"])


def test_flag_without_equals_is_an_error(registry, tmp_path):
    with pytest.raises(RecordError, match="key=value"):
        _build(registry, tmp_path, param_flags=["a"])


def test_existing_name_is_refused(registry, tmp_path):
    write_record(_build(registry, tmp_path))
    with pytest.raises(RecordError, match="e1"):
        _build(registry, tmp_path)


def test_a_directory_left_with_an_old_event_log_is_refused(registry, tmp_path):
    loaded = write_record(_build(registry, tmp_path))
    (loaded.directory / "experiment.yaml").unlink()
    (loaded.directory / "experiment.jsonl").write_text('{"event": "start"}\n')
    with pytest.raises(RecordError, match="pick a new name or remove the directory"):
        _build(registry, tmp_path)


def test_relative_paths_stored_absolute(registry, tmp_path):
    loaded = _build(registry, tmp_path, param_flags=["cfg=cfg.yaml", "more=[a.yaml, /abs/b.yaml]"])
    assert loaded.record.params["cfg"] == str(tmp_path / "cfg.yaml")
    assert loaded.record.params["more"] == [str(tmp_path / "a.yaml"), "/abs/b.yaml"]


def test_existing_relative_target_file_stored_absolute(registry, tmp_path):
    (tmp_path / "t.yaml").write_text("x")
    assert _build(registry, tmp_path, target="t.yaml").record.target == str(tmp_path / "t.yaml")
    assert _build(registry, tmp_path, target="clos@lab").record.target == "clos@lab"


def test_absolutize_paths_nested():
    class N(BaseModel):
        p: Path
        t: tuple[Path, ...] = ()

    class Outer(BaseModel):
        n: N

    out = absolutize_paths(Outer(n=N(p=Path("x"), t=(Path("y"),))), Path("/base"))
    assert out.n.p == Path("/base/x") and out.n.t == (Path("/base/y"),)


@pytest.mark.parametrize("name", ["a b", "a,b", "a=b", "42", "true", "a/b", ".", ".."])
def test_name_rules(registry, tmp_path, name):
    with pytest.raises(RecordError):
        _build(registry, tmp_path, name=name)


def test_run_args_refuse_tags(registry, tmp_path):
    with pytest.raises(RecordError, match="run_args"):
        _build(registry, tmp_path, run_args=["--tags", "a=b"])


def test_write_then_load_round_trips_in_design_key_order(registry, tmp_path):
    written = write_record(_build(registry, tmp_path, run_args=["--fresh-telemetry"]))
    path = tmp_path / "res" / "experiments" / "e1" / "experiment.yaml"
    assert written.directory == path.parent
    assert list(yaml.safe_load(path.read_text())) == [
        "methodology", "experiment", "target", "run_args", "created", "params",
    ]  # fmt: skip
    again = load_record(tmp_path / "res", "e1", registry=registry)
    assert again.text == path.read_text() == written.text
    assert again.sha256 == written.sha256 and again.name == "e1"
    assert again.record.run_args == ["--fresh-telemetry"]


def test_load_missing_record(registry, tmp_path):
    with pytest.raises(RecordError, match="no experiment 'nope'.*experiment create"):
        load_record(tmp_path, "nope", registry=registry)


def test_freeze_keeps_requested(registry, tmp_path):
    loaded = write_record(
        _build(registry, tmp_path, param_flags=["levels={percent_of_range: [0, 100]}"])
    )
    resolved = Params(levels=[200, 400])  # type: ignore[arg-type]
    frozen = freeze(loaded, resolved)
    assert frozen.record.params["levels"] == [200, 400]
    assert frozen.record.requested == {
        **loaded.record.params,
    }
    assert frozen.sha256 != loaded.sha256
    assert load_record(tmp_path / "res", "e1", registry=registry).text == frozen.text


def test_freeze_to_equal_params_leaves_requested_absent(registry, tmp_path):
    loaded = write_record(_build(registry, tmp_path))
    frozen = freeze(loaded, loaded.params)
    assert frozen.record.requested is None
    assert "requested" not in frozen.text


class _Loose(BaseModel):  # no extra="forbid": pydantic would drop unknown keys
    x: int = 1


class _LooseOuter(BaseModel):
    inner: _Loose = _Loose()
    items: list[_Loose] = []
    by_name: dict[str, _Loose] = {}
    maybe: _Loose | None = None


@pytest.fixture
def loose_registry():
    r = MethodologyRegistry()
    r.register(make_methodology(params=_LooseOuter))
    return r


def test_unknown_param_is_an_error_without_forbid(loose_registry, tmp_path):
    with pytest.raises(RecordError, match=r"params\.zz"):
        _build(loose_registry, tmp_path, param_flags=["zz=1"])


@pytest.mark.parametrize(
    "flag, path",
    [
        ("inner.zz=1", "params.inner.zz"),
        ("items=[{zz: 1}]", "params.items.0.zz"),
        ("by_name={a: {zz: 1}}", "params.by_name.a.zz"),
        ("maybe={zz: 1}", "params.maybe.zz"),
    ],
)
def test_unknown_nested_param_is_an_error(loose_registry, tmp_path, flag, path):
    with pytest.raises(RecordError, match=path.replace(".", r"\.")):
        _build(loose_registry, tmp_path, param_flags=[flag])


def test_unknown_param_in_a_written_record_is_an_error_on_load(loose_registry, tmp_path):
    loaded = write_record(_build(loose_registry, tmp_path))
    path = loaded.directory / "experiment.yaml"
    path.write_text(path.read_text() + "")
    path.write_text(path.read_text().replace("params:", "params:\n  zz: 1", 1))
    with pytest.raises(RecordError, match=r"params\.zz"):
        load_record(tmp_path / "res", "e1", registry=loose_registry)


def test_freeze_keeps_the_record_key_order(registry, tmp_path):
    loaded = write_record(_build(registry, tmp_path, param_flags=["levels=[1]"]))
    frozen = freeze(loaded, Params(levels=[2]))  # type: ignore[arg-type]
    data = yaml.safe_load(frozen.text)
    assert list(data) == [
        "methodology", "experiment", "target", "run_args", "created", "params", "requested",
    ]  # fmt: skip
    # the params keep the model's field order, frozen and requested alike
    assert list(data["params"]) == list(Params.model_fields)
    assert list(data["requested"]) == list(Params.model_fields)


def _written(registry, tmp_path):
    loaded = write_record(_build(registry, tmp_path))
    return loaded.directory / "experiment.yaml"


def test_load_a_record_that_is_not_yaml(registry, tmp_path):
    path = _written(registry, tmp_path)
    path.write_text("methodology: [unclosed\n")
    with pytest.raises(RecordError, match=r"experiment\.yaml: not YAML"):
        load_record(tmp_path / "res", "e1", registry=registry)


def test_load_a_record_missing_a_field(registry, tmp_path):
    path = _written(registry, tmp_path)
    data = yaml.safe_load(path.read_text())
    del data["target"]
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(RecordError, match=r"experiment\.yaml: .*target"):
        load_record(tmp_path / "res", "e1", registry=registry)


def test_load_a_record_with_an_invalid_param(registry, tmp_path):
    path = _written(registry, tmp_path)
    path.write_text(path.read_text().replace("a: 1", "a: notanint", 1))
    with pytest.raises(RecordError, match=r"e1: .*params\.a"):
        load_record(tmp_path / "res", "e1", registry=registry)


def test_load_a_record_whose_name_is_not_its_directory(registry, tmp_path):
    path = _written(registry, tmp_path)
    path.write_text(path.read_text().replace("experiment: e1", "experiment: e2", 1))
    with pytest.raises(RecordError, match=r"experiment is 'e2', not 'e1'"):
        load_record(tmp_path / "res", "e1", registry=registry)


def test_load_a_record_of_an_unknown_methodology(registry, tmp_path):
    _written(registry, tmp_path)
    with pytest.raises(RecordError, match=r"experiment\.yaml: methodology: "):
        load_record(tmp_path / "res", "e1", registry=MethodologyRegistry())


def _record_schema_errors(registry, text: str) -> list[str]:
    import jsonschema

    from fabricgym._methodologies.record import record_schema

    schema = record_schema(registry.get("test.sweep"))
    validator = jsonschema.Draft202012Validator(schema)
    return [e.message for e in validator.iter_errors(yaml.safe_load(text))]


def test_record_schema_accepts_the_record_create_writes(registry, tmp_path):
    written = write_record(_build(registry, tmp_path, param_flags=["a=3", "b.c=4"]))
    assert _record_schema_errors(registry, written.text) == []


def test_record_schema_checks_params_against_the_methodology(registry, tmp_path):
    text = write_record(_build(registry, tmp_path)).text
    bad = text.replace("a: 1", "a: one")
    assert bad != text
    assert any("'one'" in e for e in _record_schema_errors(registry, bad))
    unknown = text.replace("a: 1", "a: 1\n  zz: 2")
    assert any("zz" in e for e in _record_schema_errors(registry, unknown))


def test_record_schema_refuses_an_unknown_top_level_key(registry, tmp_path):
    text = write_record(_build(registry, tmp_path)).text + "extra: 1\n"
    assert any("extra" in e for e in _record_schema_errors(registry, text))
