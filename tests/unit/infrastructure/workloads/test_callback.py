"""Unit tests for the callback workload runner."""

import tempfile
from pathlib import Path
from typing import Any

import pytest
import structlog

from fabricgym._application.exceptions import WorkloadError
from fabricgym._application.trial_artifacts import TrialContext
from fabricgym._domain.fabric.deployed import DeployedTopology, DeploymentState
from fabricgym._domain.results import WorkloadMetrics
from fabricgym._domain.workload import Workload
from fabricgym._domain.workloads.registry import WorkloadRegistry, default_registry
from fabricgym._infrastructure.workloads.callback import (
    JCT_KEY,
    QUALIFIED_NAME,
    CallbackRunner,
    register_callback_definition,
)
from fabricgym._infrastructure.workloads.process_log import WorkloadResult

pytestmark = pytest.mark.unit


def _topology() -> DeployedTopology:
    """Runner never inspects the topology; empty is fine at this layer."""
    return DeployedTopology(
        name="callback-unit",
        state=DeploymentState.DEPLOYED,
        platform="physical",
        nodes=[],
        links=[],
    )


def _workload(**overrides: Any) -> Workload:
    params: dict[str, Any] = {
        "kind": QUALIFIED_NAME,
        "message_sizes_mb": [1.0],
        "repetitions": 3,
    }
    params.update(overrides)
    return Workload(**params)


def _run(trial: Any, tmp_path: Path, **overrides: Any) -> Any:
    """Run ``trial`` with artifact staging inside the test's tmp_path.

    Keeps artifact-producing tests out of the shared temp directory —
    the runner's own mkdtemp staging dirs are deliberately never deleted.
    """
    return CallbackRunner(trial, artifact_staging_dir=tmp_path / "staging").run(
        _workload(**overrides), _topology()
    )


class TestFixedLoop:
    def test_runs_exactly_repetitions_trials(self):
        calls = []

        def trial():
            calls.append(1)
            return {"jct_seconds": 0.5, "widgets": 7.0}

        result = CallbackRunner(trial).run(_workload(repetitions=4), _topology())

        assert len(calls) == 4
        assert result.metrics.jct_seconds == pytest.approx(0.5)
        assert result.metrics.fct_samples == pytest.approx([0.5, 0.5, 0.5, 0.5])

    def test_wall_clock_fallback_when_jct_absent(self):
        result = CallbackRunner(lambda: {"widgets": 1.0}).run(_workload(repetitions=2), _topology())
        assert result.metrics.jct_seconds > 0
        assert len(result.metrics.fct_samples) == 2

    def test_none_return_is_wall_clock_only(self):
        result = CallbackRunner(lambda: None).run(_workload(repetitions=2), _topology())
        assert result.metrics.jct_seconds > 0

    def test_manifest_artifacts_carry_stats_and_samples(self):
        values = iter([1.0, 2.0, 3.0])
        runner = CallbackRunner(lambda: {"jct_seconds": next(values)})

        result = runner.run(_workload(repetitions=3), _topology())

        block = result.manifest_artifacts["plugins"][QUALIFIED_NAME]
        assert block["trials"] == 3
        assert block["trial_samples"][JCT_KEY] == pytest.approx([1.0, 2.0, 3.0])
        stats = block["trial_stats"][JCT_KEY]
        assert stats["n"] == 3
        assert stats["mean"] == pytest.approx(2.0)
        assert stats["minimum"] == pytest.approx(1.0)
        assert stats["maximum"] == pytest.approx(3.0)
        assert "ci_95_upper" in stats
        assert stats["outlier_count"] == 0
        assert stats["data_quality"] == "OK"
        assert "completed" in block["stop_reason"].lower()

    def test_manifest_artifacts_carry_per_trial_windows(self):
        result = CallbackRunner(lambda: {"jct_seconds": 1.0}).run(
            _workload(repetitions=2), _topology()
        )
        windows = result.manifest_artifacts["plugins"][QUALIFIED_NAME]["trial_windows"]
        assert [w["trial"] for w in windows] == [0, 1]
        for window in windows:
            assert window["start"] <= window["end"]  # ISO-8601 strings sort correctly

    def test_metric_keys_may_vary_between_trials(self):
        returns = iter([{"a": 1.0}, {"b": 2.0}])
        result = CallbackRunner(lambda: next(returns)).run(_workload(repetitions=2), _topology())
        block = result.manifest_artifacts["plugins"][QUALIFIED_NAME]
        assert block["trial_stats"]["a"]["n"] == 1
        assert block["trial_stats"]["b"]["n"] == 1


class TestAdaptiveLoop:
    def test_constant_samples_stop_at_min_iterations(self):
        calls = []

        def trial():
            calls.append(1)
            return {"jct_seconds": 1.0}

        workload = _workload(
            repetitions=5, adaptive_sampling=True, cv_threshold=10.0, max_repetitions=50
        )
        result = CallbackRunner(trial).run(workload, _topology())

        # CV of constant samples is 0 -> stops right at the minimum (5).
        assert len(calls) == 5
        assert "cv=" in result.manifest_artifacts["plugins"][QUALIFIED_NAME]["stop_reason"].lower()

    def test_repetitions_below_rfc_floor_are_raised_to_five(self):
        calls = []

        def trial():
            calls.append(1)
            return {"jct_seconds": 1.0}

        workload = _workload(repetitions=1, adaptive_sampling=True, max_repetitions=50)
        CallbackRunner(trial).run(workload, _topology())
        assert len(calls) == 5


class TestTrialContext:
    def test_context_callable_receives_repetition_index(self, tmp_path):
        seen = []

        def trial(ctx):
            seen.append(ctx.repetition)
            return {"jct_seconds": 1.0}

        _run(trial, tmp_path, repetitions=3)
        assert seen == [0, 1, 2]

    def test_artifact_files_are_absolute_string_paths(self, tmp_path):
        def trial(ctx):
            ctx.save_artifact(f"probe-rep{ctx.repetition}", b"payload")
            return {"jct_seconds": 1.0}

        result = _run(trial, tmp_path, repetitions=2)

        files = result.manifest_artifacts["plugins"][QUALIFIED_NAME]["artifact_files"]
        assert sorted(files) == ["probe-rep0", "probe-rep1"]
        for value in files.values():
            assert type(value) is str  # manifest JSON: never Path
            path = Path(value)
            assert path.is_absolute()
            assert path.parent == tmp_path / "staging"
            assert path.read_bytes() == b"payload"

    def test_staging_dir_is_created_if_missing(self, tmp_path):
        def trial(ctx):
            ctx.save_artifact("probe", b"payload")
            return {"jct_seconds": 1.0}

        staging = tmp_path / "does" / "not" / "exist"
        CallbackRunner(trial, artifact_staging_dir=staging).run(
            _workload(repetitions=1), _topology()
        )
        assert (staging / "probe.bin").read_bytes() == b"payload"

    def test_duplicate_name_across_repetitions_fails_loudly(self, tmp_path):
        def trial(ctx):
            ctx.save_artifact("probe", b"payload")
            return {"jct_seconds": 1.0}

        with pytest.raises(WorkloadError, match="already saved"):
            _run(trial, tmp_path, repetitions=2)

    def test_zero_arg_callable_gets_no_context_and_no_staging_dir(self, tmp_path):
        staging = tmp_path / "staging"
        result = _run(lambda: {"jct_seconds": 1.0}, tmp_path)

        assert result.manifest_artifacts["plugins"][QUALIFIED_NAME]["artifact_files"] == {}
        assert not staging.exists()

    def test_keyword_only_params_do_not_count_as_a_context(self, tmp_path):
        def trial(*, verbose=False):
            assert verbose is False  # called with no arguments at all
            return {"jct_seconds": 1.0}

        result = _run(trial, tmp_path)
        assert result.manifest_artifacts["plugins"][QUALIFIED_NAME]["artifact_files"] == {}

    def test_kwargs_only_callable_runs_as_zero_arg(self, tmp_path):
        def trial(**kwargs):
            assert kwargs == {}
            return {"jct_seconds": 1.0}

        result = _run(trial, tmp_path)
        assert result.manifest_artifacts["plugins"][QUALIFIED_NAME]["artifact_files"] == {}

    def test_var_positional_callable_receives_the_context(self, tmp_path):
        seen = []

        def trial(*args):
            seen.append(args)
            return {"jct_seconds": 1.0}

        _run(trial, tmp_path, repetitions=1)
        assert len(seen) == 1
        assert isinstance(seen[0][0], TrialContext)

    def test_unused_staging_dir_we_created_is_removed(self, tmp_path, monkeypatch):
        """No staging dir passed: the mkdtemp one must not be left behind."""

        def trial(ctx):
            return {"jct_seconds": 1.0}

        # A private temp dir: a concurrent run's staging dir in the shared one is not ours.
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        CallbackRunner(trial).run(_workload(), _topology())
        assert list(tmp_path.glob("fabricgym-trial-artifacts-*")) == []

    def test_caller_supplied_staging_dir_is_never_removed(self, tmp_path):
        def trial(ctx):
            return {"jct_seconds": 1.0}

        staging = tmp_path / "staging"
        staging.mkdir()
        CallbackRunner(trial, artifact_staging_dir=staging).run(_workload(), _topology())
        assert staging.is_dir()

    def test_failing_trial_logs_where_the_artifacts_landed(self, tmp_path):
        def trial(ctx):
            ctx.save_artifact("partial", b"payload")
            raise RuntimeError("chassis fell over")

        staging = tmp_path / "staging"
        with structlog.testing.capture_logs() as logs:
            with pytest.raises(WorkloadError):
                CallbackRunner(trial, artifact_staging_dir=staging).run(_workload(), _topology())

        retained = [
            entry for entry in logs if entry["event"] == "callback_trial_failed_artifacts_retained"
        ]
        assert len(retained) == 1
        assert retained[0]["artifacts_dir"] == str(staging)
        assert retained[0]["saved"] == ["partial"]
        assert (staging / "partial.bin").read_bytes() == b"payload"  # kept for debugging


class TestImpairmentHooks:
    def test_trial_events_bracket_every_trial(self, tmp_path):
        events: list[tuple[str, int]] = []
        order: list[str] = []

        def trial():
            order.append("body")
            return {JCT_KEY: 0.01}

        def on_event(kind: str, index: int) -> None:
            events.append((kind, index))
            order.append(kind)

        CallbackRunner(trial, on_trial_event=on_event).run(_workload(repetitions=2), _topology())
        assert events == [
            ("trial_start", 0),
            ("trial_end", 0),
            ("trial_start", 1),
            ("trial_end", 1),
        ]
        assert order == ["trial_start", "body", "trial_end"] * 2

    def test_trial_end_published_when_the_trial_raises(self):
        events: list[tuple[str, int]] = []

        def trial():
            raise RuntimeError("boom")

        runner = CallbackRunner(trial, on_trial_event=lambda k, i: events.append((k, i)))
        with pytest.raises(WorkloadError):
            runner.run(_workload(repetitions=2), _topology())
        assert events == [("trial_start", 0), ("trial_end", 0)]

    def test_context_sees_handles_added_after_construction(self, tmp_path):
        """The runner keeps the caller's dict, not a copy: open() fills it later."""
        handles: dict[str, Any] = {}
        seen: list[Any] = []

        def trial(ctx: TrialContext):
            seen.append(ctx.impairments)
            return {JCT_KEY: 0.01}

        runner = CallbackRunner(
            trial, artifact_staging_dir=tmp_path / "staging", impairment_handles=handles
        )
        handles["m"] = object()
        runner.run(_workload(repetitions=1), _topology())
        assert seen[0] is handles

    def test_no_handles_means_an_empty_mapping(self, tmp_path):
        seen: list[Any] = []

        def trial(ctx: TrialContext):
            seen.append(dict(ctx.impairments))
            return {JCT_KEY: 0.01}

        _run(trial, tmp_path, repetitions=1)
        assert seen == [{}]


class TestFailLoud:
    def test_trial_exception_wraps_in_workload_error_with_index(self):
        def trial():
            raise RuntimeError("chassis fell over")

        with pytest.raises(WorkloadError, match=r"trial 0.*chassis fell over"):
            CallbackRunner(trial).run(_workload(), _topology())

    def test_non_numeric_metric_value_rejected(self):
        with pytest.raises(WorkloadError, match=r"metric 'label'"):
            CallbackRunner(lambda: {"label": "fast"}).run(_workload(), _topology())

    def test_bool_metric_value_rejected(self):
        with pytest.raises(WorkloadError, match=r"metric 'ok'"):
            CallbackRunner(lambda: {"ok": True}).run(_workload(), _topology())

    def test_non_mapping_return_rejected(self):
        with pytest.raises(WorkloadError, match=r"returned list"):
            CallbackRunner(lambda: [1.0]).run(_workload(), _topology())

    def test_nonpositive_jct_rejected(self):
        with pytest.raises(WorkloadError, match=r"jct_seconds=0.0"):
            CallbackRunner(lambda: {"jct_seconds": 0.0}).run(_workload(), _topology())


class TestRegistration:
    def test_registers_once_and_is_idempotent(self):
        registry = WorkloadRegistry()
        register_callback_definition(registry)
        register_callback_definition(registry)  # must not raise

        defn = registry.get(QUALIFIED_NAME)
        assert defn.min_endpoints == 0
        assert defn.requires_l3_addressing is False
        assert defn.params == []

    def test_default_registry_registration(self):
        register_callback_definition()
        assert default_registry.get(QUALIFIED_NAME).qualified_name == QUALIFIED_NAME

    def test_cli_factory_fails_loudly(self):
        from fabricgym._domain.workloads.runtime import RuntimeContext

        registry = WorkloadRegistry()
        register_callback_definition(registry)
        with pytest.raises(WorkloadError, match=r"run_trials"):
            registry.get(QUALIFIED_NAME).runner_factory(RuntimeContext())


def _sweep_metrics() -> WorkloadMetrics:
    """A two-size sweep as an engine would report it, rows and samples both."""
    return WorkloadMetrics(
        jct_seconds=1.5,
        throughput_gbps=90.0,
        fct_samples=[1.0, 1.1, 1.9, 2.0],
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
    )


def _engine_result(**artifacts: Any) -> WorkloadResult:
    return WorkloadResult(
        metrics=_sweep_metrics(),
        manifest_artifacts={"plugins": {"vendor.engine": {"trials": [{"files": artifacts}]}}},
    )


class TestWorkloadResultTrial:
    """A trial that already speaks FabricGym's results format keeps all of it."""

    def test_the_trials_metrics_become_the_runs_metrics(self, tmp_path):
        result = _run(lambda: _engine_result(), tmp_path, repetitions=1)

        assert result.metrics.sweep_results == _sweep_metrics().sweep_results
        assert result.metrics.fct_samples == [1.0, 1.1, 1.9, 2.0]

    def test_the_trials_plugin_block_sits_beside_the_callback_block(self, tmp_path):
        result = _run(lambda: _engine_result(qp="artifacts/a_qp.csv"), tmp_path, repetitions=1)

        plugins = result.manifest_artifacts["plugins"]
        assert plugins["vendor.engine"] == {"trials": [{"files": {"qp": "artifacts/a_qp.csv"}}]}
        assert plugins[QUALIFIED_NAME]["trials"] == 1

    def test_trial_stats_still_come_from_the_trials_headline_metrics(self, tmp_path):
        result = _run(lambda: _engine_result(), tmp_path, repetitions=1)

        samples = result.manifest_artifacts["plugins"][QUALIFIED_NAME]["trial_samples"]
        assert samples == {JCT_KEY: [1.5], "throughput_gbps": [90.0]}

    def test_more_than_one_repetition_is_refused(self, tmp_path):
        with pytest.raises(WorkloadError, match="only repetition"):
            _run(lambda: _engine_result(), tmp_path, repetitions=2)

    def test_adaptive_sampling_is_refused(self, tmp_path):
        with pytest.raises(WorkloadError, match="only repetition"):
            _run(lambda: _engine_result(), tmp_path, repetitions=1, adaptive_sampling=True)

    def test_a_trial_may_not_write_the_callback_namespace(self, tmp_path):
        clash = WorkloadResult(
            metrics=_sweep_metrics(),
            manifest_artifacts={"plugins": {QUALIFIED_NAME: {"trials": 99}}},
        )
        with pytest.raises(WorkloadError, match=QUALIFIED_NAME):
            _run(lambda: clash, tmp_path, repetitions=1)
