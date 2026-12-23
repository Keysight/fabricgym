"""A fake `docker`/`containerlab` for tests that select and remove containers.

It stands in for `subprocess.run` (install it with `install(monkeypatch)`):
`docker ps -a --filter label=... --format {{.ID}}` and `docker [container]
inspect` answer from a table of containers (an unknown name exits 1, as
Docker does); `docker rm -f` and `containerlab destroy -t <file>` (direct,
under sudo, or through `docker run ... containerlab`) remove from it;
`docker run -d --name ... --label ... -v ...` adds a running container, and
`docker stop`/`restart` change its state; `docker compose -p <project> -f
<file> up|ps|down|restart` manages one container per `compose_services` entry,
labelled as Compose labels them (project, service, working directory) plus
the `fabricgym.*` labels the managed compose file interpolates from
`FABRICGYM_LABEL_*`, and a compose call without `-p` fails the test. Every
call is recorded. A removal or
stop of a container the test did not mark `removable` fails the test, and so
does any command the fake does not know, so a test cannot remove something by
accident and still pass.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

import pytest


@dataclass
class FakeContainer:
    name: str
    labels: dict[str, str]
    id: str = ""
    mounts: dict[str, str] = field(default_factory=dict)
    """Bind mounts, source path to destination path."""
    running: bool = True

    def __post_init__(self) -> None:
        if not self.id:
            self.id = f"id-{self.name}"


@dataclass
class FakeDocker:
    containers: list[FakeContainer]
    removable: set[str] = field(default_factory=set)
    failing_topo_files: set[str] = field(default_factory=set)
    calls: list[list[str]] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    started: list[FakeContainer] = field(default_factory=list)
    compose_services: list[str] = field(
        default_factory=lambda: ["prometheus", "fabricgym_exporter"]
    )
    destroyed_topo_files: list[str] = field(default_factory=list)

    @classmethod
    def of(
        cls, containers: Iterable[FakeContainer], *, removable: Iterable[str] = ()
    ) -> FakeDocker:
        return cls(containers=list(containers), removable=set(removable))

    def install(self, monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
        monkeypatch.setattr(subprocess, "run", self)
        return self

    @property
    def removal_calls(self) -> list[list[str]]:
        return [c for c in self.calls if _is_removal(c)]

    def __call__(self, cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        result = self._dispatch([str(t) for t in cmd], kwargs)
        if kwargs.get("check") and result.returncode != 0:
            raise subprocess.CalledProcessError(
                result.returncode, result.args, result.stdout, result.stderr
            )
        return result

    def _dispatch(
        self, tokens: list[str], kwargs: Mapping[str, Any] | None = None
    ) -> subprocess.CompletedProcess:
        self.calls.append(tokens)
        if tokens[:2] == ["docker", "compose"]:
            return self._compose(tokens, kwargs or {})
        names = {PurePath(t).name for t in tokens}
        if names & {"containerlab", "clab"} and "destroy" in tokens:
            return self._clab_destroy(tokens)
        if tokens[:2] == ["docker", "ps"]:
            return self._ps(tokens)
        if tokens[:2] == ["docker", "inspect"]:
            return self._inspect(tokens[2:])
        if tokens[:3] == ["docker", "container", "inspect"]:
            return self._inspect(tokens[3:])
        if tokens[:3] == ["docker", "rm", "-f"]:
            for ref in tokens[3:]:
                self._remove(self._find(ref).name)
            return _done(tokens, "")
        if tokens[:2] == ["docker", "run"] and not names & {"containerlab", "clab"}:
            return self._run(tokens)
        if tokens[:2] in (["docker", "stop"], ["docker", "restart"]):
            return self._set_running(tokens, running=tokens[1] == "restart")
        raise AssertionError(f"FakeDocker: unexpected command {tokens!r}")

    @property
    def compose_calls(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["docker", "compose"] and c[2:3] != ["version"]]

    def _compose(self, tokens: list[str], kwargs: Mapping[str, Any]) -> subprocess.CompletedProcess:
        if tokens[2:3] == ["version"]:
            return _done(tokens, "Docker Compose version v2.30.0")
        if "-p" not in tokens:
            raise AssertionError(f"FakeDocker: compose call without -p: {tokens!r}")
        project = tokens[tokens.index("-p") + 1]
        rest = tokens[2:]
        for flag in ("-p", "-f"):
            if flag in rest:
                i = rest.index(flag)
                del rest[i : i + 2]
        sub, args = rest[0], rest[1:]
        members = [c for c in self.containers if c.labels.get(_PROJECT) == project]
        if sub == "ps":
            lines = [
                json.dumps(
                    {
                        "Name": c.name,
                        "Service": c.labels.get("com.docker.compose.service", ""),
                        "State": "running" if c.running else "exited",
                    }
                )
                for c in members
            ]
            return _done(tokens, "".join(f"{line}\n" for line in lines))
        if sub == "down":
            for c in members:
                self._remove(c.name)
            return _done(tokens, "")
        if sub == "restart":
            for c in members:
                c.running = True
            return _done(tokens, "")
        if sub == "up":
            env = kwargs.get("env") or {}
            labels = {key: env[var] for var, key in _COMPOSE_LABEL_ENV.items() if env.get(var)}
            for service in self.compose_services:
                name = f"{project}-{service}-1"
                existing = self._lookup(name)
                if existing is not None:
                    existing.running = True
                    continue
                container = FakeContainer(
                    name=name,
                    labels={
                        _PROJECT: project,
                        "com.docker.compose.service": service,
                        _WORKING_DIR: str(kwargs.get("cwd", "")),
                        **labels,
                    },
                )
                self.containers.append(container)
                self.started.append(container)
            return _done(tokens, "")
        raise AssertionError(f"FakeDocker: unexpected compose command {tokens!r}")

    def _lookup(self, ref: str) -> FakeContainer | None:
        for c in self.containers:
            if ref in (c.name, c.id):
                return c
        return None

    def _find(self, ref: str) -> FakeContainer:
        found = self._lookup(ref)
        if found is None:
            raise AssertionError(f"FakeDocker: no container {ref!r}")
        return found

    def _run(self, tokens: list[str]) -> subprocess.CompletedProcess:
        name, labels, mounts = "", {}, {}
        args = iter(tokens[2:])
        for tok in args:
            if tok == "--name":
                name = next(args)
            elif tok == "--label":
                key, _, value = next(args).partition("=")
                labels[key] = value
            elif tok == "-v":
                src, _, rest = next(args).partition(":")
                mounts[src] = rest.split(":")[0]
            elif tok in ("-e", "--network"):
                next(args)
        if not name:
            raise AssertionError(f"FakeDocker: docker run without --name: {tokens!r}")
        if self._lookup(name) is not None:
            return subprocess.CompletedProcess(
                tokens, 125, "", f'Conflict. The container name "/{name}" is already in use'
            )
        container = FakeContainer(name=name, labels=labels, mounts=mounts)
        self.containers.append(container)
        self.started.append(container)
        return _done(tokens, f"{container.id}\n")

    def _set_running(self, tokens: list[str], *, running: bool) -> subprocess.CompletedProcess:
        for ref in tokens[2:]:
            container = self._lookup(ref)
            if container is None:
                return subprocess.CompletedProcess(tokens, 1, "", f"No such container: {ref}")
            if not running and container.name not in self.removable:
                raise AssertionError(
                    f"FakeDocker: stopped {container.name!r}, which the test did not allow"
                )
            container.running = running
        return _done(tokens, "")

    def _remove(self, name: str) -> None:
        if name not in self.removable:
            raise AssertionError(f"FakeDocker: removed {name!r}, which the test did not allow")
        self.containers = [c for c in self.containers if c.name != name]
        self.removed.append(name)

    def _ps(self, tokens: list[str]) -> subprocess.CompletedProcess:
        filters = [tokens[i + 1] for i, t in enumerate(tokens) if t == "--filter"]
        selected = [c for c in self.containers if all(_matches(c.labels, f) for f in filters)]
        return _done(tokens, "".join(f"{c.id}\n" for c in selected))

    def _inspect(self, refs: list[str]) -> subprocess.CompletedProcess:
        found = [c for c in (self._lookup(r) for r in refs) if c is not None]
        body = [
            {
                "Id": c.id,
                "Name": f"/{c.name}",
                "Config": {"Labels": dict(c.labels)},
                "State": {"Running": c.running},
                "Mounts": [
                    {"Type": "bind", "Source": src, "Destination": dst}
                    for src, dst in c.mounts.items()
                ],
            }
            for c in found
        ]
        missing = [r for r in refs if self._lookup(r) is None]
        if missing:
            return subprocess.CompletedProcess(
                ["docker", "inspect", *refs],
                1,
                json.dumps(body),
                "".join(f"Error: No such object: {r}\n" for r in missing),
            )
        return _done(["docker", "inspect", *refs], json.dumps(body))

    def _clab_destroy(self, tokens: list[str]) -> subprocess.CompletedProcess:
        topo = tokens[tokens.index("-t") + 1]
        self.destroyed_topo_files.append(topo)
        if topo in self.failing_topo_files:
            return subprocess.CompletedProcess(tokens, 1, "", "destroy blew up")
        for c in [c for c in self.containers if c.labels.get("clab-topo-file") == topo]:
            self._remove(c.name)
        return _done(tokens, "")


_PROJECT = "com.docker.compose.project"
_WORKING_DIR = "com.docker.compose.project.working_dir"
# What telemetry/docker-compose.yml interpolates into each service's labels.
_COMPOSE_LABEL_ENV = {
    "FABRICGYM_LABEL_BOOTSTRAP": "fabricgym.bootstrap",
    "FABRICGYM_LABEL_USER": "fabricgym.user",
    "FABRICGYM_LABEL_INSTALLATION": "fabricgym.installation",
}


def _matches(labels: Mapping[str, str], flt: str) -> bool:
    kind, _, spec = flt.partition("=")
    if kind != "label":
        raise AssertionError(f"FakeDocker: unsupported filter {flt!r}")
    key, eq, value = spec.partition("=")
    return key in labels and (not eq or labels[key] == value)


def _is_removal(tokens: list[str]) -> bool:
    names = {PurePath(t).name for t in tokens}
    if tokens[:2] == ["docker", "compose"] and "down" in tokens:
        return True
    return (tokens[:2] in (["docker", "rm"], ["docker", "stop"])) or (
        bool(names & {"containerlab", "clab"}) and "destroy" in tokens
    )


def _done(tokens: list[str], stdout: str) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(tokens, 0, stdout, "")
