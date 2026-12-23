"""__all__ snapshots: every public namespace export is collected by the generated reference."""

import importlib
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from fabricgym._api_meta import NAMESPACES

pytestmark = pytest.mark.unit


def test_every_export_is_collected():
    from fabricgym_docs.collect_api import collect_api

    api = collect_api()
    assert api.errors == []
    collected = {n for o in api.objects for n in (o.qualname, *o.aliases)}
    submodules = {f"{ns.name}.{name}" for ns in api.namespaces for name in ns.submodules}
    for namespace in NAMESPACES:
        module = importlib.import_module(namespace)
        missing = sorted(
            name for name in module.__all__ if f"{namespace}.{name}" not in collected | submodules
        )
        assert not missing, (
            f"{namespace}: exports the generated reference does not collect: {missing}"
        )
    assert sorted(ns.name for ns in api.namespaces) == sorted(NAMESPACES)


@pytest.mark.parametrize("namespace", NAMESPACES)
def test_every_export_resolves(namespace):
    # Run in a fresh subprocess: importing a namespace's own submodules earlier
    # in the test session (e.g. `fabricgym.fabric.templates` via another
    # parametrized case) can bind attributes onto the parent as a side effect,
    # masking a broken lazy shim. A cold interpreter proves the shim itself works.
    code = (
        f"import importlib; module = importlib.import_module({namespace!r}); "
        "[getattr(module, name) for name in module.__all__]; "
        "assert all(getattr(module, name) is not None for name in module.__all__)"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_root_exports_version_and_subjects_only():
    import fabricgym

    assert set(fabricgym.__all__) == {
        "__version__",
        "analysis",
        "fabric",
        "impairments",
        "installation",
        "methodologies",
        "reporting",
        "runs",
        "telemetry",
        "trials",
        "workloads",
    }


def test_impairment_exceptions_are_the_ones_trials_run_raises():
    # An embedder catches these by their public names; they must be the very
    # classes the run raises, not look-alikes.
    from fabricgym import impairments
    from fabricgym._application.impairments import ledger, manager, session, validation

    assert impairments.DanglingImpairments is session.DanglingImpairments
    assert impairments.ImpairmentError is manager.ImpairmentError
    assert impairments.ImpairmentValidationError is validation.ImpairmentValidationError
    assert impairments.LedgerCorruptError is ledger.LedgerCorruptError


def test_action_failed_is_the_one_the_manager_reads():
    # A plugin adapter raises the public name; the manager must recognise it.
    from fabricgym import impairments
    from fabricgym._application.impairments import manager
    from fabricgym._domain.impairments import registry

    assert impairments.ActionFailed is registry.ActionFailed is manager.ActionFailed


def test_unknown_methodology_error_is_public():
    from fabricgym import methodologies
    from fabricgym._methodologies import registry

    assert methodologies.UnknownMethodologyError is registry.UnknownMethodologyError
    with pytest.raises(methodologies.UnknownMethodologyError, match="no methodology"):
        methodologies.load_methodology("no.such.methodology", registry.MethodologyRegistry())


def test_old_subject_is_gone():
    with pytest.raises(ImportError):
        import fabricgym.experiments  # noqa: F401


# Every public namespace, not a hand-kept list: four were once checked, and three
# others' tach interfaces had fallen behind their __all__ while two had none.
@pytest.mark.parametrize("namespace", sorted(NAMESPACES))
def test_namespace_exports_match_the_tach_interface(namespace):
    tach = tomllib.loads((Path(__file__).resolve().parents[2] / "tach.toml").read_text())
    assert namespace in {m["path"] for m in tach["modules"]}
    (interface,) = [i for i in tach["interfaces"] if i["from"] == [namespace]]
    assert importlib.import_module(namespace).__all__ == sorted(interface["expose"])


def test_installation_is_a_root_subject():
    assert "installation" in __import__("fabricgym")._SUBJECTS


def test_installation_exports_the_plugin_setup_seam():
    from fabricgym import installation
    from fabricgym._config.installation import components

    assert installation.SetupComponent is components.SetupComponent
    assert installation.SetupContext is components.SetupContext
    assert installation.InitializeDeclined is components.InitializeDeclined
    assert installation.SETUP_GROUP == components.SETUP_GROUP == "fabricgym.setup"


def test_stored_run_is_public():
    from fabricgym import reporting
    from fabricgym._reporting import resolve

    assert reporting.StoredRun is resolve.StoredRun
    assert "Run" not in reporting.__all__
    with pytest.raises(AttributeError):
        reporting.Run  # noqa: B018
