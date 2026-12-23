from __future__ import annotations

from fabricgym._domain.fabric.shapes import endpoint_kind, shapes
from fabricgym._domain.fabric.site import SiteSpec

ALL = ["containerlab", "physical", "physical-l2", "nic-host"]


def _pairs(plats, kinds):
    return {(s.platform, s.endpoints) for s in shapes(plats, kinds)}


def test_no_containerlab_with_a_chassis():
    ids = _pairs(["containerlab", "physical-l2"], ["tgen-x"])
    assert ("containerlab", "tgen-x") not in ids and ("physical-l2", "tgen-x") in ids


def test_full_offer():
    assert _pairs(ALL, ["tgen-x"]) == {
        ("containerlab", "linux-host"),
        ("physical", "linux-host"),
        ("physical", "tgen-x"),
        ("physical-l2", "linux-host"),
        ("physical-l2", "tgen-x"),
        ("nic-host", "nic-host"),
    }


def test_uninstalled_platforms_are_skipped():
    assert _pairs(["physical"], ["tgen-x"]) == {("physical", "linux-host"), ("physical", "tgen-x")}
    assert _pairs([], ["tgen-x"]) == set()


def test_scaffold_is_the_init_argv():
    (s,) = [s for s in shapes(ALL, ["tgen-x"]) if s.id == "physical-l2+tgen-x"]
    assert s.scaffold == ("--where", "physical-l2", "--endpoints", "tgen-x")
    assert len({s.id for s in shapes(ALL, ["tgen-x", "tgen-y"])}) == 8


def test_endpoint_kind_reads_chassis():
    site = SiteSpec.model_validate(
        {
            "site": "s",
            "where": "physical",
            "inventory": {"chassis": {"kind": "tgen-x", "host": "h"}},
        }
    )
    assert endpoint_kind(site) == "tgen-x"


def test_endpoint_kind_nic_host_linux_and_none():
    assert endpoint_kind(SiteSpec(site="s", where="nic-host")) == "nic-host"
    assert endpoint_kind(SiteSpec(site="s", where="physical")) == "linux-host"
    assert endpoint_kind(None) == "linux-host"


def test_titles_and_blurbs():
    by_id = {
        s.id: s
        for s in shapes(
            ["containerlab", "physical", "physical-l2", "nic-host"], ["keysight-aresone"]
        )
    }
    assert by_id["containerlab+linux-host"].title == "Try it on this machine"
    assert (
        by_id["containerlab+linux-host"].blurb
        == "Emulated switches and Linux hosts in containerlab; nothing to cable."
    )
    assert by_id["physical+linux-host"].title == "Real switches + Linux hosts"
    assert by_id["physical+keysight-aresone"].title == "Real switches + keysight-aresone"
    assert by_id["physical-l2+linux-host"].title == "Real switches (L2 only) + Linux hosts"
    assert (
        by_id["physical-l2+keysight-aresone"].title == "Real switches (L2 only) + keysight-aresone"
    )
    assert by_id["nic-host+nic-host"].title == "One multi-NIC host"
    assert all(s.blurb and "SONiC" not in s.blurb for s in by_id.values())


def test_only_containerlab_is_recommended():
    got = shapes(["containerlab", "physical"], ["keysight-aresone"])
    assert [s.id for s in got if s.recommended] == ["containerlab+linux-host"]


def test_featured_are_recommended_and_routed_physical():
    got = shapes(["containerlab", "physical", "physical-l2", "nic-host"], ["keysight-aresone"])
    assert [s.id for s in got if s.featured] == [
        "containerlab+linux-host",
        "physical+linux-host",
        "physical+keysight-aresone",
    ]


def test_ordered_by_rank():
    got = shapes(["containerlab", "physical", "physical-l2", "nic-host"], ["keysight-aresone"])
    assert [s.id for s in got] == [
        "containerlab+linux-host",
        "physical+linux-host",
        "physical+keysight-aresone",
        "physical-l2+linux-host",
        "physical-l2+keysight-aresone",
        "nic-host+nic-host",
    ]
    assert [s.rank for s in got] == sorted(s.rank for s in got)
