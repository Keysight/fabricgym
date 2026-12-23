from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


class InterfaceNaming(BaseModel):
    """Data-plane interface naming scheme for a NOS."""

    format: str = Field(
        description='Interface name pattern with an {n} placeholder, e.g. "eth{n}" or "Ethernet{n}".'
    )
    start: int = Field(default=1, description="Value of {n} for the first data-plane port.")
    stride: int = Field(
        default=1,
        description="Increment of {n} between consecutive ports (e.g. 4 for lane-numbered SONiC ports).",
    )

    def resolve(self, port_index: int, **kwargs: int) -> str:
        n = self.start + (port_index - 1) * self.stride
        return self.format.format(n=n, **kwargs)

    @classmethod
    def from_shorthand(cls, pattern: str) -> InterfaceNaming:
        return cls(format=pattern, start=1, stride=1)


class DeviceProfile(BaseModel):
    """A reusable device archetype: how one device type (NOS + version) is
    configured, independent of any particular fabric or lab. Fabric roles
    select a profile via ``nos`` + ``routing``, or explicitly via ``profile:``.
    """

    file_kind: str = Field(
        default="profile",
        description="Discriminator identifying this file's kind for lint/tooling.",
    )
    name: str = Field(
        description=(
            "Profile name, referenced from fabric roles:/nodes: — explicitly via "
            "`profile:`, or resolved from `nos` + `routing`."
        )
    )
    kind: str = Field(
        description=(
            'Device kind this profile configures (e.g. "sonic", "linux"). Must have a '
            "`kind_mappings` entry in the target platform."
        )
    )
    nos_version: str = Field(
        description=(
            "NOS version string; fills the platform's `image_template` and is recorded "
            "on bound nodes."
        )
    )
    nos_interface_naming: InterfaceNaming = Field(
        description=(
            'Data-plane interface naming for this NOS: a shorthand pattern string ("eth{n}") '
            "or an explicit format/start/stride object."
        )
    )
    defaults: dict[str, int | str] = Field(
        default={},
        description=(
            "Config defaults for nodes using this profile (e.g. `mtu`); values from the "
            "fabric file's defaults:/roles:/nodes: blocks override them."
        ),
    )
    fabric_link_config: list[str] = Field(
        default=[],
        description=(
            "Command templates rendered once per fabric-facing link; placeholders like "
            "{interface}, {ip}, {prefix_len}, {mtu} are filled from the bound topology."
        ),
    )
    host_link_config: list[str] = Field(
        default=[],
        description=(
            "Command templates rendered once per host-facing link; same placeholders as "
            "`fabric_link_config`."
        ),
    )
    global_config: list[str] = Field(
        default=[],
        description="Command templates run once per node (e.g. sysctls, feature enables).",
    )
    routing: list[str] | None = Field(
        default=None,
        description=(
            'Routing preset name(s) (e.g. "frr-bgp") selecting the harness routing recipe '
            "rendered for this device; a plain string is accepted for a single preset."
        ),
    )
    startup_config: str | None = Field(
        default=None,
        description=(
            "Startup-config template, resolved at build time with {node_name} and the merged "
            "defaults; used by device kinds whose platform `config_method` is startup_config."
        ),
    )
    l1_speed_mode: str | None = Field(
        default=None,
        description=(
            "Default L1 speed mode for this device type; per-node inventory values override it."
        ),
    )
    lldp_advisory: bool | None = Field(
        default=None,
        description=(
            "When true, LLDP drift on links toward nodes of this profile is "
            "reported as a warning instead of aborting deploy. For emulator "
            "chassis ports whose LLDP is only valid after the first workload "
            "session establishes the fanouts."
        ),
    )

    @field_validator("routing", mode="before")
    @classmethod
    def _coerce_routing(cls, v: str | list[str] | None) -> list[str] | None:
        if v is None:
            return None
        if isinstance(v, str):
            return [v]
        return v

    @field_validator("nos_interface_naming", mode="before")
    @classmethod
    def _coerce_interface_naming(cls, v: str | dict | InterfaceNaming) -> InterfaceNaming | dict:
        if isinstance(v, str):
            return InterfaceNaming.from_shorthand(v)
        return v

    @model_validator(mode="before")
    @classmethod
    def _reject_old_interface_naming_key(cls, data: Any) -> Any:
        if isinstance(data, dict) and "interface_naming" in data:
            raise ValueError(
                "Profile field 'interface_naming' was renamed to 'nos_interface_naming'. "
                "Update the YAML key (values unchanged)."
            )
        return data

    @model_validator(mode="before")
    @classmethod
    def _reject_moved_l2_block(cls, data: Any) -> Any:
        if isinstance(data, dict) and "l2" in data:
            raise ValueError(
                "Profile field 'l2' moved to the fabric file: declare "
                "vlan/member_links/tagged/svi_ip under the defaults:/roles:/"
                "nodes: `l2:` block. Profiles are reusable device archetypes; "
                "VLANs and gateway subnets are fabric design intent."
            )
        return data
