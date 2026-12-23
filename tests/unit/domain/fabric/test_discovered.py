from pathlib import Path

from fabricgym._domain.fabric.discovered import SiteDiscovered, discovered_path


def test_round_trip(tmp_path: Path):
    d = SiteDiscovered(
        cables=[{"a": ["spine1", "e1"], "b": ["leaf1", "e1"]}],
        vrf={"host1": {"eth1": "vrf-fab1"}},
    )
    p = discovered_path("mylab", tmp_path)
    d.save_yaml(p)
    assert p == tmp_path / "sites" / "mylab.discovered.yaml"
    loaded = SiteDiscovered.load_yaml(p)
    assert loaded.cables == d.cables and loaded.vrf == d.vrf


def test_round_trip_with_missing_parent(tmp_path: Path):
    # save_yaml must create the parent directory if it does not exist.
    d = SiteDiscovered(
        cables=[{"a": ["leaf1", "Ethernet0"], "b": ["spine1", "Ethernet0"]}],
        vrf={"host1": {"eth1": "Vrf_fab1"}},
    )
    p = discovered_path("newsite", tmp_path)
    assert not p.parent.exists()
    d.save_yaml(p)
    loaded = SiteDiscovered.load_yaml(p)
    assert loaded.cables == d.cables
    assert loaded.vrf == d.vrf


def test_defaults_empty() -> None:
    d = SiteDiscovered()
    assert d.cables == []
    assert d.vrf == {}
