"""Without a terminal the host-config prompt must fail, never read stdin."""

from __future__ import annotations

import builtins
from pathlib import Path

import pytest

from fabricgym._config.settings import ConfigError, ConfigValidator, FabricGymSettings
from fabricgym._infrastructure.fabric.nic_host_deployer import NicHostDeployer


def _no_input(*_a: object, **_k: object) -> str:
    raise AssertionError("input() called without a terminal")


@pytest.fixture
def no_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FABRICGYM_INTERACTIVE", raising=False)
    monkeypatch.setattr(builtins, "input", _no_input)
    monkeypatch.setattr(
        "fabricgym._config.settings.ConfigValidator._is_interactive", lambda self: False
    )


def test_nic_host_non_interactive_without_user_raises(
    no_terminal: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    validator = ConfigValidator(FabricGymSettings(), tmp_path)
    monkeypatch.setattr(
        "fabricgym._infrastructure.fabric.nic_host_deployer.get_validator", lambda: validator
    )
    with pytest.raises(
        ConfigError, match="no SSH user for h1: set it in config/fabricgym.local.yaml"
    ):
        NicHostDeployer(ssh_host="h1")._resolve_ssh_target()


def test_nic_host_honours_user_at_host(
    no_terminal: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    validator = ConfigValidator(FabricGymSettings(), tmp_path)
    monkeypatch.setattr(
        "fabricgym._infrastructure.fabric.nic_host_deployer.get_validator", lambda: validator
    )
    assert NicHostDeployer(ssh_host="u@h1")._resolve_ssh_target() == "u@h1"


def test_piped_stdout_with_terminal_stdin_is_interactive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`deploy ... | tee log` at a terminal: stdin is a tty, stdout is not."""
    import sys

    class _Tty:
        def isatty(self) -> bool:
            return True

    class _Pipe:
        def isatty(self) -> bool:
            return False

    monkeypatch.delenv("FABRICGYM_INTERACTIVE", raising=False)
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Pipe())
    assert ConfigValidator(FabricGymSettings(), tmp_path)._is_interactive() is True
