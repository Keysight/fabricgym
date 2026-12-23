"""stdin_is_terminal treats anything but an open terminal as no terminal."""

from __future__ import annotations

import io
import sys

import pytest

from fabricgym._utils.tty import stdin_is_terminal


def test_stdin_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", None)
    assert stdin_is_terminal() is False


def test_closed_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stdin", closed)
    assert stdin_is_terminal() is False


def test_isatty_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def isatty(self) -> bool:
            raise OSError("bad fd")

    monkeypatch.setattr(sys, "stdin", Broken())
    assert stdin_is_terminal() is False


def test_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    class Tty:
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", Tty())
    assert stdin_is_terminal() is True
