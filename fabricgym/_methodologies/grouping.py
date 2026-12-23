"""Experiments: the runs of one methodology grouped, and their slots filled
(docs/site/contributing/design/experiments.md#grouping).

``group_experiments`` sorts a results tree into experiments: one per methodology,
``experiment`` tag and comparability key (``Methodology.run_key``). Each slot
is filled by its policy: ``pick`` chooses one run (the newest finished, unless
told otherwise), ``combine`` chooses every finished run (minus any left out).
Core never merges runs; a combined slot hands all its runs to the report.

Grouping reads manifests, records and event logs only; ``records_fingerprint``
says when the records and logs changed, so a consumer can cache the result.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

import yaml

from fabricgym._methodologies.events import JOURNAL, EventLog, PlanEvent
from fabricgym._methodologies.record import RECORD_FILE
from fabricgym._methodologies.registry import MethodologyRegistry
from fabricgym._methodologies.values import EXPERIMENT_TAG, METHODOLOGY_TAG, Methodology
from fabricgym._reporting.slots import Slot

logger = logging.getLogger(__name__)

Manifest = Mapping[str, Any]


class SelectionError(ValueError):
    """An override that does not fit the group: the message names it.

    Raised by [`Experiment.choose`][fabricgym.methodologies.Experiment.choose].

    Since: v1.0.0
    """


class _RunLike(Protocol):
    run_id: str
    manifest: dict | None
    state: str


@dataclass(frozen=True)
class ExperimentRun:
    """One run of an experiment, as grouping reads it from the run's manifest.

    Listed in [`Experiment.members`][fabricgym.methodologies.Experiment.members],
    and in each slot's ``candidates`` and ``others``. It carries only what
    grouping needs; read the run itself through its id.

    Since: v1.0.0
    """

    run_id: str
    """The run's directory name."""
    state: str
    """``live``, ``finished`` or ``incomplete``, as the run's entry reports."""
    started: str
    """The run's start as ISO 8601, from its manifest; ``""`` when it has none."""

    @property
    def finished(self) -> bool:
        """Whether the run finished."""
        return self.state == "finished"


@dataclass(frozen=True)
class FilledSlot:
    """One slot of an experiment with the runs that can fill it.

    Listed in [`Experiment.slots`][fabricgym.methodologies.Experiment.slots].
    The slot's policy decides which of its candidates the default run set
    takes; [`Experiment.choose`][fabricgym.methodologies.Experiment.choose]
    overrides that.

    Since: v1.0.0
    """

    slot: Slot
    """The slot, as the methodology declares it."""
    candidates: tuple[ExperimentRun, ...]
    """Finished runs that fit the slot, newest first."""
    others: tuple[ExperimentRun, ...] = ()
    """Live or incomplete runs that fit the slot: listed, never chosen."""

    def default(self) -> list[str]:
        """Run ids chosen when nothing overrides: the newest for a pick slot, all for a combine slot."""
        ids = [m.run_id for m in self.candidates]
        return ids[:1] if self.slot.policy == "pick" else ids


@dataclass(frozen=True)
class _Group:
    """One experiment's runs from manifests alone, before records attach a plan."""

    name: str | None
    label: str
    key: str  # stable, URL-safe: a hash of the name and identity
    slots: tuple[FilledSlot, ...]
    unslotted: tuple[ExperimentRun, ...] = ()
    members: tuple[ExperimentRun, ...] = field(default=())  # every run, newest first


def _choose(
    slots: tuple[FilledSlot, ...], picks: Mapping[str, str] | None, drops: Iterable[str]
) -> list[str]:
    """``Experiment.choose``: see there."""
    picks = dict(picks or {})
    drops = set(drops)
    by_id = {f.slot.id: f for f in slots}
    for slot_id, run_id in picks.items():
        filled = by_id.get(slot_id)
        if filled is None:
            raise SelectionError(f"this group has no slot {slot_id!r}")
        if filled.slot.policy != "pick":
            raise SelectionError(
                f"slot {slot_id!r} is a combine slot: leave runs out with drop, not pick"
            )
        if run_id not in {m.run_id for m in filled.candidates}:
            raise SelectionError(f"run {run_id!r} is not a finished candidate of slot {slot_id!r}")
    combined = {m.run_id for f in slots if f.slot.policy == "combine" for m in f.candidates}
    picked = {m.run_id for f in slots if f.slot.policy == "pick" for m in f.candidates}
    for run_id in drops:
        if run_id in picked:
            raise SelectionError(
                f"run {run_id!r} fills a pick slot: choose another run with pick, not drop"
            )
        if run_id not in combined:
            raise SelectionError(
                f"run {run_id!r} is not a finished run of a combine slot in this group"
            )
    chosen: list[str] = []
    for filled in slots:
        if filled.slot.policy == "pick":
            chosen += [picks[filled.slot.id]] if filled.slot.id in picks else filled.default()
        else:
            chosen += [i for i in filled.default() if i not in drops]
    return chosen


def _started(manifest: Manifest) -> str:
    timing = manifest.get("timing") or {}
    return str(timing.get("start_time") or manifest.get("timestamp") or "")


def _key(name: str | None, identity: str) -> str:
    return hashlib.sha256(f"{name}\0{identity}".encode()).hexdigest()[:12]


def _buckets(
    methodology: Methodology, runs: Iterable[_RunLike]
) -> dict[tuple[str | None, str], list[tuple[_RunLike, Slot | None]]]:
    """The runs of one methodology by (``experiment`` tag, comparability key)."""
    buckets: dict[tuple[str | None, str], list[tuple[_RunLike, Slot | None]]] = {}
    for r in runs:
        manifest = r.manifest
        assert manifest is not None
        tags = manifest.get("tags") or {}
        if tags.get(METHODOLOGY_TAG) != methodology.id:
            continue
        try:
            identity = methodology.run_key(manifest)
            if identity is None:
                continue
            slot = methodology.slot(manifest)
        except Exception as exc:  # noqa: BLE001 - one run must not take the methodology down
            logger.warning(
                "methodology %r could not read run %r: %s", methodology.id, r.run_id, exc
            )
            continue
        name = tags.get(EXPERIMENT_TAG)
        buckets.setdefault((str(name) if name else None, str(identity)), []).append((r, slot))
    return buckets


def _ordered(methodology: Methodology, identity: str, slots: Iterable[Slot]) -> list[Slot]:
    slots = list(slots)
    try:
        return sorted(slots, key=lambda s: (s.order, s.id))
    except TypeError as exc:
        # One methodology's mixed-type orders must not take the runs list down.
        logger.warning(
            "methodology %r group %r: slot orders do not compare (%s); sorting by id",
            methodology.id,
            identity,
            exc,
        )
        return sorted(slots, key=lambda s: s.id)


def _group(
    methodology: Methodology,
    name: str | None,
    identity: str,
    members: list[tuple[_RunLike, Slot | None]],
) -> _Group:
    def member(r: _RunLike) -> ExperimentRun:
        assert r.manifest is not None
        return ExperimentRun(r.run_id, r.state, _started(r.manifest))

    def newest_first(items: list[ExperimentRun]) -> tuple[ExperimentRun, ...]:
        return tuple(sorted(items, key=lambda m: (m.started, m.run_id), reverse=True))

    slots: dict[str, Slot] = {}
    by_slot: dict[str, list[ExperimentRun]] = {}
    unslotted: list[ExperimentRun] = []
    for r, slot in members:
        if slot is None:
            unslotted.append(member(r))
            continue
        slots.setdefault(slot.id, slot)
        by_slot.setdefault(slot.id, []).append(member(r))
    filled = tuple(
        FilledSlot(
            slot,
            newest_first([m for m in by_slot[slot.id] if m.finished]),
            newest_first([m for m in by_slot[slot.id] if not m.finished]),
        )
        for slot in _ordered(methodology, identity, slots.values())
    )
    everyone = newest_first([member(r) for r, _ in members])
    newest = max(members, key=lambda pair: (_started(pair[0].manifest or {}), pair[0].run_id))[0]
    try:
        label = methodology.label(newest.manifest or {})
    except Exception as exc:  # noqa: BLE001 - a label must not take the group down
        logger.warning("methodology %r could not label a group: %s", methodology.id, exc)
        label = identity
    return _Group(
        name=name,
        label=label,
        key=_key(name, identity),
        slots=filled,
        unslotted=newest_first(unslotted),
        members=everyone,
    )


@dataclass(frozen=True)
class ExperimentSetup:
    """What an experiment's record sets up: the target, the preset it came from,
    its parameters and the impairments every run applies.

    Read from the record as written, for a viewer to show; it is not validated
    against the methodology (``fabricgym experiment check`` does that). Found on
    [`Experiment.setup`][fabricgym.methodologies.Experiment.setup].

    Since: v1.0.0
    """

    target: str
    """The deployed topology the experiment runs against."""
    preset: str | None
    """The name of the methodology preset the record was created from, if any."""
    params: Mapping[str, Any]
    """The methodology's parameters, as the record holds them."""
    impairments: tuple[Mapping[str, Any], ...]
    """The impairments every run of the experiment applies, as the record holds them."""
    run_args: tuple[str, ...]
    """Extra ``fabricgym run`` arguments every run gets."""
    path: Path | None = None
    """The record file, ``<results root>/experiments/<name>/experiment.yaml``.

    It may be edited until the experiment's first run, then
    ``fabricgym experiment validate`` checks it again; the first run freezes it.
    ``None`` only for a setup built by hand."""


@dataclass(frozen=True)
class Experiment:
    """One experiment: the runs carrying one ``experiment`` tag, one methodology tag
    and one comparability key, with the record's plan attached.

    Derived from the results tree by
    [`group_experiments`][fabricgym.methodologies.group_experiments]; nothing
    here is stored. Design: https://keysight.github.io/fabricgym/contributing/design/experiments.html#experiment

    Since: v1.0.0
    """

    name: str
    """The experiment's name: its ``experiment`` tag and record directory."""
    methodology: Methodology | None
    """The installed methodology, or None when it is not installed."""
    methodology_id: str
    """The methodology's id, from the runs' tags or the record."""
    identity: str
    """The comparability key; ``""`` for a record with no runs."""
    key: str
    """A stable, URL-safe hash of the name and identity."""
    label: str
    """A short description of the experiment, from the methodology."""
    slots: tuple[FilledSlot, ...]
    """The slots in order, each with its candidate runs, plus an empty slot for each planned id no run fills."""
    planned: tuple[str, ...] | None
    """The slot ids the latest plan event named; None when there is no plan for this key."""
    plan_complete: bool
    """Whether the plan says nothing more will be added to ``planned``."""
    members: tuple[ExperimentRun, ...]
    """Every run, newest first."""
    unslotted: tuple[ExperimentRun, ...]
    """Runs the methodology reads into no slot."""
    has_record: bool
    """Whether an experiment record exists for this name and methodology."""
    setup: ExperimentSetup | None = None
    """What the record sets up; None when there is no record."""

    @property
    def start(self) -> str:
        """The earliest run's start as ISO 8601; ``""`` while there are no runs."""
        return min((m.started for m in self.members if m.started), default="")

    @property
    def status(self) -> Literal["created", "running", "failed", "partial", "complete"]:
        """Where the experiment stands.

        ``created`` has a record and no runs; ``running`` has a live run;
        ``failed`` has an incomplete newest run; ``partial`` has a plan with
        slots still unfilled (or not marked complete); ``complete`` otherwise.
        """
        if self.has_record and not self.members:
            return "created"
        if any(m.state == "live" for m in self.members):
            return "running"
        if self.members and self.members[0].state == "incomplete":
            return "failed"
        if self.planned is None:
            return "complete"
        filled = {f.slot.id for f in self.slots if f.candidates}
        if self.plan_complete and all(s in filled for s in self.planned):
            return "complete"
        return "partial"

    def choose(
        self, picks: Mapping[str, str] | None = None, drops: Iterable[str] = ()
    ) -> list[str]:
        """The run set: each slot's chosen runs, in slot order, newest first within a slot.

        Args:
            picks: Maps a pick slot's id to another of its finished
                candidates' run ids, replacing the default (the newest).
            drops: Run ids to leave out of combine slots.

        Returns:
            The chosen run ids.

        Raises:
            SelectionError: If a pick or drop does not fit the group.
        """
        return _choose(self.slots, picks, drops)


@dataclass(frozen=True)
class _Record:
    methodology_id: str
    name: str
    created: str
    plan: PlanEvent | None
    setup: ExperimentSetup


def _setup(data: Mapping[str, Any], path: Path) -> ExperimentSetup:
    preset = data.get("preset")
    return ExperimentSetup(
        target=str(data.get("target", "")),
        preset=None if preset is None else str(preset),
        params=dict(data.get("params") or {}),
        impairments=tuple(dict(i) for i in data.get("impairments") or ()),
        run_args=tuple(str(a) for a in data.get("run_args") or ()),
        path=path,
    )


def _read_records(root: Path) -> list[_Record]:
    """Every readable record under ``root``. A bad one is logged and skipped:
    a viewer must not fail, or touch the target, over one experiment."""
    found: list[_Record] = []
    for path in sorted((root / "experiments").glob(f"*/{RECORD_FILE}")):
        try:
            data = yaml.safe_load(path.read_text())
            methodology_id, name = str(data["methodology"]), str(data["experiment"])
            created = data["created"]
            created = created.isoformat() if hasattr(created, "isoformat") else str(created)
            setup = _setup(data, path)
        except Exception as exc:  # noqa: BLE001 - one bad record must not take the page down
            logger.warning("skipping experiment record %s: %s", path, exc)
            continue
        try:
            plan = EventLog(path.parent / JOURNAL).latest_plan()
        except Exception as exc:  # noqa: BLE001 - an unreadable log leaves the plan unknown
            logger.warning("ignoring the event log of experiment %r: %s", name, exc)
            plan = None
        found.append(_Record(methodology_id, name, created, plan, setup))
    return found


def records_fingerprint(results_root: Path) -> Hashable:
    """A value that changes when any experiment record or event log under the results root does.

    It covers the record and event journal of every experiment: adding,
    removing or modifying one changes it. Compare it for equality only, e.g.
    to cache the result of
    [`group_experiments`][fabricgym.methodologies.group_experiments]. A root
    with no experiments has a fingerprint too.

    Args:
        results_root: The results root, as passed to ``group_experiments``.

    Returns:
        An opaque hashable value.

    Since: v1.0.0
    """
    stamp = []
    for name in (RECORD_FILE, JOURNAL):
        for path in sorted((results_root / "experiments").glob(f"*/{name}")):
            try:
                st = path.stat()
            except OSError:
                continue
            stamp.append((str(path), st.st_mtime_ns, st.st_size))
    return tuple(stamp)


def _unfilled(planned: Iterable[str], slots: tuple[FilledSlot, ...]) -> tuple[FilledSlot, ...]:
    """``slots`` followed by an empty slot, labelled with its id, for each planned id with none."""
    have = {f.slot.id for f in slots}
    return slots + tuple(
        FilledSlot(Slot(i, i, "pick"), ()) for i in dict.fromkeys(planned) if i not in have
    )


def group_experiments(
    registry: MethodologyRegistry, runs: Iterable[_RunLike], root: Path
) -> list[Experiment]:
    """Every experiment in the results tree at ``root``.

    One per (``experiment`` tag, methodology, comparability key) among ``runs``
    (runs with no experiment tag belong to none; a run naming an uninstalled
    methodology is grouped by the two tags alone, without slots), plus a
    ``created`` experiment for each record that no run matches. A record's
    newest plan event attaches to the experiment of the same methodology and
    name whose key is the event's. Experiments with no start come first (newest
    record first), then the rest by start, newest first.

    A record or event log that cannot be read is logged and skipped.

    Args:
        registry: The installed methodologies; see
            [`discover_methodologies`][fabricgym.methodologies.discover_methodologies].
        runs: The run entries to group, e.g. the
            [`RunEntry`][fabricgym.runs.RunEntry] values of
            [`QueryService.entries`][fabricgym.runs.QueryService.entries]; any
            objects with ``run_id``, ``manifest`` and ``state`` work. Runs
            without a manifest are ignored.
        root: The results root holding the ``experiments`` directory.

    Returns:
        The experiments, newest first.

    Since: v1.0.0
    """
    runs = [r for r in runs if r.manifest is not None]
    records = {(r.methodology_id, r.name): r for r in _read_records(root)}
    found: list[Experiment] = []
    seen: set[tuple[str, str]] = set()

    for methodology in registry.all():
        for (name, identity), members in _buckets(methodology, runs).items():
            if name is None:
                continue
            group = _group(methodology, name, identity, members)
            record = records.get((methodology.id, name))
            plan = record.plan if record and record.plan and record.plan.key == identity else None
            seen.add((methodology.id, name))
            found.append(
                Experiment(
                    name=name,
                    methodology=methodology,
                    methodology_id=methodology.id,
                    identity=identity,
                    key=group.key,
                    label=group.label,
                    slots=_unfilled(plan.slots, group.slots) if plan else group.slots,
                    planned=plan.slots if plan else None,
                    plan_complete=plan.complete if plan else False,
                    members=group.members,
                    unslotted=group.unslotted,
                    has_record=record is not None,
                    setup=record.setup if record else None,
                )
            )

    installed = set(registry.names())
    orphans: dict[tuple[str, str], list[ExperimentRun]] = {}
    for r in runs:
        assert r.manifest is not None
        tags = r.manifest.get("tags") or {}
        methodology_id, name = tags.get(METHODOLOGY_TAG), tags.get(EXPERIMENT_TAG)
        if not methodology_id or not name or methodology_id in installed:
            continue
        orphans.setdefault((str(methodology_id), str(name)), []).append(
            ExperimentRun(r.run_id, r.state, _started(r.manifest))
        )
    for (methodology_id, name), orphaned in orphans.items():
        seen.add((methodology_id, name))
        found.append(
            Experiment(
                name=name,
                methodology=None,
                methodology_id=methodology_id,
                identity="",
                key=_key(name, ""),
                label=name,
                slots=(),
                planned=None,
                plan_complete=False,
                members=tuple(sorted(orphaned, key=lambda m: (m.started, m.run_id), reverse=True)),
                unslotted=(),
                has_record=(methodology_id, name) in records,
                setup=records[(methodology_id, name)].setup
                if (methodology_id, name) in records
                else None,
            )
        )

    created: dict[str, str] = {}
    for (methodology_id, name), record in records.items():
        if (methodology_id, name) in seen:
            continue
        plan = record.plan
        key = _key(name, "")
        created[key] = record.created
        found.append(
            Experiment(
                name=name,
                methodology=registry.get(methodology_id) if methodology_id in installed else None,
                methodology_id=methodology_id,
                identity="",
                key=key,
                label=name,
                slots=_unfilled(plan.slots, ()) if plan else (),
                planned=plan.slots if plan else None,
                plan_complete=plan.complete if plan else False,
                members=(),
                unslotted=(),
                has_record=True,
                setup=record.setup,
            )
        )

    fresh = sorted(
        (e for e in found if not e.start),
        key=lambda e: (created.get(e.key, ""), e.key),
        reverse=True,
    )
    started = sorted((e for e in found if e.start), key=lambda e: (e.start, e.key), reverse=True)
    return fresh + started
