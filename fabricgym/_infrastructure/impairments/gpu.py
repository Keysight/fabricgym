"""gpu-power-cap and gpu-clock-lock: nvidia-smi over SSH on every target host at once.

Each host schedules its own restore (a ``systemd-run`` timer) before the
change is applied, so a host restores itself if the controller dies.
"""

from __future__ import annotations

import re
import shlex
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Callable, Optional

from fabricgym._domain.impairments.registry import (
    ActionFailed,
    ActionRecord,
    ImpairmentDefinition,
    TargetResult,
)

if TYPE_CHECKING:
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.impairments.registry import ImpairmentContext
    from fabricgym._domain.impairments.spec import ImpairmentSpec

Runner = Callable[[str, str], str]
"""``(host, command) -> stdout``; raises ``RuntimeError`` on a non-zero exit."""

DEADMAN_MARGIN_S = 60.0
CLOCK_READBACK_MARGIN_MHZ = 30
"""An SM clock this far above the lock proves the lock is gone; at or below proves nothing."""
UNLOCKED = "unlocked"
POWER_AUDIT_TOLERANCE_W = 1.0
_GAUGE_TABLE = "otel_metrics_gauge"

_QUERY_POWER = (
    "nvidia-smi --query-gpu=index,power.limit,power.min_limit,power.max_limit "
    "--format=csv,noheader,nounits"
)
_QUERY_INDEX = "nvidia-smi --query-gpu=index --format=csv,noheader,nounits"
_QUERY_SM_CLOCK = "nvidia-smi --query-gpu=index,clocks.sm --format=csv,noheader,nounits"
_QUERY_PERSISTENCE = "nvidia-smi --query-gpu=index,persistence_mode --format=csv,noheader"

HOSTNAMES_FACT = "gpu.hostnames"
"""``ctx.facts`` key: impairment name -> ``{node: hostname}``, read by preflight for the audit."""


def _runner_for(
    executors: dict[str, dict[str, Any]], credential_store: "Optional[CredentialStore]"
) -> Runner:
    """SSH runner over each host's stored ExecutorConfig."""
    from fabricgym._domain.fabric.deployed import ExecutorConfig
    from fabricgym._infrastructure.fabric import executor_factory
    from fabricgym._infrastructure.workloads.executor import ExecutionError

    cache: dict[str, Any] = {}

    def run(host: str, cmd: str) -> str:
        try:
            if host not in cache:
                cache[host] = executor_factory.create_executor(
                    ExecutorConfig.model_validate(executors[host]), credential_store
                )
            return str(cache[host].execute(cmd).stdout).strip()
        except ExecutionError as exc:  # SSHExecutor raises on any non-zero exit
            raise RuntimeError(f"{host}: `{cmd}` failed: {exc}") from exc
        except executor_factory.ExecutorError as exc:
            raise RuntimeError(f"{host}: no executor ({exc})") from exc

    return run


def _unit(run_id: str, name: str) -> str:
    return "fabricgym-restore-" + re.sub(r"[^A-Za-z0-9_.-]", "-", f"{run_id}-{name}")


def _ids(gpus: list[int]) -> str:
    return ",".join(str(i) for i in sorted(gpus))


def _parallel(hosts: list[str], fn: Callable[[str], str]) -> ActionRecord:
    """Run ``fn`` per host at once; per-host results; raise if any host failed.

    The raised ``ActionFailed`` carries the record of every host, so the
    manager keeps the successful hosts' results too (docs/site/contributing/design/impairments.md#built-in-kinds).
    """
    start = time.time_ns()
    results: dict[str, TargetResult] = {}

    def one(host: str) -> None:
        t0 = time.time_ns()
        try:
            detail = fn(host)
            results[host] = TargetResult(t0, time.time_ns(), True, detail)
        except Exception as exc:  # noqa: BLE001 - collected, raised below
            results[host] = TargetResult(t0, time.time_ns(), False, str(exc))

    with ThreadPoolExecutor(max_workers=max(1, len(hosts))) as pool:
        list(pool.map(one, hosts))
    record = ActionRecord(
        start, max((r.completed_ns for r in results.values()), default=start), "", dict(results)
    )
    failed = {h: r.detail for h, r in results.items() if not r.ok}
    if failed:
        raise ActionFailed("; ".join(f"{h}: {d}" for h, d in sorted(failed.items())), record)
    return record


class _GpuImpairment:
    """Shared prior-state capture, dead-man timer and parallel fan-out.

    Subclasses provide ``_read_prior``, ``_apply_cmd``, ``_restore_cmd``,
    ``_matches_prior`` and ``_kind_spec``.
    """

    def __init__(
        self,
        hosts: list[str],
        gpus: Optional[list[int]],
        *,
        run: Runner,
        run_id: str,
        name: str,
        deadman_s: Optional[float],
        prior: Optional[dict[str, dict[int, Any]]] = None,
        executors: Optional[dict[str, dict[str, Any]]] = None,
        hostnames: Optional[dict[str, str]] = None,
        warn: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.hosts, self.gpus = list(hosts), (list(gpus) if gpus is not None else None)
        self._run = run
        self.run_id, self.name = run_id, name
        self.deadman_s = deadman_s
        self.prior: dict[str, dict[int, Any]] = dict(prior or {})
        self.executors = executors or {}
        self.hostnames = dict(hostnames or {})
        self._warn = warn or (lambda _m: None)
        self.unit = _unit(run_id, name)
        # Hosts whose dead-man timer is settled (cancelled, or seen as fired
        # and cleared), so a second restore skips the query.
        self._settled: set[str] = set()
        # Hosts this adapter applied the change to and has not yet restored; only
        # these get a read-back (not recovery, not a restore after a failed inject).
        self._injected: set[str] = set()

    def _read_prior(self, host: str) -> dict[int, Any]:
        raise NotImplementedError

    def _apply_cmd(self, host: str) -> str:
        raise NotImplementedError

    def _restore_cmd(self, host: str) -> str:
        raise NotImplementedError

    def _matches_prior(self, host: str) -> bool:
        raise NotImplementedError

    def _kind_spec(self) -> dict[str, Any]:
        raise NotImplementedError

    _what = "the change"

    def _readback(self, host: str) -> dict[int, tuple[str, str]]:
        """``{gpu: ("held" | "not_held" | "unknown", detail)}``."""
        raise NotImplementedError

    def _readback_note(self, host: str) -> str:
        """Read the injected state before restoring it (docs/site/contributing/design/impairments.md#built-in-kinds); never raises."""
        if host not in self._injected:
            return ""
        try:
            states = self._readback(host)
        except Exception as exc:  # noqa: BLE001 - evidence only; the restore goes on
            return f"; readback failed: {exc}"
        lost = {i: d for i, (state, d) in states.items() if state == "not_held"}
        if lost:
            self._warn(
                f"impairment '{self.name}' (gpu_cap_not_held) on {host}: {self._what} was not in "
                "place at restore on "
                + ", ".join(f"GPU {i} ({d})" for i, d in sorted(lost.items()))
                + "; the driver may have reset it"
            )
        return "; readback " + " ".join(f"{i}={s}" for i, (s, _d) in sorted(states.items()))

    def _gpu_list(self, host: str) -> list[int]:
        return self.gpus if self.gpus is not None else sorted(self.prior[host])

    def prepare(self) -> None:
        """Read every host's prior values, read-only, so restore_spec() is self-sufficient."""
        missing = [h for h in self.hosts if h not in self.prior]
        if not missing:
            return

        def one(host: str) -> str:
            self.prior[host] = self._read_prior(host)
            return "read"

        _parallel(missing, one)

    def inject(self) -> ActionRecord:
        def one(host: str) -> str:
            if host not in self.prior:
                self.prior[host] = self._read_prior(host)
            if self.deadman_s is not None:
                self._run(
                    host,
                    f"sudo -n systemd-run --on-active={int(self.deadman_s)}s "
                    f"--timer-property=AccuracySec=1s --remain-after-exit --unit {self.unit} "
                    f"/bin/sh -c {shlex.quote(self._restore_cmd(host))}",
                )
                self._settled.discard(host)
            self._run(host, self._apply_cmd(host))
            self._injected.add(host)
            return "applied"

        return _parallel(self.hosts, one)

    def _settle_deadman(self, host: str) -> Optional[str]:
        """Cancel the host's timer; ``deadman_fired`` if it had already run.

        Whether it ran is read from the restore *service*, not the timer: a
        fired transient timer and its service are unloaded at once (systemd
        252, measured on a rack GPU host 2026-10-12, ``RemainAfterElapse=yes``
        or not), which reads exactly like a timer never scheduled. The unit is
        made with ``--remain-after-exit``, so a service that ran stays loaded
        as ``exited`` (or ``failed``, or ``running`` mid-command) until it is
        stopped. ``""``/``dead`` is systemctl's answer for a unit that isn't
        loaded. Each loaded unit is stopped, the timer first, so a settle
        retried after a failed service stop still finds the firing.
        """
        if self.deadman_s is None or host in self._settled:
            return None
        timer = self._run(host, f"systemctl show -p SubState --value {self.unit}.timer")
        service = self._run(host, f"systemctl show -p SubState --value {self.unit}.service")
        if timer not in ("", "dead"):
            self._run(host, f"sudo -n systemctl stop {self.unit}.timer")
        if service not in ("", "dead"):
            self._run(host, f"sudo -n systemctl stop {self.unit}.service")
        self._settled.add(host)  # only once every stop succeeded, so a failed cancel is retried
        return None if service in ("", "dead") else f"deadman_fired (restore unit {service})"

    def restore(self) -> ActionRecord:
        """Put back each host's prior values first, then settle its dead-man timer.

        The prior-value command is idempotent, so it runs before anything that
        can fail on a flaky SSH link: a failed ``systemctl show``/``stop`` must
        not leave the GPUs capped until the dead-man fires. A settle failure
        still fails that host (so ``restore()`` raises and the ledger entry is
        kept); the timer it left may still fire later, which is harmless
        because it runs the same command. A failed restore skips the settle,
        leaving a pending timer in place as the backstop. ``deadman_fired`` is
        still read from the timer's SubState, which the restore doesn't touch.
        """

        def one(host: str) -> str:
            readback = self._readback_note(host)
            if host in self.prior:
                self._run(host, self._restore_cmd(host))
                self._injected.discard(host)
            try:
                note = self._settle_deadman(host)
            except Exception as exc:
                raise RuntimeError(
                    f"prior values restored, but settling the dead-man timer failed: {exc}"
                ) from exc
            return (note or "restored") + readback

        return _parallel(self.hosts, one)

    _audit_metric = ""

    def _departs(self, value: float, unit: str) -> Optional[bool]:
        """True if a sample shows the injected state gone; None for a unit we can't read."""
        raise NotImplementedError

    def audit(self, record: dict[str, Any], otel: Any) -> dict[str, Any]:
        """Scan the firing's window in the run's gauge table (docs/site/contributing/design/impairments.md#built-in-kinds)."""
        import pyarrow as pa
        import pyarrow.compute as pc

        from fabricgym._infrastructure.telemetry.otel.reader import attribute_columns

        inject, restore = record.get("inject"), record.get("restore")
        if not inject or not restore:
            return {"status": "skipped", "reason": "the firing has no complete window"}
        start, end = int(inject["completed_ns"]), int(restore["started_ns"])
        table = otel.read(_GAUGE_TABLE)
        table = table.filter(pc.equal(table["MetricName"], self._audit_metric))
        table = attribute_columns(table, ["host.name"], column="ResourceAttributes")
        table = attribute_columns(table, ["gpu"])
        table = table.append_column("t_ns", pc.cast(table["TimeUnix"], pa.int64()))
        table = table.filter(
            pc.and_(pc.greater_equal(table["t_ns"], start), pc.less_equal(table["t_ns"], end))
        )
        unit_col = "MetricUnit" if "MetricUnit" in table.column_names else None
        cols = ["host.name", "gpu", "Value", "t_ns", *([unit_col] if unit_col else [])]
        rows = table.select(cols).to_pylist()
        firing = (record.get("cycle") or {}).get("index")
        per_target: dict[str, dict[str, Any]] = {}
        for host in self.hosts:
            name = self.hostnames.get(host, host)
            mine = sorted(
                (
                    r
                    for r in rows
                    if r["host.name"] == name
                    and (self.gpus is None or (r["gpu"] is not None and int(r["gpu"]) in self.gpus))
                ),
                key=lambda r: r["t_ns"],
            )
            if not mine:
                per_target[host] = {"status": "no_telemetry"}
                continue
            try:
                expected = set(self._gpu_list(host))
            except KeyError:  # no prior captured: the GPU set is unknown, so no per-GPU check
                expected = set()
            seen = {int(r["gpu"]) for r in mine if r["gpu"] is not None}
            missing = sorted(expected - seen)
            result: dict[str, Any] = {"status": "ok"}
            for r in mine:
                unit = (r.get(unit_col) if unit_col else "") or ""
                verdict = self._departs(float(r["Value"]), unit)
                if verdict is None:
                    result = {"status": "unknown_unit", "unit": unit}
                    break
                if verdict:
                    at_s = (r["t_ns"] - start) / 1e9
                    result = {
                        "status": "departed",
                        "gpu": r["gpu"],
                        "at_s": at_s,
                        "value": float(r["Value"]),
                        "unit": unit,
                    }
                    sample = f"{float(r['Value']):g} {unit}".strip()
                    self._warn(
                        f"impairment '{self.name}' on {host} gpu {r['gpu']}: {self._what} was lost "
                        f"{at_s:.1f} s into firing {firing or 1} (first sample {sample})"
                    )
                    break
            if missing:
                result["no_telemetry_gpus"] = missing
                if result["status"] == "ok":
                    result["status"] = "partial"
            per_target[host] = result
        statuses = {t["status"] for t in per_target.values()}
        status = (
            "departed"
            if "departed" in statuses
            else "ok"
            if statuses == {"ok"}
            else "no_telemetry"
            if statuses == {"no_telemetry"}
            else "partial"
        )
        return {"status": status, "metric": self._audit_metric, "per_target": per_target}

    def verify(self) -> ActionRecord:
        def one(host: str) -> str:
            if host in self.prior and not self._matches_prior(host):
                raise RuntimeError("value does not match the prior state")
            return "baseline"

        return _parallel(self.hosts, one)

    def restore_spec(self) -> dict[str, Any]:
        return {
            "hosts": self.hosts,
            "gpus": self.gpus,
            "prior": {h: {str(i): v for i, v in p.items()} for h, p in self.prior.items()},
            "executors": self.executors,
            "run_id": self.run_id,
            "name": self.name,
            "deadman_s": self.deadman_s,
            "unit": self.unit,
            **self._kind_spec(),
        }


class PowerCap(_GpuImpairment):
    """Cap each GPU's power limit; restore puts back each GPU's prior limit."""

    def __init__(
        self, hosts: list[str], gpus: Optional[list[int]], power_limit_w: float, **kw: Any
    ) -> None:
        super().__init__(hosts, gpus, **kw)
        self.power_limit_w = float(power_limit_w)

    _what = "the power cap"
    _audit_metric = "system.gpu.power.limit"

    def _departs(self, value: float, unit: str) -> Optional[bool]:
        watts = value if unit in ("W", "") else value / 1000 if unit == "mW" else None
        if watts is None:
            return None
        return abs(watts - self.power_limit_w) > POWER_AUDIT_TOLERANCE_W

    def _readback(self, host: str) -> dict[int, tuple[str, str]]:
        rows = self._query(host)
        out = {}
        for i in self._gpu_list(host):
            limit = rows[i][0]
            held = abs(limit - self.power_limit_w) < 0.5
            out[i] = (
                "held" if held else "not_held",
                f"{limit:g} W, injected {self.power_limit_w:g} W",
            )
        return out

    def _query(self, host: str) -> dict[int, tuple[float, float, float]]:
        """``{index: (limit, min_limit, max_limit)}`` in watts."""
        rows = {}
        for line in self._run(host, _QUERY_POWER).splitlines():
            idx, limit, lo, hi = (x.strip() for x in line.split(","))
            rows[int(idx)] = (float(limit), float(lo), float(hi))
        return rows

    def _read_prior(self, host: str) -> dict[int, Any]:
        rows = self._query(host)
        wanted = self.gpus if self.gpus is not None else sorted(rows)
        missing = [i for i in wanted if i not in rows]
        if missing:
            raise RuntimeError(f"no GPU {', '.join(map(str, missing))}")
        return {i: rows[i][0] for i in wanted}

    def _apply_cmd(self, host: str) -> str:
        return f"sudo -n nvidia-smi -i {_ids(self._gpu_list(host))} -pl {self.power_limit_w:g}"

    def _restore_cmd(self, host: str) -> str:
        by_value: dict[float, list[int]] = {}
        for i, v in self.prior[host].items():
            by_value.setdefault(float(v), []).append(int(i))
        return " && ".join(
            f"sudo -n nvidia-smi -i {_ids(idx)} -pl {v:g}" for v, idx in sorted(by_value.items())
        )

    def _matches_prior(self, host: str) -> bool:
        rows = self._query(host)
        return all(
            int(i) in rows and abs(rows[int(i)][0] - float(v)) < 0.5
            for i, v in self.prior[host].items()
        )

    def _kind_spec(self) -> dict[str, Any]:
        return {"power_limit_w": self.power_limit_w}


class ClockLock(_GpuImpairment):
    """Lock SM (and optionally memory) clocks; restore resets them to unlocked."""

    def __init__(
        self,
        hosts: list[str],
        gpus: Optional[list[int]],
        sm_clock_mhz: int,
        mem_clock_mhz: Optional[int] = None,
        **kw: Any,
    ) -> None:
        super().__init__(hosts, gpus, **kw)
        self.sm_clock_mhz = int(sm_clock_mhz)
        self.mem_clock_mhz = int(mem_clock_mhz) if mem_clock_mhz is not None else None

    _what = "the clock lock"
    _audit_metric = "system.gpu.clock.sm"

    def _departs(self, value: float, unit: str) -> Optional[bool]:
        if unit not in ("MHz", ""):
            return None
        return value > self.sm_clock_mhz + CLOCK_READBACK_MARGIN_MHZ

    def _readback(self, host: str) -> dict[int, tuple[str, str]]:
        clocks = {}
        for line in self._run(host, _QUERY_SM_CLOCK).splitlines():
            idx, raw = (x.strip() for x in line.split(","))
            clocks[int(idx)] = float(raw)
        out = {}
        for i in self._gpu_list(host):
            sm = clocks[i]
            if sm > self.sm_clock_mhz + CLOCK_READBACK_MARGIN_MHZ:
                out[i] = ("not_held", f"SM clock {sm:g} MHz above the {self.sm_clock_mhz} MHz lock")
            else:
                out[i] = ("unknown", f"SM clock {sm:g} MHz")
        return out

    def _read_clock_state(self, host: str) -> dict[int, Any]:
        """Each targeted GPU's clock-lock state: always ``"unlocked"``.

        No readable lock field is known yet. ``nvidia-smi`` exposes power
        limits as query fields but has no documented "clocks are locked"
        flag, and the probe that would find one (``nvidia-smi -q -d
        CLOCK,PERFORMANCE`` before and after ``-lgc``, diffed) has not been
        run on real hardware. So a lock that predates the run is
        not detected, and restore resets clocks to unlocked rather than to
        that earlier lock. This reads only the GPU indices, so that a
        missing GPU still fails here.
        """
        present = {int(x) for x in self._run(host, _QUERY_INDEX).split()}
        wanted = self.gpus if self.gpus is not None else sorted(present)
        missing = [i for i in wanted if i not in present]
        if missing:
            raise RuntimeError(f"no GPU {', '.join(map(str, missing))}")
        return dict.fromkeys(wanted, UNLOCKED)

    def _read_prior(self, host: str) -> dict[int, Any]:
        return self._read_clock_state(host)

    def _apply_cmd(self, host: str) -> str:
        ids = _ids(self._gpu_list(host))
        cmd = f"sudo -n nvidia-smi -i {ids} -lgc {self.sm_clock_mhz},{self.sm_clock_mhz}"
        if self.mem_clock_mhz is not None:
            cmd += f" && sudo -n nvidia-smi -i {ids} -lmc {self.mem_clock_mhz},{self.mem_clock_mhz}"
        return cmd

    def _restore_cmd(self, host: str) -> str:
        ids = _ids([int(i) for i in self.prior[host]])
        cmd = f"sudo -n nvidia-smi -i {ids} -rgc"
        if self.mem_clock_mhz is not None:
            cmd += f" && sudo -n nvidia-smi -i {ids} -rmc"
        return cmd

    def _matches_prior(self, host: str) -> bool:
        """With no readable lock field, the reset command succeeding is the check."""
        self._run(host, self._restore_cmd(host))  # raises if the reset fails
        return True

    def _kind_spec(self) -> dict[str, Any]:
        return {"sm_clock_mhz": self.sm_clock_mhz, "mem_clock_mhz": self.mem_clock_mhz}


# --- definitions ---------------------------------------------------------------


def _hosts_of(spec: "ImpairmentSpec") -> list[str]:
    hosts = spec.target.get("hosts")
    return [str(h) for h in hosts] if isinstance(hosts, list) else []


def _gpus_of(spec: "ImpairmentSpec") -> Optional[list[int]]:
    gpus = spec.target.get("gpus", "all")
    return None if gpus == "all" else [int(g) for g in gpus]


def _deadman_on(spec: "ImpairmentSpec") -> bool:
    return spec.params.get("deadman", True) is not False


def _deadman_s(spec: "ImpairmentSpec") -> Optional[float]:
    if not _deadman_on(spec):
        return None
    hold = (
        spec.trigger.hold if spec.trigger and spec.trigger.hold else spec.params.get("max_hold_s")
    )
    if hold is None:  # validate() rejects this; fail loudly rather than run unbounded
        raise ValueError(f"impairment '{spec.name}': params.max_hold_s is required without a hold")
    return float(hold) + DEADMAN_MARGIN_S


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _validate_common(
    spec: "ImpairmentSpec",
    topology: "DeployedTopology",
    required: list[str],
    optional: tuple[str, ...] = (),
) -> list[str]:
    errors: list[str] = []
    hosts = _hosts_of(spec)
    if not hosts:
        errors.append("target needs hosts: [<node>...]")
    gpus = spec.target.get("gpus", "all")
    if gpus != "all" and not (
        isinstance(gpus, list)
        and gpus
        and all(isinstance(g, int) and not isinstance(g, bool) and g >= 0 for g in gpus)
    ):
        errors.append("target.gpus must be 'all' or a list of GPU indices")
    nodes = {n.name: n for n in topology.nodes}
    for h in hosts:
        node = nodes.get(h)
        if node is None:
            errors.append(f"host '{h}' is not in topology '{topology.name}'")
        elif node.executor.type != "ssh":
            errors.append(f"host '{h}' has no SSH executor")
    for key in required:
        if not _is_number(spec.params.get(key)):
            errors.append(f"params.{key} is required and must be a number")
    for key in optional:
        if key in spec.params and not _is_number(spec.params[key]):
            errors.append(f"params.{key} must be a number")
    if "deadman" in spec.params and not isinstance(spec.params["deadman"], bool):
        errors.append("params.deadman must be true or false")
    has_hold = spec.trigger is not None and spec.trigger.hold is not None
    if _deadman_on(spec) and not has_hold and not _is_number(spec.params.get("max_hold_s")):
        errors.append(
            "params.max_hold_s is required when the trigger has no hold "
            "(it bounds the dead-man restore)"
        )
    return errors


def _executors(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> dict[str, dict[str, Any]]:
    nodes = {n.name: n for n in ctx.topology.nodes}
    return {h: nodes[h].executor.model_dump() for h in _hosts_of(spec)}


GpuCheck = Callable[[Runner, str, Optional[list[int]]], list[str]]


def _preflight(spec: "ImpairmentSpec", ctx: "ImpairmentContext", check_gpus: GpuCheck) -> list[str]:
    """Read-only, every host at once: reach, sudo, systemd-run, then the kind's GPU check."""
    run = _runner_for(_executors(spec, ctx), ctx.credential_store)
    gpus = _gpus_of(spec)
    errors: list[str] = []
    found_hostnames: dict[str, str] = {}
    warnings: list[str] = []

    def one(host: str) -> None:
        try:
            run(host, "true")
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            errors.append(f"host {host}: unreachable over SSH ({exc})")
            return
        try:
            run(host, "sudo -n nvidia-smi -L")
        except Exception as exc:  # noqa: BLE001
            errors.append(
                f"host {host}: `sudo -n nvidia-smi` fails (sudo needs a password, "
                f"or nvidia-smi is missing): {exc}"
            )
            return
        try:
            found_hostnames[host] = run(host, "hostname").strip()
        except Exception as exc:  # noqa: BLE001 - the audit falls back to the deployed hostname
            warnings.append(
                f"host {host}: could not read its hostname for the telemetry audit ({exc})"
            )
        try:
            rows = [
                [x.strip() for x in line.split(",")]
                for line in run(host, _QUERY_PERSISTENCE).splitlines()
                if line.strip()
            ]
            off = sorted(
                int(i)
                for i, mode in rows
                if mode.lower() != "enabled" and (gpus is None or int(i) in gpus)
            )
            if off:
                warnings.append(
                    f"impairment '{spec.name}': persistence mode is off on {host} GPUs "
                    f"{_ids(off)}; the driver may reset the change while a GPU is idle, and the "
                    "reset checks will report it if it does. Enable it with `sudo nvidia-smi -pm 1`"
                )
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"host {host}: could not read persistence mode ({exc})")
        if _deadman_on(spec):
            # inject runs `sudo -n systemd-run`, restore `sudo -n systemctl stop`;
            # sudoers on a shared rack is often narrowed to nvidia-smi.
            for tool in ("systemd-run", "systemctl"):
                try:
                    run(host, f"sudo -n {tool} --version")
                except Exception as exc:  # noqa: BLE001
                    errors.append(
                        f"host {host}: `sudo -n {tool}` fails, so the dead-man restore "
                        f"cannot be scheduled or cancelled (set params.deadman: false to run "
                        f"without it): {exc}"
                    )
        try:
            errors.extend(f"host {host}{e}" for e in check_gpus(run, host, gpus))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"host {host}: cannot query GPUs ({exc})")

    hosts = _hosts_of(spec)
    with ThreadPoolExecutor(max_workers=max(1, len(hosts))) as pool:
        list(pool.map(one, hosts))
    ctx.facts.setdefault(HOSTNAMES_FACT, {})[spec.name] = dict(found_hostnames)
    for w in sorted(warnings):
        ctx.warn(w)
    return sorted(errors)


def _check_power(want: float) -> GpuCheck:
    def check(run: Runner, host: str, gpus: Optional[list[int]]) -> list[str]:
        rows = PowerCap([host], None, want, run=run, run_id="", name="", deadman_s=None)._query(
            host
        )
        errors = []
        for i in gpus if gpus is not None else sorted(rows):
            if i not in rows:
                errors.append(f": no GPU {i}")
            elif not rows[i][1] <= want <= rows[i][2]:
                errors.append(f" GPU {i}: {want:g} W is outside {rows[i][1]:g}-{rows[i][2]:g} W")
        return errors

    return check


def _check_clocks(sm: float, mem: Optional[float]) -> GpuCheck:
    def supported(run: Runner, host: str, i: int, domain: str) -> list[float]:
        out = run(
            host,
            f"nvidia-smi -i {i} --query-supported-clocks={domain} --format=csv,noheader,nounits",
        )
        return [float(x) for x in out.split()]

    def check(run: Runner, host: str, gpus: Optional[list[int]]) -> list[str]:
        present = {int(x) for x in run(host, _QUERY_INDEX).split()}
        errors = []
        for i in gpus if gpus is not None else sorted(present):
            if i not in present:
                errors.append(f": no GPU {i}")
                continue
            for domain, want in (("graphics", sm), ("memory", mem)):
                if want is None:
                    continue
                clocks = supported(run, host, i, domain)
                if not clocks or not min(clocks) <= want <= max(clocks):
                    span = (
                        f"{min(clocks):g}-{max(clocks):g} MHz" if clocks else "no supported clocks"
                    )
                    errors.append(f" GPU {i}: {domain} clock {want:g} MHz is outside {span}")
        return errors

    return check


def _preflight_power(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> list[str]:
    return _preflight(spec, ctx, _check_power(float(spec.params["power_limit_w"])))


def _preflight_clock(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> list[str]:
    mem = spec.params.get("mem_clock_mhz")
    return _preflight(
        spec,
        ctx,
        _check_clocks(float(spec.params["sm_clock_mhz"]), float(mem) if mem is not None else None),
    )


def _common_kwargs(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> dict[str, Any]:
    executors = _executors(spec, ctx)
    hostnames = dict(ctx.facts.get(HOSTNAMES_FACT, {}).get(spec.name, {}))
    nodes = {n.name: n for n in ctx.topology.nodes}
    for host in _hosts_of(spec):
        node = nodes.get(host)
        if host not in hostnames and node is not None and node.hostname:
            hostnames[host] = node.hostname
    return {
        "run": _runner_for(executors, ctx.credential_store),
        "run_id": ctx.run_id,
        "name": spec.name,
        "deadman_s": _deadman_s(spec),
        "executors": executors,
        "hostnames": hostnames,
        "warn": ctx.warn,
    }


def _rebuilt_kwargs(d: dict[str, Any], creds: "Optional[CredentialStore]") -> dict[str, Any]:
    return {
        "run": _runner_for(d["executors"], creds),
        "run_id": d["run_id"],
        "name": d["name"],
        "deadman_s": d["deadman_s"],
        "prior": {h: {int(i): v for i, v in p.items()} for h, p in d["prior"].items()},
        "executors": d["executors"],
    }


def _power_factory(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> PowerCap:
    return PowerCap(
        _hosts_of(spec), _gpus_of(spec), spec.params["power_limit_w"], **_common_kwargs(spec, ctx)
    )


def _power_from_spec(d: dict[str, Any], creds: "Optional[CredentialStore]" = None) -> PowerCap:
    return PowerCap(d["hosts"], d["gpus"], d["power_limit_w"], **_rebuilt_kwargs(d, creds))


def _clock_factory(spec: "ImpairmentSpec", ctx: "ImpairmentContext") -> ClockLock:
    return ClockLock(
        _hosts_of(spec),
        _gpus_of(spec),
        spec.params["sm_clock_mhz"],
        spec.params.get("mem_clock_mhz"),
        **_common_kwargs(spec, ctx),
    )


def _clock_from_spec(d: dict[str, Any], creds: "Optional[CredentialStore]" = None) -> ClockLock:
    return ClockLock(
        d["hosts"],
        d["gpus"],
        d["sm_clock_mhz"],
        d.get("mem_clock_mhz"),
        **_rebuilt_kwargs(d, creds),
    )


gpu_power_cap_definition = ImpairmentDefinition(
    vendor="fabricgym",
    name="gpu-power-cap",
    description="Cap GPU power on a set of hosts via nvidia-smi over SSH, restoring the prior limits.",
    # Twice the slowest of 20 timed repetitions on a rack GPU host, over this
    # adapter's SSH path (2026-10-12): apply or revert a cap until the query
    # reads it back, 0.93 s; the verify query alone, 0.44 s.
    actuation_fidelity_s=2.0,
    verify_timeout_s=1.0,
    validate=lambda spec, topo: _validate_common(spec, topo, ["power_limit_w"], ("max_hold_s",)),
    adapter_factory=_power_factory,
    from_restore_spec=_power_from_spec,
    preflight=_preflight_power,
)

gpu_clock_lock_definition = ImpairmentDefinition(
    vendor="fabricgym",
    name="gpu-clock-lock",
    description="Lock GPU SM (and optionally memory) clocks on a set of hosts via nvidia-smi over SSH, then reset them.",
    # Twice the slowest of 20 timed repetitions on a rack GPU host (2026-10-12):
    # `-lgc` or `-rgc` returning, 0.45 s (no field reads a lock back; see
    # docs/site/contributing/design/impairments.md#limitations); the verify query alone, 0.44 s.
    actuation_fidelity_s=1.0,
    verify_timeout_s=1.0,
    validate=lambda spec, topo: _validate_common(
        spec, topo, ["sm_clock_mhz"], ("mem_clock_mhz", "max_hold_s")
    ),
    adapter_factory=_clock_factory,
    from_restore_spec=_clock_from_spec,
    preflight=_preflight_clock,
)
