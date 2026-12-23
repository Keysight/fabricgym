"""The experiment's event log, `experiment.jsonl` (docs/site/contributing/design/experiments.md#record)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from fabricgym._methodologies.record import LoadedExperiment, RecordError, freeze

JOURNAL = "experiment.jsonl"


def utc_stamp() -> str:
    """Now, in the one UTC spelling every event in the log uses."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class PlanEvent:
    slots: tuple[str, ...]
    complete: bool
    key: str
    """The comparability key the plan was made under, so a viewer attaches
    the planned slots only to the group with that key."""


class EventLog:
    def __init__(self, path: Path) -> None:
        self.path = path

    def append(self, event: str, **fields: Any) -> None:
        line = json.dumps({"at": utc_stamp(), "event": event, **fields})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def _events(self) -> Iterator[tuple[int, dict[str, Any]]]:
        if not self.path.is_file():
            return
        for number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RecordError(f"{self.path}:{number}: not JSON: {exc}") from None
            if not isinstance(event, dict):
                raise RecordError(f"{self.path}:{number}: not a JSON object")
            yield number, event

    def _malformed(self, number: int, event: dict[str, Any], exc: Exception) -> RecordError:
        return RecordError(f"{self.path}:{number}: malformed {event.get('event')!r} event: {exc!r}")

    def first_start_sha256(self) -> str | None:
        """The record hash in the first `start` event: what locks the record."""
        for number, event in self._events():
            if event.get("event") == "start":
                try:
                    return str(event["sha256"])
                except KeyError as exc:
                    raise self._malformed(number, event, exc) from None
        return None

    def latest_plan(self) -> PlanEvent | None:
        latest = None
        for number, event in self._events():
            if event.get("event") == "plan":
                try:
                    latest = PlanEvent(tuple(event["slots"]), bool(event["complete"]), event["key"])
                except (KeyError, TypeError) as exc:
                    raise self._malformed(number, event, exc) from None
        return latest


def journal(loaded: LoadedExperiment) -> EventLog:
    """The experiment's event log, beside its record."""
    return EventLog(loaded.directory / JOURNAL)


def edited_after_first_run(loaded: LoadedExperiment) -> str | None:
    """Why the record is locked, or None.

    The first `start` is taken after freezing, so an untouched frozen record
    matches it, and a record edited before its first run is not locked."""
    first = journal(loaded).first_start_sha256()
    if first is None or first == loaded.sha256:
        return None
    return (
        f"experiment {loaded.name!r} was edited after its first run; its record no "
        "longer matches the run that froze it. Create a new experiment to change it"
    )


def freeze_on_first_run(loaded: LoadedExperiment, resolved: BaseModel) -> LoadedExperiment:
    """Before the first `start`, write the resolved params into the record and return it
    re-read; afterwards the record is already frozen and is returned as it is."""
    if journal(loaded).first_start_sha256() is not None:
        return loaded
    return freeze(loaded, resolved)
