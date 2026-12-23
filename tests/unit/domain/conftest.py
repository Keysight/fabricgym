"""Fixtures for domain model tests."""

from pathlib import Path

import pytest

from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.workload import Workload, WorkloadKind
from tests.conftest import make_deployed_topology


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    """Return path to fixtures directory."""
    # Navigate from tests/unit/domain to tests/fixtures
    return Path(__file__).parent.parent.parent / "fixtures"


@pytest.fixture
def minimal_topology() -> DeployedTopology:
    """
    Create a minimal valid DeployedTopology for testing.
    """
    return make_deployed_topology(num_hosts=2, name="test-topology")


@pytest.fixture
def traffic_workload() -> Workload:
    """Create a minimal traffic workload for testing."""
    return Workload(
        kind=WorkloadKind.TRAFFIC,
        message_sizes_mb=[256],
        repetitions=1,
        extra={"fabricgym.traffic": {"duration": 10, "parallel": 4}},
    )
