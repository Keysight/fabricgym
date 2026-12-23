"""Which report `fabricgym run --generate-report` renders, and when it refuses.

The id comes from `reporting.default_report` in config, overridden per run by
`--report`. Both are resolved through the `fabricgym.reports` entry-point
group *before* the workload starts, so a typo costs nothing: an unresolvable
id is a configuration error, and the alternatives are wasting a run or --
worse -- silently producing no report at all.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import typer
from rich.console import Console

pytestmark = pytest.mark.unit

REPORT = "fabricgym.workload_diagnostics"


def _args(**overrides: object) -> dict:
    base = {
        "console": Console(),
        # Bypasses the None-topology guard; the run fails here if it gets
        # that far, which is exactly what `_ReachedWorkload` detects.
        "topology": Path("/does/not/exist.yaml"),
        "workload": "traffic",
        "message_sizes": "1024",
        "repetitions": 1,
        "tags": "",
        "fresh_telemetry": False,
        "cicd": False,
        "generate_report": True,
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


class _ReachedWorkload(typer.BadParameter):
    """Raised from the topology step to mark "report selection let us past".

    A `typer.BadParameter` subclass on purpose: `execute_workload` wraps
    ordinary exceptions in `typer.Exit(1)`, which is indistinguishable from the
    failure modes under test, but lets usage errors propagate unchanged.
    """


@pytest.fixture
def _configured_report(monkeypatch):
    """Set `reporting.default_report`, and stop the run at the topology step."""
    from fabricgym._cli import run_execution

    def _set(report_id: str | None):
        from fabricgym._config.settings import get_settings

        # A real settings object with one field changed, deep-copied so the
        # process-wide singleton is not mutated: `execute_workload` reads
        # several other settings on the way past, and a stub carrying only
        # `reporting` would fail on those instead of on what is under test.
        settings = get_settings().model_copy(deep=True)
        settings.reporting.default_report = report_id
        monkeypatch.setattr("fabricgym._config.settings.get_settings", lambda *a, **k: settings)

        def _stop(*args: object, **kwargs: object) -> None:
            raise _ReachedWorkload("reached the workload")

        monkeypatch.setattr(run_execution, "detect_topology_type", _stop)

    return _set


@pytest.fixture
def _executions(monkeypatch):
    """Record every `RunOrchestrator.execute` call: the workload actually running.

    The topology stub only proves the run got *near* the workload; this
    observes the call that runs it, so "never called" cannot pass by the
    run dying somewhere unrelated first.
    """
    from fabricgym._application.orchestrator import RunOrchestrator

    calls: list[object] = []

    def _record(self: object, run: object, **kwargs: object) -> None:
        calls.append(run)
        raise _ReachedWorkload("workload executed")

    monkeypatch.setattr(RunOrchestrator, "execute", _record)
    return calls


def test_generate_report_without_any_report_fails_before_the_workload(
    _configured_report, _executions
):
    """No `--report` and no configured default: refused, naming the way out."""
    from fabricgym._cli.run_execution import execute_workload

    _configured_report(None)

    with pytest.raises(typer.BadParameter) as excinfo:
        execute_workload(**_args())

    assert not isinstance(excinfo.value, _ReachedWorkload)
    assert _executions == []
    message = str(excinfo.value)
    assert (
        "No report to generate: pass --report <id> or set reporting.default_report. "
        "Installed reports: "
    ) in message
    assert message.endswith(".")
    listed = message.rsplit("Installed reports: ", 1)[1].removesuffix(".").split(", ")
    assert REPORT in listed
    assert listed == sorted(listed)


def test_configured_unknown_report_fails_before_the_workload(_configured_report, _executions):
    """The retired default id is just an unknown id now, listing what is installed."""
    from fabricgym._cli.run_execution import execute_workload

    _configured_report("fabricgym.collective_sweep")

    with pytest.raises(typer.BadParameter) as excinfo:
        execute_workload(**_args())

    assert not isinstance(excinfo.value, _ReachedWorkload)
    assert _executions == []
    message = str(excinfo.value)
    assert "fabricgym.collective_sweep" in message
    assert REPORT in message


def test_report_flag_wins_over_setting(_configured_report):
    from fabricgym._cli.run_execution import execute_workload

    _configured_report(None)

    with pytest.raises(_ReachedWorkload):
        execute_workload(**_args(report=REPORT))


def test_an_unknown_configured_report_id_fails_before_the_workload(_configured_report):
    """A typo in config is refused loudly, naming every registered id.

    The assertion that this happens *before* the workload is
    `_ReachedWorkload` NOT being raised: the topology step is stubbed to
    raise it, so reaching that step is observable. Without the up-front
    resolution this test would see `_ReachedWorkload` instead.
    """
    from fabricgym._cli.run_execution import execute_workload

    _configured_report("no.such.report")

    with pytest.raises(typer.BadParameter) as excinfo:
        execute_workload(**_args())

    assert not isinstance(excinfo.value, _ReachedWorkload)
    message = str(excinfo.value)
    assert "no.such.report" in message
    # The registered ids are named, which is the only place the user can
    # read the valid set off.
    assert REPORT in message


def test_the_report_flag_overrides_the_configured_default(_configured_report):
    """`--report` wins, so a broken config default does not block the run.

    Paired with the test above on the same broken config value: there, the
    run is refused; here, the same config plus a valid `--report` gets all
    the way to the workload. That difference is the override.
    """
    from fabricgym._cli.run_execution import execute_workload

    _configured_report("no.such.report")

    with pytest.raises(_ReachedWorkload):
        execute_workload(**_args(report=REPORT))


def test_a_valid_configured_default_is_accepted(_configured_report):
    from fabricgym._cli.run_execution import execute_workload

    _configured_report(REPORT)

    with pytest.raises(_ReachedWorkload):
        execute_workload(**_args())


def test_an_unknown_id_is_not_resolved_when_no_report_was_asked_for(_configured_report):
    """`--generate-report` off means the id is never consulted.

    Otherwise a stale config default would break every run, including the
    ones that want no report at all.
    """
    from fabricgym._cli.run_execution import execute_workload

    _configured_report("no.such.report")

    with pytest.raises(_ReachedWorkload):
        execute_workload(**_args(generate_report=False))


def test_the_run_cli_passes_report_through(monkeypatch):
    """`fabricgym run --report <id>` reaches `execute_workload(report=...)`.

    The flag is declared on a command built at import time, so the
    wiring between it and the keyword is worth pinning separately from the
    resolution logic above.
    """
    from typer.testing import CliRunner

    from fabricgym._cli.main import app

    seen: dict = {}

    def _capture(**kwargs: object) -> None:
        seen.update(kwargs)

    # `run.py` imports `execute_workload` inside the command body, so the
    # patch has to land on the defining module, not on `run`. The topology is
    # resolved before that call and would exit first, so it is stubbed too --
    # this test is about the flag reaching the keyword, nothing else.
    monkeypatch.setattr("fabricgym._cli.run_execution.execute_workload", _capture)
    monkeypatch.setattr("fabricgym._cli.run.resolve_run_topology", lambda label: Path(str(label)))
    result = CliRunner().invoke(
        app,
        ["run", "traffic", "--topology", "t.yaml", "--generate-report", "--report", REPORT],
    )

    assert result.exit_code == 0, result.output
    assert seen.get("report") == REPORT
    assert seen.get("generate_report") is True
