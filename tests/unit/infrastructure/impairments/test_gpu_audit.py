import pytest

from fabricgym._domain.impairments.registry import ImpairmentContext
from fabricgym._infrastructure.impairments import gpu
from fabricgym._infrastructure.impairments.gpu import ClockLock, PowerCap
from fabricgym._infrastructure.telemetry.otel.reader import read_otel_table
from fabricgym.testing import T0_NS, finished_run, write_gauge
from tests.unit.infrastructure.impairments.helpers import gpu_decl, ssh_topology

pytestmark = pytest.mark.unit
S = 10**9


class RunDirOtel:
    def __init__(self, run_dir):
        self.run_dir = run_dir

    def read(self, table):
        return read_otel_table(self.run_dir, table)


def _record(start_s=0.0, end_s=60.0, index=3):
    return {
        "inject": {"completed_ns": T0_NS + int(start_s * S)},
        "restore": {"started_ns": T0_NS + int(end_s * S)},
        "cycle": {"index": index, "period_s": 120.0},
    }


def _cap(warnings):
    return PowerCap(
        ["gpu01"],
        [0],
        300,
        run=lambda *_: "",
        run_id="r",
        name="cap",
        deadman_s=None,
        hostnames={"gpu01": "gpu-a"},
        warn=warnings.append,
    )


def _gauge(tmp_path, points, *, metric="system.gpu.power.limit", host="gpu-a"):
    run = finished_run(tmp_path, "r")
    write_gauge(
        run,
        {metric: [(T0_NS + int(t * S), v, {"gpu": "0"}) for t, v in points]},
        resource={"host.name": host},
    )
    return RunDirOtel(run)


def test_cap_held_throughout_is_ok(tmp_path):
    warnings: list[str] = []
    out = _cap(warnings).audit(_record(), _gauge(tmp_path, [(1, 300.0), (30, 300.0), (59, 300.0)]))
    assert out["status"] == "ok" and warnings == []


def test_departure_reports_the_time_into_the_firing(tmp_path):
    warnings: list[str] = []
    otel = _gauge(tmp_path, [(1, 300.0), (41.2, 400.0), (50, 400.0)])
    out = _cap(warnings).audit(_record(), otel)
    assert out["status"] == "departed"
    assert out["per_target"]["gpu01"]["at_s"] == pytest.approx(41.2)
    [w] = warnings
    assert "lost 41.2 s into firing 3" in w and "400" in w


def test_samples_outside_the_window_are_ignored(tmp_path):
    warnings: list[str] = []
    otel = _gauge(tmp_path, [(-5, 400.0), (10, 300.0), (65, 400.0)])
    assert _cap(warnings).audit(_record(), otel)["status"] == "ok"


def test_unmatched_host_is_no_telemetry_not_ok(tmp_path):
    warnings: list[str] = []
    out = _cap(warnings).audit(_record(), _gauge(tmp_path, [(10, 300.0)], host="someone-else"))
    assert out["status"] == "no_telemetry"
    assert out["per_target"]["gpu01"]["status"] == "no_telemetry"


def test_clock_audit_flags_only_above_the_lock(tmp_path):
    warnings: list[str] = []
    lock = ClockLock(
        ["gpu01"],
        [0],
        1000,
        run=lambda *_: "",
        run_id="r",
        name="lk",
        deadman_s=None,
        hostnames={"gpu01": "gpu-a"},
        warn=warnings.append,
    )
    otel = _gauge(tmp_path, [(5, 600.0), (20, 1000.0)], metric="system.gpu.clock.sm")
    assert lock.audit(_record(), otel)["status"] == "ok"


def test_unknown_unit_is_recorded_not_guessed(tmp_path, monkeypatch):
    warnings: list[str] = []
    cap = _cap(warnings)
    monkeypatch.setattr(PowerCap, "_departs", lambda self, v, unit: None)
    out = cap.audit(_record(), _gauge(tmp_path, [(10, 300.0)]))
    assert out["per_target"]["gpu01"]["status"] == "unknown_unit"


def test_audit_block_is_plain_json(tmp_path):
    import json

    out = _cap([]).audit(_record(), _gauge(tmp_path, [(1, 300.0), (41.2, 400.0)]))
    assert type(out["per_target"]["gpu01"]["gpu"]) is str
    json.dumps(out)


def test_incomplete_window_is_skipped():
    assert _cap([]).audit({"inject": None, "restore": None}, None)["status"] == "skipped"


@pytest.mark.parametrize(
    "unit,value,expected",
    [
        ("W", 300.0, False),
        ("W", 400.0, True),
        ("mW", 300_000.0, False),
        ("", 300.0, False),
        ("kW", 0.3, None),
    ],
)
def test_power_departs_by_unit(unit, value, expected):
    assert _cap([])._departs(value, unit) is expected


def test_deployed_hostname_fills_hosts_preflight_did_not_read():
    topo = ssh_topology()
    nodes = [
        n.model_copy(update={"hostname": "gpu-b" if n.name == "h2" else None}) for n in topo.nodes
    ]
    topo = topo.model_copy(update={"nodes": nodes})
    facts: dict = {gpu.HOSTNAMES_FACT: {"cap": {"h1": "gpu-a"}}}
    ctx = ImpairmentContext(topology=topo, run_id="r1", facts=facts)
    kwargs = gpu._common_kwargs(
        gpu_decl({"power_limit_w": 300}, hold=60, target={"hosts": ["h1", "h2"]}), ctx
    )
    assert kwargs["hostnames"] == {"h1": "gpu-a", "h2": "gpu-b"}
    assert facts[gpu.HOSTNAMES_FACT]["cap"] == {"h1": "gpu-a"}  # the shared facts stay untouched


def _cap_gpus(gpus, prior=None):
    return PowerCap(
        ["gpu01"],
        gpus,
        300,
        run=lambda *_: "",
        run_id="r",
        name="cap",
        deadman_s=None,
        prior=prior,
        hostnames={"gpu01": "gpu-a"},
    )


def test_targeted_gpu_without_samples_makes_the_host_partial(tmp_path):
    out = _cap_gpus([0, 1]).audit(_record(), _gauge(tmp_path, [(10, 300.0), (20, 300.0)]))
    assert out["per_target"]["gpu01"]["status"] == "partial"
    assert out["per_target"]["gpu01"]["no_telemetry_gpus"] == [1]
    assert out["status"] == "partial"


def test_all_gpus_target_uses_the_captured_prior(tmp_path):
    cap = _cap_gpus(None, prior={"gpu01": {0: 350.0, 1: 350.0}})
    out = cap.audit(_record(), _gauge(tmp_path, [(10, 300.0)]))
    assert out["per_target"]["gpu01"]["no_telemetry_gpus"] == [1]
    assert out["status"] == "partial"


def test_all_gpus_target_without_prior_skips_the_per_gpu_check(tmp_path):
    out = _cap_gpus(None).audit(_record(), _gauge(tmp_path, [(10, 300.0)]))
    assert out["status"] == "ok" and "no_telemetry_gpus" not in out["per_target"]["gpu01"]
