"""Callable-side artifact API for ``trials.run()``.

A trial callable that declares one parameter receives a
:class:`TrialContext` and can hand FabricGym files it produced —
per-trial CSVs from a traffic engine, raw captures — without knowing
where the run's results live. Saved files come back as
:class:`ArtifactHandle` objects on ``TrialRunResult.artifacts``, so the
test that produced them reads them back by name rather than by path.

Files are written to a staging directory owned by ``CallbackRunner``
(see its docstring for the lifetime rule) and referenced from the
manifest by absolute path; nothing is copied or relocated.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fabricgym._application.exceptions import WorkloadError

if TYPE_CHECKING:
    from fabricgym._application.impairments.session import ImpairmentHandle

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class ArtifactHandle:
    """A saved trial artifact. ``path`` is a read-only escape hatch.

    Returned by [`TrialContext.save_artifact`][fabricgym.trials.TrialContext]
    and ``attach_artifact`` inside a trial, and again on
    [`TrialRunResult.artifacts`][fabricgym.trials.TrialRunResult] once
    ``trials.run`` returns, so a test reads back what its trials produced by
    name. Read through ``read_bytes`` or ``read_dataframe`` rather than
    opening ``path`` yourself; the file is referenced, never copied, and
    stays where the run left it.

    Since: v1.0.0
    """

    name: str
    """The artifact name given at save time, unique within the run; the
    file's stem and the key in ``TrialRunResult.artifacts``."""
    path: Path
    """Absolute path to the file: in the run's ``artifacts/`` directory,
    a staging directory, or wherever an attached file already was. Its
    suffix records the payload type (``.bin``, ``.txt``, ``.json``,
    ``.csv``, or the attached file's own)."""

    def read_bytes(self) -> bytes:
        """Return the file's raw contents, whatever its type."""
        return self.path.read_bytes()

    def read_dataframe(self) -> Any:
        """Load a ``.csv`` artifact as a pandas DataFrame.

        Raises:
            ValueError: If the artifact is not tabular.
        """
        if self.path.suffix != ".csv":
            raise ValueError(
                f"artifact {self.name!r} is not tabular ({self.path.suffix}); use read_bytes()"
            )
        import pandas as pd

        return pd.read_csv(self.path)


@dataclass
class TrialContext:
    """Handed to trial callables that accept a parameter.

    ``repetition`` is the 0-based index of the trial in progress. Names
    must be unique across the whole run, so per-trial artifacts build
    their name from ``repetition`` (``f"probe-rep{ctx.repetition}"``).

    Since: v1.0.0
    """

    artifacts_dir: Path
    """Directory ``save_artifact`` writes into, shared by every repetition
    of the run: the run's ``artifacts/`` directory when storage preallocated
    one, else the ``artifact_staging_dir`` passed to ``trials.run`` or a
    temp directory that outlives the run. Files written here directly are
    not recorded; go through ``save_artifact`` or ``attach_artifact``."""
    repetition: int
    """0-based index of the trial in progress; updated by the runner before
    each call, so read it inside the trial rather than caching it."""
    plugin_dir: Path | None = None
    """Private per-run namespace: ``<run_dir>/plugins/<qualified_name>/``.

    Mirrors ``RuntimeContext.plugin_dir`` for callable-driven runs. Use it
    for files FabricGym itself does not consume — provenance dumps (the
    resolved engine request), debug snapshots, engine-internal logs — and
    ``artifacts_dir`` for anything the reporting layer reads.

    None unless the run's storage could preallocate a run directory (an
    in-memory repository cannot). Write to it only after a None check, or
    require filesystem storage and say so.
    """

    impairments: "Mapping[str, ImpairmentHandle]" = field(default_factory=dict)
    """Manual impairments declared for this run, by name: ``ctx.impairments[name].inject()``
    and ``.restore()``, or several at once with [`inject_together`][fabricgym.impairments.inject_together]
    and [`restore_together`][fabricgym.impairments.restore_together]. Empty unless the run
    declared impairments without a trigger."""

    _handles: dict[str, ArtifactHandle] = field(default_factory=dict, init=False, repr=False)

    @property
    def handles(self) -> dict[str, ArtifactHandle]:
        """Everything saved so far this run, by name (a copy)."""
        return dict(self._handles)

    def _reserve(self, name: str) -> None:
        """Validate a name and confirm it is unused. Registers nothing.

        Separate from registration so a payload that fails to serialize
        leaves the name free rather than burning it on a file that was
        never written.
        """
        if not _NAME_RE.fullmatch(name):
            raise WorkloadError(f"invalid artifact name {name!r}")
        if name in self._handles:
            raise WorkloadError(
                f"artifact {name!r} already saved this run; "
                "use ctx.repetition to build per-repetition names"
            )

    def save_artifact(self, name: str, data: Any) -> ArtifactHandle:
        """Persist ``data`` as an artifact of this run.

        Args:
            name: Artifact name, matching ``^[A-Za-z0-9][A-Za-z0-9._-]*$``
                and unique across the run. Becomes the filename stem.
            data: The payload, whose type picks the extension —
                ``bytes`` -> ``<name>.bin``;
                ``str`` -> ``<name>.txt`` (UTF-8);
                a mapping or list/tuple -> ``<name>.json`` (indented);
                a pandas DataFrame -> ``<name>.csv`` (no index column).

        Raises:
            WorkloadError: On an invalid or already-used name, a payload
                of an unsupported type, or a mapping/list that is not
                JSON-serializable.
        """
        self._reserve(name)
        if isinstance(data, (bytes, bytearray)):
            path = self.artifacts_dir / f"{name}.bin"
            path.write_bytes(bytes(data))
        elif isinstance(data, str):
            path = self.artifacts_dir / f"{name}.txt"
            path.write_text(data)
        elif isinstance(data, (Mapping, list, tuple)):
            path = self.artifacts_dir / f"{name}.json"
            try:
                # Fails loudly on numpy scalars rather than writing a file
                # the manifest layer would choke on later.
                payload = json.dumps(data, indent=2)
            except TypeError as exc:
                raise WorkloadError(f"artifact {name!r} is not JSON-serializable: {exc}") from exc
            path.write_text(payload + "\n")
        else:  # duck-typed DataFrame
            to_csv = getattr(data, "to_csv", None)
            if to_csv is None:
                raise WorkloadError(
                    f"unsupported artifact payload {type(data).__name__}; "
                    "pass bytes, str, a mapping/list, or a pandas DataFrame"
                )
            path = self.artifacts_dir / f"{name}.csv"
            to_csv(path, index=False)
        handle = ArtifactHandle(name=name, path=path)
        self._handles[name] = handle
        return handle

    def attach_artifact(self, name: str, path: Path) -> ArtifactHandle:
        """Register a file this run already wrote, instead of writing one.

        For payloads produced out of band, where ``save_artifact`` would
        mean writing the bytes a second time under an extension it chose:
        an engine's own provenance dump written before the run started, a
        capture a tool produced itself. The file is referenced, never
        copied or moved — the same contract saved artifacts reach the
        manifest under.

        The file must already exist. A manifest entry pointing at nothing
        is silent at write time and only shows up much later, when
        someone goes looking for the artifact, so it is refused here.

        Location and lifetime stay the caller's. Write into
        ``artifacts_dir`` or ``plugin_dir`` first if the file should live
        and die with the run: a path in temp space survives on a
        workstation and disappears with a container.

        Raises:
            WorkloadError: On an invalid or already-used name, or a path
                that does not exist or is not a regular file.
        """
        self._reserve(name)
        resolved = Path(path)
        if not resolved.exists():
            raise WorkloadError(f"artifact {name!r}: {resolved} does not exist")
        if not resolved.is_file():
            raise WorkloadError(f"artifact {name!r}: {resolved} is not a file")
        handle = ArtifactHandle(name=name, path=resolved)
        self._handles[name] = handle
        return handle
