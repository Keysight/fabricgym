"""Tests for the simple, non-TTY progress renderers: NullRenderer
(does nothing) and LogLineRenderer (one structlog INFO line per
event). RichBarRenderer is exercised separately."""

from __future__ import annotations

import pytest
import structlog

from fabricgym._cli.progress_renderer import LogLineRenderer, NullRenderer
from fabricgym._domain.workloads.progress import ProgressEvent


@pytest.mark.unit
class TestNullRenderer:
    def test_renders_without_raising(self) -> None:
        r = NullRenderer()
        r.start()
        r.render(ProgressEvent.of(("size", 1, 5)), eta={"size": None})
        r.stop()


@pytest.mark.unit
class TestLogLineRenderer:
    def test_emits_one_log_line_per_event(self) -> None:
        r = LogLineRenderer()
        r.start()
        ev = ProgressEvent.of(("size", 3, 5, "8 MB"), ("iter", 7, 20))
        with structlog.testing.capture_logs() as captured:
            r.render(ev, eta={"size": 252.0, "iter": 52.0})
        r.stop()

        progress_lines = [e for e in captured if e.get("event") == "workload_progress"]
        assert len(progress_lines) == 1
        msg = progress_lines[0]
        assert msg["size"] == "3/5(8 MB)"
        assert msg["iter"] == "7/20"
        assert msg["eta_size"] == pytest.approx(252.0)
        assert msg["eta_iter"] == pytest.approx(52.0)

    def test_omits_eta_when_none(self) -> None:
        r = LogLineRenderer()
        r.start()
        with structlog.testing.capture_logs() as captured:
            r.render(ProgressEvent.of(("size", 1, 5)), eta={"size": None})
        progress_lines = [e for e in captured if e.get("event") == "workload_progress"]
        assert len(progress_lines) == 1
        assert "eta_size" not in progress_lines[0]
