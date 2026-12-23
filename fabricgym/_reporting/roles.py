"""Role registry: named result contracts a report's charts bind to.

A role is a contract with a schema — "one row per rank pair, with these
columns, in these units" — not just a name. A source declares the roles
it provides, each optionally through an adapter that renames its native
columns into the role's schema. ``resolve_role`` finds the eligible
source that provides a role, applies its adapter, and validates the
result: a report that binds to a role name works against any source
that fills it, rather than one vendor's column names.

Conformance is returned as data, not raised: a provider that drifted
from a role's schema degrades the one report element bound to it, and
the rest of the report still generates (see ``RoleResolution``). Two
sources claiming the same role is a different kind of problem — an
authoring conflict with no safe default — so ``resolve_role`` raises
``AmbiguousRoleError`` for that case, naming both.

A role's adapter is the provider's own code, and can be wrong in ways
that raise (a typo'd rename, for instance). That failure has the same
blast radius as a schema violation — it is scoped to the one
``RoleBinding`` whose adapter crashed, not to the source's builder or
any other role that source provides — so it is carried the same way:
as data on ``RoleResolution.adapter_error``, never raised. A caller that
forgot to catch an adapter exception would turn one plugin's typo'd
rename into a dead report, which is exactly what this role layer exists
to prevent.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

import pandas as pd
import structlog

from fabricgym._reporting.data.loaders import RunDataLoader
from fabricgym._reporting.schema import SchemaViolation, TableSchema, validate_frame
from fabricgym._reporting.sources import Builder, SourceRegistry, SourceSpec

logger = structlog.get_logger(__name__)


class UnknownRoleError(ValueError):
    """Raised when a name is requested that no registered role has."""


class DuplicateRoleError(ValueError):
    """Raised when a role name is registered more than once."""


class AmbiguousRoleError(ValueError):
    """Raised when more than one eligible source provides the same role.

    Unlike schema drift, there is no safe default for two providers
    claiming the same contract — the caller must resolve the conflict
    (e.g. by naming a specific source instead of a role), so this is the
    one condition ``resolve_role`` raises for rather than returning.
    """


@dataclass(frozen=True)
class RoleSpec:
    """A named result contract: the schema a provider is judged against.

    A report chart binds to a role with ``role=`` instead of naming a
    source, so it renders against whichever eligible source fills the role.
    Sources claim a role with a `RoleBinding` in their ``provides``; each
    built frame is adapted and then validated against ``schema``, and a
    violation degrades only the elements bound to the role. Publish roles
    through the ``fabricgym.roles`` entry-point group.

    Since: v1.0.0
    """

    name: str
    """Qualified ``publisher.stem`` name charts bind to with ``role=`` and a
    `Need` selects it by. Unique in a registry."""
    version: str
    """Version string of the contract, for the people who read and implement
    it; nothing compares or displays it yet."""
    schema: TableSchema
    """Columns, dtypes, units and row grain every provider's adapted frame
    must conform to."""
    description: str = ""
    """What a row of the role means, for readers of the code; nothing
    displays it yet."""
    spec_ref: str | None = None
    """Optional pointer to the document defining the contract. Carried
    only: nothing reads it."""


@dataclass(frozen=True)
class RoleBinding:
    """A source's claim to provide a role, optionally through an adapter.

    ``adapt`` renames/reshapes the source's native frame into the role's
    schema. When absent, the source's native frame is validated as-is —
    which conforms only if its native names already match the role.

    Since: v1.0.0
    """

    role: str
    """Qualified name of the `RoleSpec` the source fills."""
    adapt: Callable[[pd.DataFrame], pd.DataFrame] | None = None
    """Turns the source's built frame into the role's schema (rename,
    reshape, drop other columns). An exception it raises degrades only this
    binding's role. None validates the native frame unchanged."""


@dataclass(frozen=True)
class RoleResolution:
    """The outcome of resolving a role against a run's eligible sources.

    Three distinguishable states, all without raising:

    - No provider, or a provider whose builder returned no data for this
      run: ``frame`` is ``None``, ``violations`` is empty, and
      ``adapter_error`` is ``None`` — nothing to render, no complaint.
    - The provider's adapter raised: ``frame`` is ``None`` and
      ``adapter_error`` carries the message (naming the role and
      source); ``violations`` is empty because validation never ran.
    - The provider built and adapted a frame: ``violations`` holds
      whatever ``validate_frame`` found (possibly empty, meaning it
      conforms).

    ``source_name`` names which source was resolved, or ``None`` when
    there was none.
    """

    frame: pd.DataFrame | None
    violations: list[SchemaViolation]
    source_name: str | None
    adapter_error: str | None = None


class RoleRegistry:
    """A named collection of ``RoleSpec``, keyed by qualified name.

    ``generate()`` and ``check()`` take one as ``role_registry=``. A test
    builds a fresh one and registers only the roles it needs, so another
    installed plugin's roles cannot change the result.

    Example:
        ```python
        from fabricgym import reporting

        registry = reporting.RoleRegistry()
        assert registry.names() == []
        ```

    Since: v1.0.0
    """

    def __init__(self) -> None:
        self._specs: dict[str, RoleSpec] = {}

    def register(self, spec: RoleSpec) -> None:
        """Add ``spec``; raises ``DuplicateRoleError`` if its name is taken."""
        if spec.name in self._specs:
            raise DuplicateRoleError(f"role {spec.name!r} is already registered")
        self._specs[spec.name] = spec

    def get(self, name: str) -> RoleSpec:
        """The spec registered as ``name``; raises ``UnknownRoleError`` naming the registered ones."""
        try:
            return self._specs[name]
        except KeyError:
            raise UnknownRoleError(
                f"unknown role {name!r}; registered: {sorted(self._specs)}"
            ) from None

    def names(self) -> list[str]:
        """The registered role names, sorted."""
        return sorted(self._specs)


# Populated by `discovery.discover()` from the `fabricgym.roles` entry-point
# group of every installed package (role registration is its own group,
# independent of `WorkloadDefinition`). Empty at import time: `check()` and
# `generate()` discover before they read it, so a caller that only ever goes
# through them never sees it unpopulated.
default_role_registry = RoleRegistry()
"""The process-wide ``RoleRegistry`` ``generate()`` and ``check()`` read by default.

Filled from the ``fabricgym.roles`` entry-point group of every installed
package. A test that wants only its own roles builds a fresh
``RoleRegistry`` and passes it as ``role_registry=`` instead, because any
other installed plugin's roles are in this one.

Since: v1.0.0
"""


def resolve_role(
    role_name: str,
    loader: RunDataLoader,
    sources: list[str],
    *,
    source_registry: SourceRegistry,
    role_registry: RoleRegistry,
) -> RoleResolution:
    """Resolve ``role_name`` against ``sources``, the run's eligible sources.

    Finds the (at most one) source among ``sources`` whose ``provides``
    binds ``role_name``, builds its frame, applies the binding's adapter
    if any, and validates the result against the role's schema.
    Non-conformance, and an adapter that raises, both come back as data
    on the returned ``RoleResolution`` rather than raising — see its
    docstring for the three states — so a drifted or broken provider
    degrades only the elements bound to it instead of failing report
    generation. The one condition ``resolve_role`` raises for is two
    eligible sources providing the same role: ``AmbiguousRoleError``,
    naming both.
    """
    role_spec = role_registry.get(role_name)

    matches: list[str] = []
    specs: dict[str, SourceSpec] = {}
    bindings: dict[str, RoleBinding] = {}
    for source_name in sources:
        spec = source_registry.get(source_name)
        for binding in spec.provides:
            if binding.role == role_name:
                matches.append(source_name)
                specs[source_name] = spec
                bindings[source_name] = binding
                break

    if len(matches) > 1:
        raise AmbiguousRoleError(
            f"role {role_name!r} is provided by more than one eligible source: {', '.join(matches)}"
        )

    if not matches:
        return RoleResolution(frame=None, violations=[], source_name=None)

    source_name = matches[0]
    binding = bindings[source_name]
    # A provider is built one level deep: its own `needs`, if it declared
    # any, are not satisfied here. `resolve.py` owns need resolution, and
    # reaching back into it from the role layer would invert the import
    # direction (it imports this module).
    #
    # A spec may legally both provide a role and declare needs, and its
    # builder is then a `NeedingBuilder` that the call below would invoke
    # with the wrong signature. Unguarded that is a `TypeError`, which
    # `resolve.py`'s broad `except` reports as a `SourceBuildError` and
    # `check()` reports as a report-scoped refusal -- a whole dead report
    # from one plugin's spec shape. Passing the provider over instead
    # costs only the columns this role fills.
    if specs[source_name].needs:
        logger.warning(
            "report_role_provider_needs_unsatisfiable",
            role=role_name,
            source=source_name,
            needs=[need.name for need in specs[source_name].needs],
        )
        return RoleResolution(frame=None, violations=[], source_name=source_name)
    frame = cast(Builder, specs[source_name].builder)(loader)
    if frame is None:
        return RoleResolution(frame=None, violations=[], source_name=source_name)

    if binding.adapt is not None:
        try:
            frame = binding.adapt(frame)
        except Exception as exc:
            return RoleResolution(
                frame=None,
                violations=[],
                source_name=source_name,
                adapter_error=(
                    f"adapter for role {role_name!r} on source {source_name!r} raised: {exc}"
                ),
            )

    violations = validate_frame(frame, role_spec.schema)
    return RoleResolution(frame=frame, violations=violations, source_name=source_name)
