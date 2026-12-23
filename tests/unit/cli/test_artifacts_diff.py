"""Tests for fabricgym artifacts diff."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pandas as pd
import pytest
from typer.testing import CliRunner

from fabricgym._cli.main import app

_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")


def test_artifacts_diff_command_exists() -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["artifacts", "diff", "--help"])
    assert result.exit_code == 0
    # Strip ANSI styling: when rich colorizes the help, each dash of
    # ``--metric`` is wrapped in its own SGR escape, so the literal
    # substring is absent from the raw output. The test must not depend
    # on whether color is enabled (it varies by TTY/order).
    assert "--metric" in _ANSI_SGR.sub("", result.stdout)


@pytest.fixture
def fake_plugin_with_diff():
    """Register a fake plugin with one DiffSpec."""
    from fabricgym._domain.visualization import DiffSpec
    from fabricgym._domain.workloads.registry import WorkloadDefinition, default_registry

    defn = WorkloadDefinition(
        vendor="vendor",
        name="diffable",
        description="Fake diffable workload",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,
        diff_specs=[
            DiffSpec(
                source_key="qp",
                group_by=["Source Rank", "Destination Rank"],
                label_template="rank {Source Rank} → {Destination Rank}",
            ),
        ],
    )
    default_registry.register(defn)
    yield defn
    default_registry._workloads.pop(defn.qualified_name, None)


def _make_diffable_run(
    run_dir: Path, qp_rows: list[dict], workload_alias: str = "diffable"
) -> None:
    artifacts = run_dir / "artifacts"
    artifacts.mkdir()
    pd.DataFrame(qp_rows).to_csv(artifacts / "single_qp.csv", index=False)
    (run_dir / "manifest.json").write_text(
        json.dumps({"topology": {"name": "t"}, "tags": {"workload": workload_alias}})
    )


def test_compute_diff_pivots_on_diffspec_group_by(tmp_path, fake_plugin_with_diff):
    from fabricgym._cli.artifacts_diff_impl import compute_diff

    a = tmp_path / "a"
    a.mkdir()
    b = tmp_path / "b"
    b.mkdir()
    _make_diffable_run(
        a,
        [
            {"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 100},
            {"Source Rank": 0, "Destination Rank": 2, "CNP Tx": 200},
        ],
    )
    _make_diffable_run(
        b,
        [
            {"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 50},
            {"Source Rank": 0, "Destination Rank": 2, "CNP Tx": 10},
        ],
    )

    df = compute_diff(a, b, metric="CNP Tx")
    assert {"label", "value_a", "value_b", "delta", "pct_change"}.issubset(df.columns)
    row = df[df["label"] == "rank 0 → 1"].iloc[0]
    assert row["delta"] == -50
    assert row["pct_change"] == pytest.approx(-50.0)


def test_compute_diff_raises_when_metric_not_in_any_csv(tmp_path, fake_plugin_with_diff):
    from fabricgym._cli.artifacts_diff_impl import compute_diff

    a = tmp_path / "a"
    a.mkdir()
    b = tmp_path / "b"
    b.mkdir()
    _make_diffable_run(a, [{"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 1}])
    _make_diffable_run(b, [{"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 1}])

    with pytest.raises(ValueError, match="bogus"):
        compute_diff(a, b, metric="bogus")


def test_compute_diff_raises_when_runs_use_different_plugins(tmp_path, fake_plugin_with_diff):
    from fabricgym._cli.artifacts_diff_impl import compute_diff

    a = tmp_path / "a"
    a.mkdir()
    b = tmp_path / "b"
    b.mkdir()
    _make_diffable_run(a, [{"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 1}])
    _make_diffable_run(
        b, [{"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 1}], workload_alias="traffic"
    )

    with pytest.raises(ValueError, match="same plugin"):
        compute_diff(a, b, metric="CNP Tx")


def test_artifacts_diff_cli_emits_table(tmp_path, monkeypatch, fake_plugin_with_diff):
    a = tmp_path / "run_a"
    a.mkdir()
    b = tmp_path / "run_b"
    b.mkdir()
    _make_diffable_run(a, [{"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 100}])
    _make_diffable_run(b, [{"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 50}])

    class FakeRun:
        def __init__(self, p: Path) -> None:
            self.path = p

    def fake_resolve(rid: int):
        return FakeRun(a if rid == 1 else b)

    monkeypatch.setattr("fabricgym._cli.resolve_run_by_id", fake_resolve)
    monkeypatch.setattr("fabricgym._cli.artifacts.resolve_run_by_id", fake_resolve, raising=False)

    runner = CliRunner()
    result = runner.invoke(app, ["artifacts", "diff", "1", "2", "--metric", "CNP Tx"])
    assert result.exit_code == 0, result.output
    assert "rank 0 → 1" in result.output
    assert "-50" in result.output


def test_artifacts_diff_cli_json(tmp_path, monkeypatch, fake_plugin_with_diff):
    a = tmp_path / "run_a"
    a.mkdir()
    b = tmp_path / "run_b"
    b.mkdir()
    _make_diffable_run(a, [{"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 100}])
    _make_diffable_run(b, [{"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 50}])

    class FakeRun:
        def __init__(self, p: Path) -> None:
            self.path = p

    monkeypatch.setattr(
        "fabricgym._cli.resolve_run_by_id",
        lambda rid: FakeRun(a if rid == 1 else b),
    )
    monkeypatch.setattr(
        "fabricgym._cli.artifacts.resolve_run_by_id",
        lambda rid: FakeRun(a if rid == 1 else b),
        raising=False,
    )

    runner = CliRunner()
    result = runner.invoke(app, ["artifacts", "diff", "1", "2", "--metric", "CNP Tx", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["metric"] == "CNP Tx"
    assert payload["rows"][0]["delta"] == -50


@pytest.fixture
def fake_plugin_with_extras():
    """Register a fake plugin whose DiffSpec declares extra_groupings."""
    from fabricgym._domain.visualization import DiffSpec
    from fabricgym._domain.workloads.registry import WorkloadDefinition, default_registry

    defn = WorkloadDefinition(
        vendor="vendor",
        name="sweepable",
        description="Fake plugin with extra groupings for sweep slicing",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,
        diff_specs=[
            DiffSpec(
                source_key="qp",
                group_by=["Source Rank", "Destination Rank"],
                label_template="rank {Source Rank} → {Destination Rank}",
                extra_groupings={
                    "data-size": "Data size (B)",
                    "collective": "Collective",
                },
            ),
        ],
    )
    default_registry.register(defn)
    yield defn
    default_registry._workloads.pop(defn.qualified_name, None)


def _make_sweep_run(run_dir: Path, qp_rows: list[dict], alias: str = "sweepable") -> None:
    artifacts = run_dir / "artifacts"
    artifacts.mkdir()
    pd.DataFrame(qp_rows).to_csv(artifacts / "single_qp.csv", index=False)
    (run_dir / "manifest.json").write_text(
        json.dumps({"topology": {"name": "t"}, "tags": {"workload": alias}})
    )


def test_compute_diff_with_by_extra_slices_on_extra_column(tmp_path, fake_plugin_with_extras):
    """--by-extra appends the resolved column to group_by + labels the rows."""
    from fabricgym._cli.artifacts_diff_impl import compute_diff

    a = tmp_path / "a"
    a.mkdir()
    b = tmp_path / "b"
    b.mkdir()
    rows_a = [
        {"Source Rank": 0, "Destination Rank": 1, "Data size (B)": 1024, "CNP Tx": 100},
        {"Source Rank": 0, "Destination Rank": 1, "Data size (B)": 2048, "CNP Tx": 200},
    ]
    rows_b = [
        {"Source Rank": 0, "Destination Rank": 1, "Data size (B)": 1024, "CNP Tx": 50},
        {"Source Rank": 0, "Destination Rank": 1, "Data size (B)": 2048, "CNP Tx": 150},
    ]
    _make_sweep_run(a, rows_a)
    _make_sweep_run(b, rows_b)

    df = compute_diff(a, b, metric="CNP Tx", by_extra="data-size")

    # Two rows: one per data size, each with the (rank, data-size) label
    assert len(df) == 2
    labels = set(df["label"])
    assert "rank 0 → 1 (data-size=1024)" in labels
    assert "rank 0 → 1 (data-size=2048)" in labels
    row_1024 = df[df["label"] == "rank 0 → 1 (data-size=1024)"].iloc[0]
    assert row_1024["delta"] == -50


def test_compute_diff_raises_on_unknown_by_extra(tmp_path, fake_plugin_with_extras):
    """A bogus --by-extra slug raises ValueError listing the valid slugs."""
    from fabricgym._cli.artifacts_diff_impl import compute_diff

    a = tmp_path / "a"
    a.mkdir()
    b = tmp_path / "b"
    b.mkdir()
    _make_sweep_run(a, [{"Source Rank": 0, "Destination Rank": 1, "Data size (B)": 1, "CNP Tx": 1}])
    _make_sweep_run(b, [{"Source Rank": 0, "Destination Rank": 1, "Data size (B)": 1, "CNP Tx": 1}])

    with pytest.raises(ValueError, match=r"unknown --by-extra.*Valid.*data-size"):
        compute_diff(a, b, metric="CNP Tx", by_extra="datasize")


def test_list_extras_returns_slug_map(tmp_path, fake_plugin_with_extras):
    """list_extras(path) returns {source_key: {slug: column}}."""
    from fabricgym._cli.artifacts_diff_impl import list_extras

    a = tmp_path / "a"
    a.mkdir()
    _make_sweep_run(a, [{"Source Rank": 0, "Destination Rank": 1, "Data size (B)": 1, "CNP Tx": 1}])

    extras = list_extras(a)

    assert extras == {
        "qp": {"data-size": "Data size (B)", "collective": "Collective"},
    }


def test_artifacts_diff_cli_list_extras_needs_only_id_a(
    tmp_path, monkeypatch, fake_plugin_with_extras
):
    """--list-extras short-circuits before id_b/--metric, so neither is required."""
    a = tmp_path / "a"
    a.mkdir()
    _make_sweep_run(a, [{"Source Rank": 0, "Destination Rank": 1, "Data size (B)": 1, "CNP Tx": 1}])

    class FakeRun:
        def __init__(self, p: Path) -> None:
            self.path = p

    monkeypatch.setattr("fabricgym._cli.resolve_run_by_id", lambda rid: FakeRun(a))
    monkeypatch.setattr(
        "fabricgym._cli.artifacts.resolve_run_by_id", lambda rid: FakeRun(a), raising=False
    )

    runner = CliRunner()
    result = runner.invoke(app, ["artifacts", "diff", "1", "--list-extras"])
    assert result.exit_code == 0, result.output
    assert "data-size" in result.output


def test_compute_diff_warns_when_run_has_multiple_trials(tmp_path, fake_plugin_with_diff):
    """Sweep runs that emit multiple trials should fire a UserWarning naming the
    skipped trial tags so silent partial diffs don't go unnoticed."""
    from fabricgym._cli.artifacts_diff_impl import compute_diff

    a = tmp_path / "a"
    a.mkdir()
    b = tmp_path / "b"
    b.mkdir()
    _make_diffable_run(a, [{"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 100}])
    _make_diffable_run(b, [{"Source Rank": 0, "Destination Rank": 1, "CNP Tx": 50}])

    # Manually inject a second trial declaration into run A's manifest to
    # simulate a sweep. The second trial's CSV doesn't need to exist — the
    # warning fires on trial count, not file presence.
    manifest = json.loads((a / "manifest.json").read_text())
    manifest["artifacts"] = {
        "plugins": {
            "vendor.diffable": {
                "schema_version": "1.0.0",
                "trials": [
                    {"tag": "single", "files": {"qp": "artifacts/single_qp.csv"}},
                    {"tag": "size_b", "files": {"qp": "artifacts/size_b_qp.csv"}},
                ],
            }
        }
    }
    (a / "manifest.json").write_text(json.dumps(manifest))

    with pytest.warns(UserWarning, match=r"2 trials.*size_b"):
        compute_diff(a, b, metric="CNP Tx")
