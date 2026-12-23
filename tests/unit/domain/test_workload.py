"""Unit tests for Workload domain model."""

import pytest
from pydantic import ValidationError

from fabricgym._domain.workload import Workload, WorkloadKind


def _traffic_extra(**rest) -> dict:
    return {"fabricgym.traffic": {"duration": 10, **rest}}


class TestWorkloadValidation:
    """Test Pydantic validation on Workload model."""

    def test_create_valid_workload(self):
        """Test creating a valid traffic workload."""
        workload = Workload(
            kind=WorkloadKind.TRAFFIC,
            message_sizes_mb=[256, 1024],
            repetitions=3,
            extra=_traffic_extra(),
        )

        assert workload.kind == WorkloadKind.TRAFFIC
        assert workload.extra["fabricgym.traffic"]["duration"] == 10
        assert workload.message_sizes_mb == [256, 1024]
        assert workload.repetitions == 3

    def test_message_sizes_must_not_be_empty(self):
        """Test that empty message_sizes list is rejected."""
        with pytest.raises(ValidationError) as exc_info:
            Workload(
                kind=WorkloadKind.TRAFFIC,
                message_sizes_mb=[],  # Invalid - empty
                repetitions=1,
                extra=_traffic_extra(),
            )

        assert "too_short" in str(exc_info.value) or "at least 1" in str(exc_info.value)

    def test_message_sizes_must_be_positive(self):
        """Test that negative message sizes are rejected."""
        with pytest.raises(ValidationError) as exc_info:
            Workload(
                kind=WorkloadKind.TRAFFIC,
                message_sizes_mb=[256, -10],  # Invalid - negative
                repetitions=1,
                extra=_traffic_extra(),
            )

        assert "positive" in str(exc_info.value).lower()

    def test_message_sizes_sorted_automatically(self):
        """Test that message sizes are automatically sorted."""
        workload = Workload(
            kind=WorkloadKind.TRAFFIC,
            message_sizes_mb=[4096, 256, 1024],  # Unsorted
            repetitions=1,
            extra=_traffic_extra(),
        )

        assert workload.message_sizes_mb == [256, 1024, 4096]  # Sorted

    def test_repetitions_must_be_positive(self):
        """Test that repetitions must be >= 1."""
        with pytest.raises(ValidationError):
            Workload(
                kind=WorkloadKind.TRAFFIC,
                message_sizes_mb=[256],
                repetitions=0,  # Invalid
                extra=_traffic_extra(),
            )

    def test_repetitions_maximum_enforced(self):
        """Test that repetitions <= 1000."""
        with pytest.raises(ValidationError):
            Workload(
                kind=WorkloadKind.TRAFFIC,
                message_sizes_mb=[256],
                repetitions=1001,  # Invalid - too high
                extra=_traffic_extra(),
            )


class TestWorkloadBusinessLogic:
    """Test business logic methods."""

    def test_traffic_min_endpoints(self):
        """traffic needs two hosts; a pattern needing more refuses at run time."""
        workload = Workload(kind=WorkloadKind.TRAFFIC, message_sizes_mb=[1024], repetitions=1)

        assert workload.min_endpoints_required() == 2

    def test_estimate_duration(self):
        """Test duration estimation."""
        workload = Workload(
            kind=WorkloadKind.TRAFFIC,
            message_sizes_mb=[256, 1024],  # 1280 MB total
            repetitions=2,  # × 2 = 2560 MB
            extra=_traffic_extra(),
        )

        # Estimate: 10ms per MB = 2560 × 0.01 = 25.6s
        estimated = workload.estimate_duration_sec()
        assert 25 < estimated < 26


@pytest.fixture(autouse=True, scope="module")
def _populate_workload_registry():
    """Ensure built-in workload definitions are loaded into the default registry.

    Workload.is_lossless() delegates to WorkloadDefinition via the default
    registry, so plugins must be discovered before these tests run.

    Always calls discover_plugins() (it's idempotent — safe to call more
    than once) rather than gating on "is the registry empty": the registry
    is a process-wide singleton, so any other test that has already
    registered even one definition (e.g. a plugin-specific test registering
    just its own workload) makes it non-empty without having discovered the
    built-ins, which silently skipped discovery here and starved
    is_lossless()/min_endpoints_required() of their real definitions.
    """
    from fabricgym._domain.workloads.registry import default_registry

    default_registry.discover_plugins()
    yield


class TestWorkloadIsLossless:
    """Test is_lossless() method for RDMA diagnostic requirements."""

    def test_traffic_is_not_lossless(self):
        workload = Workload(
            kind=WorkloadKind.TRAFFIC,
            message_sizes_mb=[256],
            repetitions=1,
        )
        assert workload.is_lossless() is False

    def test_workload_is_lossless_consults_definition(self):
        """Workload.is_lossless() reads from WorkloadDefinition via the registry,
        not from a hard-coded kind switch."""
        from fabricgym._domain.workloads.registry import default_registry

        # Ensure the default registry is populated for the lookup.
        default_registry.discover_plugins()

        # traffic is not lossless (best-effort transport).
        w = Workload(kind=WorkloadKind.TRAFFIC, message_sizes_mb=[1.0])
        assert w.is_lossless() is False


def test_workload_is_lossless_consults_definition():
    """Workload.is_lossless() reads the registered definition's flag, not the kind."""
    from fabricgym._domain.workload import Workload
    from fabricgym._domain.workloads.registry import WorkloadDefinition, default_registry

    default_registry.discover_plugins()

    # No built-in is lossless, so a stand-in shows the True path is read.
    standin = WorkloadDefinition(
        vendor="standin",
        name="lossless",
        description="Stand-in needing a lossless fabric",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,
        is_lossless=True,
    )
    default_registry.register(standin)
    try:
        w = Workload(kind="standin.lossless", message_sizes_mb=[1.0])
        assert w.is_lossless() is True
    finally:
        default_registry._workloads.pop(standin.qualified_name, None)


def test_workload_min_endpoints_consults_definition():
    """Workload.min_endpoints_required() reads from WorkloadDefinition via
    the registry, not from a hard-coded kind switch."""
    from fabricgym._domain.workload import Workload, WorkloadKind
    from fabricgym._domain.workloads.registry import WorkloadDefinition, default_registry

    # Ensure the default registry is populated for the lookup.
    default_registry.discover_plugins()

    # No built-in needs more than two hosts, so a stand-in shows the value is read.
    standin = WorkloadDefinition(
        vendor="standin",
        name="five_hosts",
        description="Stand-in needing five hosts",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,
        min_endpoints=5,
    )
    default_registry.register(standin)
    try:
        w = Workload(kind="standin.five_hosts", message_sizes_mb=[1.0])
        assert w.min_endpoints_required() == 5
    finally:
        default_registry._workloads.pop(standin.qualified_name, None)

    w = Workload(kind=WorkloadKind.TRAFFIC, message_sizes_mb=[1.0])
    assert w.min_endpoints_required() == 2


class TestWorkloadSerialization:
    """Test JSON/YAML serialization."""

    def test_to_json(self):
        """Test serialization to JSON."""
        workload = Workload(
            kind=WorkloadKind.TRAFFIC,
            message_sizes_mb=[256, 1024],
            repetitions=3,
            extra=_traffic_extra(),
        )

        json_str = workload.model_dump_json()
        assert '"kind":"traffic"' in json_str
        assert "fabricgym.traffic" in json_str
        assert "256" in json_str

    def test_from_json(self):
        """Test deserialization from JSON."""
        json_data = """
        {
            "kind": "traffic",
            "message_sizes_mb": [256, 1024],
            "repetitions": 3,
            "extra": {"fabricgym.traffic": {"duration": 10, "parallel": 4}}
        }
        """

        workload = Workload.model_validate_json(json_data)
        assert workload.kind == WorkloadKind.TRAFFIC
        assert workload.extra["fabricgym.traffic"]["duration"] == 10
        assert workload.message_sizes_mb == [256, 1024]


def test_workload_extra_accepts_nested_dict_param_value():
    """Programmatic callers (no CLI involved) pass a dict-valued
    WorkloadParam straight through `extra` — e.g. a plugin's `params`
    param carrying an already-parsed mapping. `Workload.extra` must not
    coerce or otherwise mutate it."""
    from fabricgym._domain.workload import Workload

    nested = {"collective": "all_reduce", "sizes": [1024, 2048]}
    w = Workload(
        kind="testvendor.dictplug",
        message_sizes_mb=[1.0],
        extra={"testvendor.dictplug": {"params": nested}},
    )
    assert w.extra["testvendor.dictplug"]["params"] == nested
    assert w.extra["testvendor.dictplug"]["params"] is nested


def test_workload_kind_accepts_string():
    """Plugins register custom kinds; Workload.kind must accept any str."""
    from fabricgym._domain.workload import Workload

    w = Workload(kind="acme.trafficgen", message_sizes_mb=[1.0])
    assert w.kind == "acme.trafficgen"
    assert isinstance(w.kind, str)


def test_workload_kind_accepts_legacy_enum():
    """Existing call sites pass WorkloadKind instances; must coerce to str."""
    from fabricgym._domain.workload import Workload, WorkloadKind

    w = Workload(
        kind=WorkloadKind.TRAFFIC,
        message_sizes_mb=[1.0],
        extra=_traffic_extra(),
    )
    assert w.kind == "traffic"
    assert isinstance(w.kind, str)
    # Should equal the enum's value, not the enum itself.
    assert w.kind == WorkloadKind.TRAFFIC.value
