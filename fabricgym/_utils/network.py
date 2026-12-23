"""
Network utilities for bandwidth measurement and connectivity testing.

Core bandwidth measurement functionality extracted from scripts/survey_fabric.py.
Provides FabricSurveyor for comprehensive fabric health checks.
"""

import json
import random
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Optional, Protocol

import structlog
from pydantic import BaseModel, Field

logger = structlog.get_logger(__name__)


class CommandExecutor(Protocol):
    """Protocol for executing commands (Docker or SSH)."""

    def execute(self, command: str, timeout: int = 30) -> subprocess.CompletedProcess:
        """Execute command and return result."""
        ...


class BandwidthMeasurementError(Exception):
    """Bandwidth measurement failed."""

    pass


def measure_bandwidth_iperf3(
    server_executor: CommandExecutor,
    client_executor: CommandExecutor,
    duration_sec: int = 10,
    port: int = 5201,
) -> float:
    """
    Measure bandwidth between two hosts using iperf3.

    Args:
        server_executor: Executor for server host
        client_executor: Executor for client host
        duration_sec: Test duration in seconds
        port: iperf3 port (default: 5201)

    Returns:
        Bandwidth in Gbps

    Raises:
        BandwidthMeasurementError: If measurement fails

    Example:
        >>> # With Docker executors
        >>> server = DockerExecutor("clab-clos-host1")
        >>> client = DockerExecutor("clab-clos-host2")
        >>> bandwidth = measure_bandwidth_iperf3(server, client, duration_sec=5)
        >>> print(f"Bandwidth: {bandwidth:.2f} Gbps")
    """
    logger.info("bandwidth_measurement_start", duration_sec=duration_sec, port=port)

    # Start iperf3 server in background
    server_cmd = f"iperf3 -s -1 -p {port} -D"  # -D for daemon mode

    try:
        server_result = server_executor.execute(server_cmd, timeout=5)
        if server_result.returncode != 0:
            raise BandwidthMeasurementError(
                f"Failed to start iperf3 server: {server_result.stderr}"
            )

        # Wait for server to be ready
        import time

        time.sleep(1)

        # Run iperf3 client with JSON output
        client_cmd = f"iperf3 -c <server_ip> -p {port} -t {duration_sec} -J"

        # TODO: Get actual server IP from topology
        # For now, this is a template - actual implementation needs IP resolution

        client_result = client_executor.execute(client_cmd, timeout=duration_sec + 10)

        if client_result.returncode != 0:
            raise BandwidthMeasurementError(f"iperf3 client failed: {client_result.stderr}")

        # Parse JSON output
        iperf_data = json.loads(client_result.stdout)
        bits_per_second: float = iperf_data["end"]["sum_received"]["bits_per_second"]
        gbps: float = bits_per_second / 1e9

        logger.info("bandwidth_measured", gbps=gbps, duration_sec=duration_sec)

        return gbps

    except json.JSONDecodeError as e:
        logger.error("iperf3_json_parse_failed", error=str(e))
        raise BandwidthMeasurementError(f"Failed to parse iperf3 JSON: {e}") from e

    except Exception as e:
        logger.error("bandwidth_measurement_failed", error=str(e))
        raise BandwidthMeasurementError(f"Bandwidth measurement failed: {e}") from e


def ping_test(executor: CommandExecutor, target_ip: str, count: int = 3, timeout: int = 2) -> bool:
    """
    Test connectivity to target IP using ping.

    Args:
        executor: Command executor
        target_ip: IP address to ping
        count: Number of ping packets
        timeout: Timeout per packet in seconds

    Returns:
        True if any ping succeeds

    Example:
        >>> executor = DockerExecutor("clab-clos-host1")
        >>> reachable = ping_test(executor, "10.0.1.2")
    """
    command = f"ping -c {count} -W {timeout} {target_ip}"

    try:
        result = executor.execute(command, timeout=(count * timeout) + 5)
        success = result.returncode == 0

        logger.debug("ping_test", target_ip=target_ip, success=success)

        return success

    except Exception as e:
        logger.warning("ping_test_failed", target_ip=target_ip, error=str(e))
        return False


def check_tcp_port(executor: CommandExecutor, target_ip: str, port: int, timeout: int = 2) -> bool:
    """
    Check if TCP port is reachable.

    Args:
        executor: Command executor
        target_ip: IP address
        port: TCP port number
        timeout: Connection timeout in seconds

    Returns:
        True if port is reachable

    Example:
        >>> executor = DockerExecutor("clab-clos-host1")
        >>> reachable = check_tcp_port(executor, "10.0.1.2", 5201)
    """
    # Use nc (netcat) for TCP port test
    command = f"timeout {timeout} nc -zv {target_ip} {port} 2>&1"

    try:
        result = executor.execute(command, timeout=timeout + 2)
        success = result.returncode == 0 or "succeeded" in result.stdout.lower()

        logger.debug("tcp_port_test", target_ip=target_ip, port=port, success=success)

        return success

    except Exception as e:
        logger.warning("tcp_port_test_failed", target_ip=target_ip, port=port, error=str(e))
        return False


# =============================================================================
# Fabric Survey Models and Classes
# =============================================================================


class NodeInfo(BaseModel):
    """Information about a fabric node."""

    name: str
    role: str  # "host", "leaf", "spine", "switch"
    fabric_ip: Optional[str] = None
    control_address: Optional[str] = None
    container_id: Optional[str] = None
    ssh_host: Optional[str] = None

    model_config = {"extra": "allow"}


class KernelSettings(BaseModel):
    """Kernel network settings."""

    bridge_nf_iptables: str = "n/a"
    bridge_nf_ip6tables: str = "n/a"
    ip_forward: str = "n/a"


class BridgeInfo(BaseModel):
    """Bridge configuration info."""

    exists: bool = False
    ports: str = ""


class ConnectivityTest(BaseModel):
    """Result of a connectivity test."""

    src: str
    dst: str
    src_ip: str
    dst_ip: str
    success: bool


class BandwidthSample(BaseModel):
    """Single bandwidth measurement sample."""

    src: str
    dst: str
    src_ip: str
    dst_ip: str
    throughput_gbps: float


class BandwidthResult(BaseModel):
    """Bandwidth measurement result."""

    measured_gbps: float
    test_duration_seconds: int = 10
    host_pairs_tested: int
    samples: list[BandwidthSample] = Field(default_factory=list)
    error: Optional[str] = None


class NodeSurvey(BaseModel):
    """Survey result for a single node."""

    name: str
    role: str
    fabric_ip: Optional[str] = None
    control_address: Optional[str] = None
    access_method: str = "unknown"
    settings: Optional[KernelSettings] = None
    bridge: Optional[BridgeInfo] = None
    connectivity: dict[str, bool] = Field(default_factory=dict)
    error: Optional[str] = None


class SurveySummary(BaseModel):
    """Summary of survey results."""

    total_nodes: int
    surveyed_nodes: int
    connectivity_tests: int
    successful_tests: int
    failed_tests: int
    success_rate: float
    host_to_host_tests: int
    host_to_host_successful: int
    host_to_host_rate: float


class FabricSurvey(BaseModel):
    """Complete fabric survey results."""

    timestamp: str
    nodes: list[NodeSurvey]
    connectivity: list[ConnectivityTest]
    bandwidth: BandwidthResult
    summary: SurveySummary


class FabricSurveyError(Exception):
    """Fabric survey operation failed."""

    pass


class FabricSurveyor:
    """
    Survey fabric connectivity and bandwidth.

    Supports both containerlab (Docker) and physical (SSH) topologies.

    Example:
        >>> surveyor = FabricSurveyor()
        >>> nodes = [
        ...     NodeInfo(name="host1", role="host", container_id="abc123"),
        ...     NodeInfo(name="host2", role="host", container_id="def456"),
        ... ]
        >>> result = surveyor.survey(nodes, docker_host="fabricgym.devpod")
        >>> print(f"Bandwidth: {result.bandwidth.measured_gbps} Gbps")
    """

    def __init__(
        self,
        ssh_user: Optional[str] = None,
        max_workers: int = 10,
        bandwidth_test_duration: int = 10,
        bandwidth_test_pairs: int = 2,
        max_retries: int = 3,
    ):
        """
        Initialize surveyor.

        Args:
            ssh_user: SSH username for physical nodes
            max_workers: Max parallel workers for survey
            bandwidth_test_duration: iperf3 test duration in seconds
            bandwidth_test_pairs: Number of host pairs to test
            max_retries: Max retries for bandwidth tests
        """
        self.ssh_user = ssh_user
        self.max_workers = max_workers
        self.bandwidth_test_duration = bandwidth_test_duration
        self.bandwidth_test_pairs = bandwidth_test_pairs
        self.max_retries = max_retries

    def survey(
        self, nodes: list[NodeInfo], docker_host: Optional[str] = None, hosts_only: bool = False
    ) -> FabricSurvey:
        """
        Run full fabric survey.

        Args:
            nodes: List of nodes to survey
            docker_host: SSH host for Docker exec (containerlab)
            hosts_only: Only survey host nodes

        Returns:
            FabricSurvey with complete results
        """
        logger.info("fabric_survey_start", node_count=len(nodes))

        # Discover fabric IPs
        for node in nodes:
            if not node.fabric_ip:
                node.fabric_ip = self._discover_fabric_ip(node, docker_host)

        all_fabric_ips = [n.fabric_ip for n in nodes if n.fabric_ip]
        logger.info("fabric_ips_discovered", count=len(all_fabric_ips))

        # Determine which nodes to survey
        survey_nodes = [n for n in nodes if n.role == "host"] if hosts_only else nodes

        # Survey nodes in parallel
        logger.info("surveying_nodes", count=len(survey_nodes))
        node_results = self._survey_nodes_parallel(survey_nodes, all_fabric_ips, docker_host)

        # Build connectivity matrix
        connectivity = self._build_connectivity_matrix(node_results, nodes)

        # Measure bandwidth
        logger.info("measuring_bandwidth")
        bandwidth = self._measure_bandwidth(nodes, docker_host)

        # Calculate summary
        summary = self._calculate_summary(nodes, survey_nodes, connectivity)

        return FabricSurvey(
            timestamp=datetime.now(timezone.utc).isoformat(),
            nodes=node_results,
            connectivity=connectivity,
            bandwidth=bandwidth,
            summary=summary,
        )

    def _discover_fabric_ip(self, node: NodeInfo, docker_host: Optional[str]) -> Optional[str]:
        """Discover fabric IP from eth1."""
        cmd = self._build_command(node, "ip -4 addr show eth1", docker_host)

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)

            if result.returncode == 0:
                for line in result.stdout.splitlines():
                    if "inet " in line:
                        return line.strip().split()[1].split("/")[0]

            logger.debug("fabric_ip_not_found", node=node.name)

        except Exception as e:
            logger.warning("fabric_ip_discovery_failed", node=node.name, error=str(e))

        return None

    def _build_command(self, node: NodeInfo, command: str, docker_host: Optional[str]) -> list[str]:
        """Build command for executing on node."""
        ssh_opts = ["-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=10"]

        if node.container_id:
            # Container node
            if docker_host:
                return (
                    ["ssh"]
                    + ssh_opts
                    + [docker_host, "docker", "exec", node.container_id]
                    + command.split()
                )
            else:
                return ["docker", "exec", node.container_id] + command.split()
        else:
            # Physical node
            host = node.ssh_host or node.name
            user_prefix = f"{self.ssh_user}@" if self.ssh_user else ""
            return ["ssh"] + ssh_opts + [f"{user_prefix}{host}"] + command.split()

    def _survey_nodes_parallel(
        self, nodes: list[NodeInfo], fabric_ips: list[str], docker_host: Optional[str]
    ) -> list[NodeSurvey]:
        """Survey nodes in parallel."""
        results = []

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {
                executor.submit(self._survey_single_node, node, fabric_ips, docker_host): node
                for node in nodes
            }

            for future in as_completed(futures):
                node = futures[future]
                try:
                    result = future.result()
                    results.append(result)
                    logger.debug("node_surveyed", node=node.name)
                except Exception as e:
                    logger.warning("node_survey_failed", node=node.name, error=str(e))
                    results.append(NodeSurvey(name=node.name, role=node.role, error=str(e)))

        return results

    def _survey_single_node(
        self, node: NodeInfo, fabric_ips: list[str], docker_host: Optional[str]
    ) -> NodeSurvey:
        """Survey a single node."""
        # Only test connectivity if node has fabric IP
        targets = [ip for ip in fabric_ips if ip != node.fabric_ip] if node.fabric_ip else []

        # Generate and run survey script
        script = self._generate_survey_script(targets)
        cmd = self._build_command(node, "/bin/sh", docker_host)

        try:
            result = subprocess.run(cmd, input=script, capture_output=True, text=True, timeout=60)

            if result.returncode == 0:
                data = json.loads(result.stdout)
                return NodeSurvey(
                    name=node.name,
                    role=node.role,
                    fabric_ip=node.fabric_ip,
                    control_address=node.control_address,
                    access_method="docker_exec" if node.container_id else "ssh",
                    settings=KernelSettings(**data.get("settings", {})),
                    bridge=BridgeInfo(**data.get("bridge", {})),
                    connectivity=data.get("connectivity", {}),
                )
            else:
                return NodeSurvey(
                    name=node.name,
                    role=node.role,
                    error=f"rc{result.returncode}: {result.stderr[:100]}",
                )

        except json.JSONDecodeError as e:
            return NodeSurvey(name=node.name, role=node.role, error=f"JSON parse error: {e}")
        except Exception as e:
            return NodeSurvey(name=node.name, role=node.role, error=str(e))

    def _generate_survey_script(self, target_ips: list[str]) -> str:
        """Generate shell script for node survey."""
        targets_str = " ".join(target_ips)

        return f"""#!/bin/sh
get_setting() {{ [ -f "$1" ] && cat "$1" 2>/dev/null || echo "n/a"; }}

BRIDGE_NF_IPT=$(get_setting /proc/sys/net/bridge/bridge-nf-call-iptables)
BRIDGE_NF_IP6=$(get_setting /proc/sys/net/bridge/bridge-nf-call-ip6tables)
IP_FWD=$(get_setting /proc/sys/net/ipv4/ip_forward)

if [ -d /sys/class/net/br0 ]; then
    BR_EXISTS="true"
    BR_PORTS=$(ls /sys/class/net/br0/brif 2>/dev/null | tr '\\n' ',' | sed 's/,$//')
else
    BR_EXISTS="false"
    BR_PORTS=""
fi

PING=""
for T in {targets_str}; do
    if ping -c 1 -W 2 $T >/dev/null 2>&1; then
        PING="$PING,\\"$T\\":true"
    else
        PING="$PING,\\"$T\\":false"
    fi
done
PING="${{PING#,}}"

cat <<JSONEND
{{"settings":{{"bridge_nf_iptables":"$BRIDGE_NF_IPT","bridge_nf_ip6tables":"$BRIDGE_NF_IP6","ip_forward":"$IP_FWD"}},"bridge":{{"exists":$BR_EXISTS,"ports":"$BR_PORTS"}},"connectivity":{{$PING}}}}
JSONEND
"""

    def _build_connectivity_matrix(
        self, node_results: list[NodeSurvey], all_nodes: list[NodeInfo]
    ) -> list[ConnectivityTest]:
        """Build connectivity matrix from survey results."""
        connectivity = []
        _node_map = {n.name: n for n in all_nodes}

        for result in node_results:
            if result.connectivity:
                for dst_ip, success in result.connectivity.items():
                    dst_node = next((n for n in all_nodes if n.fabric_ip == dst_ip), None)
                    connectivity.append(
                        ConnectivityTest(
                            src=result.name,
                            dst=dst_node.name if dst_node else dst_ip,
                            src_ip=result.fabric_ip or "",
                            dst_ip=dst_ip,
                            success=success,
                        )
                    )

        return connectivity

    def _measure_bandwidth(
        self, nodes: list[NodeInfo], docker_host: Optional[str]
    ) -> BandwidthResult:
        """Measure bandwidth between host pairs."""
        host_nodes = [n for n in nodes if n.role == "host" and n.fabric_ip]

        if len(host_nodes) < 2:
            return BandwidthResult(
                measured_gbps=0.0,
                host_pairs_tested=0,
                error="Need at least 2 host nodes with fabric IPs",
            )

        # Select random pairs
        num_pairs = min(self.bandwidth_test_pairs, len(host_nodes) // 2)
        random.shuffle(host_nodes)
        pairs = [(host_nodes[i], host_nodes[i + len(host_nodes) // 2]) for i in range(num_pairs)]

        # Test with retries
        for attempt in range(self.max_retries):
            if attempt > 0:
                wait_time = 2**attempt
                logger.info("bandwidth_retry", attempt=attempt + 1, wait_seconds=wait_time)
                time.sleep(wait_time)

            samples = []
            for src, dst in pairs:
                result = self._measure_pair_bandwidth(src, dst, docker_host)
                if result:
                    samples.append(result)

            if samples:
                max_throughput = max(s.throughput_gbps for s in samples)
                return BandwidthResult(
                    measured_gbps=max_throughput,
                    test_duration_seconds=self.bandwidth_test_duration,
                    host_pairs_tested=len(samples),
                    samples=samples,
                )

        return BandwidthResult(
            measured_gbps=0.0,
            host_pairs_tested=0,
            error=f"All bandwidth tests failed after {self.max_retries} attempts",
        )

    def _measure_pair_bandwidth(
        self, src: NodeInfo, dst: NodeInfo, docker_host: Optional[str]
    ) -> Optional[BandwidthSample]:
        """Measure bandwidth between a single pair."""
        if not dst.fabric_ip or not src.container_id or not dst.container_id:
            return None

        try:
            # Start iperf3 server
            if docker_host:
                server_cmd = [
                    "ssh",
                    "-o",
                    "StrictHostKeyChecking=no",
                    docker_host,
                    "docker",
                    "exec",
                    "-d",
                    dst.container_id,
                    "iperf3",
                    "-s",
                ]
            else:
                server_cmd = ["docker", "exec", "-d", dst.container_id, "iperf3", "-s"]

            subprocess.run(server_cmd, capture_output=True, timeout=5)
            time.sleep(2)

            # Run client test
            if docker_host:
                client_cmd = [
                    "ssh",
                    "-o",
                    "StrictHostKeyChecking=no",
                    docker_host,
                    "docker",
                    "exec",
                    src.container_id,
                    "iperf3",
                    "-c",
                    dst.fabric_ip,
                    "-t",
                    str(self.bandwidth_test_duration),
                    "-J",
                ]
            else:
                client_cmd = [
                    "docker",
                    "exec",
                    src.container_id,
                    "iperf3",
                    "-c",
                    dst.fabric_ip,
                    "-t",
                    str(self.bandwidth_test_duration),
                    "-J",
                ]

            result = subprocess.run(
                client_cmd,
                capture_output=True,
                text=True,
                timeout=self.bandwidth_test_duration + 15,
            )

            if result.returncode != 0:
                logger.warning("iperf3_client_failed", src=src.name, dst=dst.name)
                return None

            iperf_data = json.loads(result.stdout)
            throughput = iperf_data["end"]["sum_received"]["bits_per_second"] / 1e9

            # Cleanup
            if docker_host:
                cleanup_cmd = [
                    "ssh",
                    docker_host,
                    "docker",
                    "exec",
                    dst.container_id,
                    "pkill",
                    "iperf3",
                ]
            else:
                cleanup_cmd = ["docker", "exec", dst.container_id, "pkill", "iperf3"]
            subprocess.run(cleanup_cmd, capture_output=True, timeout=5)

            return BandwidthSample(
                src=src.name,
                dst=dst.name,
                src_ip=src.fabric_ip or "",
                dst_ip=dst.fabric_ip or "",
                throughput_gbps=round(throughput, 2),
            )

        except Exception as e:
            logger.warning("bandwidth_test_failed", src=src.name, dst=dst.name, error=str(e))
            return None

    def _calculate_summary(
        self,
        all_nodes: list[NodeInfo],
        survey_nodes: list[NodeInfo],
        connectivity: list[ConnectivityTest],
    ) -> SurveySummary:
        """Calculate survey summary."""
        total = len(connectivity)
        successful = sum(1 for c in connectivity if c.success)

        host_names = {n.name for n in all_nodes if n.role == "host"}
        host_connectivity = [c for c in connectivity if c.src in host_names]
        host_total = len(host_connectivity)
        host_successful = sum(1 for c in host_connectivity if c.success)

        return SurveySummary(
            total_nodes=len(all_nodes),
            surveyed_nodes=len(survey_nodes),
            connectivity_tests=total,
            successful_tests=successful,
            failed_tests=total - successful,
            success_rate=round(successful / max(total, 1) * 100, 1),
            host_to_host_tests=host_total,
            host_to_host_successful=host_successful,
            host_to_host_rate=round(host_successful / max(host_total, 1) * 100, 1),
        )
