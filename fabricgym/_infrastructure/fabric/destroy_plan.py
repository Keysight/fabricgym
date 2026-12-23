"""What destroying a deployed topology will do, as data.

Each deployer's destroy is "plan the steps, then execute exactly those
steps": `PlatformDeployer.plan_destroy` builds the list from the deployed
file's records alone (no SSH, no subprocess), and `_platform_destroy` runs
that same list. `cleanup fabric -t X --plan` prints it, so what a calling
tool shows before cleanup is what cleanup then does.

A step that depends on live state (a recorded hostname still matching,
attestation passing) says so in its summary; the decision itself is made
when the step runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

DestroyAction = Literal[
    "verify-hostname",
    "verify-owner",
    "remove-lab",
    "remove-containers",
    "mark-destroyed",
    "flush-interface",
    "undo-ops",
    "attest-or-reload",
    "roundtrip-check",
    "skip",
    "refuse",
]


@dataclass(frozen=True)
class DestroyStep:
    """One action of a destroy, in the order cleanup runs them.

    `node` is None for a step about the whole deployment (a containerlab
    lab, a refusal). `commands` holds the exact strings the step sends to
    the device, when it sends a fixed list (empty otherwise).
    """

    node: str | None
    action: DestroyAction
    summary: str
    commands: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "node": self.node,
            "action": self.action,
            "summary": self.summary,
            "commands": list(self.commands),
        }
