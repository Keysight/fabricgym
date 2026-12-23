"""A throwaway container to install FabricGym into, driven through `docker exec`."""

from __future__ import annotations

import json
import shlex
import subprocess
import uuid
import warnings
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

import pexpect

from ._pty import PtySession

LABEL = "fabricgym-install-test=1"

# A terminal wide enough that no prompt or report line wraps.
PTY_ROWS, PTY_COLUMNS = 50, 300

# Prints {relative path: sha256 hex} for every file below argv[1] ({} when it is missing).
_TREE = """
import hashlib, json, os, sys
root = os.path.expanduser(sys.argv[1])
tree = {}
for dirpath, _, filenames in os.walk(root):
    for name in filenames:
        path = os.path.join(dirpath, name)
        with open(path, "rb") as f:
            tree[os.path.relpath(path, root)] = hashlib.sha256(f.read()).hexdigest()
print(json.dumps(tree))
"""


def _quote_path(path: str) -> str:
    """``shlex.quote``, except that a leading ``~`` or ``~/`` still means the user's HOME."""
    if path == "~":
        return path
    if path.startswith("~/"):
        return "~/" + shlex.quote(path[2:])
    return shlex.quote(path)


@dataclass(frozen=True)
class Result:
    code: int
    out: str
    err: str


class Container:
    def __init__(self, name: str) -> None:
        self.name = name
        self._sessions: list[PtySession] = []

    def _exec(
        self,
        script: str,
        *,
        cwd: str,
        env: Mapping[str, str] | None,
        user: str,
        timeout: float,
        stdin: str | None = None,
    ) -> Result:
        cmd = ["docker", "exec"]
        if stdin is not None:
            cmd.append("-i")
        for key, value in (env or {}).items():
            cmd += ["-e", f"{key}={value}"]
        cmd += ["-u", user, "-w", cwd, self.name, "bash", "-c", script]
        proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout)
        return Result(proc.returncode, proc.stdout, proc.stderr)

    def run(
        self,
        script: str,
        *,
        cwd: str = "/home/tester",
        env: Mapping[str, str] | None = None,
        user: str = "tester",
        timeout: float = 300,
    ) -> Result:
        """Run ``script`` with bash in the container, so ``~``, ``cd`` and ``env -u`` work."""
        return self._exec(script, cwd=cwd, env=env, user=user, timeout=timeout)

    def python(
        self,
        code: str,
        *,
        cwd: str = "/tmp",
        env: Mapping[str, str] | None = None,
        timeout: float = 300,
    ) -> Result:
        """Run ``code`` with the container's ``python3``, from a temp file removed afterwards.

        ``-I`` keeps ``cwd`` and the script's directory off ``sys.path``, so the script
        sees only what is installed.
        """
        script = 'f=$(mktemp) && cat > "$f" && python3 -I "$f"; rc=$?; rm -f "$f"; exit $rc'
        return self._exec(script, cwd=cwd, env=env, user="tester", timeout=timeout, stdin=code)

    def pty(
        self,
        command: str,
        *,
        cwd: str = "/home/tester",
        env: Mapping[str, str] | None = None,
        timeout: float = 30,
    ) -> PtySession:
        """Run ``command`` with bash under a pseudo-terminal, as the user typing it would.

        ``timeout`` bounds each wait for output and the wait for the exit status.
        """
        cmd = ["exec", "-it", "-e", f"COLUMNS={PTY_COLUMNS}", "-e", f"LINES={PTY_ROWS}"]
        for key, value in (env or {}).items():
            cmd += ["-e", f"{key}={value}"]
        cmd += ["-u", "tester", "-w", cwd, self.name, "bash", "-c", command]
        with warnings.catch_warnings():
            # pytest's own threads trip forkpty's warning; the child execs docker at once.
            warnings.filterwarnings(
                "ignore", "This process .* is multi-threaded", DeprecationWarning
            )
            child = pexpect.spawn(
                "docker",
                cmd,
                encoding="utf-8",
                codec_errors="replace",
                dimensions=(PTY_ROWS, PTY_COLUMNS),
                timeout=timeout,
            )
        session = PtySession(child, timeout)
        self._sessions.append(session)
        return session

    def close_sessions(self) -> None:
        for session in self._sessions:
            session.close()

    def ok(self, script: str, **kw) -> Result:  # type: ignore[no-untyped-def]
        """``run``, asserting it exits 0."""
        result = self.run(script, **kw)
        assert result.code == 0, (
            f"`{script}` exited {result.code}\n--- stdout\n{result.out}--- stderr\n{result.err}"
        )
        return result

    def read(self, path: str) -> str:
        return self.ok(f"cat -- {_quote_path(path)}").out

    def write(self, path: str, text: str) -> None:
        result = self._exec(
            f"cat > {_quote_path(path)}",
            cwd="/home/tester",
            env=None,
            user="tester",
            timeout=60,
            stdin=text,
        )
        assert result.code == 0, f"writing {path} failed: {result.err}"

    def exists(self, path: str) -> bool:
        return self.run(f"test -e {_quote_path(path)}").code == 0

    def tree(self, root: str) -> dict[str, str]:
        """Files below ``root``, as relative path to sha256 hex; ``{}`` when ``root`` is missing."""
        out = self.ok(f"python3 -c {shlex.quote(_TREE)} {shlex.quote(root)}").out
        tree: dict[str, str] = json.loads(out)
        return tree

    def install(self, *wheel_names: str, flags: str = "") -> None:
        """pip-install wheels from /wheels into the container's Python, as root, offline."""
        wheels = " ".join(shlex.quote(f"/wheels/{name}") for name in wheel_names)
        self.ok(
            f"pip install --no-index --find-links /wheelhouse {flags} {wheels}",
            cwd="/",
            env={"HOME": "/root"},
            user="root",
        )


@contextmanager
def start_container(
    image: str, *, volumes: Mapping[str, str], env: Mapping[str, str] | None = None
) -> Iterator[Container]:
    """A running container from ``image``, removed on exit.

    ``volumes`` maps a host path or volume name to its mount spec in the
    container (``/wheels:ro``).
    """
    name = f"fabricgym-install-{uuid.uuid4().hex[:12]}"
    cmd = ["docker", "run", "-d", "--init", "--label", LABEL, "--name", name]
    for source, target in volumes.items():
        cmd += ["-v", f"{source}:{target}"]
    for key, value in (env or {}).items():
        cmd += ["-e", f"{key}={value}"]
    cmd += [image, "sleep", "infinity"]
    container: Container | None = None
    try:
        started = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        assert started.returncode == 0, f"docker run failed: {started.stderr}"
        container = Container(name)
        yield container
    finally:
        if container is not None:
            container.close_sessions()
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=120)
