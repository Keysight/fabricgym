"""Unit tests for results CLI commands."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from fabricgym._cli.results import results_app

runner = CliRunner()


# ── Manifest fixtures ──────────────────────────────────────────────────────

V3_MANIFEST = {
    "metrics": {
        "type": "sweep",
        "sweep_dimension": "message_size",
        "sweep_summary": {
            "jct_mean": 0.50,
            "throughput_mean_gbps": 80.0,
        },
        "sweep_results": [
            {
                "message_size_mb": 1.0,
                "repetitions": 3,
                "jct_mean": 0.50,
                "throughput_gbps": 80.0,
            }
        ],
        "fct_samples": [0.50],
        "raw_metrics": {
            "jct_seconds": 12.34,
            "throughput_gbps": 95.50,
            "effective_bandwidth_gbps": 95.50,
            "total_data_transferred_bytes": 2097152,
            "bandwidth_utilization_pct": 95.50,
        },
    }
}

V3_MANIFEST_NO_RAW = {
    "metrics": {
        "type": "sweep",
        "sweep_summary": {
            "jct_mean": 0.75,
            "throughput_mean_gbps": 42.00,
        },
        "sweep_results": [],
        "fct_samples": [],
    }
}

LEGACY_MANIFEST = {
    "metrics": {
        "jct_seconds": 5.67,
        "throughput_gbps": 88.88,
    }
}

MANIFEST_NO_METRICS = {"tags": {"fabric": "clos"}}

# Real-shaped multi-size sweep manifest: raw_metrics + sweep_summary +
# multi-entry sweep_results, all populated, as the trafficgen plugins
# produce in production. The JCT / Throughput summary lines in list /
# latest / show should render the per-size min–max range (0.33–1.17 s,
# 1.43–6.50 Gbps), not the misleading raw_metrics.jct_seconds = 0.63 s.
SWEEP_MULTI_SIZE_MANIFEST = {
    "metrics": {
        "type": "sweep",
        "raw_metrics": {"jct_seconds": 0.63, "throughput_gbps": 3.76},
        "sweep_summary": {"jct_mean": 0.63, "throughput_mean_gbps": 3.76},
        "sweep_results": [
            {"message_size_mb": 256.0, "jct_mean": 0.33, "throughput_gbps": 1.43},
            {"message_size_mb": 512.0, "jct_mean": 0.41, "throughput_gbps": 2.26},
            {"message_size_mb": 1024.0, "jct_mean": 0.53, "throughput_gbps": 3.55},
            {"message_size_mb": 2048.0, "jct_mean": 0.73, "throughput_gbps": 5.13},
            {"message_size_mb": 4096.0, "jct_mean": 1.17, "throughput_gbps": 6.50},
        ],
    }
}


def _make_mock_run(
    *,
    run_dir_name: str = "2025-12-22T10-00-00",
    experiment: str = "trial-a",
    run_id: int = 1,
    tags: dict | None = None,
    manifest: dict | None = None,
    path: Path | None = None,
):
    """Helper to build a consistently-configured mock run."""
    run = Mock()
    run.run_dir.name = run_dir_name
    run.experiment = experiment
    run.metadata = {"id": run_id}
    run.load_metadata.return_value = {"id": run_id}
    run.get_all_tags.return_value = tags or {}
    run.load_manifest.return_value = manifest
    run.path = path or Path("/nonexistent/path")
    run.get_prometheus_timerange.return_value = None
    return run


@pytest.fixture
def manifest_on_disk(tmp_path: Path):
    """Write a manifest.json to a temp dir and return the dir path."""

    def _write(manifest_data: dict) -> Path:
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text(json.dumps(manifest_data))
        return tmp_path

    return _write


class TestFormatMetricsForSummary:
    """Focused unit tests for `_format_metrics_for_summary` — the core
    formatter used by `results list/latest/show` *and* the end-of-run
    summary printed by `fabricgym run`."""

    def _call(self, sweep_results, jct, tput):
        from fabricgym._cli.results import _format_metrics_for_summary

        return _format_metrics_for_summary(sweep_results, jct, tput)

    def test_multi_size_sweep_renders_range_ignoring_scalars(self):
        # Sweep with 5 sizes — scalar jct/tput would be the misleading
        # cross-sample mean; the per-size range wins.
        sweep_results = [
            {"message_size_mb": 256.0, "jct_mean": 0.33, "throughput_gbps": 1.43},
            {"message_size_mb": 512.0, "jct_mean": 0.41, "throughput_gbps": 2.26},
            {"message_size_mb": 4096.0, "jct_mean": 1.17, "throughput_gbps": 6.50},
        ]
        jct_str, tput_str = self._call(sweep_results, 0.63, 3.76)
        assert jct_str == "0.33–1.17"
        # Bandwidth stored in Gbps, shown in GB/s: 1.43/8=0.18, 6.50/8=0.81.
        assert tput_str == "0.18–0.81"

    def test_single_point_sweep_falls_through_to_scalar(self):
        sweep_results = [{"message_size_mb": 1024.0, "jct_mean": 1.50, "throughput_gbps": 50.0}]
        jct_str, tput_str = self._call(sweep_results, 1.50, 50.0)
        # Degenerate 1-size sweep → scalar (no range glyph).
        assert jct_str == "1.50"
        # 50 Gbps → 6.25 GB/s.
        assert tput_str == "6.25"

    def test_empty_sweep_results_uses_scalar(self):
        jct_str, tput_str = self._call([], 1.23, 4.56)
        assert jct_str == "1.23"
        # 4.56 Gbps → 0.57 GB/s.
        assert tput_str == "0.57"

    def test_empty_sweep_and_no_scalar_renders_dashes(self):
        jct_str, tput_str = self._call([], None, None)
        assert jct_str == "-"
        assert tput_str == "-"

    def test_effective_bandwidth_preferred_over_throughput_per_entry(self):
        # When a sweep entry has both keys, effective_bandwidth_gbps wins.
        sweep_results = [
            {"jct_mean": 0.5, "effective_bandwidth_gbps": 10.0, "throughput_gbps": 99.0},
            {"jct_mean": 0.8, "effective_bandwidth_gbps": 20.0, "throughput_gbps": 99.0},
        ]
        jct_str, tput_str = self._call(sweep_results, None, None)
        # effective_bandwidth wins, Gbps → GB/s: 10/8=1.25, 20/8=2.50.
        assert tput_str == "1.25–2.50"


class TestResultsList:
    """Test 'fabricgym results list' command."""

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_lists_runs_successfully(self, mock_manager_class, mock_protection_class):
        """Test listing experiment runs."""
        # Mock ResultManager and runs
        mock_manager = Mock()
        mock_run1 = Mock()
        mock_run1.run_dir.name = "2025-12-22T10-00-00"
        mock_run1.experiment = "trial-a"
        mock_run1.get_all_tags.return_value = {"run": "baseline"}
        mock_run1.path = Path("/results/trial-a/2025-12-22T10-00-00")
        mock_run1.metadata = {"id": 1}
        mock_run1.load_metadata.return_value = {"id": 1}
        mock_run1.load_manifest.return_value = {
            "metrics": {
                "type": "sweep",
                "raw_metrics": {"jct_seconds": 12.34, "throughput_gbps": 95.5},
            }
        }

        mock_run2 = Mock()
        mock_run2.run_dir.name = "2025-12-22T11-00-00"
        mock_run2.experiment = "trial-b"
        mock_run2.get_all_tags.return_value = {}
        mock_run2.path = Path("/results/trial-b/2025-12-22T11-00-00")
        mock_run2.metadata = {"id": 2}
        mock_run2.load_metadata.return_value = {"id": 2}
        mock_run2.load_manifest.return_value = None  # No manifest

        mock_manager.top_runs_by_id.return_value = ([mock_run1, mock_run2], 2)
        mock_manager_class.return_value = mock_manager

        # Mock ProtectionManager
        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {}
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["list"])

        assert result.exit_code == 0
        assert "2025-12-22T10-00-00" in result.stdout
        assert "2025-12-22T11-00-00" in result.stdout
        assert "Bandwidth" in result.stdout
        assert "Bus" not in result.stdout

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_shows_no_runs_message(self, mock_manager_class, mock_protection_class):
        """Test message when no runs found."""
        mock_manager = Mock()
        mock_manager.top_runs_by_id.return_value = ([], 0)
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {}
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["list"])

        assert result.exit_code == 0
        assert "No runs found" in result.stdout

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_shows_limited_count_when_many_runs(self, mock_manager_class, mock_protection_class):
        """Test that list shows 'X of Y shown' when limited."""
        mock_manager = Mock()

        # Manager returns just the top 20 (default limit) but reports
        # a total of 25 so the title can render "20 of 25 shown".
        mock_runs = []
        for i in range(20):
            mock_run = Mock()
            mock_run.run_dir.name = f"2025-12-22T{i:02d}-00-00"
            mock_run.experiment = "trial-a"
            mock_run.get_all_tags.return_value = {}
            mock_run.path = Path(f"/results/trial-a/2025-12-22T{i:02d}-00-00")
            mock_run.metadata = {"id": i + 1}
            mock_run.load_metadata.return_value = {"id": i + 1}
            mock_run.load_manifest.return_value = None
            mock_runs.append(mock_run)

        mock_manager.top_runs_by_id.return_value = (mock_runs, 25)
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {}
        mock_protection_class.return_value = mock_protection

        # Default limit is 20, so should show "20 of 25 shown"
        result = runner.invoke(results_app, ["list"])

        assert result.exit_code == 0
        assert "20 of 25 shown" in result.stdout

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_shows_total_when_all_displayed(self, mock_manager_class, mock_protection_class):
        """Test that list shows 'X total' when all runs are displayed."""
        mock_manager = Mock()

        # Create only 5 runs (less than default limit of 20)
        mock_runs = []
        for i in range(5):
            mock_run = Mock()
            mock_run.run_dir.name = f"2025-12-22T{i:02d}-00-00"
            mock_run.experiment = "trial-a"
            mock_run.get_all_tags.return_value = {}
            mock_run.path = Path(f"/results/trial-a/2025-12-22T{i:02d}-00-00")
            mock_run.metadata = {"id": i + 1}
            mock_run.load_metadata.return_value = {"id": i + 1}
            mock_run.load_manifest.return_value = None
            mock_runs.append(mock_run)

        mock_manager.top_runs_by_id.return_value = (mock_runs, 5)
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {}
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["list"])

        assert result.exit_code == 0
        assert "5 total" in result.stdout

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_json_output(self, mock_manager_class, mock_protection_class):
        """Test that --json outputs valid JSON with expected fields."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        # Experiment lives under tags as of schema 0.5.0 (C1).
        mock_run.get_all_tags.return_value = {"experiment": "trial-a", "run": "baseline"}
        mock_run.path = Path("/results/2025-12-22T10-00-00")
        mock_run.metadata = {"id": 1}
        mock_run.load_metadata.return_value = {"id": 1}
        mock_run.load_manifest.return_value = {
            "metrics": {
                "type": "sweep",
                "raw_metrics": {"jct_seconds": 12.34, "throughput_gbps": 95.5},
            }
        }

        mock_manager.top_runs_by_id.return_value = ([mock_run], 1)
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {}
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["list", "--json"])

        assert result.exit_code == 0
        data = json.loads(result.stdout)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["id"] == 1
        assert data[0]["experiment"] == "trial-a"
        assert data[0]["timestamp"] == "2025-12-22T10-00-00"
        assert data[0]["tags"] == {"experiment": "trial-a", "run": "baseline"}
        assert data[0]["metrics"]["raw_metrics"]["jct_seconds"] == 12.34
        assert data[0]["protected"] is False


class TestResultsListMetrics:
    """Test that 'results list' extracts metrics from all manifest formats."""

    def _invoke_list_with_manifest(self, manifest):
        """Helper: invoke `results list` with a single run carrying *manifest*."""
        with (
            patch("fabricgym._results.ResultManager") as mgr_cls,
            patch("fabricgym._results.protection.ProtectionManager") as prot_cls,
        ):
            mgr = Mock()
            run = _make_mock_run(manifest=manifest)
            mgr.top_runs_by_id.return_value = ([run], 1)
            mgr_cls.return_value = mgr

            prot = Mock()
            prot.get_all_protected_runs.return_value = {}
            prot_cls.return_value = prot

            return runner.invoke(results_app, ["list"])

    def test_v3_raw_metrics(self):
        """JCT and throughput are read from metrics.raw_metrics (v3 format)."""
        result = self._invoke_list_with_manifest(V3_MANIFEST)
        assert result.exit_code == 0
        assert "12.34" in result.stdout
        assert "11.94" in result.stdout  # 95.50 Gbps → GB/s
        assert "Bandwidth" in result.stdout
        assert "Bus" not in result.stdout

    def test_v3_sweep_summary_fallback(self):
        """When raw_metrics is absent, sweep_summary fields are used."""
        result = self._invoke_list_with_manifest(V3_MANIFEST_NO_RAW)
        assert result.exit_code == 0
        assert "0.75" in result.stdout
        assert "5.25" in result.stdout  # 42.00 Gbps → GB/s

    def test_legacy_flat_metrics(self):
        """Legacy manifests with jct_seconds directly on metrics still work."""
        result = self._invoke_list_with_manifest(LEGACY_MANIFEST)
        assert result.exit_code == 0
        assert "5.67" in result.stdout
        assert "11.11" in result.stdout  # 88.88 Gbps → GB/s

    def test_no_metrics_key(self):
        """Manifest without a metrics key shows dashes."""
        result = self._invoke_list_with_manifest(MANIFEST_NO_METRICS)
        assert result.exit_code == 0
        # The table should render without crashing
        assert "Runs (" in result.stdout

    def test_no_manifest(self):
        """Run with no manifest at all shows dashes."""
        result = self._invoke_list_with_manifest(None)
        assert result.exit_code == 0
        assert "Runs (" in result.stdout

    def test_null_throughput_in_raw_metrics(self):
        """throughput_gbps: null in raw_metrics should not crash."""
        manifest = {
            "metrics": {
                "type": "single",
                "raw_metrics": {"jct_seconds": 1.23, "throughput_gbps": None},
            }
        }
        result = self._invoke_list_with_manifest(manifest)
        assert result.exit_code == 0

    def test_sweep_jct_shows_min_max_range_not_cross_size_mean(self):
        """For sweep runs, the JCT column shows the min–max range across
        message sizes even when raw_metrics is also populated (it is, in
        production — the plugin's WorkloadMetrics.jct_seconds becomes
        raw_metrics.jct_seconds, equal to sweep_summary.jct_mean, both
        of which are the misleading cross-size mean)."""
        result = self._invoke_list_with_manifest(SWEEP_MULTI_SIZE_MANIFEST)
        assert result.exit_code == 0
        # Range — min through max, not the misleading cross-size 0.63 mean.
        assert "0.33" in result.stdout
        assert "1.17" in result.stdout
        # Bandwidth range too.
        assert "0.18" in result.stdout
        assert "0.81" in result.stdout
        # The misleading cross-size mean should not be the headline value.
        assert "0.63" not in result.stdout
        assert "3.76" not in result.stdout

    def test_sweep_with_single_size_shows_single_value(self):
        """A degenerate one-point sweep should not render as 'X.XX–X.XX'."""
        manifest = {
            "metrics": {
                "type": "sweep",
                "sweep_summary": {"jct_mean": 1.50, "throughput_mean_gbps": 50.0},
                "sweep_results": [
                    {"message_size_mb": 1024.0, "jct_mean": 1.50, "throughput_gbps": 50.0},
                ],
            }
        }
        result = self._invoke_list_with_manifest(manifest)
        assert result.exit_code == 0
        assert "1.50" in result.stdout
        # No range glyph when min == max.
        assert "1.50–1.50" not in result.stdout


class TestProtectedRunDisplay:
    """Protected runs share the numeric ID space with unprotected ones.
    Rendering them with a `P<counter>` or `P<id>` prefix invented a
    second identifier the user can't actually use as input — both
    `unprotect` and `--id` take the raw integer. Keep displays simple
    and consistent across commands."""

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_list_shows_real_id_for_protected_runs_not_p_counter(
        self, mock_manager_class, mock_protection_class
    ):
        protected_run = _make_mock_run(
            run_dir_name="2026-05-01T10-00-00",
            run_id=135,
            manifest={"metrics": {"raw_metrics": {"jct_seconds": 1.0, "throughput_gbps": 10.0}}},
        )
        plain_run = _make_mock_run(
            run_dir_name="2026-05-02T10-00-00",
            run_id=136,
            manifest={"metrics": {"raw_metrics": {"jct_seconds": 2.0, "throughput_gbps": 20.0}}},
        )

        mock_manager = Mock()
        mock_manager.top_runs_by_id.return_value = ([plain_run, protected_run], 2)
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {"2026-05-01T10-00-00": ["pinned"]}
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["list"])

        assert result.exit_code == 0
        # Real id of the protected run is shown verbatim.
        assert "135" in result.stdout
        # No invented P-prefix in any form.
        assert "P1 " not in result.stdout
        assert "P135" not in result.stdout

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_show_uses_real_id_for_protected_runs_no_p_prefix(
        self, mock_manager_class, mock_protection_class
    ):
        mock_run = _make_mock_run(
            run_dir_name="2026-05-01T10-00-00",
            run_id=135,
            manifest=None,
        )

        mock_manager = Mock()
        mock_manager.get_latest_run.return_value = mock_run
        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {"2026-05-01T10-00-00": ["pinned"]}
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["show"])

        assert result.exit_code == 0
        # Real id appears as the run identifier.
        assert "Run #135" in result.stdout
        # No P-prefix anywhere.
        assert "Run #P" not in result.stdout
        assert "P135" not in result.stdout
        # Protection is still surfaced — just via the explicit Protected line.
        assert "Protected" in result.stdout
        assert "pinned" in result.stdout


class TestPositionalIdAcceptance:
    """`protect` and `unprotect` take a bare positional int (`unprotect 42`).
    show/path/retag historically required `--id 42` because their positional
    was a timestamp string. Bring them in line: if the positional parses as
    an int, treat it as the run id; otherwise fall through to the existing
    timestamp resolution. `--id` stays as an explicit alias."""

    @patch("fabricgym._cli.resolve_run_by_id")
    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_show_accepts_positional_integer_as_id(
        self, mock_manager_class, mock_protection_class, mock_resolve
    ):
        mock_run = _make_mock_run(run_id=42)
        mock_resolve.return_value = mock_run

        mock_manager_class.return_value = Mock()
        mock_protection_class.return_value = Mock(get_all_protected_runs=Mock(return_value={}))

        result = runner.invoke(results_app, ["show", "42"])

        assert result.exit_code == 0
        mock_resolve.assert_called_once_with(42)

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_show_positional_timestamp_still_works(self, mock_manager_class, mock_protection_class):
        mock_run = _make_mock_run(run_dir_name="2026-05-01T10-00-00", run_id=7)
        mock_manager = Mock()
        mock_manager.get_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager
        mock_protection_class.return_value = Mock(get_all_protected_runs=Mock(return_value={}))

        result = runner.invoke(results_app, ["show", "2026-05-01T10-00-00"])

        assert result.exit_code == 0
        mock_manager.get_run.assert_called_once_with("2026-05-01T10-00-00")

    @patch("fabricgym._cli.resolve_run_by_id")
    def test_path_accepts_positional_integer_as_id(self, mock_resolve):
        mock_run = Mock()
        mock_run.path = Path("/results/runs/2026-05-01T10-00-00")
        mock_resolve.return_value = mock_run

        result = runner.invoke(results_app, ["path", "42"])

        assert result.exit_code == 0
        assert "/results/runs/2026-05-01T10-00-00" in result.stdout
        mock_resolve.assert_called_once_with(42)

    @patch("fabricgym._cli.resolve_run_by_id")
    def test_retag_accepts_positional_integer_as_id(self, mock_resolve, tmp_path):
        run_dir = tmp_path / "2026-05-01T10-00-00"
        run_dir.mkdir()
        (run_dir / "manifest.json").write_text(json.dumps({"id": 42, "tags": {}}))
        mock_run = Mock()
        mock_run.run_dir.name = "2026-05-01T10-00-00"
        mock_run.path = run_dir
        mock_resolve.return_value = mock_run

        result = runner.invoke(results_app, ["retag", "42", "--tags", "fabric=clos"])

        assert result.exit_code == 0
        mock_resolve.assert_called_once_with(42)


class TestResultsShowMetrics:
    """Test that 'results show' extracts and displays metrics correctly."""

    def _invoke_show_with_manifest(self, manifest_data, manifest_on_disk):
        """Helper: invoke `results show` with a manifest written to disk."""
        disk_path = manifest_on_disk(manifest_data)

        with (
            patch("fabricgym._results.ResultManager") as mgr_cls,
            patch("fabricgym._results.protection.ProtectionManager") as prot_cls,
        ):
            mgr = Mock()
            run = _make_mock_run(path=disk_path)
            mgr.get_latest_run.return_value = run
            mgr.list_runs.return_value = [run]
            mgr_cls.return_value = mgr

            prot = Mock()
            prot.get_all_protected_runs.return_value = {}
            prot_cls.return_value = prot

            return runner.invoke(results_app, ["show"])

    def test_v3_raw_metrics(self, manifest_on_disk):
        """results show displays JCT and throughput from raw_metrics."""
        result = self._invoke_show_with_manifest(V3_MANIFEST, manifest_on_disk)
        assert result.exit_code == 0
        assert "12.34" in result.stdout
        # Bandwidth stored in Gbps, shown in GB/s: 95.50/8 = 11.94.
        assert "11.94" in result.stdout
        assert "  Bandwidth: " in result.stdout
        assert "Bus" not in result.stdout

    def test_legacy_flat_metrics(self, manifest_on_disk):
        """results show handles legacy manifests with flat metrics."""
        result = self._invoke_show_with_manifest(LEGACY_MANIFEST, manifest_on_disk)
        assert result.exit_code == 0
        assert "5.67" in result.stdout
        # Bandwidth stored in Gbps, shown in GB/s: 88.88/8 = 11.11.
        assert "11.11" in result.stdout

    def test_sweep_results_table(self, manifest_on_disk):
        """results show renders the per-message-size sweep table."""
        result = self._invoke_show_with_manifest(V3_MANIFEST, manifest_on_disk)
        assert result.exit_code == 0
        assert "Per-Message-Size Results" in result.stdout
        assert "1 MB" in result.stdout
        # Sweep table bandwidth: 80.00 Gbps → 10.00 GB/s.
        assert "10.00" in result.stdout
        assert "Bandwidth (GB/s)" in result.stdout

    def test_sweep_jct_shown_as_min_max_range(self, manifest_on_disk):
        """results show's JCT / Throughput summary lines must use the
        per-size min–max range for multi-size sweeps, not the misleading
        cross-sample mean from raw_metrics. (Real-world manifests carry
        both: WorkloadMetrics.jct_seconds → raw_metrics.jct_seconds is
        always populated, even on sweep runs.)"""
        result = self._invoke_show_with_manifest(SWEEP_MULTI_SIZE_MANIFEST, manifest_on_disk)
        assert result.exit_code == 0
        # JCT line uses range: 0.33–1.17 (per-size min/max from sweep_results)
        assert "0.33" in result.stdout
        assert "1.17" in result.stdout
        # Bandwidth line uses range (Gbps → GB/s): 1.43/8=0.18, 6.50/8=0.81
        assert "0.18" in result.stdout
        assert "0.81" in result.stdout
        # And the misleading raw_metrics cross-sample mean must not headline
        # the JCT line — assert by isolating that line and checking it.
        jct_line = next(ln for ln in result.stdout.splitlines() if ln.lstrip().startswith("JCT:"))
        assert "0.63" not in jct_line

    def test_no_metrics_key(self, manifest_on_disk):
        """results show gracefully handles manifest without metrics."""
        result = self._invoke_show_with_manifest(MANIFEST_NO_METRICS, manifest_on_disk)
        assert result.exit_code == 0
        # Should not crash; the "Results:" section is simply absent
        assert "Run #" in result.stdout

    def test_plugin_artifact_rendered_when_show_flag_true(self, manifest_on_disk):
        """A plugin_artifacts entry with `show_in_results_show: true` must
        appear in `results show` as `<name>: <value>`. The manifest carries
        the spec metadata alongside the value, so no plugin discovery is
        needed at read time — old archives render even when the producing
        plugin is no longer installed."""
        manifest = {
            **V3_MANIFEST,
            "plugin_artifacts": {
                "acme.trafficgen.trafficgen_uuid": {
                    "value": "7a3f1e2b-4c5d-6e7f-8a9b-0c1d2e3f4a5b",
                    "name": "Trafficgen UUID",
                    "show_in_results_show": True,
                }
            },
        }
        result = self._invoke_show_with_manifest(manifest, manifest_on_disk)
        assert result.exit_code == 0
        assert "Trafficgen UUID:" in result.stdout
        assert "7a3f1e2b-4c5d-6e7f-8a9b-0c1d2e3f4a5b" in result.stdout

    def _flows_manifest(self, tmp_path_dir, rows, slug="fabricgym.traffic.flows"):
        (tmp_path_dir / "artifacts").mkdir(exist_ok=True)
        header = "sender,receiver,rep,size_mb,bytes,seconds,gbps,retransmits,lost_packets,status\n"
        body = "".join(f"{s},{r},0,,0,1.0,{g},0,0,{st}\n" for s, r, g, st in rows)
        (tmp_path_dir / "artifacts" / "flows.csv").write_text(header + body)
        return {
            **V3_MANIFEST,
            "plugin_artifacts": {
                slug: {
                    "value": "artifacts/flows.csv",
                    "name": "Per-flow results",
                    "show_in_results_show": False,
                }
            },
        }

    def test_results_show_prints_flow_spread(self, manifest_on_disk, tmp_path):
        manifest = self._flows_manifest(
            tmp_path,
            [
                ("h1", "h2", "10", "ok"),
                ("h3", "h4", "20", "ok"),
                ("h5", "h6", "30", "ok"),
                ("h7", "", "", "idle"),
            ],
        )
        result = self._invoke_show_with_manifest(manifest, manifest_on_disk)
        assert result.exit_code == 0
        assert "Per-flow Gbit/s" in result.stdout
        assert "min 10.00" in result.stdout
        assert "median 20.00" in result.stdout
        assert "max 30.00" in result.stdout
        assert "Idle hosts: h7" in result.stdout

    def test_results_show_flow_spread_without_idle_hosts(self, manifest_on_disk, tmp_path):
        manifest = self._flows_manifest(
            tmp_path, [("h1", "h2", "5", "ok")], slug="fabricgym.traffic.flows"
        )
        result = self._invoke_show_with_manifest(manifest, manifest_on_disk)
        assert "min 5.00" in result.stdout
        assert "Idle hosts" not in result.stdout

    def test_results_show_missing_flows_csv_says_unreadable(self, manifest_on_disk):
        manifest = {
            **V3_MANIFEST,
            "plugin_artifacts": {
                "fabricgym.traffic.flows": {
                    "value": "artifacts/flows.csv",
                    "name": "Per-flow results",
                    "show_in_results_show": False,
                }
            },
        }
        result = self._invoke_show_with_manifest(manifest, manifest_on_disk)
        assert result.exit_code == 0
        assert "per-flow table unreadable: [Errno 2]" in result.stdout  # not eaten as markup
        assert "flows.csv" in result.stdout
        assert "Per-flow Gbit/s" not in result.stdout

    def test_results_show_bad_gbps_cell_says_unreadable(self, manifest_on_disk, tmp_path):
        manifest = self._flows_manifest(
            tmp_path, [("h1", "h2", "10", "ok"), ("h3", "h4", "fast", "ok")]
        )
        result = self._invoke_show_with_manifest(manifest, manifest_on_disk)
        assert result.exit_code == 0
        assert "per-flow table unreadable:" in result.stdout
        assert "fast" in result.stdout
        assert "Per-flow Gbit/s" not in result.stdout

    def test_results_show_bandwidth_line_carries_both_units(self, manifest_on_disk, tmp_path):
        manifest = self._flows_manifest(tmp_path, [("h1", "h2", "10", "ok")])
        manifest = {**manifest, "metrics": {"raw_metrics": {"throughput_gbps": 10.0}}}
        result = self._invoke_show_with_manifest(manifest, manifest_on_disk)
        assert result.exit_code == 0
        bw_line = next(ln for ln in result.stdout.splitlines() if "Bandwidth:" in ln)
        assert "1.25 GB/s" in bw_line and "10.00 Gbit/s" in bw_line
        assert "Per-flow Gbit/s: min 10.00" in result.stdout

    def test_results_show_prints_no_ideal(self, manifest_on_disk):
        manifest = {
            "metrics": {
                "raw_metrics": {
                    "jct_seconds": 1.0,
                    "throughput_gbps": 50.0,
                    "ideal_time_seconds": 0.9,
                    "ideal_ratio": 1.111,
                }
            }
        }
        result = self._invoke_show_with_manifest(manifest, manifest_on_disk)
        assert result.exit_code == 0
        assert "Ideal" not in result.stdout
        assert "Interpretation" not in result.stdout

    def test_old_runs_still_render(self, manifest_on_disk):
        manifest = {**V3_MANIFEST, "workload": "incast", "workload_params": {"x": 1}}
        result = self._invoke_show_with_manifest(manifest, manifest_on_disk)
        assert result.exit_code == 0
        assert "Run #" in result.stdout

    def test_old_nccl_run_still_renders(self, manifest_on_disk):
        """Runs stored before the NCCL emulator was removed still show, and the
        report palette treats the retired name as an unknown workload (grey)."""
        from fabricgym._reporting.render.core import WORKLOAD_COLORS, get_workload_color

        manifest = {**V3_MANIFEST, "workload": "nccl", "workload_params": {"nccl_base_port": 6000}}
        result = self._invoke_show_with_manifest(manifest, manifest_on_disk)
        assert result.exit_code == 0
        assert "Run #" in result.stdout
        assert "nccl" not in WORKLOAD_COLORS
        assert get_workload_color("nccl") == WORKLOAD_COLORS["unknown"] == "#808080"

    def test_plugin_artifact_suppressed_when_show_flag_false(self, manifest_on_disk):
        """Entries whose `show_in_results_show` is False stay in the
        manifest but don't appear in `results show` output — keeps the
        per-fabric provenance noise out of the default view."""
        manifest = {
            **V3_MANIFEST,
            "plugin_artifacts": {
                "acme.trafficgen.trafficgen_uuid": {
                    "value": "abc-not-shown",
                    "name": "Trafficgen UUID",
                    "show_in_results_show": False,
                }
            },
        }
        result = self._invoke_show_with_manifest(manifest, manifest_on_disk)
        assert result.exit_code == 0
        assert "abc-not-shown" not in result.stdout
        assert "Trafficgen UUID:" not in result.stdout

    def test_no_plugin_artifact_rows_when_block_absent(self, manifest_on_disk):
        """Manifests with no plugin_artifacts block (e.g. pre-feature runs
        or non-plugin workloads) must not crash and must produce no
        plugin-artifact rows."""
        result = self._invoke_show_with_manifest(V3_MANIFEST, manifest_on_disk)
        assert result.exit_code == 0
        # No spurious plugin-artifact lines.
        assert "Trafficgen UUID" not in result.stdout

    def test_json_output(self, manifest_on_disk):
        """results show --json includes manifest data."""
        disk_path = manifest_on_disk(V3_MANIFEST)

        with (
            patch("fabricgym._results.ResultManager") as mgr_cls,
            patch("fabricgym._results.protection.ProtectionManager") as prot_cls,
        ):
            mgr = Mock()
            run = _make_mock_run(path=disk_path)
            mgr.get_latest_run.return_value = run
            mgr.list_runs.return_value = [run]
            mgr_cls.return_value = mgr

            prot = Mock()
            prot.get_all_protected_runs.return_value = {}
            prot_cls.return_value = prot

            result = runner.invoke(results_app, ["show", "--json"])

        assert result.exit_code == 0
        data = json.loads(result.stdout)
        assert data["manifest"]["metrics"]["raw_metrics"]["jct_seconds"] == 12.34
        assert data["manifest"]["metrics"]["raw_metrics"]["throughput_gbps"] == 95.5


class TestResultsLatestMetrics:
    """Test that 'results latest' extracts and displays metrics correctly."""

    def _invoke_latest_with_manifest(self, manifest_data, manifest_on_disk):
        """Helper: invoke `results latest` with a manifest on disk."""
        disk_path = manifest_on_disk(manifest_data)

        with patch("fabricgym._results.ResultManager") as mgr_cls:
            mgr = Mock()
            run = _make_mock_run(path=disk_path)
            run.run_dir = disk_path  # latest reads run_dir directly
            mgr.get_latest_run.return_value = run
            mgr_cls.return_value = mgr

            return runner.invoke(results_app, ["latest"])

    def test_v3_raw_metrics(self, manifest_on_disk):
        """results latest displays JCT and throughput from raw_metrics."""
        result = self._invoke_latest_with_manifest(V3_MANIFEST, manifest_on_disk)
        assert result.exit_code == 0
        assert "12.34" in result.stdout
        assert "11.94" in result.stdout  # 95.50 Gbps → GB/s
        assert "  Bandwidth: " in result.stdout
        assert "Bus" not in result.stdout

    def test_v3_sweep_summary_fallback(self, manifest_on_disk):
        """results latest falls back to sweep_summary when raw_metrics absent."""
        result = self._invoke_latest_with_manifest(V3_MANIFEST_NO_RAW, manifest_on_disk)
        assert result.exit_code == 0
        assert "0.75" in result.stdout
        assert "5.25" in result.stdout  # 42.00 Gbps → GB/s

    def test_legacy_flat_metrics(self, manifest_on_disk):
        """results latest handles legacy flat metrics."""
        result = self._invoke_latest_with_manifest(LEGACY_MANIFEST, manifest_on_disk)
        assert result.exit_code == 0
        assert "5.67" in result.stdout
        assert "11.11" in result.stdout  # 88.88 Gbps → GB/s

    def test_no_metrics(self, manifest_on_disk):
        """results latest gracefully handles manifest without metrics."""
        result = self._invoke_latest_with_manifest(MANIFEST_NO_METRICS, manifest_on_disk)
        assert result.exit_code == 0
        assert "Latest:" in result.stdout

    def test_no_manifest_file(self):
        """results latest works when no manifest.json exists on disk."""
        with patch("fabricgym._results.ResultManager") as mgr_cls:
            mgr = Mock()
            run = _make_mock_run()  # default path is /nonexistent/path
            run.run_dir = Path("/nonexistent/path")
            mgr.get_latest_run.return_value = run
            mgr_cls.return_value = mgr

            result = runner.invoke(results_app, ["latest"])

        assert result.exit_code == 0
        assert "Latest:" in result.stdout


class TestResultsShow:
    """Test 'fabricgym results show' command."""

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_shows_auto_selection_message_with_multiple_runs(
        self, mock_manager_class, mock_protection_class
    ):
        """Test that auto-selection message shows when no args given."""
        mock_manager = Mock()

        # Mock the latest run
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        # Use actual Path object that doesn't exist
        mock_run.path = Path("/tmp/nonexistent/results/trial-a/2025-12-22T10-00-00")
        mock_run.get_all_tags.return_value = {}
        mock_run.metadata = {"id": 3, "timestamp": "2025-12-22T10-00-00"}
        mock_run.load_metadata.return_value = {"id": 3}
        mock_run.get_prometheus_timerange.return_value = None
        mock_run.load_manifest.return_value = None

        # Mock list_runs to return 3 total runs
        mock_run2 = Mock()
        mock_run3 = Mock()

        mock_manager.get_latest_run.return_value = mock_run
        mock_manager.list_runs.return_value = [mock_run, mock_run2, mock_run3]
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {}
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["show"])

        assert result.exit_code == 0
        assert "Auto-selected latest run" in result.stdout
        assert "2 other runs available" in result.stdout
        assert "fabricgym results list" in result.stdout

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_shows_auto_selection_message_with_single_run(
        self, mock_manager_class, mock_protection_class
    ):
        """Test auto-selection message when only one run exists."""
        mock_manager = Mock()

        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        # Use actual Path object that doesn't exist
        mock_run.path = Path("/tmp/nonexistent/results/trial-a/2025-12-22T10-00-00")
        mock_run.get_all_tags.return_value = {}
        mock_run.metadata = {"id": 1, "timestamp": "2025-12-22T10-00-00"}
        mock_run.load_metadata.return_value = {"id": 1}
        mock_run.get_prometheus_timerange.return_value = None
        mock_run.load_manifest.return_value = None

        mock_manager.get_latest_run.return_value = mock_run
        mock_manager.list_runs.return_value = [mock_run]  # Only one run
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {}
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["show"])

        assert result.exit_code == 0
        assert "Auto-selected latest run" in result.stdout
        assert "only run available" in result.stdout

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_no_auto_selection_message_when_timestamp_specified(
        self, mock_manager_class, mock_protection_class
    ):
        """Test that no auto-selection message shows when timestamp specified."""
        mock_manager = Mock()

        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.path = Path("/tmp/nonexistent/results/2025-12-22T10-00-00")
        mock_run.get_all_tags.return_value = {}
        mock_run.metadata = {"id": 1, "timestamp": "2025-12-22T10-00-00"}
        mock_run.load_metadata.return_value = {"id": 1}
        mock_run.get_prometheus_timerange.return_value = None
        mock_run.load_manifest.return_value = None

        mock_manager.get_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {}
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["show", "2025-12-22T10-00-00"])

        assert result.exit_code == 0
        assert "Auto-selected" not in result.stdout


class TestResultsAppStructure:
    """Test results app structure."""

    def test_results_app_has_commands(self):
        """Test that results app has registered commands."""
        result = runner.invoke(results_app, ["--help"])

        assert result.exit_code == 0
        # Core commands
        assert "list" in result.stdout
        assert "show" in result.stdout
        assert "latest" in result.stdout
        assert "path" in result.stdout
        # Management commands
        assert "protect" in result.stdout
        assert "unprotect" in result.stdout
        assert "clean" in result.stdout
        assert "query" in result.stdout


class TestResultsProtect:
    """Test 'fabricgym results protect' command."""

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_protect_run_successfully(self, mock_manager_class, mock_protection_class):
        """Test protecting a run by ID."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"id": 42}
        mock_run.load_metadata.return_value = {"id": 42}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["protect", "42", "--reason", "baseline"])

        assert result.exit_code == 0
        assert "Protected run #42" in result.stdout
        mock_protection.protect_run.assert_called_once()

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_protect_run_not_found(self, mock_manager_class, mock_protection_class):
        """Test protecting a non-existent run by ID."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.metadata = {"id": 1}
        mock_run.load_metadata.return_value = {"id": 1}

        mock_manager.list_runs.return_value = [mock_run]  # Only has ID 1
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(
            results_app,
            ["protect", "99"],  # ID 99 doesn't exist
        )

        assert result.exit_code == 1
        assert "Run not found" in result.stdout


class TestResultsQuery:
    """Test 'fabricgym results query' command."""

    @patch("fabricgym._results.query.ResultQuery")
    @patch("fabricgym._results.ResultManager")
    def test_query_with_tag_filter(self, mock_manager_class, mock_query_class):
        """Test querying with tag filter (experiment-as-tag)."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"git_sha": "abc123"}
        mock_run.get_all_tags.return_value = {"experiment": "trial-a", "fabric": "clos"}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_query = Mock()
        mock_query.filter_by_tags.return_value = [mock_run]
        mock_query_class.return_value = mock_query

        result = runner.invoke(results_app, ["query", "-t", "experiment=trial-a"])

        assert result.exit_code == 0
        mock_query.filter_by_tags.assert_called_once_with([mock_run], experiment="trial-a")

    @patch("fabricgym._results.query.ResultQuery")
    @patch("fabricgym._results.ResultManager")
    def test_query_no_results(self, mock_manager_class, mock_query_class):
        """Test query with no matching results."""
        mock_manager = Mock()
        mock_manager.list_runs.return_value = []
        mock_manager_class.return_value = mock_manager

        mock_query = Mock()
        mock_query.filter_by_tags.return_value = []
        mock_query_class.return_value = mock_query

        result = runner.invoke(results_app, ["query", "-t", "experiment=nonexistent"])

        assert result.exit_code == 0
        assert "No runs matching criteria" in result.stdout

    @patch("fabricgym._results.query.ResultQuery")
    @patch("fabricgym._results.ResultManager")
    def test_query_with_git_sha_filter(self, mock_manager_class, mock_query_class):
        """Test querying with git SHA filter."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"git_sha": "abc1234"}
        mock_run.get_all_tags.return_value = {}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_query = Mock()
        mock_query.filter_by_git_sha.return_value = [mock_run]
        mock_query_class.return_value = mock_query

        result = runner.invoke(results_app, ["query", "--git-sha", "abc1234"])

        assert result.exit_code == 0
        mock_query.filter_by_git_sha.assert_called_once_with([mock_run], "abc1234")

    @patch("fabricgym._results.query.ResultQuery")
    @patch("fabricgym._results.ResultManager")
    def test_query_with_prometheus_filter(self, mock_manager_class, mock_query_class):
        """Test querying with --with-prometheus filter."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"git_sha": None}
        mock_run.get_all_tags.return_value = {}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_query = Mock()
        mock_query.filter_with_prometheus_data.return_value = [mock_run]
        mock_query_class.return_value = mock_query

        result = runner.invoke(results_app, ["query", "--with-prometheus"])

        assert result.exit_code == 0
        mock_query.filter_with_prometheus_data.assert_called_once()

    @patch("fabricgym._results.query.ResultQuery")
    @patch("fabricgym._results.ResultManager")
    def test_query_with_tag_filters(self, mock_manager_class, mock_query_class):
        """Test querying with tag-based filters."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"git_sha": None}
        mock_run.get_all_tags.return_value = {"fabric": "clos", "hosts": 8}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_query = Mock()
        mock_query.filter_by_tags.return_value = [mock_run]
        mock_query_class.return_value = mock_query

        result = runner.invoke(results_app, ["query", "--tag", "fabric=clos", "--tag", "hosts=8"])

        assert result.exit_code == 0
        mock_query.filter_by_tags.assert_called_once_with([mock_run], fabric="clos", hosts=8)

    @patch("fabricgym._results.query.ResultQuery")
    @patch("fabricgym._results.ResultManager")
    def test_query_tag_boolean_coercion(self, mock_manager_class, mock_query_class):
        """Test that tag values are coerced to correct types."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"git_sha": None}
        mock_run.get_all_tags.return_value = {"smoke": True}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_query = Mock()
        mock_query.filter_by_tags.return_value = [mock_run]
        mock_query_class.return_value = mock_query

        result = runner.invoke(results_app, ["query", "--tag", "smoke=true"])

        assert result.exit_code == 0
        # "true" should be coerced to Python True
        mock_query.filter_by_tags.assert_called_once_with([mock_run], smoke=True)

    @patch("fabricgym._results.query.ResultQuery")
    @patch("fabricgym._results.ResultManager")
    def test_query_invalid_tag_format(self, mock_manager_class, mock_query_class):
        """Test query with invalid tag format (missing =)."""
        mock_manager = Mock()
        mock_manager.list_runs.return_value = []
        mock_manager_class.return_value = mock_manager

        mock_query = Mock()
        mock_query_class.return_value = mock_query

        result = runner.invoke(results_app, ["query", "--tag", "malformed_no_equals"])

        assert result.exit_code == 1
        assert "Invalid tag filter" in result.stdout


class TestResultsPath:
    """Test 'fabricgym results path' command."""

    @patch("fabricgym._results.ResultManager")
    def test_returns_path_with_timestamp(self, mock_manager_class):
        """Test path command with specific timestamp."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.path = Path("/results/runs/2025-12-22T10-00-00")

        mock_manager.get_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(results_app, ["path", "2025-12-22T10-00-00"])

        assert result.exit_code == 0
        mock_manager.get_run.assert_called_once_with("2025-12-22T10-00-00")

    @patch("fabricgym._results.ResultManager")
    def test_bare_invocation_returns_absolute_latest(self, mock_manager_class):
        """`results path` with no args returns absolute latest across experiments."""
        mock_run = Mock()
        mock_run.path = Path("/results/runs/2025-12-22T10-00-00/trial-a")
        mock_manager = Mock()
        mock_manager.get_latest_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(results_app, ["path"])

        assert result.exit_code == 0
        assert "/results/runs/2025-12-22T10-00-00/trial-a" in result.stdout
        mock_manager.get_latest_run.assert_called_once_with()

    @patch("fabricgym._results.ResultManager")
    def test_latest_keyword_returns_absolute_latest(self, mock_manager_class):
        """`results path latest` is an explicit synonym for bare invocation."""
        mock_run = Mock()
        mock_run.path = Path("/results/runs/2025-12-22T10-00-00/trial-a")
        mock_manager = Mock()
        mock_manager.get_latest_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(results_app, ["path", "latest"])

        assert result.exit_code == 0
        mock_manager.get_latest_run.assert_called_once_with()

    @patch("fabricgym._results.ResultManager")
    def test_returns_path_by_id(self, mock_manager_class):
        mock_run = Mock()
        mock_run.path = Path("/results/runs/2025-12-22T10-00-00/trial-a")
        mock_run.metadata = {"id": 42}
        mock_run.load_metadata.return_value = {"id": 42}
        mock_manager = Mock()
        # Force the slow path so the existing list_runs stub is what
        # serves the request — the index-only fast path returns None.
        mock_manager.lookup_by_id_indexed_only.return_value = None
        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(results_app, ["path", "--id", "42"])

        assert result.exit_code == 0
        assert "/results/runs/2025-12-22T10-00-00/trial-a" in result.stdout

    @patch("fabricgym._results.ResultManager")
    def test_exits_nonzero_when_no_runs(self, mock_manager_class):
        mock_manager = Mock()
        mock_manager.get_latest_run.return_value = None
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(results_app, ["path"])

        assert result.exit_code == 1


class TestResultsLatest:
    """Test 'fabricgym results latest' command."""

    @patch("fabricgym._results.ResultManager")
    def test_latest_shows_run_info(self, mock_manager_class):
        """Test that latest shows run information."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir = Path("/results/runs/2025-12-22T10-00-00")
        mock_run.path = Path("/nonexistent/path")  # Non-existent to avoid manifest loading
        mock_run.experiment = "trial-a"
        mock_run.get_all_tags.return_value = {"fabric": "clos", "hosts": 8}
        mock_run.metadata = {"id": 5, "git_sha": "abc1234"}

        mock_manager.get_latest_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(results_app, ["latest"])

        assert result.exit_code == 0
        assert "2025-12-22T10-00-00" in result.stdout
        mock_manager.get_latest_run.assert_called_once_with()

    @patch("fabricgym._results.ResultManager")
    def test_latest_no_runs_found(self, mock_manager_class):
        """Test latest when no runs exist."""
        mock_manager = Mock()
        mock_manager.get_latest_run.return_value = None
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(results_app, ["latest"])

        assert result.exit_code == 0  # Returns normally with message
        assert "No runs found" in result.stdout


class TestResultsClean:
    """Test 'fabricgym results clean' command."""

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_clean_requires_confirmation(self, mock_manager_class, mock_protection_class):
        """Test that clean requires confirmation by default."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"id": 1}
        mock_run.load_metadata.return_value = {"id": 1}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {}
        mock_protection_class.return_value = mock_protection

        # Invoke without --force, answer "n" to confirmation
        result = runner.invoke(results_app, ["clean"], input="n\n")

        assert result.exit_code == 0
        assert "Aborted" in result.stdout or "Delete these runs?" in result.stdout

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_clean_with_force_skips_confirmation(self, mock_manager_class, mock_protection_class):
        """Test that --force skips confirmation."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"id": 1}
        mock_run.load_metadata.return_value = {"id": 1}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager.delete_all_runs.return_value = (1, [])
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {}
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["clean", "--force"])

        assert result.exit_code == 0
        assert "Deleted" in result.stdout

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_clean_skips_protected_by_default(self, mock_manager_class, mock_protection_class):
        """Test that clean skips protected runs by default."""
        mock_manager = Mock()

        mock_run1 = Mock()
        mock_run1.run_dir.name = "2025-12-22T10-00-00"
        mock_run1.experiment = "trial-a"
        mock_run1.metadata = {"id": 1}
        mock_run1.load_metadata.return_value = {"id": 1}

        mock_run2 = Mock()
        mock_run2.run_dir.name = "2025-12-22T11-00-00"
        mock_run2.experiment = "trial-a"
        mock_run2.metadata = {"id": 2}
        mock_run2.load_metadata.return_value = {"id": 2}

        mock_manager.list_runs.return_value = [mock_run1, mock_run2]
        mock_manager.delete_all_runs.return_value = (1, ["run2"])
        mock_manager_class.return_value = mock_manager

        # Mock protection - run2 is protected
        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {
            ("2025-12-22T11-00-00", "trial-a"): ["baseline"]
        }
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["clean", "--force"])

        assert result.exit_code == 0
        assert "Protected" in result.stdout or "protected" in result.stdout.lower()

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_clean_all_deletes_protected(self, mock_manager_class, mock_protection_class):
        """Test that clean --all deletes protected runs."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"id": 1}
        mock_run.load_metadata.return_value = {"id": 1}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager.delete_all_runs.return_value = (1, [])
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.get_all_protected_runs.return_value = {
            ("2025-12-22T10-00-00", "trial-a"): ["baseline"]
        }
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["clean", "--all", "--force"])

        assert result.exit_code == 0
        mock_manager.delete_all_runs.assert_called_once_with(ignore_protection=True)


class TestResultsUnprotect:
    """Test 'fabricgym results unprotect' command."""

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_unprotect_run_successfully(self, mock_manager_class, mock_protection_class):
        """Test unprotecting a run by ID."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"id": 42}
        mock_run.load_metadata.return_value = {"id": 42}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.unprotect_run.return_value = True
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["unprotect", "42"])

        assert result.exit_code == 0
        assert "Unprotected run #42" in result.stdout
        mock_protection.unprotect_run.assert_called_once_with(mock_run)

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_unprotect_run_not_found(self, mock_manager_class, mock_protection_class):
        """Test unprotecting a non-existent run by ID."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.metadata = {"id": 1}
        mock_run.load_metadata.return_value = {"id": 1}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["unprotect", "99"])

        assert result.exit_code == 1
        assert "Run not found" in result.stdout

    @patch("fabricgym._results.protection.ProtectionManager")
    @patch("fabricgym._results.ResultManager")
    def test_unprotect_run_was_not_protected(self, mock_manager_class, mock_protection_class):
        """Test unprotecting a run that wasn't protected."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.run_dir.name = "2025-12-22T10-00-00"
        mock_run.experiment = "trial-a"
        mock_run.metadata = {"id": 42}
        mock_run.load_metadata.return_value = {"id": 42}

        mock_manager.list_runs.return_value = [mock_run]
        mock_manager_class.return_value = mock_manager

        mock_protection = Mock()
        mock_protection.unprotect_run.return_value = False
        mock_protection_class.return_value = mock_protection

        result = runner.invoke(results_app, ["unprotect", "42"])

        assert result.exit_code == 0
        assert "was not protected" in result.stdout


class TestResultsRetag:
    """Test 'fabricgym results retag' command."""

    @patch("fabricgym._results.ResultManager")
    def test_retag_merge_tags(self, mock_manager_class, tmp_path):
        """Test merging new tags with existing tags."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.path = tmp_path

        # Write manifest with existing tags
        manifest = {"tags": {"fabric": "clos", "hosts": 4}, "metrics": {}}
        (tmp_path / "manifest.json").write_text(json.dumps(manifest))

        mock_manager.get_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(
            results_app,
            ["retag", "2025-12-22T10-00-00", "--tags", "hosts=8,region=us-east"],
        )

        assert result.exit_code == 0
        assert "Updated tags" in result.stdout

        # Verify merged tags on disk
        with open(tmp_path / "manifest.json") as f:
            updated = json.load(f)

        assert updated["tags"]["fabric"] == "clos"  # preserved
        assert updated["tags"]["hosts"] == 8  # updated
        assert updated["tags"]["region"] == "us-east"  # added

    @patch("fabricgym._results.ResultManager")
    def test_retag_replace_tags(self, mock_manager_class, tmp_path):
        """Test replacing all tags."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.path = tmp_path

        manifest = {"tags": {"fabric": "clos", "hosts": 4}, "metrics": {}}
        (tmp_path / "manifest.json").write_text(json.dumps(manifest))

        mock_manager.get_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(
            results_app,
            ["retag", "2025-12-22T10-00-00", "--tags", "newkey=newval", "--replace"],
        )

        assert result.exit_code == 0
        assert "Replacing" in result.stdout

        with open(tmp_path / "manifest.json") as f:
            updated = json.load(f)

        # Old tags should be gone
        assert "fabric" not in updated["tags"]
        assert "hosts" not in updated["tags"]
        assert updated["tags"]["newkey"] == "newval"

    @patch("fabricgym._results.ResultManager")
    def test_retag_run_not_found(self, mock_manager_class):
        """Test retag when run is not found."""
        mock_manager = Mock()
        mock_manager.get_run.return_value = None
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(
            results_app,
            ["retag", "2025-12-22T10-00-00", "--tags", "key=val"],
        )

        assert result.exit_code == 1
        assert "Run not found" in result.stdout

    @patch("fabricgym._results.ResultManager")
    def test_retag_no_manifest(self, mock_manager_class, tmp_path):
        """Test retag when manifest file doesn't exist."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.path = tmp_path  # No manifest.json in this dir

        mock_manager.get_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(
            results_app,
            ["retag", "2025-12-22T10-00-00", "--tags", "key=val"],
        )

        assert result.exit_code == 1
        assert "Manifest not found" in result.stdout

    @patch("fabricgym._results.ResultManager")
    def test_retag_integer_values_parsed(self, mock_manager_class, tmp_path):
        """Test that integer tag values are parsed correctly."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.path = tmp_path

        manifest = {"tags": {}, "metrics": {}}
        (tmp_path / "manifest.json").write_text(json.dumps(manifest))

        mock_manager.get_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(
            results_app,
            ["retag", "2025-12-22T10-00-00", "--tags", "hosts=8,gpus=4"],
        )

        assert result.exit_code == 0

        with open(tmp_path / "manifest.json") as f:
            updated = json.load(f)

        assert updated["tags"]["hosts"] == 8
        assert updated["tags"]["gpus"] == 4

    @patch("fabricgym._results.ResultManager")
    def test_retag_skips_malformed_entries(self, mock_manager_class, tmp_path):
        """Test that tag entries without = are silently skipped."""
        mock_manager = Mock()
        mock_run = Mock()
        mock_run.path = tmp_path

        manifest = {"tags": {}, "metrics": {}}
        (tmp_path / "manifest.json").write_text(json.dumps(manifest))

        mock_manager.get_run.return_value = mock_run
        mock_manager_class.return_value = mock_manager

        result = runner.invoke(
            results_app,
            ["retag", "2025-12-22T10-00-00", "--tags", "valid=yes,malformed_no_equals"],
        )

        assert result.exit_code == 0

        with open(tmp_path / "manifest.json") as f:
            updated = json.load(f)

        # valid entry is kept, malformed entry is silently skipped
        assert updated["tags"]["valid"] == "yes"
        assert "malformed_no_equals" not in updated["tags"]


class TestBuildTimeseriesSummary:
    """Test _build_timeseries_summary helper."""

    def test_returns_none_when_file_missing(self, tmp_path):
        from fabricgym._cli.results import _build_timeseries_summary

        assert _build_timeseries_summary(tmp_path) is None

    def test_numeric_epoch_ms_timestamps(self, tmp_path):
        """Timestamps stored as int64 epoch milliseconds (the real-world format)."""
        import pandas as pd

        from fabricgym._cli.results import _build_timeseries_summary

        df = pd.DataFrame(
            {
                "metric": [
                    "gnmi_interface_in_octets",
                    "gnmi_interface_in_octets",
                    "gnmi_interface_out_octets",
                    "port_speed",
                ],
                "timestamp": [1000000, 1060000, 1000000, 1060000],
                "value": [100.0, 200.0, 1.0, 10000.0],
                "node": ["leaf1", "leaf1", "leaf1", "leaf1"],
            }
        )
        df.to_parquet(tmp_path / "timeseries.parquet")

        result = _build_timeseries_summary(tmp_path)

        assert result is not None
        assert result["rows"] == 4
        assert result["time_span_seconds"] == 60.0
        assert result["nodes"] == ["leaf1"]
        assert result["sources"]["gnmic"]["metric_count"] == 2
        assert result["sources"]["other"]["metrics"] == ["port_speed"]

    def test_datetime_timestamps(self, tmp_path):
        """Timestamps stored as pandas datetime (alternative format)."""
        import pandas as pd

        from fabricgym._cli.results import _build_timeseries_summary

        df = pd.DataFrame(
            {
                "metric": ["gnmi_interface_in_octets", "gnmi_interface_in_octets"],
                "timestamp": pd.to_datetime(["2026-01-01 00:00:00", "2026-01-01 00:01:00"]),
                "value": [100.0, 200.0],
                "node": ["leaf1", "leaf1"],
            }
        )
        df.to_parquet(tmp_path / "timeseries.parquet")

        result = _build_timeseries_summary(tmp_path)

        assert result is not None
        assert result["time_span_seconds"] == 60.0

    def test_multiple_sources_and_nodes(self, tmp_path):
        """Metrics from multiple sources across multiple nodes."""
        import pandas as pd

        from fabricgym._cli.results import _build_timeseries_summary

        df = pd.DataFrame(
            {
                "metric": [
                    "gnmi_interface_in_octets",
                    "gnmi_interface_out_octets",
                    "gnmi_interface_in_pkts",
                    "unknown_metric",
                ],
                "timestamp": [1000000, 1000000, 1000000, 1000000],
                "value": [1.0, 2.0, 3.0, 4.0],
                "node": ["leaf1", "leaf2", "spine1", "leaf1"],
            }
        )
        df.to_parquet(tmp_path / "timeseries.parquet")

        result = _build_timeseries_summary(tmp_path)

        assert result["sources"]["gnmic"]["metric_count"] == 3
        assert result["sources"]["other"]["metric_count"] == 1
        assert result["sources"]["other"]["description"] == ""
        assert sorted(result["nodes"]) == ["leaf1", "leaf2", "spine1"]

    def test_empty_dataframe(self, tmp_path):
        """Handles empty parquet file gracefully."""
        import pandas as pd

        from fabricgym._cli.results import _build_timeseries_summary

        df = pd.DataFrame({"metric": [], "timestamp": [], "value": [], "node": []})
        df.to_parquet(tmp_path / "timeseries.parquet")

        result = _build_timeseries_summary(tmp_path)

        assert result is not None
        assert result["rows"] == 0
        assert result["sources"] == {}
        assert result["time_span_seconds"] is None


def test_results_serve_is_gone():
    result = runner.invoke(results_app, ["serve"])
    assert result.exit_code == 2
    assert "No such command" in result.output


def test_results_clean_compare_is_gone(tmp_path, monkeypatch):
    from fabricgym.testing import finished_run

    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path))
    run_dir = finished_run(tmp_path / "runs", "2026-10-01T10-00-00")
    render = tmp_path / "reports" / "_compare" / "d1" / "r.html"
    render.parent.mkdir(parents=True)
    render.write_text("x")
    result = runner.invoke(results_app, ["clean", "--compare", "--force"])
    assert result.exit_code == 2
    assert render.exists()
    assert run_dir.exists()


def _snapshot(root: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_clean_all_leaves_unknown_results_root_dirs(tmp_path, monkeypatch):
    from fabricgym.testing import finished_run

    monkeypatch.setenv("FABRICGYM_RESULTS_ROOT", str(tmp_path))
    runs = tmp_path / "runs"
    run_dirs = [
        finished_run(runs, "2026-10-01T10-00-00"),
        finished_run(runs, "2026-10-01T11-00-00"),
    ]
    foreign = [
        tmp_path / ".viewer" / "compare" / "d1",
        tmp_path / "reports" / "_compare" / "d2",
    ]
    for tree in foreign:
        tree.mkdir(parents=True)
        (tree / "r.html").write_text("<html>cache</html>")
        (tree / "data.bin").write_bytes(b"\x00\x01cache")
    before = [_snapshot(tree) for tree in foreign]
    assert all(before)

    result = runner.invoke(results_app, ["clean", "--all", "--force"])

    assert result.exit_code == 0, result.output
    assert not any(d.exists() for d in run_dirs)
    assert [_snapshot(tree) for tree in foreign] == before


class TestResultsShowTelemetry:
    """`results show` renders the manifest's telemetry block."""

    def _show(self, tmp_path: Path, manifest: dict | None) -> str:
        if manifest is not None:
            (tmp_path / "manifest.json").write_text(json.dumps(manifest))
        run = _make_mock_run(path=tmp_path)
        with (
            patch("fabricgym._results.ResultManager") as manager_class,
            patch("fabricgym._results.protection.ProtectionManager") as protection_class,
        ):
            manager_class.return_value.get_latest_run.return_value = run
            manager_class.return_value.list_runs.return_value = [run]
            protection_class.return_value.get_all_protected_runs.return_value = {}
            result = runner.invoke(results_app, ["show"], terminal_width=200)
        assert result.exit_code == 0, result.stdout
        return result.stdout

    def test_disabled_run_is_unmonitored(self, tmp_path: Path) -> None:
        out = self._show(tmp_path, {"telemetry": {"status": "disabled"}})
        assert "Telemetry:" in out
        assert "unmonitored" in out

    def test_failed_run_names_unrecorded_nodes(self, tmp_path: Path) -> None:
        manifest = {
            "telemetry": {
                "status": "failed",
                "expected": {"nodes": {"gnmi": ["s1", "l1"], "netdev": ["h1"]}, "workload": []},
                "recorded": {"gnmi": ["s1"], "netdev": ["h1"]},
                "workload_recorded": {},
            }
        }
        out = self._show(tmp_path, manifest)
        assert "status: failed" in out
        assert "gnmi: recorded 1 of 2 expected nodes; unrecorded: l1" in out
        assert "netdev: recorded 1 of 1 expected nodes" in out

    def test_failed_run_names_nodes_that_stopped_mid_run(self, tmp_path: Path) -> None:
        manifest = {
            "telemetry": {
                "status": "failed",
                "expected": {"nodes": {"gnmi": ["s1", "s2"]}, "workload": []},
                "recorded": {"gnmi": ["s1", "s2"]},
                "workload_recorded": {},
                "stopped_mid_run": {"gnmi": ["s2"]},
            }
        }
        out = self._show(tmp_path, manifest)
        assert "gnmi: recorded 2 of 2 expected nodes; stopped mid-run: s2" in out

    def test_failed_run_shows_a_read_back_error(self, tmp_path: Path) -> None:
        manifest = {
            "telemetry": {
                "status": "failed",
                "expected": {"nodes": {"gnmi": ["s1"]}, "workload": []},
                "recorded": {},
                "workload_recorded": {},
                "error": "Could not read back what telemetry source gnmi recorded: down",
            }
        }
        out = self._show(tmp_path, manifest)
        assert "error: Could not read back what telemetry source gnmi recorded: down" in out
        assert "gnmi: 1 expected nodes; not read back" in out
        assert "unrecorded" not in out

    def test_absent_block_shows_no_telemetry_section(self, tmp_path: Path) -> None:
        out = self._show(tmp_path, {"metrics": {}})
        assert "Telemetry:" not in out


def test_workload_metrics_has_no_ideal_fields():
    from fabricgym._domain.results import WorkloadMetrics

    assert "ideal_ratio" not in WorkloadMetrics.model_fields
    assert "ideal_time_seconds" not in WorkloadMetrics.model_fields
    # The model ignores unknown keys, so an old payload still loads without them.
    loaded = WorkloadMetrics(jct_seconds=1.0, ideal_ratio=1.1, ideal_time_seconds=0.9)
    assert not hasattr(loaded, "ideal_ratio")


@patch("fabricgym._results.protection.ProtectionManager")
@patch("fabricgym._results.ResultManager")
def test_old_incast_run_still_lists(mock_manager_class, mock_protection_class):
    run = _make_mock_run(manifest={**V3_MANIFEST, "workload": "incast"})
    mock_manager = Mock()
    mock_manager.top_runs_by_id.return_value = ([run], 1)
    mock_manager_class.return_value = mock_manager
    mock_protection_class.return_value.get_all_protected_runs.return_value = {}

    result = runner.invoke(results_app, ["list"])

    assert result.exit_code == 0
    assert "2025-12-22T10-00-00" in result.stdout
