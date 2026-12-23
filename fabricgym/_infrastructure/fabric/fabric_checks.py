"""Shared fabric connectivity check and iperf3 bandwidth measurement."""

from __future__ import annotations

import json
import time
from typing import NamedTuple

import structlog

from fabricgym._domain.fabric.credentials import CredentialStore
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._infrastructure.fabric.executor_factory import create_executor

log = structlog.get_logger()


def check_fabric_connectivity(
    deployed: DeployedTopology,
    retries: int = 3,
    retry_delay: int = 5,
    *,
    credential_store: CredentialStore | None = None,
) -> bool:
    """Ping between hosts in different leaf groups to verify cross-leaf routing.

    Returns True if all cross-group pairs are reachable, False otherwise.
    Skips silently if there is only one group (no cross-leaf path to test).
    Retries to allow time for routing protocol convergence (e.g., BGP).
    """
    groups = deployed.hosts_by_group()
    group_names = sorted(groups.keys())
    if len(group_names) < 2:
        return True

    # Pick one host from each group and verify pairwise connectivity
    representatives = []
    for gname in group_names:
        hosts = groups[gname]
        if hosts:
            representatives.append(hosts[0])

    if len(representatives) < 2:
        return True

    for attempt in range(retries):
        all_ok = True
        for i, src in enumerate(representatives):
            for dst in representatives[i + 1 :]:
                if dst.fabric_ip is None:
                    continue
                try:
                    executor = create_executor(src.executor, credential_store=credential_store)
                    result = executor.execute(f"ping -c 1 -W 2 {dst.fabric_ip}", timeout=10)
                    if result.returncode != 0:
                        all_ok = False
                    else:
                        log.debug("cross_leaf_ping_ok", src=src.name, dst=dst.name)
                except Exception:  # noqa: BLE001
                    all_ok = False
        if all_ok:
            return True
        if attempt < retries - 1:
            log.info(
                "cross_leaf_retry",
                attempt=attempt + 1,
                retries=retries,
                delay=retry_delay,
            )
            time.sleep(retry_delay)

    # Log failures on final attempt
    for i, src in enumerate(representatives):
        for dst in representatives[i + 1 :]:
            if dst.fabric_ip is None:
                continue
            log.error("cross_leaf_ping_failed", src=src.name, dst=dst.name, dst_ip=dst.fabric_ip)
    return False


class BandwidthProbe(NamedTuple):
    """The outcome of `probe_bandwidth`: the measurement, or why there is none."""

    gbps: float | None
    problem: str | None


def probe_bandwidth(
    deployed: DeployedTopology,
    duration: int = 5,
    *,
    credential_store: CredentialStore | None = None,
) -> BandwidthProbe:
    """Run iperf3 between the first two hosts that can run it.

    Never raises: a probe that cannot run or fails returns ``gbps=None`` and
    a one-line ``problem`` saying why, so a caller can report it plainly.
    """
    hosts = deployed.hosts()
    # iperf3 requires an SSH-executable host; kind=ixos siblings are owned by the chassis workload
    # and have no executor fabricgym can drive. Filter them out so a leaf that
    # only fans out to AresONE ports (single-leaf RoCEv2 lab) skips bandwidth
    # measurement cleanly instead of crashing in create_executor.
    iperf_capable = [h for h in hosts if h.kind != "ixos" and h.fabric_ip is not None]
    if len(iperf_capable) < 2:
        log.warning(
            "bandwidth_measurement_skipped",
            reason="fewer than 2 iperf3-capable hosts",
            num_hosts=len(hosts),
            num_iperf_capable=len(iperf_capable),
        )
        return BandwidthProbe(None, "fewer than 2 hosts that can run iperf3")
    server, client = iperf_capable[0], iperf_capable[1]
    try:
        server_exec = create_executor(server.executor, credential_store=credential_store)
        client_exec = create_executor(client.executor, credential_store=credential_store)
        server_exec.execute("iperf3 -s -D -1")
        time.sleep(1)
        result = client_exec.execute(
            f"iperf3 -c {server.fabric_ip} -t {duration} -J",
            timeout=duration + 25,
        )
        data = json.loads(result.stdout)
        bps: float = data["end"]["sum_received"]["bits_per_second"]
    except Exception as exc:  # noqa: BLE001 - reported to the caller as the problem
        reason = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        problem = f"iperf3 from {client.name} to {server.name} failed: {reason}"
        log.warning("bandwidth_measurement_failed", problem=problem)
        return BandwidthProbe(None, problem)
    gbps: float = bps / 1e9
    log.info("bandwidth_measured", gbps=gbps)
    return BandwidthProbe(gbps, None)


def measure_bandwidth(
    deployed: DeployedTopology,
    duration: int = 5,
    *,
    credential_store: CredentialStore | None = None,
) -> float | None:
    """Run iperf3 between first two hosts. Returns bandwidth in Gbps or None on failure."""
    return probe_bandwidth(deployed, duration, credential_store=credential_store).gbps
