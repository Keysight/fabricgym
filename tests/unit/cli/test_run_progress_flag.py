"""Tests for the --progress shared option on `fabricgym run <workload>`."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from fabricgym._cli.run import run_app


@pytest.mark.unit
class TestProgressFlag:
    def test_default_is_auto(self, monkeypatch) -> None:
        captured: dict = {}

        def fake_execute(**kwargs):
            captured["kwargs"] = kwargs

        monkeypatch.setattr("fabricgym._cli.run_execution.execute_workload", fake_execute)
        runner = CliRunner()
        result = runner.invoke(run_app, ["traffic", "-t", "localhost", "--cicd"])
        assert result.exit_code == 0, result.output
        assert captured["kwargs"]["progress"] == "auto"

    def test_explicit_bar(self, monkeypatch) -> None:
        captured: dict = {}

        def fake_execute(**kwargs):
            captured["kwargs"] = kwargs

        monkeypatch.setattr("fabricgym._cli.run_execution.execute_workload", fake_execute)
        runner = CliRunner()
        result = runner.invoke(
            run_app,
            ["traffic", "-t", "localhost", "--cicd", "--progress", "bar"],
        )
        assert result.exit_code == 0, result.output
        assert captured["kwargs"]["progress"] == "bar"

    def test_rejects_unknown_value(self, monkeypatch) -> None:
        monkeypatch.setattr("fabricgym._cli.run_execution.execute_workload", lambda **kw: None)
        runner = CliRunner()
        result = runner.invoke(
            run_app,
            ["traffic", "-t", "localhost", "--cicd", "--progress", "wat"],
        )
        assert result.exit_code != 0
        assert "Invalid value for '--progress'" in result.output
