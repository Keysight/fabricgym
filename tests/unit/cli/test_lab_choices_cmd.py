"""`fabricgym lab choices`."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from fabricgym._cli._installation_description import CHOICE_SOURCES, file_choice_kinds
from fabricgym._cli.lab import lab_app
from tests.fabric_paths_helpers import pin, pinned_paths

pytestmark = pytest.mark.unit
runner = CliRunner()


@pytest.fixture
def lab_root(monkeypatch, tmp_path):
    library = tmp_path / "ws" / "fabric"
    (library / "platforms").mkdir(parents=True)
    (library / "platforms" / "containerlab.yaml").write_text("{}")
    root = tmp_path / "lab1"
    (root / "fabric").mkdir(parents=True)
    pin(monkeypatch, pinned_paths(library, root / "fabric"))
    monkeypatch.setattr("fabricgym._application.lab_choices._shipped_paths", lambda ws: set())
    return root


def test_json_names_every_source_the_description_names(lab_root):
    result = runner.invoke(lab_app, ["choices", "--lab-dir", str(lab_root), "--json"])
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["format"] == 1
    fixed = CHOICE_SOURCES - {"entries:credentials"}
    assert set(doc["sources"]) == fixed | {f"files:{k}" for k in file_choice_kinds()}
    assert "credentials" in doc["entries"]


def test_table_output_lists_sources(lab_root):
    result = runner.invoke(lab_app, ["choices", "--lab-dir", str(lab_root)])
    assert result.exit_code == 0, result.output
    assert "platforms" in result.output and "containerlab" in result.output
