"""Version rules and the run pin (docs/site/contributing/design/installation.md#versions)."""

import pytest

from fabricgym._config.installation.errors import InstallationError
from fabricgym._config.installation.versions import (
    PINNED_ENV,
    InstallationTooOldError,
    Verdict,
    VersionChangedError,
    judge,
    pin_env,
    verify_pin,
)

pytestmark = pytest.mark.unit


def test_same_is_same() -> None:
    assert judge("fabricgym", "0.17.0", "0.17.0", editable=False) == Verdict("same", None)


def test_newer_refreshes() -> None:
    assert judge("fabricgym", "0.16.0", "0.17.0", editable=False).action == "refresh"
    assert judge("fabricgym", "0.16.0", "0.17.0", editable=True).action == "refresh"


def test_version_comparison_is_not_lexical() -> None:
    assert judge("fabricgym", "0.9.0", "0.10.0", editable=False).action == "refresh"


def test_editable_same_version_changed_fingerprint_refreshes() -> None:
    verdict = judge(
        "fabricgym",
        "0.17.0",
        "0.17.0",
        editable=True,
        recorded_fingerprint="aaa",
        running_fingerprint="bbb",
    )
    assert verdict.action == "refresh"


def test_editable_same_version_same_fingerprint_is_same() -> None:
    verdict = judge(
        "fabricgym",
        "0.17.0",
        "0.17.0",
        editable=True,
        recorded_fingerprint="aaa",
        running_fingerprint="aaa",
    )
    assert verdict.action == "same"


def test_wheel_ignores_fingerprint() -> None:
    verdict = judge(
        "fabricgym",
        "0.17.0",
        "0.17.0",
        editable=False,
        recorded_fingerprint="aaa",
        running_fingerprint="bbb",
    )
    assert verdict.action == "same"


def test_older_wheel_is_refused_with_exact_message() -> None:
    verdict = judge("fabricgym", "0.17.0", "0.16.0", editable=False)
    assert verdict.action == "refuse"
    assert verdict.message == (
        "This installation was set up by fabricgym 0.17.0; this is 0.16.0. "
        "Upgrade fabricgym, or use another installation."
    )


def test_plugin_older_is_refused_naming_the_plugin() -> None:
    verdict = judge("fabricgym-acme", "0.2.0", "0.1.0", editable=False)
    assert verdict.action == "refuse"
    assert verdict.message == (
        "This installation was set up by fabricgym-acme 0.2.0; this is 0.1.0. "
        "Upgrade fabricgym-acme, or use another installation."
    )


def test_older_editable_warns_with_exact_message() -> None:
    verdict = judge("fabricgym", "0.17.0", "0.16.0", editable=True)
    assert verdict.action == "warn"
    assert verdict.message == (
        "WARNING: this is fabricgym 0.16.0 but the installation was set up by 0.17.0; "
        "behavior that looks wrong may come from that"
    )


def test_too_old_is_an_installation_error() -> None:
    assert issubclass(InstallationTooOldError, InstallationError)
    assert issubclass(VersionChangedError, InstallationError)


def test_pin_env_names_the_version() -> None:
    assert pin_env("0.16.0") == {PINNED_ENV: "0.16.0"}
    assert PINNED_ENV == "FABRICGYM_PINNED_VERSION"


def test_pin_mismatch_raises_exact_message() -> None:
    with pytest.raises(VersionChangedError) as exc:
        verify_pin("0.17.0", {PINNED_ENV: "0.16.0"})
    assert str(exc.value) == (
        "fabricgym was upgraded during this run (0.16.0 to 0.17.0); stopping. "
        "Re-run to continue on the new version."
    )


def test_pin_match_is_ok() -> None:
    verify_pin("0.16.0", {PINNED_ENV: "0.16.0"})


def test_no_pin_means_no_check() -> None:
    verify_pin("0.17.0", {})


def test_verify_pin_reads_the_process_environment_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PINNED_ENV, "0.16.0")
    with pytest.raises(VersionChangedError):
        verify_pin("0.17.0")
    monkeypatch.delenv(PINNED_ENV)
    verify_pin("0.17.0")


def test_unparseable_version_names_the_component_and_value() -> None:
    with pytest.raises(InstallationError, match=r"fabricgym-acme.*'not-a-version'"):
        judge("fabricgym-acme", "not-a-version", "0.1.0", editable=False)
