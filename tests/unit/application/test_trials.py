"""Unit tests for the run_trials() façade."""

import json

import pytest
import structlog.testing

from fabricgym._application.exceptions import WorkloadError
from fabricgym._application.trials import TrialRunResult, TrialStats, run_trials
from fabricgym._domain.fabric.deployed import (
    DeployedTopology,
)
from fabricgym._domain.results import RunResults, WorkloadMetrics
from fabricgym._infrastructure.storage.filesystem import FileSystemRepository
from fabricgym._infrastructure.workloads.callback import QUALIFIED_NAME
from fabricgym._infrastructure.workloads.process_log import WorkloadResult
from tests.unit.application.helpers import minimal_deployed

pytestmark = pytest.mark.unit


@pytest.fixture
def topology() -> DeployedTopology:
    return minimal_deployed("trials-unit")


def test_run_trials_end_to_end_in_memory(topology):
    calls = {"n": 0}

    def trial():
        calls["n"] += 1
        return {"jct_seconds": 0.010 + 0.001 * calls["n"], "convergence_ms": 100.0}

    run = run_trials(trial, topology=topology, repetitions=3)

    assert calls["n"] == 3
    assert isinstance(run, TrialRunResult)
    assert isinstance(run.results, RunResults)
    assert run.results.metrics.jct_seconds == pytest.approx(0.012)
    assert run.results.metrics.fct_samples == pytest.approx([0.011, 0.012, 0.013])

    stats = run.stats["convergence_ms"]
    assert isinstance(stats, TrialStats)
    assert stats.n == 3
    assert stats.mean == pytest.approx(100.0)
    assert stats.median == pytest.approx(100.0)
    assert stats.data_quality == "OK"
    assert stats.ci_95_upper >= stats.mean >= stats.ci_95_lower
    assert run.samples["jct_seconds"] == pytest.approx([0.011, 0.012, 0.013])


def test_stats_also_persisted_in_manifest_artifacts(topology):
    run = run_trials(lambda: {"jct_seconds": 1.0}, topology=topology, repetitions=2)

    block = run.results.artifacts["plugins"][QUALIFIED_NAME]
    assert block["trial_stats"]["jct_seconds"]["mean"] == pytest.approx(1.0)
    assert block["trials"] == 2


def test_workload_knobs_reach_the_runner(topology):
    calls = {"n": 0}

    def trial():
        calls["n"] += 1
        return {"jct_seconds": 1.0}

    run_trials(
        trial,
        topology=topology,
        repetitions=5,
        adaptive_sampling=True,
        cv_threshold=10.0,
        max_repetitions=50,
    )
    # Constant samples -> adaptive loop stops at the 5-trial minimum.
    assert calls["n"] == 5


def test_tags_and_name_reach_results(topology):
    run = run_trials(
        lambda: {"jct_seconds": 1.0},
        topology=topology,
        repetitions=1,
        name="my-trials",
        tags={"study": "smoke"},
    )
    assert run.results.run_name == "my-trials"
    assert run.results.tags["study"] == "smoke"


def test_no_storage_means_no_manifest_on_disk(tmp_path, monkeypatch, topology):
    monkeypatch.chdir(tmp_path)
    run_trials(lambda: {"jct_seconds": 1.0}, topology=topology, repetitions=1)
    assert list(tmp_path.iterdir()) == []


def test_trials_run_exposes_artifact_handles(tmp_path, topology):
    def trial(ctx):
        ctx.save_artifact(f"probe-rep{ctx.repetition}", b"data")
        return {"jct_seconds": 1.0}

    run = run_trials(
        trial, topology=topology, repetitions=2, artifact_staging_dir=tmp_path / "staging"
    )

    assert set(run.artifacts) == {"probe-rep0", "probe-rep1"}
    assert run.artifacts["probe-rep0"].read_bytes() == b"data"
    assert run.artifacts["probe-rep0"].path == tmp_path / "staging" / "probe-rep0.bin"


def test_artifact_paths_land_in_manifest_as_strings(tmp_path, topology):
    def trial(ctx):
        ctx.save_artifact("probe", b"data")
        return {"jct_seconds": 1.0}

    run = run_trials(
        trial, topology=topology, repetitions=1, artifact_staging_dir=tmp_path / "staging"
    )

    files = run.results.artifacts["plugins"][QUALIFIED_NAME]["artifact_files"]
    assert set(files) == {"probe"}
    # Manifest values must be JSON-serializable plain strings, never Path.
    assert all(type(value) is str for value in files.values())
    assert files["probe"] == str(run.artifacts["probe"].path)


def test_duplicate_artifact_name_across_repetitions_fails(tmp_path, topology):
    def trial(ctx):
        ctx.save_artifact("probe", b"data")
        return {"jct_seconds": 1.0}

    with pytest.raises(WorkloadError, match="already saved"):
        run_trials(
            trial, topology=topology, repetitions=2, artifact_staging_dir=tmp_path / "staging"
        )


def test_zero_arg_callables_unchanged(tmp_path, topology):
    run = run_trials(
        lambda: {"jct_seconds": 1.0},
        topology=topology,
        repetitions=1,
        artifact_staging_dir=tmp_path / "staging",
    )
    assert run.artifacts == {}
    assert run.results.artifacts["plugins"][QUALIFIED_NAME]["artifact_files"] == {}
    assert not (tmp_path / "staging").exists()  # never created for a zero-arg trial


# --- run-dir lifecycle for filesystem storage ---------------------------
#
# The CLI wraps every run in a RunScope: the run directory is preallocated
# before the workload starts, artifacts and plugin-private files live inside
# it, and a run that dies before committing a manifest is either rmdir'd
# (empty) or moved to results/debug/ (has content). These assert run_trials()
# gives an embedder the same deal, so CLI and API runs interleave in one
# results tree with no API-side plumbing.


def _fs_storage(tmp_path):
    return FileSystemRepository(results_root=tmp_path)


def _run_dirs(tmp_path):
    root = tmp_path / "runs"
    return sorted(p.name for p in root.iterdir() if p.is_dir()) if root.exists() else []


def test_filesystem_storage_puts_artifacts_inside_the_run_dir(tmp_path, topology):
    def trial(ctx):
        ctx.save_artifact("probe", b"data")
        return {"jct_seconds": 1.0}

    run = run_trials(trial, topology=topology, repetitions=1, storage=_fs_storage(tmp_path))

    run_dir = tmp_path / "runs" / run.results.run_id
    assert run.artifacts["probe"].path == run_dir / "artifacts" / "probe.bin"
    assert (run_dir / "manifest.json").exists()


def test_run_dir_exists_before_the_trial_body_runs(tmp_path, topology):
    seen = {}

    def trial(ctx):
        seen["dirs"] = _run_dirs(tmp_path)
        return {"jct_seconds": 1.0}

    run = run_trials(trial, topology=topology, repetitions=1, storage=_fs_storage(tmp_path))

    assert seen["dirs"] == [run.results.run_id]


def test_preallocated_run_dir_is_the_one_the_manifest_lands_in(tmp_path, topology):
    # Guards the Run(id=run_id) threading: without it save() allocates
    # a second directory and every artifact is stranded in the scope's dir.
    run = run_trials(
        lambda: {"jct_seconds": 1.0},
        topology=topology,
        repetitions=1,
        storage=_fs_storage(tmp_path),
    )

    assert _run_dirs(tmp_path) == [run.results.run_id]


def test_crashed_run_with_content_moves_to_debug(tmp_path, topology):
    def trial(ctx):
        ctx.save_artifact("probe", b"data")
        raise RuntimeError("boom")

    with pytest.raises(WorkloadError):
        run_trials(trial, topology=topology, repetitions=1, storage=_fs_storage(tmp_path))

    assert _run_dirs(tmp_path) == []
    debug_runs = list((tmp_path / "debug").iterdir())
    assert len(debug_runs) == 1
    assert (debug_runs[0] / "artifacts" / "probe.bin").read_bytes() == b"data"


def test_crashed_run_without_content_leaves_no_run_dir(tmp_path, topology):
    def trial(ctx):
        raise RuntimeError("boom")

    with pytest.raises(WorkloadError):
        run_trials(trial, topology=topology, repetitions=1, storage=_fs_storage(tmp_path))

    assert _run_dirs(tmp_path) == []
    assert not (tmp_path / "debug").exists()


def test_explicit_run_id_names_the_run_dir(tmp_path, topology):
    run = run_trials(
        lambda: {"jct_seconds": 1.0},
        topology=topology,
        repetitions=1,
        storage=_fs_storage(tmp_path),
        run_id="2026-01-02T03-04-05",
    )

    assert run.results.run_id == "2026-01-02T03-04-05"
    assert (tmp_path / "runs" / "2026-01-02T03-04-05" / "manifest.json").exists()


def test_plugin_dir_is_the_run_dirs_private_namespace(tmp_path, topology):
    def trial(ctx):
        (ctx.plugin_dir / "trial_request.json").write_text("{}")
        return {"jct_seconds": 1.0}

    run = run_trials(trial, topology=topology, repetitions=1, storage=_fs_storage(tmp_path))

    run_dir = tmp_path / "runs" / run.results.run_id
    assert (run_dir / "plugins" / QUALIFIED_NAME / "trial_request.json").read_text() == "{}"


def test_unused_artifact_and_plugin_dirs_are_removed(tmp_path, topology):
    def trial(ctx):
        return {"jct_seconds": 1.0}

    run = run_trials(trial, topology=topology, repetitions=1, storage=_fs_storage(tmp_path))

    run_dir = tmp_path / "runs" / run.results.run_id
    assert (run_dir / "manifest.json").exists()
    assert not (run_dir / "artifacts").exists()
    assert not (run_dir / "plugins").exists()


def test_plugin_dir_is_none_without_filesystem_storage(tmp_path, topology):
    seen = {}

    def trial(ctx):
        seen["plugin_dir"] = ctx.plugin_dir
        return {"jct_seconds": 1.0}

    run_trials(trial, topology=topology, repetitions=1)

    assert seen["plugin_dir"] is None


def test_consecutive_runs_get_their_own_run_dirs(tmp_path, topology):
    """Two API runs in the same second must not overwrite each other.

    Run ids carry second resolution and an API run takes milliseconds, so
    back-to-back trials.run() calls land in the same second routinely --
    unlike CLI runs, where the same hole existed but was hard to hit.
    """
    storage = _fs_storage(tmp_path)

    def trial(ctx):
        ctx.save_artifact("probe", str(ctx.repetition).encode())
        return {"jct_seconds": 1.0}

    first = run_trials(trial, topology=topology, repetitions=1, storage=storage)
    second = run_trials(trial, topology=topology, repetitions=1, storage=storage)

    assert first.results.run_id != second.results.run_id
    assert _run_dirs(tmp_path) == sorted([first.results.run_id, second.results.run_id])
    for run in (first, second):
        assert (tmp_path / "runs" / run.results.run_id / "manifest.json").exists()
        assert run.artifacts["probe"].path.parent.parent.name == run.results.run_id


def test_in_memory_storage_warns_that_nothing_is_kept(topology):
    """storage=None throws results away; that must not be a silent default.

    It is the right mode for a throwaway probe and the wrong one for
    anything whose results someone will look for later, and the two are
    indistinguishable from the call site without this.
    """
    with structlog.testing.capture_logs() as logs:
        run_trials(lambda: {"jct_seconds": 1.0}, topology=topology, repetitions=1)

    warning = next(entry for entry in logs if entry["event"] == "trials_run_results_discarded")
    assert warning["log_level"] == "warning"
    assert "FileSystemRepository" in warning["hint"]


def test_filesystem_storage_does_not_warn(tmp_path, topology):
    with structlog.testing.capture_logs() as logs:
        run_trials(
            lambda: {"jct_seconds": 1.0},
            topology=topology,
            repetitions=1,
            storage=_fs_storage(tmp_path),
        )

    assert not [e for e in logs if e["event"] == "trials_run_results_discarded"]


def test_a_trial_returning_a_sweep_result_persists_a_sweep_run(tmp_path, topology):
    """What an engine's own sweep needs to be reportable: a sweep manifest."""
    sweep = WorkloadResult(
        metrics=WorkloadMetrics(
            jct_seconds=1.5,
            sweep_results=[
                {
                    "message_size_mb": 64.0,
                    "repetitions": 2,
                    "jct_mean": 1.05,
                    "jct_min": 1.0,
                    "jct_max": 1.1,
                },
                {
                    "message_size_mb": 128.0,
                    "repetitions": 2,
                    "jct_mean": 1.95,
                    "jct_min": 1.9,
                    "jct_max": 2.0,
                },
            ],
        ),
        manifest_artifacts={"plugins": {"vendor.engine": {"schema_version": "1.0.0"}}},
    )

    run = run_trials(lambda: sweep, topology=topology, repetitions=1, storage=_fs_storage(tmp_path))

    manifest = json.loads((tmp_path / "runs" / run.results.run_id / "manifest.json").read_text())
    assert manifest["metrics"]["type"] == "sweep"
    assert manifest["metrics"]["sweep_dimension"] == "message_size"
    assert len(manifest["metrics"]["sweep_results"]) == 2
    assert run.stats["jct_seconds"].n == 1


def test_ctx_run_id_is_the_run_dirs_name(tmp_path, topology, monkeypatch):
    # The trial callable sees a TrialContext, not the RuntimeContext, so capture
    # the RuntimeContext run_trials builds for the runner.
    import fabricgym._application.trials as trials_mod

    seen: list = []
    real_ctx = trials_mod.RuntimeContext

    def capturing(**kwargs):
        ctx = real_ctx(**kwargs)
        seen.append(ctx)
        return ctx

    monkeypatch.setattr(trials_mod, "RuntimeContext", capturing)

    run = run_trials(
        lambda: {"jct_seconds": 1.0},
        topology=topology,
        repetitions=1,
        storage=_fs_storage(tmp_path),
    )

    assert [c.run_id for c in seen] == [run.results.run_id]
    assert (tmp_path / "runs" / run.results.run_id).is_dir()


@pytest.fixture
def _restored_default_registry():
    from fabricgym._domain.workloads.registry import default_registry

    saved = (
        dict(default_registry._workloads),
        dict(default_registry._origins),
        dict(default_registry.load_failures),
    )
    yield default_registry
    default_registry._workloads.clear()
    default_registry._workloads.update(saved[0])
    default_registry._origins.clear()
    default_registry._origins.update(saved[1])
    default_registry.load_failures.clear()
    default_registry.load_failures.update(saved[2])


def test_trials_run_records_owner_of_an_undiscovered_plugin_workload(
    tmp_path, topology, monkeypatch, _restored_default_registry, request
):
    """trials.run never discovers workloads up front; owners must still resolve."""
    from types import SimpleNamespace

    from fabricgym._domain.workloads.registry import WorkloadDefinition

    acme = WorkloadDefinition(
        vendor="acme",
        name="pairs",
        description="acme pairs",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,
    )
    entry_point = SimpleNamespace(
        name="acme_pairs", dist=SimpleNamespace(name="acme-pairs"), load=lambda: acme
    )
    monkeypatch.setattr(
        "fabricgym._domain.workloads.registry.importlib.metadata.entry_points",
        lambda group=None: [entry_point],
    )
    from fabricgym._utils import plugin_namespaces

    monkeypatch.setattr(plugin_namespaces, "_declarations", lambda: [("acme-pairs", "acme")])
    plugin_namespaces.reset_namespace_table()
    request.addfinalizer(plugin_namespaces.reset_namespace_table)
    assert _restored_default_registry.distribution_of("acme.pairs") is None
    result = WorkloadResult(
        metrics=WorkloadMetrics(jct_seconds=1.0),
        manifest_artifacts={"plugins": {"acme.pairs": {"schema_version": "1.0.0"}}},
    )

    run = run_trials(
        lambda: result, topology=topology, repetitions=1, storage=_fs_storage(tmp_path)
    )

    manifest = json.loads((tmp_path / "runs" / run.results.run_id / "manifest.json").read_text())
    assert manifest["plugin_owners"] == {
        "acme.pairs": "acme-pairs",
        "fabricgym.callback": "fabricgym",
    }


def test_library_lab_dir_ledgers_in_the_library_with_several_labs(tmp_path, monkeypatch):
    """A library target names the workspace root as its lab dir; with several labs
    configured the run still ledgers in the library instead of refusing."""
    from fabricgym import trials
    from fabricgym._application.impairments.ledger import Ledger
    from fabricgym._domain.impairments.registry import default_registry
    from fabricgym._domain.impairments.spec import ImpairmentSpec
    from tests.fabric_paths_helpers import pin, pinned_paths
    from tests.impairment_fakes import fake_definition

    library = tmp_path / "workspace" / "fabric"
    labs = [tmp_path / "lab-a" / "fabric", tmp_path / "lab-b" / "fabric"]
    for d in (library, *labs):
        d.mkdir(parents=True)
    pin(monkeypatch, pinned_paths(library, *labs))
    monkeypatch.setattr(default_registry, "_defs", {})
    default_registry.register(fake_definition(adapters={}))
    monkeypatch.setattr(default_registry, "discover_plugins", lambda: None)
    held: list[str] = []

    def trial(ctx):
        ctx.impairments["m"].inject()
        held.extend(e.name for e in Ledger(library, "t1").entries())
        ctx.impairments["m"].restore()
        return {"jct_seconds": 0.01}

    trials.run(
        trial,
        topology=minimal_deployed("t1"),
        repetitions=1,
        impairments=[ImpairmentSpec(name="m", kind="fake", target={"id": "m"})],
        lab_dir=library.parent,
    )
    assert held == ["m"]


# --- the collector's run marker ------------------------------------------
#
# A collector started for a run is labelled with the run's in-progress
# marker, so another installation can reclaim it once the run has ended
# (a hard-killed `experiment step`, say). `fabricgym run` passes the marker
# when it builds the manager; a manager built elsewhere gets it here.


class _Collector:
    def __init__(self, run_marker=None):
        self.run_marker = run_marker


class _Manager:
    def __init__(self, run_marker=None):
        self.collector = _Collector(run_marker)


def test_run_marks_the_collector_with_its_run_for_the_run_only(tmp_path, topology):
    manager = _Manager()
    seen = {}

    def trial():
        seen["marker"] = manager.collector.run_marker
        return {"jct_seconds": 1.0}

    run = run_trials(
        trial,
        topology=topology,
        repetitions=1,
        storage=_fs_storage(tmp_path),
        telemetry_manager=manager,
    )

    assert seen["marker"] == tmp_path / "runs" / f".in_progress.{run.results.run_id}"
    # A manager reused for the next run gets that run's marker, not this one's.
    assert manager.collector.run_marker is None


def test_run_keeps_a_collector_marker_the_caller_set(tmp_path, topology):
    own = tmp_path / "session.marker"
    manager = _Manager(run_marker=own)
    seen = {}

    def trial():
        seen["marker"] = manager.collector.run_marker
        return {"jct_seconds": 1.0}

    run_trials(
        trial,
        topology=topology,
        repetitions=1,
        storage=_fs_storage(tmp_path),
        telemetry_manager=manager,
    )

    assert seen["marker"] == own
    assert manager.collector.run_marker == own
