"""`fabricgym experiment run`: the experiment loop (docs/site/contributing/design/experiments.md#running)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from fabricgym._config.installation.api import current, run_env
from fabricgym._methodologies.checks import CheckError, capture_all, verify_all
from fabricgym._methodologies.done import finished_ids, match, read_back, scan_done
from fabricgym._methodologies.events import (
    EventLog,
    edited_after_first_run,
    freeze_on_first_run,
    journal,
    utc_stamp,
)
from fabricgym._methodologies.record import LoadedExperiment
from fabricgym._methodologies.step import full_tags, parse_impairments, record_impairments
from fabricgym._methodologies.target import Target
from fabricgym._methodologies.values import (
    EXPERIMENT_TAG,
    METHODOLOGY_TAG,
    CallbackWorkload,
    DoneRun,
    Problem,
    Step,
    step_to_dict,
)
from fabricgym._reporting.workspace import catalog

ChildExecutor = Callable[[list[str], Path, Path, dict[str, str]], int]


class Refused(Exception):
    """An experiment cannot start: the methodology's `requires`, `discover`,
    `resolve`, `key`, `validate` or `plan` refused it or raised, or the record
    was edited after its first run.

    `fabricgym experiment validate` and `run` print each problem and exit;
    [Embedded][fabricgym.methodologies.Embedded] raises it, and also when a
    check could not capture its reference (the CLI's run ends with the
    outcome "check failed" instead).

    Since: v1.0.0
    """

    problems: list[str]
    """Every reason, one sentence each, in the order found."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Prepared:
    """What the live part of a run found: the facts, the resolved params, the
    warnings about finished slots and the comparability key of those params."""

    facts: Any
    params: BaseModel
    warnings: list[str]
    key: str


@dataclass(frozen=True)
class Preview:
    rows: list[tuple[Step, DoneRun | None]]
    complete: bool


def _guarded(what: str, call: Callable[[], Any]) -> Any:
    """Run plugin code; whatever it raises is a refusal naming it, not a traceback."""
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 - the methodology's code, not core's
        raise Refused([f"{what} raised: {exc}"]) from exc


def _record_impairment_problems(loaded: LoadedExperiment, topology: Any) -> list[str]:
    """What is wrong with the record's impairments, without touching the fabric.

    Each one must parse, anchor on `run_start` (the one anchor every run has,
    so it is applied and lifted by each run) and pass the validation a run
    gives it: an installed kind, a target and params the kind accepts here.
    """
    from fabricgym._application.impairments.validation import (
        ImpairmentValidationError,
        validate_impairments,
    )
    from fabricgym._domain.impairments.registry import default_registry
    from fabricgym._domain.impairments.spec import ImpairmentSpec

    problems: list[str] = []
    indexed = []
    for i, document in enumerate(loaded.record.impairments):
        try:
            spec = ImpairmentSpec.model_validate(dict(document))
            indexed.append((i, spec))
        except ValueError as exc:
            name = document.get("name", i) if isinstance(document, dict) else i
            problems.append(f"impairments: impairment {name!r}: {exc}")
    specs = []
    for i, spec in indexed:
        if spec.trigger is None or spec.trigger.anchor.kind != "run_start":
            problems.append(
                f"impairments[{i}] '{spec.name}': record impairments must anchor on "
                "run_start (they apply to every run)"
            )
        else:
            specs.append(spec)
    if specs:
        default_registry.discover_plugins()
        try:
            validate_impairments(
                specs,
                topology=topology,
                registry=default_registry,
                event_fidelity={},
                callback_run=False,
            )
        except ImpairmentValidationError as exc:
            problems += exc.errors
    return problems


def check_static(loaded: LoadedExperiment, topology: Any) -> None:
    exp = loaded.methodology
    # `requires` judges the target the operator picked; name it, since a wrong
    # pick is the commonest cause and the plugin only sees the topology.
    problems = [
        f"target {loaded.record.target}: {problem}"
        for problem in _guarded(
            f"methodology {exp.id}: requires", lambda: list(exp.requires(loaded.params, topology))
        )
    ]
    problems += _record_impairment_problems(loaded, topology)
    if problems:
        raise Refused(problems)


def record_clashes(loaded: LoadedExperiment, steps: Iterable[Step]) -> list[str]:
    """Where a step's declared impairment shares a name, or a kind and target, with one of the record's.

    A run takes both lists together and refuses such a pair, so a step that
    declares one cannot run. An impairment an entry builds at run time is not
    visible here; that run's own validation refuses it.
    """
    if not loaded.record.impairments:
        return []

    def kind_of(document: Any) -> str:
        from fabricgym._domain.impairments.registry import default_registry

        kind = str(document.get("kind"))
        try:
            return default_registry.get(kind).qualified_name
        except (KeyError, ValueError):
            return kind

    def target_of(document: Any) -> str:
        return json.dumps([kind_of(document), document.get("target")], sort_keys=True, default=str)

    mine = [d for d in loaded.record.impairments if isinstance(d, dict)]
    problems = []
    for step in steps:
        for declared in step.impairments:
            for ours in mine:
                if declared.get("name") == ours.get("name"):
                    why = f"both are named '{ours.get('name')}'"
                elif target_of(declared) == target_of(ours):
                    why = (
                        f"'{declared.get('name')}' and the record's '{ours.get('name')}' "
                        "have the same kind and target"
                    )
                else:
                    continue
                problems.append(
                    f"step {step.name}: its impairment clashes with the experiment record's: {why}"
                )
    return problems


def prepare(loaded: LoadedExperiment, target: Target, root: Path) -> Prepared:
    """The lock, then `discover`, `resolve`, the scan of the store and `validate`
    (docs/site/contributing/design/experiments.md#running); raises `Refused`."""
    exp = loaded.methodology
    if (locked := edited_after_first_run(loaded)) is not None:
        raise Refused([locked])
    facts = None
    if exp.discover is not None:
        try:
            facts = exp.discover(loaded.params, target)
        except Exception as exc:  # noqa: BLE001
            raise Refused([f"discovery failed: {exc}"]) from exc
    params = _guarded(f"methodology {exp.id}: resolve", lambda: exp.resolve(loaded.params, facts))
    if not isinstance(params, exp.params):
        raise Refused(
            [
                f"methodology {exp.id}: resolve returned {type(params).__name__}, "
                f"not {exp.params.__name__}"
            ]
        )
    key = _guarded(f"methodology {exp.id}: key", lambda: exp.key(params, target))
    done = scan_done(loaded, root, key)
    problems = _guarded(
        f"methodology {exp.id}: validate", lambda: list(exp.validate(params, facts))
    )
    warnings: list[str] = []
    refusals: list[str] = []
    for problem in problems:
        if not isinstance(problem, Problem):
            raise Refused([f"methodology {exp.id}: validate returned {problem!r}, not a Problem"])
        if problem.slot is not None and done[problem.slot]:
            warnings.append(f"{problem.slot}: {problem.text} (finished run kept)")
        else:
            refusals.append(problem.text)
    if refusals:
        raise Refused(refusals)
    return Prepared(facts, params, warnings, key)


def preview(loaded: LoadedExperiment, prepared: Prepared, root: Path) -> Preview:
    exp = loaded.methodology
    done = scan_done(loaded, root, prepared.key)
    nxt = _guarded(
        f"methodology {exp.id}: plan", lambda: exp.plan(prepared.params, prepared.facts, done)
    )
    if clashes := record_clashes(loaded, nxt.steps):
        raise Refused(clashes)
    return Preview(match(nxt, done), nxt.complete)


def append_plan(log: EventLog, steps: Iterable[Step], complete: bool, key: str) -> None:
    """The `plan` event: the planned slot ids in order, whether the plan is complete and
    the key it was made under, which a viewer reads for the expected slots."""
    slots = list(dict.fromkeys(step.slot.id for step in steps))
    log.append("plan", slots=slots, complete=complete, key=key)


def _env(root: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "FORCE_COLOR"}
    env.update({"NO_COLOR": "1", "FABRICGYM_RESULTS_ROOT": str(root)})
    # Children run in the experiment's directory: hand them this installation and version.
    env.update(run_env(current()))
    return env


def default_execute(argv: list[str], cwd: Path, log: Path, env: dict[str, str]) -> int:
    with log.open("w") as handle:
        child = subprocess.Popen(
            [sys.executable, "-m", "fabricgym", *argv],
            cwd=cwd,
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
            # Its own session: a terminal Ctrl-C reaches only this process, which then
            # forwards exactly one SIGINT, so the child's cleanup is not interrupted twice.
            start_new_session=True,
        )
        try:
            return child.wait()
        except KeyboardInterrupt:
            child.send_signal(signal.SIGINT)
            child.wait()
            raise


def _sigterm_as_interrupt() -> Callable[[], None]:
    """SIGTERM behaves like Ctrl-C (a Launch tab cancels with it); returns the undo."""
    try:
        previous = signal.signal(
            signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt())
        )
    except ValueError:  # not the main thread
        return lambda: None

    def undo() -> None:
        signal.signal(signal.SIGTERM, previous)

    return undo


def _tags_arg(tags: dict[str, str]) -> str:
    return ",".join(f"{k}={v}" for k, v in tags.items())


def workload_argv(loaded: LoadedExperiment, step: Step, impairments_file: Path | None) -> list[str]:
    assert not isinstance(step.run, CallbackWorkload)
    argv = [
        "run",
        step.run.workload,
        "--topology",
        loaded.record.target,
        "--tags",
        _tags_arg(full_tags(loaded, step)),
    ]
    if impairments_file is not None:
        argv += ["--impairments", str(impairments_file)]
    return argv + list(loaded.record.run_args) + list(step.run.args)


def trial_argv(loaded: LoadedExperiment, step: Step, spec_file: Path) -> list[str]:
    return ["experiment", "step", loaded.name, step.name, "--spec", str(spec_file)]


def report_argv(loaded: LoadedExperiment, runs: list[DoneRun], directory: Path) -> list[str]:
    argv = [
        "results",
        "generate",
        str(loaded.methodology.report),
        "-o",
        str(directory / "reports"),
    ]
    for run in runs:
        argv += ["-m", str(run.path / "manifest.json")]
    return argv


def begin(
    loaded: LoadedExperiment, prepared: Prepared, root: Path
) -> tuple[LoadedExperiment, EventLog]:
    """Start a run of the experiment: freeze the resolved params into the record (before
    its first run only), make its working directories and log `start`, `facts` and any
    `validate` warnings. Returns the record as frozen, whose hash `start` carries and
    which locks it from then on, and the event log."""
    from fabricgym._version import __version__

    loaded = freeze_on_first_run(loaded, prepared.params)
    directory = loaded.directory.resolve()
    for sub in ("logs", "impairments", "steps"):
        (directory / sub).mkdir(parents=True, exist_ok=True)
    log = journal(loaded)
    log.append(
        "start",
        methodology=loaded.methodology.id,
        experiment=loaded.name,
        record=loaded.text,
        sha256=loaded.sha256,
        fabricgym=__version__,
        results_root=str(root),
    )
    log.append("facts", facts=repr(prepared.facts))
    if prepared.warnings:
        log.append("validate", warnings=prepared.warnings)
    return loaded, log


def run(
    loaded: LoadedExperiment,
    target: Target,
    prepared: Prepared,
    *,
    root: Path,
    on_failure: str = "stop",
    execute: ChildExecutor = default_execute,
    sleep: Callable[[float], Any] = time.sleep,
    echo: Callable[[str], Any] = print,
) -> int:
    exp = loaded.methodology
    # `start` carries the frozen record's hash, which locks it from then on; children run in the experiment's directory, so every path they are given is absolute
    root = Path(root).resolve()
    loaded, log = begin(loaded, prepared, root)
    directory = loaded.directory.resolve()
    env = _env(root)
    params, facts = prepared.params, prepared.facts

    def clean(when: str) -> bool:
        left = verify_all(exp.checks, target, params, refs, sleep=sleep, echo=echo)
        log.append("check", when=when, problems=left)
        for text in left:
            echo(f"   UNCLEAN {when}: {text}")
        return not left

    restore = _sigterm_as_interrupt()
    try:
        try:
            refs = capture_all(exp.checks, target, params)
        except CheckError as exc:
            log.append("end", outcome="check failed", reason=str(exc))
            echo(f"error: {exc}")
            return 1
        failed: set[str] = set()
        any_failed = False
        first = True
        while True:
            done = scan_done(loaded, root, prepared.key)
            try:
                nxt = exp.plan(params, facts, done)
            except Exception as exc:  # noqa: BLE001
                log.append("end", outcome="plan failed", reason=f"the plan raised: {exc}")
                echo(f"error: the plan raised: {exc}")
                return 1
            append_plan(log, nxt.steps, nxt.complete, prepared.key)
            rows = match(nxt, done)
            pending = [s for s, r in rows if r is None and s.name not in failed]
            if not pending:
                if [s for s, r in rows if r is None]:  # only failed ones left (continue policy)
                    log.append(
                        "end", outcome="failed", reason="steps failed: " + ", ".join(sorted(failed))
                    )
                    return 1
                if not nxt.complete:
                    broken = "the plan returned no new step but is not complete"
                    log.append("end", outcome="plan failed", reason=broken)
                    echo(f"error: {broken}")
                    return 1
                break
            for step in pending:
                if first:
                    if not clean("before the first step"):
                        log.append("end", outcome="check failed")
                        return 1
                    first = False
                started = utc_stamp()
                ok, reason, run_id, rc = _one_step(
                    loaded, step, directory, root, env, execute, echo, prepared.key
                )
                log.append(
                    "step",
                    name=step.name,
                    slot=step.slot.id,
                    run_id=run_id,
                    ok=ok,
                    reason=reason,
                    exit_code=rc,
                    started=started,
                    ended=utc_stamp(),
                )
                if not ok:
                    echo(
                        f"   {step.name} failed: {reason}; its output is in {directory / 'logs' / (step.name + '.log')}"
                    )
                    any_failed = True
                    failed.add(step.name)
                    if on_failure == "stop":
                        log.append("end", outcome="failed", reason=f"{step.name}: {reason}")
                        return 1
                if not clean(f"after {step.name}"):
                    log.append("end", outcome="check failed")
                    return 1
                if nxt.complete is False:
                    break  # a search plans again after every step
        if any_failed:
            log.append("end", outcome="failed")
            return 1
        rc = _report(loaded, rows, directory, env, execute, log, echo)
        log.append("end", outcome="complete" if rc == 0 else "report failed")
        return rc
    except KeyboardInterrupt:
        log.append("end", outcome="interrupted")
        echo("interrupted")
        return 130
    except Exception as exc:  # noqa: BLE001 - whatever else goes wrong still ends the journal
        log.append("end", outcome="crashed", reason=f"{type(exc).__name__}: {exc}")
        echo(f"error: {type(exc).__name__}: {exc}")
        return 1
    finally:
        restore()


def _one_step(
    loaded, step, directory, root, env, execute, echo, key
) -> tuple[bool, str | None, str | None, int | None]:
    """(passed, why not, run id, child exit code)."""
    echo(f"== {step.name} {datetime.now().strftime('%H:%M:%S')}")
    before = finished_ids(root)
    log = directory / "logs" / f"{step.name}.log"
    if clashes := record_clashes(loaded, [step]):
        why = "impairments do not validate: " + "; ".join(clashes)
        log.write_text(why + "\n")
        return False, why, None, None
    if isinstance(step.run, CallbackWorkload):
        spec = directory / "steps" / f"{step.name}.json"
        spec.write_text(json.dumps(step_to_dict(step), indent=2))
        argv = trial_argv(loaded, step, spec)
    else:
        imp = None
        if step.impairments or loaded.record.impairments:
            try:
                # malformed documents fail here, before the child
                specs = [*step.impairments, *loaded.record.impairments]
                parse_impairments(step)
                record_impairments(loaded)
            except Exception as exc:  # noqa: BLE001 - a bad document is a failed step, not a crash
                why = f"impairments do not validate: {exc}"
                log.write_text(why + "\n")  # the failure message points here
                return False, why, None, None
            imp = directory / "impairments" / f"{step.name}.yaml"
            imp.write_text(
                yaml.safe_dump({"impairments": [dict(i) for i in specs]}, sort_keys=False)
            )
        argv = workload_argv(loaded, step, imp)
    rc = execute(argv, directory, log, env)
    if rc != 0:
        return False, f"exit {rc}", None, rc
    ours = _new_runs_of_this_experiment(loaded, root, before)
    new = [e.run_id for e in ours]
    if len(new) != 1:
        return (
            False,
            (
                "no new finished run"
                if not new
                else f"{len(new)} new finished runs: {', '.join(new)}"
            ),
            None,
            rc,
        )
    entry = ours[0]
    reason = read_back(loaded, entry.manifest or {}, step, key)
    if reason is not None:
        return False, f"run {new[0]} does not count: {reason}", new[0], rc
    echo(f"   run {new[0]}")
    return True, None, new[0], rc


def _new_runs_of_this_experiment(
    loaded: LoadedExperiment, root: Path, before: set[str]
) -> list[catalog.RunEntry]:
    """The runs that finished since ``before`` and carry this methodology's and this
    experiment's tags: another run finishing in the same store meanwhile is not the step's."""
    base = root / "runs"
    ours = []
    for entry in catalog.scan(base) if base.is_dir() else []:
        if entry.state != "finished" or entry.run_id in before:
            continue
        tags = (entry.manifest or {}).get("tags") or {}
        if (
            str(tags.get(METHODOLOGY_TAG)) == loaded.methodology.id
            and str(tags.get(EXPERIMENT_TAG)) == loaded.name
        ):
            ours.append(entry)
    return sorted(ours, key=lambda e: e.run_id)


def _report(loaded, rows, directory, env, execute, log, echo) -> int:
    if loaded.methodology.report is None:
        return 0
    runs = [r for _, r in rows if r is not None]
    report_log = directory / "logs" / "report.log"
    rc = execute(report_argv(loaded, runs, directory), directory, report_log, env)
    log.append("report", report=loaded.methodology.report, rc=rc)
    if rc != 0:
        echo(f"== report failed; its output is in {report_log}")
        return 1
    echo(f"== report written to {directory / 'reports'}")
    return 0
