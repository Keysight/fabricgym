"""Tests for network utilities and FabricSurveyor."""

from unittest.mock import MagicMock, patch

from fabricgym._utils.network import (
    BandwidthResult,
    BandwidthSample,
    BridgeInfo,
    ConnectivityTest,
    FabricSurvey,
    # Classes
    FabricSurveyor,
    KernelSettings,
    NodeInfo,
    NodeSurvey,
    SurveySummary,
    check_tcp_port,
    # Basic functions
    ping_test,
)


class TestNodeInfo:
    """Tests for NodeInfo model."""

    def test_minimal_node(self):
        """Test NodeInfo with minimal fields."""
        node = NodeInfo(name="host1", role="host")
        assert node.name == "host1"
        assert node.role == "host"
        assert node.fabric_ip is None
        assert node.container_id is None

    def test_full_node(self):
        """Test NodeInfo with all fields."""
        node = NodeInfo(
            name="host1",
            role="host",
            fabric_ip="10.0.1.1",
            control_address="192.168.1.1",
            container_id="abc123",
            ssh_host="fabricgym.devpod",
        )
        assert node.fabric_ip == "10.0.1.1"
        assert node.container_id == "abc123"

    def test_extra_fields_allowed(self):
        """Test NodeInfo allows extra fields."""
        node = NodeInfo(name="host1", role="host", custom_field="value")
        assert node.name == "host1"


class TestKernelSettings:
    """Tests for KernelSettings model."""

    def test_default_values(self):
        """Test KernelSettings defaults."""
        settings = KernelSettings()
        assert settings.bridge_nf_iptables == "n/a"
        assert settings.ip_forward == "n/a"

    def test_custom_values(self):
        """Test KernelSettings with values."""
        settings = KernelSettings(bridge_nf_iptables="1", bridge_nf_ip6tables="0", ip_forward="1")
        assert settings.bridge_nf_iptables == "1"
        assert settings.ip_forward == "1"


class TestBridgeInfo:
    """Tests for BridgeInfo model."""

    def test_no_bridge(self):
        """Test BridgeInfo when bridge doesn't exist."""
        bridge = BridgeInfo()
        assert bridge.exists is False
        assert bridge.ports == ""

    def test_with_bridge(self):
        """Test BridgeInfo with bridge ports."""
        bridge = BridgeInfo(exists=True, ports="eth0,eth1")
        assert bridge.exists is True
        assert bridge.ports == "eth0,eth1"


class TestConnectivityTest:
    """Tests for ConnectivityTest model."""

    def test_successful_test(self):
        """Test successful connectivity."""
        test = ConnectivityTest(
            src="host1", dst="host2", src_ip="10.0.1.1", dst_ip="10.0.1.2", success=True
        )
        assert test.success is True

    def test_failed_test(self):
        """Test failed connectivity."""
        test = ConnectivityTest(
            src="host1", dst="host2", src_ip="10.0.1.1", dst_ip="10.0.1.2", success=False
        )
        assert test.success is False


class TestBandwidthSample:
    """Tests for BandwidthSample model."""

    def test_bandwidth_sample(self):
        """Test bandwidth sample creation."""
        sample = BandwidthSample(
            src="host1", dst="host2", src_ip="10.0.1.1", dst_ip="10.0.1.2", throughput_gbps=9.5
        )
        assert sample.throughput_gbps == 9.5


class TestBandwidthResult:
    """Tests for BandwidthResult model."""

    def test_successful_result(self):
        """Test successful bandwidth result."""
        result = BandwidthResult(
            measured_gbps=9.5,
            test_duration_seconds=10,
            host_pairs_tested=2,
            samples=[
                BandwidthSample(src="h1", dst="h2", src_ip="1.1", dst_ip="2.2", throughput_gbps=9.5)
            ],
        )
        assert result.measured_gbps == 9.5
        assert result.error is None

    def test_error_result(self):
        """Test bandwidth result with error."""
        result = BandwidthResult(measured_gbps=0.0, host_pairs_tested=0, error="Test failed")
        assert result.error == "Test failed"


class TestNodeSurvey:
    """Tests for NodeSurvey model."""

    def test_successful_survey(self):
        """Test successful node survey."""
        survey = NodeSurvey(
            name="host1",
            role="host",
            fabric_ip="10.0.1.1",
            access_method="docker_exec",
            settings=KernelSettings(ip_forward="1"),
            connectivity={"10.0.1.2": True, "10.0.1.3": False},
        )
        assert survey.name == "host1"
        assert survey.connectivity["10.0.1.2"] is True

    def test_survey_with_error(self):
        """Test node survey with error."""
        survey = NodeSurvey(name="host1", role="host", error="Connection timeout")
        assert survey.error == "Connection timeout"


class TestSurveySummary:
    """Tests for SurveySummary model."""

    def test_summary_calculation(self):
        """Test survey summary values."""
        summary = SurveySummary(
            total_nodes=4,
            surveyed_nodes=4,
            connectivity_tests=12,
            successful_tests=10,
            failed_tests=2,
            success_rate=83.3,
            host_to_host_tests=6,
            host_to_host_successful=6,
            host_to_host_rate=100.0,
        )
        assert summary.success_rate == 83.3
        assert summary.host_to_host_rate == 100.0


class TestFabricSurvey:
    """Tests for FabricSurvey model."""

    def test_full_survey(self):
        """Test complete fabric survey."""
        survey = FabricSurvey(
            timestamp="2025-01-01T00:00:00Z",
            nodes=[NodeSurvey(name="host1", role="host", fabric_ip="10.0.1.1")],
            connectivity=[
                ConnectivityTest(
                    src="host1", dst="host2", src_ip="10.0.1.1", dst_ip="10.0.1.2", success=True
                )
            ],
            bandwidth=BandwidthResult(measured_gbps=9.5, host_pairs_tested=1),
            summary=SurveySummary(
                total_nodes=2,
                surveyed_nodes=2,
                connectivity_tests=1,
                successful_tests=1,
                failed_tests=0,
                success_rate=100.0,
                host_to_host_tests=1,
                host_to_host_successful=1,
                host_to_host_rate=100.0,
            ),
        )
        assert survey.bandwidth.measured_gbps == 9.5


class TestFabricSurveyor:
    """Tests for FabricSurveyor class."""

    def test_surveyor_defaults(self):
        """Test surveyor default configuration."""
        surveyor = FabricSurveyor()
        assert surveyor.max_workers == 10
        assert surveyor.bandwidth_test_duration == 10
        assert surveyor.max_retries == 3

    def test_surveyor_custom_config(self):
        """Test surveyor with custom configuration."""
        surveyor = FabricSurveyor(
            ssh_user="admin", max_workers=5, bandwidth_test_duration=5, bandwidth_test_pairs=1
        )
        assert surveyor.ssh_user == "admin"
        assert surveyor.max_workers == 5

    def test_build_command_docker(self):
        """Test command building for Docker exec."""
        surveyor = FabricSurveyor()
        node = NodeInfo(name="host1", role="host", container_id="abc123")

        # Without docker_host (local docker)
        cmd = surveyor._build_command(node, "ip addr", None)
        assert cmd == ["docker", "exec", "abc123", "ip", "addr"]

        # With docker_host (remote docker)
        cmd = surveyor._build_command(node, "ip addr", "fabricgym.devpod")
        assert "ssh" in cmd
        assert "fabricgym.devpod" in cmd
        assert "docker" in cmd

    def test_build_command_ssh(self):
        """Test command building for SSH."""
        surveyor = FabricSurveyor(ssh_user="admin")
        node = NodeInfo(name="server1", role="host", ssh_host="server1.example.com")

        cmd = surveyor._build_command(node, "ip addr", None)
        assert "ssh" in cmd
        assert "admin@server1.example.com" in cmd

    def test_generate_survey_script(self):
        """Test survey script generation."""
        surveyor = FabricSurveyor()
        script = surveyor._generate_survey_script(["10.0.1.1", "10.0.1.2"])

        assert "ping -c 1 -W 2" in script
        assert "10.0.1.1" in script
        assert "10.0.1.2" in script
        assert "bridge_nf_iptables" in script
        assert "ip_forward" in script

    def test_generate_survey_script_empty_targets(self):
        """Test survey script with no targets."""
        surveyor = FabricSurveyor()
        script = surveyor._generate_survey_script([])

        # Should still have settings but no ping tests
        assert "bridge_nf_iptables" in script
        assert "for T in ;" in script  # Empty target list

    def test_calculate_summary(self):
        """Test summary calculation."""
        surveyor = FabricSurveyor()
        nodes = [
            NodeInfo(name="host1", role="host"),
            NodeInfo(name="host2", role="host"),
            NodeInfo(name="leaf1", role="leaf"),
        ]
        survey_nodes = nodes[:2]
        connectivity = [
            ConnectivityTest(src="host1", dst="host2", src_ip="1", dst_ip="2", success=True),
            ConnectivityTest(src="host2", dst="host1", src_ip="2", dst_ip="1", success=True),
            ConnectivityTest(src="leaf1", dst="host1", src_ip="3", dst_ip="1", success=False),
        ]

        summary = surveyor._calculate_summary(nodes, survey_nodes, connectivity)

        assert summary.total_nodes == 3
        assert summary.surveyed_nodes == 2
        assert summary.connectivity_tests == 3
        assert summary.successful_tests == 2
        assert summary.failed_tests == 1
        assert summary.host_to_host_tests == 2
        assert summary.host_to_host_successful == 2

    def test_build_connectivity_matrix(self):
        """Test connectivity matrix building."""
        surveyor = FabricSurveyor()
        nodes = [
            NodeInfo(name="host1", role="host", fabric_ip="10.0.1.1"),
            NodeInfo(name="host2", role="host", fabric_ip="10.0.1.2"),
        ]
        node_results = [
            NodeSurvey(
                name="host1", role="host", fabric_ip="10.0.1.1", connectivity={"10.0.1.2": True}
            )
        ]

        matrix = surveyor._build_connectivity_matrix(node_results, nodes)

        assert len(matrix) == 1
        assert matrix[0].src == "host1"
        assert matrix[0].dst == "host2"
        assert matrix[0].success is True

    @patch("subprocess.run")
    def test_discover_fabric_ip_success(self, mock_run):
        """Test successful fabric IP discovery."""
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="2: eth1: <BROADCAST,MULTICAST,UP>\n    inet 10.0.1.5/24 brd 10.0.1.255\n",
        )

        surveyor = FabricSurveyor()
        node = NodeInfo(name="host1", role="host", container_id="abc123")

        ip = surveyor._discover_fabric_ip(node, None)

        assert ip == "10.0.1.5"

    @patch("subprocess.run")
    def test_discover_fabric_ip_not_found(self, mock_run):
        """Test fabric IP not found."""
        mock_run.return_value = MagicMock(returncode=1, stdout="")

        surveyor = FabricSurveyor()
        node = NodeInfo(name="host1", role="host", container_id="abc123")

        ip = surveyor._discover_fabric_ip(node, None)

        assert ip is None

    def test_measure_bandwidth_insufficient_hosts(self):
        """Test bandwidth measurement with insufficient hosts."""
        surveyor = FabricSurveyor()
        nodes = [NodeInfo(name="host1", role="host", fabric_ip="10.0.1.1", container_id="abc")]

        result = surveyor._measure_bandwidth(nodes, None)

        assert result.measured_gbps == 0.0
        assert result.error is not None
        assert "2 host nodes" in result.error


class TestPingTest:
    """Tests for ping_test function."""

    def test_ping_success(self):
        """Test successful ping."""
        executor = MagicMock()
        executor.execute.return_value = MagicMock(returncode=0)

        result = ping_test(executor, "10.0.1.1")

        assert result is True
        executor.execute.assert_called_once()

    def test_ping_failure(self):
        """Test failed ping."""
        executor = MagicMock()
        executor.execute.return_value = MagicMock(returncode=1)

        result = ping_test(executor, "10.0.1.1")

        assert result is False

    def test_ping_exception(self):
        """Test ping with exception."""
        executor = MagicMock()
        executor.execute.side_effect = Exception("Timeout")

        result = ping_test(executor, "10.0.1.1")

        assert result is False


class TestCheckTcpPort:
    """Tests for check_tcp_port function."""

    def test_port_open(self):
        """Test port is open."""
        executor = MagicMock()
        executor.execute.return_value = MagicMock(returncode=0, stdout="succeeded")

        result = check_tcp_port(executor, "10.0.1.1", 5201)

        assert result is True

    def test_port_closed(self):
        """Test port is closed."""
        executor = MagicMock()
        executor.execute.return_value = MagicMock(returncode=1, stdout="failed")

        result = check_tcp_port(executor, "10.0.1.1", 5201)

        assert result is False

    def test_port_exception(self):
        """Test port test with exception."""
        executor = MagicMock()
        executor.execute.side_effect = Exception("Connection error")

        result = check_tcp_port(executor, "10.0.1.1", 5201)

        assert result is False
