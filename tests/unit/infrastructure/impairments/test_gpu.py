import pytest

from fabricgym._domain.impairments.registry import ActionFailed, ImpairmentContext
from fabricgym._infrastructure.impairments.gpu import (
    DEADMAN_MARGIN_S,
    ClockLock,
    PowerCap,
    gpu_clock_lock_definition,
    gpu_power_cap_definition,
)
from tests.unit.infrastructure.impairments.helpers import gpu_decl, ssh_topology

pytestmark = pytest.mark.unit


def _ctx() -> ImpairmentContext:
    return ImpairmentContext(topology=ssh_topology(), credential_store=None, run_id="r1")


class FakeHosts:
    """Hosts with GPUs 0-1 at 400 W (range 100-450 W), graphics clocks 210-1980 MHz."""

    def __init__(
        self,
        *,
        fail_on: str | None = None,
        no_systemd: set[str] = frozenset(),  # type: ignore[assignment]
        sudo_prompts: set[str] = frozenset(),  # type: ignore[assignment]
        sudo_nvidia_only: set[str] = frozenset(),  # type: ignore[assignment]
        persistence_off: dict[str, set[int]] | None = None,
        hostnames: dict[str, str] | None = None,
    ):
        self.limit = {h: {0: 400.0, 1: 400.0} for h in ("h1", "h2")}
        self.locked: dict[str, dict[int, int | None]] = {
            h: {0: None, 1: None} for h in ("h1", "h2")
        }
        # (host, unit) -> SubState of each loaded unit, as systemd 252 does it
        # (measured on a rack GPU host 2026-10-12): systemd-run loads a "waiting"
        # timer; when it fires, a unit made with --remain-after-exit leaves the
        # timer "running" and the service "exited" until each is stopped, and
        # one made without it is unloaded, timer and service both. See fire().
        self.timers: dict[tuple[str, str], str] = {}
        self.services: dict[tuple[str, str], str] = {}
        self.remain: set[tuple[str, str]] = set()
        self.sudo_nvidia_only = sudo_nvidia_only
        self.persistence_off = persistence_off or {}
        self.hostnames = hostnames or {}
        self.sm_clock = {h: {0: 1785, 1: 1785} for h in ("h1", "h2")}
        self.cmds: list[tuple[str, str]] = []
        self.fail_on, self.no_systemd, self.sudo_prompts = fail_on, no_systemd, sudo_prompts

    def fire(self, result: str = "exited") -> None:
        """Every pending timer fires and its service runs to ``result``."""
        for key in [k for k, v in self.timers.items() if v == "waiting"]:
            if key in self.remain:
                self.timers[key], self.services[key] = "running", result
            else:
                del self.timers[key]

    @staticmethod
    def _idxs(cmd: str) -> list[int]:
        return [int(x) for x in cmd.split("-i ")[1].split()[0].split(",")]

    def run(self, host: str, cmd: str) -> str:
        self.cmds.append((host, cmd))
        if self.fail_on and self.fail_on in cmd and host == "h2":
            raise RuntimeError(f"{host}: {cmd} failed")
        if cmd == "true":
            return ""
        if cmd == "sudo -n nvidia-smi -L":
            if host in self.sudo_prompts:
                raise RuntimeError("sudo: a password is required")
            return "\n".join(f"GPU {i}: Fake GPU (UUID: GPU-{i})" for i in self.limit[host])
        if cmd in ("sudo -n systemd-run --version", "sudo -n systemctl --version"):
            tool = cmd.split()[2]
            if host in self.sudo_nvidia_only:
                raise RuntimeError(
                    f"Sorry, user fg is not allowed to execute '/usr/bin/{tool} --version' as root"
                )
            if host in self.no_systemd:
                raise RuntimeError(f"sudo: {tool}: command not found")
            return "systemd 255 (255.4-1)"
        if cmd.startswith(
            "nvidia-smi --query-gpu=index,power.limit,power.min_limit,power.max_limit"
        ):
            return "\n".join(f"{i}, {v}, 100.00, 450.00" for i, v in self.limit[host].items())
        if cmd.startswith("nvidia-smi --query-gpu=index "):
            return "\n".join(str(i) for i in self.limit[host])
        if cmd.startswith("nvidia-smi -i") and "--query-supported-clocks=graphics" in cmd:
            return "1980\n1500\n1000\n210"
        if cmd.startswith("nvidia-smi -i") and "--query-supported-clocks=memory" in cmd:
            return "2619\n1593"
        if cmd.startswith("sudo -n systemd-run"):
            unit = cmd.split("--unit ")[1].split()[0]
            self.timers[(host, unit)] = "waiting"
            if " --remain-after-exit " in cmd:
                self.remain.add((host, unit))
            return ""
        if cmd.startswith("systemctl show -p SubState --value"):
            unit, _, kind = cmd.split()[-1].rpartition(".")
            units = self.timers if kind == "timer" else self.services
            return units.get((host, unit), "dead")  # systemctl's default when not loaded
        if cmd.startswith("sudo -n systemctl stop"):
            unit, _, kind = cmd.split()[4].rpartition(".")
            (self.timers if kind == "timer" else self.services).pop((host, unit), None)
            return ""
        if cmd.startswith("sudo -n nvidia-smi -i"):
            for part in cmd.split(" && "):
                idxs = self._idxs(part)
                for i in idxs:
                    if "-pl " in part:
                        self.limit[host][i] = float(part.split("-pl ")[1])
                    elif "-lgc " in part:
                        self.locked[host][i] = int(part.split("-lgc ")[1].split(",")[0])
                    elif part.endswith("-rgc"):
                        self.locked[host][i] = None
                    elif "-lmc " in part or part.endswith("-rmc"):
                        pass
                    else:
                        raise AssertionError(f"unexpected nvidia-smi command: {part}")
            return ""
        if cmd == "hostname":
            return self.hostnames.get(host, f"{host}-os")
        if cmd.startswith("nvidia-smi --query-gpu=index,persistence_mode"):
            off = self.persistence_off.get(host, set())
            return "\n".join(
                f"{i}, {'Disabled' if i in off else 'Enabled'}" for i in self.limit[host]
            )
        if cmd.startswith("nvidia-smi --query-gpu=index,clocks.sm"):
            return "\n".join(
                f"{i}, {min(self.sm_clock[host][i], lock) if (lock := self.locked[host][i]) else self.sm_clock[host][i]}"
                for i in self.limit[host]
            )
        raise AssertionError(f"unexpected command: {cmd}")


def _cap(hosts: FakeHosts, deadman_s: float | None = 180.0) -> PowerCap:
    return PowerCap(
        ["h1", "h2"], None, 300, run=hosts.run, run_id="r1", name="cap", deadman_s=deadman_s
    )


def test_inject_caps_all_hosts_and_records_each():
    hosts = FakeHosts()
    rec = _cap(hosts).inject()
    assert hosts.limit == {"h1": {0: 300.0, 1: 300.0}, "h2": {0: 300.0, 1: 300.0}}
    assert set(rec.per_target) == {"h1", "h2"} and all(t.ok for t in rec.per_target.values())
    assert rec.completed_ns >= max(t.completed_ns for t in rec.per_target.values())


def test_deadman_scheduled_before_cap_and_cancelled_on_restore():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.inject()
    order = [c for h, c in hosts.cmds if h == "h1"]
    assert order.index(next(c for c in order if c.startswith("sudo -n systemd-run"))) < order.index(
        next(c for c in order if "-pl 300" in c)
    )
    assert "--on-active=180s" in next(c for c in order if c.startswith("sudo -n systemd-run"))
    cap.restore()
    cap.verify()
    assert hosts.limit["h1"] == {0: 400.0, 1: 400.0}
    assert not hosts.timers


def test_restore_records_deadman_fired():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.inject()
    hosts.fire()
    rec = cap.restore()
    assert "deadman_fired" in rec.per_target["h1"].detail
    assert not hosts.timers and not hosts.services  # cleared, not left loaded on a shared host


def test_partial_restore_failure_keeps_the_other_hosts_deadman_note():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.inject()
    hosts.fire()
    hosts.fail_on = "-pl 400"
    with pytest.raises(ActionFailed, match="h2") as err:
        cap.restore()
    per_target = err.value.record.per_target
    assert per_target["h1"].ok and "deadman_fired" in per_target["h1"].detail
    assert not per_target["h2"].ok


def test_rebuilt_adapter_reports_fired_deadman_and_still_restores():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.prepare()
    spec = cap.restore_spec()
    cap.inject()  # then the controller dies, and the hosts' timers fire
    hosts.fire()
    hosts.limit["h1"][0] = 350.0  # partly restored, to prove recover still restores
    again = gpu_power_cap_definition.from_restore_spec(spec, None)
    again._run = hosts.run  # type: ignore[attr-defined]
    rec = again.restore()
    assert all("deadman_fired" in t.detail for t in rec.per_target.values())
    again.verify()
    assert hosts.limit == {"h1": {0: 400.0, 1: 400.0}, "h2": {0: 400.0, 1: 400.0}}
    assert not hosts.timers and not hosts.services


def test_rebuilt_adapter_with_no_timer_reports_nothing():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.prepare()  # killed after the ledger write, before inject scheduled anything
    again = gpu_power_cap_definition.from_restore_spec(cap.restore_spec(), None)
    again._run = hosts.run  # type: ignore[attr-defined]
    rec = again.restore()
    assert not any("deadman_fired" in t.detail for t in rec.per_target.values())


def test_failed_cancel_is_retried():
    hosts = FakeHosts(fail_on="systemctl stop")
    cap = _cap(hosts)
    cap.inject()
    with pytest.raises(RuntimeError, match="h2"):
        cap.restore()
    hosts.fail_on = None
    cap.restore()
    assert not hosts.timers


@pytest.mark.parametrize("flaky", ["systemctl stop", "systemctl show"])
def test_settle_failure_still_restores_the_prior_values(flaky):
    # One SSH flake while settling the timer must not leave the GPUs capped
    # until the dead-man fires; restore() still raises so the entry is kept.
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.inject()
    hosts.fail_on = flaky
    with pytest.raises(RuntimeError, match="h2: prior values restored, but settling") as err:
        cap.restore()
    assert "h1" not in str(err.value)
    assert hosts.limit == {"h1": {0: 400.0, 1: 400.0}, "h2": {0: 400.0, 1: 400.0}}
    h2 = [c for h, c in hosts.cmds if h == "h2"]
    assert h2.index("sudo -n nvidia-smi -i 0,1 -pl 400") < max(
        i for i, c in enumerate(h2) if flaky in c
    )
    assert ("h2", "fabricgym-restore-r1-cap") in hosts.timers  # left to fire, harmlessly
    hosts.fail_on = None
    rec = cap.restore()  # the retry settles the timer it left
    assert not hosts.timers
    assert not any("deadman_fired" in t.detail for t in rec.per_target.values())


def test_failed_prior_restore_leaves_the_deadman_pending():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.inject()
    hosts.fail_on = "-pl 400"
    with pytest.raises(RuntimeError, match="h2"):
        cap.restore()
    assert hosts.timers == {("h2", "fabricgym-restore-r1-cap"): "waiting"}  # the backstop


def test_restore_after_fired_deadman_reports_it_with_restore_first():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.inject()
    hosts.fire()
    rec = cap.restore()
    assert all(
        t.detail.startswith("deadman_fired (restore unit exited); readback ")
        for t in rec.per_target.values()
    )
    h1 = [c for h, c in hosts.cmds if h == "h1"]
    assert h1.index("sudo -n nvidia-smi -i 0,1 -pl 400") < h1.index(
        "systemctl show -p SubState --value fabricgym-restore-r1-cap.service"
    )


def test_deadman_command_is_quoted_and_accurate():
    hosts = FakeHosts()
    _cap(hosts).inject()
    cmd = next(c for h, c in hosts.cmds if h == "h1" and c.startswith("sudo -n systemd-run"))
    assert "--timer-property=AccuracySec=1s" in cmd
    # without it, systemd unloads a fired transient timer and its service, so a
    # fired dead-man would read like one never scheduled
    assert " --remain-after-exit " in cmd
    assert cmd.endswith("/bin/sh -c 'sudo -n nvidia-smi -i 0,1 -pl 400'")


def test_second_restore_does_not_report_a_cancelled_timer_as_fired():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.inject()
    cap.restore()
    rec = cap.restore()
    assert not any("deadman_fired" in t.detail for t in rec.per_target.values())


def test_a_failed_deadman_command_is_still_reported_as_fired():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.inject()
    hosts.fire(result="failed")
    rec = cap.restore()
    assert all(
        t.detail.startswith("deadman_fired (restore unit failed)") for t in rec.per_target.values()
    )
    assert not hosts.timers and not hosts.services


def test_a_settle_retried_after_the_timer_stop_still_reports_the_firing():
    # The first settle stopped the timer, then the service stop flaked: the
    # retry finds only the exited service, and must still report the firing.
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.inject()
    hosts.fire()
    hosts.fail_on = "systemctl stop fabricgym-restore-r1-cap.service"
    with pytest.raises(RuntimeError, match="h2: prior values restored, but settling"):
        cap.restore()
    assert ("h2", "fabricgym-restore-r1-cap") not in hosts.timers
    assert hosts.services[("h2", "fabricgym-restore-r1-cap")] == "exited"
    hosts.fail_on = None
    rec = cap.restore()
    assert rec.per_target["h2"].detail.startswith("deadman_fired (restore unit exited)")
    assert not hosts.timers and not hosts.services


def test_partial_inject_failure_raises_naming_only_the_failed_host():
    hosts = FakeHosts(fail_on="-pl 300")
    with pytest.raises(ActionFailed) as err:
        _cap(hosts).inject()
    assert str(err.value).startswith("h2: ") and "h1" not in str(err.value)
    # Every host's result travels with the error, the successful one included (docs/site/contributing/design/impairments.md#built-in-kinds).
    per_target = err.value.record.per_target
    assert set(per_target) == {"h1", "h2"}
    assert per_target["h1"].ok and per_target["h1"].detail == "applied"
    assert not per_target["h2"].ok and "-pl 300" in per_target["h2"].detail
    assert hosts.limit["h1"] == {0: 300.0, 1: 300.0}  # h1 still applied: the manager restores both
    assert hosts.limit["h2"] == {0: 400.0, 1: 400.0}
    assert hosts.timers == {
        ("h1", "fabricgym-restore-r1-cap"): "waiting",
        ("h2", "fabricgym-restore-r1-cap"): "waiting",
    }


def test_restore_is_idempotent_and_spec_rebuilds():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.prepare()
    spec = cap.restore_spec()  # taken before inject, the way the manager does
    cap.inject()
    assert hosts.limit["h2"] == {0: 300.0, 1: 300.0}
    again = gpu_power_cap_definition.from_restore_spec(spec, None)
    again._run = hosts.run  # type: ignore[attr-defined]
    again.restore()
    again.restore()
    again.verify()
    assert hosts.limit["h2"] == {0: 400.0, 1: 400.0}
    assert not hosts.timers


def test_prepare_reads_prior_without_changing_anything():
    hosts = FakeHosts()
    cap = _cap(hosts)
    cap.prepare()
    assert cap.prior == {"h1": {0: 400.0, 1: 400.0}, "h2": {0: 400.0, 1: 400.0}}
    assert all(c.startswith("nvidia-smi --query-gpu") for _h, c in hosts.cmds)


def test_max_hold_required_without_hold():
    errs = gpu_power_cap_definition.validate(gpu_decl({"power_limit_w": 300}), ssh_topology())
    assert any("max_hold_s" in e for e in errs)
    assert (
        gpu_power_cap_definition.validate(gpu_decl({"power_limit_w": 300}, hold=60), ssh_topology())
        == []
    )
    assert (
        gpu_power_cap_definition.validate(
            gpu_decl({"power_limit_w": 300, "deadman": False}), ssh_topology()
        )
        == []
    )


def test_validate_rejects_unknown_host_and_bad_gpus():
    errs = gpu_power_cap_definition.validate(
        gpu_decl({"power_limit_w": 300}, hold=60, target={"hosts": ["nope"], "gpus": "some"}),
        ssh_topology(),
    )
    assert any("nope" in e for e in errs) and any("gpus" in e for e in errs)


@pytest.mark.parametrize(
    ("hosts", "params", "target", "needle"),
    [
        (
            FakeHosts(no_systemd={"h1"}),
            {"power_limit_w": 300},
            None,
            "systemd-run: command not found",
        ),
        (
            FakeHosts(sudo_nvidia_only={"h1"}),
            {"power_limit_w": 300},
            None,
            "not allowed to execute '/usr/bin/systemd-run",
        ),
        (
            FakeHosts(sudo_nvidia_only={"h1"}),
            {"power_limit_w": 300},
            None,
            "not allowed to execute '/usr/bin/systemctl",
        ),
        (FakeHosts(sudo_prompts={"h1"}), {"power_limit_w": 300}, None, "a password is required"),
        (FakeHosts(), {"power_limit_w": 500}, None, "outside"),
        (FakeHosts(), {"power_limit_w": 300}, {"hosts": ["h1"], "gpus": [5]}, "no GPU 5"),
    ],
)
def test_preflight_errors(hosts, params, target, needle, monkeypatch):
    from fabricgym._infrastructure.impairments import gpu

    monkeypatch.setattr(gpu, "_runner_for", lambda *_a, **_k: hosts.run)
    errs = gpu_power_cap_definition.preflight(gpu_decl(params, hold=60, target=target), _ctx())  # type: ignore[misc]
    assert any(needle in e for e in errs), errs


def test_preflight_unreachable_host(monkeypatch):
    from fabricgym._infrastructure.impairments import gpu

    hosts = FakeHosts(fail_on="true")  # h2's reach probe fails; h1 is fine
    monkeypatch.setattr(gpu, "_runner_for", lambda *_a, **_k: hosts.run)
    decl = gpu_decl({"power_limit_w": 300}, hold=60, target={"hosts": ["h1", "h2"]})
    errs = gpu_power_cap_definition.preflight(decl, _ctx())  # type: ignore[misc]
    assert len(errs) == 1 and errs[0].startswith("host h2: unreachable over SSH"), errs


def test_preflight_is_read_only_and_clean(monkeypatch):
    from fabricgym._infrastructure.impairments import gpu

    hosts = FakeHosts()
    monkeypatch.setattr(gpu, "_runner_for", lambda *_a, **_k: hosts.run)
    decl = gpu_decl({"power_limit_w": 300}, hold=60, target={"hosts": ["h1", "h2"]})
    assert gpu_power_cap_definition.preflight(decl, _ctx()) == []  # type: ignore[misc]
    assert hosts.limit["h1"] == {0: 400.0, 1: 400.0} and not hosts.timers


def test_preflight_skips_systemd_when_deadman_off(monkeypatch):
    from fabricgym._infrastructure.impairments import gpu

    hosts = FakeHosts(no_systemd={"h1"})
    monkeypatch.setattr(gpu, "_runner_for", lambda *_a, **_k: hosts.run)
    assert (
        gpu_power_cap_definition.preflight(
            gpu_decl({"power_limit_w": 300, "deadman": False}, hold=60), _ctx()
        )
        == []
    )  # type: ignore[misc]


def test_deadman_window_uses_max_hold_without_hold():
    hosts = FakeHosts()
    PowerCap(
        ["h1"], None, 300, run=hosts.run, run_id="r", name="c", deadman_s=900 + DEADMAN_MARGIN_S
    ).inject()
    assert any("--on-active=960s" in c for _h, c in hosts.cmds)


def test_factory_deadman_from_hold_and_max_hold():
    from fabricgym._infrastructure.impairments import gpu

    assert gpu._deadman_s(gpu_decl({"power_limit_w": 300}, hold=60)) == 60 + DEADMAN_MARGIN_S
    assert (
        gpu._deadman_s(gpu_decl({"power_limit_w": 300, "max_hold_s": 900}))
        == 900 + DEADMAN_MARGIN_S
    )
    assert gpu._deadman_s(gpu_decl({"power_limit_w": 300, "deadman": False}, hold=60)) is None


# --- runner -------------------------------------------------------------------


def test_runner_reraises_execution_error_with_host(monkeypatch):
    from fabricgym._infrastructure.fabric import executor_factory
    from fabricgym._infrastructure.impairments import gpu
    from fabricgym._infrastructure.workloads.executor import ExecutionError

    class Boom:
        def execute(self, command, timeout=30):
            raise ExecutionError(
                "SSH command failed on h1 (rc=6): nvidia-smi: insufficient permissions"
            )

    monkeypatch.setattr(executor_factory, "create_executor", lambda *_a, **_k: Boom())
    run = gpu._runner_for({"h1": {"type": "ssh", "host": "h1", "interface": "eth1"}}, None)
    with pytest.raises(RuntimeError, match=r"^h1: .*insufficient permissions"):
        run("h1", "nvidia-smi -L")


# --- clock lock ---------------------------------------------------------------


def _lock(hosts: FakeHosts, mem: int | None = None) -> ClockLock:
    return ClockLock(
        ["h1", "h2"], [0], 1000, mem, run=hosts.run, run_id="r1", name="lock", deadman_s=180.0
    )


def test_clock_inject_and_restore_commands():
    hosts = FakeHosts()
    lock = _lock(hosts, mem=1593)
    rec = lock.inject()
    assert set(rec.per_target) == {"h1", "h2"}
    h1 = [c for h, c in hosts.cmds if h == "h1"]
    assert "sudo -n nvidia-smi -i 0 -lgc 1000,1000 && sudo -n nvidia-smi -i 0 -lmc 1593,1593" in h1
    deadman = next(c for c in h1 if c.startswith("sudo -n systemd-run"))
    assert "-rgc" in deadman and "-rmc" in deadman
    assert hosts.locked["h1"] == {0: 1000, 1: None}
    lock.restore()
    lock.verify()
    h1 = [c for h, c in hosts.cmds if h == "h1"]
    assert "sudo -n nvidia-smi -i 0 -rgc && sudo -n nvidia-smi -i 0 -rmc" in h1
    assert hosts.locked["h1"] == {0: None, 1: None}
    assert not hosts.timers


def test_clock_prior_is_unlocked_for_every_gpu():
    hosts = FakeHosts()
    lock = ClockLock(["h1"], None, 1000, run=hosts.run, run_id="r1", name="lock", deadman_s=None)
    lock.prepare()
    assert lock.prior == {"h1": {0: "unlocked", 1: "unlocked"}}


@pytest.mark.parametrize(
    ("params", "target", "needle"),
    [
        ({"sm_clock_mhz": 2500}, None, "outside"),
        ({"sm_clock_mhz": 1000, "mem_clock_mhz": 9000}, None, "outside"),
        ({"sm_clock_mhz": 1000}, {"hosts": ["h1"], "gpus": [5]}, "no GPU 5"),
    ],
)
def test_clock_preflight_errors(params, target, needle, monkeypatch):
    from fabricgym._infrastructure.impairments import gpu

    hosts = FakeHosts()
    monkeypatch.setattr(gpu, "_runner_for", lambda *_a, **_k: hosts.run)
    errs = gpu_clock_lock_definition.preflight(  # type: ignore[misc]
        gpu_decl(params, hold=60, kind="gpu-clock-lock", target=target), _ctx()
    )
    assert any(needle in e for e in errs), errs


def test_clock_preflight_clean_and_sudo(monkeypatch):
    from fabricgym._infrastructure.impairments import gpu

    hosts = FakeHosts(sudo_prompts={"h1"})
    monkeypatch.setattr(gpu, "_runner_for", lambda *_a, **_k: hosts.run)
    decl = gpu_decl(
        {"sm_clock_mhz": 1000}, hold=60, kind="gpu-clock-lock", target={"hosts": ["h1", "h2"]}
    )
    errs = gpu_clock_lock_definition.preflight(decl, _ctx())  # type: ignore[misc]
    assert len(errs) == 1 and "h1" in errs[0] and "a password is required" in errs[0], errs


def test_clock_validate_requires_sm_clock():
    errs = gpu_clock_lock_definition.validate(
        gpu_decl({}, hold=60, kind="gpu-clock-lock"), ssh_topology()
    )
    assert any("sm_clock_mhz" in e for e in errs)
    assert (
        gpu_clock_lock_definition.validate(
            gpu_decl({"sm_clock_mhz": 1000}, hold=60, kind="gpu-clock-lock"), ssh_topology()
        )
        == []
    )


def test_clock_spec_rebuilds_and_restores():
    hosts = FakeHosts()
    lock = _lock(hosts)
    lock.prepare()
    spec = lock.restore_spec()
    lock.inject()
    assert hosts.locked["h2"][0] == 1000
    again = gpu_clock_lock_definition.from_restore_spec(spec, None)
    again._run = hosts.run  # type: ignore[attr-defined]
    again.restore()
    again.verify()
    assert hosts.locked["h2"] == {0: None, 1: None}
    assert not hosts.timers


def _ctx_capturing():
    warnings: list[str] = []
    ctx = ImpairmentContext(
        topology=ssh_topology(), credential_store=None, run_id="r1", warn=warnings.append
    )
    return ctx, warnings


def test_preflight_warns_when_persistence_is_off(monkeypatch):
    from fabricgym._infrastructure.impairments import gpu

    hosts = FakeHosts(persistence_off={"h1": {1}})
    monkeypatch.setattr(gpu, "_runner_for", lambda *_a, **_k: hosts.run)
    ctx, warnings = _ctx_capturing()
    errs = gpu_power_cap_definition.preflight(gpu_decl({"power_limit_w": 300}, hold=60), ctx)  # type: ignore[misc]
    assert errs == []  # a warning, never an error
    [w] = warnings
    assert "persistence mode is off on h1 GPUs 1" in w and "sudo nvidia-smi -pm 1" in w


def test_preflight_records_hostnames_for_the_audit(monkeypatch):
    from fabricgym._infrastructure.impairments import gpu

    hosts = FakeHosts(hostnames={"h1": "gpu-a", "h2": "gpu-b"})
    monkeypatch.setattr(gpu, "_runner_for", lambda *_a, **_k: hosts.run)
    ctx, _ = _ctx_capturing()
    decl = gpu_decl({"power_limit_w": 300}, hold=60, target={"hosts": ["h1", "h2"]})
    gpu_power_cap_definition.preflight(decl, ctx)  # type: ignore[misc]
    assert ctx.facts[gpu.HOSTNAMES_FACT]["cap"] == {"h1": "gpu-a", "h2": "gpu-b"}
    adapter = gpu_power_cap_definition.adapter_factory(decl, ctx)
    assert adapter.hostnames == {"h1": "gpu-a", "h2": "gpu-b"}


def test_preflight_stays_read_only(monkeypatch):
    from fabricgym._infrastructure.impairments import gpu

    hosts = FakeHosts(persistence_off={"h1": {0, 1}})
    monkeypatch.setattr(gpu, "_runner_for", lambda *_a, **_k: hosts.run)
    gpu_power_cap_definition.preflight(
        gpu_decl({"power_limit_w": 300}, hold=60), _ctx_capturing()[0]
    )  # type: ignore[misc]
    assert not any(c.startswith("sudo -n nvidia-smi -i") or "-pm" in c for _h, c in hosts.cmds)


# --- read-back before restore -------------------------------------------------


def _cap_warned(hosts: FakeHosts):
    warnings: list[str] = []
    cap = PowerCap(
        ["h1"],
        None,
        300,
        run=hosts.run,
        run_id="r1",
        name="cap",
        deadman_s=None,
        warn=warnings.append,
    )
    return cap, warnings


def test_readback_held_cap_is_quiet():
    hosts = FakeHosts()
    cap, warnings = _cap_warned(hosts)
    cap.inject()
    rec = cap.restore()
    assert "readback 0=held 1=held" in rec.per_target["h1"].detail and warnings == []


def test_readback_reset_cap_warns_with_values():
    hosts = FakeHosts()
    cap, warnings = _cap_warned(hosts)
    cap.inject()
    hosts.limit["h1"][1] = 400.0  # the driver reset GPU 1 during the hold
    rec = cap.restore()
    assert "1=not_held" in rec.per_target["h1"].detail
    [w] = warnings
    assert "h1" in w and "GPU 1 (400 W, injected 300 W)" in w
    assert hosts.limit["h1"] == {0: 400.0, 1: 400.0}  # restored anyway


def test_readback_failure_still_restores():
    hosts = FakeHosts(fail_on="--query-gpu=index,power.limit")
    cap = PowerCap(
        ["h2"],
        None,
        300,
        run=hosts.run,
        run_id="r1",
        name="cap",
        deadman_s=None,
        prior={"h2": {0: 400.0, 1: 400.0}},
    )
    cap._injected.add("h2")
    rec = cap.restore()
    assert "readback failed" in rec.per_target["h2"].detail
    assert hosts.limit["h2"] == {0: 400.0, 1: 400.0}


def test_no_readback_for_hosts_never_injected():
    hosts = FakeHosts()
    cap, warnings = _cap_warned(hosts)
    cap.prepare()
    rec = cap.restore()  # e.g. recovery or a restore after a failed inject
    assert "readback" not in rec.per_target["h1"].detail


def test_clock_readback_is_one_sided():
    hosts = FakeHosts()
    warnings: list[str] = []
    lock = ClockLock(
        ["h1"],
        None,
        1000,
        run=hosts.run,
        run_id="r1",
        name="lk",
        deadman_s=None,
        warn=warnings.append,
    )
    lock.inject()
    hosts.sm_clock["h1"][0] = 500  # idle: below the lock, proves nothing
    hosts.locked["h1"][1] = None  # lock lost on GPU 1, clock back at 1785
    rec = lock.restore()
    assert (
        "0=unknown" in rec.per_target["h1"].detail and "1=not_held" in rec.per_target["h1"].detail
    )
    [w] = warnings
    assert "GPU 1 (SM clock 1785 MHz above the 1000 MHz lock)" in w
