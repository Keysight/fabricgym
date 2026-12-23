from __future__ import annotations

import json
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from fabricgym._domain.fabric.deployed import (
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
)
from fabricgym._domain.fabric.graph import NodeRole


def _make_deployed(num_hosts: int) -> DeployedTopology:
    """Create a DeployedTopology with the given number of host nodes."""
    nodes = []
    for i in range(num_hosts):
        nodes.append(
            DeployedNode(
                name=f"host{i}",
                role=NodeRole.HOST,
                tier=0,
                group=None,
                profile="linux",
                kind="linux",
                nos_version="",
                fabric_ip=f"10.0.0.{i + 1}",
                control_address=f"172.20.0.{i + 1}",
                interfaces=[],
                executor=ExecutorConfig.model_validate(
                    {"type": "docker", "container_id": f"ctr{i}"}
                ),
            )
        )
    return DeployedTopology(
        name="test-topo",
        state=DeploymentState.DEPLOYED,
        platform="containerlab",
        nodes=nodes,
        links=[],
    )


IPERF3_JSON = json.dumps({"end": {"sum_received": {"bits_per_second": 25_000_000_000}}})


@pytest.mark.unit
class TestMeasureBandwidth:
    @patch("fabricgym._infrastructure.fabric.fabric_checks.create_executor")
    @patch("fabricgym._infrastructure.fabric.fabric_checks.time")
    def test_returns_gbps(self, mock_time: MagicMock, mock_create: MagicMock) -> None:
        server_exec = MagicMock()
        client_exec = MagicMock()
        mock_create.side_effect = [server_exec, client_exec]
        client_exec.execute.return_value = MagicMock(stdout=IPERF3_JSON)

        from fabricgym._infrastructure.fabric.fabric_checks import measure_bandwidth

        deployed = _make_deployed(2)
        result = measure_bandwidth(deployed)

        assert result == pytest.approx(25.0)
        server_exec.execute.assert_called_once_with("iperf3 -s -D -1")
        mock_time.sleep.assert_called_once_with(1)
        client_exec.execute.assert_called_once_with("iperf3 -c 10.0.0.1 -t 5 -J", timeout=30)

    @patch("fabricgym._infrastructure.fabric.fabric_checks.create_executor")
    @patch("fabricgym._infrastructure.fabric.fabric_checks.time")
    def test_custom_duration(self, mock_time: MagicMock, mock_create: MagicMock) -> None:
        server_exec = MagicMock()
        client_exec = MagicMock()
        mock_create.side_effect = [server_exec, client_exec]
        client_exec.execute.return_value = MagicMock(stdout=IPERF3_JSON)

        from fabricgym._infrastructure.fabric.fabric_checks import measure_bandwidth

        deployed = _make_deployed(2)
        result = measure_bandwidth(deployed, duration=10)

        assert result == pytest.approx(25.0)
        client_exec.execute.assert_called_once_with("iperf3 -c 10.0.0.1 -t 10 -J", timeout=35)

    def test_returns_none_fewer_than_2_hosts(self) -> None:
        from fabricgym._infrastructure.fabric.fabric_checks import measure_bandwidth

        deployed = _make_deployed(1)
        result = measure_bandwidth(deployed)
        assert result is None

    def test_returns_none_zero_hosts(self) -> None:
        from fabricgym._infrastructure.fabric.fabric_checks import measure_bandwidth

        deployed = _make_deployed(0)
        result = measure_bandwidth(deployed)
        assert result is None

    @patch("fabricgym._infrastructure.fabric.fabric_checks.create_executor")
    @patch("fabricgym._infrastructure.fabric.fabric_checks.time")
    def test_returns_none_on_exception(self, mock_time: MagicMock, mock_create: MagicMock) -> None:
        mock_create.side_effect = RuntimeError("connection failed")

        from fabricgym._infrastructure.fabric.fabric_checks import measure_bandwidth

        deployed = _make_deployed(2)
        result = measure_bandwidth(deployed)
        assert result is None


class TestFabricChecksCredentialStore:
    @pytest.mark.unit
    @patch("fabricgym._infrastructure.fabric.fabric_checks.create_executor")
    def test_check_connectivity_threads_credential_store(self, mock_create):
        from fabricgym._domain.fabric.credentials import CredentialStore, SSHAgentCredential
        from fabricgym._infrastructure.fabric.fabric_checks import check_fabric_connectivity

        store = CredentialStore({"agent": SSHAgentCredential(username="agent-user")})
        # Two host nodes in different groups so cross-leaf logic kicks in.
        nodes = [
            DeployedNode(
                name=f"h{i}",
                role=NodeRole.HOST,
                tier=-1,
                group=f"g{i}",
                profile="lk",
                kind="linux",
                nos_version="1",
                fabric_ip=f"10.0.0.{i}",
                control_address=f"10.0.1.{i}",
                interfaces=[],
                executor=ExecutorConfig.model_validate(
                    {"type": "ssh", "host": f"h{i}", "interface": "eth1", "credential_ref": "agent"}
                ),
            )
            for i in (1, 2)
        ]
        topo = DeployedTopology(
            name="t",
            state=DeploymentState.DEPLOYED,
            platform="physical",
            nodes=nodes,
            links=[],
        )
        # ping returns success
        mock_create.return_value.execute.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="", stderr=""
        )
        check_fabric_connectivity(topo, credential_store=store)
        for call in mock_create.call_args_list:
            assert call.kwargs.get("credential_store") is store

    @pytest.mark.unit
    @patch("fabricgym._infrastructure.fabric.fabric_checks.create_executor")
    def test_measure_bandwidth_threads_credential_store(self, mock_create):
        from fabricgym._domain.fabric.credentials import CredentialStore, SSHAgentCredential
        from fabricgym._infrastructure.fabric.fabric_checks import measure_bandwidth

        store = CredentialStore({"agent": SSHAgentCredential(username="agent-user")})
        topo = _make_deployed(2)
        for n in topo.nodes:
            n.executor = ExecutorConfig.model_validate(
                {"type": "ssh", "host": n.name, "interface": "eth1", "credential_ref": "agent"}
            )

        # iperf3 -s returns success; -c returns valid JSON
        def _exec_side_effect(cmd, timeout=30):
            if "iperf3 -s" in cmd:
                return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
            return subprocess.CompletedProcess(args=[], returncode=0, stdout=IPERF3_JSON, stderr="")

        mock_create.return_value.execute.side_effect = _exec_side_effect
        measure_bandwidth(topo, credential_store=store)
        for call in mock_create.call_args_list:
            assert call.kwargs.get("credential_store") is store


class TestUnmanagedL3Guards:
    """Optional/unmanaged L3 (`fabric_ip: None`): both fabric_checks entry
    points must degrade gracefully instead of crashing on a host with no
    address, per the plugin-addressing slice-1 design."""

    @pytest.mark.unit
    @patch("fabricgym._infrastructure.fabric.fabric_checks.create_executor")
    def test_measure_bandwidth_skips_when_a_host_is_unaddressed(
        self, mock_create: MagicMock
    ) -> None:
        from fabricgym._infrastructure.fabric.fabric_checks import measure_bandwidth

        topo = _make_deployed(2)
        topo.nodes[1].fabric_ip = None

        result = measure_bandwidth(topo)

        assert result is None
        mock_create.assert_not_called()

    @pytest.mark.unit
    @patch("fabricgym._infrastructure.fabric.fabric_checks.create_executor")
    def test_check_fabric_connectivity_all_unaddressed_returns_true(
        self, mock_create: MagicMock
    ) -> None:
        """Vacuous-pass pin: when every cross-leaf peer is unaddressed, the
        ping loop's `dst.fabric_ip is None: continue` guard skips every pair
        and the outer loop reports success with no pings attempted -- current
        behavior, not necessarily desired (no skip log; a known limitation). See
        docs/site/contributing/design/addressing.md#limitations."""
        from fabricgym._infrastructure.fabric.fabric_checks import check_fabric_connectivity

        nodes = [
            DeployedNode(
                name=f"h{i}",
                role=NodeRole.HOST,
                tier=-1,
                group=f"g{i}",
                profile="lk",
                kind="linux",
                nos_version="1",
                fabric_ip=None,
                control_address=f"10.0.1.{i}",
                interfaces=[],
                executor=ExecutorConfig.model_validate(
                    {"type": "docker", "container_id": f"ctr{i}"}
                ),
            )
            for i in (1, 2)
        ]
        topo = DeployedTopology(
            name="t",
            state=DeploymentState.DEPLOYED,
            platform="physical",
            nodes=nodes,
            links=[],
        )

        result = check_fabric_connectivity(topo)

        assert result is True
        mock_create.assert_not_called()


@pytest.mark.unit
class TestProbeBandwidth:
    def test_too_few_hosts_says_so(self) -> None:
        from fabricgym._infrastructure.fabric.fabric_checks import probe_bandwidth

        probe = probe_bandwidth(_make_deployed(1))
        assert probe.gbps is None
        assert probe.problem == "fewer than 2 hosts that can run iperf3"

    @patch("fabricgym._infrastructure.fabric.fabric_checks.create_executor")
    @patch("fabricgym._infrastructure.fabric.fabric_checks.time")
    def test_a_failed_probe_gives_its_reason_and_logs_no_traceback(
        self, mock_time: MagicMock, mock_create: MagicMock
    ) -> None:
        import structlog.testing

        from fabricgym._infrastructure.fabric.fabric_checks import probe_bandwidth

        server_exec, client_exec = MagicMock(), MagicMock()
        mock_create.side_effect = [server_exec, client_exec]
        client_exec.execute.side_effect = RuntimeError("iperf3: unable to connect to server")
        with structlog.testing.capture_logs() as logs:
            probe = probe_bandwidth(_make_deployed(8))
        assert probe.gbps is None
        assert probe.problem == (
            "iperf3 from host1 to host0 failed: iperf3: unable to connect to server"
        )
        failed = [e for e in logs if e["event"] == "bandwidth_measurement_failed"]
        assert failed and not any(e.get("exc_info") for e in failed)

    @patch("fabricgym._infrastructure.fabric.fabric_checks.create_executor")
    @patch("fabricgym._infrastructure.fabric.fabric_checks.time")
    def test_a_measured_probe_has_no_problem(
        self, mock_time: MagicMock, mock_create: MagicMock
    ) -> None:
        from fabricgym._infrastructure.fabric.fabric_checks import probe_bandwidth

        server_exec, client_exec = MagicMock(), MagicMock()
        mock_create.side_effect = [server_exec, client_exec]
        client_exec.execute.return_value = MagicMock(stdout=IPERF3_JSON)
        probe = probe_bandwidth(_make_deployed(2))
        assert probe.gbps == pytest.approx(25.0) and probe.problem is None
