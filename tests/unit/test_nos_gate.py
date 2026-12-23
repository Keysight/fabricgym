"""The NOS-name gate (`tools/nos_gate.py`, spec §9): core code names no NOS.

It flags a NOS name in a code literal or identifier under ``fabricgym/``,
outside the NOS packages, and passes one in a comment, a docstring or a
documentation string (``description=``, ``help=``).
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import textwrap
from pathlib import Path
from types import ModuleType

import pytest

_REPO = Path(__file__).resolve().parents[2]
_GATE = _REPO / "tools" / "nos_gate.py"


def _load_gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("nos_gate", _GATE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["nos_gate"] = module
    spec.loader.exec_module(module)
    return module


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_GATE), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, body in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body))
    return tmp_path


@pytest.mark.unit
class TestFlags:
    def test_string_literal_fails_naming_the_line(self, tmp_path: Path) -> None:
        root = _tree(tmp_path, {"fabricgym/core.py": 'import os\nx = "sonic"\n'})
        result = _run(root)
        assert result.returncode == 1
        assert "fabricgym/core.py:2" in result.stdout

    @pytest.mark.parametrize(
        "body",
        [
            'name = "x"\nmsg = f"{name} on SONiC only"\n',  # f-string literal part
            "sonic = 1\n",  # identifier
            "def f(nxos):\n    return nxos\n",  # argument name
            'KINDS = {"ceos": 1}\n',
            'IMAGE = "docker-sonic-vs"\n',  # hyphenated tokens still name it
            "from fabricgym import sonic\n",  # import of a NOS package
            "import fabricgym.sonic.driver\n",
            'kind = "srlinux"\n',
            'kind = "EOS"\n',  # case-insensitive
            # `_` separates as `-` and `.` do.
            "x = sonic_state\n",
            "SONIC_COUNTERS_DB_INTERVAL_S = 5\n",
            "def _build_subscribe_config_sonic():\n    pass\n",
            'KINDS = {"nokia_srlinux": 1}\n',
            'image = "arista_ceos"\n',
            'name = "my_nxos_driver"\n',
            'data = b"sonic"\n',  # bytes literal
        ],
    )
    def test_code_naming_a_nos_fails(self, tmp_path: Path, body: str) -> None:
        root = _tree(tmp_path, {"fabricgym/core.py": body})
        result = _run(root)
        assert result.returncode == 1, result.stdout
        assert "fabricgym/core.py:" in result.stdout


@pytest.mark.unit
class TestPasses:
    @pytest.mark.parametrize(
        "body",
        [
            '"""Module docstring naming SONiC."""\n',
            'def f():\n    """SONiC and EOS."""\n',
            'class C:\n    """NX-OS: nxos."""\n',
            "x = 1  # sonic, in a comment\n",
            'class M:\n    a: int = 1\n    """Attribute docstring: sonic."""\n',
            'from pydantic import Field\nx = Field(description="A sonic kind.")\n',
            'import typer\nopt = typer.Option(None, help="On SONiC, ...")\n',
            # A NOS name run into letters or digits is not a NOS name.
            'x = "videos reason SONiCDriver ceos2 eosx nxos9k"\n',
            "x = SONiCDriver\n",
            "videos = ceos2 = 1\n",
            'data = b"videos"\n',
        ],
    )
    def test_documentation_and_lookalikes_pass(self, tmp_path: Path, body: str) -> None:
        root = _tree(tmp_path, {"fabricgym/core.py": body})
        result = _run(root)
        assert result.returncode == 0, result.stdout

    def test_nos_packages_are_exempt(self, tmp_path: Path) -> None:
        root = _tree(
            tmp_path,
            {
                "fabricgym/sonic/driver.py": 'KIND = "sonic"\n',
                "fabricgym/nxos/__init__.py": 'KIND = "nxos"\n',
            },
        )
        assert _run(root).returncode == 0

    def test_files_outside_fabricgym_are_not_scanned(self, tmp_path: Path) -> None:
        root = _tree(tmp_path, {"tests/test_x.py": 'KIND = "sonic"\n', "fabricgym/a.py": ""})
        assert _run(root).returncode == 0


@pytest.mark.unit
class TestAllowList:
    def test_allow_listed_scope_passes_and_others_in_the_file_fail(self) -> None:
        gate = _load_gate()
        source = textwrap.dedent(
            """\
            TABLE = {"sonic": 1}
            def other():
                return "sonic"
            """
        )
        findings = gate.scan_source(source, "fabricgym/x.py")
        allowed = {("fabricgym/x.py", "TABLE"): "phase 4: test"}
        flagged, stale = gate.apply_allow_list(findings, allowed)
        assert [(f.line, f.scope) for f in flagged] == [(3, "other")]
        assert stale == []

    def test_scope_is_the_enclosing_definition(self) -> None:
        gate = _load_gate()
        source = textwrap.dedent(
            """\
            class Builder:
                KINDS = ("eos",)
                def build(self):
                    def inner():
                        return "eos"
                    return inner
            """
        )
        scopes = [f.scope for f in gate.scan_source(source, "fabricgym/x.py")]
        assert scopes == ["Builder.KINDS", "Builder.build.inner"]

    def test_whole_file_entry(self) -> None:
        gate = _load_gate()
        findings = gate.scan_source('A = "nxos"\nB = "nxos"\n', "fabricgym/n.py")
        flagged, stale = gate.apply_allow_list(findings, {("fabricgym/n.py", "*"): "phase 5"})
        assert flagged == [] and stale == []

    def test_entry_that_matches_nothing_is_stale(self) -> None:
        gate = _load_gate()
        findings = gate.scan_source('A = "x"\n', "fabricgym/x.py")
        allowed = {("fabricgym/x.py", "TABLE"): "phase 4: gone"}
        flagged, stale = gate.apply_allow_list(findings, allowed)
        assert flagged == []
        assert stale == [("fabricgym/x.py", "TABLE")]

    def test_every_entry_carries_a_reason(self) -> None:
        gate = _load_gate()
        assert gate.ALLOWED
        for key, reason in gate.ALLOWED.items():
            assert reason.strip(), key


@pytest.mark.unit
def test_core_passes_the_gate() -> None:
    """`just check` runs the same command; a failure names each site."""
    result = _run(_REPO)
    assert result.returncode == 0, result.stdout + result.stderr
