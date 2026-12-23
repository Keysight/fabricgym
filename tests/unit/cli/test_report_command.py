"""
Tests for the `results generate <report-id>` CLI subcommand.

Reports are addressed by id. Core's own ``fabricgym.workload_diagnostics``
is resolved through the ``fabricgym.reports`` entry-point group, so it also
stands as an end-to-end check that core's reports are discoverable: an id
that failed to resolve would exit 1 here rather than render. The stand-in
``test.fabric`` report is registered for each test (see ``_fabric_report``).
"""

import json

import matplotlib

matplotlib.use("Agg")

import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app
from tests.unit.reporting.fixtures_reports import fabric_report, registered

runner = CliRunner()

FABRIC = "test.fabric"
DIAGNOSTICS = "fabricgym.workload_diagnostics"

FABRIC_STEM = "test-fabric"
DIAGNOSTICS_STEM = "fabricgym-workload_diagnostics"
"""Output stems, spelled out rather than derived from the ids.

``generate()`` flattens a report id's dots into dashes; recomputing that
here with the same expression the implementation uses would make this
agree with any rule it adopted, including a wrong one.
"""


@pytest.fixture(autouse=True)
def _fabric_report():
    with registered(fabric_report()):
        yield


def _write_manifest(path, name="clos-8h"):
    """Write a valid manifest to the given path."""
    manifest = {
        "topology": {"name": name, "type": "containerlab", "measured_bandwidth_gbps": 100.0},
        "workload": {"repetitions": 5},
        "metrics": {
            "type": "sweep",
            "sweep_results": [
                {
                    "message_size_mb": 256,
                    "repetitions": 5,
                    "jct_mean": 1.0,
                    "jct_median": 0.98,
                    "effective_bandwidth_gbps": 45.5,
                    "bandwidth_utilization_pct": 45.5,
                },
                {
                    "message_size_mb": 1024,
                    "repetitions": 5,
                    "jct_mean": 3.5,
                    "jct_median": 3.4,
                    "effective_bandwidth_gbps": 72.0,
                    "bandwidth_utilization_pct": 72.0,
                },
                {
                    "message_size_mb": 4096,
                    "repetitions": 5,
                    "jct_mean": 12.5,
                    "jct_median": 12.3,
                    "effective_bandwidth_gbps": 95.5,
                    "bandwidth_utilization_pct": 95.5,
                },
            ],
            "fct_samples": [12.0, 12.3, 12.5, 12.8, 13.1],
        },
        "tags": {},
    }
    path.write_text(json.dumps(manifest))


class TestGenerateAReport:
    """Tests for `fabricgym results generate <report-id>` over a sweep run."""

    def test_generates_html(self, tmp_path):
        m1 = tmp_path / "m1.json"
        _write_manifest(m1)
        output_dir = tmp_path / "report_output"

        result = runner.invoke(
            app,
            [
                "results",
                "generate",
                FABRIC,
                "-m",
                str(m1),
                "--output-dir",
                str(output_dir),
            ],
        )
        assert result.exit_code == 0
        assert "Report generated" in result.stdout
        assert (output_dir / f"{FABRIC_STEM}.html").exists()

    def test_report_has_sections(self, tmp_path):
        m1 = tmp_path / "m1.json"
        _write_manifest(m1)
        output_dir = tmp_path / "fabric_report"

        runner.invoke(
            app,
            ["results", "generate", FABRIC, "-m", str(m1), "-o", str(output_dir)],
        )
        content = (output_dir / f"{FABRIC_STEM}.html").read_text()
        assert "Primary Performance Trends" in content
        assert "Fabric Health Diagnostics" in content
        assert "Buffer Occupancy Analysis" in content
        # The compliance-validation table is retired with the banner it
        # belonged to: what the report now states about its inputs is the
        # requirements-and-coverage section.
        assert "Requirements and Coverage" in content

    def test_two_fabric_report(self, tmp_path):
        m1 = tmp_path / "m1.json"
        m2 = tmp_path / "m2.json"
        _write_manifest(m1, name="clos-8h")
        _write_manifest(m2, name="clos-16h")
        output_dir = tmp_path / "comparison"

        result = runner.invoke(
            app,
            [
                "results",
                "generate",
                FABRIC,
                "-m",
                str(m1),
                "-m",
                str(m2),
                "-o",
                str(output_dir),
            ],
        )
        assert result.exit_code == 0
        content = (output_dir / f"{FABRIC_STEM}.html").read_text()
        assert "clos-8h" in content
        assert "clos-16h" in content

    def test_nonexistent_manifest_exit_1(self, tmp_path):
        result = runner.invoke(
            app,
            [
                "results",
                "generate",
                FABRIC,
                "-m",
                str(tmp_path / "nonexistent.json"),
            ],
        )
        assert result.exit_code == 1


def _diagnostics_run(tmp_path):
    """A run whose (fake) workload publishes diagnostics, so the report applies."""
    from tests.unit.reporting.helpers import make_diagnostics_run

    run_dir = tmp_path / "plugin-run"
    run_dir.mkdir()
    make_diagnostics_run(run_dir, workload_alias="fake")
    return run_dir / "manifest.json"


class TestGenerateWorkloadDiagnostics:
    """Tests for `fabricgym results generate fabricgym.workload_diagnostics`."""

    @pytest.mark.usefixtures("fake_plugin")
    def test_generates_html(self, tmp_path):
        m1 = _diagnostics_run(tmp_path)
        output_dir = tmp_path / "report_output"

        result = runner.invoke(
            app,
            [
                "results",
                "generate",
                DIAGNOSTICS,
                "-m",
                str(m1),
                "--output-dir",
                str(output_dir),
            ],
        )
        assert result.exit_code == 0
        assert "Report generated" in result.stdout
        assert (output_dir / f"{DIAGNOSTICS_STEM}.html").exists()

    def test_refused_without_plugin(self, tmp_path):
        # _write_manifest carries no workload plugin: there is nothing to show,
        # so the report does not apply rather than render only a placeholder.
        m1 = tmp_path / "m1.json"
        _write_manifest(m1)
        output_dir = tmp_path / "report_output"

        result = runner.invoke(
            app,
            ["results", "generate", DIAGNOSTICS, "-m", str(m1), "-o", str(output_dir)],
        )
        assert result.exit_code == 1
        assert "No workload diagnostics available" in result.output
        assert not (output_dir / f"{DIAGNOSTICS_STEM}.html").exists()

    @pytest.mark.usefixtures("fake_plugin")
    def test_a_report_with_no_criteria_does_not_claim_acceptance(self, tmp_path):
        """This report declares zero criteria, so its page must not carry a
        green ACCEPTED banner: nothing was judged, so nothing was cleared.

        The rendered element is pinned rather than the bare word -- every
        verdict word here is a substring of another ("ACCEPTED" of "NOT
        ACCEPTED"), so a plain `in` check would hold for the wrong page.
        """
        m1 = _diagnostics_run(tmp_path)
        output_dir = tmp_path / "report_output"

        runner.invoke(
            app,
            ["results", "generate", DIAGNOSTICS, "-m", str(m1), "-o", str(output_dir)],
        )
        content = (output_dir / f"{DIAGNOSTICS_STEM}.html").read_text()
        assert '<div class="overall-status pass">ACCEPTED</div>' not in content
        assert "NOT EVALUABLE" not in content and 'class="overall-status' not in content
        assert "No acceptance criteria are declared by this report." in content

    def test_invalid_json_exit_1(self, tmp_path):
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text("bad json")

        result = runner.invoke(
            app,
            [
                "results",
                "generate",
                DIAGNOSTICS,
                "-m",
                str(manifest_path),
                "-o",
                str(tmp_path / "out"),
            ],
        )
        assert result.exit_code == 1


class TestTwoReportsShareAnOutputDirectory:
    """The `exp1 all` subcommand's property, kept without the subcommand.

    `generate exp1 all` existed to write both reports into one directory.
    With the filename stem derived from the report id, two `results
    generate` invocations do that on their own -- so what is worth pinning
    is that they do not collide, which is the reason the stem stopped
    being a hardcoded string.
    """

    @pytest.mark.usefixtures("fake_plugin")
    def test_neither_report_overwrites_the_other(self, tmp_path):
        m1 = tmp_path / "m1.json"
        _write_manifest(m1)
        output_dir = tmp_path / "both"

        # each report over a run it applies to: a sweep, and a run with diagnostics
        for report_id, manifest in ((FABRIC, m1), (DIAGNOSTICS, _diagnostics_run(tmp_path))):
            result = runner.invoke(
                app,
                ["results", "generate", report_id, "-m", str(manifest), "-o", str(output_dir)],
            )
            assert result.exit_code == 0, result.stdout

        fabric_path = output_dir / f"{FABRIC_STEM}.html"
        diag_path = output_dir / f"{DIAGNOSTICS_STEM}.html"
        assert fabric_path.exists()
        assert diag_path.exists()
        # Distinct documents, not one file written twice.
        assert fabric_path.read_text() != diag_path.read_text()
        # Each report's sidecar lands beside it under the same stem, and
        # names the report it came from.
        assert (
            json.loads((output_dir / f"{FABRIC_STEM}.sidecar.json").read_text())["report_id"]
            == FABRIC
        )
        assert (
            json.loads((output_dir / f"{DIAGNOSTICS_STEM}.sidecar.json").read_text())["report_id"]
            == DIAGNOSTICS
        )


class TestUnknownReportId:
    def test_unknown_id_exits_1_and_lists_the_registered_ids(self, tmp_path):
        m1 = tmp_path / "m1.json"
        _write_manifest(m1)

        result = runner.invoke(app, ["results", "generate", "no.such.report", "-m", str(m1)])

        assert result.exit_code == 1
        assert "Unknown report 'no.such.report'" in result.stdout
        # The registered ids are listed, which is the only place a user can
        # read them off after a typo.
        assert FABRIC in result.stdout
        assert DIAGNOSTICS in result.stdout

    def test_no_id_lists_the_registered_reports_and_exits_0(self):
        result = runner.invoke(app, ["results", "generate"])

        assert result.exit_code == 0
        assert FABRIC in result.stdout
        assert DIAGNOSTICS in result.stdout


class TestGenerateRefusal:
    """A run the report does not apply to is refused, and nothing is written."""

    def test_refusal_exits_1_names_the_reason_and_writes_nothing(self, tmp_path):
        """`ReportRefused` is caught and reported, not raised as a traceback.

        `generate()` raises before writing, so the empty output directory is
        the assertion that matters: a refusal must not leave a partial
        document behind for someone to read as a result.
        """
        m1 = tmp_path / "m1.json"
        _write_manifest(m1)
        # A run with no sweep: the report's own report-scoped requirement
        # refuses it before any table is built.
        manifest = json.loads(m1.read_text())
        manifest["metrics"]["type"] = "single"
        m1.write_text(json.dumps(manifest))
        output_dir = tmp_path / "out"

        result = runner.invoke(
            app, ["results", "generate", FABRIC, "-m", str(m1), "-o", str(output_dir)]
        )

        assert result.exit_code == 1
        assert "REPORT DOES NOT APPLY" in result.stdout
        assert "not a sweep" in result.stdout
        assert not output_dir.exists() or list(output_dir.iterdir()) == []
