"""fabricgym.trials public namespace."""

import inspect

import pytest

pytestmark = pytest.mark.unit


def test_run_is_run_trials():
    from fabricgym import trials
    from fabricgym._application.trials import run_trials

    assert trials.run is run_trials


def test_run_signature_preserved():
    from fabricgym import trials

    params = inspect.signature(trials.run).parameters
    for name in (
        "topology",
        "name",
        "repetitions",
        "adaptive_sampling",
        "cv_threshold",
        "max_repetitions",
        "telemetry",
        "telemetry_manager",
        "credential_store",
        "storage",
        "tags",
        "workload_params",
    ):
        assert name in params, name


def test_otel_settings_is_public_and_the_same_class():
    from fabricgym._config.settings import OtelSettings as Internal
    from fabricgym.trials import OtelSettings

    assert OtelSettings is Internal
    assert "OtelSettings" in __import__("fabricgym.trials", fromlist=["__all__"]).__all__


def test_types_importable():
    from fabricgym.trials import (  # noqa: F401
        ArtifactHandle,
        FileSystemRepository,
        TrialCallable,
        TrialContext,
        TrialRunResult,
        TrialStats,
    )
