"""containerlab-sonic-vm-frr: SONiC VMs, one boot for every phase.

The VM boot costs about 6 min, so one lab serves ordered phases
(tests/clab/README.md):

  A  clab path: the VMs as the containerlab deploy configured them
  S  switch reads and switch-link on that routed fabric (hosts reachable)
  B  physical path, adopt: the same VMs driven as stand-in physical switches
  -- reset to bare VMs (the platform's own prepare commands)
  C  physical path, allocate

Tests run in file order. A later phase checks that the earlier one finished
in this session and fails with "precondition: ..." when it did not, so a
cascade from an earlier failure reads as one.
"""

from __future__ import annotations

import ipaddress
import json
import subprocess
import time

import pytest
import yaml

from fabricgym._domain.fabric.bound import BoundTopology
from fabricgym._domain.fabric.deployed import DeployedTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.impairments.switch_ecn import switch_ecn_mark_all_definition
from fabricgym._infrastructure.impairments.switch_link import switch_link_definition
from fabricgym.fabric import CredentialStore, node_driver
from fabricgym.impairments import ImpairmentContext, ImpairmentSpec
from fabricgym.sonic.ecn import MARK_ALL_PROFILE
from fabricgym.sonic.telemetry import SonicOidResolutionError

from .harness import hosts_by_leaf, ping_check, poll_until, run_cli, use_sandbox_installation
from .sonic_vm import (
    bgp_summary,
    fabric_peer_count,
    gnmi_counter_sources,
    interface_addresses,
    lldp_neighbors,
    not_ready_on_error,
    port_mtu,
    reset_to_bare,
    run,
    switches,
    try_run,
    wait_bgp_established,
)
from .standin import PhaseState, fabric_cables, require_phase, write_standin

pytestmark = [pytest.mark.clab, pytest.mark.clab_sonic_vm]

SWITCH_ROLES = (NodeRole.SPINE, NodeRole.LEAF)


def _fabric_links(lab, node):
    """The node's spine–leaf interfaces in the deployed topology."""
    roles = {n.name: n.role for n in lab.deployed.nodes}
    return [i for i in node.interfaces if roles[i.peer] in SWITCH_ROLES]


@pytest.fixture(scope="module")
def phases() -> PhaseState:
    return PhaseState()


# --- phase A: clab path ------------------------------------------------------


def test_phase_a_hostnames(sonic_vm_lab, phases):
    for node in switches(sonic_vm_lab):
        assert run(node, "hostname").strip() == node.name
    phases.done.add("a.hostnames")


def test_phase_a_bgp(sonic_vm_lab, phases):
    wait_bgp_established(sonic_vm_lab, switches(sonic_vm_lab))
    phases.done.add("a.bgp")


def test_phase_a_cross_leaf_ping(sonic_vm_lab, phases):
    lab = sonic_vm_lab
    groups = hosts_by_leaf(lab.deployed)
    assert len(groups) >= 2, "scenario needs hosts on two leaves"
    (_, hosts_a), (_, hosts_b) = sorted(groups.items())[:2]
    src = sorted(hosts_a, key=lambda n: n.name)[0]
    dst = sorted(hosts_b, key=lambda n: n.name)[0]
    target = dst.interfaces[0].ip
    assert target, f"{dst.name} has no fabric address"
    poll_until(
        lambda: ping_check(lab.container(src.name), target),
        timeout=180,
        describe=f"{src.name} -> {dst.name} ({target}) cross-leaf ping",
    )
    phases.done.add("a.ping")


def test_phase_a_lldp_sees_bound_peers(sonic_vm_lab, phases):
    lab = sonic_vm_lab

    def check():
        missing = []
        for node in switches(lab):
            seen = lldp_neighbors(node)
            for iface in _fabric_links(lab, node):
                if seen.get(iface.name) != iface.peer:
                    missing.append(f"{node.name}:{iface.name} sees {seen.get(iface.name)!r}")
        return not missing, "\n".join(missing) or "all seen"

    poll_until(
        not_ready_on_error(check),
        timeout=120,
        describe="every switch's LLDP shows its bound peers",
    )
    phases.done.add("a.lldp")


def test_phase_a_gnmi_counters_from_every_switch(sonic_vm_lab, phases, monkeypatch):
    lab = sonic_vm_lab
    use_sandbox_installation(monkeypatch, lab.sandbox)  # build_gnmic_config loads settings
    names = {n.name for n in switches(lab)}

    def check():
        try:
            counts = gnmi_counter_sources(lab)
        except SonicOidResolutionError as exc:  # gnmi not serving yet: keep polling
            return False, f"port-to-OID resolution not ready: {exc}"
        silent = sorted(name for name in names if counts.get(name, 0) == 0)
        return not silent, f"counter events per switch: {counts}; silent: {silent}"

    # The VM's gnmi service starts minutes after the rest of SONiC.
    poll_until(
        not_ready_on_error(check),
        timeout=600,
        interval=15,
        describe="gNMI counters from every switch",
    )
    phases.done.add("a.gnmi")


# --- phase S: switch reads and switch-link -----------------------------------
# Runs on phase A's fabric: the only state in which hosts are addressed and
# routed (phase C's stand-in has no hosts, and the reset strips host-facing L3).


def _oper_up(lab, store, node: str, port: str) -> bool:
    with node_driver(lab.deployed, node, store) as (driver, session):
        [state] = driver.oper_state(session, [port])
    return state.oper_up


def _wait_lldp(lab) -> None:
    def check() -> tuple[bool, str]:
        missing = []
        for node in switches(lab):
            seen = lldp_neighbors(node)
            missing += [
                f"{node.name}:{i.name}"
                for i in _fabric_links(lab, node)
                if seen.get(i.name) != i.peer
            ]
        return not missing, f"no LLDP neighbor yet on {missing}"

    poll_until(not_ready_on_error(check), timeout=120, describe="LLDP neighbors back")


def test_phase_switch_reads(sonic_vm_lab, phases, monkeypatch):
    for step in ("a.hostnames", "a.bgp", "a.ping", "a.lldp", "a.gnmi"):
        require_phase(phases, step)
    lab = sonic_vm_lab
    use_sandbox_installation(monkeypatch, lab.sandbox)  # node_driver reads the platform file
    store = CredentialStore({})  # containerlab VMs log in with the platform's own login
    nodes = switches(lab)
    wait_bgp_established(lab, nodes)

    groups = hosts_by_leaf(lab.deployed)
    assert len(groups) >= 2, "scenario needs hosts on two leaves"
    (leaf_name, hosts_a), (_, hosts_b) = sorted(groups.items())[:2]
    leaf = next(n for n in nodes if n.name == leaf_name)
    uplinks = sorted(_fabric_links(lab, leaf), key=lambda i: i.name)
    uplink = uplinks[0]
    peer_key = f"{uplink.peer}:{uplink.peer_port}"

    # switch-link: inject -> the shut port oper-down -> restore -> both ends up.
    spec = ImpairmentSpec(
        name="phase-s-uplink",
        kind="switch-link",
        target={"node": leaf.name, "interfaces": [uplink.name]},
    )
    assert switch_link_definition.validate(spec, lab.deployed) == []
    link = switch_link_definition.adapter_factory(
        spec, ImpairmentContext(topology=lab.deployed, credential_store=store)
    )
    timeout = switch_link_definition.verify_timeout_s
    link.inject()
    try:

        def shut_port_down() -> tuple[bool, str]:
            own = _oper_up(lab, store, leaf.name, uplink.name)
            return not own, f"{leaf.name}:{uplink.name} oper up={own}"

        poll_until(
            shut_port_down, timeout=timeout, interval=0.5, describe="the shut port oper-down"
        )
    finally:
        restored = link.restore()  # never leave the uplink down for phase B
    detail = json.loads(restored.detail)
    # Pinned False on this image: the VM's NIC keeps link when the guest shuts
    # the port, so the peer stays oper-up (it did for 90 s when probed). Peer
    # follow-down is confirmed on the hardware 2x2 Clos ladder instead. The
    # restore still has to name the peer port, i.e. it read it.
    assert detail["peer_followed_down"] == {peer_key: False}, (
        f"this image kept the peer link up until now; if {peer_key} now follows the shut "
        f"port down, update this pin and the README's phase S bullet. Restore record: {detail}"
    )
    assert "peers_unreadable" not in detail, detail
    verified = link.verify()
    assert link.peer_followed_up == {peer_key: True}, verified.detail
    assert _oper_up(lab, store, leaf.name, uplink.name)
    assert _oper_up(lab, store, uplink.peer, uplink.peer_port)
    # Leave the fabric as phase A found it: phase B discovers cables over LLDP.
    wait_bgp_established(lab, nodes)
    _wait_lldp(lab)

    # tx_octets moves on the leaf's uplinks while a ping runs between hosts.
    src = sorted(hosts_a, key=lambda n: n.name)[0]
    dst = sorted(hosts_b, key=lambda n: n.name)[0]
    target = dst.interfaces[0].ip
    assert target and dst.interfaces[0].prefix_len, f"{dst.name} has no fabric address"
    poll_until(
        lambda: ping_check(lab.container(src.name), target),
        timeout=180,
        describe=f"{src.name} -> {dst.name} ({target}) ping after restore",
    )
    ports = [i.name for i in uplinks]
    with node_driver(lab.deployed, leaf.name, store) as (driver, session):
        polls = driver.counter_poll_intervals(session)
    assert polls.port_ms, f"PORT_STAT polling disabled: {polls}"
    # A read can trail its read_at by up to one PORT_STAT interval, so a
    # window of `window` s is sure to hold `window - lag` s of the flood.
    lag = polls.port_ms / 1000
    window = max(2.0, 2 * lag)

    def octets_delta(driver, session) -> tuple[int, dict, dict]:
        first = driver.tx_octets(session, ports)
        time.sleep(window)
        second = driver.tx_octets(session, ports)
        assert second[0].read_at > first[0].read_at
        before = {r.port: r.tx_octets for r in first}
        after = {r.port: r.tx_octets for r in second}
        # ECMP puts the flow on one uplink: sum over the leaf's uplinks.
        return sum(after.values()) - sum(before.values()), before, after

    with node_driver(lab.deployed, leaf.name, store) as (driver, session):
        background, *_ = octets_delta(driver, session)  # keepalives, LLDP: no flood yet

    # Echo requests leave the leaf on an uplink: 1000 B payload + ICMP 8 +
    # IPv4 20 + Ethernet 14 per frame, 100 frames/s.
    pps, frame = 100, 1000 + 8 + 20 + 14
    lead = lag + 1.0  # the flood is in every counter refresh the reads can see
    count = int(pps * (lead + window + lag + 1.0))
    floor = int(pps * frame * (window - lag) / 2)  # half the bytes surely in the window
    ping = subprocess.Popen(
        ["docker", "exec", lab.container(src.name)]
        + ["ping", "-q", "-i", str(1 / pps), "-s", "1000", "-c", str(count), target],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        time.sleep(lead)
        with node_driver(lab.deployed, leaf.name, store) as (driver, session):
            traffic, before, after = octets_delta(driver, session)
    finally:
        out, _ = ping.communicate(timeout=120)
    assert ping.returncode == 0, f"ping exited {ping.returncode}\n{out}"
    record = {"window_s": window, "lag_s": lag, "background": background}
    record |= {"traffic": traffic, "floor": floor, "before": before, "after": after}
    # Kept in the session sandbox: the run's measured deltas.
    (lab.sandbox / "phase-s-tx-octets.json").write_text(json.dumps(record, indent=2))
    assert traffic - background >= floor, f"the flood did not show on the uplinks: {record}"

    # The remaining reads return values on the routed fabric.
    prefix = str(ipaddress.ip_interface(f"{target}/{dst.interfaces[0].prefix_len}").network)
    with node_driver(lab.deployed, leaf.name, store) as (driver, session):
        routing = driver.routing_summary(session, [prefix])
        width = driver.ecmp_width(session)
    states = {s.peer: s.state for s in routing.sessions}
    assert len(states) == fabric_peer_count(lab, leaf), states
    assert all(s == "Established" for s in states.values()), states
    assert routing.installed_next_hops[prefix] >= 1, routing
    assert width >= 1


def _config_db(node) -> dict:
    """The switch's whole CONFIG_DB, as `sonic-cfggen -d --print-data` prints it."""
    data: dict = json.loads(run(node, "sonic-cfggen -d --print-data"))
    return data


def _queue_profile(node, port: str, queue: int) -> str:
    return run(node, f"sonic-db-cli CONFIG_DB HGET 'QUEUE|{port}|{queue}' wred_profile").strip()


def test_phase_s_ecn_mark_all_round_trip(sonic_vm_lab, monkeypatch):
    lab = sonic_vm_lab
    use_sandbox_installation(monkeypatch, lab.sandbox)  # node_driver reads the platform file
    store = CredentialStore({})
    leaf = next(n for n in switches(lab) if n.role == NodeRole.LEAF)
    port, other = sorted(i.name for i in _fabric_links(lab, leaf))[:2]
    queue = 3
    before = _config_db(leaf)

    spec = ImpairmentSpec(
        name="phase-s-ecn",
        kind="switch-ecn-mark-all",
        target={"node": leaf.name, "interfaces": [port], "queue": queue},
    )
    assert switch_ecn_mark_all_definition.validate(spec, lab.deployed) == []
    mark = switch_ecn_mark_all_definition.adapter_factory(
        spec, ImpairmentContext(topology=lab.deployed, credential_store=store)
    )
    mark.prepare()  # read-only: a failure here leaves nothing to restore
    try:
        mark.inject()  # inside the try: a partial inject is restored too
        assert _queue_profile(leaf, port, queue) == MARK_ALL_PROFILE
        assert _queue_profile(leaf, other, queue) != MARK_ALL_PROFILE
    finally:
        mark.restore()  # never leave the queue repointed for phase B
    mark.verify()
    after = _config_db(leaf)
    changed = sorted(t for t in before.keys() | after.keys() if before.get(t) != after.get(t))
    assert after == before, f"CONFIG_DB tables differ after restore: {changed}"


def test_phase_s_switch_link_waits_for_bundle(sonic_vm_lab):
    # Bundle rejoin needs two or more links between one leaf and one spine.
    pairs = [
        (n.name, i.peer)
        for n in switches(sonic_vm_lab)
        if n.role == NodeRole.LEAF
        for i in _fabric_links(sonic_vm_lab, n)
    ]
    if len(pairs) == len(set(pairs)):
        pytest.skip(
            "this topology has one link per leaf-spine pair, so no bundle to degrade; "
            "bundle rejoin is left to the hardware gate"
        )
    pytest.fail(f"the topology now has parallel leaf-spine links ({pairs}): write this test")


# --- phase B: physical path, adopt -------------------------------------------


def _cli(lab, *args: str, timeout: int = 600):
    return run_cli(list(args), cwd=lab.sandbox, timeout=timeout)


def _ok(result, what: str) -> None:
    assert result.returncode == 0, (
        f"{what} exited {result.returncode}\n--- stdout ---\n{result.stdout}"
        f"\n--- stderr ---\n{result.stderr}"
    )


def _applied_ops(path) -> dict:
    deployed = DeployedTopology.load_yaml(path)
    return dict(deployed.platform_stash["physical"]["applied_ops"])


def test_phase_b_discover_finds_bound_cables(sonic_vm_lab, phases):
    lab = sonic_vm_lab
    standin = write_standin(lab, "adopt")
    r = _cli(
        lab,
        "fabric",
        "discover",
        str(standin.spec),
        "--site",
        str(standin.site),
        "--credentials",
        standin.credentials,
    )
    _ok(r, "fabric discover")
    found = yaml.safe_load(standin.discovered_path(lab.sandbox).read_text())["cables"]
    assert {frozenset({tuple(c["a"]), tuple(c["b"])}) for c in found} == fabric_cables(lab.deployed)
    phases.adopt = standin
    phases.done.add("b.discover")


def test_phase_b_adopt_reads_live_l3(sonic_vm_lab, phases):
    require_phase(phases, "b.discover")
    lab, standin = sonic_vm_lab, phases.adopt
    _ok(_cli(lab, "fabric", "build", str(standin.spec), "--site", str(standin.site)), "build")
    _ok(
        _cli(
            lab,
            "fabric",
            "adopt",
            "-t",
            standin.target,
            "--credentials",
            standin.credentials,
            "--apply",
        ),
        "fabric adopt",
    )
    bound = BoundTopology.load_yaml(standin.bound_path(lab.sandbox))
    clab = {(n.name, i.name): i.ip for n in lab.deployed.nodes for i in n.interfaces}
    for node in bound.nodes:
        for iface in node.interfaces:
            assert iface.ip == clab[(node.name, iface.name)], f"{node.name}:{iface.name}"
        live = bgp_summary(next(n for n in switches(lab) if n.name == node.name))
        assert (node.bgp_asn, node.router_id) == (live["as"], live["routerId"]), node.name
    phases.done.add("b.adopt")


def test_phase_b_first_deploy_changes_nothing(sonic_vm_lab, phases):
    require_phase(phases, "b.adopt")
    lab, standin = sonic_vm_lab, phases.adopt
    _ok(
        _cli(
            lab,
            "fabric",
            "deploy",
            "-t",
            standin.target,
            "-o",
            standin.target,
            "--credentials",
            standin.credentials,
            "--yes",
        ),
        "first fabric deploy",
    )
    # Adopted bound == live: nothing pushed, no baseline recorded, so the
    # repair deploy below may reuse the same -o without --force.
    assert _applied_ops(standin.deployed_path(lab.sandbox)) == {}
    phases.done.add("b.deploy")


def test_phase_b_drift_is_detected(sonic_vm_lab, phases):
    require_phase(phases, "b.deploy")
    lab, standin = sonic_vm_lab, phases.adopt
    leaf = next(n for n in switches(lab) if n.name.startswith("leaf"))
    run(leaf, "sudo config interface mtu Ethernet0 1500")
    r = _cli(
        lab,
        "fabric",
        "drift",
        "-t",
        standin.target,
        "--credentials",
        standin.credentials,
        "--desired",
        "--deployed",
        standin.target,
    )
    out = r.stdout + r.stderr
    assert r.returncode == 1, f"drift exited {r.returncode}\n{out}"
    # Exit 1 is also what a crash returns: require the drift itself in the
    # report (the values, not the wording) and no traceback.
    assert "Traceback" not in out, out
    for value in (leaf.name, "Ethernet0", "1500", "9100"):
        assert value in out, f"{value!r} missing from the drift report:\n{out}"
    phases.drift_leaf = leaf.name
    phases.done.add("b.drift")


def test_phase_b_repair_pushes_and_keeps_adopted_bgp(sonic_vm_lab, phases):
    require_phase(phases, "b.drift")
    lab, standin = sonic_vm_lab, phases.adopt
    _ok(
        _cli(
            lab,
            "fabric",
            "deploy",
            "-t",
            standin.target,
            "-o",
            standin.target,
            "--credentials",
            standin.credentials,
            "--yes",
        ),
        "repair fabric deploy",
    )
    ops = _applied_ops(standin.deployed_path(lab.sandbox))
    assert list(ops) == [phases.drift_leaf]
    [op] = ops[phases.drift_leaf]
    assert (op["table"], op["key"], op["before"], op["after"]) == (
        "interface_mtu",
        "Ethernet0",
        "1500",
        "9100",
    )
    # A non-empty diff takes the apply path, which pushes routing to every
    # switch: each must still run its adopted ASN.
    bound = {n.name: n for n in BoundTopology.load_yaml(standin.bound_path(lab.sandbox)).nodes}
    nodes = switches(lab)
    wait_bgp_established(lab, nodes)
    for node in nodes:
        assert bgp_summary(node)["as"] == bound[node.name].bgp_asn, node.name
    phases.done.add("b.repair")


def test_phase_b_drift_clean_after_repair(sonic_vm_lab, phases):
    require_phase(phases, "b.repair")
    lab, standin = sonic_vm_lab, phases.adopt
    _ok(
        _cli(
            lab,
            "fabric",
            "drift",
            "-t",
            standin.target,
            "--credentials",
            standin.credentials,
            "--desired",
            "--deployed",
            standin.target,
        ),
        "drift after repair",
    )
    phases.done.add("b.drift_clean")


def test_phase_b_cleanup_restores_recorded_before(sonic_vm_lab, phases):
    require_phase(phases, "b.drift_clean")
    lab, standin = sonic_vm_lab, phases.adopt
    _ok(
        _cli(
            lab,
            "fabric",
            "cleanup",
            "-t",
            standin.target,
            "--credentials",
            standin.credentials,
            "--yes",
        ),
        "fabric cleanup",
    )
    # Cleanup restores the `before` recorded by the deploy that changed the
    # port: the induced 1500, not the 9100 the clab deploy set.
    leaf = next(n for n in switches(lab) if n.name == phases.drift_leaf)
    assert port_mtu(leaf, "Ethernet0") == "1500"
    phases.done.add("b.cleanup")


def test_phase_b_allocate_onto_configured_vms_halts(sonic_vm_lab, phases):
    require_phase(phases, "b.cleanup")
    lab = sonic_vm_lab
    standin = write_standin(lab, "allocate")
    _ok(_cli(lab, "fabric", "build", str(standin.spec), "--site", str(standin.site)), "build")
    before = {n.name: interface_addresses(n) for n in switches(lab)}
    r = _cli(
        lab,
        "fabric",
        "deploy",
        "-t",
        standin.target,
        "-o",
        standin.target,
        "--credentials",
        standin.credentials,
        "--yes",
    )
    out = r.stdout + r.stderr
    assert r.returncode == 1, f"deploy exited {r.returncode}\n{out}"
    # Exit 1 is also what a crash returns: require the allocate guard's report
    # (a bound address it refused to push) and no traceback.
    assert "Traceback" not in out, out
    bound = BoundTopology.load_yaml(standin.bound_path(lab.sandbox))
    planned = {i.ip for n in bound.nodes for i in n.interfaces if i.ip}
    assert planned and any(ip in out for ip in planned), f"no bound address in:\n{out}"
    assert not standin.deployed_path(lab.sandbox).exists()
    assert {n.name: interface_addresses(n) for n in switches(lab)} == before
    phases.allocate = standin
    phases.done.add("b.allocate_halts")


# --- reset to bare VMs --------------------------------------------------------


def test_reset_leaves_bare_vms(sonic_vm_lab, phases):
    require_phase(phases, "b.allocate_halts")
    lab = sonic_vm_lab
    nodes = switches(lab)
    reset_to_bare(lab)
    for node in nodes:
        assert interface_addresses(node) == {}, f"reset left addresses on {node.name}"
        assert run(node, "sonic-cfggen -d -v DEVICE_METADATA.localhost.bgp_asn").strip() == ""
        assert run(node, "hostname").strip() == node.name

    def no_bgp() -> tuple[bool, str]:
        states = []
        for node in nodes:
            out = try_run(node, "vtysh -c 'show running-config bgpd'").stdout or ""
            if "failed to connect" in out or not out.strip():
                return False, f"{node.name}: bgpd not up yet"
            states.append(f"{node.name}: {'router bgp' in out}")
        return not any(s.endswith("True") for s in states), "router bgp present: " + ", ".join(
            states
        )

    poll_until(
        not_ready_on_error(no_bgp), timeout=120, describe="bgpd back up with no BGP configured"
    )

    # `config reload` restarts lldp; deploy's pre-flight halts until each
    # switch sees its neighbors again (seen in practice: one VM's lldp came
    # back after the others).
    def lldp_back() -> tuple[bool, str]:
        missing = []
        for node in nodes:
            seen = lldp_neighbors(node)
            missing += [
                f"{node.name}:{i.name}"
                for i in _fabric_links(lab, node)
                if seen.get(i.name) != i.peer
            ]
        return not missing, f"no LLDP neighbor yet on {missing}"

    poll_until(
        not_ready_on_error(lldp_back),
        timeout=120,
        describe="LLDP neighbors back after the reset",
    )
    phases.done.add("reset")


# --- phase C: physical path, allocate ----------------------------------------


def test_phase_c_allocate_deploy_pushes_l3_and_routing(sonic_vm_lab, phases):
    require_phase(phases, "reset")
    lab, standin = sonic_vm_lab, phases.allocate
    assert standin is not None
    _ok(
        _cli(
            lab,
            "fabric",
            "deploy",
            "-t",
            standin.target,
            "-o",
            standin.target,
            "--credentials",
            standin.credentials,
            "--yes",
        ),
        "allocate fabric deploy",
    )
    bound = {n.name: n for n in BoundTopology.load_yaml(standin.bound_path(lab.sandbox)).nodes}
    nodes = switches(lab)
    for node in nodes:
        want = {i.name: f"{i.ip}/{i.prefix_len}" for i in bound[node.name].interfaces}
        assert interface_addresses(node) == want, node.name
    leaf = next(n for n in nodes if n.name == phases.drift_leaf)
    assert port_mtu(leaf, "Ethernet0") == "9100"
    wait_bgp_established(lab, nodes)
    for node in nodes:
        live = bgp_summary(node)
        assert (live["as"], live["routerId"]) == (
            bound[node.name].bgp_asn,
            bound[node.name].router_id,
        )
    phases.done.add("c.deploy")


def test_phase_c_drift_clean(sonic_vm_lab, phases):
    require_phase(phases, "c.deploy")
    lab, standin = sonic_vm_lab, phases.allocate
    _ok(
        _cli(
            lab,
            "fabric",
            "drift",
            "-t",
            standin.target,
            "--credentials",
            standin.credentials,
            "--desired",
            "--deployed",
            standin.target,
        ),
        "drift after allocate deploy",
    )
    phases.done.add("c.drift_clean")


def test_phase_c_cleanup(sonic_vm_lab, phases):
    require_phase(phases, "c.drift_clean")
    lab, standin = sonic_vm_lab, phases.allocate
    # Only the exit code: cleanup restores recorded desired-state ops and never
    # tears down a routing push.
    _ok(
        _cli(
            lab,
            "fabric",
            "cleanup",
            "-t",
            standin.target,
            "--credentials",
            standin.credentials,
            "--yes",
        ),
        "fabric cleanup",
    )
