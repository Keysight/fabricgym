"""Tests for the renderer selection logic — translates CLI flags +
TTY state into a concrete renderer."""

from __future__ import annotations

import pytest

from fabricgym._cli.progress_renderer import (
    LogLineRenderer,
    NullRenderer,
    RichBarRenderer,
    select_renderer,
)


@pytest.mark.unit
class TestSelectRenderer:
    def test_off_returns_null(self) -> None:
        r = select_renderer(mode="off", quiet=False, isatty=True)
        assert isinstance(r, NullRenderer)

    def test_quiet_overrides_any_mode(self) -> None:
        for mode in ("auto", "bar", "log", "off"):
            r = select_renderer(mode=mode, quiet=True, isatty=True)
            assert isinstance(r, NullRenderer), f"mode={mode} did not yield NullRenderer"

    def test_bar_forces_rich_even_on_pipe(self) -> None:
        r = select_renderer(mode="bar", quiet=False, isatty=False)
        assert isinstance(r, RichBarRenderer)

    def test_log_forces_logline_even_on_tty(self) -> None:
        r = select_renderer(mode="log", quiet=False, isatty=True)
        assert isinstance(r, LogLineRenderer)

    def test_auto_tty_picks_rich(self) -> None:
        r = select_renderer(mode="auto", quiet=False, isatty=True)
        assert isinstance(r, RichBarRenderer)

    def test_auto_pipe_picks_logline(self) -> None:
        r = select_renderer(mode="auto", quiet=False, isatty=False)
        assert isinstance(r, LogLineRenderer)

    def test_unknown_mode_falls_back_to_auto(self) -> None:
        # Defensive: a stale config value shouldn't crash the run.
        r = select_renderer(mode="something_new", quiet=False, isatty=False)
        assert isinstance(r, LogLineRenderer)
