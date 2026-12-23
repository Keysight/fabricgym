"""B9 regression: typer.BadParameter must propagate, not get flattened into a
generic "✗ Run failed" + typer.Exit(1).

typer formats BadParameter with the parameter name + usage hint. If the
broad `except Exception` in run_execution.py re-swallows it, users lose
that structured output — they just see the str(e) and exit code 1.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import typer
from rich.console import Console


def _common_args(**overrides: object) -> dict:
    base = {
        "console": Console(),
        # Bypass the None-topology guard with a path that doesn't exist.
        "topology": Path("/does/not/exist.yaml"),
        "workload": "traffic",
        "message_sizes": "1024",
        "repetitions": 1,
        "tags": "",
        "fresh_telemetry": False,
        "cicd": False,
        "generate_report": False,
        "adaptive_sampling": False,
        "cv_threshold": 10.0,
        "max_repetitions": 5,
        "output_dir": None,
        "save_process_logs": False,
        "quiet": True,
        "verbose": False,
    }
    base.update(overrides)
    return base


@pytest.mark.unit
class TestRunExecutionErrorHandling:
    def test_typer_bad_parameter_propagates(self, monkeypatch) -> None:
        """A usage error raised inside the workflow must escape the broad
        `except Exception` handler and reach typer's formatter. Before the B9
        fix this was caught and turned into 'Run failed: ...'.
        """
        from fabricgym._cli import run_execution

        def _boom(*args: object, **kwargs: object) -> None:
            raise typer.BadParameter("bad --something value")

        monkeypatch.setattr(run_execution, "detect_topology_type", _boom)

        with pytest.raises(typer.BadParameter):
            run_execution.execute_workload(**_common_args())

    def test_generic_exception_still_caught_and_exits(self, monkeypatch) -> None:
        """Negative control: other exceptions are still wrapped
        in typer.Exit(1) by the broad handler. Proves we didn't regress
        the general behavior while fixing the structured case."""
        from fabricgym._cli import run_execution

        def _boom(*args: object, **kwargs: object) -> None:
            raise RuntimeError("unrelated failure")

        monkeypatch.setattr(run_execution, "detect_topology_type", _boom)

        with pytest.raises(typer.Exit) as excinfo:
            run_execution.execute_workload(**_common_args())
        assert excinfo.value.exit_code == 1
