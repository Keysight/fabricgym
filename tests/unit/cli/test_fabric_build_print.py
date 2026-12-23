"""``fabric build --print``: show the bound file build would write, write nothing."""

from __future__ import annotations

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app
from tests.unit.cli.test_fabric_build_status import _SITES, lab  # noqa: F401

runner = CliRunner()


@pytest.mark.unit
@pytest.mark.parametrize("site", _SITES)
def test_print_is_the_file_build_writes(lab, site):  # noqa: F811
    printed = runner.invoke(fabric_app, ["build", "f", "--site", site, "--print"])
    assert printed.exit_code == 0
    written = (lab / "bound" / f"f@{site}.yaml").read_text()  # the fixture built it
    assert printed.stdout == written


@pytest.mark.unit
def test_print_writes_nothing(lab):  # noqa: F811
    (lab / "bound" / "f@s1.yaml").unlink()
    before = sorted((p, p.stat().st_mtime_ns) for p in lab.rglob("*"))
    assert runner.invoke(fabric_app, ["build", "f", "--site", "s1", "--print"]).exit_code == 0
    assert sorted((p, p.stat().st_mtime_ns) for p in lab.rglob("*")) == before


@pytest.mark.unit
def test_print_keeps_a_given_name(lab):  # noqa: F811
    out = runner.invoke(fabric_app, ["build", "f", "--site", "s1", "--name", "other", "--print"])
    assert yaml.safe_load(out.stdout)["name"] == "other"


@pytest.mark.unit
def test_print_with_output_is_a_usage_error(lab):  # noqa: F811
    r = runner.invoke(fabric_app, ["build", "f", "--site", "s1", "--print", "--output", "x"])
    assert r.exit_code == 2


@pytest.mark.unit
def test_print_missing_spec_exits_1(lab):  # noqa: F811
    (lab / "specs" / "f.yaml").unlink()
    r = runner.invoke(fabric_app, ["build", "f", "--site", "s1", "--print"])
    assert r.exit_code == 1 and r.stdout == ""
