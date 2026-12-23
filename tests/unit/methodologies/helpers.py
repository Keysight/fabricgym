"""Shared helpers for the methodology tests: a minimal methodology and a fake CLI."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from fabricgym import methodologies as ex
from fabricgym import reporting
from tests.unit.methodologies.conftest import add_run


class FakeFabricgym:
    """Stands in for `python -m fabricgym …`: a `run` writes one finished run
    carrying the --tags it was given (optionally mangled), a `results generate`
    succeeds. Records every call."""

    def __init__(self, root: Path, *, rc=0, runs_per_step=1, mangle=None, foreign=None):
        self.root, self.rc, self.runs_per_step, self.mangle = root, rc, runs_per_step, mangle
        self.foreign = foreign  # tags of a run someone else finishes during each step
        self.calls: list = []
        self.n = 0

    def __call__(self, argv, cwd, log, env):
        self.calls.append((list(argv), cwd, env))
        log.write_text("output\n")
        if argv[0] == "run":
            tags = dict(kv.split("=", 1) for kv in argv[argv.index("--tags") + 1].split(","))
            if self.mangle:
                tags = self.mangle(tags)
            if self.foreign is not None:
                self.n += 1
                add_run(self.root, f"2026-10-13T00-00-{self.n:02d}", self.foreign(tags))
            for _ in range(self.runs_per_step if self.rc == 0 else 0):
                self.n += 1
                add_run(self.root, f"2026-10-13T00-00-{self.n:02d}", tags)
        return self.rc


class P(BaseModel):
    n: int = 1


def make_slot(i="a"):
    return reporting.Slot(i, f"Slot {i}", "pick", (1,))


def make_methodology(**kw):
    base = {
        "id": "test.exp",
        "title": "Test",
        "params": P,
        "key": lambda p, t: "k",
        "run_key": lambda m: "k",
        "slot": lambda m: make_slot(),
        "label": lambda m: "label",
        "plan": lambda p, f, d: ex.Next((), complete=True),
    }
    base.update(kw)
    return ex.Methodology(**base)
