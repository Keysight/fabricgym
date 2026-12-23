"""The unit suite's temporary installation (tests/unit/conftest.py).

The two isolation tests run in order: the first changes its installation, the second
must not see the change.
"""

import os
import pwd
from pathlib import Path

import pytest

from fabricgym import installation
from fabricgym._config.installation.locate import BOOTSTRAP_ENV

pytestmark = pytest.mark.unit

_MARK = "config/written-by-an-earlier-test.yaml"


def test_fixture_gives_each_test_an_isolated_installation(tmp_path_factory):
    inst = installation.open()

    assert inst.rule == "env"
    assert inst.bootstrap_dir == Path(os.environ[BOOTSTRAP_ENV])
    assert inst.bootstrap_dir.is_relative_to(tmp_path_factory.getbasetemp())
    assert (inst.workspace / "config" / "fabricgym.yaml").is_file()
    assert not (inst.workspace / _MARK).exists()
    (inst.workspace / _MARK).write_text("x: 1\n")
    (inst.workspace / "config" / "fabricgym.yaml").write_text("changed: true\n")


def test_fixture_gives_the_next_test_a_fresh_copy():
    inst = installation.open()

    assert not (inst.workspace / _MARK).exists()
    assert "changed: true" not in (inst.workspace / "config" / "fabricgym.yaml").read_text()


@pytest.mark.no_installation
def test_a_no_installation_test_that_leaves_an_installation_in_its_cwd(tmp_path):
    # The next test must get a fresh, empty cwd and HOME, or it would find these.
    for bootstrap in (Path.cwd() / ".fabricgym", Path.home() / ".fabricgym"):
        bootstrap.mkdir()
        (bootstrap / "fabricgym.yaml").write_text(f"workspace: {tmp_path}\n")


@pytest.mark.no_installation
def test_no_installation_marker_removes_it():
    assert BOOTSTRAP_ENV not in os.environ
    assert list(Path.home().iterdir()) == []
    assert not (Path.cwd() / ".fabricgym").exists()
    with pytest.raises(installation.NoInstallationError):
        installation.open()


@pytest.fixture(scope="module")
def _variable_restored_after_the_module():
    """Fails at module teardown if the variable outlives the tests that set it."""
    before = os.environ.get(BOOTSTRAP_ENV)
    yield
    assert os.environ.get(BOOTSTRAP_ENV) == before


@pytest.mark.no_installation
def test_a_test_that_sets_the_variable_itself_does_not_leak_it(
    _variable_restored_after_the_module, tmp_path
):
    # As main_callback does for --bootstrap-dir; the fixture must undo it.
    os.environ[BOOTSTRAP_ENV] = str(tmp_path / ".fabricgym")


def test_home_is_empty_for_every_test():
    assert Path.home() != Path(pwd.getpwuid(os.getuid()).pw_dir)
    assert list(Path.home().iterdir()) == []
