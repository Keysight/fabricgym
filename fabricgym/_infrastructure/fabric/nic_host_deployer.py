"""The ``nic-host`` deployer: one Linux host with several NICs, over SSH.

Each fabric node is a NIC of one host (whatever is cabled to those NICs is
wired out of band). Deploy flushes and addresses each bound interface and
brings it up; destroy flushes it. Serves every platform whose file says
``deployer: nic-host``; its records live under that platform's name.
"""

from __future__ import annotations

from datetime import datetime, timezone

import structlog

from fabricgym._config import get_validator
from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._domain.fabric.deployed import (
    DeployedInterface,
    DeployedLink,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._infrastructure.fabric.addressing import declared_addressing_from_bound
from fabricgym._infrastructure.fabric.destroy_plan import DestroyStep
from fabricgym._infrastructure.fabric.protocols import PlatformDeployer
from fabricgym._utils.ssh import SSHError, get_interface_ip, ssh_exec

logger = structlog.get_logger(__name__)


def _flush_command(interface: str) -> str:
    return f"sudo ip addr flush dev {interface}"


class NicHostDeployer(PlatformDeployer):
    """Address the NICs of one Linux host over SSH."""

    def __init__(self, ssh_host: str, platform_source: str | None = None) -> None:
        """`platform_source` is the platform file's `addressing.source`, or None
        when the file was not available (cleanup works without it)."""
        self._ssh_host = ssh_host
        self._platform_source = platform_source

    def _resolve_ssh_target(self, require_user: bool = True) -> str:
        """Resolve the SSH target using the config validator."""
        if "@" in self._ssh_host:
            # An explicit user@host is the answer; nothing to look up or ask.
            return self._ssh_host
        hostname = self._parse_hostname(self._ssh_host)
        validator = get_validator()
        validator.validate_host_access(hostname, require_user=require_user)
        return validator.settings.get_ssh_target(hostname, require_user=require_user)

    @staticmethod
    def _parse_hostname(ssh_host: str) -> str:
        """Extract hostname from SSH target (strips username if present)."""
        if "@" in ssh_host:
            return ssh_host.split("@", 1)[1]
        return ssh_host

    def deploy(self, bound: BoundTopology) -> DeployedTopology:
        """Configure NICs via SSH and return a DeployedTopology."""
        ssh_target = self._resolve_ssh_target(require_user=True)

        logger.info(
            "deploying_nic_host",
            topology_name=bound.name,
            ssh_host=ssh_target,
            num_nodes=len(bound.nodes),
        )

        # On `none` the bound's IPs are declared intent, carried in `addressing`
        # for plugins and never configured on a NIC. The site's recorded mode
        # wins; without one, the platform file's own source applies.
        source = bound.addressing_source or self._platform_source
        manages_l3 = source != "none"

        # Build stamps each interface's address on its bound record; a
        # (node, port) -> ip lookup fills peer_ip on each DeployedInterface.
        bound_ip = {
            (n.name, i.name): i.ip if manages_l3 else None
            for n in bound.nodes
            for i in n.interfaces
        }

        def _peer_ip(peer_name: str, peer_port: str) -> str | None:
            return bound_ip.get((peer_name, peer_port))

        deployed_nodes: list[DeployedNode] = []
        for bnode in bound.nodes:
            fabric_ip: str | None = None
            fabric_interface = ""
            interfaces: list[DeployedInterface] = []

            for bi in bnode.interfaces:
                if bi.ip is None or not manages_l3:
                    # The bound leaves L3 on this NIC unmanaged.
                    logger.warning(
                        "nic_unaddressed",
                        node=bnode.name,
                        interface=bi.name,
                    )
                    interfaces.append(
                        DeployedInterface(
                            name=bi.name,
                            ip=None,
                            prefix_len=None,
                            peer=bi.peer,
                            peer_port=bi.peer_port,
                            peer_ip=_peer_ip(bi.peer, bi.peer_port),
                            l1_speed_mode=bi.l1_speed_mode,
                        )
                    )
                    continue

                if bi.prefix_len is None:
                    raise RuntimeError(
                        f"{bnode.name}/{bi.name}: bound interface has ip {bi.ip} "
                        f"but no prefix_len; rebuild the bound"
                    )
                ip_addr = bi.ip
                prefix_len = bi.prefix_len
                ip_cidr = f"{ip_addr}/{prefix_len}"

                # Configure NIC via SSH
                try:
                    ssh_exec(
                        ssh_target,
                        f"sudo ip addr flush dev {bi.name}",
                        check=False,
                    )
                    commands = [
                        f"sudo ip addr add {ip_cidr} dev {bi.name}",
                        f"sudo ip link set {bi.name} up",
                    ]
                    ssh_exec(ssh_target, " && ".join(commands), check=True)

                    discovered_ip = get_interface_ip(ssh_target, bi.name)
                    if not discovered_ip:
                        raise RuntimeError(
                            f"Failed to configure IP on {bi.name}: "
                            f"no IP discovered after configuration"
                        )

                    # Use the first interface's IP as fabric_ip
                    if not fabric_ip:
                        fabric_ip = discovered_ip
                        fabric_interface = bi.name

                    logger.info(
                        "nic_configured",
                        node=bnode.name,
                        interface=bi.name,
                        ip=discovered_ip,
                    )

                except SSHError as e:
                    logger.error(
                        "nic_configuration_failed",
                        node=bnode.name,
                        interface=bi.name,
                        error=str(e),
                    )
                    raise RuntimeError(f"Failed to configure {bi.name} on {bnode.name}: {e}") from e

                interfaces.append(
                    DeployedInterface(
                        name=bi.name,
                        ip=ip_addr,
                        prefix_len=prefix_len,
                        peer=bi.peer,
                        peer_port=bi.peer_port,
                        peer_ip=_peer_ip(bi.peer, bi.peer_port),
                        l1_speed_mode=bi.l1_speed_mode,
                    )
                )

            deployed_nodes.append(
                DeployedNode(
                    name=bnode.name,
                    role=bnode.role,
                    tier=bnode.tier,
                    group=bnode.group,
                    profile=bnode.profile,
                    kind=bnode.kind,
                    nos_version=bnode.nos_version,
                    fabric_ip=fabric_ip,
                    control_address="",
                    interfaces=interfaces,
                    executor=ExecutorConfig.model_validate(
                        {
                            "type": "ssh",
                            "host": ssh_target,
                            "interface": fabric_interface,
                        }
                    ),
                    gnmi=bnode.gnmi,
                    telemetry=bnode.telemetry,
                )
            )

        deployed_links = [
            DeployedLink(
                src_node=lk.src_node,
                src_port=lk.src_port,
                dst_node=lk.dst_node,
                dst_port=lk.dst_port,
            )
            for lk in bound.links
        ]

        logger.info("nic_host_deployed", topology_name=bound.name)

        return DeployedTopology(
            name=bound.name,
            state=DeploymentState.DEPLOYED,
            platform=bound.platform,
            deployer="nic-host",
            deployed_at=datetime.now(timezone.utc).isoformat(),
            nodes=deployed_nodes,
            links=deployed_links,
            measured_bandwidth_gbps=None,
            platform_stash={bound.platform: {"ssh_host": self._ssh_host}},
            addressing=None if manages_l3 else declared_addressing_from_bound(bound, "none"),
            bound_source_hash=bound.content_hash(),
            plugins=bound.plugins,
            site_dir=bound.site_dir,
        )

    def _stashed_ssh_host(self, deployed: DeployedTopology) -> str:
        """The SSH host deploy recorded, under the platform's stash key."""
        stash = deployed.platform_stash.get(deployed.platform, {})
        host = stash.get("ssh_host") if isinstance(stash, dict) else None
        return host if isinstance(host, str) else self._ssh_host

    def plan_destroy(
        self,
        deployed: DeployedTopology,
        credentials: CredentialStore | None,
        *,
        force: bool = False,
    ) -> list[DestroyStep]:
        """One `flush-interface` per node interface, in node order."""
        return [step for step, _ in self._planned_destroy(deployed)]

    def _planned_destroy(self, deployed: DeployedTopology) -> list[tuple[DestroyStep, str]]:
        """Each step paired with the interface it flushes."""
        ssh_host = self._stashed_ssh_host(deployed)
        return [
            (
                DestroyStep(
                    node=node.name,
                    action="flush-interface",
                    summary=(
                        f"Flushes every address on {iface.name} of {node.name} over SSH to "
                        f"{ssh_host}; a failure warns and cleanup continues."
                    ),
                    commands=(_flush_command(iface.name),),
                ),
                iface.name,
            )
            for node in deployed.nodes
            for iface in node.interfaces
        ]

    def _platform_destroy(self, deployed: DeployedTopology, *, force: bool = False) -> None:
        """Flush IPs from NICs via SSH: run the planned flush-interface steps."""
        planned = self._planned_destroy(deployed)
        ssh_host = self._stashed_ssh_host(deployed)
        hostname = self._parse_hostname(ssh_host)

        try:
            validator = get_validator()
            ssh_target = validator.settings.get_ssh_target(hostname, require_user=False)
        except Exception:  # noqa: BLE001
            ssh_target = ssh_host

        logger.info(
            "destroying_nic_host",
            topology_name=deployed.name,
            num_nodes=len(deployed.nodes),
        )

        for step, interface in planned:
            self._execute_step(step, interface, ssh_target)

        logger.info("nic_host_destroyed", topology_name=deployed.name)

    def _execute_step(self, step: DestroyStep, interface: str, ssh_target: str) -> None:
        try:
            ssh_exec(ssh_target, step.commands[0], check=False)
            logger.debug("nic_cleaned", node=step.node, interface=interface)
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "nic_cleanup_failed",
                node=step.node,
                interface=interface,
                error=str(e),
            )
