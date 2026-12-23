"""What a methodology's discovery and checks see of the target fabric."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._utils.paths import absolutize_paths, has_path_field

Runner = Callable[[str, str, float], str]


class TargetError(RuntimeError):
    """A node could not be reached, or a command on it failed.

    Since: v1.0.0
    """


@dataclass(frozen=True)
class Target:
    """The fabric a methodology runs against: its deployed topology, experiment directory and `run_on(node, command)`.

    It is what a methodology's `discover` and every [Check][]'s `capture` and
    `verify` receive, and it reaches a [StepContext][] in a callback-workload step. Core
    builds it as `fabricgym run` resolves a topology, from the experiment
    record's `target`, and refuses a target that is not in the deployed state.
    Nothing in the record says how to reach a host: `run_on` uses each node's
    own executor and the site's credentials.

    Since: v1.0.0
    """

    label: str
    """The record's `target`, as `fabricgym run --topology` takes it; names the
    target in error messages."""
    topology: DeployedTopology
    """The deployed topology the label resolved to; its nodes are what `run_on`
    accepts."""
    directory: Path
    """The experiment's directory, `experiments/<name>/` in the results tree,
    where child processes run."""
    lab_dir: Path | None = None
    """The root of the lab hierarchy the target resolved in, for the impairments
    ledger: a lab repo, or the workspace for a target from the built-in library."""
    credential_store: Any = None
    """The site's credential store that node executors authenticate with; None
    when the target embeds no credentials."""
    runner: Runner | None = field(default=None, repr=False)
    """Replaces how `run_on` executes: `(node, command, timeout_s) -> stdout`.
    None uses each node's executor; tests pass a fake."""

    def nodes(self) -> list[str]:
        """The names of the topology's nodes, in topology order."""
        return [n.name for n in self.topology.nodes]

    def run_on(self, node: str, command: str, timeout: float = 60.0) -> str:
        """Run a command on a node; every failure is a `TargetError` naming node and command.

        `timeout` is in seconds; a node's executor takes whole seconds, so it
        is rounded up, never down to an instant timeout.
        """
        if node not in self.nodes():
            raise TargetError(
                f"{self.label} has no node {node!r}; nodes: {', '.join(self.nodes())}"
            )
        runner = self.runner or self._executor_runner
        try:
            return runner(node, command, timeout)
        except TargetError:
            raise
        except Exception as exc:  # noqa: BLE001 - every transport error reads the same
            raise TargetError(f"{node}: `{command}` failed: {exc}") from exc

    def plugin_settings[M: BaseModel](self, name: str, model: type[M]) -> M:
        """The site's `plugins.<name>` block, validated by the plugin's own `model`.

        A site without the block validates as empty, so a model whose fields
        all have defaults passes. Relative paths in the result resolve against
        the site file's directory. A validation error is a `TargetError` naming
        the field; so is a model with a path field when the deployed topology
        recorded no site directory (redeploy the target).

        Since: v1.0.0
        """
        try:
            settings = model.model_validate(self.topology.plugins.get(name, {}))
        except ValidationError as exc:
            first = exc.errors()[0]
            field_path = ".".join(str(part) for part in first["loc"])
            raise TargetError(
                f"{self.label}: site plugins.{name}: {field_path}: {first['msg']}"
            ) from exc
        if not has_path_field(model):
            return settings
        if self.topology.site_dir is None:
            raise TargetError(f"{self.label}: no site directory recorded; redeploy the target")
        return absolutize_paths(settings, Path(self.topology.site_dir))

    def _executor_runner(self, node: str, command: str, timeout: float) -> str:
        from fabricgym._infrastructure.fabric import executor_factory

        spec = next(n for n in self.topology.nodes if n.name == node)
        executor = executor_factory.create_executor(spec.executor, self.credential_store)
        # Every executor kind raises ExecutionError on a non-zero exit (check=True).
        return str(executor.execute(command, timeout=math.ceil(timeout)).stdout).strip()
