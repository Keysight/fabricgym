"""clab-link and clab-rate on a live containerlab fabric: window, restore, recovery, fidelity.

Every test here flaps one leaf uplink of the shared, session-scoped
linux-bgp lab, so every test waits for all BGP sessions to re-establish
before it returns: the next test (here or in test_linux_bgp.py) must find
the fabric as converged as it was.
"""

from __future__ import annotations

import json
import os
import signal
import statistics
import subprocess
import sys
import textwrap
import time

import pytest

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._infrastructure.impairments.clab_link import ClabLink, clab_link_definition

from .harness import REPO, docker_exec, poll_until, roles_by_name, run_cli

pytestmark = pytest.mark.clab

ROUTER_ROLES = (NodeRole.SPINE, NodeRole.LEAF)
BGP_TIMEOUT = 300  # bird's stock connect-retry after a flap can take minutes
FIDELITY_CYCLES = 20  # down + up each: 40 samples


def _leaf_uplink(lab):
    roles = roles_by_name(lab.deployed)
    leaf = sorted((n for n in lab.deployed.nodes if n.role == NodeRole.LEAF), key=lambda n: n.name)[
        0
    ]
    iface = sorted(
        (i for i in leaf.interfaces if roles[i.peer] == NodeRole.SPINE), key=lambda i: i.name
    )[0]
    return leaf, iface


def _operstate(lab, node, iface) -> str:
    r = docker_exec(lab.container(node.name), "cat", f"/sys/class/net/{iface.name}/operstate")
    return str(r.stdout).strip()


def _wait_operstate(lab, node, iface, want: str, timeout: float = 10) -> None:
    def check():
        state = _operstate(lab, node, iface)
        return state == want, f"{node.name}:{iface.name} operstate {state}"

    poll_until(check, timeout=timeout, interval=0.2, describe=f"{iface.name} {want}")


def _wait_bgp(lab) -> None:
    """Every router's BGP sessions to other routers are Established again."""
    roles = roles_by_name(lab.deployed)

    def check():
        details, ok = [], True
        for node in (n for n in lab.deployed.nodes if n.role in ROUTER_ROLES):
            expected = sum(1 for i in node.interfaces if roles[i.peer] in ROUTER_ROLES)
            r = docker_exec(lab.container(node.name), "birdc", "show", "protocols")
            established = sum(
                1 for ln in r.stdout.splitlines() if " BGP " in ln and "Established" in ln
            )
            ok = ok and r.returncode == 0 and established == expected
            err = f" (birdc rc={r.returncode}: {r.stderr.strip()})" if r.returncode else ""
            details.append(f"{node.name}: {established}/{expected} Established{err}")
        return ok, "\n".join(details)

    poll_until(check, timeout=BGP_TIMEOUT, interval=2, describe="BGP re-established")


def _ledger(lab):
    # No fabric.local.yaml in the sandbox: library-only, ledger under <sandbox>/fabric.
    return lab.sandbox / "fabric" / "impairments" / f"{lab.deployed.name}.yaml"


def _restore_lab(lab, leaf, iface) -> None:
    """Put the shared lab back however a test ended: link up, no ledger, BGP converged."""
    if _operstate(lab, leaf, iface) != "up":
        docker_exec(lab.container(leaf.name), "ip", "link", "set", iface.name, "up")
    _ledger(lab).unlink(missing_ok=True)
    _wait_operstate(lab, leaf, iface, "up")
    _wait_bgp(lab)


def _spec(leaf, iface, **trigger):
    from fabricgym._domain.impairments.spec import ImpairmentSpec

    return ImpairmentSpec(
        name="uplink",
        kind="clab-link",
        target={"node": leaf.name, "interface": iface.name},
        trigger={"anchor": {"kind": "trial_start"}, **trigger},
    )


def test_link_down_inside_window_and_restored(linux_bgp_lab, tmp_path, monkeypatch):
    from fabricgym import trials
    from fabricgym._infrastructure.storage.filesystem import FileSystemRepository

    lab = linux_bgp_lab
    leaf, iface = _leaf_uplink(lab)
    _wait_bgp(lab)
    monkeypatch.chdir(lab.sandbox)  # library-only ledger, see _ledger()
    seen: list[str] = []

    def trial():
        time.sleep(0.6)
        seen.append(_operstate(lab, leaf, iface))
        # The 2 s hold ends inside the trial: the link comes back while it runs.
        deadline = time.monotonic() + 10
        while _operstate(lab, leaf, iface) != "up" and time.monotonic() < deadline:
            time.sleep(0.1)
        seen.append(_operstate(lab, leaf, iface))
        return {"jct_seconds": 1.0}

    try:
        res = trials.run(
            trial,
            topology=lab.deployed,
            repetitions=1,
            storage=FileSystemRepository(results_root=tmp_path),
            impairments=[_spec(leaf, iface, offset=0.1, hold=2.0, tolerance=0.5)],
        )
        assert seen == ["down", "up"]
        assert _operstate(lab, leaf, iface) == "up"
        [rec] = res.impairments
        assert rec["fired"] is True and rec["error"] is None and not rec["outside_window"]
        assert rec["restore"] is not None and rec["verify"] is not None
        [doc_path] = list(tmp_path.rglob("impairments.json"))
        doc = json.loads(doc_path.read_text())
        assert set(doc) == {"declarations", "firings", "cycles", "warnings"}
        assert [d["name"] for d in doc["declarations"]] == ["uplink"]
        assert [f["name"] for f in doc["firings"]] == ["uplink"]
        # One window, no period: nothing cycles, and a clean firing warns of nothing.
        assert doc["cycles"] == {} and doc["warnings"] == []
        assert not _ledger(lab).exists()
    finally:
        _restore_lab(lab, leaf, iface)


HOLDER = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    from fabricgym import trials
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.spec import ImpairmentSpec

    topo = DeployedTopology.load_yaml(Path(sys.argv[1]))
    trials.run(
        lambda: (time.sleep(120), {"jct_seconds": 1.0})[1],
        topology=topo,
        repetitions=1,
        impairments=[ImpairmentSpec(
            name="uplink", kind="clab-link",
            target={"node": sys.argv[2], "interface": sys.argv[3]},
            trigger={"anchor": {"kind": "trial_start"}, "tolerance": 1.0},
        )],
    )
    """
)


def test_sigkill_mid_hold_then_cli_recover(linux_bgp_lab):
    lab = linux_bgp_lab
    leaf, iface = _leaf_uplink(lab)
    _wait_bgp(lab)
    deployed_path = lab.sandbox / "artifacts" / lab.scenario.name / "deployed.yaml"
    ledger = _ledger(lab)
    env = {k: v for k, v in os.environ.items() if k != "FORCE_COLOR"}
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(deployed_path), leaf.name, iface.name],
        cwd=lab.sandbox,
        env={**env, "PYTHONPATH": str(REPO)},
    )
    try:
        try:

            def held():
                assert holder.poll() is None, f"holder exited early (rc={holder.returncode})"
                state = _operstate(lab, leaf, iface)
                return ledger.exists() and state == "down", f"ledger={ledger.exists()} {state}"

            poll_until(held, timeout=60, interval=0.2, describe="the holder to take the link down")
        finally:
            holder.send_signal(signal.SIGKILL)
            holder.wait()
        # Nothing ran a restore: the link stays down and the ledger still holds it.
        assert _operstate(lab, leaf, iface) == "down" and ledger.exists()

        r = run_cli(["impairments", "recover", lab.deployed.name], cwd=lab.sandbox, timeout=60)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "Recovered: uplink" in r.stdout
        assert _operstate(lab, leaf, iface) == "up"
        assert not ledger.exists()
    finally:
        _restore_lab(lab, leaf, iface)


def test_measure_actuation_fidelity(linux_bgp_lab):
    """Measures the down/up actuation latency the adapter's declared fidelity must cover."""
    lab = linux_bgp_lab
    leaf, iface = _leaf_uplink(lab)
    _wait_bgp(lab)
    container_id = (leaf.executor.model_extra or {})["container_id"]
    link = ClabLink(container_id, iface.name)
    link.prepare()
    samples: list[float] = []
    try:
        for _ in range(FIDELITY_CYCLES):
            for act, want in ((link.inject, "down"), (link.restore, "up")):
                rec = act()
                samples.append((rec.completed_ns - rec.started_ns) / 1e9)
                _wait_operstate(lab, leaf, iface, want)
        # Printed before the BGP wait, so a slow re-convergence never hides them.
        p95 = statistics.quantiles(samples, n=20)[18]
        print(
            f"\nclab-link actuation samples (s): {' '.join(f'{s:.3f}' for s in samples)}\n"
            f"clab-link actuation: n={len(samples)} median={statistics.median(samples):.3f}s "
            f"p95={p95:.3f}s max={max(samples):.3f}s "
            f"declared={clab_link_definition.actuation_fidelity_s}s",
            flush=True,
        )
    finally:
        _restore_lab(lab, leaf, iface)
    assert p95 <= clab_link_definition.actuation_fidelity_s


def _root_qdisc(lab, node, iface) -> str:
    r = docker_exec(lab.container(node.name), "tc", "qdisc", "show", "dev", iface.name, "root")
    return str(r.stdout).strip()


def test_measure_clab_rate_actuation_fidelity(linux_bgp_lab):
    """Measures clab-rate's cap/uncap latency against its declared fidelity, and that
    the interface is back on the kernel default qdisc afterwards."""
    from fabricgym._infrastructure.impairments.clab_rate import ClabRate, clab_rate_definition

    lab = linux_bgp_lab
    leaf, iface = _leaf_uplink(lab)
    container_id = (leaf.executor.model_extra or {})["container_id"]
    cap = ClabRate(container_id, iface.name, "1gbit")
    samples: list[float] = []
    try:
        for _ in range(FIDELITY_CYCLES):
            for act in (cap.inject, cap.restore):
                rec = act()
                samples.append((rec.completed_ns - rec.started_ns) / 1e9)
        cap.verify()
        p95 = statistics.quantiles(samples, n=20)[18]
        print(
            f"\nclab-rate actuation: n={len(samples)} median={statistics.median(samples):.3f}s "
            f"p95={p95:.3f}s max={max(samples):.3f}s "
            f"declared={clab_rate_definition.actuation_fidelity_s}s",
            flush=True,
        )
    finally:
        if " 0: " not in f" {_root_qdisc(lab, leaf, iface)} ":
            docker_exec(lab.container(leaf.name), "tc", "qdisc", "del", "dev", iface.name, "root")
    assert " 0: " in f" {_root_qdisc(lab, leaf, iface)} "
    assert p95 <= clab_rate_definition.actuation_fidelity_s
