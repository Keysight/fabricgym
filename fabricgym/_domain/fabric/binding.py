from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.spec import CounterPollConfig, L2Config


class NodeOverride(BaseModel):
    """Per-logical-node binding override.

    Carries only the fields needed to express template-vs-default
    deviations: a different profile name, or per-node template-param
    overrides. Physical facts (host, credentials, kind) live in the
    PhysicalInventory artifact.
    """

    model_config = ConfigDict(extra="forbid")

    profile: str
    defaults: dict[str, int | str] = {}
    config_mode: str = "managed"
    config_source: str | None = None
    qos: str | None = None
    l2: L2Config | None = None
    counter_poll: CounterPollConfig | None = None


class RoleBinding(BaseModel):
    """Template-to-role binding. Platform-agnostic. The same binding works
    against a 4-switch lab, a 64-switch containerlab sim, or a 1000-switch
    production fabric, given a matching inventory.
    """

    model_config = ConfigDict(extra="forbid")

    file_kind: str = "binding"
    defaults: dict[NodeRole, str]
    overrides: dict[str, NodeOverride] = {}
    template_params: dict[str, Any] = {}
    # Per-role resolved `qos:` (cascades from defaults/roles/nodes tiers, unlike
    # `config:` -- see fabric_resolver._reject_tier_config). Absent role => no qos.
    qos_defaults: dict[NodeRole, str] = {}
    # Per-role resolved `l2:` (cascades like qos_defaults). Values are
    # cascade-collapsed and complete (vlan always set — see L2Config.resolved).
    l2_defaults: dict[NodeRole, L2Config] = {}
    # Per-switch-role resolved `counter_poll:` (cascades like l2_defaults).
    counter_poll_defaults: dict[NodeRole, CounterPollConfig] = {}

    @field_validator(
        "defaults", "qos_defaults", "l2_defaults", "counter_poll_defaults", mode="before"
    )
    @classmethod
    def _coerce_role_keys(cls, v: dict) -> dict:
        return {NodeRole(k) if isinstance(k, str) else k: v_ for k, v_ in v.items()}

    @model_validator(mode="before")
    @classmethod
    def _reject_legacy_credentials(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        if "credentials" in data:
            raise ValueError(
                "Binding-level 'credentials' was removed; the PhysicalInventory now owns "
                "per-node credentials. Move this entry into your inventory file's "
                "`defaults.credentials` (or per-node `credentials:`)."
            )
        for name, override in (data.get("overrides") or {}).items():
            if isinstance(override, dict):
                if "credentials" in override:
                    raise ValueError(
                        f"Override for '{name}' carries 'credentials', which was removed "
                        "from the binding shape. Move this to the matching inventory "
                        "node's `credentials:` field."
                    )
                for legacy_key in ("mgmt_ip", "control_address"):
                    if legacy_key in override:
                        raise ValueError(
                            f"Override for '{name}' carries '{legacy_key}', which is not "
                            "part of the binding shape. Move this to the matching inventory "
                            "node's `host:` field (the inventory key replaces the bound "
                            "override here)."
                        )
        return data

    def profile_for(self, node_name: str, role: NodeRole) -> str:
        if node_name in self.overrides:
            return self.overrides[node_name].profile
        return self.defaults[role]

    def profile_and_overrides_for(
        self, node_name: str, role: NodeRole
    ) -> tuple[str, dict[str, int | str]]:
        if node_name in self.overrides:
            override = self.overrides[node_name]
            return override.profile, dict(override.defaults)
        return self.defaults[role], {}

    def config_for(self, node_name: str) -> tuple[str, str | None]:
        """The (config_mode, config_source) for a node: verbatim configs carry
        a resolved blob path; everything else stays managed."""
        if node_name in self.overrides:
            override = self.overrides[node_name]
            return override.config_mode, override.config_source
        return "managed", None

    def qos_for(self, node_name: str, role: NodeRole) -> str | None:
        """The resolved `qos:` for a node: a per-node override (if set) beats
        the role-level default; unlike `profile`, "no override" falls through
        to the role default rather than requiring an explicit entry."""
        if node_name in self.overrides:
            override_qos = self.overrides[node_name].qos
            if override_qos is not None:
                return override_qos
        return self.qos_defaults.get(role)

    def l2_for(self, node_name: str, role: NodeRole) -> L2Config | None:
        """The resolved `l2:` block for a node: a per-node override (if set)
        beats the role-level default (mirrors qos_for)."""
        if node_name in self.overrides:
            override_l2 = self.overrides[node_name].l2
            if override_l2 is not None:
                return override_l2
        return self.l2_defaults.get(role)

    def counter_poll_for(self, node_name: str, role: NodeRole) -> CounterPollConfig | None:
        """The resolved `counter_poll:` block for a node: a per-node override
        (if set) beats the role-level default (mirrors l2_for)."""
        if node_name in self.overrides:
            override_cp = self.overrides[node_name].counter_poll
            if override_cp is not None:
                return override_cp
        return self.counter_poll_defaults.get(role)
