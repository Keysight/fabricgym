"""Running a methodology's steps from an embedder's own process
(docs/site/seams/methodologies.md#embed)."""

from __future__ import annotations

import contextlib
import logging
import os
import time
import traceback
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fabricgym._methodologies import runner
from fabricgym._methodologies import step as step_mod
from fabricgym._methodologies.checks import CheckError, capture_all, verify_all
from fabricgym._methodologies.record import (
    RECORD_FILE,
    RecordError,
    build_record,
    load_record,
    write_record,
)
from fabricgym._methodologies.registry import MethodologyRegistry
from fabricgym._methodologies.target import Target
from fabricgym._methodologies.values import (
    Methodology,
    MethodologyError,
    RegisteredWorkload,
    Step,
)

if TYPE_CHECKING:
    from fabricgym._application.orchestrator import TelemetryManager
    from fabricgym._domain.fabric.credentials import CredentialStore
    from fabricgym._domain.fabric.deployed import DeployedTopology
    from fabricgym._domain.telemetry import TelemetryConfig
    from fabricgym._reporting.generate import GenerateResult

logger = logging.getLogger(__name__)


class StepFailed(RuntimeError):
    """A step an [Embedded][fabricgym.methodologies.Embedded] ran did not produce a run that counts.

    The callback workload raised or returned without running its trial, or
    its run did not read back as the step's: no new finished run, several, or
    one with another key or slot. The step stays pending in
    [Embedded.steps][fabricgym.methodologies.Embedded.steps].

    Since: v1.0.0
    """

    def __init__(self, name: str, reason: str) -> None:
        super().__init__(f"step {name} failed: {reason}")
        self.name = name
        """The step's name."""
        self.reason = reason
        """Why it failed, one sentence."""


@contextlib.contextmanager
def _environment(env: Mapping[str, str]) -> Iterator[None]:
    before = {key: os.environ.get(key) for key in env}
    os.environ.update(env)
    try:
        yield
    finally:
        for key, value in before.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class Embedded:
    """A methodology's experiment, run step by step from the caller's own process.

    For a harness that drives the steps itself, such as one test case per
    step, and holds a [DeployedTopology][fabricgym.fabric.DeployedTopology]
    rather than a fabric label. It writes the experiment record
    `fabricgym experiment create` writes and runs the same code as
    `fabricgym experiment run` for each part, so the verdicts match and the
    runs group and report as the CLI's. The `fabricgym experiment` commands
    can resume the experiment only when the record's target resolves as a
    fabric label: pass `target=` when the harness has one. Each step runs
    in-process through the methodology's callback workload, as
    `fabricgym experiment step` would in its child, with the telemetry given
    here. A plan holding a [RegisteredWorkload][] step is refused: that step
    needs the child `fabricgym run`, which takes a fabric label. Steps run one
    at a time: [run_step][fabricgym.methodologies.Embedded.run_step] changes
    process-wide state for the step's duration, so it is not thread-safe.

    Example:
        ```python {.illustrative}
        from pathlib import Path

        from fabricgym import methodologies

        experiment = methodologies.Embedded(
            methodologies.load_methodology("acme.failover"),
            {"locations": ["leaf-spine"]},
            topology,  # a DeployedTopology the harness built
            experiment="failover-2026-12",
            results_root=Path("results"),
        )
        for warning in experiment.prepare():
            print("warning:", warning)
        experiment.capture_checks()
        for step in experiment.steps():
            experiment.run_step(step.name)
            assert experiment.verify_checks() == []
        experiment.report(Path("report"))
        ```

    Since: v1.0.0
    """

    def __init__(
        self,
        methodology: Methodology,
        params: Mapping[str, Any],
        topology: DeployedTopology,
        *,
        experiment: str,
        results_root: Path,
        preset: str | None = None,
        target: str | None = None,
        credential_store: CredentialStore | None = None,
        telemetry: TelemetryConfig | None = None,
        telemetry_manager: TelemetryManager | None = None,
        lab_dir: Path | None = None,
    ) -> None:
        """Write the experiment record, or reuse an existing one with the same parameters.

        The record is the one `fabricgym experiment create` writes for the
        same methodology, parameters and preset, with `target` as its target.
        An existing record of that name is reused, so a rerun
        resumes, when it holds the same methodology, target, preset,
        impairments and parameters.

        Args:
            methodology: The methodology to run.
            params: Its parameters, over the preset's and the model's
                defaults, as `--params` gives them.
            topology: The deployed fabric the steps run on.
            experiment: The experiment's name: its record's directory and
                the `experiment` tag of its runs.
            results_root: The results root the record and the runs go in.
            preset: One of the methodology's presets to start from.
            target: The label of the fabric, as `fabricgym run --topology`
                takes it, written to the record; None writes the topology's
                name. The `fabricgym experiment` commands can resume or
                validate the experiment only when it resolves as a label.
            credential_store: The credentials node executors authenticate with.
            telemetry: The telemetry configuration each step's run uses,
                given with `telemetry_manager`; None, with no manager, leaves
                telemetry off.
            telemetry_manager: The telemetry session each step's run uses,
                given with `telemetry`.
            lab_dir: The lab hierarchy root for the impairments ledger.

        Raises:
            ValueError: Only one of `telemetry` and `telemetry_manager` is
                given; a run collects telemetry only with both.
            RecordError: A bad name, preset or parameter, or an existing
                record that differs.
        """
        if (telemetry is None) != (telemetry_manager is None):
            given, missing = (
                ("telemetry", "telemetry_manager")
                if telemetry is not None
                else ("telemetry_manager", "telemetry")
            )
            raise ValueError(
                f"Embedded got {given} without {missing}: each step's run collects "
                "telemetry only when both telemetry and telemetry_manager are given; "
                "pass both, or neither for telemetry off"
            )
        self.methodology = methodology
        """The methodology being run."""
        self.results_root = Path(results_root).resolve()
        """The results root, absolute: the record and the runs go under it."""
        self.telemetry = telemetry
        """The telemetry configuration each step's run uses; None for off."""
        self.telemetry_manager = telemetry_manager
        """The telemetry session each step's run uses, alongside `telemetry`."""
        # The given methodology wins over an installed one of the same id.
        self._registry = MethodologyRegistry()
        self._registry.register(methodology)
        label = target if target is not None else topology.name
        built = build_record(
            methodology.id,
            name=experiment,
            target=label,
            params=params,
            preset=preset,
            root=self.results_root,
            cwd=Path.cwd(),
            registry=self._registry,
            existing_ok=True,
        )
        if (built.directory / RECORD_FILE).exists():
            self._loaded = load_record(self.results_root, experiment, registry=self._registry)
            self._refuse_other(built)
        else:
            self._loaded = write_record(built)
        self.target = Target(
            label,
            topology,
            self._loaded.directory,
            lab_dir=lab_dir,
            credential_store=credential_store,
        )
        """What the methodology's discovery, checks and callback workloads see:
        the topology, labelled as the record's target, and the experiment's directory."""
        self._prepared: runner.Prepared | None = None
        self._refs: dict[str, Any] | None = None

    def _refuse_other(self, built: Any) -> None:
        have, want = self._loaded.record, built.record
        # A run freezes the resolved params, keeping the given ones under `requested`.
        given = have.requested if have.requested is not None else have.params
        same = (have.methodology, have.target, have.preset, have.impairments, given) == (
            want.methodology,
            want.target,
            want.preset,
            want.impairments,
            want.params,
        )
        if not same:
            raise RecordError(
                f"experiment {self.experiment!r} already exists in {self.results_root} with "
                "another methodology, target, preset or parameters; a changed experiment "
                "takes a new name"
            )

    @property
    def experiment(self) -> str:
        """The experiment's name."""
        return self._loaded.name

    @property
    def directory(self) -> Path:
        """The experiment's directory, `experiments/<name>/` under the results root."""
        return self._loaded.directory

    def prepare(self) -> list[str]:
        """Check the experiment as `fabricgym experiment run` does and start it.

        Runs `requires`, `discover`, `resolve`, `key` and `validate`, then the
        plan. Then, as a run starts, it freezes the resolved params into the
        record before its first run (so callback workloads receive them, and
        the record is locked against edits from then on), logs `start` and
        appends the plan to the experiment's event log.

        Returns:
            The warnings about finished slots a validation problem touches.

        Raises:
            Refused: The methodology refused the experiment or raised.
            MethodologyError: The plan holds a registered-workload step.
        """
        loaded = self._loaded
        runner.check_static(loaded, self.target.topology)
        prepared = runner.prepare(loaded, self.target, self.results_root)
        shown = runner.preview(loaded, prepared, self.results_root)
        for step, _ in shown.rows:
            if isinstance(step.run, RegisteredWorkload):
                raise MethodologyError(
                    f"methodology {self.methodology.id}: step {step.name} runs registered "
                    f"workload {step.run.workload!r}; an embedder cannot run "
                    "registered-workload steps (they need a fabric label for `fabricgym run`)"
                )
        self._loaded, log = runner.begin(loaded, prepared, self.results_root)
        runner.append_plan(log, [step for step, _ in shown.rows], shown.complete, prepared.key)
        self._prepared = prepared
        return list(prepared.warnings)

    def _ready(self) -> runner.Prepared:
        if self._prepared is None:
            raise RuntimeError(f"experiment {self.experiment}: call prepare() first")
        return self._prepared

    def _preview(self) -> runner.Preview:
        return runner.preview(self._loaded, self._ready(), self.results_root)

    def steps(self) -> tuple[Step, ...]:
        """The plan's steps that no finished run satisfies yet, in plan order.

        The plan is made again on each call, over the runs in the store.
        """
        return tuple(step for step, run in self._preview().rows if run is None)

    def capture_checks(self) -> None:
        """Capture every check's reference, as `fabricgym experiment run` does before the first step.

        Raises:
            Refused: A check could not capture its reference.
        """
        try:
            self._refs = capture_all(self.methodology.checks, self.target, self._ready().params)
        except CheckError as exc:
            raise runner.Refused([str(exc)]) from exc

    def verify_checks(self) -> list[str]:
        """Verify every check against its reference, retrying transient problems as the runner does.

        Returns:
            The problems left, each prefixed with its check's name; empty
            when the fabric is clean.
        """
        if self._refs is None:
            raise RuntimeError(f"experiment {self.experiment}: call capture_checks() first")
        return verify_all(
            self.methodology.checks,
            self.target,
            self._ready().params,
            self._refs,
            sleep=time.sleep,
            echo=logger.info,
        )

    def run_step(self, name: str) -> None:
        """Run one pending callback-workload step in this process and check its run reads back.

        The step runs as `fabricgym experiment step` runs it, with this
        object's telemetry; its output goes to `logs/<name>.log` in the
        experiment's directory.

        Not thread-safe: for the step's duration the results root is passed
        to the run through the process environment (`FABRICGYM_RESULTS_ROOT`)
        and stderr is redirected to the step's log, both process-wide. Run
        one step at a time per process.

        Args:
            name: The name of a step [steps][fabricgym.methodologies.Embedded.steps] holds.

        Raises:
            StepFailed: The step is not pending, runs a registered workload,
                or did not produce one finished run that reads back as it.
        """
        prepared = self._ready()
        step = next((s for s in self.steps() if s.name == name), None)
        if step is None:
            raise StepFailed(name, "no pending step of the plan has that name")
        if isinstance(step.run, RegisteredWorkload):
            # prepare() refuses such a plan, but a search plan can add one later.
            raise StepFailed(
                name,
                f"it runs registered workload {step.run.workload!r}, which an embedder "
                "cannot run (it needs a fabric label for `fabricgym run`)",
            )
        directory = self.directory.resolve()
        for sub in ("logs", "steps"):
            (directory / sub).mkdir(parents=True, exist_ok=True)
        ok, reason, _, rc = runner._one_step(
            self._loaded,
            step,
            directory,
            self.results_root,
            # What the CLI's child gets: runs go to this results root.
            {"FABRICGYM_RESULTS_ROOT": str(self.results_root)},
            self._execute,
            logger.info,
            prepared.key,
        )
        if not ok:
            if rc is not None and rc != 0:
                reason = self._last_error(directory / "logs" / f"{name}.log") or reason
            raise StepFailed(name, reason or "unknown")

    def _execute(self, argv: list[str], cwd: Path, log: Path, env: dict[str, str]) -> int:
        """The runner's child executor, in-process: `argv` is `experiment step <name> <step> --spec <file>`."""
        spec = Path(argv[argv.index("--spec") + 1])
        with log.open("w") as handle, contextlib.redirect_stderr(handle), _environment(env):
            try:
                return step_mod.run_step(
                    self._loaded,
                    self.target,
                    spec,
                    telemetry=self.telemetry,
                    telemetry_manager=self.telemetry_manager,
                )
            except Exception as exc:  # noqa: BLE001 - the callback workload's, a failed step
                traceback.print_exc(file=handle)
                print(f"error: {type(exc).__name__}: {exc}", file=handle)
                return 1

    @staticmethod
    def _last_error(log: Path) -> str | None:
        lines = [line for line in log.read_text().splitlines() if line.startswith("error: ")]
        return lines[-1].removeprefix("error: ") if lines else None

    def report(self, output_dir: Path) -> GenerateResult:
        """Generate the methodology's report over the experiment's runs, as `fabricgym experiment run` does at the end.

        Args:
            output_dir: Where the page and its sidecar are written.

        Returns:
            What [generate][fabricgym.reporting.generate] returns.

        Raises:
            MethodologyError: The methodology names no report.
        """
        from fabricgym._reporting.discovery import load_report
        from fabricgym._reporting.generate import generate
        from fabricgym._reporting.resolve import StoredRun

        if self.methodology.report is None:
            raise MethodologyError(f"methodology {self.methodology.id} names no report")
        runs = [run for _, run in self._preview().rows if run is not None]
        return generate(
            load_report(self.methodology.report),
            [StoredRun.from_dir(run.path) for run in runs],
            output_dir=output_dir,
        )
