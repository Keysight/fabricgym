"""Tests for the `results check` CLI subcommand.

The command reports a report's own verdict now, not a validator's: a run
the report does not apply to is *refused*, and a run it does apply to is
*labeled* by the same acceptance criteria its Acceptance Summary renders.
"""

import json

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from tests.unit.reporting.conftest import interface_telemetry
from tests.unit.reporting.fixtures_reports import fabric_report, registered

REPORT = "test.fabric"
"""The report `results check` judges a run against, named by id.

A stand-in registered for each test (see `_fabric_report`) and resolved by
id through the same lookup an installed report goes through. Its one
criterion is that no PFC pause frame was recorded."""

CLEAN = {"leaf1": 0.0, "spine1": 0.0}
"""PFC counters that were read and recorded no pause: the criterion holds."""

runner = CliRunner()


@pytest.fixture(autouse=True)
def _fabric_report():
    with registered(fabric_report()):
        yield


def _manifest(**overrides) -> dict:
    """A three-size sweep run's manifest."""
    manifest = {
        "metrics": {
            "type": "sweep",
            "sweep_results": [
                {"message_size_mb": 256, "repetitions": 5, "jct_mean": 1.1},
                {"message_size_mb": 1024, "repetitions": 5, "jct_mean": 3.5},
                {"message_size_mb": 4096, "repetitions": 5, "jct_mean": 12.5},
            ],
        },
        "topology": {"name": "clos-8h", "measured_bandwidth_gbps": 100.0},
    }
    manifest.update(overrides)
    return manifest


def _write(manifest: dict, tmp_path, pause_frames: dict | None = CLEAN) -> str:
    """``manifest.json`` plus the run's telemetry; ``pause_frames=None``
    records no PFC counter at all."""
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    interface_telemetry(pause_frames).to_parquet(tmp_path / "timeseries.parquet")
    return str(path)


def _check(manifest: dict, tmp_path, pause_frames: dict | None = CLEAN):
    return runner.invoke(
        app, ["results", "check", REPORT, "--manifest", _write(manifest, tmp_path, pause_frames)]
    )


class TestResultsCheck:
    def test_accepted_run_exits_0(self, tmp_path):
        result = _check(_manifest(), tmp_path)
        assert result.exit_code == 0
        assert "ACCEPTED" in result.stdout
        assert "NOT ACCEPTED" not in result.stdout

    def test_failing_criterion_exits_1(self, tmp_path):
        """Pause frames at the leaf fail the criterion and exit non-zero."""
        result = _check(_manifest(), tmp_path, pause_frames={"leaf1": 41.0})
        assert result.exit_code == 1
        assert "NOT ACCEPTED" in result.stdout

    def test_each_criterion_is_named_in_the_output(self, tmp_path):
        """The verdict is itemized, so a reader sees which rule failed."""
        result = _check(_manifest(), tmp_path, pause_frames={"leaf1": 41.0})
        assert result.exit_code == 1
        assert "no-pause" in result.stdout

    def test_unmeasured_run_is_not_evaluable_and_exits_0(self, tmp_path):
        """No PFC counter recorded is unevaluable -- reported, but not an error.

        The status the retired validator could not express. It must not
        read as acceptance, which is what the second assertion pins.
        """
        result = _check(_manifest(), tmp_path, pause_frames=None)
        assert result.exit_code == 0
        assert "NOT EVALUABLE" in result.stdout

    def test_non_sweep_run_is_refused(self, tmp_path):
        """A run the report does not apply to is refused, not judged."""
        manifest = _manifest()
        manifest["metrics"]["type"] = "single"
        result = _check(manifest, tmp_path)
        assert result.exit_code == 1
        assert "REPORT DOES NOT APPLY" in result.stdout
        assert "not a sweep" in result.stdout

    def test_a_differently_named_file_is_refused(self, tmp_path):
        """The command judges the file it was handed, or none at all.

        The report reads the whole run directory and resolves
        ``manifest.json`` inside it, so a differently-named path would be
        syntax-checked here and then silently not be the file judged. The
        sibling below is deliberately a *passing* manifest: without the
        guard the command would report ACCEPTED on a file the user never
        named.
        """
        _write(_manifest(), tmp_path)
        snapshot = tmp_path / "snapshot.json"
        snapshot.write_text(json.dumps(_manifest()))

        result = runner.invoke(app, ["results", "check", REPORT, "--manifest", str(snapshot)])
        assert result.exit_code == 1
        assert "must name a manifest.json file" in result.stdout
        assert "ACCEPTED" not in result.stdout

    def test_invalid_json_exit_1(self, tmp_path):
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text("not valid json {{{")

        result = runner.invoke(app, ["results", "check", REPORT, "--manifest", str(manifest_path)])
        assert result.exit_code == 1
        assert "Invalid JSON" in result.stdout
