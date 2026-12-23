"""tests/_skip_gate.py: with FABRICGYM_TEST_FORBID_SKIPS=1 a skip off the allow-list fails the session."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests._skip_gate import ALLOWED, ENV

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]

# Node id tests/unit/test_bin_wrapper.py::test_allowed is on the allow-list with "needs zsh".
_ALLOWED_FILE = "tests/unit/test_bin_wrapper.py"
_TESTS = """
import pytest

def test_runs():
    pass

def test_allowed():
    pytest.skip("needs zsh")
"""


def _run(tree: Path, extra: str, forbid: bool) -> subprocess.CompletedProcess[str]:
    path = tree / _ALLOWED_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_TESTS + extra)
    (tree / "pytest.ini").write_text("[pytest]\n")
    env = {k: v for k, v in os.environ.items() if k not in {"FORCE_COLOR", ENV}}
    env["PYTHONPATH"] = str(ROOT)
    if forbid:
        env[ENV] = "1"
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests._skip_gate", "-p", "no:cacheprovider"]
        + ["-p", "no:tach", "-p", "no:cov", "-rs", _ALLOWED_FILE],
        cwd=tree,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


_FORBIDDEN = """
def test_forbidden():
    pytest.skip("the sql extra is missing")
"""


def test_an_unlisted_skip_fails_the_session_when_forbidden(tmp_path: Path) -> None:
    result = _run(tmp_path, _FORBIDDEN, forbid=True)
    out = result.stdout + result.stderr
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, out
    assert "1 skip(s) not allowed" in out, out
    assert f"{_ALLOWED_FILE}::test_forbidden: the sql extra is missing" in out, out
    assert "test_allowed: needs zsh" not in out.split("not allowed")[1], out


def test_an_allowed_skip_passes_when_forbidden(tmp_path: Path) -> None:
    result = _run(tmp_path, "", forbid=True)
    out = result.stdout + result.stderr
    assert result.returncode == pytest.ExitCode.OK, out
    assert "1 skipped" in out, out


def test_skips_are_ignored_without_the_variable(tmp_path: Path) -> None:
    result = _run(tmp_path, _FORBIDDEN, forbid=False)
    out = result.stdout + result.stderr
    assert result.returncode == pytest.ExitCode.OK, out
    assert "2 skipped" in out and "not allowed" not in out, out


def test_a_failing_session_keeps_its_exit_status(tmp_path: Path) -> None:
    result = _run(tmp_path, _FORBIDDEN + "\ndef test_fails():\n    assert False\n", forbid=True)
    out = result.stdout + result.stderr
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, out
    assert "1 skip(s) not allowed" in out, out


def test_every_allow_list_entry_says_why() -> None:
    assert all(a.why and a.reason and "::" in a.nodeid for a in ALLOWED)
