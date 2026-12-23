"""Unit tests for CLI experiment name generation."""


def generate_experiment_name(topology_name: str, workload: str, message_sizes: list[float]) -> str:
    """
    Generate experiment name from topology, workload, and message sizes.

    Format: {topology}_{workload}_{sizes}mb
    Example: "clos-4h_traffic_256-1024mb"

    Args:
        topology_name: Name from topology (e.g., "clos-4h")
        workload: Workload type (e.g., "traffic")
        message_sizes: List of message sizes in MB

    Returns:
        Auto-generated experiment name
    """
    topo_name = topology_name.replace("_", "-")
    msg_sizes_str = "-".join(str(int(s)) for s in message_sizes)
    return f"{topo_name}_{workload}_{msg_sizes_str}mb"


class TestExperimentNameGeneration:
    """Test experiment name auto-generation logic."""

    def test_simple_name(self):
        """Test simple name generation."""
        name = generate_experiment_name("clos-4h", "traffic", [256])
        assert name == "clos-4h_traffic_256mb"

    def test_multiple_message_sizes(self):
        """Test name with multiple message sizes."""
        name = generate_experiment_name("clos-4h", "traffic", [1, 256, 1024])
        assert name == "clos-4h_traffic_1-256-1024mb"

    def test_underscores_converted_to_hyphens(self):
        """Test that underscores in topology name are converted to hyphens."""
        name = generate_experiment_name("clos_8h_test", "traffic", [256])
        assert name == "clos-8h-test_traffic_256mb"

    def test_long_hyphenated_name(self):
        """Test name generation for a long hyphenated topology name."""
        name = generate_experiment_name("rig-8nic-clos-oversubscribed", "traffic", [1])
        assert name == "rig-8nic-clos-oversubscribed_traffic_1mb"

    def test_traffic_workload(self):
        """Test name generation with traffic workload."""
        name = generate_experiment_name("flat-4h", "traffic", [128])
        assert name == "flat-4h_traffic_128mb"

    def test_float_sizes_converted_to_int(self):
        """Test that float message sizes are converted to integers in name."""
        name = generate_experiment_name("clos-4h", "traffic", [1.0, 256.5, 1024.9])
        assert name == "clos-4h_traffic_1-256-1024mb"

    def test_single_message_size(self):
        """Test with single message size (common case)."""
        name = generate_experiment_name("topology", "traffic", [1])
        assert name == "topology_traffic_1mb"

    def test_large_message_sizes(self):
        """Test with large message sizes."""
        name = generate_experiment_name("clos-8h", "traffic", [512, 1024, 2048, 4096])
        assert name == "clos-8h_traffic_512-1024-2048-4096mb"

    def test_small_fractional_sizes(self):
        """Test with small fractional message sizes."""
        name = generate_experiment_name("test-topo", "traffic", [0.5, 0.25])
        assert name == "test-topo_traffic_0-0mb"  # Floored to int

    def test_name_is_filesystem_safe(self):
        """Test that generated names are filesystem-safe."""
        name = generate_experiment_name("my-topology", "traffic", [256])
        # Should not contain spaces or special chars except - and _
        assert " " not in name
        assert "/" not in name
        assert "\\" not in name
        # Underscores separate components
        assert name.count("_") == 2  # topo_workload_sizes

    def test_different_topologies_different_names(self):
        """Test that different topologies produce different names."""
        name1 = generate_experiment_name("clos-4h", "traffic", [256])
        name2 = generate_experiment_name("clos-8h", "traffic", [256])
        name3 = generate_experiment_name("rig-8nic", "traffic", [256])

        assert name1 != name2
        assert name1 != name3
        assert name2 != name3

    def test_different_workloads_different_names(self):
        """Test that different workloads produce different names."""
        name1 = generate_experiment_name("clos-4h", "traffic", [256])
        name2 = generate_experiment_name("clos-4h", "connectivity", [256])

        assert name1 != name2
        assert "traffic" in name1
        assert "connectivity" in name2

    def test_different_sizes_different_names(self):
        """Test that different message sizes produce different names."""
        name1 = generate_experiment_name("clos-4h", "traffic", [256])
        name2 = generate_experiment_name("clos-4h", "traffic", [1024])
        name3 = generate_experiment_name("clos-4h", "traffic", [256, 1024])

        assert name1 != name2
        assert name1 != name3
        assert name2 != name3
