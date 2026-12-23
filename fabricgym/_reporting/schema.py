"""Table schema value types and conformance validation.

A TableSchema states, per column, the name a data source must produce
and the dtype a consumer may rely on, plus the row grain (the column
tuple that must uniquely identify a row). validate_frame turns a
DataFrame's drift from that contract into a list of SchemaViolation
values instead of a downstream KeyError or a silently empty chart.

Column.unit and Column.ordered are carried but not validated: they
describe intent (axis units, categorical legend order), not something a
frame can violate. The SQL workspace and the docs site show ``unit``;
nothing reads ``ordered`` yet, so charts take their order from the frame.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import pandas as pd


@dataclass(frozen=True)
class Column:
    """A single column a table schema requires.

    Validation checks the column is present with a compatible dtype. The
    dtype check is lenient where pandas is: an ``int`` column may arrive as
    float64 holding whole numbers (a join widened it), and a ``str`` column
    may be object, string or categorical dtype.

    Since: v1.0.0
    """

    name: str
    """Column name the frame must have."""
    dtype: type[int] | type[float] | type[str] | type[bool]
    """Python type the column's values must be compatible with: ``int``,
    ``float`` (integer columns also pass), ``str`` or ``bool``."""
    unit: str | None = None
    """Unit of the values, e.g. ``"Gbps"`` or ``"ns"``, shown by the SQL
    workspace and docs site. Not validated."""
    ordered: bool = False
    """Declares the column's values have a meaningful order (e.g. size
    labels). Not validated, and nothing reads it yet."""


@dataclass(frozen=True)
class TableSchema:
    """The columns a table must have, plus its row grain.

    The contract a `RoleSpec` states and a `SourceSpec` may opt into;
    frames are checked against it at render time and drift comes back as
    a list of violations rather than an exception. Columns beyond those
    listed are allowed.

    Since: v1.0.0
    """

    columns: list[Column]
    """Columns every conforming frame must have, each with a compatible dtype."""
    row_grain: tuple[str, ...] = ()
    """Columns whose values together identify one row: duplicates are a
    violation, and each is required even if not listed in ``columns``.
    Empty: rows are not checked for uniqueness."""


@dataclass(frozen=True)
class SchemaViolation:
    """One way a DataFrame failed to conform to a TableSchema."""

    kind: Literal["missing_column", "wrong_dtype", "wrong_grain"]
    column: str | None
    detail: str


def _object_values_are_all(series: pd.Series, kind: type) -> bool:
    """True if every non-null value in an object-like series is `kind`.

    Handles both plain object-dtype series and categorical series (whose
    values must be pulled out via `.astype(object)` first: `.map(...)` on
    a Categorical series returns another Categorical, and `.all()` on
    that can raise rather than reduce).
    """
    non_null = series.dropna()
    if isinstance(non_null.dtype, pd.CategoricalDtype):
        non_null = non_null.astype(object)
    return bool(non_null.map(lambda v: isinstance(v, kind)).all())


def _float_series_int_incompatibility(series: pd.Series) -> str | None:
    """Reason a float64 series fails the int-compatibility check, or None.

    Pandas widens an integer column to float64 whenever a join introduces
    a NaN into it — that widening alone is not provider drift, so whole
    numbers (and NaN) pass. A genuinely fractional value, or a value with
    no int representation (e.g. inf), is real drift.
    """
    for value in series.dropna():
        if not math.isfinite(value):
            return f"holds a non-finite value ({value}), which int cannot represent"
        if value != math.floor(value):
            return f"holds a fractional value ({value}), not a whole number"
    return None


def _dtype_mismatch_reason(
    series: pd.Series, dtype: type[int] | type[float] | type[str] | type[bool]
) -> str | None:
    """Why `series` fails to satisfy `dtype`, or None if it's compatible."""
    if dtype is bool:
        if pd.api.types.is_bool_dtype(series):
            return None
        if pd.api.types.is_object_dtype(series) and _object_values_are_all(series, bool):
            return None
        return f"has dtype {series.dtype}, expected bool"

    if dtype is int:
        if pd.api.types.is_integer_dtype(series):
            return None
        if not pd.api.types.is_float_dtype(series):
            return f"has dtype {series.dtype}, expected int"
        return _float_series_int_incompatibility(series)

    if dtype is float:
        if pd.api.types.is_float_dtype(series) or pd.api.types.is_integer_dtype(series):
            return None
        return f"has dtype {series.dtype}, expected float"

    if dtype is str:
        # Pandas has no single first-class string representation in play
        # here: object columns holding str values, the "string" extension
        # dtype, and categoricals over str values all count as `str`.
        if isinstance(series.dtype, pd.CategoricalDtype):
            if _object_values_are_all(series, str):
                return None
            return "has dtype category with non-str values, expected str"
        if isinstance(series.dtype, pd.StringDtype):
            return None
        if pd.api.types.is_object_dtype(series):
            if _object_values_are_all(series, str):
                return None
            return "has dtype object with non-str values, expected str"
        return f"has dtype {series.dtype}, expected str"

    return f"has dtype {series.dtype}, expected {dtype.__name__}"


def validate_frame(df: pd.DataFrame, schema: TableSchema) -> list[SchemaViolation]:
    """Check `df` against `schema`, returning every violation found.

    Checks run in order — missing columns, then dtype mismatches, then
    row grain — and each check only considers columns that passed the
    ones before it (a missing column is never also reported as a wrong
    dtype). Row-grain columns are implicitly required even when not
    declared in `schema.columns`: an absent grain column is reported as
    `missing_column` rather than raising when the duplicate check would
    otherwise try to index a column that isn't there.
    """
    violations: list[SchemaViolation] = []
    frame_columns = set(df.columns)

    missing_names: set[str] = set()
    for column in schema.columns:
        if column.name not in frame_columns:
            missing_names.add(column.name)
            violations.append(
                SchemaViolation(
                    kind="missing_column",
                    column=column.name,
                    detail=f"column '{column.name}' is missing from the frame",
                )
            )

    for name in schema.row_grain:
        if name not in frame_columns and name not in missing_names:
            missing_names.add(name)
            violations.append(
                SchemaViolation(
                    kind="missing_column",
                    column=name,
                    detail=f"row grain column '{name}' is missing from the frame",
                )
            )

    for column in schema.columns:
        if column.name in missing_names:
            continue
        reason = _dtype_mismatch_reason(df[column.name], column.dtype)
        if reason is not None:
            violations.append(
                SchemaViolation(
                    kind="wrong_dtype",
                    column=column.name,
                    detail=f"column '{column.name}' {reason}",
                )
            )

    grain_present = bool(schema.row_grain) and all(
        name in frame_columns for name in schema.row_grain
    )
    if grain_present:
        grain_columns = list(schema.row_grain)
        if df.duplicated(subset=grain_columns).any():
            violations.append(
                SchemaViolation(
                    kind="wrong_grain",
                    column=None,
                    detail=(
                        f"row grain {grain_columns} has duplicate rows, "
                        "so it does not uniquely identify each row"
                    ),
                )
            )

    return violations
