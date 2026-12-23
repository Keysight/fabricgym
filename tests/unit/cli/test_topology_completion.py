"""The topology-path completer lists the installation's fabric files."""

from pathlib import Path

import pytest

from fabricgym._cli.run import _complete_topology
from fabricgym._config.installation.api import current

pytestmark = pytest.mark.unit


def test_completer_lists_workspace_fabric_files_not_containerlab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "containerlab").mkdir()
    (tmp_path / "containerlab" / "sidecar.yaml").write_text("x: 1\n")
    fabric = current().workspace / "fabric"
    for kind in ("specs", "bound", "deployed", "profiles"):
        (fabric / kind).mkdir(exist_ok=True)
    mine = [
        fabric / "specs" / "s1.yaml",
        fabric / "bound" / "b1.yaml",
        fabric / "deployed" / "d1.yaml",
    ]
    for f in mine:
        f.write_text("name: x\n")
    (fabric / "profiles" / "p1.yaml").write_text("name: x\n")

    found = _complete_topology(None, None, "")

    assert {str(f) for f in mine} <= set(found)
    assert not any("sidecar" in c or "profiles" in c for c in found)
    assert _complete_topology(None, None, str(fabric / "specs")) == [str(mine[0])]


@pytest.mark.no_installation
def test_completer_returns_nothing_without_an_installation() -> None:
    assert _complete_topology(None, None, "") == []
