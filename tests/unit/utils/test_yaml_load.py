"""safe_load: yaml.safe_load, parsed by libyaml when PyYAML has it.

A deployed topology can be over a megabyte; PyYAML's own parser takes most of a
second on one, libyaml about a tenth of that. Studio parses every deployed file
on each Labs-list load.
"""

from pathlib import Path

import pytest
import yaml

from fabricgym._utils import yaml_load
from fabricgym._utils.yaml_load import safe_load

pytestmark = pytest.mark.unit

DOC = """\
name: lab
count: 3
ratio: 1.5
on: yes
when: 2026-11-16
empty:
nodes:
  - {id: a, ports: [1, 2]}
  - id: b
    note: "quoted: text"
anchor: &x {k: v}
alias: *x
"""


@pytest.mark.skipif(not yaml.__with_libyaml__, reason="PyYAML built without libyaml")
def test_libyaml_parses_when_pyyaml_has_it():
    assert yaml_load.LOADER is yaml.CSafeLoader


def test_without_libyaml_it_is_pyyamls_safe_loader(monkeypatch):
    monkeypatch.delattr(yaml, "CSafeLoader")
    assert yaml_load._loader() is yaml.SafeLoader


def test_reads_as_yaml_safe_load_does():
    # YAML 1.1 as PyYAML reads it: `yes` is True, a bare date is a date.
    assert safe_load(DOC) == yaml.safe_load(DOC)


def test_takes_a_stream_too(tmp_path: Path):
    path = tmp_path / "doc.yaml"
    path.write_text(DOC)
    with path.open() as f:
        assert safe_load(f) == yaml.safe_load(DOC)


def test_refuses_python_objects():
    with pytest.raises(yaml.YAMLError):
        safe_load("!!python/object/apply:os.system ['true']")


def test_a_broken_file_is_a_yaml_error():
    with pytest.raises(yaml.YAMLError):
        safe_load("a: [unclosed\n")


@pytest.mark.parametrize(
    "module",
    ["fabricgym._domain.fabric.deployed", "fabricgym._domain.fabric.bound"],
)
def test_the_large_file_loaders_parse_with_it(module: str, monkeypatch, tmp_path: Path):
    """A deployed or bound topology is the size that makes the parser matter."""
    import importlib

    mod = importlib.import_module(module)
    model = mod.DeployedTopology if module.endswith("deployed") else mod.BoundTopology
    seen: list[str] = []

    def spy(text):
        seen.append(text)
        raise yaml.YAMLError("spied")

    monkeypatch.setattr(mod, "safe_load", spy)
    path = tmp_path / "t.yaml"
    path.write_text("name: x\n")
    with pytest.raises(yaml.YAMLError, match="spied"):
        model.load_yaml(path)
    assert seen == ["name: x\n"]
