"""Bring an installation up to date with what is installed (docs/site/contributing/design/installation.md#versions, #plugins).

``reconcile`` is what both ``open`` and ``setup`` run. It judges every component's
recorded version against the running one, moves the old lab-dirs file, copies the
payload of each component that is new, pending, upgraded or (editable) changed, runs
its ``install``, and records the result. The no-change path reads nothing but the
record, package metadata and, for an editable component, its payload fingerprint, and
takes no lock.

Each component's file hashes are its own: core's in the record's ``files``, a plugin's
in its ``PluginRecord.files``. A refresh sees only its component's map, so a plugin that
fails to load keeps its files and their record untouched until it loads again.
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import os
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

from fabricgym._config.installation import components
from fabricgym._config.installation.components import (
    CORE_NAME,
    SetupComponent,
    SetupContext,
    discover_components,
    run_initialize,
    run_install,
)
from fabricgym._config.installation.errors import InstallationError
from fabricgym._config.installation.locate import is_installation
from fabricgym._config.installation.locks import (
    INITIALIZE_LOCK_FILENAME,
    InstallLock,
    RunLock,
    held,
    record_lock,
)
from fabricgym._config.installation.notices import Notice, emit
from fabricgym._config.installation.payload import fingerprint, is_editable
from fabricgym._config.installation.record import (
    CoreRecord,
    InstallRecord,
    PluginRecord,
    encode_workspace,
    read_record,
    write_record,
)
from fabricgym._config.installation.refresh import RefreshReport, refresh_files
from fabricgym._config.installation.versions import InstallationTooOldError, judge

OLD_LABS: Final = "fabric/fabric.local.yaml"
LABS: Final = "config/labs.yaml"
_EXCLUSIVE_POLL: Final = 0.05

Action = Literal["install", "refresh"]


def editable(name: str) -> bool:
    """Whether ``name`` runs from a working tree: the payload source for core, else the
    distribution's ``direct_url.json``."""
    if name == CORE_NAME:
        return is_editable()
    try:
        text = importlib.metadata.distribution(name).read_text("direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        return False
    try:
        return bool(json.loads(text or "{}").get("dir_info", {}).get("editable"))
    except (ValueError, AttributeError):
        return False


@dataclass
class _Component:
    spec: SetupComponent
    running: str
    editable: bool
    _shipped: dict[str, Path] | None = None

    @property
    def name(self) -> str:
        return self.spec.name

    def shipped(self) -> dict[str, Path]:
        if self._shipped is None:
            self._shipped = dict(self.spec.shipped()) if self.spec.shipped else {}
        return self._shipped

    def fingerprint(self) -> str | None:
        return fingerprint(self.shipped()) if self.editable and self.spec.shipped else None


@dataclass
class _Plan:
    work: dict[str, Action] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    labs: Literal["move", "both"] | None = None

    @property
    def empty(self) -> bool:
        return not self.work and self.labs != "move"


def labs_state(workspace: Path) -> Literal["move", "both"] | None:
    if not (workspace / OLD_LABS).is_file():
        return None
    return "both" if (workspace / LABS).exists() else "move"


def _plan(
    record: InstallRecord | None,
    found: Sequence[_Component],
    workspace: Path,
    *,
    force: bool,
) -> _Plan:
    """What needs doing; raises ``InstallationTooOldError`` for an older wheel."""
    plan = _Plan(labs=labs_state(workspace))
    for comp in found:
        if record is None:
            plan.work[comp.name] = "install"
            continue
        recorded: CoreRecord | PluginRecord | None
        recorded = record.fabricgym if comp.name == CORE_NAME else record.plugins.get(comp.name)
        if recorded is None or getattr(recorded, "pending", False):
            plan.work[comp.name] = "install"
            continue
        verdict = judge(
            comp.name,
            recorded.version,
            comp.running,
            editable=comp.editable,
            recorded_fingerprint=recorded.fingerprint,
            running_fingerprint=comp.fingerprint(),
        )
        if verdict.action == "refuse":
            raise InstallationTooOldError(verdict.message or "")
        if verdict.action == "warn" and verdict.message:
            plan.warnings.append(verdict.message)
        # An editable tree older than the record is never forced: copying its payload or
        # recording its version would hide the warning and revert newer files.
        if verdict.action == "refresh" or (force and verdict.action == "same"):
            plan.work[comp.name] = "refresh"
    return plan


def found_components() -> list[_Component]:
    return [
        _Component(c, components.installed_version(c.name), editable(c.name))
        for c in discover_components()
    ]


def _lab_fabric_dirs(workspace: Path) -> tuple[Path, ...]:
    from fabricgym._config.fabric_paths import FabricPathsError, read_lab_dirs

    path = workspace / LABS
    if not path.is_file():
        path = workspace / OLD_LABS  # a dry run reads the file it would have moved
        if not path.is_file():
            return ()
    try:
        return tuple(root / "fabric" for root in read_lab_dirs(path, workspace))
    except FabricPathsError as exc:
        raise InstallationError(
            f"Cannot check new shipped files against the lab dirs: {exc}"
        ) from exc


def found_by_name(found: Sequence[_Component]) -> dict[str, _Component]:
    return {c.name: c for c in found}


def _merge_report(into: RefreshReport, other: RefreshReport) -> None:
    into.added += other.added
    into.updated += other.updated
    into.removed += other.removed
    into.kept_modified += other.kept_modified
    into.skipped_collisions += other.skipped_collisions
    into.unchanged += other.unchanged


@dataclass
class _ReportingContext(SetupContext):
    """A ``SetupContext`` that keeps what each ``copy_tree`` did."""

    report: RefreshReport = field(default_factory=RefreshReport)

    def copy_tree(self, files: Mapping[str, Path]) -> RefreshReport:
        done = super().copy_tree(files)
        _merge_report(self.report, done)
        return done


def _announce(workspace: Path, report: RefreshReport) -> None:
    if report.added or report.updated or report.removed:
        emit(
            Notice(
                "refresh",
                f"refreshed the workspace's shipped files: {len(report.added)} added, "
                f"{len(report.updated)} updated, {len(report.removed)} removed",
            )
        )
    for rel in report.kept_modified:
        beside = workspace / f"{rel}.shipped"
        where = f"; the shipped version is beside it as {beside.name}" if beside.is_file() else ""
        emit(Notice("refresh-kept", f"kept your changed {rel}{where}"))
    for rel, other in report.skipped_collisions:
        emit(
            Notice(
                "refresh-collision",
                f"did not add the shipped {rel}: {other} has that name; rename yours to get it",
            )
        )


def _apply(
    bootstrap_dir: Path,
    workspace: Path,
    record: InstallRecord | None,
    found: Sequence[_Component],
    plan: _Plan,
    *,
    dry_run: bool,
) -> tuple[InstallRecord, RefreshReport]:
    report = RefreshReport()
    files = dict(record.files) if record else {}
    plugins = dict(record.plugins) if record else {}
    core = record.fabricgym if record else None

    if plan.labs == "move" and not dry_run:
        old, new = workspace / OLD_LABS, workspace / LABS
        new.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old, new)
        emit(
            Notice(
                "labs-moved",
                f"moved the lab-dirs file {old} to {new}; it is read only at the new path from now on",
            )
        )
    lab_dirs = _lab_fabric_dirs(workspace)

    for comp in found:
        if comp.name not in plan.work:
            continue
        previous = plugins.get(comp.name)
        own = files if comp.name == CORE_NAME else dict(previous.files) if previous else {}
        if dry_run:
            _, done = refresh_files(
                workspace, own, comp.shipped(), lab_fabric_dirs=lab_dirs, dry_run=True
            )
            _merge_report(report, done)
            continue
        ctx = _ReportingContext(
            component=comp.name,
            bootstrap_dir=bootstrap_dir,
            workspace=workspace,
            files=own,
            lab_fabric_dirs=lab_dirs,
        )
        if comp.name == CORE_NAME:
            ctx.copy_tree(comp.shipped())
            files = ctx.files
            core = CoreRecord(
                version=comp.running, editable=comp.editable, fingerprint=comp.fingerprint()
            )
        else:
            done_record = run_install(comp.spec, ctx, previous=previous)
            plugins[comp.name] = done_record.model_copy(
                update={
                    "editable": comp.editable,
                    "fingerprint": comp.fingerprint(),
                    "files": ctx.files,
                }
            )
        _merge_report(report, ctx.report)

    if core is None:  # core is always discovered, so only a dry run of a new install
        running = found_by_name(found)[CORE_NAME]
        core = CoreRecord(version=running.running, editable=running.editable)
    pointer = record.workspace if record else encode_workspace(bootstrap_dir, workspace)
    new_record = InstallRecord(workspace=pointer, fabricgym=core, plugins=plugins, files=files)
    if not dry_run:
        new_record = _write_keeping_concurrent(bootstrap_dir, new_record, record)
    return new_record, report


def keep_concurrent_initialize(
    new: InstallRecord, on_disk: InstallRecord, base: InstallRecord | None
) -> InstallRecord:
    """``new`` with any initialize result recorded on disk since ``base`` was read.

    The refresh owns versions, files and pending; ``initialize`` (which may run inside
    a run, without the install lock) owns ``initialized`` and its decline note. A plugin
    initialized on disk but not in ``new`` stays initialized; a decline note on disk
    that ``base`` did not have is kept.
    """
    before = base.plugins if base is not None else {}
    plugins = dict(new.plugins)
    for name, rec in new.plugins.items():
        disk = on_disk.plugins.get(name)
        if disk is None or rec.initialized:
            continue
        if disk.initialized:
            plugins[name] = rec.model_copy(update={"initialized": True, "note": None})
        elif (
            disk.note and not disk.pending and disk.note != getattr(before.get(name), "note", None)
        ):
            plugins[name] = rec.model_copy(update={"note": disk.note})
    return new.model_copy(update={"plugins": plugins})


def _write_keeping_concurrent(
    bootstrap_dir: Path, new_record: InstallRecord, base: InstallRecord | None
) -> InstallRecord:
    """Write ``new_record`` under the record lock onto a fresh read; see above."""
    with record_lock(bootstrap_dir):
        if is_installation(bootstrap_dir):
            new_record = keep_concurrent_initialize(new_record, read_record(bootstrap_dir), base)
        write_record(bootstrap_dir, new_record)
    return new_record


@contextlib.contextmanager
def exclusive(bootstrap_dir: Path) -> Iterator[str | None]:
    """Hold the install lock; yield ``None``, or the id of a run that holds it (not taken).

    A run holds the lock shared for its whole length, so waiting for it would stall the
    command; a concurrent refresh is short, so that is waited for. The wait polls rather
    than blocks: a run that starts while another refresh holds the lock would otherwise
    be waited for too, so each pass looks for one again.
    """
    lock = InstallLock(bootstrap_dir)
    while not lock.try_exclusive():
        holder = RunLock(bootstrap_dir).holder()
        if holder is not None:
            yield holder
            return
        time.sleep(_EXCLUSIVE_POLL)
    try:
        yield None
    finally:
        lock.release()


def judge_versions(
    workspace: Path, record: InstallRecord, found: Sequence[_Component] | None = None
) -> None:
    """Apply only the version rules: raise for an older wheel, emit the editable warnings."""
    found = found_components() if found is None else found
    for message in _plan(record, found, workspace, force=False).warnings:
        emit(Notice("version-warning", message))


def reconcile(
    bootstrap_dir: Path,
    workspace: Path,
    record: InstallRecord | None,
    *,
    force: bool = False,
    strict: bool = True,
    dry_run: bool = False,
    locked: bool = False,
    announce: bool = False,
    found: Sequence[_Component] | None = None,
) -> tuple[InstallRecord, RefreshReport]:
    """Apply the version rules and refresh; return the (possibly new) record and what changed.

    ``record`` is ``None`` for a new installation. ``force`` refreshes every component
    whatever its version (``setup`` and ``refresh``). ``locked`` says the caller already
    holds the install lock; otherwise it is taken only when there is work, the record is
    read again under it, and work another process finished meanwhile is skipped. A run
    holding the lock defers the refresh with a notice. With ``strict`` false a workspace
    that cannot be written warns and the old record is returned; ``announce`` emits what
    the refresh did as notices, for a refresh inside another command. ``found`` is the
    discovered components, when the caller already has them.
    """
    found = found_components() if found is None else found
    plan = _plan(record, found, workspace, force=force)
    for message in plan.warnings:
        emit(Notice("version-warning", message))
    if plan.labs == "both":
        emit(
            Notice(
                "labs-ignored",
                f"{workspace / OLD_LABS} is ignored: the lab-dirs file is now {workspace / LABS}; "
                "move what you still need there and delete the old file",
            )
        )
    if plan.empty:
        return _unchanged(bootstrap_dir, workspace, record, found), RefreshReport()
    if dry_run:
        return _apply(bootstrap_dir, workspace, record, found, plan, dry_run=True)

    def run(
        current: InstallRecord | None, current_plan: _Plan
    ) -> tuple[InstallRecord, RefreshReport]:
        try:
            new_record, report = _apply(
                bootstrap_dir, workspace, current, found, current_plan, dry_run=False
            )
        except (OSError, InstallationError) as exc:
            if strict or current is None:
                raise
            emit(
                Notice(
                    "refresh-failed",
                    f"could not refresh the workspace {workspace} ({exc}); continuing with it as it is",
                )
            )
            return current, RefreshReport()
        if announce:
            _announce(workspace, report)
        return new_record, report

    if locked:
        return run(record, plan)
    with exclusive(bootstrap_dir) as holder:
        if holder is not None:
            emit(Notice("refresh-deferred", f"refresh deferred, run {holder} in progress"))
            return _unchanged(bootstrap_dir, workspace, record, found), RefreshReport()
        current = read_record(bootstrap_dir) if is_installation(bootstrap_dir) else record
        current_plan = _plan(current, found, workspace, force=force)
        if current_plan.empty:
            return _unchanged(bootstrap_dir, workspace, current, found), RefreshReport()
        return run(current, current_plan)


def _unchanged(
    bootstrap_dir: Path,
    workspace: Path,
    record: InstallRecord | None,
    found: Sequence[_Component],
) -> InstallRecord:
    if record is not None:
        return record
    core = found_by_name(found)[CORE_NAME]
    return InstallRecord(
        workspace=encode_workspace(bootstrap_dir, workspace),
        fabricgym=CoreRecord(version=core.running, editable=core.editable),
    )


def notice_uninitialized(record: InstallRecord, found: Sequence[_Component]) -> None:
    """Emit the repeating notice for each installed component whose heavy step has not run.

    A component that declined (its note says why) or whose install is pending gets none.
    """
    for comp in found:
        rec = record.plugins.get(comp.name)
        if comp.spec.initialize is None or rec is None:
            continue
        if not rec.initialized and not rec.pending and rec.note is None:
            emit(
                Notice(
                    "not-initialized",
                    f'{comp.spec.display_name} plugin not initialized, run "fabricgym setup" '
                    "to initialize it",
                )
            )


def initialize(
    bootstrap_dir: Path,
    workspace: Path,
    comp: SetupComponent,
    *,
    announce: Literal["use", "setup"] | None = None,
) -> PluginRecord | None:
    """Run ``comp``'s heavy step once across processes, and record the result.

    Takes ``<state dir>/initialize.lock`` (not the install lock: the step changes no
    shipped file, so it can run inside a run), re-reads the record, and returns at once
    if another process already initialized it. ``announce`` emits a notice before the
    hook runs: ``"use"`` the first-use "doing it now", ``"setup"`` "initializing, this may
    take a while"; ``None`` stays silent. The result is written under the record lock onto a
    fresh read. Returns the component's record, or ``None`` if it is unrecorded or its
    install is pending. An exception from the hook propagates and records nothing.
    """
    if comp.initialize is None:
        return read_record(bootstrap_dir).plugins.get(comp.name)
    state_dir = bootstrap_dir / "plugins" / comp.name
    state_dir.mkdir(parents=True, exist_ok=True)
    with held(state_dir / INITIALIZE_LOCK_FILENAME):
        rec = read_record(bootstrap_dir).plugins.get(comp.name)
        if rec is None or rec.pending:
            return None
        if rec.initialized:
            return rec
        if announce:
            emit(
                Notice(
                    "initializing",
                    f"{comp.display_name} plugin "
                    + (
                        "was not initialized, doing it now"
                        if announce == "use"
                        else "initializing, this may take a while"
                    ),
                )
            )
        ctx = SetupContext(
            component=comp.name,
            bootstrap_dir=bootstrap_dir,
            workspace=workspace,
            files=dict(rec.files),
        )
        done = run_initialize(comp, ctx, rec)
        with record_lock(bootstrap_dir):
            record = read_record(bootstrap_dir)
            current = record.plugins.get(comp.name, rec)
            done = current.model_copy(update={"initialized": done.initialized, "note": done.note})
            write_record(
                bootstrap_dir,
                record.model_copy(update={"plugins": {**record.plugins, comp.name: done}}),
            )
        return done
