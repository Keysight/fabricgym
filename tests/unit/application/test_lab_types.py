"""The card recipe of a lab type."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, Field

from fabricgym._application.lab_status.needs import CHASSIS_PHRASE, RULE_PHRASES
from fabricgym._application.lab_types import FirstTestCard, deployer_of, recipe
from fabricgym._domain.fabric.platform import default_deployer_for
from fabricgym._domain.fabric.shapes import Shape, shapes
from fabricgym._domain.workloads.registry import WorkloadDefinition, WorkloadParam
from fabricgym.workloads import Drive, SiteSettings

pytestmark = pytest.mark.unit

CHASSIS = "keysight-aresone"


def shape_for(shape_id: str) -> Shape:
    offered = shapes(["containerlab", "physical", "physical-l2", "nic-host"], [CHASSIS])
    return next(s for s in offered if s.id == shape_id)


def _defn(name: str, vendor: str = "keysight", **kw) -> WorkloadDefinition:
    return WorkloadDefinition(
        vendor=vendor,
        name=name,
        description=f"The {name} workload.",
        provides=[],
        params=kw.pop("params", []),
        runner_factory=lambda ctx: None,  # type: ignore[arg-type,return-value]
        **kw,
    )


class _TgenBlock(BaseModel):
    location: str = Field(description="OTG server location")
    port_location: str
    speed: str = "100G"


@pytest.fixture
def traffic_defn() -> WorkloadDefinition:
    return _defn("traffic", vendor="fabricgym")


@pytest.fixture
def tgen_defn_with_block() -> WorkloadDefinition:
    return _defn("tgen", drives=(Drive(CHASSIS),), site_settings=SiteSettings("tgen", _TgenBlock))


@pytest.fixture
def run_option_defn() -> WorkloadDefinition:
    return _defn(
        "runopt", params=[WorkloadParam(name="workload", type=str, default=..., help="Workload")]
    )


def test_containerlab_recipe_fills_in_nothing(traffic_defn):
    r = recipe(shape_for("containerlab+linux-host"), "containerlab", [traffic_defn], frozenset())
    assert r.creates == ("spec",) and r.fill_in == ()
    assert r.first_tests == (FirstTestCard("fabricgym.traffic", ()),)


def test_physical_recipe_lists_rule_phrases_in_field_order():
    r = recipe(shape_for("physical+linux-host"), "physical", [], frozenset())
    assert r.creates == ("spec", "site")
    assert r.fill_in == (
        RULE_PHRASES["credentials"],
        RULE_PHRASES["inventory"],
        RULE_PHRASES["discover"],
    )


def test_chassis_recipe_adds_the_chassis():
    r = recipe(shape_for("physical+keysight-aresone"), "physical", [], frozenset({CHASSIS}))
    assert r.fill_in[-1] == CHASSIS_PHRASE


def test_first_test_needs_name_site_settings_and_run_options(tgen_defn_with_block, run_option_defn):
    r = recipe(
        shape_for("physical+keysight-aresone"),
        "physical",
        [tgen_defn_with_block],
        frozenset({CHASSIS}),
    )
    assert r.first_tests[0].needs == ("OTG server location", "port_location")
    r2 = recipe(shape_for("physical+linux-host"), "physical", [run_option_defn], frozenset())
    assert "the smoke run needs --workload" in r2.first_tests[0].needs


def test_unknown_deployer_still_draws():
    r = recipe(shape_for("physical+linux-host"), "plugin-deployer", [], frozenset())
    assert r.creates == ("spec", "site") and r.fill_in == ()


def test_nic_host_recipe_asks_for_the_ssh_host():
    r = recipe(shape_for("nic-host+nic-host"), "nic-host", [], frozenset())
    assert r.creates == ("spec", "site")
    assert r.fill_in == (RULE_PHRASES["ssh_host"],)


def test_deployer_of_honours_the_platform_file_else_defaults(tmp_path):
    (tmp_path / "platforms").mkdir()
    (tmp_path / "platforms" / "my-rack.yaml").write_text("deployer: physical\n")
    assert deployer_of("my-rack", [tmp_path]) == "physical"
    assert deployer_of("no-such-platform", [tmp_path]) == default_deployer_for("no-such-platform")
    assert default_deployer_for("no-such-platform") != "physical"
