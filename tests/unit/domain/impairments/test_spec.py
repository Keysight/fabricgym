from pathlib import Path

import pytest
from pydantic import ValidationError

from fabricgym._domain.impairments.spec import (
    Anchor,
    ImpairmentSpec,
    Trigger,
    load_impairments_file,
)

pytestmark = pytest.mark.unit

YAML = """\
impairments:
  - name: leaf1-uplink
    kind: clab-link
    target: {node: leaf1, interface: eth1}
    trigger:
      anchor: {kind: iteration, match: {size: 3, iteration: 7}}
      offset: 0.02
      hold: 2.0
      tolerance: 0.05
  - name: manual-one
    kind: clab-link
    target: {node: leaf2, interface: eth1}
"""


def test_load_file(tmp_path: Path) -> None:
    f = tmp_path / "imp.yaml"
    f.write_text(YAML)
    specs = load_impairments_file(f)
    assert [s.name for s in specs] == ["leaf1-uplink", "manual-one"]
    assert specs[0].trigger == Trigger(
        anchor=Anchor(kind="iteration", match={"size": 3, "iteration": 7}),
        offset=0.02,
        hold=2.0,
        tolerance=0.05,
    )
    assert specs[1].trigger is None


def test_params_default_empty_and_parsed(tmp_path: Path) -> None:
    f = tmp_path / "imp.yaml"
    f.write_text(
        "impairments:\n"
        "  - {name: p, kind: gpu-power-cap, target: {hosts: [h1]}, params: {power_limit_w: 300}}\n"
        "  - {name: q, kind: k, target: {}}\n"
    )
    p, q = load_impairments_file(f)
    assert p.params == {"power_limit_w": 300} and q.params == {}


def test_duplicate_names_rejected(tmp_path: Path) -> None:
    f = tmp_path / "imp.yaml"
    f.write_text(
        "impairments:\n  - {name: a, kind: k, target: {}}\n  - {name: a, kind: k, target: {}}\n"
    )
    with pytest.raises(ValueError, match="duplicate impairment name 'a'"):
        load_impairments_file(f)


@pytest.mark.parametrize(
    "trigger",
    [
        {"anchor": {"kind": "run_start"}, "offset": -1, "tolerance": 0.1},
        {"anchor": {"kind": "run_start"}, "hold": 0, "tolerance": 0.1},
        {"anchor": {"kind": "run_start"}, "tolerance": 0},
    ],
)
def test_trigger_bounds(trigger: dict) -> None:
    with pytest.raises(ValidationError):
        ImpairmentSpec(name="a", kind="k", target={}, trigger=trigger)  # type: ignore[arg-type]


def test_unknown_field_rejected() -> None:
    with pytest.raises(ValidationError):
        ImpairmentSpec(name="a", kind="k", target={}, triger={})  # type: ignore[call-arg]


def test_file_error_names_path(tmp_path: Path) -> None:
    f = tmp_path / "bad.yaml"
    f.write_text("impairments: 3\n")
    with pytest.raises(ValueError, match=str(f)):
        load_impairments_file(f)


_RUN_START = {"kind": "run_start"}


def test_period_and_count_parse() -> None:
    t = Trigger(anchor=_RUN_START, hold=20.0, period=60.0, count=3, tolerance=5.0)  # type: ignore[arg-type]
    assert (t.period, t.count) == (60.0, 3)


@pytest.mark.parametrize(
    "fields,needle",
    [
        ({"period": 60.0}, "period needs a hold"),
        ({"hold": 60.0, "period": 60.0}, "shorter than period"),
        ({"hold": 70.0, "period": 60.0}, "shorter than period"),
        ({"hold": 20.0, "count": 2}, "count needs a period"),
        ({"hold": 20.0, "period": 60.0, "count": 0}, "greater than or equal to 1"),
        ({"hold": 20.0, "period": -1.0}, "greater than 0"),
    ],
)
def test_period_rules(fields: dict, needle: str) -> None:
    with pytest.raises(ValidationError, match=needle):
        Trigger(anchor=_RUN_START, tolerance=5.0, **fields)  # type: ignore[arg-type]
