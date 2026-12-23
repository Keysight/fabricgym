"""Test-only executor shim: satisfies the NOS adapters' executor
`execute_single`/`execute_batch` calling convention via real `docker exec`
subprocess calls, so `LinuxAdapter` can be driven against a live clab
container without SSH. Production executors are unchanged.
"""

from __future__ import annotations

import subprocess


class DockerExecExecutor:
    def __init__(self, container: str) -> None:
        self._container = container

    def execute_single(self, command: str, timeout: int = 30) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "exec", self._container, "sh", "-lc", command],
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def execute_batch(self, commands: list[str], timeout: int = 60) -> bool:
        """Run each command as its own `docker exec`; raise on the first failure."""
        for command in commands:
            result = self.execute_single(command, timeout=timeout)
            if result.returncode != 0:
                raise RuntimeError(
                    f"docker exec failed on {self._container}: {command}\n{result.stderr}"
                )
        return True
