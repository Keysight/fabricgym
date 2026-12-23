"""Lazy-import behavior of the public namespaces (PEP 562 shims)."""

import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit


def _run(code: str) -> None:
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_import_fabricgym_is_light():
    _run(
        "import sys; import fabricgym; "
        "heavy = [m for m in sys.modules if m.startswith(("
        "'fabricgym._infrastructure', 'fabricgym._application', 'fabricgym._cli'))]; "
        "assert not heavy, heavy"
    )


def test_version_exported():
    import fabricgym

    assert isinstance(fabricgym.__version__, str) and fabricgym.__version__


def test_subject_attribute_access():
    _run("import fabricgym; assert fabricgym.analysis.validate_distribution")


def test_analysis_does_not_pull_infrastructure():
    _run(
        "import sys; from fabricgym import analysis; "
        "_ = analysis.calculate_robust_metrics; "
        "assert 'fabricgym._infrastructure' not in sys.modules"
    )


def test_reporting_does_not_pull_infrastructure():
    # Authoring a report must not drag in the run machinery. The first
    # assertion proves the attribute access really loaded the implementation,
    # so the absence checks after it cannot pass vacuously.
    _run(
        "import sys; from fabricgym import reporting; "
        "_ = reporting.Report; "
        "assert 'fabricgym._reporting.report' in sys.modules; "
        "heavy = [m for m in sys.modules if m.startswith(("
        "'fabricgym._infrastructure', 'fabricgym._application', 'fabricgym._cli'))]; "
        "assert not heavy, heavy"
    )


def test_unknown_attribute_raises():
    import fabricgym

    with pytest.raises(AttributeError):
        fabricgym.nonexistent_subject  # noqa: B018


def test_fabric_templates_cold_attribute_access():
    # Regression: `fabric.templates` is listed in fabricgym.fabric.__all__ but is
    # a submodule, not an entry in fabricgym.fabric's _EXPORTS map. On a cold
    # interpreter with no prior `import fabricgym.fabric.templates` (which would
    # bind it onto the parent as a side effect), attribute access must still work.
    _run(
        "from fabricgym import fabric; "
        "assert fabric.templates.TemplateDefinition; "
        "assert fabric.templates.register"
    )
