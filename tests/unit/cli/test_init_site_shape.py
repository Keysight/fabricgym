from __future__ import annotations

import pytest
import yaml
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app
from fabricgym._domain.fabric.shapes import endpoint_kind
from fabricgym._domain.fabric.site import SiteSpec
from tests.fabric_paths_helpers import library_only, pinned_paths

runner = CliRunner()


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    library_only(monkeypatch)


@pytest.fixture
def fabric_dir(tmp_path, monkeypatch):
    d = tmp_path / "fabric"
    paths = pinned_paths(d)
    monkeypatch.setattr("fabricgym._cli.fabric._load_fabric_paths_or_exit", lambda: paths)
    return d


def _init(*args):
    return runner.invoke(fabric_app, ["init", "s1", "--site", *args])


def _site(fabric_dir):
    return yaml.safe_load((fabric_dir / "sites/s1.yaml").read_text())


BARE_SCAFFOLD = """\
# Site file: WHERE a fabric lands. Pair with a fabric file at build time:
#   fabricgym fabric build <fabric>.yaml --site s1
site: s1
where: physical            # a platform name: fabricgym fabric list platforms
inventory:
  credentials: CHANGE-ME   # name in your credentials store
  spines: []               # positional: binds spine1, spine2, ... in order
  leaves: {}               # or an explicit map: { leaf1: leaf-a.example.com }
  cables: []               # endpoints use FABRIC node names; or run:
                           #   fabricgym fabric discover <fabric> --site s1
# nodes:
#   leaf1: { gnmi: { port: 8080, tls_mode: mtls-verify, credential_ref: leaf1-gnmi } }
# addressing:
#   mode: adopt            # allocate | adopt | none (default comes from `where`)
"""


def test_bare_scaffold_is_the_original_physical_render(fabric_dir):
    assert _init().exit_code == 0
    assert (fabric_dir / "sites/s1.yaml").read_text() == BARE_SCAFFOLD


def test_explicit_containerlab_has_no_inventory(fabric_dir):
    assert _init("--where", "containerlab").exit_code == 0
    site = _site(fabric_dir)
    assert site["where"] == "containerlab" and "inventory" not in site
    assert endpoint_kind(SiteSpec.model_validate(site)) == "linux-host"


def test_writes_where_and_chassis(fabric_dir):
    r = _init("--where", "physical-l2", "--endpoints", "keysight-aresone")
    assert r.exit_code == 0, r.output
    site = _site(fabric_dir)
    assert site["where"] == "physical-l2"
    assert site["inventory"]["chassis"] == {
        "kind": "keysight-aresone",
        "host": "",
        "credentials": "",
    }
    assert endpoint_kind(SiteSpec.model_validate(site)) == "keysight-aresone"


def test_shaped_inventory_names_its_credential_store(fabric_dir):
    """The site names a store after itself, so the store's scaffold has a name to use."""
    r = _init("--where", "physical-l2", "--endpoints", "keysight-aresone")
    assert r.exit_code == 0, r.output
    assert _site(fabric_dir)["credentials"] == "s1"


def test_shaped_site_without_inventory_names_no_store(fabric_dir):
    assert _init("--where", "containerlab", "--endpoints", "linux-host").exit_code == 0
    assert "credentials" not in _site(fabric_dir)
    (fabric_dir / "sites/s1.yaml").unlink()
    assert _init("--where", "nic-host", "--endpoints", "nic-host").exit_code == 0
    assert "credentials" not in _site(fabric_dir)


def test_nic_host_writes_ssh_host(fabric_dir):
    assert _init("--where", "nic-host", "--endpoints", "nic-host").exit_code == 0
    site = _site(fabric_dir)
    assert site["where"] == "nic-host" and site["ssh_host"] == ""
    assert "inventory" not in site
    assert endpoint_kind(SiteSpec.model_validate(site)) == "nic-host"


def test_physical_linux_host_keeps_inventory_skeleton(fabric_dir):
    assert _init("--where", "physical", "--endpoints", "linux-host").exit_code == 0
    site = _site(fabric_dir)
    assert site["where"] == "physical" and "chassis" not in site["inventory"]


def test_same_arguments_overwrite_pristine(fabric_dir):
    args = ("--where", "physical-l2", "--endpoints", "tgen-x")
    assert _init(*args).exit_code == 0
    r = _init(*args)
    assert r.exit_code == 0 and "untouched scaffold" in r.output


def test_reinit_with_other_where_refuses(fabric_dir):
    assert _init("--where", "containerlab").exit_code == 0
    r = _init("--where", "physical")
    assert r.exit_code == 1 and "refusing to overwrite" in r.output


def test_scaffolds_pass_lint(fabric_dir):
    from fabricgym._domain.fabric.site import load_site_spec

    for args in (
        (),
        ("--where", "physical-l2", "--endpoints", "tgen-x"),
        ("--where", "nic-host", "--endpoints", "nic-host"),
    ):
        (fabric_dir / "sites/s1.yaml").unlink(missing_ok=True)
        assert _init(*args).exit_code == 0
        load_site_spec("s1", [fabric_dir])


def test_containerlab_site_scaffold_has_no_inventory_or_credentials():
    from fabricgym._cli.fabric import _render_site_scaffold

    text = _render_site_scaffold("t", "containerlab", "linux-host", shaped=True)
    assert "inventory:" not in text and "credentials:" not in text
