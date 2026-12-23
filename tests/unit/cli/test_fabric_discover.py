"""Unit tests for the spec-based `fabricgym fabric discover` command (Task 2).

Fabric/site split (Task 3): `where`/`inventory` moved off the fabric spec
into a paired SiteSpec, passed via `--site`. Inventory nodes are now keyed
by fabric node name (D7: spine1/leaf1/...), not the host's first DNS label.

Discovered-site file (Task 5): the hidden fabric/.cache/<fabric>.yaml is
replaced by the visible, site-keyed sites/<site>.discovered.yaml.
"""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fabricgym._cli.fabric import fabric_app
from fabricgym._domain.fabric.discovered import SiteDiscovered, discovered_path
from fabricgym._domain.fabric.inventory import InventoryLink
from tests.fabric_paths_helpers import pin, pinned_paths
from tests.platform_helpers import shipped_role_defaults

pytestmark = pytest.mark.usefixtures("cwd_workspace")

runner = CliRunner()


def _copy_shipped_platform(fabric_root: Path, name: str) -> None:
    """Discover reads the site's platform file for its role defaults."""
    dest = fabric_root / "platforms"
    dest.mkdir(parents=True, exist_ok=True)
    src = Path(__file__).resolve().parents[3] / "fabric" / "platforms" / f"{name}.yaml"
    shutil.copy(src, dest / f"{name}.yaml")


def _write_switch_spec(root: Path) -> Path:
    specs = root / "fabric" / "specs"
    specs.mkdir(parents=True)
    p = specs / "phys.yaml"
    p.write_text("fabric: phys\ntopology: clos\nsize: {spines: 2, leaves: 2, hosts_per_leaf: 0}\n")
    sites = root / "fabric" / "sites"
    sites.mkdir(parents=True)
    (sites / "lab.yaml").write_text(
        "site: lab\n"
        "where: physical\n"
        "inventory:\n"
        "  spines: [spine-a.example.com, spine-b.example.com]\n"
        "  leaves: [leaf-a.example.com, leaf-b.example.com]\n"
        "  credentials: lab\n"
    )
    creds = root / "fabric" / "credentials"
    creds.mkdir(parents=True)
    (creds / "lab.yaml").write_text(
        "file_kind: credential_store\ncredentials:\n  lab: {method: ssh_agent, username: admin}\n"
    )
    _copy_shipped_platform(root / "fabric", "physical")
    return p


def _discover_args(*extra: str) -> list[str]:
    return ["discover", "phys", "--site", "lab", "--credentials", "lab", *extra]


def _discovered_file(tmp_path: Path, site: str = "lab") -> Path:
    return discovered_path(site, tmp_path / "fabric")


def _seed_discovered(
    tmp_path: Path, cables: list, vrf: dict | None = None, site: str = "lab"
) -> Path:
    """Write a pre-seeded SiteDiscovered to the canonical path and return it."""
    discovered = SiteDiscovered(
        cables=[lk.model_dump(mode="json") for lk in cables],
        vrf=vrf or {},
    )
    p = _discovered_file(tmp_path, site)
    discovered.save_yaml(p)
    return p


def test_discover_switch_writes_discovered_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_switch_spec(tmp_path)
    discovered = [InventoryLink(a=("spine1", "Ethernet0"), b=("leaf1", "Ethernet0"))]
    monkeypatch.setattr(
        "fabricgym._cli.fabric.discover_for_inventory", lambda inv, store: discovered
    )
    monkeypatch.setattr("fabricgym._cli.fabric.probe_host_vrfs", lambda ex: {})
    result = runner.invoke(fabric_app, _discover_args())
    assert result.exit_code == 0, f"{result.stdout}\n{result.exception}"
    discovered_file = _discovered_file(tmp_path)
    assert discovered_file == tmp_path / "fabric" / "sites" / "lab.discovered.yaml"
    assert discovered_file.exists()
    written = SiteDiscovered.load_yaml(discovered_file)
    assert written.cables == [{"a": ["spine1", "Ethernet0"], "b": ["leaf1", "Ethernet0"]}]


# ---------------------------------------------------------------------------
# Chassis discover path (Task 3)
# ---------------------------------------------------------------------------


def test_discover_chassis_writes_discovered_file_in_inline_form(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # spec with a chassis block on the site side, FQDN host -> sysname derived
    # as "aresone1".
    specs = tmp_path / "fabric" / "specs"
    specs.mkdir(parents=True)
    (specs / "ares.yaml").write_text(
        "fabric: ares\ntopology: clos\nsize: {spines: 2, leaves: 2, hosts_per_leaf: 4}\n"
    )
    sites = tmp_path / "fabric" / "sites"
    sites.mkdir(parents=True)
    (sites / "lab.yaml").write_text(
        "site: lab\n"
        "where: physical-l2\n"
        "inventory:\n"
        "  spines: [spine-a.example.com, spine-b.example.com]\n"
        "  leaves: [leaf-a.example.com, leaf-b.example.com]\n"
        "  credentials: lab\n"
        "  chassis: {kind: keysight-aresone, host: aresone1.example.com, credentials: ares-admin}\n"
    )
    _copy_shipped_platform(tmp_path / "fabric", "physical-l2")
    creds = tmp_path / "fabric" / "credentials"
    creds.mkdir(parents=True)
    (creds / "lab.yaml").write_text(
        "file_kind: credential_store\n"
        "credentials:\n"
        "  lab: {method: ssh_agent, username: admin}\n"
        "  ares-admin: {method: ssh_agent, username: admin}\n"
    )
    # Mock leaf LLDP so leaf1:Ethernet0 sees chassis sysname 'aresone1' port '1.1.1'.
    # (leaf1 is the fabric name bound to leaf-a.example.com; LLDP peer resolution
    # matches sysname against the switch's real hostname, not the fabric name.)
    from fabricgym._infrastructure.fabric.nos_adapter import PeerInfo

    def fake_probe_all_lldp(inv, store):
        return {
            "leaf1": {
                "Ethernet0": PeerInfo(sysname="aresone1", port_id="1.1.1", port_id_subtype="local")
            },
            "leaf2": {},
            "spine1": {},
            "spine2": {},
        }

    monkeypatch.setattr("fabricgym._cli.fabric.probe_all_lldp", fake_probe_all_lldp)
    monkeypatch.setattr(
        "fabricgym._cli.fabric._precheck_ixos_lldp_peer_info", lambda inv, store: True
    )

    result = runner.invoke(
        fabric_app, ["discover", "ares", "--site", "lab", "--credentials", "lab"]
    )
    assert result.exit_code == 0, f"{result.stdout}\n{result.exception}"

    written = SiteDiscovered.load_yaml(_discovered_file(tmp_path))
    # chassis endpoint stored as [chassis_ref, port_id], NOT the expanded key
    flat = [tuple(e) for c in written.cables for e in (c["a"], c["b"])]
    assert ("aresone1", "1.1.1") in flat


def test_chassis_discovered_build_equals_inline(tmp_path, monkeypatch):
    """A chassis inventory resolved from discovered cables equals the inline-authored
    equivalent: same PhysicalInventory.links and same chassis node keys.

    This is the strongest round-trip guarantee — the discovered file stores
    chassis endpoints in inline [chassis_ref, port_id] form, so
    resolve_inventory materializes them identically whether they came from
    inline site cables or from the discover-written file.
    """
    monkeypatch.chdir(tmp_path)
    from fabricgym._application.fabric_resolver import resolve_inventory, resolve_template_and_graph
    from fabricgym._domain.fabric.site import SiteSpec
    from fabricgym._domain.fabric.spec import FabricSpec

    # The shipped aresone fixture's inline cables (chassis endpoints already
    # inline, fabric-name-keyed switch endpoints per D7).
    inline_cables = [
        {"a": ["spine1", "Ethernet0"], "b": ["leaf1", "Ethernet0"]},
        {"a": ["spine1", "Ethernet4"], "b": ["leaf2", "Ethernet4"]},
        {"a": ["spine2", "Ethernet0"], "b": ["leaf1", "Ethernet8"]},
        {"a": ["spine2", "Ethernet4"], "b": ["leaf2", "Ethernet0"]},
        {"a": ["leaf1", "Ethernet32"], "b": ["aresone1", "1.1.1"]},
        {"a": ["leaf1", "Ethernet36"], "b": ["aresone1", "1.1.2"]},
        {"a": ["leaf1", "Ethernet40"], "b": ["aresone1", "1.2.1"]},
        {"a": ["leaf1", "Ethernet44"], "b": ["aresone1", "1.2.2"]},
        {"a": ["leaf2", "Ethernet32"], "b": ["aresone1", "1.3.1"]},
        {"a": ["leaf2", "Ethernet36"], "b": ["aresone1", "1.3.2"]},
        {"a": ["leaf2", "Ethernet40"], "b": ["aresone1", "1.4.1"]},
        {"a": ["leaf2", "Ethernet44"], "b": ["aresone1", "1.4.2"]},
    ]
    spec = FabricSpec.model_validate(
        {
            "fabric": "ares",
            "topology": "clos",
            "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 4},
        }
    )
    inventory_base = {
        "credentials": "sonic-admin",
        "spines": ["spine-a.example.com", "spine-b.example.com"],
        "leaves": ["leaf-a.example.com", "leaf-b.example.com"],
        "chassis": {
            "kind": "keysight-aresone",
            "host": "aresone1.example.com",
            "credentials": "aresone-admin",
        },
    }
    site_inline = SiteSpec.model_validate(
        {
            "site": "s",
            "where": "physical-l2",
            "inventory": {**inventory_base, "cables": inline_cables},
        }
    )
    site_discovered = SiteSpec.model_validate(
        {"site": "s", "where": "physical-l2", "inventory": inventory_base}
    )  # no inline cables

    _, graph = resolve_template_and_graph(spec)
    inv_inline = resolve_inventory(
        spec, site_inline, graph, role_defaults=shipped_role_defaults(site_inline.where)
    )
    inv_discovered = resolve_inventory(
        spec,
        site_discovered,
        graph,
        role_defaults=shipped_role_defaults(site_discovered.where),
        discovered=SiteDiscovered(cables=inline_cables),
    )

    assert inv_inline is not None and inv_discovered is not None
    assert inv_inline.links == inv_discovered.links
    chassis_keys_inline = sorted(k for k, n in inv_inline.nodes.items() if n.chassis)
    chassis_keys_discovered = sorted(k for k, n in inv_discovered.nodes.items() if n.chassis)
    assert chassis_keys_inline == chassis_keys_discovered
    assert chassis_keys_inline  # there ARE chassis nodes
    assert inv_inline.nodes == inv_discovered.nodes


# ---------------------------------------------------------------------------
# _write_discovered general decision-logic tests (ported from deleted TestInventoryDiscover)
# ---------------------------------------------------------------------------


def test_diff_only_no_apply_does_not_write(tmp_path, monkeypatch):
    """(a) Larger plant found, no --apply: prints hint, does NOT update the file."""
    monkeypatch.chdir(tmp_path)
    _write_switch_spec(tmp_path)

    existing_link = InventoryLink(a=("spine1", "Ethernet0"), b=("leaf1", "Ethernet0"))
    new_link = InventoryLink(a=("spine2", "Ethernet0"), b=("leaf2", "Ethernet0"))
    discovered_path_ = _seed_discovered(tmp_path, [existing_link])
    before_mtime = discovered_path_.stat().st_mtime

    # Discover returns both links (strictly larger plant)
    discovered = [existing_link, new_link]
    monkeypatch.setattr(
        "fabricgym._cli.fabric.discover_for_inventory", lambda inv, store: discovered
    )
    monkeypatch.setattr("fabricgym._cli.fabric.probe_host_vrfs", lambda ex: {})

    result = runner.invoke(fabric_app, _discover_args())
    assert result.exit_code == 0, f"{result.stdout}\n{result.exception}"
    assert "Run with --apply" in result.output
    assert discovered_path_.stat().st_mtime == before_mtime, "file must not be modified"


def test_apply_writes_updated_discovered_file(tmp_path, monkeypatch):
    """(b) Larger plant + --apply: file is updated with the new link."""
    monkeypatch.chdir(tmp_path)
    _write_switch_spec(tmp_path)

    existing_link = InventoryLink(a=("spine1", "Ethernet0"), b=("leaf1", "Ethernet0"))
    new_link = InventoryLink(a=("spine2", "Ethernet0"), b=("leaf2", "Ethernet0"))
    _seed_discovered(tmp_path, [existing_link])

    discovered = [existing_link, new_link]
    monkeypatch.setattr(
        "fabricgym._cli.fabric.discover_for_inventory", lambda inv, store: discovered
    )
    monkeypatch.setattr("fabricgym._cli.fabric.probe_host_vrfs", lambda ex: {})

    result = runner.invoke(fabric_app, _discover_args("--apply"))
    assert result.exit_code == 0, f"{result.stdout}\n{result.exception}"

    written = SiteDiscovered.load_yaml(_discovered_file(tmp_path))
    assert len(written.cables) == 2


def test_shrinkage_refused_without_force(tmp_path, monkeypatch):
    """(c) Discovered plant is strictly smaller → exits non-zero, file unchanged."""
    monkeypatch.chdir(tmp_path)
    _write_switch_spec(tmp_path)

    link_a = InventoryLink(a=("spine1", "Ethernet0"), b=("leaf1", "Ethernet0"))
    link_b = InventoryLink(a=("spine2", "Ethernet0"), b=("leaf2", "Ethernet0"))
    discovered_path_ = _seed_discovered(tmp_path, [link_a, link_b])
    before_mtime = discovered_path_.stat().st_mtime

    # Discover returns only one link (shrinkage)
    monkeypatch.setattr("fabricgym._cli.fabric.discover_for_inventory", lambda inv, store: [link_a])
    monkeypatch.setattr("fabricgym._cli.fabric.probe_host_vrfs", lambda ex: {})

    result = runner.invoke(fabric_app, _discover_args("--apply"))
    assert result.exit_code != 0
    assert "shrinkage" in result.output.lower() or "force" in result.output.lower()
    assert discovered_path_.stat().st_mtime == before_mtime, "file must not be modified"


def test_force_overrides_shrinkage(tmp_path, monkeypatch):
    """(d) Discovered plant is strictly smaller + --force: writes the smaller plant."""
    monkeypatch.chdir(tmp_path)
    _write_switch_spec(tmp_path)

    link_a = InventoryLink(a=("spine1", "Ethernet0"), b=("leaf1", "Ethernet0"))
    link_b = InventoryLink(a=("spine2", "Ethernet0"), b=("leaf2", "Ethernet0"))
    _seed_discovered(tmp_path, [link_a, link_b])

    monkeypatch.setattr("fabricgym._cli.fabric.discover_for_inventory", lambda inv, store: [link_a])
    monkeypatch.setattr("fabricgym._cli.fabric.probe_host_vrfs", lambda ex: {})

    result = runner.invoke(fabric_app, _discover_args("--apply", "--force"))
    assert result.exit_code == 0, f"{result.stdout}\n{result.exception}"

    written = SiteDiscovered.load_yaml(_discovered_file(tmp_path))
    assert len(written.cables) == 1


def test_vrf_bootstrap_auto_writes_without_apply(tmp_path, monkeypatch):
    """(e) File exists with cables; first-time VRF data for a host → auto-writes without --apply."""
    monkeypatch.chdir(tmp_path)
    _write_switch_spec(tmp_path)

    existing_link = InventoryLink(a=("spine1", "Ethernet0"), b=("leaf1", "Ethernet0"))
    # File already has cables but no VRF data
    _seed_discovered(tmp_path, [existing_link], vrf={})

    # Cables are unchanged; VRF probe returns data for a new host
    monkeypatch.setattr(
        "fabricgym._cli.fabric.discover_for_inventory", lambda inv, store: [existing_link]
    )

    # We need probe_host_vrfs to be called per-host. The discover command
    # iterates over host-role nodes; our spec has hosts_per_leaf=0 so the
    # VRF loop body is never entered. We test _write_discovered directly
    # instead, which is the unit under test for this decision branch.
    from fabricgym._cli.fabric import _paths, _scoped_dirs, _site_read_dirs, _write_discovered

    host_observed = {"host1": {"fab0": "vrf-fab0"}}
    lab = _paths().library
    read_dirs = _site_read_dirs(_scoped_dirs(lab))
    _write_discovered(
        "lab",
        [existing_link],
        host_observed,
        apply=False,
        force=False,
        read_dirs=read_dirs,
        out_dir=lab.fabric_dir,
    )

    written = SiteDiscovered.load_yaml(_discovered_file(tmp_path))
    assert written.vrf == {"host1": {"fab0": "vrf-fab0"}}, (
        "VRF bootstrap should auto-write first-time VRF data without --apply"
    )


# ---------------------------------------------------------------------------
# Finding 2 (task-5 review): discovered file resolves across the same
# read-root chain as authored sites, not just the lab dir.
# ---------------------------------------------------------------------------

# Chassis cable plant reused from test_chassis_discovered_build_equals_inline:
# a chassis-bearing physical-l2 fabric has no host nodes from topology size
# alone, so a successful `build` proves the discovered file's cables (and
# thus the chassis ports) were actually read, not silently dropped.
_CHASSIS_CABLES = [
    {"a": ["spine1", "Ethernet0"], "b": ["leaf1", "Ethernet0"]},
    {"a": ["spine1", "Ethernet4"], "b": ["leaf2", "Ethernet4"]},
    {"a": ["spine2", "Ethernet0"], "b": ["leaf1", "Ethernet8"]},
    {"a": ["spine2", "Ethernet4"], "b": ["leaf2", "Ethernet0"]},
    {"a": ["leaf1", "Ethernet32"], "b": ["aresone1", "1.1.1"]},
    {"a": ["leaf1", "Ethernet36"], "b": ["aresone1", "1.1.2"]},
    {"a": ["leaf1", "Ethernet40"], "b": ["aresone1", "1.2.1"]},
    {"a": ["leaf1", "Ethernet44"], "b": ["aresone1", "1.2.2"]},
    {"a": ["leaf2", "Ethernet32"], "b": ["aresone1", "1.3.1"]},
    {"a": ["leaf2", "Ethernet36"], "b": ["aresone1", "1.3.2"]},
    {"a": ["leaf2", "Ethernet40"], "b": ["aresone1", "1.4.1"]},
    {"a": ["leaf2", "Ethernet44"], "b": ["aresone1", "1.4.2"]},
]


def _write_chassis_spec_and_site(fabric_root: Path, *, site: str = "s") -> None:
    """Write a chassis-bearing physical-l2 spec + site (no inline cables) into
    ``fabric_root`` (a fabric root directory, e.g. ``<tmp>/fabric``)."""
    specs = fabric_root / "specs"
    specs.mkdir(parents=True, exist_ok=True)
    (specs / "ares.yaml").write_text(
        "fabric: ares\ntopology: clos\nsize: {spines: 2, leaves: 2, hosts_per_leaf: 4}\n"
    )
    sites = fabric_root / "sites"
    sites.mkdir(parents=True, exist_ok=True)
    (sites / f"{site}.yaml").write_text(
        f"site: {site}\n"
        "where: physical-l2\n"
        "inventory:\n"
        "  credentials: sonic-admin\n"
        "  spines: [spine-a.example.com, spine-b.example.com]\n"
        "  leaves: [leaf-a.example.com, leaf-b.example.com]\n"
        "  chassis: {kind: keysight-aresone, host: aresone1.example.com, "
        "credentials: aresone-admin}\n"
    )


# Repo's shipped ./fabric tree (parents[3] == repo root from tests/unit/cli/),
# appended as the final read fallback below — mirrors load_fabric_paths's
# real production behavior (in-repo ./fabric always resolves shipped
# platforms/profiles) since these tests pin a synthetic FabricPaths and would
# otherwise lose access to the shipped `physical-l2` platform used by build.
_REPO_FABRIC = Path(__file__).resolve().parents[3] / "fabric"


def _pin_paths(monkeypatch, lab_fabric: Path, *extra_read_dirs: Path) -> None:
    pin(monkeypatch, pinned_paths(_REPO_FABRIC, lab_fabric, *extra_read_dirs))


def _pin_lab_with_library_copy(monkeypatch, tmp_path: Path, lab_fabric: Path) -> Path:
    """Pin one lab plus a tmp copy of the shipped library; returns the library fabric dir.

    A lab hierarchy reads its own dir and the library, so the library copy is
    the second read root a discovered file can live in.
    """
    library = tmp_path / "repo" / "fabric"
    shutil.copytree(
        _REPO_FABRIC,
        library,
        ignore=shutil.ignore_patterns("bound", "deployed", "fabric.local.yaml"),
    )
    pin(monkeypatch, pinned_paths(library, lab_fabric))
    return library


def test_build_reads_discovered_file_from_extra_read_root(tmp_path, monkeypatch):
    """A discovered file committed to the library (the other read root of a
    lab's hierarchy) must still be picked up by `build` — it is not shadowed
    by the lab having none."""
    monkeypatch.chdir(tmp_path)
    write_dir = tmp_path / "fabric"
    library_dir = _pin_lab_with_library_copy(monkeypatch, tmp_path, write_dir)
    _write_chassis_spec_and_site(write_dir)

    # Discovered file lives ONLY in the library, never in the lab dir.
    discovered = SiteDiscovered(cables=_CHASSIS_CABLES)
    discovered.save_yaml(discovered_path("s", library_dir))
    assert not discovered_path("s", write_dir).exists()

    out = tmp_path / "out.yaml"
    result = runner.invoke(fabric_app, ["build", "ares", "--site", "s", "--output", str(out)])
    assert result.exit_code == 0, f"{result.output}\n{result.exception}"
    bound_text = out.read_text()
    assert "aresone1" in bound_text, (
        "chassis ports only materialize from the discovered cable plant — "
        "their presence proves the extra read root was consulted"
    )


def _write_switch_site_and_spec(fabric_root: Path, *, site: str = "lab") -> None:
    """Non-chassis switch-only spec + site, written directly into
    ``fabric_root`` (a fabric root directory, mirroring
    ``_write_chassis_spec_and_site``)."""
    specs = fabric_root / "specs"
    specs.mkdir(parents=True, exist_ok=True)
    (specs / "phys.yaml").write_text(
        "fabric: phys\ntopology: clos\nsize: {spines: 2, leaves: 2, hosts_per_leaf: 0}\n"
    )
    sites = fabric_root / "sites"
    sites.mkdir(parents=True, exist_ok=True)
    (sites / f"{site}.yaml").write_text(
        f"site: {site}\n"
        "where: physical\n"
        "inventory:\n"
        "  spines: [spine-a.example.com, spine-b.example.com]\n"
        "  leaves: [leaf-a.example.com, leaf-b.example.com]\n"
        "  credentials: lab\n"
    )
    creds = fabric_root / "credentials"
    creds.mkdir(parents=True, exist_ok=True)
    (creds / "lab.yaml").write_text(
        "file_kind: credential_store\ncredentials:\n  lab: {method: ssh_agent, username: admin}\n"
    )


def test_discover_refuses_when_existing_discovered_file_is_outside_lab_dir(tmp_path, monkeypatch):
    """The discovered file for this site lives in the library, not in the lab
    dir the command writes to. A second copy would make every later command
    hit FabricNameConflict, so discover stops instead of writing it."""
    lab_dir = tmp_path / "fabric"
    library_dir = _pin_lab_with_library_copy(monkeypatch, tmp_path, lab_dir)
    _write_switch_site_and_spec(lab_dir)

    existing_link = InventoryLink(a=("spine1", "Ethernet0"), b=("leaf1", "Ethernet0"))
    library_discovered = discovered_path("lab", library_dir)
    SiteDiscovered(cables=[existing_link.model_dump(mode="json")]).save_yaml(library_discovered)
    lab_discovered = discovered_path("lab", lab_dir)

    monkeypatch.setattr(
        "fabricgym._cli.fabric.discover_for_inventory", lambda inv, store: [existing_link]
    )
    monkeypatch.setattr("fabricgym._cli.fabric.probe_host_vrfs", lambda ex: {})

    result = runner.invoke(
        fabric_app, ["discover", "phys", "--site", "lab", "--credentials", "lab", "--apply"]
    )
    assert result.exit_code == 1, f"{result.output}\n{result.exception}"

    flat_output = result.output.replace("\n", "")
    assert str(library_discovered) in flat_output
    assert "outside this command's hierarchy" in flat_output
    assert not lab_discovered.exists(), "discover must not write a second copy"


def _pin_library_and_two_labs(monkeypatch, tmp_path: Path):
    """A tmp library copy plus lab A (holds the site + credentials) and an empty lab B.

    The ``phys`` spec lives in the library, so discover has a library primary and
    must adopt lab A from the ``--site`` it names.
    """
    lab_a = tmp_path / "lab-a" / "fabric"
    lab_b = tmp_path / "lab-b" / "fabric"
    lab_b.mkdir(parents=True)
    library = tmp_path / "repo" / "fabric"
    shutil.copytree(
        _REPO_FABRIC,
        library,
        ignore=shutil.ignore_patterns("bound", "deployed", "fabric.local.yaml"),
    )
    _write_switch_site_and_spec(lab_a)
    (library / "specs").mkdir(exist_ok=True)
    (lab_a / "specs" / "phys.yaml").rename(library / "specs" / "phys.yaml")
    (lab_a / "specs").rmdir()
    pin(monkeypatch, pinned_paths(library, lab_a, lab_b))
    monkeypatch.chdir(tmp_path / "repo")
    link = InventoryLink(a=("spine1", "Ethernet0"), b=("leaf1", "Ethernet0"))
    monkeypatch.setattr("fabricgym._cli.fabric.discover_for_inventory", lambda inv, store: [link])
    monkeypatch.setattr("fabricgym._cli.fabric.probe_host_vrfs", lambda ex: {})
    return library, lab_a, lab_b, link


def test_discover_library_spec_writes_into_the_sites_lab(tmp_path, monkeypatch):
    """A library spec with a site that lives in lab A: the discovered file and the
    credentials lookup use lab A, and nothing lands in the library or lab B."""
    library, lab_a, lab_b, _ = _pin_library_and_two_labs(monkeypatch, tmp_path)

    result = runner.invoke(
        fabric_app, ["discover", "phys", "--site", "lab", "--credentials", "lab", "--apply"]
    )
    assert result.exit_code == 0, f"{result.output}\n{result.exception}"
    assert discovered_path("lab", lab_a).exists()
    assert not (library / "sites" / "lab.discovered.yaml").exists()
    assert not (lab_b / "sites").exists()


def test_discover_rewrites_existing_file_in_the_sites_lab(tmp_path, monkeypatch):
    library, lab_a, lab_b, link = _pin_library_and_two_labs(monkeypatch, tmp_path)
    existing = discovered_path("lab", lab_a)
    SiteDiscovered(cables=[]).save_yaml(existing)

    result = runner.invoke(
        fabric_app, ["discover", "phys", "--site", "lab", "--credentials", "lab", "--apply"]
    )
    assert result.exit_code == 0, f"{result.output}\n{result.exception}"
    assert len(SiteDiscovered.load_yaml(existing).cables) == 1
    assert not (library / "sites" / "lab.discovered.yaml").exists()
    assert not (lab_b / "sites").exists()


def test_build_discovered_file_conflict_across_roots_is_loud(tmp_path, monkeypatch):
    """The same site's discovered file present in two read roots is a loud
    conflict (no silent first-wins), naming both paths."""
    write_dir = tmp_path / "fabric"
    library_dir = _pin_lab_with_library_copy(monkeypatch, tmp_path, write_dir)
    _write_chassis_spec_and_site(write_dir)

    lab_discovered = discovered_path("s", write_dir)
    library_discovered = discovered_path("s", library_dir)
    SiteDiscovered(cables=_CHASSIS_CABLES).save_yaml(lab_discovered)
    SiteDiscovered(cables=_CHASSIS_CABLES).save_yaml(library_discovered)

    out = tmp_path / "out.yaml"
    result = runner.invoke(fabric_app, ["build", "ares", "--site", "s", "--output", str(out)])
    assert result.exit_code != 0
    # Rich word-wraps long paths across lines in the console output; flatten
    # before substring-checking that both paths are actually named.
    flat_output = result.output.replace("\n", "")
    assert str(lab_discovered) in flat_output
    assert str(library_discovered) in flat_output
    assert not out.exists()
