"""The generated JSON schemas for the config/ files a viewer edits."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import jsonschema
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCHEMAS = REPO_ROOT / "config" / "schemas"


def _load(name: str) -> dict:
    data: dict = json.loads((SCHEMAS / name).read_text())
    return data


def _generator():
    spec = importlib.util.spec_from_file_location(
        "generate_schemas", REPO_ROOT / "scripts" / "generate_schemas.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_labs_schema_accepts_and_refuses() -> None:
    schema = _load("labs.json")
    jsonschema.validate({"lab_dirs": ["~/a", "../b"]}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"write_path": "x"}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"lab_dirs": "not-a-list"}, schema)


def test_shipped_settings_validate_against_their_schema() -> None:
    schema = _load("fabricgym.json")
    jsonschema.validate(yaml.safe_load((REPO_ROOT / "config/fabricgym.yaml").read_text()), schema)


def test_shipped_port_forward_validates_against_its_schema() -> None:
    schema = _load("port_forward.json")
    jsonschema.validate(
        yaml.safe_load((REPO_ROOT / "config/port_forward.yaml").read_text()), schema
    )


def test_settings_schema_refuses_unknown_key() -> None:
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"no_such_setting": 1}, _load("fabricgym.json"))


def test_config_schemas_map_every_editable_file_to_an_existing_schema() -> None:
    mapping = _generator().CONFIG_SCHEMAS
    assert mapping == {
        "config/fabricgym.yaml": "config/schemas/fabricgym.json",
        "config/fabricgym.local.yaml": "config/schemas/fabricgym.json",
        "config/port_forward.yaml": "config/schemas/port_forward.json",
        "config/port_forward.local.yaml": "config/schemas/port_forward.json",
        "config/labs.yaml": "config/schemas/labs.json",
    }
    for schema_path in mapping.values():
        assert (REPO_ROOT / schema_path).is_file()


def _schema_for(config_path: str) -> dict:
    schema: dict = json.loads((REPO_ROOT / _generator().CONFIG_SCHEMAS[config_path]).read_text())
    return schema


def _shipped_documents() -> list[str]:
    paths = ["config/fabricgym.yaml", "config/port_forward.yaml"]
    for example in sorted((REPO_ROOT / "config").glob("*.example")):
        target = f"config/{example.name.removesuffix('.example')}"
        if target in _generator().CONFIG_SCHEMAS:
            paths.append(f"config/{example.name}")
    return paths


@pytest.mark.parametrize("shipped", _shipped_documents())
def test_every_shipped_config_document_validates(shipped: str) -> None:
    target = shipped.removesuffix(".example")
    document = yaml.safe_load((REPO_ROOT / shipped).read_text())
    jsonschema.validate(document, _schema_for(target))


def test_shipped_documents_include_the_comment_only_examples() -> None:
    shipped = _shipped_documents()
    assert "config/labs.yaml.example" in shipped
    assert "config/fabricgym.local.yaml.example" in shipped


@pytest.mark.parametrize("name", ["labs.json", "fabricgym.json", "port_forward.json"])
def test_empty_document_validates(name: str) -> None:
    # An empty or comment-only YAML file parses to None; every loader treats it as defaults.
    assert yaml.safe_load("# only a comment\n") is None
    jsonschema.validate(None, _load(name))


def test_labs_schema_refuses_blank_entries() -> None:
    schema = _load("labs.json")
    for blank in ("", "  "):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({"lab_dirs": [blank]}, schema)


def test_generate_is_repeatable_and_leaves_labs_schema_alone(tmp_path, monkeypatch, capsys) -> None:
    import copy

    gen = _generator()
    before = copy.deepcopy(gen.LABS_SCHEMA)
    out = {
        "SCHEMAS_DIR": tmp_path / "fabric",
        "CONFIG_SCHEMAS_DIR": tmp_path / "config",
        "DESCRIPTION_FILE": tmp_path / "description.json",
    }
    for name, value in out.items():
        monkeypatch.setattr(gen, name, value, raising=False)

    def snapshot() -> dict[str, str]:
        return {str(p.relative_to(tmp_path)): p.read_text() for p in tmp_path.rglob("*.json")}

    gen.generate()
    first = snapshot()
    gen.generate()
    capsys.readouterr()
    assert snapshot() == first
    assert gen.LABS_SCHEMA == before
    assert "config/labs.json" in first


def test_the_schema_lists_agree() -> None:
    _generator().check_schema_lists_agree()


def test_a_schema_file_with_no_model_stops_the_generator(monkeypatch) -> None:
    gen = _generator()
    dropped = next(iter(gen._MODEL_MAP))
    monkeypatch.delitem(gen._MODEL_MAP, dropped)
    with pytest.raises(SystemExit, match=dropped):
        gen.check_schema_lists_agree()
