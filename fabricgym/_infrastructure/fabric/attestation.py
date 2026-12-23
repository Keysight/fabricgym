"""Config attestation: export-and-diff evidence that a deploy landed exactly
the intended config (docs/site/contributing/design/desired-state-deploy.md#attestation). Pure --
no executor IO. Owned-scope attestation is the driver's (`NOSAdapter.attest_owned`,
`NOSAdapter.scoped_diff`)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from fabricgym._domain.fabric.desired import NodeDesiredState

# Tables excluded from full-file attestation. Deliberately maintained
# (docs/site/contributing/design/desired-state-deploy.md#known-limitations): a table belongs here only when the device itself
# rewrites it at runtime in ways no deploy controls. Starts empty.
VOLATILE_TABLES: frozenset[str] = frozenset()


class AttestationResult(BaseModel):
    """The outcome of comparing live config with the intended config.

    Deploy reports it after convergence: strict convergence compares the
    whole config, permissive convergence only what fabricgym owns.

    Since: v1.0.0
    """

    model_config = ConfigDict(extra="forbid")

    scope: Literal["full", "owned"] = Field(
        description="`full` compares the whole config, `owned` only the ownership set."
    )
    diff_lines: list[str] = Field(
        default=[], description="One line per mismatch; any line fails the attestation."
    )
    info_lines: list[str] = Field(
        default=[], description="Out-of-scope differences, reported only (owned scope only)."
    )

    def ok(self) -> bool:
        """True when there is no mismatch inside the compared scope."""
        return not self.diff_lines


def attest_full(live: dict[str, Any], target: dict[str, Any]) -> AttestationResult:
    """Whole-config comparison at table|key granularity (strict).

    Both snapshots are the driver's own, compared as opaque values.

    Args:
        live: The device's snapshot, mapping a table name to ``{key: value}``.
        target: The intended snapshot, in the same shape.

    Returns:
        A `full`-scope result with one line per differing table and key.

    Since: v1.0.0
    """
    lines: list[str] = []
    for table in sorted((set(live) | set(target)) - VOLATILE_TABLES):
        keys = set(live.get(table, {})) | set(target.get(table, {}))
        for key in sorted(keys):
            have = live.get(table, {}).get(key)
            want = target.get(table, {}).get(key)
            if have != want:
                lines.append(f"{table}|{key}: live={have!r} intended={want!r}")
    return AttestationResult(scope="full", diff_lines=lines)


_LINUX_BRIDGE = "br-fg"


def _linux_owned_devices(desired: NodeDesiredState) -> set[str]:
    devices = {i.name for i in desired.interfaces}
    devices.update(f"{_LINUX_BRIDGE}.{svi.vlan}" for svi in desired.svis)
    if desired.vlans or desired.vlan_members or desired.svis:
        devices.add(_LINUX_BRIDGE)
    return devices


def linux_scoped_diff(
    baseline: dict[str, Any], post: dict[str, Any], desired: NodeDesiredState
) -> tuple[list[str], list[str]]:
    """Linux scoped diff, the Linux driver's `scoped_diff`: `fetch_config_snapshot`
    returns `{"links", "addrs", "bridge_vlan"}` lists keyed by `ifname`,
    compared per-device (per section) rather than per-config_db-key. Owned
    devices are the desired port names plus `br-fg`/`br-fg.{vid}`.
    """
    owned = _linux_owned_devices(desired)
    owned_mismatches: list[str] = []
    unowned_diffs: list[str] = []

    for section in ("links", "addrs", "bridge_vlan"):
        before_by_dev = {e["ifname"]: e for e in baseline.get(section, []) if "ifname" in e}
        after_by_dev = {e["ifname"]: e for e in post.get(section, []) if "ifname" in e}
        for dev in set(before_by_dev) | set(after_by_dev):
            b, p = before_by_dev.get(dev), after_by_dev.get(dev)
            if b == p:
                continue
            entry = f"{section}|{dev}: before={b!r} after={p!r}"
            (owned_mismatches if dev in owned else unowned_diffs).append(entry)
    return owned_mismatches, unowned_diffs
