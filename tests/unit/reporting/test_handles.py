"""Source and role handles: typed binding names a report author writes against."""

import copy
import pickle

import pytest

from fabricgym._domain.visualization import LineSpec
from fabricgym._reporting.criteria import Aggregate, FromRole, FromSource
from fabricgym._reporting.handles import (
    ColumnRef,
    ConflictingEmptyTextError,
    empty_text_for,
    role,
    source_handle,
)

pytestmark = pytest.mark.unit

# Module-level test objects for pickle tests (pickle requires importable objects)
_PICKLE_SOURCE_HANDLE = source_handle("test.handles.pickle_source", ["a", "b"])
_PICKLE_SOURCE_COLUMN_REF = _PICKLE_SOURCE_HANDLE.a
_PICKLE_ROLE_HANDLE = role("test.handles.pickle_role")


def test_a_handle_is_its_qualified_name():
    handle = source_handle("test.handles.name", ["a"])
    assert handle == "test.handles.name"
    assert isinstance(handle, str)


def test_attribute_access_returns_the_column():
    handle = source_handle("test.handles.attr", ["jct_mean"])
    ref = handle.jct_mean
    assert isinstance(ref, ColumnRef)
    assert ref == "jct_mean"
    assert (ref.binding, ref.kind) == ("test.handles.attr", "source")


def test_a_misspelt_column_raises_naming_every_real_one():
    handle = source_handle("test.handles.typo", ["jct_mean", "jct_max"])
    with pytest.raises(AttributeError, match="no column 'jct_maen'.*jct_mean, jct_max"):
        handle.jct_maen  # noqa: B018


def test_a_handle_with_no_columns_says_so_rather_than_listing_none():
    handle = source_handle("test.handles.no_columns", [])
    with pytest.raises(AttributeError, match="no column 'anything'; it declares no columns$"):
        handle.anything  # noqa: B018


def test_private_names_are_not_columns():
    handle = source_handle("test.handles.private", ["a"])
    with pytest.raises(AttributeError):
        handle._secret  # noqa: B018


def test_a_column_shadowed_by_a_str_method_is_reachable_by_column():
    handle = source_handle("test.handles.shadow", ["count"])
    assert handle.column("count") == "count"
    # The attribute form is str.count, which fails the moment it is used as a column.
    with pytest.raises(ValueError):
        LineSpec(title="t", source=handle, x=handle.count, y="y")


def test_aggregations_build_source_values():
    handle = source_handle("test.handles.agg", ["v"])
    assert handle.v.min() == Aggregate(FromSource(source="test.handles.agg", column="v", agg="min"))
    assert handle.v.count().value.agg == "count"


def test_role_columns_are_unchecked_and_build_role_values():
    handle = role("test.handles.role")
    assert handle.column("anything").max() == Aggregate(
        FromRole(role="test.handles.role", column="anything", agg="max")
    )


def test_a_role_handle_has_no_column_attributes():
    handle = role("test.handles.role_attr")
    with pytest.raises(AttributeError):
        handle.latency_ns  # noqa: B018


def test_handles_pass_through_chart_specs_as_plain_names():
    handle = source_handle("test.handles.spec", ["x", "y"])
    spec = LineSpec(title="t", source=handle, x=handle.x, y=handle.y)
    assert (spec.source, spec.x, spec.y) == ("test.handles.spec", "x", "y")


def test_empty_text_is_recorded_by_name():
    source_handle("test.handles.empty", ["a"], empty="Nothing here.")
    role("test.handles.empty_role", empty="No role data.")
    assert empty_text_for("test.handles.empty") == "Nothing here."
    assert empty_text_for("test.handles.empty_role") == "No role data."
    assert empty_text_for("test.handles.never_declared") is None


def test_the_same_empty_text_twice_is_fine():
    source_handle("test.handles.twice", ["a"], empty="Same.")
    source_handle("test.handles.twice", ["a"], empty="Same.")
    assert empty_text_for("test.handles.twice") == "Same."


def test_two_empty_texts_for_one_name_conflict():
    source_handle("test.handles.conflict", ["a"], empty="First.")
    with pytest.raises(ConflictingEmptyTextError, match="First.*Second"):
        role("test.handles.conflict", empty="Second.")


@pytest.mark.parametrize(
    "handle,expected_type",
    [
        (_PICKLE_SOURCE_HANDLE, type(_PICKLE_SOURCE_HANDLE)),
        (_PICKLE_SOURCE_COLUMN_REF, type(_PICKLE_SOURCE_COLUMN_REF)),
        (_PICKLE_ROLE_HANDLE, type(_PICKLE_ROLE_HANDLE)),
    ],
)
def test_handles_survive_copy_and_pickle(handle, expected_type):
    """Verify ColumnRef and SourceHandle preserve attributes through copy and pickle."""
    # Test copy.deepcopy
    deepcopied = copy.deepcopy(handle)
    assert deepcopied == str(handle)
    assert isinstance(deepcopied, expected_type)

    if isinstance(handle, ColumnRef):
        assert (deepcopied.binding, deepcopied.kind) == (handle.binding, handle.kind)
    elif hasattr(handle, "columns"):
        assert deepcopied.columns == handle.columns
        # Verify column validation still works on round-trip
        deepcopied.column("a")  # should not raise

    # Test pickle.loads(pickle.dumps(...))
    pickled = pickle.loads(pickle.dumps(handle))
    assert pickled == str(handle)
    assert isinstance(pickled, expected_type)

    if isinstance(handle, ColumnRef):
        assert (pickled.binding, pickled.kind) == (handle.binding, handle.kind)
    elif hasattr(handle, "columns"):
        assert pickled.columns == handle.columns
        # Verify column validation still works on round-trip
        pickled.column("b")  # should not raise
