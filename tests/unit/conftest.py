"""Unit-suite guards, and fixtures shared across unit packages.

The temporary installation every test runs in is in tests/conftest.py.
"""

import os
import shlex
import subprocess
from collections.abc import Iterator
from pathlib import PurePath

import pytest

from fabricgym._domain.visualization import CdfSpec, HeatmapSpec
from fabricgym._domain.workloads.registry import WorkloadDefinition, default_registry

# Docker commands that only read. Everything else (run, create, start, stop,
# exec, pull, compose up/down, network create, ...) creates or changes
# something on the host, so an unknown verb fails the test too.
_DOCKER_READ_ONLY = {
    "ps",
    "inspect",
    "version",
    "info",
    "images",
    "logs",
    "port",
    "top",
    "stats",
    "events",
    "history",
    "diff",
    "search",
    "help",
}
# Read-only verbs of `docker compose|network|volume|container|image|...`.
_DOCKER_GROUP_READ_ONLY = {
    "ls",
    "list",
    "inspect",
    "show",
    "df",
    "info",
    "version",
    "logs",
    "ps",
    "top",
    "port",
    "history",
    "events",
    "stats",
    "diff",
    "config",
    "images",
    "help",
}
_DOCKER_GROUPS = {
    "compose",
    "network",
    "volume",
    "container",
    "image",
    "system",
    "context",
    "builder",
    "buildx",
    "plugin",
    "node",
    "service",
    "stack",
    "swarm",
}
# Options that take a value, so the token after them is not the verb.
_DOCKER_VALUE_OPTIONS = {
    "-H",
    "--host",
    "-c",
    "--context",
    "--config",
    "-l",
    "--log-level",
    "--tlscacert",
    "--tlscert",
    "--tlskey",
    # docker compose
    "-f",
    "--file",
    "-p",
    "--project-name",
    "--project-directory",
    "--env-file",
    "--profile",
    "--ansi",
    "--progress",
    "--parallel",
}
_CLAB_READ_ONLY = {"version", "inspect", "help", "completion"}
_CLAB_VALUE_OPTIONS = {
    "-t",
    "--topo",
    "-r",
    "--runtime",
    "--log-level",
    "--timeout",
    "--name",
    "--vars",
}


def _verb(tokens: list[str], value_options: set[str]) -> tuple[str | None, list[str]]:
    """The first positional token and the tokens after it."""
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in value_options:
            i += 2
        elif token.startswith("-"):
            i += 1
        else:
            return token, tokens[i + 1 :]
    return None, []


def _tokens(args: object) -> list[str] | None:
    """``args`` as tokens, with shell strings inside them (``ssh host
    "docker run ..."``, ``sh -c ...``) split in turn."""
    if isinstance(args, (str, bytes)):
        text = args.decode() if isinstance(args, bytes) else args
        try:
            raw = shlex.split(text)
        except ValueError:
            raw = text.split()
    elif isinstance(args, (list, tuple)):
        raw = [a.decode() if isinstance(a, bytes) else str(a) for a in args]
    else:
        return None
    out: list[str] = []
    for token in raw:
        if any(c.isspace() for c in token):
            out.extend(_tokens(token) or [])
        else:
            out.append(token)
    return out


def _container_change_reason(args: object) -> str | None:
    """Name the command in ``args`` that creates or changes containers, or None."""
    tokens = _tokens(args)
    if tokens is None:
        return None
    for i, token in enumerate(tokens):
        name = PurePath(token).name
        rest = tokens[i + 1 :]
        if name in {"docker", "docker-compose"}:
            if name == "docker-compose":
                group, after = "compose", rest
            else:
                first, after = _verb(rest, _DOCKER_VALUE_OPTIONS)
                if first is None:
                    continue
                if first not in _DOCKER_GROUPS:
                    if first not in _DOCKER_READ_ONLY:
                        return f"docker {first}"
                    continue
                group = first
            verb = _verb(after, _DOCKER_VALUE_OPTIONS)[0]
            if verb is not None and verb not in _DOCKER_GROUP_READ_ONLY:
                return f"docker {group} {verb}"
        elif name == "containerlab" or token == "clab":
            verb = _verb(rest, _CLAB_VALUE_OPTIONS)[0]
            if verb is not None and verb not in _CLAB_READ_ONLY:
                return f"containerlab {verb}"
    return None


def _refusal(reason: str, args: object) -> str:
    return (
        f"unit test tried to run a real `{reason}`: {args!r}. Patch the "
        "subprocess call where the code under test looks it up, or use the "
        "fake Docker in tests/unit/fake_docker.py."
    )


def _fail_on_refusals(refused: list[str]) -> None:
    """Fail the test if the guard refused anything, swallowed or not."""
    if refused:
        pytest.fail("\n".join(refused), pytrace=False)


@pytest.fixture(autouse=True)
def _no_real_container_changes(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Fail any unit test that really runs a command that creates or changes
    containers (``docker run``, ``compose up``, ``containerlab deploy``, ...).

    A unit test whose mock misses its target otherwise deploys a lab onto,
    or tears down, whatever runs on the machine (a ``just test-clab`` lab, a
    developer's own). Every ``subprocess`` entry point, asyncio's included,
    constructs a ``Popen``, so guarding its constructor covers them all;
    ``os.system``, ``os.posix_spawn*`` and ``os.exec*`` bypass it and are
    guarded too. Read-only commands (``docker ps``/``inspect``, ``compose
    config``/``ps``, ``containerlab version``/``inspect``) still run.

    A refused command raises ``AssertionError`` where it was launched, and is
    also recorded and fails the test at teardown: a CLI runner or an ``except
    Exception`` in the code under test would otherwise swallow the error and
    let the test pass for the wrong reason.
    """
    refused: list[str] = []

    def refuse(reason: str, args: object) -> AssertionError:
        refused.append(_refusal(reason, args))
        return AssertionError(refused[-1])

    real_init = subprocess.Popen.__init__

    def guarded_init(self, args, *a, **kw):  # type: ignore[no-untyped-def]
        reason = _container_change_reason(args)
        if reason is not None:
            raise refuse(reason, args)
        real_init(self, args, *a, **kw)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded_init)

    def guard_os(name: str, argv_index: int) -> None:
        real = getattr(os, name, None)
        if real is None:
            return

        def guarded(*a, **kw):  # type: ignore[no-untyped-def]
            argv = a[argv_index] if len(a) > argv_index else None
            reason = _container_change_reason(argv)
            if reason is not None:
                raise refuse(reason, argv)
            return real(*a, **kw)

        monkeypatch.setattr(os, name, guarded)

    guard_os("system", 0)
    for name in ("posix_spawn", "posix_spawnp", "execv", "execve"):
        guard_os(name, 1)

    yield refused
    _fail_on_refusals(refused)


# Shared by the reporting and CLI report tests.
@pytest.fixture
def fake_plugin():
    """Register a fake `vendor.fake` workload with two chart specs; clean up after."""
    defn = WorkloadDefinition(
        vendor="vendor",
        name="fake",
        description="Fake workload for workload-diagnostics tests",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,
        chart_specs=[
            CdfSpec(
                title="Fake CDF",
                source_key="qp",
                columns=["lat"],
                x_axis="Latency",
            ),
            HeatmapSpec(
                title="Fake Heatmap",
                source_key="qp",
                row="a",
                col="b",
                value="v",
            ),
        ],
    )
    default_registry.register(defn)
    yield defn
    # Cleanup: the registry doesn't expose `unregister` today, so pop directly
    # from the internal map.
    default_registry._workloads.pop(defn.qualified_name, None)
