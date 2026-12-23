"""Shipped-defaults registry for the single-file resolver: the NOS-to-profile
pick (read from each NOS definition) and the role vocabulary. Per-platform
role defaults live in each platform file's `role_defaults:` block, not here.
See docs/site/contributing/design/fabric-model.md#role-cascade."""

from __future__ import annotations

from fabricgym._domain.fabric.spec import RoleConfig
from fabricgym._infrastructure.fabric import nos_registry

# Emulator NOS tokens: the host role is backed by a chassis (inventory.chassis),
# not authored as per-port nodes. Today: AresONE (internal kind "ixos").
EMULATOR_NOS: frozenset[str] = frozenset({"keysight-aresone"})


def registered_emulator_nos(registry: nos_registry.NosRegistry) -> frozenset[str]:
    """The emulator NOS tokens some definition in ``registry`` provides."""
    return frozenset(
        token for defn in registry.definitions() for token in defn.nos_tokens & EMULATOR_NOS
    )


# Named QoS profiles a role/node may request via `qos:`. Config generation is
# now implemented via the desired-state deploy path (the driver's qos_overlay).
# The resolved value lands on BoundNode.qos for plan-2 `requires:` gating.
QOS_VOCABULARY: frozenset[str] = frozenset({"roce-lossless"})


def _profile_rows() -> dict[tuple[str, str, frozenset[str]], str]:
    """Every definition's default-profile rows, keyed as (nos token, role, presets)."""
    return {
        (row.kind, row.role, row.presets): row.profile
        for defn in nos_registry.default_nos_registry().definitions()
        for row in defn.profile_rows
    }


def profile_for(nos: str, role: str, presets: list[str]) -> str:
    key = (nos, role, frozenset(presets))
    table = _profile_rows()
    if key not in table:
        if "l2" in presets:
            raise ValueError(
                "the 'l2' preset was removed: declare L2 intent in the fabric "
                "file's defaults:/roles:/nodes: `l2:` block instead, and drop "
                "'l2' from presets (the plain profile is picked without it)"
            )
        raise ValueError(
            f"no shipped profile for nos={nos!r} role={role!r} presets={presets!r}; "
            f"author a custom profile under fabric/profiles/ and name it with `profile:`"
        )
    return table[key]


def expand_role(logical: str) -> list[str]:
    result = {"spine": ["spine", "super_spine"], "leaf": ["leaf", "rail"], "host": ["host"]}.get(
        logical
    )
    if result is None:
        raise ValueError(f"unknown logical role {logical!r}; expected one of spine/leaf/host")
    return result


def merge_role(base: RoleConfig, over: RoleConfig) -> RoleConfig:
    data = base.model_dump(mode="json", exclude_none=True)
    over_data = over.model_dump(mode="json", exclude_none=True)
    base_l2, over_l2 = data.get("l2"), over_data.get("l2")
    base_cp, over_cp = data.get("counter_poll"), over_data.get("counter_poll")
    data.update(over_data)
    if base_l2 is not None and over_l2 is not None:
        # l2 is the one sub-model in the cascade; merge its fields so a
        # nodes-tier `l2: {svi_ip: ...}` refines, not replaces, the
        # roles-tier block (exclude_none keeps unset fields out).
        data["l2"] = {**base_l2, **over_l2}
    if base_cp is not None and over_cp is not None:
        data["counter_poll"] = {**base_cp, **over_cp}
    return RoleConfig.model_validate(data)
