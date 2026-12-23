"""Shared pytest fixtures for all tests."""

# First: before Typer or Rich is imported, CLI output becomes plain text.
import tests._plain_cli_output  # noqa: F401, I001

# isort: split
import itertools
import os
import shutil
from collections.abc import Iterator
from datetime import datetime as _real_datetime
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
import rich.console
import structlog

# Before anything imports fabricgym: discovery sees core's entry points only,
# whatever plugins this venv holds (tests/_core_only_entry_points.py).
import tests._core_only_entry_points  # noqa: F401

# isort: split
from fabricgym._config.installation.components import SetupComponent
from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.workload import Workload, WorkloadKind

# In CI (FABRICGYM_TEST_FORBID_SKIPS=1), a skip off the allow-list fails the session.
from tests._skip_gate import pytest_sessionfinish  # noqa: F401


def pytest_configure(config: pytest.Config) -> None:
    """Put the NOS packages' workspace files where a clone's workspace has them.

    SONiC's profiles and routing template live in ``fabricgym/sonic/data`` and reach
    the workspace through setup. In a clone the workspace is the repository, which many
    tests read directly, and a test run does not run setup. So each file is copied in
    when it is missing, or when the copy is unmodified (it has the hash the installation
    record holds) and stale. A copy that differs from the package file and from the
    record is treated as edited: nothing is overwritten and the run stops with a
    ``pytest.UsageError`` naming the file. The paths are git-ignored.
    """
    from fabricgym._config.installation.payload import nos_shipped_files
    from tests._nos_workspace_files import recorded_hashes, sync_nos_files

    repo = Path(__file__).resolve().parents[1]
    sync_nos_files(repo, nos_shipped_files(), recorded_hashes(repo))


# Wide enough that no CLI line wraps, whatever the tmp_path length.
_TEST_CONSOLE_WIDTH = 2000


def _pin_unsized_rich_consoles() -> None:
    """Give every Rich console built without an explicit width a fixed, wide one.

    Rich takes a console's width from COLUMNS when the console is built, else
    from the terminal or COLUMNS each time it renders, else 80. CLI messages
    embed tmp paths longer than most terminals, so Rich wraps them, and the
    width, which decides where a wrap lands, came from whatever shell ran
    pytest. A test asserting on a phrase then passed or failed with the
    terminal, and narrow widths also truncated table cells. The CLI modules
    build their consoles at import, so this patch must run before any of them
    is imported, which is why it runs here, when this conftest loads. A console
    given an explicit ``width=`` keeps it.
    """
    real_init = rich.console.Console.__init__

    def init(self: rich.console.Console, *, width: int | None = None, **kwargs: object) -> None:
        real_init(self, width=_TEST_CONSOLE_WIDTH if width is None else width, **kwargs)  # type: ignore[arg-type]

    rich.console.Console.__init__ = init  # type: ignore[method-assign]


_pin_unsized_rich_consoles()


class _AutoIncrementDatetime:
    """Drop-in replacement for datetime that auto-increments .now() results.

    Forwards all other attribute access to the real datetime class.
    """

    def __init__(self):
        tz = ZoneInfo("America/Los_Angeles")
        self._counter = itertools.count()
        self._base = _real_datetime(2025, 6, 15, 10, 0, 0, tzinfo=tz)

    def now(self, tz=None):
        return self._base + timedelta(seconds=next(self._counter))

    def __getattr__(self, name):
        return getattr(_real_datetime, name)


@pytest.fixture
def auto_increment_timestamps():
    """Mock datetime.now() in ResultManager to produce unique timestamps without sleeping."""
    with patch("fabricgym._results.manager.datetime", _AutoIncrementDatetime()):
        yield


def make_deployed_topology(num_hosts: int = 2, name: str = "test-topo") -> DeployedTopology:
    """Create a DeployedTopology for testing."""
    nodes = [
        DeployedNode(
            name=f"host{i}",
            role=NodeRole.HOST,
            tier=0,
            profile="linux-netshoot",
            kind="linux",
            nos_version="latest",
            fabric_ip=f"10.0.0.{i + 1}",
            control_address=f"172.20.0.{i + 1}",
            interfaces=[],
            executor=ExecutorConfig.model_validate(
                {"type": "docker", "container_id": f"clab-host{i}"}
            ),
        )
        for i in range(num_hosts)
    ]
    return DeployedTopology(
        name=name,
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=nodes,
        links=[],
        measured_bandwidth_gbps=25.0,
    )


@pytest.fixture
def minimal_topology() -> DeployedTopology:
    """
    Create a minimal valid DeployedTopology for testing.
    """
    return make_deployed_topology(num_hosts=2, name="test-topology")


@pytest.fixture
def traffic_workload() -> Workload:
    """Create a minimal traffic workload for testing."""
    return Workload(
        kind=WorkloadKind.TRAFFIC,
        message_sizes_mb=[256],
        repetitions=1,
        extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
    )


@pytest.fixture(autouse=True)
def _isolate_structlog(monkeypatch: pytest.MonkeyPatch):
    """Keep one test's structlog configuration out of the next.

    CLI commands call ``configure_logging()``, which sets structlog's
    process-global filtering level (WARNING or ERROR on some paths). Left in
    place, it silently drops the events a later test's ``capture_logs()``
    asserts on, so tests passed or failed by run order. Reset the
    configuration after every test, and stop loggers caching their first
    configuration, which a reset cannot undo.
    """
    real_configure = structlog.configure

    def configure_uncached(*args, **kwargs):  # type: ignore[no-untyped-def]
        kwargs["cache_logger_on_first_use"] = False
        real_configure(*args, **kwargs)

    monkeypatch.setattr(structlog, "configure", configure_uncached)
    yield
    structlog.reset_defaults()
    structlog.contextvars.clear_contextvars()


def _snapshot(root: Path) -> frozenset[tuple[str, int, int, int]]:
    """Every entry under ``root`` with its mtime, size and mode: any change shows."""
    entries = set()
    for dirpath, dirnames, filenames in os.walk(root):
        for name in (*dirnames, *filenames):
            path = os.path.join(dirpath, name)
            st = os.lstat(path)
            entries.add((path, st.st_mtime_ns, st.st_size, st.st_mode))
    return frozenset(entries)


class _Installations:
    """Hands each test a pristine copy of one installation, copying only after a change.

    A copy takes about 40 ms, which over the whole suite would more than double
    its run time, while most tests never touch the installation. So one working
    copy is shared until a test changes anything in it (checked by a stat walk
    at teardown, about 3 ms), and then the next test gets a fresh one.
    """

    def __init__(self, base: Path, factory: pytest.TempPathFactory) -> None:
        self._base = base
        self._factory = factory
        self._copy: Path | None = None
        self._clean: frozenset[tuple[str, int, int, int]] = frozenset()

    def checkout(self) -> Path:
        if self._copy is None:
            self._copy = self._factory.mktemp("installation") / "i"
            shutil.copytree(self._base, self._copy, symlinks=True)
            self._clean = _snapshot(self._copy)
        return self._copy / ".fabricgym"

    def checkin(self) -> None:
        if self._copy is None:
            return
        try:
            dirty = _snapshot(self._copy) != self._clean
        except OSError:
            dirty = True
        if dirty:
            self._copy = None  # left in place; the basetemp cleanup removes it


class _EmptyDirs:
    """Empty directories for HOME and cwd, reused while tests leave them empty.

    ``mktemp`` per test scans every numbered directory made so far, which grows
    with the suite; a directory a test wrote into is replaced by a new one instead.
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        self._generation = 0

    def get(self, name: str) -> Path:
        path = self._root / f"{name}-{self._generation}"
        path.mkdir(exist_ok=True)
        return path

    def checkin(self) -> None:
        for name in ("home", "cwd"):
            path = self._root / f"{name}-{self._generation}"
            if path.exists() and any(path.iterdir()):
                self._generation += 1
                return


@pytest.fixture(scope="session")
def _empty_dirs(tmp_path_factory: pytest.TempPathFactory) -> _EmptyDirs:
    return _EmptyDirs(tmp_path_factory.mktemp("empty"))


@pytest.fixture(scope="session")
def _core_components() -> list[SetupComponent]:
    """Core's setup component alone, without any plugin installed in the venv."""
    from fabricgym._config.installation import components, reconcile

    return [c for c in reconcile.discover_components() if c.name == components.CORE_NAME]


@pytest.fixture(scope="session")
def _installation_base(
    tmp_path_factory: pytest.TempPathFactory, _core_components: list[SetupComponent]
) -> Path:
    """One portable installation (``<dir>/.fabricgym``, workspace ``<dir>``) for the session.

    Tests get copies of it and must never write here. Built by ``installation.setup`` from this tree's own payload, with core as the
    only component, so a plugin installed in the venv cannot run its (slow)
    ``initialize`` here.
    """
    from fabricgym import installation
    from fabricgym._config.installation import reconcile

    base = tmp_path_factory.mktemp("installation-base")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(reconcile, "discover_components", lambda: _core_components)
        installation.setup(workspace=base, bootstrap_dir=base / ".fabricgym", initialize=False)
    return base


@pytest.fixture(scope="session")
def _installations(
    _installation_base: Path, tmp_path_factory: pytest.TempPathFactory
) -> _Installations:
    return _Installations(_installation_base, tmp_path_factory)


@pytest.fixture(autouse=True)
def _installation(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    _empty_dirs: _EmptyDirs,
    _core_components: list[SetupComponent],
) -> Iterator[None]:
    """Run every unit test in its own temporary installation, via FABRICGYM_BOOTSTRAP_DIR.

    HOME is an empty directory, so no test can read or write the developer's own
    profile files or ``~/.fabricgym``. Core is the only setup component, as in the
    base installation, so a plugin installed in the venv neither refreshes its
    shipped files into the test's workspace nor reports itself uninitialized. ``@pytest.mark.no_installation`` runs it with
    no installation: the variable unset and the working directory empty too, so a
    clone's ``./.fabricgym`` can never be found either.
    """
    from fabricgym._config.installation.api import _reset_current_cache
    from fabricgym._config.installation.locate import BOOTSTRAP_ENV

    _reset_current_cache()  # the cache is per process; no test inherits another's lookup
    import fabricgym._config.settings as settings_module
    from fabricgym._config.installation import reconcile

    monkeypatch.setattr(settings_module, "_settings", None)  # nor another's loaded settings
    monkeypatch.setattr(reconcile, "discover_components", lambda: _core_components)
    monkeypatch.setenv("HOME", str(_empty_dirs.get("home")))
    if request.node.get_closest_marker("no_installation"):
        # Set, then delete: monkeypatch then restores the variable at teardown even
        # when the test itself sets it (main_callback does for --bootstrap-dir).
        monkeypatch.setenv(BOOTSTRAP_ENV, "")
        monkeypatch.delenv(BOOTSTRAP_ENV)
        monkeypatch.chdir(_empty_dirs.get("cwd"))
        yield
        _empty_dirs.checkin()
        return
    pool: _Installations = request.getfixturevalue("_installations")
    monkeypatch.setenv(BOOTSTRAP_ENV, str(pool.checkout()))
    yield
    pool.checkin()
    _empty_dirs.checkin()
