"""How a SONiC plan or full replacement reaches the switch.

Moved from the physical deployer unchanged: the SONiC driver's
`plan_batches`, `apply_plan` and `apply_replace` call these. Each takes the
driver so its `wrap_session` and `save_command` shape the batches.
"""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING, Any

from fabricgym.fabric import require_ssh

if TYPE_CHECKING:
    from fabricgym.fabric import MergeCommandPlan, NodeSession, NOSAdapter


def overlay_batch(adapter: NOSAdapter, overlay: dict[str, Any]) -> list[str]:
    """The batch that pushes a config_db overlay via ``sonic-cfggen --write-to-db`` (docs/site/contributing/design/desired-state-deploy.md#sonic-applier).

    Base64-encoded to avoid the same shell-quoting hazards `_resolve_routing`
    already works around for config bodies.
    """
    encoded = base64.b64encode(json.dumps(overlay).encode("utf-8")).decode("ascii")
    batch: list[str] = adapter.wrap_session(
        [
            f"sh -c 'echo {encoded} | base64 -d > /tmp/fabricgym_overlay.json'",
            "sudo sonic-cfggen -j /tmp/fabricgym_overlay.json --write-to-db",
        ]
    )
    return batch


def plan_batches(adapter: NOSAdapter, mcp: MergeCommandPlan) -> list[list[str]]:
    """The batches one MergeCommandPlan is pushed as: pre+commands, then
    overlay (the plan's `native` payload), then save. Pure: destroy's plan
    shows exactly these strings."""
    batches: list[list[str]] = []
    combined_commands = mcp.pre_commands + mcp.commands
    if combined_commands:
        batches.append(adapter.wrap_session(combined_commands))
    if mcp.native:
        batches.append(overlay_batch(adapter, mcp.native))
    if mcp.save:
        save_cmd = adapter.save_command()
        if save_cmd:
            batches.append([save_cmd])
    return batches


def apply_plan(session: NodeSession, adapter: NOSAdapter, mcp: MergeCommandPlan) -> None:
    """Push one MergeCommandPlan, batch by batch (`plan_batches`).

    Shared by deploy's merge-apply step and destroy's merge-teardown step so
    the two can never diverge in how a plan reaches the device.
    """
    executor = require_ssh(session)
    for batch in plan_batches(adapter, mcp):
        executor.execute_batch(batch)


def apply_replace(session: NodeSession, adapter: NOSAdapter, config_db: dict[str, Any]) -> None:
    """Push a full config_db document + ``config reload -y``. Shared by deploy's
    strict attestation-fallback reload and destroy's strict baseline restore --
    both are "load this whole document".

    Base64-encoded for the same shell-quoting reasons `overlay_batch` avoids.
    """
    encoded = base64.b64encode(json.dumps(config_db).encode("utf-8")).decode("ascii")
    require_ssh(session).execute_batch(
        adapter.wrap_session(
            [
                f"sh -c 'echo {encoded} | base64 -d > /tmp/fabricgym_config_db.json'",
                "cp /tmp/fabricgym_config_db.json /etc/sonic/config_db.json",
                "config reload -y",
            ]
        )
    )
