"""A plugin for the docs tests: one workload, one role, a docs bundle."""

from fabricgym.reporting import Column, RoleSpec, TableSchema
from fabricgym.workloads import (
    WorkloadCapability,
    WorkloadCategory,
    WorkloadDefinition,
    WorkloadParam,
)

WORKLOAD = WorkloadDefinition(
    vendor="fixture",
    name="echo",
    description="Echoes bytes back.",
    provides=[WorkloadCapability(category=WorkloadCategory.BANDWIDTH)],
    params=[
        WorkloadParam(name="size", type=str, default="1MB", help="Bytes to send."),
        WorkloadParam(
            name="mode", type=str, default=None, help="How to echo.", choices=["fast", "slow"]
        ),
    ],
    runner_factory=lambda context: None,
)

ROLES = [
    RoleSpec(
        name="fixture.echo_latency",
        version="1",
        schema=TableSchema(columns=[Column("latency_us", float, unit="us")]),
        description="One row per echo.",
    ),
]


def site_files(site_path: str, block: dict) -> dict:
    """The files a site's ``plugins.fixture`` block names: none."""
    return {"format": 1, "files": [], "block_schema": None}
