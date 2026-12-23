"""Source and role handles: the names a report author binds charts to, typed.

A handle is a ``str`` subclass whose value is the binding's qualified name,
so it drops into any chart spec's ``source=``/``role=`` field. A source
handle also knows its columns, and ``handle.column_name`` is validated the
moment it is written -- a misspelt column fails at import, naming the real
ones, instead of when the chart renders. A column's ``.min()``/``.max()``
and friends build criterion values (see ``criteria.Aggregate``).

The chart specs are pydantic models, which store a ``str`` subclass as a
plain ``str``. So everything a handle knows is used before the spec is
built, and its ``empty`` placeholder text is recorded here by name at
construction, where ``report.Chart`` looks it up.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from fabricgym._reporting.criteria import Agg, Aggregate, FromRole, FromSource

_EMPTY_TEXT: dict[str, str] = {}


class ConflictingEmptyTextError(ValueError):
    """Raised when two handles for one name declare different ``empty`` texts.

    Since: v1.0.0
    """


def _record_empty(name: str, empty: str | None) -> None:
    if empty is None:
        return
    existing = _EMPTY_TEXT.get(name)
    if existing is not None and existing != empty:
        raise ConflictingEmptyTextError(
            f"{name!r} already has empty text {existing!r}; a second handle declared "
            f"{empty!r}. `empty` is recorded per name for the whole process, so two "
            "handles for the same name must agree; put report-specific wording on "
            "`Chart(placeholder=...)` instead."
        )
    _EMPTY_TEXT[name] = empty


def empty_text_for(binding: str) -> str | None:
    """The ``empty`` text a handle declared for ``binding``, if any."""
    return _EMPTY_TEXT.get(binding)


class ColumnRef(str):
    """One column of one binding. Its value is the column name.

    What ``SOURCE.column_name`` and ``role.column(name)`` return. Because it
    is a ``str``, it goes anywhere a chart spec or [column][] wants a column
    name; its aggregation methods build the [Aggregate][] a [Criterion][]
    compares against a bound, as in ``PFC_TOTALS.pause_frames.sum() <= 0.0``.
    It remembers which binding it came from, so the criterion reads the
    right table even when a source and a role share a name.

    Since: v1.0.0
    """

    binding: str
    """The qualified name of the source or role the column belongs to."""
    kind: Literal["source", "role"]
    """Whether ``binding`` names a source or a role; decides whether an
    aggregate reads through [FromSource][] or [FromRole][]."""

    def __new__(cls, name: str, *, binding: str, kind: Literal["source", "role"]) -> ColumnRef:
        ref = super().__new__(cls, name)
        ref.binding = binding
        ref.kind = kind
        return ref

    def __getnewargs_ex__(self) -> tuple[tuple[str], dict[str, str]]:
        """Preserve binding and kind through pickle and copy."""
        return ((str(self),), {"binding": self.binding, "kind": self.kind})

    def _aggregate(self, agg: Agg) -> Aggregate:
        if self.kind == "role":
            return Aggregate(FromRole(role=self.binding, column=str(self), agg=agg))
        return Aggregate(FromSource(source=self.binding, column=str(self), agg=agg))

    def sum(self) -> Aggregate:
        """The column's total, as a criterion value."""
        return self._aggregate("sum")

    def mean(self) -> Aggregate:
        """The column's mean over its non-null values, as a criterion value."""
        return self._aggregate("mean")

    def min(self) -> Aggregate:
        """The column's smallest value, as a criterion value."""
        return self._aggregate("min")

    def max(self) -> Aggregate:
        """The column's largest value, as a criterion value."""
        return self._aggregate("max")

    # Shadows str.count on purpose: a ColumnRef is only ever used as a name
    # (pydantic stores it as a plain str), never searched as text.
    def count(self) -> Aggregate:  # type: ignore[override]
        """The column's number of non-null values, as a criterion value."""
        return self._aggregate("count")


class SourceHandle(str):
    """A source's qualified name, plus the columns it produces.

    Built with [source_handle][]. Pass it as a chart spec's ``source=``; read
    ``handle.column_name`` for a [ColumnRef][] that fails with
    ``AttributeError``, naming the real columns, if the source does not
    produce that column. Where a column shares a name with a ``str`` method
    (``count``, ``title``), use ``handle.column("count")``.

    Since: v1.0.0
    """

    _columns: tuple[str, ...]

    def __new__(
        cls, name: str, columns: Iterable[str], *, empty: str | None = None
    ) -> SourceHandle:
        handle = super().__new__(cls, name)
        handle._columns = tuple(columns)
        _record_empty(name, empty)
        return handle

    def __getnewargs_ex__(self) -> tuple[tuple[str, tuple[str, ...]], dict]:
        """Preserve columns through pickle and copy; empty is recorded by name."""
        return ((str(self), self._columns), {})

    @property
    def columns(self) -> tuple[str, ...]:
        """The column names the source produces, in declaration order."""
        return self._columns

    def column(self, name: str) -> ColumnRef:
        """The named column; the call form of ``handle.name``."""
        if name not in self._columns:
            listing = (
                f"its columns are: {', '.join(self._columns)}"
                if self._columns
                else "it declares no columns"
            )
            raise AttributeError(f"source {str(self)!r} has no column {name!r}; {listing}")
        return ColumnRef(name, binding=str(self), kind="source")

    def __getattr__(self, name: str) -> ColumnRef:
        # Only reached when normal lookup fails, so str's own methods win;
        # a column named like one is reached with .column(name).
        if name.startswith("_"):
            raise AttributeError(name)
        return self.column(name)


class RoleHandle(str):
    """A role's qualified name. Role columns are checked at ``check()`` time.

    Built with [role][]. Pass it as a chart spec's ``role=``. Unlike a
    [SourceHandle][] it does not know its columns: the role's schema lives
    with whichever plugin publishes it, which need not be installed when the
    report is defined, so ``column(name)`` accepts any name and a misspelt
    one surfaces as an unmet ``schema_conforms`` or ``columns_present``
    requirement when the report is checked.

    Since: v1.0.0
    """

    def __new__(cls, name: str, *, empty: str | None = None) -> RoleHandle:
        handle = super().__new__(cls, name)
        _record_empty(name, empty)
        return handle

    def column(self, name: str) -> ColumnRef:
        """An unchecked column of the role, for criterion comparisons."""
        return ColumnRef(name, binding=str(self), kind="role")


def source_handle(name: str, columns: Iterable[str], *, empty: str | None = None) -> SourceHandle:
    """A handle for the source ``name``, which produces ``columns``.

    The way a source's publisher gives report authors a typed name for it:
    declare one module-level handle beside the source and import it where
    charts and criteria are written.

    Args:
        name: The source's qualified name, as registered with its
            ``SourceSpec``.
        columns: Every column the source's frame carries; the only names
            ``handle.column_name`` will accept.
        empty: Placeholder text for any chart bound to this source when it
            has no data. Recorded per name for the whole process; ``None``
            records nothing, leaving the default "Data not available.".

    Raises:
        ConflictingEmptyTextError: Another handle for ``name`` already
            recorded a different ``empty`` text.

    Example:
        ```python
        from fabricgym.reporting import column, source_handle

        LATENCY = source_handle("example.latency", ["size_bytes", "p99_us"])
        p99 = column(LATENCY.p99_us, "p99 (us)", ".1f")
        floor = LATENCY.p99_us.min() > 0.0  # a comparison for Criterion(...)
        ```

    Since: v1.0.0
    """
    return SourceHandle(name, columns, empty=empty)


def role(name: str, *, empty: str | None = None) -> RoleHandle:
    """A handle for the role ``name``.

    Use it to bind a chart to a role, whose frame comes from whichever
    installed source claims it, rather than to one named source.

    Args:
        name: The role's qualified name, as registered with its ``RoleSpec``.
        empty: Placeholder text for any chart bound to this role when it has
            no data. Recorded per name for the whole process, as for
            [source_handle][]; ``None`` records nothing.

    Raises:
        ConflictingEmptyTextError: Another handle for ``name`` already
            recorded a different ``empty`` text.

    Since: v1.0.0
    """
    return RoleHandle(name, empty=empty)
