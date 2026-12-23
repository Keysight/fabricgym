"""
Pydantic models for port forwarding configuration.
"""

from typing import Optional, Union

from pydantic import BaseModel, Field


class ServiceTemplate(BaseModel):
    """Service port mapping template."""

    local: int = Field(ge=1024, le=65535, description="Local port")
    remote: int = Field(ge=1, le=65535, description="Remote port")


class HostForwardConfig(BaseModel):
    """Port forward configuration for a host."""

    services: Union[str, list[str]] = Field(
        default="all", description="Services to forward: 'all' or list of service names"
    )
    offset: int = Field(default=0, ge=0, description="Port offset to apply to all services")
    auto_detected: bool = Field(
        default=False, description="Whether this host was auto-detected (e.g., DevPod)"
    )


class ServiceOverride(BaseModel):
    """Override specific service ports for a host."""

    local: int = Field(ge=1024, le=65535)
    remote: int = Field(ge=1, le=65535)


class PortForwardConfig(BaseModel):
    """Complete port forward configuration."""

    services: dict[str, ServiceTemplate] = Field(
        default_factory=dict, description="Service port templates"
    )
    hosts: dict[str, HostForwardConfig] = Field(
        default_factory=dict, description="Per-host forwarding configuration"
    )
    overrides: dict[str, dict[str, ServiceOverride]] = Field(
        default_factory=dict, description="Explicit port overrides: {hostname: {service: override}}"
    )


class ForwardTunnel(BaseModel):
    """Active or planned SSH tunnel."""

    host: str
    service: str
    local_port: int = Field(ge=1024, le=65535)
    remote_port: int = Field(ge=1, le=65535)
    ssh_target: str
    pid: Optional[int] = None

    @property
    def name(self) -> str:
        """Unique identifier for this tunnel."""
        return f"{self.host}-{self.service}"

    @property
    def display(self) -> str:
        """Human-readable display string."""
        return f"[{self.host}:{self.service}] {self.local_port}->{self.remote_port}"
