"""SONiC owned-scope attestation: scoped config_db diffs over the ownership set.

Moved from the core attestation module unchanged: the SONiC driver's
`scoped_diff` and `attest_owned` call these. Pure -- no executor IO.
"""

from __future__ import annotations

from typing import Any

from fabricgym.fabric import AttestationResult, NodeDesiredState
from fabricgym.sonic import counter_poll as sonic_counter_poll
from fabricgym.sonic import state as sonic_state

PORT_OWNED_FIELDS = ("mtu", "admin_status")


def attest_owned(
    live: dict[str, Any], target: dict[str, Any], desired: NodeDesiredState
) -> AttestationResult:
    """Owned-scope comparison (permissive): mismatches inside the ownership
    set fail; everything else is informational."""
    mismatches, info = scoped_configdb_diff(target, live, desired, labels=("intended", "live"))
    return AttestationResult(scope="owned", diff_lines=mismatches, info_lines=info)


def scoped_configdb_diff(
    baseline: dict[str, Any],
    post: dict[str, Any],
    desired: NodeDesiredState,
    *,
    labels: tuple[str, str] = ("before", "after"),
) -> tuple[list[str], list[str]]:
    """Compare two SONiC config_db snapshots, scoped by ownership (docs/site/contributing/design/desired-state-deploy.md#ownership-set):
    keys inside the ownership set must match exactly (hard failure);
    everything else is reported informationally only -- other users may
    legitimately have changed shared config. Pure and unit-testable without
    executors.
    """
    owned = sonic_state.owned_configdb_keys(desired)
    owned_mismatches: list[str] = []
    unowned_diffs: list[str] = []
    owned_ports = {i.name for i in desired.interfaces}
    owned_bundles = {b.name for b in desired.bundles}
    owned_poll_groups = (
        {k.partition("|")[2] for k in sonic_counter_poll.overlay_for(desired.counter_poll)}
        if desired.counter_poll is not None
        else set()
    )

    tables = set(baseline) | set(post)
    for table in tables:
        keys = set(baseline.get(table, {})) | set(post.get(table, {}))
        for key in keys:
            b, p = baseline.get(table, {}).get(key), post.get(table, {}).get(key)
            scoped = (table == "PORT" and key in owned_ports) or (
                table == "PORTCHANNEL" and key in owned_bundles
            )
            poll_scoped = table == sonic_counter_poll.TABLE and key in owned_poll_groups
            if scoped or poll_scoped:
                # Field-scoped entries: owned fields are policed, the rest of
                # a counter-poll entry is informational, PORT/PORTCHANNEL's
                # other attrs are not ours to police at all.
                fields = sorted(set(b or {}) | set(p or {})) if poll_scoped else PORT_OWNED_FIELDS
                for field in fields:
                    bv, pv = (b or {}).get(field), (p or {}).get(field)
                    if bv == pv:
                        continue
                    flat = f"{table}|{key}|{field}"
                    (owned_mismatches if flat in owned else unowned_diffs).append(
                        f"{flat}: {labels[0]}={bv!r} {labels[1]}={pv!r}"
                    )
                continue  # other attrs (PORT lanes/speed/fec, PORTCHANNEL min_links, ...) aren't ours to police
            if b == p:
                continue
            flat = f"{table}|{key}"
            (owned_mismatches if flat in owned else unowned_diffs).append(
                f"{flat}: {labels[0]}={b!r} {labels[1]}={p!r}"
            )
    return owned_mismatches, unowned_diffs
