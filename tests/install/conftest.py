"""Session fixtures for the install tier: Docker preflight, image, wheels, wheelhouse.

Each test gets a fresh container from one image, with the wheels built from a
snapshot of the working tree bind-mounted at /wheels and their dependencies at
/wheelhouse, so installing needs no network. Nothing here runs FabricGym in
this process, and nothing is written in the checkout or the developer's HOME.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import time
import tomllib
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

import pytest

from ._build import EDITED_FILE, UPGRADED_FILE, build_wheel, snapshot_tree, upgrade_source
from ._container import LABEL, Container, start_container

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DOCKERFILE = HERE / "Dockerfile"

# One (step, seconds, test module) per one-off step this session ("image build",
# ...); only steps that ran are recorded, so a cached image or wheelhouse has no
# entry. The module is the one whose test triggered the fixture, whose setup
# duration includes the step.
TIMINGS = pytest.StashKey[list[tuple[str, float, str]]]()
# This conftest loads after the session starts but before collection, so its
# import time stands for the start of the session.
STARTED = time.monotonic()


@dataclass(frozen=True)
class Wheels:
    dir: Path
    core: str
    version: str


@dataclass(frozen=True)
class UpgradeWheel:
    name: str
    version: str
    upgraded_text: str
    edited_text: str


def _timed(config: pytest.Config, step: str, started: float) -> None:
    current = os.environ.get("PYTEST_CURRENT_TEST", "")
    module = Path(current.split("::")[0]).name
    config.stash.setdefault(TIMINGS, []).append((step, time.monotonic() - started, module))


def _step_seconds(timings: list[tuple[str, float, str]], step: str) -> float:
    return sum(seconds for name, seconds, _ in timings if name == step)


def pytest_terminal_summary(terminalreporter: Any, config: pytest.Config) -> None:
    """One line of where the session's time went, for the design's runtime table.

    A route's time is its modules' setup, call and teardown durations, less the
    one-off steps that ran inside one of those setups.
    """
    timings = config.stash.get(TIMINGS, [])
    route = {"1": 0.0, "2": 0.0}
    for reports in terminalreporter.stats.values():
        for report in reports:
            module = Path(getattr(report, "nodeid", "").split("::")[0]).name
            for number in route:
                if module.startswith(f"test_r{number}_"):
                    route[number] += getattr(report, "duration", 0.0)
    for _, seconds, module in timings:
        for number in route:
            if module.startswith(f"test_r{number}_"):
                route[number] -= seconds
    image = _step_seconds(timings, "image build")
    wheel_builds = _step_seconds(timings, "wheel builds")
    wheelhouse = _step_seconds(timings, "wheelhouse fill")
    total = time.monotonic() - STARTED
    # Collection, the source snapshot, tests outside the routes, and teardown.
    other = total - image - wheel_builds - wheelhouse - route["1"] - route["2"]
    terminalreporter.write_line(
        "install tier timing:"
        f" image {image:.0f}s, wheels {wheel_builds:.0f}s, wheelhouse {wheelhouse:.0f}s,"
        f" route 1 {route['1']:.0f}s, route 2 {route['2']:.0f}s,"
        f" other {other:.0f}s, total {total:.0f}s"
    )


@pytest.fixture
def _installation() -> None:
    """Off here (overrides the root autouse fixture): FabricGym runs only in containers."""


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark every test here ``install``, before ``-m`` deselects by marker."""
    for item in items:
        if HERE in item.path.resolve().parents:
            item.add_marker(pytest.mark.install)


def _no_docker(reason: str) -> NoReturn:
    pytest.exit(f"The install tests need Docker: {reason}", returncode=1)


@pytest.fixture(scope="session", autouse=True)
def docker_preflight() -> None:
    """A failure, not a skip, when Docker is unusable: the tier is opt-in."""
    try:
        result = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        _no_docker("no `docker` command was found")
    except subprocess.TimeoutExpired:
        _no_docker("`docker info` did not answer within 60 s")
    if result.returncode != 0:
        _no_docker(f"`docker info` failed:\n{result.stderr.strip()}")


@pytest.fixture(scope="session", autouse=True)
def _uv_cache(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Wheel builds cache in the session's temp dir, not the developer's HOME."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("UV_CACHE_DIR", str(tmp_path_factory.mktemp("uv-cache")))
        mp.setenv("UV_PYTHON_DOWNLOADS", "never")
        yield


@pytest.fixture(scope="session")
def snapshot(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The commit under test: a copy of the working tree outside the checkout."""
    return snapshot_tree(REPO, tmp_path_factory.mktemp("snapshot"))


@pytest.fixture(scope="session")
def wheels(
    snapshot: Path, tmp_path_factory: pytest.TempPathFactory, pytestconfig: pytest.Config
) -> Wheels:
    out = tmp_path_factory.mktemp("wheels")
    started = time.monotonic()
    core = build_wheel(snapshot, out)
    _timed(pytestconfig, "wheel builds", started)
    return Wheels(dir=out, core=core.name, version=core.name.split("-")[1])


@pytest.fixture(scope="session")
def upgrade_wheel(
    snapshot: Path,
    wheels: Wheels,
    tmp_path_factory: pytest.TempPathFactory,
    pytestconfig: pytest.Config,
) -> UpgradeWheel:
    """The higher-version wheel, built beside the core wheel so /wheels holds both."""
    started = time.monotonic()
    source, version = upgrade_source(snapshot, tmp_path_factory.mktemp("upgrade-source") / "tree")
    wheel = build_wheel(source, tmp_path_factory.mktemp("upgrade-out"))
    _timed(pytestconfig, "wheel builds", started)
    shutil.copy2(wheel, wheels.dir / wheel.name)
    return UpgradeWheel(
        name=wheel.name,
        version=version,
        upgraded_text=(source / UPGRADED_FILE).read_text(),
        edited_text=(snapshot / EDITED_FILE).read_text(),
    )


# The fake plugins' source trees under fake_plugins/, by the key tests use.
FAKE_PLUGINS = {
    "plain": "fabricgym-fake-plain",
    "component": "fabricgym-fake-component",
    "failing": "fabricgym-fake-failing",
}


@pytest.fixture(scope="session")
def plugin_wheels(snapshot: Path, wheels: Wheels, pytestconfig: pytest.Config) -> dict[str, str]:
    """The fake plugins' wheels, built from the snapshot beside the core wheel; by key, the file name."""
    root = snapshot / HERE.relative_to(REPO) / "fake_plugins"
    started = time.monotonic()
    built = {key: build_wheel(root / tree, wheels.dir).name for key, tree in FAKE_PLUGINS.items()}
    _timed(pytestconfig, "wheel builds", started)
    return built


@pytest.fixture(scope="session")
def image(pytestconfig: pytest.Config, tmp_path_factory: pytest.TempPathFactory) -> str:
    """The test image, tagged by its Dockerfile's hash and built only when missing.

    buildx records each build (activity, refs) under ``BUILDX_CONFIG`` (default ``~/.docker/buildx``).
    """
    dockerfile = DOCKERFILE.read_bytes()
    tag = f"fabricgym-install-test:{hashlib.sha256(dockerfile).hexdigest()[:12]}"
    present = subprocess.run(["docker", "image", "inspect", tag], capture_output=True, timeout=60)
    if present.returncode != 0:
        started = time.monotonic()
        built = subprocess.run(
            ["docker", "build", "-t", tag, "-"],
            input=dockerfile,
            env={**os.environ, "BUILDX_CONFIG": str(tmp_path_factory.mktemp("buildx"))},
            capture_output=True,
            timeout=1800,
        )
        assert built.returncode == 0, f"docker build failed:\n{built.stderr.decode()}"
        _timed(pytestconfig, "image build", started)
    return tag


def _requires_dist(wheel: Path) -> list[str]:
    with zipfile.ZipFile(wheel) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".dist-info/METADATA"))
        metadata = zf.read(name).decode()
    return sorted(
        line.removeprefix("Requires-Dist:").strip()
        for line in metadata.splitlines()
        if line.startswith("Requires-Dist:")
    )


@pytest.fixture(scope="session")
def wheelhouse(image: str, wheels: Wheels, pytestconfig: pytest.Config) -> str:
    """A named volume holding the core wheel's dependencies, filled once by ``pip download``.

    Named by the hash of the wheel's ``Requires-Dist``, so a dependency change
    gets a new volume. ``.complete`` is written last: an interrupted fill is redone.
    """
    requires = "\n".join(_requires_dist(wheels.dir / wheels.core))
    volume = f"fabricgym-install-wheelhouse-{hashlib.sha256(requires.encode()).hexdigest()[:12]}"
    mounts = ["-v", f"{volume}:/wheelhouse", "-v", f"{wheels.dir}:/wheels:ro"]
    run = [
        "docker",
        "run",
        "--rm",
        "--label",
        LABEL,
        "-u",
        "root",
        "-e",
        "HOME=/root",
        *mounts,
        image,
        "bash",
        "-c",
    ]
    filled = subprocess.run(
        [*run, "test -f /wheelhouse/.complete"], capture_output=True, timeout=120
    )
    if filled.returncode != 0:
        started = time.monotonic()
        fill = subprocess.run(
            [
                *run,
                f"pip download --dest /wheelhouse /wheels/{wheels.core}"
                f" && rm -f /wheelhouse/{wheels.core} && touch /wheelhouse/.complete",
            ],
            capture_output=True,
            text=True,
            timeout=1800,
        )
        assert fill.returncode == 0, f"filling {volume} failed:\n{fill.stdout}{fill.stderr}"
        _timed(pytestconfig, "wheelhouse fill", started)
    return volume


@pytest.fixture
def container(image: str, wheels: Wheels, wheelhouse: str) -> Iterator[Container]:
    """A fresh container with nothing installed."""
    volumes = {str(wheels.dir): "/wheels:ro", wheelhouse: "/wheelhouse:ro"}
    with start_container(image, volumes=volumes) as c:
        yield c


@pytest.fixture
def installed(container: Container, wheels: Wheels) -> Container:
    """A fresh container with the core wheel installed."""
    container.install(wheels.core)
    return container


UV_CACHE_VOLUME = "fabricgym-install-uv-cache"
SOURCE = "/src/fabricgym"
CLONE = "/work/fabricgym"


@contextmanager
def _clone_source(image: str, snapshot: Path) -> Iterator[Container]:
    """A container in which the snapshot is a git repository at ``SOURCE``, ready to clone.

    The snapshot already left out what git ignores, so ``git add -A`` takes
    all of it. uv caches on a named volume kept across sessions, so
    ``uv sync`` writes nothing to ``~``.
    """
    volumes = {str(snapshot): "/snapshot:ro", UV_CACHE_VOLUME: "/uv-cache"}
    with start_container(image, volumes=volumes, env={"UV_CACHE_DIR": "/uv-cache"}) as c:
        # Copied as root: the snapshot is pytest's 0700 temp dir, owned by the host
        # user, so on a native Linux daemon tester (uid 1000) can read it only when
        # the host user is uid 1000 too. Docker Desktop's file sharing hides this.
        c.ok(
            f"mkdir -p /src && cp -R /snapshot {SOURCE}"
            " && chown -R tester:tester /src && chown tester:tester /uv-cache",
            cwd="/",
            user="root",
            timeout=600,
        )
        c.ok(
            f"cd {SOURCE} && git init -q"
            " && git add -A && git -c user.name=install-test"
            " -c user.email=install-test@localhost commit -q -m snapshot",
            timeout=600,
        )
        yield c


@pytest.fixture(scope="module")
def clone(image: str, snapshot: Path) -> Iterator[Container]:
    """One container per module holding a git clone of the snapshot at ``CLONE``, not set up."""
    with _clone_source(image, snapshot) as c:
        c.ok(f"git clone -q {SOURCE} {CLONE}", timeout=600)
        yield c


@pytest.fixture
def fresh_clone_container(image: str, snapshot: Path) -> Iterator[Container]:
    """A fresh container with the repository at ``SOURCE`` and nothing cloned yet."""
    with _clone_source(image, snapshot) as c:
        yield c


@pytest.fixture(scope="session")
def version(snapshot: Path) -> str:
    """The version of the commit under test, which a clone's editable install reports."""
    return str(tomllib.loads((snapshot / "pyproject.toml").read_text())["project"]["version"])
