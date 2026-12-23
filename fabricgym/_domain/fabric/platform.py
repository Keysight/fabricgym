from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fabricgym._domain.fabric.spec import RoleConfig


class AddressingConfig(BaseModel):
    """How L3 addressing is sourced for a platform.

    - ``allocate``: fabricgym picks fabric/host IPs from configured pools
      and pushes them at deploy time. Requires the *_base fields.
    - ``adopt``: fabricgym reads existing IPs from the live fabric at build
      time (cascade-adopt) and treats those as the bound plan.
    - ``none``: fabricgym does not manage L3 for this platform. Bound
      interfaces keep ``ip=None, prefix_len=None``; downstream validation,
      drift, and deploy skip the L3 path. L2/QoS state (VLANs, SVIs, QoS
      from profile blocks) still deploys via the desired-state merge path.
      Use for L2-only labs where the data-plane endpoints assign their own
      IPs out-of-band (e.g. AresONE, where the traffic generator's own
      controller owns chassis-side L3 at workload-run time, leaving the
      leaf as a pure L2 switch).
    """

    model_config = ConfigDict(extra="forbid")

    source: Literal["allocate", "adopt", "none"] = Field(
        description=(
            "Where L3 addresses come from: allocate (fabricgym assigns from the pools "
            "below), adopt (read from the live fabric at build time), or none "
            "(fabricgym does not manage L3)."
        )
    )
    fabric_base: str | None = Field(
        default=None,
        description="Pool for point-to-point fabric links (required when source: allocate).",
    )
    host_base: str | None = Field(
        default=None,
        description="Pool for host-facing subnets (required when source: allocate).",
    )
    fabric_prefix: int = Field(default=31, description="Prefix length carved per fabric link.")
    host_prefix: int = Field(default=24, description="Prefix length carved per host-facing subnet.")

    @model_validator(mode="after")
    def _validate_source_fields(self) -> AddressingConfig:
        if self.source == "allocate":
            for field in ("fabric_base", "host_base"):
                if getattr(self, field) is None:
                    raise ValueError(f"addressing.{field} required when source: allocate")
        return self


class ContainerlabSsh(BaseModel):
    """How a containerlab node with ``config_method: ssh`` is reached and readied.

    A VM image (vrnetlab's) boots its own NOS inside the container, takes no
    ``exec:`` lines, and is configured over SSH once it is up.
    """

    username: str = Field(description="SSH login the image ships with.")
    password: str = Field(description="Password of that login.")
    sudo: bool = Field(
        default=False,
        description="Prefix `sudo ` to every command that does not already start with it.",
    )
    prepare_commands: list[str] = Field(
        default=[],
        description=(
            "Commands run first, before the node's own configuration: for example, "
            "clearing a factory configuration and waiting for the services it restarts."
        ),
    )
    ready_timeout_s: int = Field(
        default=900,
        ge=1,
        description=(
            "Seconds to wait for the container to report healthy and then for SSH to answer."
        ),
    )


class KindMapping(BaseModel):
    """How one device kind (a profile's ``kind``) is realized on this platform."""

    image_template: str | None = Field(
        default=None,
        description=(
            "Container image with a {nos_version} placeholder, filled from the node's "
            "profile (containerlab platforms)."
        ),
    )
    image_source: str | None = Field(
        default=None,
        description=(
            "How to obtain the image when no registry publishes it, with {nos_version} "
            "and {image} placeholders. Set, a containerlab deploy first checks that the "
            "image is in the local Docker and, when it is not, stops with these "
            "instructions instead of letting containerlab try to pull it."
        ),
    )
    version_check: str | None = Field(
        default=None,
        description=(
            "Reserved: command to verify the running NOS version. Not consumed by "
            "shipped deployers yet."
        ),
    )
    config_method: str = Field(
        description=(
            'How configuration reaches the device: "exec" (commands run in the '
            'container), "ssh" (commands over SSH once the node is up; on containerlab, '
            'see `ssh`), or "startup_config" (a rendered startup file).'
        )
    )
    clab_kind: str | None = Field(
        default=None,
        description='containerlab node kind (e.g. "linux", "cisco_n9kv").',
    )
    boot_delay: int = Field(
        default=0,
        description="Seconds to wait after boot before applying exec-based config.",
    )
    endpoint_format: str | None = Field(
        default=None,
        description=(
            "Container-side name of each link endpoint, with an {index} placeholder: the "
            "port's 1-based position in the profile's interface naming (containerlab "
            'platforms; e.g. "eth{index}" for an image that creates its own NOS-named '
            "ports from eth1, eth2, ...). Unset: the NOS interface name. Configs and the "
            "bound and deployed files keep the NOS names."
        ),
    )
    boot_commands: list[str] = Field(
        default=[],
        description=(
            "Commands run in each container of this kind after `boot_delay` and before "
            "the node's own exec-based config, to adapt the image to it (containerlab "
            "platforms)."
        ),
    )
    resources: dict[str, str | int | float] = Field(
        default={},
        description=(
            "Container resource settings passed through to containerlab "
            "(e.g. memory, cpu, shm_size)."
        ),
    )
    env: dict[str, str] = Field(
        default={},
        description="Environment variables set on the container (containerlab platforms).",
    )
    access: dict[str, str] = Field(
        default={},
        description=(
            "Reserved: access hints for this device kind. Not consumed by shipped deployers yet."
        ),
    )

    ssh: ContainerlabSsh | None = Field(
        default=None,
        description=(
            "SSH access and preparation for `config_method: ssh` nodes on a containerlab "
            "platform, which requires it there. Physical platforms reach their devices "
            "with the credentials store instead."
        ),
    )

    telemetry: list[str] | Literal["none"] = Field(
        description=(
            "The telemetry sources that cover nodes of this kind on this platform, or "
            "`none` for deliberately unmonitored. Required."
        ),
    )

    @field_validator("telemetry")
    @classmethod
    def _telemetry_not_empty(
        cls, value: list[str] | Literal["none"]
    ) -> list[str] | Literal["none"]:
        if value == []:
            raise ValueError(
                "telemetry must list at least one source; write `telemetry: none` "
                "for a kind that is deliberately unmonitored"
            )
        return value

    def telemetry_sources(self) -> list[str]:
        """The declared sources, `[]` for `none`."""
        return [] if self.telemetry == "none" else list(self.telemetry)

    def resolve_image(self, nos_version: str) -> str | None:
        if self.image_template is None:
            return None
        return self.image_template.format(nos_version=nos_version)

    def resolve_image_source(self, nos_version: str) -> str | None:
        """`image_source` filled in for one NOS version, or None when unset."""
        if self.image_source is None or self.image_template is None:
            return None
        image = self.image_template.format(nos_version=nos_version)
        return self.image_source.format(nos_version=nos_version, image=image)


_ROLE_DEFAULTS_EXAMPLE = (
    "role_defaults:\n"
    "  spine: {nos: sonic, version: '202012', routing: frr-bgp}\n"
    "  leaf: {nos: sonic, version: '202012', routing: frr-bgp}\n"
    "  host: {nos: linux}"
)


class PlatformRoleDefaults(BaseModel):
    """The platform tier of the role cascade: the device each logical role
    gets before a fabric file's ``defaults:``, ``roles:`` and ``nodes:``
    tiers override it.

    Every logical role needs an entry, because every build resolves all
    three. ``config:`` (a verbatim per-node blob) is not allowed here.
    """

    model_config = ConfigDict(extra="forbid")

    spine: RoleConfig = Field(
        description="Default for the spine tier (spine and super_spine nodes)."
    )
    leaf: RoleConfig = Field(description="Default for the leaf tier (leaf and rail nodes).")
    host: RoleConfig = Field(description="Default for host nodes.")

    @model_validator(mode="after")
    def _reject_config(self) -> PlatformRoleDefaults:
        for role in ("spine", "leaf", "host"):
            if getattr(self, role).config is not None:
                raise ValueError(
                    f"role_defaults.{role}: config: is per-node only; set it under a "
                    f"fabric file's nodes:<node_name> instead"
                )
        return self

    def for_role(self, logical_role: str) -> RoleConfig:
        """The default for one logical role (``spine``, ``leaf`` or ``host``)."""
        if logical_role not in ("spine", "leaf", "host"):
            raise ValueError(
                f"unknown logical role {logical_role!r}; expected one of spine/leaf/host"
            )
        rc: RoleConfig = getattr(self, logical_role)
        return rc


class PlatformMapping(BaseModel):
    """A deployment platform: the default L3 addressing policy, the default
    device per role, and how each device kind is realized on it. Selected by
    a site's ``where:``.
    """

    file_kind: str = Field(
        default="platform",
        description="Discriminator identifying this file's kind for lint/tooling.",
    )
    name: str = Field(
        description=(
            'Platform name referenced by sites via `where:` (e.g. "containerlab", "physical").'
        )
    )
    addressing: AddressingConfig = Field(
        description="Platform-default L3 addressing policy; sites may override it."
    )
    deployer: str | None = Field(
        default=None,
        description=(
            'The deployer that realizes this platform (e.g. "containerlab", '
            '"physical"). Defaults to the platform\'s own name, and to '
            '"physical" for a name starting with "physical-".'
        ),
    )
    role_defaults: PlatformRoleDefaults = Field(
        description=(
            "Required. The default device for each logical role (spine, leaf, host) "
            "on this platform: the bottom tier of the role cascade, which a fabric "
            "file's `defaults:`, `roles:` and `nodes:` override."
        )
    )
    kind_mappings: dict[str, KindMapping] = Field(
        description="Per device-kind realization details, keyed by profile `kind`."
    )

    @model_validator(mode="before")
    @classmethod
    def _require_role_defaults(cls, data: Any) -> Any:
        # A plain "Field required" does not tell a lab author what to write;
        # name the key and show its shape.
        if isinstance(data, dict) and "role_defaults" not in data:
            raise ValueError(
                f"platform {data.get('name', '?')!r} has no role_defaults: block. Every "
                f"platform file must name the default device for each logical role, "
                f"for example:\n{_ROLE_DEFAULTS_EXAMPLE}\n"
                f"Copy the block from the shipped platform closest to yours "
                f"(`fabricgym fabric list platforms`)."
            )
        return data

    @property
    def deployer_name(self) -> str:
        """The deployer this platform names, with the default applied."""
        return self.deployer or default_deployer_for(self.name)


def default_deployer_for(platform_name: str) -> str:
    """The deployer a platform uses when its file names none.

    A platform's own name, except that ``physical-*`` variants (e.g.
    ``physical-l2``) share the ``physical`` deployer: they differ only in
    addressing and kind mappings. Also used when no platform file resolves,
    so a bound or deployed file from before the ``deployer:`` key still
    finds its deployer.
    """
    if platform_name.startswith("physical-"):
        return "physical"
    return platform_name
