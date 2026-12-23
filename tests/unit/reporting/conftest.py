"""Shared fixtures for visualization tests."""

import copy
import json
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd
import pytest


@pytest.fixture(autouse=True)
def _close_figures():
    """Close all matplotlib figures after each test to prevent memory leaks."""
    yield
    plt.close("all")


@pytest.fixture
def sample_manifest():
    """A stored sweep run's manifest: three message sizes, JCT + FCT samples.

    Shared by the `check()` and `generate()` fixtures below so both exercise
    the same manifest shape a real stored run has.
    """
    return {
        "schema_version": "0.4.0",
        "id": 1,
        "run_id": "2026-02-10T10-30-45",
        "run_name": "trial-a",
        "topology": {
            "name": "clos-8h",
            "type": "containerlab",
            "measured_bandwidth_gbps": 100.0,
        },
        "workload": {"repetitions": 5},
        "metrics": {
            "type": "sweep",
            "sweep_results": [
                {
                    "message_size_mb": 256,
                    "repetitions": 5,
                    "jct_mean": 1.094,
                    "jct_samples": [1.05, 1.08, 1.094, 1.10, 1.146],
                    "effective_bandwidth_gbps": 45.5,
                    "bandwidth_utilization_pct": 45.5,
                },
                {
                    "message_size_mb": 1024,
                    "repetitions": 5,
                    "jct_mean": 3.5,
                    "jct_samples": [3.40, 3.45, 3.50, 3.55, 3.60],
                    "effective_bandwidth_gbps": 72.0,
                    "bandwidth_utilization_pct": 72.0,
                },
                {
                    "message_size_mb": 4096,
                    "repetitions": 5,
                    "jct_mean": 12.5,
                    "jct_samples": [12.0, 12.3, 12.5, 12.7, 13.0],
                    "effective_bandwidth_gbps": 95.5,
                    "bandwidth_utilization_pct": 95.5,
                },
            ],
            "fct_samples": [12.0, 12.3, 12.5, 12.8, 13.1],
        },
    }


def _topology_artifact(tiers: int) -> dict:
    """A topology artifact with ``tiers`` distinct switch tiers.

    ``RunDataLoader.is_single_tier`` reads the distinct ``tier`` values of
    every non-host node, so one leaf tier gives ``True`` and a leaf plus a
    spine gives ``False``.
    """
    nodes: list[dict] = [
        {"name": "host1", "role": "host"},
        {"name": "host2", "role": "host"},
        {"name": "leaf1", "role": "leaf", "tier": 1},
    ]
    if tiers > 1:
        nodes.append({"name": "spine1", "role": "spine", "tier": 2})
    return {"nodes": nodes, "links": []}


def _quiet_watermark_timeseries() -> pd.DataFrame:
    """Queue-watermark telemetry whose peak stays under the noise floor.

    ``prepare.BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES`` is 4096, so these rows
    make ``prepare_buffer_occupancy`` (and therefore the
    ``fabricgym.queue_watermarks`` source) return ``None`` while
    ``queue_watermark_peak`` still reports 1024 — the congestion-free
    finding, not missing data.
    """
    return pd.DataFrame(
        {
            "metric": ["fabricgym_queue_shared_watermark_bytes"] * 3,
            "timestamp": [1000, 2000, 3000],
            "value": [512.0, 1024.0, 256.0],
            "node": ["leaf1", "leaf1", "leaf1"],
            "interface": ["Ethernet0"] * 3,
            "queue": ["3", "3", "3"],
        }
    )


def _interface_rows() -> list[dict]:
    """Egress octets on a leaf uplink port: two deltas, so a rate series exists.

    10 Gb/s at each of the two later samples, which is what the
    ``fabricgym.interface_rates`` source reports for them.
    """
    return [
        {
            "metric": "fabricgym_iface_out_octets",
            "timestamp": timestamp,
            "value": octets,
            "node": "leaf1",
            "interface": "Ethernet1",
            "queue": "",
            "qdisc": "",
        }
        for timestamp, octets in ((1000, 0.0), (2000, 1.25e9), (3000, 2.5e9))
    ]


def _ingress_rows() -> list[dict]:
    """Ingress octets on a host-facing leaf port, 10 Gb/s at the two later
    samples: an ingress rate series whatever the topology, single-tier
    included, where no uplink exists to carry one."""
    return [
        dict(row, metric="fabricgym_iface_in_octets", interface="Ethernet0")
        for row in _interface_rows()
    ]


def _pfc_rows(pause_frames: dict[str, float]) -> list[dict]:
    """One PFC pause counter per node, as ``fabricgym.pfc_totals`` reads them."""
    return [
        {
            "metric": "fabricgym_pfc_in_priority_pkts",
            "timestamp": 1000,
            "value": frames,
            "node": node,
            "interface": "Ethernet1",
            "queue": "3",
            "qdisc": "3",
        }
        for node, frames in pause_frames.items()
    ]


def interface_telemetry(pause_frames: dict[str, float] | None = None) -> pd.DataFrame:
    """Interface-rate telemetry, plus PFC pause counters when given.

    What every fixture run carries unless a test says otherwise, so the
    fixture reports' headline chart (``fabricgym.interface_rates``) has
    something to draw. ``pause_frames`` decides the fixture criterion over
    ``fabricgym.pfc_totals``: absent, nothing measured pauses; all zero, a
    measured clean run; any non-zero, a failing one.
    """
    return pd.DataFrame(_interface_rows() + _ingress_rows() + _pfc_rows(pause_frames or {}))


_INTERFACE_ONLY = object()
"""``write_run``'s default: interface-rate telemetry and nothing else."""


def _fabric_telemetry() -> pd.DataFrame:
    """Switch-side telemetry every fabric-health and buffer chart can read.

    One frame carrying all three: egress octets on a leaf uplink port (two
    deltas, so a rate series exists), all three per-queue buffer counters *above*
    ``prepare.BUFFER_OCCUPANCY_NOISE_FLOOR_BYTES`` so the watermark
    source yields rows rather than the congestion-free finding, and PFC
    pause counters on two tiers so the by-tier bar chart has both.
    """
    rows: list[dict] = _interface_rows()
    for metric, scale in (
        ("fabricgym_queue_shared_watermark_bytes", 1.0),
        ("fabricgym_queue_watermark_bytes", 1.5),
        ("fabricgym_queue_current_occupancy_bytes", 0.75),
    ):
        for timestamp, watermark in ((1000, 8192.0), (2000, 16384.0), (3000, 4096.0)):
            rows.append(
                {
                    "metric": metric,
                    "timestamp": timestamp,
                    "value": watermark * scale,
                    "node": "leaf1",
                    "interface": "Ethernet1",
                    "queue": "3",
                    "qdisc": "",
                }
            )
    rows.extend(_pfc_rows({"leaf1": 120.0, "spine1": 45.0}))
    return pd.DataFrame(rows)


@pytest.fixture
def write_run(tmp_path: Path):
    """Write a manifest (and optional siblings) into its own run directory.

    Returns the directory, which is what ``resolve.StoredRun.from_dir`` wants: a
    stored run with a ``manifest.json`` and every artifact path resolving
    against it. The run carries ``interface_telemetry()`` unless
    ``timeseries`` says otherwise (``None``: no telemetry at all).
    """

    def _write(
        manifest: dict,
        *,
        name: str = "run",
        topology_artifact: dict | None = None,
        timeseries: pd.DataFrame | None | object = _INTERFACE_ONLY,
        artifacts: dict[str, pd.DataFrame] | None = None,
    ) -> Path:
        run_dir = tmp_path / name
        run_dir.mkdir(parents=True, exist_ok=True)
        manifest = copy.deepcopy(manifest)
        if topology_artifact is not None:
            manifest.setdefault("topology", {})["topology_artifact"] = "topology.json"
            (run_dir / "topology.json").write_text(json.dumps(topology_artifact))
        (run_dir / "manifest.json").write_text(json.dumps(manifest))
        if timeseries is _INTERFACE_ONLY:
            timeseries = interface_telemetry()
        if isinstance(timeseries, pd.DataFrame):
            timeseries.to_parquet(run_dir / "timeseries.parquet")
        for stem, frame in (artifacts or {}).items():
            # `RunDataLoader.plugin_artifact_paths` globs `artifacts/<tag>_<kind>.csv`
            # whenever the manifest declares no `artifacts.plugins` block, which
            # is how a pre-declaration run's per-trial tables are found.
            (run_dir / "artifacts").mkdir(exist_ok=True)
            frame.to_csv(run_dir / "artifacts" / f"{stem}.csv", index=False)
        return run_dir

    return _write


@pytest.fixture
def tmp_run_dir(sample_manifest, write_run):
    """The plain stored run directory: three swept sizes, interface telemetry
    and no PFC counters, no topology artifact."""
    return write_run(sample_manifest)


@pytest.fixture
def stored_run(tmp_run_dir):
    """``StoredRun`` over the plain stored run."""
    from fabricgym._reporting.resolve import StoredRun

    return StoredRun.from_dir(tmp_run_dir)


@pytest.fixture
def single_size_run(sample_manifest, write_run):
    """A run whose sweep has exactly one message size, so it cannot vary."""
    from fabricgym._reporting.resolve import StoredRun

    manifest = copy.deepcopy(sample_manifest)
    manifest["metrics"]["sweep_results"] = manifest["metrics"]["sweep_results"][:1]
    return StoredRun.from_dir(write_run(manifest, name="single-size"))


@pytest.fixture
def single_tier_run(sample_manifest, write_run):
    """A run whose topology artifact records one switch tier."""
    from fabricgym._reporting.resolve import StoredRun

    manifest = copy.deepcopy(sample_manifest)
    manifest["topology"]["name"] = "flat-4h"
    return StoredRun.from_dir(
        write_run(manifest, name="single-tier", topology_artifact=_topology_artifact(1))
    )


@pytest.fixture
def multi_tier_run(sample_manifest, write_run):
    """A run whose topology artifact records leaf and spine tiers."""
    from fabricgym._reporting.resolve import StoredRun

    manifest = copy.deepcopy(sample_manifest)
    manifest["topology"]["name"] = "clos-8h"
    return StoredRun.from_dir(
        write_run(manifest, name="multi-tier", topology_artifact=_topology_artifact(2))
    )


@pytest.fixture
def telemetry_run_dir(sample_manifest, write_run):
    """A multi-tier run directory carrying real switch-side telemetry.

    The fixture whose uplink, PFC and queue-watermark charts all have
    something to plot.
    """
    return write_run(
        sample_manifest,
        name="telemetry",
        topology_artifact=_topology_artifact(2),
        timeseries=_fabric_telemetry(),
    )


@pytest.fixture
def telemetry_run(telemetry_run_dir):
    """``StoredRun`` over the telemetry-bearing run."""
    from fabricgym._reporting.resolve import StoredRun

    return StoredRun.from_dir(telemetry_run_dir)


@pytest.fixture
def quiet_buffer_run(sample_manifest, write_run):
    """A run with queue telemetry that never crossed the noise floor."""
    from fabricgym._reporting.resolve import StoredRun

    return StoredRun.from_dir(
        write_run(
            sample_manifest,
            name="quiet-buffers",
            topology_artifact=_topology_artifact(2),
            timeseries=_quiet_watermark_timeseries(),
        )
    )


STAND_IN_CHART_TITLE = "Fixture per-QP retransmissions"
"""The stand-in workload's own chart title.

Deliberately not the wording any installed workload plugin uses for its
own diagnostics: ``build_plugin_diagnostic_figs`` discovers whichever
plugins happen to be installed in the venv running the suite, so
asserting on an installed plugin's own chart title would pass here and
fail in a clean CI with no plugins installed (or pass for the wrong
plugin's reason). A stand-in workload, added to and removed from the
process-global registry per test, gives the workload-slot tests a chart
that exists only because *this* test registered it.
"""


@pytest.fixture
def _standin_workload():
    """Register a stand-in workload with one diagnostics chart; clean up after.

    Yields the ``WorkloadDefinition`` so a fixture built on this one can
    read its ``qualified_name`` for the run's ``tags.workload``. The
    registry exposes no ``unregister``, so cleanup pops the internal map
    directly -- the same approach ``test_workload_diagnostics_generic.py``'s
    ``fake_plugin`` fixture uses.
    """
    from fabricgym._domain.visualization import CdfSpec
    from fabricgym._domain.workloads.registry import WorkloadDefinition, default_registry

    defn = WorkloadDefinition(
        vendor="standin",
        name="diagnostics",
        description="Stand-in workload for workload-diagnostics tests",
        provides=[],
        params=[],
        runner_factory=lambda ctx: None,
        chart_specs=[
            CdfSpec(
                title=STAND_IN_CHART_TITLE,
                source_key="qp",
                columns=["retx"],
                x_axis="Retransmissions",
            ),
        ],
    )
    default_registry.register(defn)
    yield defn
    default_registry._workloads.pop(defn.qualified_name, None)


def _qp_artifact(retx: list[float]) -> pd.DataFrame:
    """A per-trial QP table shaped for the stand-in's ``CdfSpec``."""
    return pd.DataFrame({"retx": retx})


@pytest.fixture
def plugin_run(sample_manifest, write_run, _standin_workload):
    """A run tagged with the stand-in workload, one trial's CSV artifact."""
    from fabricgym._reporting.resolve import StoredRun

    manifest = copy.deepcopy(sample_manifest)
    manifest.setdefault("tags", {})["workload"] = _standin_workload.qualified_name
    run_dir = write_run(
        manifest,
        name="plugin",
        artifacts={"single_qp": _qp_artifact([12.0, 34.0])},
    )
    return StoredRun.from_dir(run_dir)


@pytest.fixture
def two_trial_plugin_run(sample_manifest, write_run, _standin_workload):
    """A run tagged with the stand-in workload, two trials' CSV artifacts.

    ``RunDataLoader.plugin_artifact_paths`` globs ``artifacts/<tag>_<kind>.csv``,
    so two differently-tagged CSVs are two distinct trials.
    """
    from fabricgym._reporting.resolve import StoredRun

    manifest = copy.deepcopy(sample_manifest)
    manifest.setdefault("tags", {})["workload"] = _standin_workload.qualified_name
    run_dir = write_run(
        manifest,
        name="plugin-two-trial",
        artifacts={
            "trial1_qp": _qp_artifact([12.0, 34.0]),
            "trial2_qp": _qp_artifact([56.0, 78.0]),
        },
    )
    return StoredRun.from_dir(run_dir)


@pytest.fixture
def iperf_run(sample_manifest, write_run):
    """A run tagged with the core ``traffic`` workload, which has no chart_specs.

    Core, not an optional plugin -- ``traffic`` is one of fabricgym's own
    entry-point-registered workloads (see ``pyproject.toml``), so this
    fixture exercises the "registered workload, no diagnostics" path
    without depending on anything installed alongside the project.
    """
    from fabricgym._reporting.resolve import StoredRun

    manifest = copy.deepcopy(sample_manifest)
    manifest.setdefault("tags", {})["workload"] = "traffic"
    return StoredRun.from_dir(write_run(manifest, name="iperf"))


@pytest.fixture
def sample_run(stored_run):
    """The plain stored run, under the name the generate tests use.

    Deliberately the same fixture `check()`'s tests exercise (`stored_run`),
    not a second stored run: `generate()` and `check()` must agree about one
    run, so they are given one.
    """
    return stored_run


@pytest.fixture
def paused_run(sample_manifest, write_run):
    """A run whose PFC counters recorded pause frames on two tiers."""
    from fabricgym._reporting.resolve import StoredRun

    return StoredRun.from_dir(
        write_run(
            sample_manifest,
            name="paused",
            timeseries=interface_telemetry({"leaf1": 120.0, "spine1": 3.0}),
        )
    )


@pytest.fixture
def clean_run(sample_manifest, write_run):
    """A run whose PFC counters recorded zero pause frames.

    The measured-and-clean counterpart to `paused_run` and `no_pfc_run`:
    `PAUSE_REPORT`'s criterion is evaluated, has a value, and is satisfied. It
    exists because a report with *no* criteria is `unevaluable`, not a pass
    (see `generate.verdict`), so a genuine `pass` needs a criterion that was
    actually measured and actually held.
    """
    from fabricgym._reporting.resolve import StoredRun

    return StoredRun.from_dir(
        write_run(
            sample_manifest,
            name="clean",
            timeseries=interface_telemetry({"leaf1": 0.0, "spine1": 0.0}),
        )
    )


@pytest.fixture
def no_pfc_run(sample_manifest, write_run):
    """A run with interface telemetry but no PFC counter at all.

    `fabricgym.pfc_totals` then yields nothing, which is unevaluable rather
    than a clean pass: nobody measured pause frames, and an absent
    measurement must never read as a favourable one.
    """
    from fabricgym._reporting.resolve import StoredRun

    return StoredRun.from_dir(write_run(sample_manifest, name="no-pfc"))


@pytest.fixture
def numpy_scalar_run(sample_manifest, write_run):
    """A run whose rendered figure and criterion carry numpy scalars.

    The chart's columns come back from plotly as numpy values, and the
    criterion's measured sum is a numpy scalar -- what `json.dump` must
    never be handed raw at the sidecar boundary.
    """
    from fabricgym._reporting.resolve import StoredRun

    return StoredRun.from_dir(
        write_run(
            sample_manifest,
            name="numpy-scalars",
            timeseries=interface_telemetry({"leaf1": 7.0}),
        )
    )


@pytest.fixture
def bare_manifest_run(sample_manifest, write_run):
    """A run whose manifest carries none of the provenance fields.

    No `environment` block (so no tool or python version), no `timestamp`,
    no `git_sha`, no `tags` -- the shape of a hand-written or very old
    manifest. Provenance must render what it has rather than promising a
    field no manifest is required to carry.
    """
    import copy

    from fabricgym._reporting.resolve import StoredRun

    manifest = copy.deepcopy(sample_manifest)
    for key in ("schema_version", "run_id", "run_name"):
        manifest.pop(key, None)
    return StoredRun.from_dir(write_run(manifest, name="bare"))
