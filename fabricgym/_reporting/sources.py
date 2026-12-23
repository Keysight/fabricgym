"""Source registry: named builders that turn one experiment run into a DataFrame.

A source is a builder function plus the metadata a report (or an
installed workload plugin) needs to consume it: its grain (one row set
per run, per run with rows per trial, or per report), an optional
schema a produced frame must conform to, the roles it provides for
other sources to find it by, and the roles/tables it itself needs before it can build.
``SourceRegistry`` is the named collection those specs live in; core
canonical tables register into ``default_source_registry`` in
``tables.py``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

import pandas as pd

from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.requirements import Requirement, UnplacedRequirementError
from fabricgym._reporting.schema import TableSchema

if TYPE_CHECKING:
    # Deferred to break the import cycle: roles.py imports SourceRegistry
    # from this module at runtime, so this module can only see RoleBinding
    # under TYPE_CHECKING (postponed annotations mean it's never evaluated
    # at runtime — see `from __future__ import annotations` above).
    from fabricgym._reporting.roles import RoleBinding


class UnknownSourceError(ValueError):
    """Raised when a name is requested that no registered source has."""


class DuplicateSourceError(ValueError):
    """Raised when a source name is registered more than once."""


@dataclass(frozen=True)
class Need:
    """One table a source's builder needs before it can run.

    ``name`` picks a specific source or role by its full dotted name. A
    report that reads another namespace's data names that namespace's role
    directly, which is exact where a match on the role's last segment would
    be ambiguous across publishers.

    ``resolve.py`` satisfies these before calling the builder and hands
    the resolved frames over as ``needed`` (see ``NeedingBuilder``), keyed
    by the need's ``name``. A need that resolves to nothing — no
    provider installed, or a provider with no data for this run — is
    handled per its own declaration:

    - ``optional=True, on_missing="null_columns"``: the builder is called
      with ``None`` for that key and emits its dependent columns as nulls,
      which a table renders as an em dash.
    - ``optional=True, on_missing="empty"``: the source yields no frame at
      all, degrading the elements bound to it instead of publishing rows
      with holes in them.
    - ``optional=False``: the source declared it cannot build without the
      need, so it likewise yields no frame.

    Needs are satisfied one level deep: a needed provider is built
    without its own needs. Nothing declares a second level today, and
    resolving transitively would need cycle detection to be safe.

    Since: v1.0.0
    """

    name: str
    """Full dotted name of the source or role needed, e.g.
    ``fabricgym.interface_rates``."""
    optional: bool = True
    """True: the source can still build when the need resolves to nothing,
    as ``on_missing`` says. False: the source yields no frame without it."""
    on_missing: Literal["null_columns", "empty"] = "null_columns"
    """What an unresolved optional need does: ``null_columns`` calls the
    builder with ``None`` for it, ``empty`` yields no frame. Ignored when
    ``optional`` is False."""


NeedFrames = Mapping[str, pd.DataFrame | None]
"""The frames a needing builder's declared needs resolved to, by need name."""


class Builder(Protocol):
    """A source builder that needs nothing but the run's loader."""

    def __call__(self, loader: RunDataLoader, /) -> pd.DataFrame | None: ...


class RunSetBuilder(Protocol):
    """A ``grain="run_set"`` source builder: one frame over every run of a report.

    ``frame(loader, name)`` resolves the per-run source ``name`` for the run
    that ``loader`` belongs to, through the same resolution (and the same
    eligibility) as any binding, or returns None when it does not resolve.
    That is how a run-set source composes per-run sources instead of
    re-reading run directories.
    """

    def __call__(
        self,
        loaders: Sequence[RunDataLoader],
        /,
        *,
        frame: Callable[[RunDataLoader, str], pd.DataFrame | None],
    ) -> pd.DataFrame | None: ...


class NeedingBuilder(Protocol):
    """A source builder that consumes the frames its ``needs`` resolved to.

    The keyword is how a builder receives already-resolved needs without
    reaching into a registry itself: ``resolve.py`` owns resolution, the
    builder owns the join. A non-empty ``SourceSpec.needs`` is what
    declares a builder to be this protocol rather than ``Builder`` — the
    two are structurally indistinguishable to a caller holding only the
    function, which is why the declaration has to carry it.
    """

    def __call__(self, loader: RunDataLoader, /, *, needed: NeedFrames) -> pd.DataFrame | None: ...


@dataclass(frozen=True)
class SourceSpec:
    """A named builder over a run, plus its grain, schema, roles and needs.

    ``grain="run_set"`` makes it a builder over every run of a report
    (``RunSetBuilder``): built once, judged once, and handed to each chart
    as one frame rather than one per run.

    Since: v1.0.0
    """

    name: str
    """Qualified ``publisher.stem`` name charts bind to with ``source=``.
    Core's are ``fabricgym.*``; a plugin's prefix is what makes its
    sources eligible for runs of its workload. Unique in a registry."""
    builder: Builder | NeedingBuilder | RunSetBuilder
    """Function that builds the frame, or returns None when the run has no
    data for it. Its signature follows ``grain`` and ``needs``: a
    ``RunSetBuilder`` for ``run_set``, a ``NeedingBuilder`` when ``needs``
    is non-empty, else a ``Builder``."""
    grain: Literal["run", "trial", "run_set"] = "run"
    """What one built frame covers: one run (``run``, the default), a run
    with rows per trial (``trial``), or every run of a report at once
    (``run_set``). ``trial`` is a declaration about the frame's rows, not
    checked: ``run`` and ``trial`` build and validate the same way and are
    shown in catalogs and the SQL workspace; ``run_set`` changes how it is built
    and cannot declare ``needs`` or ``provides``."""
    schema: TableSchema | None = None
    """Contract each built frame is validated against; a violation degrades
    the elements bound to the source. None: frames are not validated."""
    provides: list[RoleBinding] = field(default_factory=list)
    """Roles this source fills, each optionally through an adapter."""
    needs: list[Need] = field(default_factory=list)
    """Other tables resolved before the builder runs and passed to it as
    ``needed``. Non-empty makes the builder a ``NeedingBuilder``."""
    requirements: list[Requirement] = field(default_factory=list)
    """Validity rules the source carries to every chart bound to it (only
    those reading a column a requirement names, when it names any). Each
    must state its own scope, since a source is not placed in a report."""
    description: str = ""
    """What the source's rows are, for the docs site's catalog and seam pages."""

    def __post_init__(self) -> None:
        if self.grain == "run_set" and (self.needs or self.provides):
            raise ValueError(
                f"source {self.name!r}: a run_set source cannot declare needs or provide "
                "roles, which resolve per run; read per-run sources through its frame "
                "callback instead"
            )
        for requirement in self.requirements:
            if requirement.scope is None:
                raise UnplacedRequirementError(
                    f"source {self.name!r}: requirement {requirement.statement!r} has no "
                    "scope; a source's requirements are not placed in a report, so each "
                    "must state its own"
                )


class SourceRegistry:
    """A named collection of ``SourceSpec``, keyed by qualified name.

    ``generate()`` and ``check()`` take one as ``source_registry=``. A test
    builds a fresh one and registers only the sources it needs, so another
    installed plugin's sources cannot change the result.

    Example:
        ```python
        from fabricgym import reporting

        registry = reporting.SourceRegistry()
        assert registry.names() == []
        ```

    Since: v1.0.0
    """

    def __init__(self) -> None:
        self._specs: dict[str, SourceSpec] = {}

    def register(self, spec: SourceSpec) -> None:
        """Add ``spec``; raises ``DuplicateSourceError`` if its name is taken."""
        if spec.name in self._specs:
            raise DuplicateSourceError(f"source {spec.name!r} is already registered")
        self._specs[spec.name] = spec

    def get(self, name: str) -> SourceSpec:
        """The spec registered as ``name``; raises ``UnknownSourceError`` naming the registered ones."""
        try:
            return self._specs[name]
        except KeyError:
            raise UnknownSourceError(
                f"unknown source {name!r}; registered: {sorted(self._specs)}"
            ) from None

    def names(self) -> list[str]:
        """The registered source names, sorted."""
        return sorted(self._specs)

    def providing(self, role_name: str) -> list[SourceSpec]:
        """Sources with a ``RoleBinding`` in ``provides`` naming ``role_name``.

        Matches on each binding's ``role`` rather than the binding object
        itself — ``role_name in spec.provides`` would never match a
        ``RoleBinding``, since a binding is never equal to the bare role
        name it carries.
        """
        return [
            spec
            for spec in self._specs.values()
            if any(binding.role == role_name for binding in spec.provides)
        ]
